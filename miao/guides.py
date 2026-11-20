"""Character guide source selection, as text, without inventing missing posts.

# 攻略帮助 / 设置默认攻略 / 设置默认攻略1 / 攻略
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
from pathlib import Path

import httpx

COLLECTION_URL = "https://bbs-api.mihoyo.com/post/wapi/getPostFullInCollection"
CHANNELS = {"gs": "ys", "sr": "sr", "zzz": "zzz"}
SOURCES = (
    {"name": "西风驿站", "collections": (2319292, 2319293, 2319295, 2319296, 2319299, 2319294, 2319298, 642956)},
    {"name": "原神观测枢", "collections": (813033,)},
    {"name": "派蒙喵喵屋", "collections": (341284,)},
    {"name": "OH是姜姜呀", "collections": (341523,)},
    {"name": "曉K", "collections": (1582613,)},
    {"name": "坤易", "collections": (22148,)},
    {"name": "婧枫赛赛", "collections": (1812949,)},
)
TRAVELER_ALIASES = {"旅行者", "荧", "空", "主角"}
TRAVELER_FORMS = ("风主", "岩主", "雷主", "草主", "水主")
HELP_TEXT = (
    "攻略帮助:\n"
    "#心海攻略[1234567]\n"
    "#更新早柚攻略[1234567]\n"
    "#设置默认攻略[1234567]\n"
    "示例: 心海攻略4\n\n"
    "攻略来源:\n"
    "1\u2014\u2014西风驿站\n"
    "2\u2014\u2014原神观测枢\n"
    "3\u2014\u2014派蒙喵喵屋\n"
    "4\u2014\u2014OH是姜姜呀\n"
    "5\u2014\u2014曉K\n"
    "6\u2014\u2014坤易\n"
    "7\u2014\u2014婧枫赛赛(角色配队一图流)"
)
HELP_CMD = re.compile(r"^#?(?:攻略帮助|攻略说明|攻略)$")
SETTING = re.compile(r"^#?设置默认攻略([1-7])?$")
QUERY = re.compile(r"^#?(?:更新)?(\S+)攻略([1-7])?$")
EXCERPT_LIMIT = 300


class GuideError(ValueError):
    def __init__(self, code=None):
        self.code = code
        super().__init__("暂无攻略数据，请稍后再试。")


def plain(value: str) -> str:
    return html.unescape(re.sub(r"<[^>]*>", "", str(value))).strip()


async def request(url: str, params: dict) -> dict:
    async with httpx.AsyncClient(
        timeout=20,
        headers={"Referer": "https://www.miyoushe.com/", "x-rpc-client_type": "2"},
    ) as client:
        response = await client.get(url, params=params)
        response.raise_for_status()
        body = response.json()
    if body.get("retcode") not in (0, None):
        raise GuideError(body.get("retcode"))
    return body.get("data") or {}


def source_entry(index: int):
    if 1 <= index <= len(SOURCES):
        return SOURCES[index - 1]
    return None


def first_excerpt(text: str) -> str:
    paragraph = re.split(r"\n\s*\n", (text or "").strip(), maxsplit=1)[0].strip()
    if len(paragraph) > EXCERPT_LIMIT:
        return paragraph[:EXCERPT_LIMIT] + "\u2026"
    return paragraph


def match_post(name: str, source_index: int, payload: dict):
    """Return the first official post that actually names the character."""
    for row in payload.get("posts") or []:
        post = row.get("post", row)
        if not isinstance(post, dict):
            continue
        subject = plain(post.get("subject") or "")
        raw = str(post.get("structured_content") or post.get("content") or "")
        content = plain(raw)
        if source_index == 4:
            hit = name + "\u3011" in raw or name in subject or name in content
        else:
            hit = name in subject
        if not hit:
            continue
        ident = str(post.get("post_id") or "")
        if not ident.isdigit():
            continue
        return {"id": ident, "title": subject or name, "excerpt": first_excerpt(content)}
    return None


def format_guide(game: str, name: str, source_index: int, post: dict) -> str:
    source = source_entry(source_index)["name"]
    url = f"https://www.miyoushe.com/{CHANNELS.get(game, 'ys')}/article/{post['id']}"
    lines = [f"{name}攻略（{source}）", post["title"]]
    if post.get("excerpt"):
        lines.append(post["excerpt"])
    lines.append(url)
    return "\n".join(lines)


async def fetch_guide(game: str, name: str, source_index: int) -> str:
    entry = source_entry(source_index)
    if not entry:
        raise GuideError()
    found = None
    saw_payload = False
    for collection in entry["collections"]:
        body = await request(
            COLLECTION_URL,
            {"gids": 2, "order_type": 2, "collection_id": collection},
        )
        saw_payload = True
        found = match_post(name, source_index, body)
        if found:
            break
    if not saw_payload:
        raise GuideError()
    if not found:
        return (
            f"暂无{name}攻略（{entry['name']}）\n"
            f"请尝试其他的攻略来源查询\n"
            f"#攻略帮助，查看说明"
        )
    return format_guide(game, name, source_index, found)


class Guides:
    def __init__(self, path: Path):
        self.path = Path(path)
        with sqlite3.connect(self.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS guide_prefs(scope TEXT PRIMARY KEY, source INTEGER)"
            )

    def _scope(self, event, *, group: bool) -> str:
        payload = {"platform": event.platform, "bot": event.self_id}
        if group and event.group_id:
            payload["group"] = event.group_id
        else:
            payload["user"] = event.user_id
        return json.dumps(payload, sort_keys=True)

    def saved_source(self, event):
        with sqlite3.connect(self.path) as db:
            if event.group_id:
                row = db.execute(
                    "SELECT source FROM guide_prefs WHERE scope=?",
                    (self._scope(event, group=True),),
                ).fetchone()
                if row:
                    return int(row[0])
            row = db.execute(
                "SELECT source FROM guide_prefs WHERE scope=?",
                (self._scope(event, group=False),),
            ).fetchone()
        return int(row[0]) if row else None

    def save_source(self, event, source: int) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute(
                "INSERT OR REPLACE INTO guide_prefs VALUES(?, ?)",
                (self._scope(event, group=bool(event.group_id)), source),
            )

    async def handle(self, event, reply) -> bool:
        raw = event.text.strip()
        text = re.sub(r"^#(?:原神|星铁|绝区零)", "#", raw) if raw.startswith("#") else raw
        if HELP_CMD.fullmatch(text):
            await reply(HELP_TEXT)
            return True
        setting = SETTING.fullmatch(text)
        if setting:
            if event.group_id and not (event.is_master or event.is_admin):
                await reply("群内设置默认攻略需要群管理员或主人权限；个人偏好可以私聊设置。")
                return True
            number = setting[1]
            if not number:
                await reply("默认攻略设置方式为: \n#设置默认攻略[1234567] \n 请增加数字1-7其中一个")
                return True
            self.save_source(event, int(number))
            await reply("默认攻略已设置为: " + number)
            return True
        query = QUERY.fullmatch(text)
        if not query:
            return False
        name, number = query.groups()
        if name in {"设置默认", "攻略帮助", "攻略说明"}:
            return False
        if number:
            source = int(number)
        else:
            source = self.saved_source(event)
            if source is None:
                return False
        if name in TRAVELER_ALIASES:
            await reply("请选择：" + "、".join(f"{item}攻略{source}" for item in TRAVELER_FORMS))
            return True
        try:
            await reply(await fetch_guide(event.game, name, source))
        except (httpx.HTTPError, ValueError):
            await reply("暂无攻略数据，请稍后再试。")
        return True
