"""Normalize original platform messages without inventing sender identity.

Example:
    incoming = Incoming.from_event(event)
    packet = incoming.worker_payload()

Only the normalized Miao text changes; original text, IDs and game selection
remain available for privacy interception and platform callbacks.

Display account ids are masked before they reach the platform, in two places:

* the worker masks its own replies (worker/uid-mask.mjs) because it is the only
  place that resolved the id for that command;
* this file masks the plugin's native text at the one send boundary
  (``mask_chain``), using the account ids the local binding table already knows.

Neither place rescans digit runs. A blind 9/10 digit pattern (round 2) also
rewrote QQ numbers, message ids, timestamps and file names, and it turned the
copyable ``#删除面板<UID>`` caption into a dead command.
"""

from __future__ import annotations

import base64
import re
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname
from uuid import uuid4

from .accounts import actor_key
from .cards import mask_uid

SR_PREFIX = re.compile(r"^(?:崩坏星穹铁道|星穹铁道|星铁|星轨|穹轨|星穹|崩铁|铁道|\*)+")
ZZZ_PREFIX = re.compile(r"^(?:绝区零|绝区|%|％)+")

# 上游抽卡规则要求「喵喵」前缀（apps/gacha.js：喵喵(抽卡|角色|武器|光锥|常驻)+池?(记录|祈愿|分析)），
# 用户日常只写 #抽卡记录。这里按整条命令精确补齐：字典取值等价 fullmatch，所以
# #抽卡记录状态、#抽卡文件、#导入抽卡记录 这些更长的命令不会被改写。
GACHA_ALIASES = {
    "#抽卡记录": "#喵喵抽卡记录",
    "#抽卡统计": "#喵喵抽卡统计",
    "#抽卡分析": "#喵喵抽卡分析",
    "#角色记录": "#喵喵角色记录",
    "#武器记录": "#喵喵武器记录",
    "#常驻记录": "#喵喵常驻记录",
    "#光锥记录": "#喵喵光锥记录",
    "#星铁抽卡记录": "#星铁喵喵抽卡记录",
}

# 幽境只报单人成绩：上游处理器默认按「单人/多人取较优」挑，派发前补成显式单人。
SINGLE_CHALLENGE = re.compile(
    r"^#(?P<head>(?:喵喵)?(?:本期|上期)?(?:幽境|危战|幽境危战))"
    r"(?P<mode>单人|单挑|组队|多人|合作)?(?P<data>数据)?$"
)


def single_challenge(text: str) -> str:
    """Rewrite a 幽境 command so the upstream handler reports the single record.

    ``#幽境`` → ``#幽境单人``；已经写了 ``多人``/``组队`` 的保持原样，用户明确点名
    的模式不替他改。只改派发给 worker 的那一份文本，原生文字与榜单各管各的。

    Args:
        text: Normalized command text (already carries its ``#``).

    Returns:
        The command text to hand to the worker.
    """
    match = SINGLE_CHALLENGE.match(text.strip())
    if match is None or match.group("mode"):
        return text
    return f"#{match.group('head')}单人{match.group('data') or ''}"


def game_text(text: str) -> tuple[str, str]:
    """Normalize game prefixes to the upstream command contract.

    Args:
        text: Original plain message text.

    Returns:
        The game key and normalized command text.
    """
    text = text.strip()
    # An explicit hash command is a game-help alias, not ordinary conversation.
    # 三个别名只在这里定义一次，别处不要再抄一份。
    if text in {"#帮助", "#米游帮助", "#米游功能"}:
        return "gs", "#喵喵帮助"
    body = text[1:] if text.startswith("#") else text
    game = "gs"
    sr, zzz = SR_PREFIX.match(body), ZZZ_PREFIX.match(body)      # 前缀折算：#星铁… / #绝区零…
    if sr:
        game, text = "sr", "#星铁" + body[sr.end() :]
    elif zzz:
        game, text = "zzz", "#绝区零" + body[zzz.end() :]
    return game, GACHA_ALIASES.get(text, text)                   # 抽卡短写补成上游认的 #喵喵…


