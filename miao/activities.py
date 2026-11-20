"""Query each game's in-game announcement list for activities still running.

The three endpoints and their parameter sets are the ones the pinned upstream
already uses for its calendar renders. No account is involved; the reply is text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

import httpx

GAMES = {
    "gs": {
        "name": "原神",
        "url": (
            "https://hk4e-api.mihoyo.com/common/hk4e_cn/announcement/api/getAnnList"
            "?game=hk4e&game_biz=hk4e_cn&lang=zh-cn&bundle_id=hk4e_cn&platform=pc"
            "&region=cn_gf01&level=55&uid=100000000"
        ),
    },
    "sr": {
        "name": "星铁",
        "url": (
            "https://hkrpg-api.mihoyo.com/common/hkrpg_cn/announcement/api/getAnnList"
            "?game=hkrpg&game_biz=hkrpg_cn&lang=zh-cn&auth_appid=announcement"
            "&authkey_ver=1&bundle_id=hkrpg_cn&channel_id=1&level=65&platform=pc"
            "&region=prod_gf_cn&sdk_presentation_style=fullscreen"
            "&sdk_screen_transparent=true&sign_type=2&uid=100000000"
        ),
    },
    "zzz": {
        "name": "绝区零",
        "url": (
            "https://announcement-api.mihoyo.com/common/nap_cn/announcement/api/getAnnList"
            "?game=nap&game_biz=nap_cn&lang=zh-cn&bundle_id=nap_cn&channel_id=1"
            "&level=70&platform=pc&region=prod_gf_cn&uid=12345678"
        ),
    },
}
TAG = re.compile(r"<[^>]+>")
HEADERS = {"Referer": "https://www.miyoushe.com/"}
MAX_PER_GAME = 6


class ActivityError(ValueError):
    """Report an official rejection separately from a successful empty calendar."""

    def __init__(self, game: str, code: int):
        """Describe a rejected public announcement response.

        Args:
            game: The fixed game whose announcement endpoint rejected the request.
            code: The numeric rejection code, without any raw response text.
        """
        self.code = code
        reason = (
            "活动接口要求安全验证，本次没有取得活动数据，请稍后重试。"
            if code in {1034, 10035}
            else f"活动接口未返回数据（错误码 {code}），请稍后重试。"
        )
        super().__init__(GAMES[game]["name"] + reason)


@dataclass(frozen=True)
class Activity:
    """One running announcement, already flattened for the reply."""

    game: str
    title: str
    ends: str
    days: int
    hours: int
    kind: str


def plain(value) -> str:
    """Strip the HTML some titles arrive wrapped in."""
    if not isinstance(value, str):
        return ""
    return TAG.sub("", value).strip()


def running(entries: list[dict], game: str, now) -> list[Activity]:
    """Filter entries whose window contains ``now`` and sort by soonest ending."""
    result = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        kind = plain(entry.get("tag_label")) or plain(entry.get("type_label"))
        title = plain(entry.get("title")) or plain(entry.get("subtitle"))
        end, start = entry.get("end_time"), entry.get("start_time")
        if not title or not isinstance(end, str) or not isinstance(start, str):
            continue
        try:
            start_at = datetime.strptime(start, "%Y-%m-%d %H:%M:%S")
            end_at = datetime.strptime(end, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if not start_at <= now <= end_at:
            continue
        rest = max(0, int((end_at - now).total_seconds()))
        days, rest = divmod(rest, 86400)
        hours = rest // 3600
        result.append(
            Activity(
                game=game, title=title, ends=end[:16], days=days, hours=hours, kind=kind
            )
        )
    return sorted(result, key=lambda activity: activity.ends)


async def fetch(now) -> list[Activity]:
    """Query all three games and merge their running activities.

    Raises:
        httpx.HTTPError: When a request cannot be completed.
        ActivityError: When the service rejects a game instead of returning a calendar.
    """
    result: list[Activity] = []
    async with httpx.AsyncClient(timeout=20, headers=HEADERS) as client:
        for game, spec in GAMES.items():
            response = await client.get(spec["url"])
            response.raise_for_status()
            body = response.json()
            if body.get("retcode") != 0:
                code = body.get("retcode")
                raise ActivityError(game, code if isinstance(code, int) else -1)
            for group in body.get("data", {}).get("list") or []:
                result.extend(running(group.get("list") or [], game, now))
    return sorted(result, key=lambda activity: (activity.game, activity.ends))
