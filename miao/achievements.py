"""Own achievement records while reusing Zolay's catalog and Cocogoat scanner.

The catalog covers Genshin's Wonders of the World, not every achievement set.
Records belong to an exact platform/bot/sender/UID. UIAF preserves progress,
status and timestamps, including unknown IDs so a newer client can recover them.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from .accounts import Accounts
from .engine import EngineError
from .exports import export_directory
from .messages import Incoming

UNKNOWN_TIME = 253402271999
LIMIT = 8 * 1024 * 1024
SCHEMA = "https://uigf.org/zh/standards/uiaf.html"
DUPLICATE_IDS = {81006, 81007, 81008, 81009, 81011, 81012, 81013, 81219, 82018, 82011}


def parse_uiaf(payload: bytes) -> list[dict]:
    """Validate a complete UIAF v1.1 document before changing any records."""
    if len(payload) > LIMIT:
        raise ValueError("成就存档超过 8 MB。")
    try:
        value = json.loads(payload.decode("utf-8-sig"))
    except (UnicodeError, ValueError) as error:
        raise ValueError("成就存档不是有效的 JSON。") from error
    if not isinstance(value, dict):
        raise ValueError("成就存档应为 JSON 对象。")
    if value.get("source") == "椰羊成就":
        return parse_legacy(value)
    info, rows = value.get("info"), value.get("list")
    if (
        not isinstance(info, dict)
        or info.get("uiaf_version") != "v1.1"
        or not isinstance(info.get("export_app"), str)
        or not isinstance(rows, list)
        or len(rows) > 50000
    ):
        raise ValueError("需要 UIAF v1.1 或椰羊成就 JSON；抽卡记录不是成就存档。")
    checked = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("存档包含无效的成就记录；本次没有写入。")
        item = {key: row.get(key) for key in ("id", "current", "status", "timestamp")}
        if (
            type(item["id"]) is not int
            or not 0 < item["id"] < 10**9
            or item["id"] in seen
            or type(item["status"]) is not int
            or item["status"] not in {0, 1, 2, 3}
            or any(
                type(item[key]) not in {int, float}
                or not math.isfinite(item[key])
                or not 0 <= item[key] <= UNKNOWN_TIME
                for key in ("current", "timestamp")
            )
        ):
            raise ValueError("成就 ID、状态、进度或时间无效；本次没有写入。")
        seen.add(item["id"])
        checked.append(item)
    return checked


def parse_legacy(value: dict) -> list[dict]:
    """Convert the original Cocogoat document without inventing completion dates."""
    data = value.get("value")
    source = data.get("achievements") if isinstance(data, dict) else None
    if not isinstance(source, list) or len(source) > 50000:
        raise ValueError("椰羊成就列表无效。")
    rows = []
    seen = set()
    for row in source:
        if (
            not isinstance(row, dict)
            or row.get("categoryId") != 0
            or not row.get("status")
        ):
            continue
        ident = row.get("id")
        if type(ident) is not int or not 0 < ident < 10**9 or ident in seen:
            raise ValueError("椰羊成就 ID 无效或重复。")
        stamp = UNKNOWN_TIME
        if row.get("date"):
            try:
                stamp = int(
                    datetime.strptime(str(row["date"]).replace("/", "-"), "%Y-%m-%d")
                    .replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                    .timestamp()
                )
            except ValueError:
                pass
        rows.append({"id": ident, "current": 0, "status": 3, "timestamp": stamp})
        seen.add(ident)
    return rows


def scan_records(candidates: list[dict]) -> list[dict]:
    """Normalize Cocogoat's completed candidates using the official UIAF mapping.

    The worker already filters ``success && done``. A numeric progress check
    protects against OCR's string comparison; unknown dates use UIAF's sentinel.
    """
    if not isinstance(candidates, list) or len(candidates) > 50000:
        raise ValueError("扫描返回了无效的成就列表。")
    records = {}
    for item in candidates:
        if not isinstance(item, dict) or type(item.get("id")) is not int:
            continue
        ident = item["id"]
        if not 0 < ident < 10**9:
            continue
        current, stamp = 0, UNKNOWN_TIME
        status = str(item.get("status", ""))
        progress = re.fullmatch(r"\s*([\d,]+)\s*/\s*([\d,]+)\s*", status)
        if progress:
            current, maximum = (
                int(value.replace(",", "")) for value in progress.groups()
            )
            if maximum <= 0 or current < maximum:
                continue
        elif "/" in status:
            continue
        date = str(item.get("date", ""))
        if re.fullmatch(r"\d{4}[/-]\d{1,2}[/-]\d{1,2}", date):
            try:
                stamp = int(
                    datetime.strptime(date.replace("/", "-"), "%Y-%m-%d")
                    .replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                    .timestamp()
                )
                if not 0 <= stamp <= UNKNOWN_TIME:
                    stamp = UNKNOWN_TIME
            except ValueError:
                pass
        records[ident] = {
            "id": ident,
            "current": current,
            "status": 3,
            "timestamp": stamp,
        }
    if not records:
        raise ValueError(
            "没有识别到可确认已完成的成就，原记录保留。可换清晰截图，或导入椰羊 JSON。"
        )
    return list(records.values())


class AchievementStore:
    """Keep lossless UIAF records separate from login and panel data."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS achievements ("
                "actor TEXT NOT NULL, uid TEXT NOT NULL, id INTEGER NOT NULL,"
                "current NUMERIC NOT NULL, status INTEGER NOT NULL, timestamp NUMERIC NOT NULL,"
                "PRIMARY KEY(actor,uid,id))"
            )

    def records(self, actor: str, uid: str) -> list[dict]:
        """Return this sender's selected UID records in stable ID order."""
        with sqlite3.connect(self.path) as db:
            rows = db.execute(
                "SELECT id,current,status,timestamp FROM achievements WHERE actor=? AND uid=? ORDER BY id",
                (actor, uid),
            ).fetchall()
        return [
            dict(zip(("id", "current", "status", "timestamp"), row)) for row in rows
        ]

    def merge(self, actor: str, uid: str, records: list[dict]) -> int:
        """Merge atomically, preserving completed records against stale imports."""
        before = {row["id"] for row in self.records(actor, uid)}
        with sqlite3.connect(self.path) as db:
            for row in records:
                db.execute(
                    "INSERT INTO achievements VALUES(?,?,?,?,?,?) "
                    "ON CONFLICT(actor,uid,id) DO UPDATE SET "
                    "current=excluded.current,status=excluded.status,timestamp=excluded.timestamp "
                    "WHERE excluded.status>achievements.status OR "
                    "(excluded.status=achievements.status AND excluded.current>=achievements.current "
                    "AND (achievements.timestamp=? OR excluded.timestamp!=?))",
                    (
                        actor,
                        uid,
                        row["id"],
                        row["current"],
                        row["status"],
                        row["timestamp"],
                        UNKNOWN_TIME,
                        UNKNOWN_TIME,
                    ),
                )
        return len({row["id"] for row in records} - before)

    def export(self, actor: str, uid: str) -> dict:
        """Produce portable UIAF v1.1 without credentials or QQ identifiers."""
        return {
            "info": {
                "export_app": "AstrBot-Miao",
                "export_app_version": "0.2.0",
                "uiaf_version": "v1.1",
                "export_timestamp": int(time.time()),
            },
            "list": self.records(actor, uid),
        }

    def reset(self, actor: str, uid: str):
        """Delete exactly the confirmed sender and UID, never other bindings."""
        with sqlite3.connect(self.path) as db:
            db.execute("DELETE FROM achievements WHERE actor=? AND uid=?", (actor, uid))


