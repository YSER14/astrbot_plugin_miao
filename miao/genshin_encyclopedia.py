"""Route explicit Genshin encyclopedia commands to the original plugin bridge.

Example: await GenshinEncyclopedia(runtime, engine).handle(incoming, reply)
"""

import re

from .engine import EngineError


# Keep the generic upstream Atlas and Bookdex title rules within encyclopedia commands.
ATLAS = re.compile(
    r"^#(?:原魔.*(?:生命值|攻击力).*|\S{1,40}(?:生命值|攻击力)|"
    r"原魔|敌人图鉴|武器索引|圣遗物(?:索引|图鉴)?|七圣(?:召唤|卡牌图鉴)|"
    r"(?:原魔|七圣|圣遗物)图鉴\s*\S.{0,40}|\S{1,40}(?:图鉴|牌))$"
)
NANOKA = re.compile(r"^#(?:(?:查询图鉴|查看图鉴|查看精[1-5])\s*\S.{0,60}|查看最新更新)$")
BOOKDEX = re.compile(
    r"^#(?:(?:书角图鉴帮助|书籍图鉴帮助|bookdex帮助|书籍帮助\d*|"
    r"(?:角色故事|语音|剧情|地图文本|角色逸闻|武器故事|圣遗物故事|圣遗物|武器)帮助)|"
    r"(?:书籍搜索|搜书|角色故事搜索|圣遗物(?:故事)?搜索|武器搜索|语音搜索|剧情搜索|"
    r"地图文本搜索|角色逸闻搜索|原神百科搜索)\s*\S.{0,60}|"
    r"\S.{0,60}(?:书籍(?:文本|图片)?|故事(?:详情)?(?:文本|图片)?|"
    r"语音(?:文本|图片)|(?:剧情|地图文本|角色逸闻)(?:文本|图片)?|圣遗物(?:文本|图片)))$"
)
PICK = re.compile(r"^[#＃]?[0-9０-９]{1,4}\s*(?:文本|图片|语音)?$")


class GenshinEncyclopedia:
    def __init__(self, runtime, engine):
        self.runtime = runtime
        self.engine = engine

    async def handle(self, incoming, reply):
        """Claim only matching replies and commands for this game."""
        if incoming.game != "gs" or incoming.event_type != "message":
            return False
        message = incoming.text
        if NANOKA.fullmatch(message):
            source, timeout = "nanoka", 90
        elif BOOKDEX.fullmatch(message):
            source, timeout = "bookdex", 35
        elif ATLAS.fullmatch(message):
            source, timeout = "atlas", 22
        elif incoming.reply_id and PICK.fullmatch(message):
            source, timeout = "pick", 25
        else:
            return False
        try:
            result = await self.engine.request(
                "genshin_encyclopedia",
                {"event": incoming.worker_payload(), "source": source},
                timeout=timeout,
            )
        except (EngineError, TimeoutError):
            if source == "pick":
                return False
            await reply("原神图鉴资料暂时不可用，请稍后重试。")
            return True
        return bool(result and result.get("handled"))
