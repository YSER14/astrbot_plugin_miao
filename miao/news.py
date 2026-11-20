"""Official game news, community post search and bounded post previews.

News.handle(incoming, reply) provides #公告, #资讯, #公告2, #资讯2, #米游搜索,
#米游帖子 and #资源预估 without reading game credentials.
# 公告2 / 资讯2 / 资源预估 / 版本资源预估
"""

from __future__ import annotations

import html
import json
import re
from urllib.parse import urlparse

import httpx

GIDS = {"gs": 2, "sr": 6, "zzz": 8}
CHANNELS = {"gs": "ys", "sr": "sr", "zzz": "zzz"}
NEWS_URL = "https://bbs-api-static.miyoushe.com/painter/wapi/getNewsList"
SEARCH_URL = "https://bbs-api.miyoushe.com/post/wapi/searchPosts"
POST_URL = "https://bbs-api.miyoushe.com/post/wapi/getPostFull"
USER_SEARCH_URL = "https://bbs-api.miyoushe.com/painter/api/user_instant/search/list"
ESTIMATE_AUTHOR = "137101761"
ESTIMATE_KEYWORDS = {
    "gs": "原石统计汇总",
    "sr": "星琼统计汇总",
    "zzz": "菲林统计汇总",
}
BODY_LIMIT = 3500
PREVIEW_LIMIT = 300
ALLOWED_HOSTS = ("miyoushe.com", "bbs.mihoyo.com")
URLS = re.compile(r"https?://[^\s<>\"']+", re.I)
ARTICLE_PATH = re.compile(r"/article/(\d+)")
INDEXED = re.compile(r"^(公告|资讯)(?:列表|\s*(\d{1,2}))?$")
ESTIMATE = re.compile(
    r"^(版本资源预估|资源预估|(?:版本)?(?:原石|星琼|菲林|原神|星铁|绝区零|zzz)?(?:预估|盘点))$"
)
SEARCH_CMD = re.compile(r"^(?:米游搜索|米游社搜索)\s*(.*)$")
POST_CMD = re.compile(r"^(?:米游帖子|米游社帖子)\s*(.*)$")


class NewsError(ValueError):
    """An official rejection, distinct from a successful empty result."""

    def __init__(self, code):
        self.code = code
        super().__init__("米游社当前没有返回可用的资讯，请稍后重试。")


def plain(value: str) -> str:
    return html.unescape(
        re.sub(r"<[^>]*>", "", str(value))
    ).strip()  # External HTML is never inserted into bot text as markup.


async def request(url: str, params: dict) -> dict:
    async with httpx.AsyncClient(
        timeout=20,
        headers={"Referer": "https://www.miyoushe.com/", "x-rpc-client_type": "2"},
    ) as client:
        response = await client.get(url, params=params)
        response.raise_for_status()
        body = response.json()
    if body.get("retcode") != 0:
        raise NewsError(body.get("retcode"))
    return body.get("data") or {}


def host_allowed(host: str) -> bool:
    """Accept miyoushe.com, bbs.mihoyo.com and their subdomains, nothing else."""
    host = (host or "").lower().rstrip(".")
    return any(host == base or host.endswith("." + base) for base in ALLOWED_HOSTS)


def article_id(text: str) -> str:
    """Extract an article id only when the URL host is an allowed Miyoushe host."""
    for raw in URLS.findall(text or ""):
        parsed = urlparse(raw.rstrip(").,]>\"'"))
        if not host_allowed(parsed.hostname):
            continue
        hit = ARTICLE_PATH.search(parsed.path or "")
        if hit:
            return hit[1]
    return ""


def first_paragraph(body: str) -> str:
    """Keep the first paragraph and cap it so pasted links do not flood a group."""
    paragraph = re.split(r"\n\s*\n", (body or "").strip(), maxsplit=1)[0].strip()
    if len(paragraph) > PREVIEW_LIMIT:
        return paragraph[:PREVIEW_LIMIT] + "\u2026"
    return paragraph