class AchievementCatalog:
    """Read Zolay's fixed catalog and original exclusions without network calls."""

    def __init__(self, runtime: Path):
        base = Path(runtime) / "plugins/achievements-plugin"
        raw = json.loads(
            (base / "resources/achievements/wonders_of_the_world.json").read_text(
                encoding="utf-8-sig"
            )
        )
        self.items = {
            int(row["id"]): row
            for row in raw["achievements"]
            if row["id"] not in DUPLICATE_IDS
        }
        source = (base / "apps/statistics.js").read_text(encoding="utf-8")
        exclusions = re.search(
            r"export const NO_INSTALLATION\s*=\s*\[([\s\S]*?)\]", source
        )
        if not exclusions:
            raise ValueError("成就资源版本不匹配，请更新受控资源。")
        # Strip comments so dates or numbers in comments never become IDs.
        block = re.sub(r"//[^\n]*|/\*[\s\S]*?\*/", "", exclusions[1])
        self.excluded = {int(ident) for ident in re.findall(r"\b\d+\b", block)}

    def search(self, text: str) -> list[dict]:
        """Support exact numeric IDs and case-insensitive name/description search."""
        query = text.strip().casefold()
        if query.isdigit():
            item = self.items.get(int(query))
            return [item] if item else []
        return [
            item
            for item in self.items.values()
            if query and query in (item["name"] + " " + item["desc"]).casefold()
        ]

    def completed(self, rows: list[dict]) -> set[int]:
        """Infer prerequisite completion without fabricating UIAF history entries."""
        done = {row["id"] for row in rows if row["status"] in {2, 3}}
        for ident in list(done):
            seen = set()
            while ident in self.items and ident not in seen:
                seen.add(ident)
                ident = self.items[ident].get("preStage")
                if not ident:
                    break
                done.add(ident)
        return done

    def missing(self, rows: list[dict]) -> list[dict]:
        """Show the first unfinished stage of each released achievement series."""
        done = self.completed(rows)
        return sorted(
            (
                item
                for ident, item in self.items.items()
                if ident not in done
                and ident not in self.excluded
                and (not item.get("preStage") or item["preStage"] in done)
            ),
            key=lambda item: (item.get("order", item["id"]), item["id"]),
        )

    def manual(self, ids: list[int]) -> list[dict]:
        """Record explicit user completion, leaving unknown progress/date unknown."""
        if not ids or len(ids) > 200 or any(ident not in self.items for ident in ids):
            raise ValueError("请提供本成就库中的有效 ID，可先用 #成就查询 搜索。")
        return [
            {"id": ident, "current": 0, "status": 3, "timestamp": UNKNOWN_TIME}
            for ident in set(ids)
        ]