@dataclass(frozen=True)
class Incoming:
    """Keep original identities immutable throughout the worker call."""

    platform: str
    self_id: str
    user_id: str
    group_id: str
    message_id: str
    original_text: str
    text: str
    game: str
    actor: str
    sender_name: str = ""
    is_master: bool = False
    is_admin: bool = False
    private: bool = False
    event_type: str = "message"
    target_id: str = ""
    reply_id: str = ""
    mentions: tuple[str, ...] = ()
    segments: tuple[dict, ...] = ()
    token: str = field(default_factory=lambda: uuid4().hex)

    @classmethod
    def from_event(cls, event):
        """Read original AstrBot components and OneBot notice fields.

        Args:
            event: The actual AstrBot event, before automatic wake mutations.

        Returns:
            An immutable incoming message with a new per-request token.
        """
        platform = str(event.get_platform_id())
        bot = str(event.get_self_id())
        user = str(event.get_sender_id())
        group = str(event.get_group_id() or "")
        raw = getattr(event.message_obj, "raw_message", {}) or {}
        segments, mentions, texts = [], [], []
        reply_id = ""
        for part in event.get_messages():
            kind = type(part).__name__.lower()
            if kind == "at":
                target = str(part.qq)
                mentions.append(target)
                segments.append({"type": "at", "qq": target})
            elif kind == "reply":
                reply_id = str(part.id)
                segments.append({"type": "reply", "id": reply_id})
            elif kind == "image":
                url = str(part.url or part.file or "")
                segments.extend(
                    miao_segments(
                        [
                            {
                                "type": "image",
                                "data": {
                                    "url": url,
                                    "file": str(part.file or "image.png"),
                                },
                            }
                        ]
                    )
                )
            elif kind == "plain":
                segments.append({"type": "text", "text": str(part.text)})
                texts.append(str(part.text))
            elif kind == "video":
                url = str(getattr(part, "url", "") or getattr(part, "file", "") or "")
                segments.append(
                    {
                        "type": "video",
                        "url": url if urlparse(url).scheme in {"http", "https"} else "",
                    }
                )
            elif kind == "file":
                url = str(getattr(part, "url", "") or "")
                segments.append(
                    {
                        "type": "file",
                        "id": str(getattr(part, "file_id", "") or ""),
                        "name": str(getattr(part, "name", "") or ""),
                        "url": url if urlparse(url).scheme in {"http", "https"} else "",
                    }
                )
        # AstrBot renders a mention back into message_str as " @昵称(12345) ", so
        # "@群友 #火神面板" would arrive as "@群友(12345) #火神面板" and no command
        # pattern would match. The command is the plain segments only; the mention
        # itself stays in `mentions`/`segments` for target resolution.
        command = "".join(texts)
        # original_text keeps the raw text for credential-leak interception.
        original = str(event.message_str or "")
        game, text = game_text(command)
        post_type = raw.get("post_type", "message")
        poke = post_type == "notice" and raw.get("sub_type") == "poke"
        return cls(
            platform=platform,
            self_id=bot,
            user_id=str(raw.get("operator_id") or user) if poke else user,
            group_id=group,
            message_id=str(event.message_obj.message_id or ""),
            original_text=original,
            text=text,
            game=game,
            actor=actor_key(
                platform, bot, str(raw.get("operator_id") or user) if poke else user
            ),
            sender_name=str(event.get_sender_name() or ""),
            is_master=bool(event.is_admin()),
            is_admin=raw.get("sender", {}).get("role") in {"admin", "owner"},
            private=event.is_private_chat(),
            event_type="poke" if poke else post_type,
            target_id=str(raw.get("target_id", "")),
            reply_id=reply_id,
            mentions=tuple(mentions),
            segments=tuple(segments),
        )

    def worker_payload(self) -> dict:
        """Return serializable data without a raw event object or credentials."""
        return asdict(self)

    def mentioned_user(self) -> str:
        """Return the other member this message @s, or an empty string.

        Mentioning yourself, the bot or everyone is not a target: those spellings
        keep the command on the sender. Commands about one person's game account
        read this to decide whose account the answer describes.

        Returns:
            The first mentioned QQ number that is neither the sender nor the bot.
        """
        for user in self.mentions:
            if user not in {self.user_id, self.self_id, "all"}:
                return user
        return ""

    def actor_of(self, user: str) -> str:
        """Return the account key that belongs to one member of this chat.

        Args:
            user: QQ number of a member in the same conversation.

        Returns:
            The owner scope used by Accounts for that member.
        """
        return actor_key(self.platform, self.self_id, user)


def at_reply(user: str, text: str) -> list[dict]:
    """Build a short reply that first names the member it talks about.

    Args:
        user: QQ number that the sentence describes.
        text: Sentence to send right after the mention.

    Returns:
        Typed segments accepted by ``onebot_segments`` and ``game_chain``.
    """
    return [
        {"type": "at", "qq": str(user)},  # name the person, not a bare number
        {"type": "text", "text": text},  # the adapter inserts the space after an At
    ]


