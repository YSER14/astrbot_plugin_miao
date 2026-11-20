"""Query the newest Genshin livestream redemption codes from official endpoints.

No account and no third-party service: the three requests go to miyoushe itself.
The flow (act_id from the official account's feed -> code_ver from the miyolive
index -> code list) follows the documented behaviour of the MIT-licensed
`nonebot-plugin-gscode` 0.2.2; this implementation is written separately.
"""

from __future__ import annotations

import json
import re
import time

import httpx

INDEX_URL = "https://api-takumi.mihoyo.com/event/miyolive/index"
CODE_URL = "https://api-takumi-static.mihoyo.com/event/miyolive/refreshCode"
FEED_URL = (
    "https://bbs-api.mihoyo.com/painter/api/user_instant/list"
    "?offset=0&size=20&uid={uid}"
)
# The two official accounts that announce the livestream programmes, with the
# subject keywords that identify the announcement post.
GAMES = {
    "gs": {
        "uid": "75276550",
        "keywords": ("版本前瞻", "特别节目"),
        "label": "原神前瞻直播",
    },
    "sr": {
        "uid": "80823548",
        "keywords": ("版本前瞻讨论活动",),
        "label": "星穹铁道前瞻直播",
    },
    "zzz": {
        "uid": "152039148",  # Official certification checked against getUserFullInfo on 2026-11-06.
        "keywords": ("前瞻", "特别节目"),
        "label": "绝区零前瞻直播",
    },
}
ARTICLE_URL = "https://www.miyoushe.com/ys/article/{}"
TAG = re.compile(r"<[^>]+>")
HEADERS = {"Referer": "https://www.miyoushe.com/"}


class LiveError(Exception):
    """Tell the user what happened instead of letting a raw retcode through."""


def plain(value: str | None) -> str:
    """Strip the HTML the reward titles arrive wrapped in."""
    if not isinstance(value, str):
        return ""
    return TAG.sub("", value.replace("&nbsp;", " ")).strip()


async def _get(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict | None = None,
    headers: dict | None = None,
    label: str = "原神前瞻直播",
) -> dict:
    """One GET that must return miyoushe's {retcode, message, data} envelope."""
    response = await client.get(
        url, params=params, headers={**HEADERS, **(headers or {})}
    )
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise LiveError("米游社返回了无法识别的数据。")
    if body.get("retcode") == -500012:
        raise LiveError(f"现在没有{label}，兑换码要等下一次直播后才有。")
    if body.get("retcode") != 0:
        raise LiveError(
            f"米游社接口返回异常：{body.get('message') or body.get('retcode')}"
        )
    return body


async def _act_id(client: httpx.AsyncClient, game: str) -> str:
    """Find the newest announcement post and pull its act_id out of the link."""
    spec = GAMES[game]
    body = await _get(client, FEED_URL.format(uid=spec["uid"]), label=spec["label"])
    posts = body.get("data", {}).get("list") or []
    for wrapper in posts:
        post = wrapper.get("post", {}).get("post", {})
        if not post:
            continue
        if not all(word in str(post.get("subject") or "") for word in spec["keywords"]):
            continue
        try:
            segments = json.loads(post.get("structured_content") or "[]")
        except ValueError:
            continue
        for segment in segments:
            if "观看" not in str(segment.get("insert") or ""):
                continue
            link = str((segment.get("attributes") or {}).get("link") or "")
            matched = re.search(r"act_id=([^&]+)", link)
            if matched:
                return matched[1]
    raise LiveError(f"现在没有{GAMES[game]['label']}，兑换码要等下一次直播后才有。")


async def _live(client: httpx.AsyncClient, act_id: str, game: str) -> dict:
    """Read the live index for code_ver, the title, the header image and article id."""
    body = await _get(
        client,
        INDEX_URL,
        headers={"x-rpc-act_id": act_id},
        label=GAMES[game]["label"],
    )
    data = body.get("data") or {}
    live = data.get("live") or {}
    template = data.get("template")
    try:
        layout = json.loads(template) if isinstance(template, str) else {}
    except ValueError:
        layout = {}
    if not isinstance(live, dict) or not live.get("code_ver"):
        raise LiveError("前瞻直播数据异常，缺少兑换码版本号。")
    return {
        "code_ver": str(live["code_ver"]),
        "title": plain(live.get("title")) or GAMES[game]["label"],
        "header": str(layout.get("kvDesktop") or ""),
        "article": str(live.get("review") or ""),
    }


async def _codes(
    client: httpx.AsyncClient, act_id: str, code_ver: str, game: str
) -> list[dict]:
    """Read the code list for this livestream version."""
    body = await _get(
        client,
        CODE_URL,
        params={"version": code_ver, "time": str(int(time.time()))},
        headers={"x-rpc-act_id": act_id},
        label=GAMES[game]["label"],
    )
    entries = (body.get("data") or {}).get("code_list") or []
    result = []
    for entry in entries:
        code = str(entry.get("code") or "").strip()
        if code:
            result.append({"code": code, "items": plain(entry.get("title"))})
    return result


async def fetch_codes(game: str = "gs") -> dict:
    """Assemble everything the reply needs.

    Returns:
        ``{title, codes: [{code, items}], article}``.

    Raises:
        LiveError: When there is no live programme or the service answers oddly.
    """
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        act_id = await _act_id(client, game)
        live = await _live(client, act_id, game)
        if live.get("article"):
            article = ARTICLE_URL.format(live["article"])
        else:
            article = ""
        try:
            codes = await _codes(client, act_id, live["code_ver"], game)
        except LiveError:
            codes = []
        if not codes:
            raise LiveError(
                "本期直播的兑换码还没发布（官方接口有约两分钟延迟），稍后再试。"
            )
        return {"title": live["title"], "codes": codes, "article": article}