class Achievements:
    """Route achievement commands and pin interactive input to its original UID."""

    def __init__(self, data: Path, runtime: Path, accounts: Accounts, engine, config):
        self.root, self.runtime = Path(data), Path(runtime)
        self.accounts, self.engine, self.config = accounts, engine, config
        self.store = AchievementStore(self.root / "achievements.sqlite3")
        self.pending: dict[tuple[str, str], tuple[str, str, float]] = {}
        self._catalog = None

    @property
    def catalog(self) -> AchievementCatalog:
        if self._catalog is None:
            self._catalog = AchievementCatalog(self.runtime)
        return self._catalog

    def matches(self, event: Incoming) -> bool:
        """Claim only achievement commands or this session's pending input."""
        key = (event.actor, event.group_id)
        pending = self.pending.get(key)
        if pending and pending[2] <= time.monotonic():
            self.pending.pop(key, None)
            pending = None
        return event.text.startswith("#成就") or bool(pending)

    async def handle(
        self,
        event: Incoming,
        reply: Callable[[object], Awaitable[object]],
        resolve_media=None,
    ) -> bool:
        """Use existing bindings and renderer; never request another user's login."""
        if not self.config.get("achievements_enabled", False) or not self.matches(
            event
        ):
            return False
        text = event.text.strip()
        key = (event.actor, event.group_id)
        # #成就查询 不需要账号；录入、查漏、导出都写你自己那份档案，@ 谁都不换对象。
        if re.fullmatch(r"#成就(?:帮助|help|说明)", text, re.I):
            await reply(
                "成就功能 · 原神天地万象\n"
                "#成就录入 80091（也可附带截图、录屏或椰羊/UIAF JSON）\n"
                "#成就导入 与 #成就录入 共用同一入口\n"
                "#成就查询 名称/简介/ID\n#成就查漏 1\n"
                "#成就导出\n#成就重置（需确认）\n"
                "截图和录屏复用椰羊识别；本地目录覆盖至原插件 6.2 数据，未知 ID 会保存在档案中。\n"
                "UIAF v1.1 导入/导出规范：" + SCHEMA
            )
            return True
        if re.fullmatch(r"#成就(?:配置|设置).*", text):
            if not event.is_master:
                await reply("成就配置需要主人权限。")
            else:
                await reply(
                    "成就配置已并入喵喵面板：截图、录屏、JSON 和手动录入分别可开关；"
                    "无需另一套配置或重启命令。"
                )
            return True
        if text == "#成就插件更新":
            await reply(
                "成就资料与喵喵扩展统一受控更新；当前来源版本可在 #米游扩展状态 查看。"
            )
            return True
        if re.match(r"^#成就(?:查询|搜索|查找)", text):
            query = re.sub(r"^#成就(?:查询|搜索|查找)\s*", "", text)
            if not query:
                await reply("用法：#成就查询 名称、简介或成就 ID。")
                return True
            rows = self.catalog.search(query)
            if not rows:
                await reply("当前天地万象资料中没有匹配的成就。")
                return True
            await self.card(event, rows, "成就查询", "", 1, reply)
            return True
        bound = self.accounts.selected(event.actor, "gs")
        if not bound:
            await reply("请先绑定原神 UID，或使用现有 #扫码登录 自动绑定。")
            return True
        uid = bound["uid"]
        pending = self.pending.get(key)
        # A pending confirmation/import always uses its captured UID. Switching
        # defaults midway cannot redirect a destructive operation or attachment.
        if pending and not text.startswith("#成就"):
            action, uid, _ = pending
            if action == "reset":
                if text not in {"确认", "#确认", "取消", "#取消"}:
                    return False
                self.pending.pop(key, None)
                if "取消" in text:
                    await reply("已取消重置。")
                elif self.accounts.selected(event.actor, "gs", uid):
                    self.store.reset(event.actor, uid)
                    await reply(f"已清空你自己的 UID {uid} 成就记录。")
                else:
                    await reply("原 UID 已解绑，本次重置已取消。")
                return True
            if text in {"取消", "#取消"}:
                self.pending.pop(key, None)
                await reply("已取消成就录入。")
                return True
            if text.startswith(("#", "*", "%", "\\")):
                return False
        if re.fullmatch(r"#成就(?:重置|重新配置|清空)", text):
            self.pending[key] = ("reset", uid, time.monotonic() + 12)
            await reply(
                f"将清空你自己的 UID {uid} 成就记录。12 秒内发送“确认”，或发送“取消”。"
            )
            return True
        if re.fullmatch(r"#成就导出(?:\s+UIAF)?", text, re.I):
            directory = export_directory(self.runtime, event.actor)
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"achievements-{uid}-{time.time_ns()}.json"
            path.write_text(
                json.dumps(
                    self.store.export(event.actor, uid), ensure_ascii=False, indent=2
                ),
                encoding="utf-8",
            )
            await reply(
                {
                    "type": "file",
                    "file": path.as_uri(),
                    "name": f"成就-{uid}-UIAF-v1.1.json",
                }
            )
            return True
        if re.fullmatch(r"#成就(?:查漏|统计)(?:\s*\d+)?", text):
            rows = self.store.records(event.actor, uid)
            if not rows:
                await reply(
                    "尚未录入成就；先发 #成就录入，并提供截图、JSON 或成就 ID。"
                )
                return True
            page = re.search(r"\d+$", text)
            missing = self.catalog.missing(rows)
            if not missing:
                await reply(
                    "当前资料库中的天地万象成就已全部完成。资料库不代表全部游戏成就。"
                )
            else:
                await self.card(
                    event, missing, "成就查漏", uid, int(page[0]) if page else 1, reply
                )
            return True
        importing = re.match(r"^#成就(?:录入|导入|识别|扫描|记录)\s*(.*)$", text)
        if not importing and not (pending and pending[0] == "import"):
            return False
        if not self.accounts.selected(event.actor, "gs", uid):
            self.pending.pop(key, None)
            await reply("原 UID 已解绑，成就录入已取消。")
            return True
        body = importing[1] if importing else text
        ids = re.findall(r"(?<!\d)\d{5,8}(?!\d)", body)
        media = [
            part
            for part in event.segments
            if part.get("type") in {"image", "video", "file"}
        ]
        try:
            if ids and not media:
                if not self.config.get("achievement_manual", True):
                    raise ValueError("手动成就录入已关闭。")
                records = self.catalog.manual([int(ident) for ident in ids])
            elif media or event.reply_id:
                if resolve_media:
                    media = await resolve_media(media)
                records = await self.read_media(event, media)
            elif importing:
                self.pending[key] = ("import", uid, time.monotonic() + 60)
                await reply(
                    f"60 秒内发送 UID {uid} 的成就截图、录屏、椰羊/UIAF JSON 或成就 ID；发“取消”结束。"
                )
                return True
            else:
                return False
            added = self.store.merge(event.actor, uid, records)
        except (ValueError, httpx.HTTPError, EngineError, TimeoutError) as error:
            message = (
                str(error)
                if isinstance(error, ValueError)
                else "成就材料暂时无法读取或识别；原记录保留，请稍后重试。"
            )
            await reply(message)
            return True
        self.pending.pop(key, None)
        await reply(
            f"已处理 {len(records)} 条成就记录，新增 {added} 条。用 #成就查漏 查看缺项。"
        )
        return True

    async def card(
        self,
        event: Incoming,
        rows: list[dict],
        title: str,
        uid: str,
        number: int,
        reply,
    ):
        """Reuse the upstream statistics template, sending only its image."""
        pages = max(1, math.ceil(len(rows) / 30))
        number = max(1, min(number, pages))
        selected = rows[(number - 1) * 30 : number * 30]
        result = await self.engine.request(
            "achievement_card",
            {
                "event": event.worker_payload(),
                "data": {
                    "uid": uid,
                    "user_id": event.user_id,
                    "name": event.sender_name,
                    "showTopInfo": False,
                    "title": title,
                    "page": {"records": selected},
                    "middleHeight": max(0, round(116.8 * len(selected)) - 280),
                    "pageInfo": f"{title} · 第 {number}/{pages} 页 · 共 {len(rows)} 条 · 原资料截至 6.2",
                },
            },
        )
        await reply(result)

    async def read_media(self, event: Incoming, media: list[dict]) -> list[dict]:
        """Download only original-event attachments with bounded size and lifetime."""
        if not media or len(media) > 12:
            raise ValueError("请提供 1—12 张截图，或一份成就 JSON/录屏。")
        kinds = {part["type"] for part in media}
        if kinds == {"file"} and len(media) == 1:
            if not self.config.get("achievement_json", True):
                raise ValueError("成就 JSON 导入已关闭。")
            payload = await self.download(media[0], LIMIT)
            return parse_uiaf(payload)
        if kinds not in ({"image"}, {"video"}) or (
            "video" in kinds and len(media) != 1
        ):
            raise ValueError("截图和录屏请分开发送；JSON 只接收一份。")
        video = "video" in kinds
        if not self.config.get(
            "achievement_video" if video else "achievement_images", True
        ):
            raise ValueError(
                "成就录屏识别已关闭。" if video else "成就截图识别已关闭。"
            )
        directory = export_directory(self.runtime, event.actor) / (
            "scan-" + str(time.time_ns())
        )
        directory.mkdir(parents=True, exist_ok=False)
        files = []
        try:
            for index, item in enumerate(media):
                payload = await self.download(
                    item, 64 * 1024 * 1024 if video else 8 * 1024 * 1024
                )
                path = directory / (str(index) + (".mp4" if video else ".png"))
                path.write_bytes(payload)
                files.append(str(path))
            result = await self.engine.request(
                "achievement_scan",
                {"event": event.worker_payload(), "files": files, "video": video},
                timeout=240,
            )
            return scan_records(result)
        finally:
            for path in directory.iterdir():
                path.unlink()
            directory.rmdir()

    @staticmethod
    async def download(item: dict, limit: int) -> bytes:
        """Read a server-provided attachment URL, never a URL typed in chat."""
        url = str(item.get("url") or "")
        if not url.startswith(("http://", "https://")):
            raise ValueError("这条消息的附件没有可下载地址，请重新发送材料。")
        chunks, size = [], 0
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise ValueError(
                            "成就材料过大；JSON/单张截图上限 8 MB，录屏上限 64 MB。"
                        )
                    chunks.append(chunk)
        if not size:
            raise ValueError("成就材料为空。")
        return b"".join(chunks)
