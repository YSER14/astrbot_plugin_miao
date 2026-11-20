"""Independent Genshin wish simulation with explicit published/model boundaries.

Simulation(database, engine).handle(incoming, reply) reads current UP metadata
from Miao. Simulated pity, weapon path and daily allowance live in a separate
database; no real wish history or game account is touched.
"""

from __future__ import annotations

import json
import random
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .cards import send_card, simulation_result_view
from .engine import EngineError

STANDARD_CHARACTERS = [
    "刻晴",
    "莫娜",
    "七七",
    "迪卢克",
    "琴",
    "提纳里",
    "迪希雅",
    "梦见月瑞希",
]
STANDARD_WEAPONS = [
    "阿莫斯之弓",
    "天空之翼",
    "天空之卷",
    "天空之脊",
    "天空之傲",
    "天空之刃",
    "四风原典",
    "和璞鸢",
    "狼的末路",
    "风鹰剑",
]
CHARACTERS_4 = [
    "芭芭拉",
    "香菱",
    "班尼特",
    "行秋",
    "诺艾尔",
    "雷泽",
    "菲谢尔",
    "北斗",
    "砂糖",
    "迪奥娜",
    "重云",
    "凝光",
    "烟绯",
    "罗莎莉亚",
    "辛焱",
    "九条裟罗",
    "早柚",
    "托马",
    "云堇",
]
WEAPONS_4 = [
    "西风剑",
    "祭礼剑",
    "匣里龙吟",
    "笛剑",
    "西风大剑",
    "祭礼大剑",
    "雨裁",
    "西风长枪",
    "匣里灭辰",
    "西风猎弓",
    "祭礼弓",
    "绝弦",
    "西风秘典",
    "祭礼残章",
    "昭心",
    "流浪乐章",
]
WEAPONS_3 = ["弹弓", "讨龙英杰谭", "黑缨枪", "黎明神剑", "铁影阔剑"]
RULES = "模拟使用公开基础概率、90/80 抽五星硬保底和一点武器定轨；软保底为线性模拟，不复刻隐藏捕获序列。常驻四星使用固定样本池。每日 4:00 换日，默认合计 200 抽。模拟记录与真实抽卡无关。"
DRAW = re.compile(
    r"^#(?:模拟)?(?P<lead>武器池|武器|常驻|角色)?"
    r"(?P<mode>十连抽|十连|10连|单抽卡|单抽)"
    r"(?P<tail>武器池|武器|常驻|角色)?\s*(?P<slot>[12])?$"
)
PATH = re.compile(r"^#(?:模拟定轨|武器定轨|定轨)\s*(.*)$")
# 模拟卡池 / 模拟规则 / 模拟记录 / 定轨
MISSING_POOL = "本地资料没有当前有效卡池，未消耗模拟次数。"


def draw(state: dict, kind: str, pool: dict, index=0, *, rng=None) -> tuple[int, str]:
    """Advance one independent pity state; hard guarantees count this draw."""
    rng = rng or random.SystemRandom()
    weapon = kind == "weapon"
    cap, soft, base, step = (80, 62, 0.007, 0.07) if weapon else (90, 73, 0.006, 0.06)
    count = state.get("pity5", 0) + 1
    chance = 1 if count >= cap else min(1, base + max(0, count - soft) * step)
    roll = rng.random()
    rank = (
        5
        if roll < chance
        else 4
        if state.get("pity4", 0) >= 9 or roll < chance + (0.06 if weapon else 0.051)
        else 3
    )
    state["pity5"] = 0 if rank == 5 else count
    state["pity4"] = 0 if rank >= 4 else state.get("pity4", 0) + 1
    if rank == 3:
        return rank, rng.choice(WEAPONS_3)
    if kind == "standard":
        choices = (
            STANDARD_CHARACTERS + STANDARD_WEAPONS
            if rank == 5
            else CHARACTERS_4 + ["安柏", "凯亚", "丽莎"] + WEAPONS_4
        )
        return rank, rng.choice(choices)
    if rank == 4:
        up = pool["weapon4" if weapon else "char4"]
        win = state.get("guarantee4", False) or rng.random() < (0.75 if weapon else 0.5)
        state["guarantee4"] = not win
        return rank, rng.choice(up if win and up else CHARACTERS_4 + WEAPONS_4)
    if weapon and state.get("target") and state.get("fate", 0) >= 1:
        selected = state["target"]
    else:
        win = state.get("guarantee5", False) or rng.random() < (
            0.75 if weapon else 0.5
        )
        up = pool["weapon5"] if weapon else [pool["char5"][index]]
        selected = rng.choice(
            up if win else STANDARD_WEAPONS if weapon else STANDARD_CHARACTERS
        )
    up = pool["weapon5"] if weapon else pool["char5"]
    state["guarantee5"] = selected not in up
    if weapon:
        state["fate"] = int(bool(state.get("target")) and selected != state["target"])
    return rank, selected