def posts(body: dict, game: str) -> list[dict]:
    result = []
    for row in body.get("list", body.get("posts", [])):
        post = row.get("post", row)
        ident = str(post.get("post_id", ""))
        if not ident.isdigit():
            continue
        item = {
            "id": ident,
            "title": plain(post.get("subject", "")),
            "url": f"https://www.miyoushe.com/{CHANNELS[game]}/article/{ident}",
        }
        excerpt = first_paragraph(plain(str(post.get("content") or post.get("desc") or "")))
        if excerpt:
            item["summary"] = excerpt
        result.append(item)
    return result


def push_text(row: dict) -> str:
    """Title, optional summary and link used by subscription delivery."""
    lines = [row["title"]]
    if row.get("summary"):
        lines.append(row["summary"])
    lines.append(row["url"])
    lines.append("\u56de\u590d #米\u6e38\u5e16\u5b50 " + row["id"] + " \u67e5\u770b\u5168\u6587\u3002")
    return "\n".join(lines)


def estimate_keyword(text: str, game: str) -> str:
    """Pick the reviewed author-search keyword from the command and current game."""
    if "星琼" in text:
        return ESTIMATE_KEYWORDS["sr"]
    if "菲林" in text:
        return ESTIMATE_KEYWORDS["zzz"]
    if "原石" in text:
        return ESTIMATE_KEYWORDS["gs"]
    return ESTIMATE_KEYWORDS.get(game, ESTIMATE_KEYWORDS["gs"])


def image_links(*sources) -> list[str]:
    """Collect image URLs the official payload actually included."""
    found: list[str] = []
    seen: set[str] = set()

    def add(url: str) -> None:
        url = str(url or "").strip()
        if url.startswith("http") and url not in seen:
            seen.add(url)
            found.append(url)

    for raw in sources:
        if isinstance(raw, list):
            for item in raw:
                add(item)
            continue
        text = "" if raw is None else str(raw)
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            data = None
        if isinstance(data, dict):
            for item in data.get("imgs") or []:
                if isinstance(item, str):
                    add(item)
        for url in re.findall(r"https?://[^\"'<>\s]+", text):
            if re.search(r"\.(?:png|jpe?g|gif|webp)(?:$|\?)", url, re.I) or "image" in url:
                add(url)
    return found[:8]


def format_post(game: str, post_id: str, payload: dict, *, preview: bool = False) -> str:
    """Show the official title, readable body and image links without inventing text."""
    value = payload.get("post", payload)
    if isinstance(value, dict) and isinstance(value.get("post"), dict):
        value = value["post"]
    if not isinstance(value, dict):
        value = {}
    title = plain(value.get("subject") or "米游社帖子")
    raw = value.get("content")
    body = plain(raw) if isinstance(raw, str) else ""
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict):
            body = plain(str(data.get("describe") or data.get("content") or ""))
    url = f"https://www.miyoushe.com/{CHANNELS[game]}/article/{post_id}"
    lines = [title]
    if preview:
        excerpt = first_paragraph(body)
        if excerpt:
            lines.append(excerpt)
        lines.append(url)
        lines.append("回复 #米游帖子 " + post_id + " 查看全文。")
        return "\n".join(lines)
    if body:
        if len(body) > BODY_LIMIT:
            lines.append(body[:BODY_LIMIT] + "\n（正文过长，已截断，完整内容见原帖）")
        else:
            lines.append(body)
    else:
        lines.append("接口没有返回正文。")
    images = image_links(raw, value.get("images"))
    if images:
        lines.append("图片：")
        lines.extend(images)
    lines.append(url)
    return "\n".join(lines)


def first_author_post_id(body: dict) -> str:
    """Read the first post id from the author-search envelope."""
    for row in body.get("list") or []:
        if not isinstance(row, dict):
            continue
        post = row.get("post") if isinstance(row.get("post"), dict) else row
        inner = post.get("post") if isinstance(post.get("post"), dict) else post
        ident = str((inner or {}).get("post_id") or post.get("post_id") or "")
        if ident.isdigit():
            return ident
    return ""


async def fetch_news(game: str, *, category=1) -> list[dict]:
    return posts(
        await request(
            NEWS_URL, {"gids": GIDS[game], "page_size": 20, "type": category}
        ),
        game,
    )


