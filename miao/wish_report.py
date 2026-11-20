"""Serve the sender's Genshin history card. Call WishReports(...).handle(incoming, reply) from Records."""

import base64
import json
import re
import zlib

from .engine import EngineError

COMMAND = re.compile(
    r"#(?:原神)?(?:喵喵)?"
    r"(?P<head>全量抽卡|抽卡|抽奖|角色|武器|常驻|集录|新手|up|全部)池?"
    r"(?P<full>全部|全量)?(?:记录|祈愿|分析|统计)"
    r"(?:\s*(?P<uid>\d{8,10}))?(?:\s*第\s*(?P<page>[1-9]\d{0,4})\s*页)?",
    re.IGNORECASE,
)
MODE = re.compile(r"#(?:原神)?(?:开启|关闭)全量抽卡记录")
POOLS = {"角色": "301", "up": "301", "武器": "302", "常驻": "200", "集录": "500", "新手": "100"}


class WishReports:
    """Render an owned archive and remember the sender's preferred display window."""

    def __init__(self, accounts, wishes, engine):
        self.accounts = accounts
        self.wishes = wishes
        self.engine = engine

    async def handle(self, event, reply, *, refresh=None) -> bool:
        """Handle original and legacy spellings with one permission and rendering path."""
        if event.game != "gs":
            return False
        text = event.text.strip()
        if MODE.fullmatch(text):
            full = "开启" in text
            self.wishes.set_report_full(event.actor, full)
            await reply("原神抽卡记录将显示全部已保存历史。" if full else "原神抽卡记录将显示近一年已保存历史。")
            return True
        command = COMMAND.fullmatch(text)
        if not command:
            return False
        if refresh and text in {"#抽卡记录", "#喵喵抽卡记录", "#原神抽卡记录"}:
            await refresh(event)
        head = command["head"].lower()
        await self.show(
            event, reply, uid=command["uid"], only=POOLS.get(head),
            full=bool(command["full"]) or head in {"全部", "全量抽卡"},
            page=int(command["page"] or "1"),
        )
        return True

    async def show(self, event, reply, *, uid=None, only=None, full=False, page=1):
        """Use the same owned account for queries and the image sent after an update."""
        selected = self.accounts.selected(event.actor, "gs", uid)
        if not selected or (uid and selected["uid"] != uid):
            await reply("请先绑定要查询的原神 UID。")
            return
        uid = selected["uid"]
        archive = self.wishes.export(event.actor, game="gs", uid=uid)
        histories = archive.get("hk4e", [])
        if not histories or not histories[0]["list"]:
            await reply("该账号尚无本地祈愿记录。可用 #更新抽卡记录 获取游戏记录，或私聊附 UIGF 文件发送 #导入抽卡记录。")
            return
        account = histories[0]
        # 只把出图需要的字段交给 worker。压缩后长历史也能通过单行协议。
        rows = [
            [row["id"], row["gacha_type"], row["time"], row["item_id"], row.get("rank_type", ""),
             row.get("name", "")[:150] if row.get("rank_type") in ("", "5", None) else ""]
            for row in account["list"]
        ]
        packed = zlib.compress(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode())
        try:
            result = await self.engine.request("wish_report", {
                "uid": uid, "rows": base64.b64encode(packed).decode(),
                "timezone": account["timezone"], "only": only, "page": page,
                "full": full or self.wishes.report_full(event.actor),
            })
        except (EngineError, OSError, TimeoutError):
            await reply("祈愿统计暂时无法生成。可用 #抽卡记录状态 查看本地存档条数。")
            return
        if result.get("empty"):
            await reply("所选时间范围或卡池没有祈愿记录。可用 #全部记录 查看该账号全部已存历史。")
            return
        if not result.get("text"):
            await reply(f"祈愿记录只有 {result['pages']} 页。")
            return
        image = result.get("image")
        if image:
            try:
                await reply(image)
                return
            except Exception:
                pass  # QQ 图片发送失败时，仍可读到本次统计。
        await reply(result["text"])