def official_pool(raw) -> dict | None:
    """Keep only banner fields the metadata actually provided; never invent UP names."""
    if not isinstance(raw, dict):
        return None

    def names(value) -> list[str]:
        return [str(item).strip() for item in (value or []) if str(item).strip()]

    char5 = names(raw.get("char5"))
    weapon5 = names(raw.get("weapon5"))
    if not char5 or not weapon5:
        return None
    return {
        "version": str(raw.get("version") or "").strip(),
        "half": str(raw.get("half") or "").strip(),
        "char5": char5,
        "char4": names(raw.get("char4")),
        "weapon5": weapon5,
        "weapon4": names(raw.get("weapon4")),
    }


def sim_day(now: datetime) -> str:
    """Genshin daily quota flips at 04:00 Asia/Shanghai, matching the upstream reset."""
    local = now if now.tzinfo else now.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    local = local.astimezone(ZoneInfo("Asia/Shanghai"))
    if local.hour < 4:
        local -= timedelta(days=1)
    return local.date().isoformat()


def today_five_stars(db, actor: str, day: str) -> list[str]:
    rows = db.execute(
        "SELECT name, created FROM simulated_draws WHERE actor=? AND rank=5 ORDER BY rowid DESC LIMIT 40",
        (actor,),
    ).fetchall()
    names = []
    for name, created in reversed(rows):
        try:
            moment = datetime.fromisoformat(created)
        except ValueError:
            continue
        if sim_day(moment) == day:
            names.append(name)
    return names


def results_text(results, pity5, used, limit) -> str:
    """Format one request's committed draws; the fallback never draws again."""
    return (
        "模拟抽卡结果\n"
        + "\n".join(f"{rank}★ {name}" for rank, name in results)
        + f"\n距上次五星 {pity5} 抽 · 今日 {used}/{limit}\n"
        + "线性软保底模拟；不会写入真实抽卡记录。"
    )


