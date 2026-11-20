"""小飞插件的原神注册时间。GenshinRegistration(accounts).read(actor, uid)。

上游小飞插件 c428308de95d3b51ef874a1b62efb4b4d8439b1c 的原神分支，
沿用 badge 登录、周年活动及 1 / 1-1-1 字段。保留服务端返回的日期精度。
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx

from .accounts import game_server

BADGE_API = "https://api-takumi.mihoyo.com"
ACTIVITY_API = "https://hk4e-api.mihoyo.com"
GLOBAL_BADGE_API = "https://sg-public-api.hoyoverse.com"
GLOBAL_ACTIVITY_API = "https://sg-hk4e-api.hoyoverse.com"
ANNIVERSARY_PATH = "/event/e20240928anniversary/data"
CHINA_TIME = timezone(timedelta(hours=8))
FIRST_TEST_DATE = date(2020, 6, 1)


def registration_value(result: dict) -> int | str:
    """从原神周年数据取 Unix 秒或日历日期，不给日期加时分秒。"""
    envelope = result.get("data")
    raw = envelope.get("data") if isinstance(envelope, dict) else None
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        now = datetime.now(CHINA_TIME)
        for key in ("1", "1-1-1"):
            value = str(raw.get(key) or "")
            if value.isdecimal() and 1_590_969_600 <= int(value) <= now.timestamp():
                return int(value)
            matched = re.fullmatch(r"(\d{4})([-/.])(\d{2})\2(\d{2})", value)
            if matched:
                try:
                    day = date(int(matched[1]), int(matched[3]), int(matched[4]))
                except ValueError:
                    continue
                if FIRST_TEST_DATE <= day <= now.date():
                    return day.isoformat()
    raise ValueError("周年活动没有返回原神注册日期。")


class GenshinRegistration:
    """读取本人周年记录，刷新时保留此前已核验的日期。"""

    def __init__(self, accounts):
        self.accounts = accounts
        self.path = Path(accounts.path).with_name("genshin_registration.sqlite3")

    def _connection(self):
        db = sqlite3.connect(self.path)
        db.execute(
            "CREATE TABLE IF NOT EXISTS registration "
            "(actor TEXT, uid TEXT, stamp NUMERIC NOT NULL, PRIMARY KEY(actor, uid))"
        )
        return db

    def cached(self, actor: str, uid: str) -> int | str | None:
        with closing(self._connection()) as db:
            row = db.execute(
                "SELECT stamp FROM registration WHERE actor=? AND uid=?", (actor, uid)
            ).fetchone()
        return row[0] if row else None

    async def read(
        self, actor: str, uid: str, *, refresh: bool = False
    ) -> tuple[int | str, bool]:
        cookies = self.accounts.credentials(actor, "gs", uid)
        if not cookies:
            raise ValueError("注册时间查询需要本人扫码登录。")
        cached = self.cached(actor, uid)
        if cached and not refresh:
            return cached, False
        try:
            stamp = await self._request(uid, cookies)
        except (httpx.HTTPError, ValueError):
            if cached and self.accounts.credentials(actor, "gs", uid) == cookies:
                return cached, True
            raise
        if self.accounts.credentials(actor, "gs", uid) != cookies:
            raise ValueError("查询期间登录已变化，请重试。")
        with closing(self._connection()) as db, db:
            db.execute(
                "INSERT INTO registration VALUES(?,?,?) ON CONFLICT(actor,uid) "
                "DO UPDATE SET stamp=excluded.stamp",
                (actor, uid, stamp),
            )
        return stamp, False

    async def _request(self, uid: str, cookies: dict) -> int | str:
        region = game_server("gs", uid)
        overseas = region.startswith("os_")
        biz = "hk4e_global" if overseas else "hk4e_cn"
        login_host = GLOBAL_BADGE_API if overseas else BADGE_API
        activity_host = GLOBAL_ACTIVITY_API if overseas else ACTIVITY_API
        async with httpx.AsyncClient(
            timeout=15, follow_redirects=False, trust_env=False
        ) as client:
            login = await client.post(
                login_host + "/common/badge/v1/login/account",
                headers={
                    "Cookie": "; ".join(f"{key}={val}" for key, val in cookies.items())
                },
                json={"game_biz": biz, "lang": "zh-cn", "region": region, "uid": uid},
            )
            login.raise_for_status()
            badge = login.json()
            if badge.get("retcode") != 0 or not login.cookies:
                code = badge.get("retcode")
                detail = f"（{code}）" if isinstance(code, int) else ""
                raise ValueError(f"注册时间活动登录未被接受{detail}，请确认扫码授权。")
            role = badge.get("data") or {}
            if role.get("region") != region or role.get("game_biz") != biz:
                raise ValueError("注册时间活动返回了不同的游戏区服。")
            if role.get("uid") and str(role["uid"]) != uid:
                raise ValueError("注册时间活动返回了不同的游戏账号。")
            result = await client.get(
                activity_host + ANNIVERSARY_PATH,
                params={
                    "badge_uid": uid,
                    "badge_region": region,
                    "game_biz": biz,
                    "lang": "zh-cn",
                },
                headers={
                    "Cookie": "; ".join(
                        f"{cookie.name}={cookie.value}" for cookie in login.cookies.jar
                    )
                },
            )  # 跨官方域名只传本次 badge 会话，不附带原米游社凭据。
            if result.status_code == 404:
                raise ValueError("原神周年注册时间活动在这个区服不可用。")
            result.raise_for_status()
            body = result.json()
            if body.get("retcode") != 0:
                code = body.get("retcode")
                detail = f"（{code}）" if isinstance(code, int) else ""
                raise ValueError(f"原神周年活动暂未返回注册时间{detail}。")
            return registration_value(body)


def registration_display(value: int | str) -> str:
    if isinstance(value, str):
        return value
    return datetime.fromtimestamp(value, CHINA_TIME).strftime(
        "%Y-%m-%d %H:%M:%S（北京时间）"
    )
