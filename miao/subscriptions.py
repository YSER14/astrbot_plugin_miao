"""Persistent opt-in game reminders and official-news delivery.

Subscriptions(accounts, gateway, database, deliver).start() owns one polling
task. Only explicit commands create a subscription; successful protocol receipts
advance deduplication state. close() cancels and awaits the single task.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import activities, news

LOG = logging.getLogger(__name__)
LOCAL = ZoneInfo("Asia/Shanghai")


def quiet(now: datetime, start: int, end: int) -> bool:
    return start != end and (
        start <= now.hour < end if start < end else now.hour >= start or now.hour < end
    )


def note_alerts(
    game: str, data: dict, threshold: int, *, expeditions=False
) -> dict[str, str]:
    """Return active conditions, so dropping below a threshold rearms a reminder."""
    if expeditions:
        rows = [
            row
            for row in data.get("expeditions", [])
            if row.get("status") in {"Finished", "finished"}
            or row.get("remaining_time") == 0
        ]
        return {"expedition": f"派遣已完成 {len(rows)} 项。"} if rows else {}
    source = (
        data
        if game != "zzz"
        else data.get("energy", {}).get("progress", data.get("energy", {}))
    )
    field = {"gs": "current_resin", "sr": "current_stamina", "zzz": "current"}[game]
    current = source.get(field)
    label = {"gs": "树脂", "sr": "开拓力", "zzz": "电量"}[game]
    return (
        {"stamina": f"{label}已达 {current}，提醒阈值 {threshold}。"}
        if type(current) is int and current >= threshold
        else {}
    )


class Subscriptions:
    """One table and one timer for all opted-in targets, with per-condition state."""

    def __init__(self, accounts, gateway, path: Path, deliver, *, interval=300):
        self.accounts, self.gateway, self.path, self.deliver = (
            accounts,
            gateway,
            Path(path),
            deliver,
        )
        self.interval, self.task = interval, None
        with sqlite3.connect(self.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS subscriptions(actor TEXT,game TEXT,kind TEXT,target TEXT,threshold INTEGER,quiet_start INTEGER,quiet_end INTEGER,state TEXT,PRIMARY KEY(actor,game,kind,target))"
            )

    def start(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.loop())

    async def close(self):
        task, self.task = self.task, None
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def loop(self):
        while True:
            try:
                await self.poll()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.warning("Miao subscription round failed; retained delivery state")
            await asyncio.sleep(self.interval)

    async def poll(self, now=None):
        now = now or datetime.now(LOCAL)
        with sqlite3.connect(self.path) as db:
            rows = db.execute(
                "SELECT actor,game,kind,target,threshold,quiet_start,quiet_end,state FROM subscriptions"
            ).fetchall()
        cache = {"news": {}, "notes": {}}
        for row in rows:
            try:
                await self.poll_one(row, now, cache)
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.warning(
                    "Miao subscription query failed; retained this target's delivery state"
                )

    async def poll_one(self, row, now, cache):
        """One failing account must not block unrelated users' subscriptions."""
        actor, game, kind, target, threshold, start, end, raw = row
        state = json.loads(raw)
        if quiet(now, start, end):
            return
        messages, next_state = [], state.copy()
        if kind in {"news", "info"}:
            category = 3 if kind == "info" else 1
            key = (game, category)
            if key not in cache["news"]:
                cache["news"][key] = await news.fetch_news(game, category=category)
            values = cache["news"][key]
            seen = set(state.get("seen", []))
            if state.get("initialized"):
                pending = [row for row in reversed(values) if row["id"] not in seen][:5]
                messages = [news.push_text(row) for row in pending]
                next_seen = [row["id"] for row in pending] + list(
                    seen
                )  # Unsent news stays pending for the next round.
            else:
                next_seen = [
                    row["id"] for row in values
                ]  # Establish a baseline without pushing old announcements.
            next_state = {
                "initialized": True,
                "seen": list(dict.fromkeys(next_seen))[:200],
            }
        elif kind == "expiry":
            if "activities" not in cache:
                cache["activities"] = await activities.fetch(now.replace(tzinfo=None))
            seen = set(state.get("seen", []))
            for row in cache["activities"]:
                identity = row.title + row.ends
                if row.game == game and row.days == 0 and identity not in seen:
                    messages.append(f"活动即将结束：{row.title}\n截止 {row.ends}")
                    seen.add(identity)
            next_state = {"seen": sorted(seen)[-200:]}
        else:
            selected = self.accounts.selected(actor, game)
            if not selected:
                return
            key = (actor, game, selected["uid"])
            if key not in cache["notes"]:
                cache["notes"][key] = await self.gateway.query(
                    actor, game, selected["uid"], "dailyNote"
                )
            answer = cache["notes"][key]
            if answer["retcode"] != 0:
                return
            alerts = note_alerts(
                game, answer["data"], threshold, expeditions=kind == "expedition"
            )
            active = (
                state.get("active", []) if state.get("uid") == selected["uid"] else []
            )
            messages = [value for key, value in alerts.items() if key not in active]
            next_state = {"active": list(alerts), "uid": selected["uid"]}
        # A cancel or changed setting while awaiting the network invalidates
        # this round. Do not resurrect it or send its stale pending alert.
        with sqlite3.connect(self.path) as db:
            current = db.execute(
                "SELECT state,threshold,quiet_start,quiet_end FROM subscriptions WHERE actor=? AND game=? AND kind=? AND target=?",
                (actor, game, kind, target),
            ).fetchone()
        if current != (raw, threshold, start, end):
            return
        if messages and not await self.deliver(
            json.loads(target), "\n\n".join(messages)
        ):
            return  # Failed or unknown delivery never marks an alert as delivered.
        with sqlite3.connect(self.path) as db:
            db.execute(
                "UPDATE subscriptions SET state=? WHERE actor=? AND game=? AND kind=? AND target=? AND state=?",
                (
                    json.dumps(next_state, ensure_ascii=False),
                    actor,
                    game,
                    kind,
                    target,
                    raw,
                ),
            )

    async def handle(self, event, reply) -> bool:
        if not event.text.startswith("#"):
            return False
        text = re.sub(r"^#(?:原神|星铁|绝区零)?", "", event.text).strip()
        # 订阅资讯 / 开启资讯推送 / 关闭资讯推送 / 开启公告推送 / 关闭公告推送
        command = re.fullmatch(
            r"(取消)?(?:订阅)?(公告|资讯|活动提醒|体力提醒|派遣提醒)(?:\s*(\d{1,3}))?", text
        )
        push = re.fullmatch(r"(开启|关闭)(公告|资讯)推送$", text)
        hours = re.fullmatch(r"提醒免打扰\s+(\d{1,2})[-—](\d{1,2})", text)
        if not command and not push and not hours and text not in {"订阅状态", "取消全部订阅"}:
            return False
        if event.group_id and not (event.is_master or event.is_admin):
            await reply(
                "群内订阅及免打扰设置需要群管理员或主人权限；个人提醒可以私聊设置。"
            )
            return True
        route = json.dumps(
            {
                "platform": event.platform,
                "bot": event.self_id,
                "group": event.group_id,
                "user": event.user_id,
            },
            sort_keys=True,
        )
        with sqlite3.connect(self.path) as db:
            scope = (event.actor, event.game, route)
            if hours:
                start, end = map(int, hours.groups())
                if not 0 <= start <= 23 or not 0 <= end <= 23:
                    await reply("免打扰小时应为 0–23；相同起止表示全天可提醒。")
                    return True
                db.execute(
                    "UPDATE subscriptions SET quiet_start=?,quiet_end=? WHERE actor=? AND game=? AND target=?",
                    (start, end, *scope),
                )
                message = f"当前游戏订阅免打扰已设为 {start}:00–{end}:00。"
            elif text == "取消全部订阅":
                db.execute(
                    "DELETE FROM subscriptions WHERE actor=? AND game=? AND target=?",
                    scope,
                )
                message = "当前会话的该游戏订阅已全部取消。"
            elif text == "订阅状态":
                rows = db.execute(
                    "SELECT kind,threshold,quiet_start,quiet_end FROM subscriptions WHERE actor=? AND game=? AND target=?",
                    scope,
                ).fetchall()
                titles = {
                    "news": "公告",
                    "info": "资讯",
                    "expiry": "活动提醒",
                    "stamina": "体力提醒",
                    "expedition": "派遣提醒",
                }
                message = (
                    "\n".join(
                        f"{titles[kind]} · 阈值 {threshold} · 免打扰 {start}–{end} 时"
                        for kind, threshold, start, end in rows
                    )
                    or "当前没有订阅。"
                )
            else:
                if push:
                    action, label = push.groups()
                    cancel = action == "关闭"
                    number = None
                else:
                    cancel, label, number = command.groups()
                if label in {"公告", "资讯"} and not (
                    text.startswith(("订阅", "取消")) or push
                ):
                    return False  # Plain #公告 / #资讯 is an on-demand query.
                kind = {
                    "公告": "news",
                    "资讯": "info",
                    "活动提醒": "expiry",
                    "体力提醒": "stamina",
                    "派遣提醒": "expedition",
                }[label]
                if cancel:
                    db.execute(
                        "DELETE FROM subscriptions WHERE actor=? AND game=? AND kind=? AND target=?",
                        (event.actor, event.game, kind, route),
                    )
                    message = label + "已取消。"
                else:
                    threshold = int(
                        number or {"gs": 160, "sr": 200, "zzz": 200}[event.game]
                    )
                    if not 1 <= threshold <= 999:
                        await reply("提醒阈值应为 1–999。")
                        return True
                    db.execute(
                        "INSERT OR REPLACE INTO subscriptions VALUES(?,?,?,?,?,?,?,?)",
                        (event.actor, event.game, kind, route, threshold, 23, 8, "{}"),
                    )
                    message = f"已订阅{label}，默认 23:00–08:00 免打扰；用 #提醒免打扰 起时-止时 修改。"
        await reply(message)
        return True