@lru_cache(maxsize=8)
def _known_uid_pattern(uids: tuple[str, ...]) -> re.Pattern:
    """Compile one exact-match alternation of account ids, longest first.

    Cached per id tuple: every reply reuses the same pattern. Longest first so a
    shorter id can never win inside a longer one.
    """
    ordered = sorted(uids, key=len, reverse=True)                       # 长的先匹配，避免前缀吞掉
    body = "|".join(re.escape(uid) for uid in ordered)                 # 只用字面量，不解释正则元字符
    return re.compile(rf"(?<![0-9])(?:{body})(?![0-9])")               # 数字边界：不切开发票号/时间戳


def mask_known(text: str, uids) -> str:
    """Mask exact account ids this install already knows, and nothing else.

    Args:
        text: Display text that may print an account id.
        uids: Account ids from the local binding table (never a digit-run scan).

    Returns:
        The same text with those exact ids replaced by ``cards.mask_uid``.
    """
    known = tuple(sorted({str(uid) for uid in uids if str(uid)}))       # 去重排序后当缓存键
    if not text or not known:                                         # 没有已知 id 就原样返回
        return text
    return _known_uid_pattern(known).sub(
        lambda match: mask_uid(match.group(0)), str(text)
    )


def mask_chain(chain, uids):
    """Mask display text inside a built MessageChain and leave identities alone.

    ``Plain.text`` is the only display surface. An At target, a forwarded node's
    QQ identity, an image path and an uploaded file name are transport facts and
    stay byte-identical, or the reply would be misrouted.

    Args:
        chain: ``MessageChain`` returned by :func:`game_chain`.
        uids: Account ids the binding table knows.

    Returns:
        The same chain, with its text components masked in place.
    """
    def walk(components):
        for component in components:
            text = getattr(component, "text", None)
            if isinstance(text, str):                                  # Plain：唯一该改的显示文字
                component.text = mask_known(text, uids)
            for name in ("content", "nodes"):                          # 转发节点：正文还是显示文字
                children = getattr(component, name, None)
                if isinstance(children, (list, tuple)):
                    walk(children)
    walk(getattr(chain, "chain", []))
    return chain


def miao_segments(segments) -> list[dict]:
    """Flatten OneBot message components to the original Miao input shape.

    Local transport paths are not exposed as image URLs. Image names are reduced
    to a basename because the upstream upload handler uses them as filenames.
    """
    if not isinstance(segments, (list, tuple)):
        return []
    result = []
    for segment in segments[:500]:
        if not isinstance(segment, dict):
            continue
        kind = segment.get("type")
        data = segment.get("data", segment)
        if not isinstance(data, dict):
            continue
        if kind == "text":
            result.append({"type": "text", "text": str(data.get("text", ""))})
        elif kind == "image":
            url = str(data.get("url") or data.get("file") or "")
            if urlparse(url).scheme not in {"http", "https"}:
                continue
            filename = (
                str(data.get("file") or "image.png").replace("\\", "/").split("/")[-1]
            )
            filename = filename.split("?")[0]
            filename = re.sub(r"[^\w.\-]", "_", filename)[:160]
            result.append(
                {"type": "image", "url": url, "file": filename or "image.png"}
            )
        elif kind in {"at", "reply", "forward"}:
            key = "qq" if kind == "at" else "id"
            result.append({"type": kind, key: str(data.get(key, ""))})
    return result


def button_fallback(rows) -> list[dict]:
    """Turn upstream button rows into text a QQ user can copy and send.

    QQ has no native version of these rows, so the commands are printed instead.
    Upstream carries both a display ``text`` and an executable callback/input/link,
    and the worker has already masked the label. This converter keeps the command
    itself byte-identical; the send boundary (``mask_chain``) masks it as display
    text like every other string, and the worker turns a copied masked id back
    into the real one (``worker/uid-mask.mjs: resolveMaskedUids``). Keeping the
    raw command here would leak the id on a platform without buttons.

    Args:
        rows: Button rows exactly as the worker produced them.

    Returns:
        One text segment, or an empty list when no button carries a command.
    """
    lines = []
    for row in rows:
        buttons = row if isinstance(row, list) else [row]   # 上游两种写法：整行是列表，或直接一个按钮
        for button in buttons:
            if not isinstance(button, dict):
                continue
            command = button.get("callback") or button.get("input") or button.get("link")
            if not command:
                continue
            command = str(command)
            label = str(button.get("text") or button.get("label") or "").strip()
            lines.append(f"{label}： {command}" if label and label != command else command)
    if not lines:
        return []
    return [{"type": "text", "data": {"text": "\n" + " · ".join(dict.fromkeys(lines))}}]