class Simulation:
    def __init__(self, path: Path, engine, *, limit=200, rng=None, clock=None):
        self.path, self.engine, self.limit = Path(path), engine, limit
        self.rng = rng
        self.clock = clock or (lambda: datetime.now(ZoneInfo("Asia/Shanghai")))
        with sqlite3.connect(path) as db:
            db.executescript(
                "CREATE TABLE IF NOT EXISTS simulated_pity(actor TEXT,kind TEXT,state TEXT,PRIMARY KEY(actor,kind)); CREATE TABLE IF NOT EXISTS simulated_days(actor TEXT,day TEXT,count INTEGER,PRIMARY KEY(actor,day)); CREATE TABLE IF NOT EXISTS simulated_draws(actor TEXT,created TEXT,kind TEXT,rank INTEGER,name TEXT);"
            )

    async def handle(self, event, reply) -> bool:
        text = event.text.strip()
        command = DRAW.fullmatch(text)
        path = PATH.fullmatch(text)
        if (
            not command
            and not path
            and text not in {"#\u6a21\u62df\u89c4\u5219", "#\u6a21\u62df\u8bb0\u5f55", "#\u6a21\u62df\u5361\u6c60"}
        ):
            return False
        if event.game != "gs":
            await reply(
                "\u5f53\u524d\u6a21\u62df\u5668\u662f\u539f\u795e\u5361\u6c60\uff1b\u661f\u94c1/\u7edd\u533a\u96f6\u771f\u5b9e\u8bb0\u5f55\u4ecd\u4f7f\u7528\u5404\u81ea\u7684\u62bd\u5361\u7edf\u8ba1\u3002"
            )
            return True
        if text == "#\u6a21\u62df\u89c4\u5219":
            await reply(RULES)
            return True
        try:
            pool = official_pool(await self.engine.request("simulation_pool", {}))
        except (EngineError, TimeoutError, OSError):
            # The lookup happens before any draw: a failed lookup consumes no
            # allowance, does not retry, and never exposes worker details.
            await reply("模拟卡池资料暂时不可用，本次没有消耗模拟次数；请稍后重试。")
            return True
        if not pool:
            await reply(MISSING_POOL)
            return True
        if text == "#\u6a21\u62df\u5361\u6c60":
            await reply(
                f"\u6a21\u62df\u5361\u6c60 {pool['version']} {pool['half']}\u534a\n\u89d2\u8272\uff1a{' / '.join(pool['char5'])}\n\u6b66\u5668\uff1a{' / '.join(pool['weapon5'])}\n"
                + RULES
            )
            return True
        if text == "#\u6a21\u62df\u8bb0\u5f55":
            with sqlite3.connect(self.path) as db:
                rows = db.execute(
                    "SELECT kind,rank,name FROM simulated_draws WHERE actor=? ORDER BY rowid DESC LIMIT 20",
                    (event.actor,),
                ).fetchall()
            await reply(
                "\u6700\u8fd1\u6a21\u62df\u8bb0\u5f55\n"
                + (
                    "\n".join(f"{rank}\u2605 {name} \u00b7 {kind}" for kind, rank, name in rows)
                    or "\u5c1a\u65e0\u6a21\u62df\u8bb0\u5f55\u3002"
                )
            )
            return True
        tokens = f"{(command['lead'] if command else '')}{(command['tail'] if command else '')}"
        kind = (
            "weapon"
            if path or "\u6b66\u5668" in tokens
            else "standard"
            if "\u5e38\u9a7b" in tokens
            else "character"
        )
        now = self.clock()
        day = sim_day(now)
        rng = self.rng or random.SystemRandom()
        card_view = None  # Only the draw branch asks for a card.
        card_text = ""    # Filled from the same results if rendering fails.
        with sqlite3.connect(self.path) as db:
            db.execute(
                "BEGIN IMMEDIATE"
            )  # Concurrent ten-pulls cannot spend the same allowance or pity twice.
            old = db.execute(
                "SELECT state FROM simulated_pity WHERE actor=? AND kind=?",
                (event.actor, kind),
            ).fetchone()
            state = json.loads(old[0]) if old else {}
            season = f"{pool['version']}:{pool['half']}"
            if kind == "weapon" and state.get("season") != season:
                state.update(
                    season=season, fate=0, target=None
                )  # Weapon path expires with the banner; pity and UP guarantee carry over.
            if path:
                raw_target = (path[1] or "").strip()
                cycle = text in {"#\u5b9a\u8f68"} and not raw_target
                if raw_target in {"\u53d6\u6d88", "\u5173\u95ed"}:
                    target = None
                elif cycle:
                    current = state.get("target")
                    weapons = pool["weapon5"]
                    if current not in weapons:
                        target = weapons[0]
                    else:
                        nxt = weapons.index(current) + 1
                        target = weapons[nxt] if nxt < len(weapons) else None
                elif not raw_target:
                    target = None
                else:
                    target = raw_target
                if target is not None and target not in pool["weapon5"]:
                    await reply("\u8bf7\u5b9a\u8f68\u5f53\u524d\u5361\u6c60\u4e2d\u7684\u4e94\u661f\u6b66\u5668\uff1b\u7528 #\u6a21\u62df\u5361\u6c60 \u67e5\u770b\u3002")
                    return True
                if target != state.get("target"):
                    state.update(target=target, fate=0)
                if cycle:
                    if target:
                        lines = [
                            ("[\u221a] " if name == target else "[  ] ") + name
                            for name in pool["weapon5"]
                        ]
                        message = "\u5b9a\u8f68\u6210\u529f\n" + "\n".join(lines)
                    else:
                        message = "\u6a21\u62df\u6b66\u5668\u5b9a\u8f68\uff1a\u5df2\u53d6\u6d88"
                else:
                    message = "\u6a21\u62df\u6b66\u5668\u5b9a\u8f68\uff1a" + (target or "\u5df2\u53d6\u6d88")
            else:
                count = 10 if command["mode"] in {"\u5341\u8fde", "\u5341\u8fde\u62bd", "10\u8fde"} else 1
                index = int(command["slot"] or 1) - 1
                if kind == "character" and index >= len(pool["char5"]):
                    await reply("\u5f53\u524d\u6ca1\u6709\u8fd9\u4e2a\u89d2\u8272\u6a21\u62df\u5361\u6c60\u3002")
                    return True
                record = db.execute(
                    "SELECT count FROM simulated_days WHERE actor=? AND day=?",
                    (event.actor, day),
                ).fetchone()
                used = record[0] if record else 0
                if used + count > self.limit and not event.is_master:
                    stars = today_five_stars(db, event.actor, day)
                    extra = ""
                    if stars:
                        extra = (
                            "\u4eca\u65e5\u4e94\u661f\uff1a"
                            + ("\u3001".join(stars) if len(stars) < 4 else f"{len(stars)}\u4e2a")
                            + "\n"
                        )
                    await reply(
                        extra
                        + f"\u4eca\u5929\u5df2\u6a21\u62df {used} \u62bd\uff0c\u6bcf\u65e5\u4e0a\u9650 {self.limit}\uff1b\u6ca1\u6709\u6d88\u8017\u771f\u5b9e\u6e38\u620f\u8d44\u6e90\u3002"
                    )
                    return True
                results = [draw(state, kind, pool, index, rng=rng) for _ in range(count)]
                db.executemany(
                    "INSERT INTO simulated_draws VALUES(?,?,?,?,?)",
                    [
                        (event.actor, now.isoformat(), kind, rank, name)
                        for rank, name in results
                    ],
                )
                db.execute(
                    "INSERT OR REPLACE INTO simulated_days VALUES(?,?,?)",
                    (event.actor, day, used + count),
                )
                card_text = results_text(
                    results, state.get("pity5", 0), used + count, self.limit
                )
                card_view = simulation_result_view(
                    kind, pool, results, state.get("pity5", 0), used + count, self.limit
                )
            db.execute(
                "INSERT OR REPLACE INTO simulated_pity VALUES(?,?,?)",
                (event.actor, kind, json.dumps(state, ensure_ascii=False)),
            )
        if card_view is not None:
            await send_card(
                self.engine, event, "simulation-result", card_view, reply, card_text
            )
        else:
            await reply(message)
        return True
