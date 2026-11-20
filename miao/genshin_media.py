"""运行原神小游戏和媒体查询的 AstrBot 命令入口。

例如 #刷圣遗物绝缘、#命座猜角色、#原神角色语音 刻晴 1日语、#米游社cos。
游戏状态与内容由固定的原版模块处理，Python 只做路由和回复。
"""

from __future__ import annotations

import logging
import re
from time import monotonic

from .engine import EngineError

LOGGER = logging.getLogger("astrbot.miao.genshin_media")
ARTIFACT = re.compile(
    r"#(?:刷圣遗物.{0,32}|(?:一键)?强化圣遗物[一二三四五六七八九十0-9+到至级]{0,10}"
    r"|(?:保存|删除)圣遗物[一二三四五六七八九十0-9]{0,8}"
    r"|查看(?:副本别名|圣遗物别名|上次圣遗物|圣遗物(?:第[一二三四五六七八九十0-9]{1,5}页)?)"
    r"|小叶(?:插件)?设置[^\s]{0,36})"
)
GUESS_BEGIN = re.compile(
    r"#(?:猜角色帮助|[命天]座猜角色(?:简单|普通|困难)?|天赋猜角色(?:简单|普通|困难)?"
    r"|料理猜角色(?:简单|普通|困难)?|猜生日贺图"
    r"|碎碎冰猜(?:立绘|角色)\s*\d{0,3}|(?:像素|多语言|剪影)猜角色"
    r"|猜(?:头像(?:侧脸)?|角色(?:困难|地狱|小名片|名片)?|立绘))"
)
GUESS_CONTROL = re.compile(r"#(?:提示|看答案|结束(?:猜)?(?:角色|头像)?)")
GUESS_ANSWER = re.compile(r"[A-Za-z0-9\u3400-\u9fff·・]{1,20}")
VOICE = re.compile(
    r"#(?:原神角色语音\s+(?P<explicit>[\w·・]{1,16})\s*"
    r"|(?P<role>[\w·・]{1,16})语音(?=\s*(?:列表|第|\d)))"
    r"\s*(?:(?:列表)?(?:第(?P<page>[1-9]\d?)页)?|(?P<number>[1-9]\d{0,2})\s*"
    r"(?P<language>中文|汉语|日语|日文|英语|英文|韩语|韩文)?)"
)
LANGUAGES = {
    "中文": "cn", "汉语": "cn", "日语": "jp", "日文": "jp",
    "英语": "en", "英文": "en", "韩语": "kr", "韩文": "kr",
}


class GenshinMedia:
    """Dispatch only explicit media or a short answer in an active guess round."""

    def __init__(self, runtime, engine):
        self.runtime = runtime
        self.engine = engine
        self.guessing: dict[tuple[str, str, str], float] = {}

    async def handle(self, incoming, reply) -> bool:
        """Pass the real bot, group and actor to the original plugin adapter."""
        if incoming.game != "gs" or incoming.event_type != "message":
            return False
        text = incoming.text.strip()
        room = (incoming.platform, incoming.self_id, incoming.group_id)
        now = monotonic()
        guesses = self.guessing
        for expired in [key for key, deadline in guesses.items() if deadline <= now]:
            guesses.pop(expired, None)
        explicit_guess = text.startswith("#猜原神 ")
        voice = VOICE.fullmatch(text)
        if ARTIFACT.fullmatch(text):
            action = "artifacts"
        elif GUESS_BEGIN.fullmatch(text) or explicit_guess or (
            room in guesses and (GUESS_CONTROL.fullmatch(text) or GUESS_ANSWER.fullmatch(text))
        ):
            action = "guess"
            if explicit_guess:
                text = text.removeprefix("#猜原神 ").strip()
        elif voice:
            action = "voice"
        elif text.lower() in {"#cos", "#米游社cos", "#原神cos", "#随机cos"}:
            action = "cos"
        else:
            return False
        if not (self.runtime / "plugins/genshin-media/sources.json").is_file():
            return False
        params = {"action": action, "event": incoming.worker_payload(), "text": text}
        if voice:
            params.update(
                name=voice["explicit"] or voice["role"],
                number=int(voice["number"] or 0),
                page=int(voice["page"] or 1),
                language=LANGUAGES.get(voice["language"], "cn"),
            )
        try:
            result = await self.engine.request("genshinMedia", params, timeout=100 if action == "artifacts" else 35)
        except (EngineError, TimeoutError) as error:
            LOGGER.warning("Genshin media %s unavailable: %s", action, type(error).__name__)
            label = {"artifacts": "圣遗物模拟", "guess": "猜角色", "voice": "角色语音", "cos": "米游社 COS"}[action]
            await reply(f"{label}暂时不可用，请稍后再试。")
            return True
        if action == "guess":
            remaining = result["remaining"]
            if remaining:
                guesses[room] = monotonic() + remaining
            else:
                guesses.pop(room, None)
        for message in result["replies"]:
            await reply(message)
        if explicit_guess and not result["replies"]:
            await reply("当前没有可作答的题目，或没有认出这个角色名。")
            return True
        return bool(result["replies"])