def onebot_segments(value, root: Path) -> list[dict]:
    """Convert typed game output without interpreting embedded CQ text.

    Args:
        value: Typed worker message or nested sequence of messages.
        root: The owned runtime; local media must stay inside it.

    Returns:
        OneBot JSON segments, with local images encoded for remote SL access.

    Raises:
        ValueError: If a media path escapes the owned runtime or a type is unknown.
    """
    if value is None or value is False:
        return []
    if isinstance(value, str):
        # Display text. The worker already masked the account id it resolved; only
        # it knows that id. Rescanning digit runs here (round 2) also rewrote QQ
        # numbers, message ids, timestamps and file names.
        return [{"type": "text", "data": {"text": value}}]
    if isinstance(value, (tuple, list)):
        parts = [(item, onebot_segments(item, root)) for item in value]
        image_reply = any(
            segment["type"] == "image" for _, segments in parts for segment in segments
        )
        # QQ has no native version of the upstream button rows. Do not turn
        # those rows into command captions next to rendered game images.
        return [
            segment
            for item, segments in parts
            if not (
                image_reply and isinstance(item, dict) and item.get("type") == "buttons"
            )
            for segment in segments
        ]
    if not isinstance(value, dict):
        raise ValueError("Invalid game output")
    kind = value.get("type")
    if kind == "text":
        return onebot_segments(str(value.get("text", "")), root)
    if kind == "at":
        return [{"type": "at", "data": {"qq": str(value["qq"])}}]
    if kind == "buttons":
        return button_fallback(value.get("rows", []))
    if kind == "image":
        file = str(value.get("file", ""))
        if file.startswith(("http://", "https://", "base64://")):
            return [{"type": "image", "data": {"file": file}}]
        path = (
            Path(url2pathname(urlparse(file).path))
            if file.startswith("file://")
            else Path(file)
        )
        path = path.resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            raise ValueError("Game image escapes the runtime")
        if path.stat().st_size > 24 * 1024 * 1024:
            raise ValueError("Game image exceeds the size limit")
        encoded = base64.b64encode(path.read_bytes()).decode()
        return [{"type": "image", "data": {"file": "base64://" + encoded}}]
    if kind == "file":
        file = str(value.get("file", ""))
        path = (
            Path(url2pathname(urlparse(file).path))
            if file.startswith("file://")
            else Path(file)
        )
        path = path.resolve()
        if (
            not path.is_relative_to(root.resolve() / "output" / "exports")
            or not path.is_file()
            or path.suffix != ".json"
        ):
            raise ValueError("Game export escapes the owned output")
        return [
            {
                "type": "file",
                "data": {
                    "file": path.as_uri(),
                    "name": str(value.get("name") or path.name),
                },
            }
        ]
    if kind == "forward":
        return [
            {
                "type": "node",
                "data": {
                    "user_id": str(node.get("user_id") or node.get("uin") or "0"),
                    "nickname": str(node.get("nickname") or node.get("name") or "喵喵"),
                    "content": onebot_segments(
                        node.get("message", node.get("content", [])), root
                    ),
                },
            }
            for node in value.get("nodes", [])
        ]
    raise ValueError("Unsupported game output type")


def game_chain(value, root: Path):
    """Build real native components so final send guards see the actual content.

    Args:
        value: Typed worker output.
        root: Owned runtime media root.

    Returns:
        A native AstrBot MessageChain without CHAT formatting metadata.
    """
    from astrbot.api.message_components import At, File, Image, Node, Plain
    from astrbot.core.message.message_event_result import MessageChain

    def component(segment):
        kind, data = segment["type"], segment["data"]
        if kind == "text":
            return Plain(data["text"], convert=False)
        if kind == "image":
            return Image(file=data["file"])
        if kind == "at":
            return At(qq=data["qq"])
        if kind == "file":
            return File(name=data["name"], file=data["file"])
        return Node(
            content=[component(child) for child in data["content"]],
            uin=data["user_id"],
            name=data["nickname"],
        )

    chain = MessageChain(
        [component(segment) for segment in onebot_segments(value, root)]
    )
    chain._reply_policy_prepared = True
    return chain
