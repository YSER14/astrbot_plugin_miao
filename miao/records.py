"""Owned gacha fetching and legacy import; secrets remain in transient memory.

Records(accounts, wishes, gateway, engine).handle(event, reply, action) takes the
history link in a private chat only, and only as a TXT attachment holding the
whole URL. A pasted URL is refused in both places: a group chat is told to recall
it, a private chat is told to save a TXT file, so link text never reaches the
parser. The attachment is split for its single authkey and the link itself is
never requested; the token is used once and is never written to disk, logged, or
cached. Overseas accounts without a link fall back to the existing SDK login.
Group-file selection is restricted to the requester's own uploaded JSON files.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from urllib.parse import parse_qs, urlsplit

import httpx

from .accounts import game_server
from .wishes import GAME_KEYS, POOLS
from .wish_report import WishReports


async def attachment(url: str, *, limit=32 * 1024 * 1024) -> bytes:
    """Download a real protocol attachment with a strict streaming size limit."""
    if urlsplit(url).scheme not in {"https", "http"}:
        raise ValueError("Invalid attachment URL")
    async with httpx.AsyncClient(timeout=45, follow_redirects=True) as client:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            data = bytearray()
            async for part in response.aiter_bytes():
                data.extend(part)
                if len(data) > limit:
                    raise ValueError("Attachment exceeds limit")
    return bytes(data)


HISTORY_HOSTS = ("mihoyo.com", "miyoushe.com", "hoyoverse.com", "hoyolab.com")


def is_history_url(text: str) -> bool:
    """Say whether one message is nothing but an official history URL; no token read."""
    parsed = urlsplit(text.strip())
    return parsed.scheme == "https" and any(
        parsed.hostname == host or (parsed.hostname or "").endswith("." + host)
        for host in HISTORY_HOSTS
    )


def authkey_from_text(text: str) -> str:
    """Extract the only token from a history URL; never visit it, never echo it."""
    text = text.strip()
    if not is_history_url(text):
        raise ValueError("Invalid official history URL")
    values = parse_qs(urlsplit(text).query).get("authkey", [])
    if len(values) != 1 or not 10 <= len(values[0]) <= 8192:
        raise ValueError("Invalid history token")
    return values[0]


def authkey_from_file(content: bytes) -> str:
    """The attachment form: the whole TXT file is one URL, so it reuses the same check."""
    return authkey_from_text(content.decode("utf-8-sig"))


# 群里发链接一律用这一句拒绝：说清只有私聊收，并提醒把已经发出去的那条撤回。
LINK_ONLY_PRIVATE = "抽卡链接仅在私聊通过 TXT 附件读取，不要把链接正文发到群里。已收到的消息请撤回。"

# 私聊里直接贴链接正文：这条通道已经关了，只认 TXT 附件，得说清接下来怎么做。
PASTED_NEEDS_FILE = "抽卡链接请存成 TXT 文件再发：私聊只收 TXT 附件，直接贴链接正文不会被读取。"

# 纯文字教程：#抽卡帮助 / #记录帮助 用它回答，不引用图片。
GACHA_HELP = (
    "抽卡记录怎么弄（文字版）\n"
    "1. 更新：#更新抽卡记录，私聊把这个链接存成 TXT 发过来；只收 TXT 附件，贴链接正文会被拒。\n"
    "2. 全量重拉：#全量更新抽卡记录（平时不用）。\n"
    "3. 导入旧档：#导入抽卡记录 跟 UIGF 的 JSON 一起发；原喵喵旧档用 #迁入旧抽卡记录。\n"
    "4. 看结果：#抽卡记录 看各池汇总，#角色记录 / #武器记录 / #常驻记录 看单池。"
    "#全部记录 查看全部已存历史，#原神开启全量抽卡记录 / #原神关闭全量抽卡记录 切换默认范围。\n"
    "5. 导出：私聊 #导出记录v4。\n"
    "6. 群里挑文件：#抽卡文件 列出你自己上传的 JSON，再用 #导入抽卡文件 序号。\n"
    "链接只从私聊的 TXT 附件读：群里发链接会被拒，已经发出去的记得撤回。"
    "链接里的授权参数只临时用一次，不保存、不写盘、不进日志。"
)


class Records:
    """Fetch complete pages before one transactional import; no partial success."""

    def __init__(self, accounts, wishes, gateway, engine):
        self.accounts, self.wishes, self.gateway, self.engine = (
            accounts,
            wishes,
            gateway,
            engine,
        )
        self.selections = {}
        self.locks = {}
        self.reports = WishReports(accounts, wishes, engine)

    async def fetch(self, actor: str, game: str, uid: str, *, authkey=None, full=False):
        server = game_server(game, uid)
        cookies = self.accounts.credentials(actor, game, uid) or {}
        client = self.gateway.factory(cookies, game, uid, server)
        if not authkey:
            if server in {"cn_gf01", "cn_qd01", "prod_gf_cn", "prod_qd_cn"}:
                raise ValueError(
                    "国服需要私聊附带 TXT 抽卡链接文件；不要把链接正文发到聊天。"
                )
            authkey = await client.fetch_authkey(
                int(uid)
            )  # The pinned SDK supports this only overseas.
        archive = self.wishes.export(actor, game=game, uid=uid)
        # Import deduplication includes rows without display names/types too.
        known = {
            row["id"]
            for account in archive.get(GAME_KEYS[game], [])
            for row in account["list"]
        }
        rows, timezone = [], None
        for pool in sorted(POOLS[game]):
            cursor = "0"
            for page in range(500):
                endpoint = (
                    "getLdGachaLog"
                    if game == "sr" and pool in {"21", "22"}
                    else "getGachaLog"
                )
                body = await client.request_gacha_info(
                    endpoint,
                    authkey=authkey,
                    params={
                        "gacha_type": pool,
                        "real_gacha_type": pool,
                        "size": 20,
                        "end_id": cursor,
                    },
                )
                items = body.get("list", [])
                if not isinstance(items, list):
                    raise ValueError("抽卡接口返回格式不正确，本次未写入。")
                if game == "gs":
                    timezone = {"os_usa": -5, "os_euro": 1}.get(server, 8)
                else:
                    zone = body.get("region_time_zone")
                    if type(zone) is int:
                        timezone = zone + (8 if game == "zzz" else 0)
                if not items:
                    break
                for row in items:
                    if str(row.get("uid")) != uid:
                        raise ValueError("链接返回的账号与当前绑定 UID 不同，未导入。")
                    rows.append(
                        {
                            key: str(value)
                            if key
                            in {
                                "id",
                                "uid",
                                "gacha_type",
                                "item_id",
                                "rank_type",
                                "count",
                                "gacha_id",
                            }
                            else value
                            for key, value in row.items()
                        }
                    )
                next_cursor = str(items[-1]["id"])
                if next_cursor == cursor:
                    raise ValueError("抽卡接口重复返回同一页，本次未写入。")
                if not full and any(str(row["id"]) in known for row in items):
                    break
                cursor = next_cursor
                await asyncio.sleep(0.25)  # Respect the official per-page rate limit.
            else:
                raise ValueError("记录超过单次分页上限，本次没有截断保存。")
        if timezone is None:
            raise ValueError("接口没有提供可确认的区服时区。")
        document = {
            "info": {"version": "v4.2"},
            GAME_KEYS[game]: [
                {"uid": uid, "timezone": timezone, "lang": "zh-cn", "list": rows}
            ],
        }
        return self.wishes.import_archive(actor, document)

    async def import_legacy(self, event, content: bytes, filename: str) -> dict:
        selected = self.accounts.selected(event.actor, event.game)
        if not selected:
            raise ValueError("请先绑定需要迁入记录的 UID。")
        body = json.loads(content.decode("utf-8-sig"))
        if isinstance(body, dict) and "info" in body:
            return self.wishes.import_archive(event.actor, body)
        rows = body if isinstance(body, list) else body.get("list")
        if not isinstance(rows, list):
            raise ValueError("旧档不是有效的记录列表。")
        pool = re.search(
            r"(?:^|[^0-9])(100|200|301|302|400|500|11|12|21|22|1|2|3|5)\.json$",
            filename,
        )
        normalized = []
        for row in rows:
            record = dict(row)
            if not record.get("gacha_type") and pool:
                record["gacha_type"] = pool[1]
            if not record.get("item_id"):
                item = await self.engine.request(
                    "gacha_item", {"name": record.get("name"), "game": event.game}
                )
                if not item:
                    raise ValueError("旧档包含无法识别的物品，请先补充物品 ID。")
                record["item_id"] = str(item["id"])
                record.setdefault("item_type", item["type"])
            normalized.append(record)
        server = game_server(event.game, selected["uid"])
        zone = {
            "os_usa": -5,
            "os_euro": 1,
            "prod_official_usa": -5,
            "prod_official_eur": 1,
            "prod_gf_us": -5,
            "prod_gf_eu": 1,
        }.get(server, 8)
        return self.wishes.import_archive(
            event.actor,
            {
                "info": {"version": "v4.2"},
                GAME_KEYS[event.game]: [
                    {
                        "uid": selected["uid"],
                        "timezone": zone,
                        "lang": "zh-cn",
                        "list": normalized,
                    }
                ],
            },
        )

    async def handle(self, event, reply, action) -> bool:
        if await self.reports.handle(event, reply):
            return True
        raw = event.text.strip()
        link = is_history_url(raw)   # 整条消息就是一条官方记录链接，没有别的字
        # 只有「整条就是链接」才进这条判断；带别的字的指令一律不接，交回后面的凭据拦截。
        text = (
            re.sub(r"^#(?:原神|星铁|绝区零)?", "", raw).strip()
            if raw.startswith("#")
            else ""
        )
        if link:
            # 链接只从 TXT 附件进：群里贴要撤回，私聊贴要改存文件，两种都不解析正文。
            await reply(PASTED_NEEDS_FILE if event.private else LINK_ONLY_PRIVATE)
            return True
        if text in {"抽卡帮助", "记录帮助"}:
            await reply(GACHA_HELP)
            return True
        if text == "抽卡文件":
            if not event.group_id:
                await reply(
                    "群里发送 #抽卡文件 可以选择你自己上传的 JSON；私聊可直接附文件导入。"
                )
                return True
            result = await action("get_group_root_files", group_id=int(event.group_id))
            body = result.get("data", result)
            files = [
                row
                for row in body.get("files", [])
                if str(row.get("uploader")) == event.user_id
                and str(row.get("file_name", "")).lower().endswith(".json")
            ][:50]
            self.selections[(event.actor, event.group_id)] = (time.monotonic(), files)
            await reply(
                "\n".join(
                    [
                        f"{index + 1}. {row['file_name']}"
                        for index, row in enumerate(files)
                    ]
                )
                + "\n用 #导入抽卡文件 序号 选择。"
                if files
                else "群根目录没有你上传的 JSON 存档。"
            )
            return True
        selection = re.fullmatch(r"导入抽卡文件\s+(\d{1,2})", text)
        legacy = text in {"迁入旧抽卡记录", "导入旧抽卡记录"}
        fetching = text in {"更新抽卡记录", "全量更新抽卡记录", "抽卡链接"}
        if not (selection or legacy or fetching):
            return False
        # 这三条都会写你自己那份抽卡记录；@ 谁都不改写入对象，所以照常执行。
        if fetching and not event.private:
            await reply(LINK_ONLY_PRIVATE)
            return True
        key = (event.actor, event.game)
        lock = self.locks.setdefault(key, asyncio.Lock())
        if lock.locked():
            await reply("该账号已有抽卡记录操作正在进行。")
            return True
        async with lock:
            try:
                if selection:
                    stamp, choices = self.selections.get(
                        (event.actor, event.group_id), (0, [])
                    )
                    index = int(selection[1]) - 1
                    if time.monotonic() - stamp > 300 or not 0 <= index < len(choices):
                        raise ValueError(
                            "文件选择已过期或序号无效，请重新发送 #抽卡文件。"
                        )
                    chosen = choices[index]
                    response = await action(
                        "get_group_file_url",
                        group_id=int(event.group_id),
                        file_id=chosen["file_id"],
                        busid=chosen.get("busid", 0),
                    )
                    url = response.get("data", response)["url"]
                    result = await self.import_legacy(
                        event, await attachment(url), chosen["file_name"]
                    )
                else:
                    files = [
                        row
                        for row in event.segments
                        if row.get("type") == "file" and row.get("url")
                    ]
                    if legacy:
                        if not files:
                            raise ValueError("请把旧 JSON 存档与迁入指令一起发送。")
                        result = await self.import_legacy(
                            event,
                            await attachment(files[0]["url"]),
                            files[0].get("name", ""),
                        )
                    else:
                        selected = self.accounts.selected(event.actor, event.game)
                        if not selected:
                            raise ValueError("请先绑定需要更新记录的 UID。")
                        token = None
                        if files:
                            # 链接只从 TXT 附件读：整份文件就是一条 URL，不碰消息正文
                            token = authkey_from_file(
                                await attachment(files[0]["url"], limit=65536)
                            )
                        result = await self.fetch(
                            event.actor,
                            event.game,
                            selected["uid"],
                            authkey=token,
                            full="全量" in text,
                        )
                await reply(
                    f"抽卡记录已保存：新增 {result.get('added', result.get('inserted', 0))} 条，重复 {result.get('duplicates', 0)} 条。"
                )
            except ValueError as error:
                await reply(
                    str(error)
                    if "authkey" not in str(error).lower()
                    else "抽卡链接无效或已过期，请重新获取 TXT 链接文件。"
                )
                return True
            except Exception:
                await reply(
                    "记录取得失败；没有覆盖原档。请检查链接有效期或文件访问权限。"
                )
                return True
        if fetching and event.game == "gs":
            await self.reports.show(event, reply)
        return True