async def fetch_post(game: str, post_id: str, *, preview: bool = False) -> str:
    body = await request(POST_URL, {"gids": GIDS[game], "post_id": post_id, "read": 1})
    return format_post(game, post_id, body, preview=preview)


def list_text(rows: list[dict]) -> str:
    return (
        "\n\n".join(
            f"{index + 1}. {row['title']}\n{row['url']}"
            for index, row in enumerate(rows[:8])
        )
        if rows
        else "没有查到相关帖子。"
    )


class News:
    async def handle(self, event, reply) -> bool:
        raw = event.text.strip()
        hashed = raw.startswith("#")
        text = re.sub(r"^#(?:原神|星铁|绝区零)?", "", raw).strip() if hashed else raw
        indexed = INDEXED.fullmatch(text) if hashed else None
        search = SEARCH_CMD.fullmatch(text) if hashed else None
        estimate = ESTIMATE.fullmatch(text) if hashed else None
        post_cmd = POST_CMD.fullmatch(text) if hashed else None
        linked = article_id(raw)
        post_id = ""
        preview = False
        if post_cmd:
            rest = (post_cmd[1] or "").strip()
            if rest.isdigit():
                post_id = rest
            elif rest:
                post_id = article_id(rest)
                if not post_id:
                    await reply("只支持米游社或 bbs.mihoyo.com 域名下的文章链接。")
                    return True
            else:
                await reply("请输入帖子ID或米游社链接，如#米游帖子 123")
                return True
        elif hashed and linked and not indexed and not search and not estimate:
            post_id = linked
        elif not hashed:
            if re.fullmatch(r"https?://\S+", raw) and linked:
                post_id = linked
                preview = True
            else:
                return False
        if (
            hashed
            and not indexed
            and not search
            and not estimate
            and not post_id
        ):
            return False
        try:
            if post_id:
                await reply(await fetch_post(event.game, post_id, preview=preview))
            elif estimate:
                keyword = estimate_keyword(text, event.game)
                body = await request(
                    USER_SEARCH_URL,
                    {
                        "keyword": keyword,
                        "uid": ESTIMATE_AUTHOR,
                        "size": 20,
                        "offset": 0,
                        "sort_type": 2,
                    },
                )
                ident = first_author_post_id(body)
                if not ident:
                    await reply("暂无数据")
                else:
                    await reply(await fetch_post(event.game, ident))
            elif search:
                keyword = (search[1] or "").strip()
                if not keyword:
                    await reply("请输入关键词，如#米游搜索七七")
                    return True
                rows = posts(
                    await request(
                        SEARCH_URL,
                        {
                            "gids": GIDS[event.game],
                            "size": 10,
                            "keyword": keyword[:100],
                        },
                    ),
                    event.game,
                )
                await reply(list_text(rows))
            else:
                kind, number = indexed.groups()
                rows = await fetch_news(
                    event.game, category=3 if kind == "资讯" else 1
                )
                if number:
                    index = int(number)
                    if not 1 <= index <= len(rows):
                        await reply(
                            f"\u76ee\u524d\u53ea\u67e5\u524d{len(rows)}\u6761\u6700\u65b0\u7684{kind}\uff0c\u8bf7\u8f93\u51651-{len(rows)}\u4e4b\u95f4\u7684\u6574\u6570\u3002"
                            if rows
                            else f"\u6ca1\u6709\u67e5\u5230\u76f8\u5173{kind}\u3002"
                        )
                    else:
                        await reply(await fetch_post(event.game, rows[index - 1]["id"]))
                else:
                    await reply(list_text(rows))
        except (httpx.HTTPError, ValueError) as error:
            if post_id:
                reason = (
                    "官方要求安全验证，正文暂未取回。"
                    if isinstance(error, NewsError) and error.code in {1034, 10035}
                    else "帖子正文暂未取回，可打开原帖查看。"
                )
                await reply(
                    reason
                    + f"\nhttps://www.miyoushe.com/{CHANNELS[event.game]}/article/{post_id}"
                )
            else:
                await reply("米游社资讯暂时无法取得，请稍后重试。")
        return True
