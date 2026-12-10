"""幽境危战群榜：存每次拉到的战绩，再按赛季给本群排一次名。

调用示例::

    store = HardRank(data / "hard_challenge.sqlite3")
    store.save(actor, "gs", uid, payload)                  # 网关拿到战绩时调用
    plan = store.plan("幽境排名 上期 单人 N6")               # 不是这条命令就返回 None
    due = store.due(owners, fresh_seconds=1800, limit=8)     # 该重拉哪几个账号
    board = store.board(
        bindings, platform=…, bot=…,
        season=plan["season"], mode=plan["mode"], level=plan["level"],
    )
    await reply(store.text(board, page=plan["page"]))
    await send_card(engine, event, "hard-rank", store.card(board, page=…), reply, text)

为什么要有这一层：幽境战绩是**需要本人米游社登录**的私有接口，本文件只负责
「存」和「排」，一个网络请求都不发。谁该被拉、多久拉一次，由 ``hard_sync.py``
按已绑定名单决定：发 `#幽境排名` 时补齐，所以入榜看的是「绑定过」而不是
「本人发过 #幽境」。``due()`` 靠 ``probe`` 表判断新鲜度，没成绩的账号也要记一笔，
否则「本期没打」的人每次看榜都会被重拉。

排序口径与上游 `#幽境` 单查一致：``难度 × 1000 − 用时秒``（apps/stat/HardChallengeSummary.js）。
公式只写在本文件的 ``score()`` 一处，表里不存分数。
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .accounts import actor_key
from .cards import mask_uid
from .rankings import qq_avatar_url

LOCAL = ZoneInfo("Asia/Shanghai")
PAGE_SIZE = 30      # 一页放满 30 名：榜单总上限也是 30，再分页只会让人多点两次
TOP_LIMIT = 30
MODE_LABELS = {"single": "单人", "mp": "多人", "best": "最佳成绩"}
# 卡片上的口径胶囊比文字版更啰嗦一点，读图的人一眼能看出榜是怎么排的。
CARD_MODE_LABELS = {"single": "只看单人", "mp": "只看多人", "best": "单人 + 多人取较优"}
DEFAULT_TIP = "入榜：绑定原神账号并完成米游社登录；发 #幽境排名 时会自动读取本群已绑定账号的成绩。"

# 命令只认这一种写法：`幽境排名` / `幽境危战排行` / `幽境榜`，后面跟任意参数。
HARD_RANK = re.compile(r"^幽境(?:危战)?(?:排名|排行|榜单?)(?P<args>.*)$")
# `N6`、`n6`、`难度6` 都是档位；裸数字留给页码，两者不会互相吃掉。
TOKEN_LEVEL = re.compile(r"^(?:N|n|难度)(\d{1,2})$")
TOKEN_PAGE = re.compile(r"^(?:第)?(\d{1,2})(?:页)?$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS hard_challenge (
    actor       TEXT NOT NULL,
    game        TEXT NOT NULL,
    uid         TEXT NOT NULL,
    schedule_id TEXT NOT NULL,
    name        TEXT NOT NULL,
    start_at    INTEGER NOT NULL,
    end_at      INTEGER NOT NULL,
    mode        TEXT NOT NULL,
    level       INTEGER NOT NULL,
    seconds     INTEGER NOT NULL,
    bosses      TEXT NOT NULL,
    captured_at INTEGER NOT NULL,
    PRIMARY KEY (actor, game, uid, schedule_id, mode)
);
-- 赛季本身是公共信息：没人打出成绩时也要能显示「本期『烁煌之役』」。
CREATE TABLE IF NOT EXISTS season (
    game        TEXT NOT NULL,
    schedule_id TEXT NOT NULL,
    name        TEXT NOT NULL,
    start_at    INTEGER NOT NULL,
    end_at      INTEGER NOT NULL,
    seen_at     INTEGER NOT NULL,
    PRIMARY KEY (game, schedule_id)
);
-- 每个账号最近一次「确实问过接口」的时刻，无论有没有成绩。
-- 少了这张表，「本期没打」的账号永远没有 hard_challenge 行，每次看榜都要重拉。
CREATE TABLE IF NOT EXISTS probe (
    actor       TEXT NOT NULL,
    game        TEXT NOT NULL,
    uid         TEXT NOT NULL,
    checked_at  INTEGER NOT NULL,
    PRIMARY KEY (actor, game, uid)
);
"""


def score(level: int, seconds: int) -> int:
    """Return the ranking value the upstream 幽境 card already sorts by.

    Args:
        level: Difficulty tier reported by the service (5, 6, …).
        seconds: Total clear time for that run.

    Returns:
        ``level * 1000 - seconds``; a higher tier always outranks a lower one.
    """
    return level * 1000 - seconds


def clock_time(seconds: int) -> str:
    """Format a clear time as plain seconds (``209秒``): 榜上只比秒数，不做分秒换算。"""
    return f"{seconds}秒"


def medal_name(level: int, seconds: int) -> str:
    """Pick the difficulty badge stem shown beside the tier number.

    Tiers 1–5 use ``medal_1`` … ``medal_5``. Tier 6 uses ``medal_6``, and a
    tier-6 clear of 180 seconds or less uses the wreath badge ``medal_6_plus``.
    Anything else has no badge; the number is still shown.
    """
    if level >= 6 and 0 < seconds <= 180:
        return "6_plus"
    if level >= 6:
        return "6"
    if 1 <= level <= 5:
        return str(level)
    return ""


def day(value: int) -> str:
    """Date only; the text board does not need a clock time."""
    return datetime.fromtimestamp(value, LOCAL).strftime("%m-%d")


def stamp(value: int) -> str:
    """Full China-time stamp for the image header, ``2026-12-23 10:00:00``."""
    return datetime.fromtimestamp(value, LOCAL).strftime("%Y-%m-%d %H:%M:%S")


def _whole(value) -> int:
    """Read one service number, treating anything unparsable as absent (0)."""
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _epoch(schedule: dict, prefix: str) -> int:
    """Read a season boundary from either shape the API returns.

    The Python SDK gives ``start_date_time`` as a structured date, while the
    upstream JS sees raw epoch ``start_time``. Both are accepted so a SDK change
    cannot silently empty the board; the structured form is read as China time
    because 幽境 seasons are published on that clock.
    """
    raw = schedule.get(f"{prefix}_time")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        return int(raw)
    parts = schedule.get(f"{prefix}_date_time")
    if not isinstance(parts, dict):
        return 0
    try:
        moment = datetime(
            int(parts.get("year") or 0),
            int(parts.get("month") or 0),
            int(parts.get("day") or 0),
            int(parts.get("hour") or 0),
            int(parts.get("minute") or 0),
            int(parts.get("second") or 0),
            tzinfo=LOCAL,
        )
    except (TypeError, ValueError):
        return 0
    return int(moment.timestamp())


def summary(payload: dict) -> str:
    """Confirm in one line what ``#更新幽境记录`` just wrote into the board."""
    if not isinstance(payload, dict) or not payload.get("is_unlock"):
        return "这个赛季还没解锁，没有可入榜的成绩。"
    entries = payload.get("data")
    if not isinstance(entries, list) or not entries:
        return "接口没有返回赛季数据，这次没有写入任何成绩。"
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        schedule = entry.get("schedule") or {}
        name = str(schedule.get("name") or "未知赛季").strip()
        for mode, label in (("single", "单人"), ("mp", "多人")):
            block = entry.get(mode)
            if not isinstance(block, dict) or not block.get("has_data"):
                continue
            best = block.get("best")
            if not isinstance(best, dict):
                continue
            level = _whole(best.get("difficulty"))
            seconds = _whole(best.get("second"))
            if level <= 0 or seconds <= 0:
                continue
            return (
                f"已记入本群幽境榜：「{name}」N{level} {clock_time(seconds)}（{label}）。"
                "发 #幽境排名 看榜。"
            )
    return "这次没有拿到可入榜的成绩（没有挑战记录）。"


def _bosses(block: dict) -> list[dict]:
    """Keep only the per-boss name and time; everything else stays out of the row."""
    bosses = []
    for boss in block.get("challenge") or []:
        if not isinstance(boss, dict):
            continue
        name = str(boss.get("name") or "").strip()
        if not name:
            continue
        bosses.append({"name": name, "seconds": _whole(boss.get("second"))})
    return bosses


class HardRank:
    """Store verified 幽境 records and project them into a group board."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # closing() 负责关连接：Windows 上没关的句柄会让临时目录删不掉。
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(SCHEMA)

    # --- 入库 ---

    def save(self, actor: str, game: str, uid: str, payload: dict) -> int:
        """Store every season and mode in one successful ``hard_challenge`` reply.

        Args:
            actor: Owner key of the account that answered (platform+bot+qq).
            game: Only ``gs`` has this mode today.
            uid: The account's own UID.
            payload: The ``data`` object of a retcode-0 service reply.

        Returns:
            How many rows were written; 0 for an unlocked season or empty reply.
        """
        if game != "gs" or not isinstance(payload, dict):
            return 0
        # 接口确实回了一次就记下时刻：本期没打的账号也要记，否则会被反复重拉。
        self._mark(actor, game, uid)
        if not payload.get("is_unlock"):
            return 0
        entries = payload.get("data")
        if not isinstance(entries, list):
            return 0
        captured_at = int(time.time())
        rows, seasons = [], []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            schedule = entry.get("schedule")
            if not isinstance(schedule, dict):
                continue
            season_id = str(schedule.get("schedule_id") or "").strip()
            start, end = _epoch(schedule, "start"), _epoch(schedule, "end")
            if not season_id or start <= 0 or end <= 0:
                continue
            name = str(schedule.get("name") or "").strip() or "未知赛季"
            # 赛季先记下来：这一期谁都还没打，榜头也该写「本期『某某之役』」。
            seasons.append((game, season_id, name, start, end, captured_at))
            for mode in ("single", "mp"):
                block = entry.get(mode)
                if not isinstance(block, dict) or not block.get("has_data"):
                    continue
                best = block.get("best")
                if not isinstance(best, dict):
                    continue
                level = _whole(best.get("difficulty"))
                seconds = _whole(best.get("second"))
                if level <= 0 or seconds <= 0:
                    continue
                rows.append(
                    (
                        actor,
                        game,
                        uid,
                        season_id,
                        name,
                        start,
                        end,
                        mode,
                        level,
                        seconds,
                        json.dumps(_bosses(block), ensure_ascii=False),
                        captured_at,
                    )
                )
        if not rows and not seasons:
            return 0
        with closing(sqlite3.connect(self.path)) as db, db:
            if seasons:
                db.executemany(
                    """INSERT INTO season (game,schedule_id,name,start_at,end_at,seen_at)
                       VALUES (?,?,?,?,?,?)
                       ON CONFLICT(game,schedule_id) DO UPDATE SET
                           name=excluded.name, start_at=excluded.start_at,
                           end_at=excluded.end_at, seen_at=excluded.seen_at""",
                    seasons,
                )
            if rows:
                db.executemany(
                    """INSERT INTO hard_challenge
                           (actor,game,uid,schedule_id,name,start_at,end_at,mode,level,seconds,bosses,captured_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(actor,game,uid,schedule_id,mode) DO UPDATE SET
                           name=excluded.name, start_at=excluded.start_at, end_at=excluded.end_at,
                           level=excluded.level, seconds=excluded.seconds,
                           bosses=excluded.bosses, captured_at=excluded.captured_at""",
                    rows,
                )
        return len(rows)

    # --- 新鲜度（决定谁还要再拉一次） ---

    def _mark(self, actor: str, game: str, uid: str, at: int | None = None) -> None:
        """Record that this account was asked just now, even when it had no score."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO probe (actor,game,uid,checked_at) VALUES (?,?,?,?) "
                "ON CONFLICT(actor,game,uid) DO UPDATE SET checked_at=excluded.checked_at",
                (actor, game, str(uid), int(time.time() if at is None else at)),
            )

    def due(
        self,
        owners: list[dict],
        *,
        fresh_seconds: float = 1800,
        limit: int | None = None,
        now: int | None = None,
    ) -> list[dict]:
        """Pick the accounts whose probe is missing or older than ``fresh_seconds``.

        Args:
            owners: ``{actor, game, uid}`` entries, already limited to logged-in
                accounts; a public UID binding can never answer this endpoint.
            fresh_seconds: 同一账号多久内算新鲜。默认半小时，连发几条排名不重复请求。
            limit: 最多挑几个；其余留到下一次或每日任务，免得发命令的人干等。
            now: 固定当前时刻，只给测试用。

        Returns:
            The picked owners, in the caller's order.
        """
        moment = int(time.time() if now is None else now)
        fresh_after = moment - max(0, int(fresh_seconds))
        checked = {}
        with closing(sqlite3.connect(self.path)) as db:
            for actor, game, uid, at in db.execute(
                "SELECT actor,game,uid,checked_at FROM probe"
            ):
                checked[(actor, game, uid)] = int(at)
        picked = []
        for owner in owners:
            key = (owner["actor"], owner["game"], str(owner["uid"]))
            if checked.get(key, 0) > fresh_after:
                continue                       # 刚拉过，这次放过它
            picked.append(owner)
            if limit is not None and len(picked) >= max(0, int(limit)):
                break                          # 到上限就收手，剩下的下次再补
        return picked

    # --- 命令解析 ---

    def plan(self, text: str) -> dict | None:
        """Parse one ranking command, or return None when the text is not ours.

        Example: ``幽境排名 上期 多人 N5 2`` → previous season, multiplayer,
        tier 5, page 2. A bare number is a page; only ``N6``/``难度6`` set a tier.
        """
        match = HARD_RANK.match(text.strip())
        if match is None:
            return None
        plan = {"season": "current", "mode": "single", "level": None, "page": 1, "unknown": []}
        for token in match.group("args").split():
            if token in {"上期", "往期", "上一期"}:
                plan["season"] = "previous"
            elif token in {"本期", "当期"}:
                plan["season"] = "current"
            elif token in {"单人", "单挑"}:
                plan["mode"] = "single"
            elif token in {"多人", "组队", "合作"}:
                plan["mode"] = "mp"
            elif token == "最佳":
                plan["mode"] = "best"
            elif tier := TOKEN_LEVEL.match(token):
                plan["level"] = int(tier.group(1))
            elif page := TOKEN_PAGE.match(token):
                plan["page"] = max(1, int(page.group(1)))
            else:
                plan["unknown"].append(token)
        return plan

    # --- 出榜 ---

    def board(
        self,
        bindings: list[dict],
        *,
        platform: str,
        bot: str,
        season: str = "current",
        mode: str = "single",
        level: int | None = None,
    ) -> dict:
        """Rank the current group's stored records for one season and mode.

        Args:
            bindings: Verified member bindings (``qq``, ``uid``, optional ``name``).
            platform: Trusted platform instance from the original group event.
            bot: Receiving bot identity.
            season: ``current`` or ``previous``.
            mode: ``best`` (tier/score wins across both modes), ``single`` or ``mp``.
            level: Optional difficulty tier; ``None`` keeps every tier.

        Returns:
            A view dict for ``text()``/``card()``; never raises for empty data.
        """
        roster = {}
        for binding in bindings:
            qq = str(binding.get("qq") or "").strip()
            uid = str(binding.get("uid") or "").strip()
            if not qq or not uid:
                continue
            name = str(binding.get("name") or "").strip()
            entry = roster.setdefault(
                actor_key(platform, bot, qq), {"qq": qq, "name": name, "uids": []}
            )
            entry["name"] = entry["name"] or name
            entry["uids"].append(uid)
        result = {
            "season": None,
            "mode": mode,
            "level": level,
            "entries": [],
            "total": 0,
            "shown": 0,
            "pages": 0,
            "truncated": False,
            "empty_reason": "no_rows",
            "coverage": {
                "bindings": len(bindings),
                "members": len(roster),
                # 没有米游社登录的绑定拿不到战绩，空榜时要把这句话说清楚。
                "credentialed": sum(1 for item in bindings if item.get("has_credentials")),
                "recorded": 0,
            },
        }
        if not roster:
            return result
        rows = self._rows(list(roster), "gs")
        windows = self._windows(rows, self._seasons("gs"))
        if not windows:
            return result
        chosen = self._season(windows, season)
        result["season"] = chosen
        season_rows = [row for row in rows if row["schedule_id"] == chosen["id"]]
        recorded = {row["actor"] for row in season_rows}
        result["coverage"]["recorded"] = len(recorded)
        if not season_rows:
            return result
        if mode != "best":
            kept = [row for row in season_rows if row["mode"] == mode]
        else:
            kept = season_rows
        if level is not None:
            kept = [row for row in kept if row["level"] == level]
        if not kept:
            result["empty_reason"] = "no_records"
            return result
        best = {}
        for row in kept:
            key = (row["actor"], row["uid"])
            previous = best.get(key)
            if previous is None or self._rank_value(row) > self._rank_value(previous):
                best[key] = row
        per_member = {}
        for row in best.values():
            previous = per_member.get(row["actor"])
            if previous is None or self._rank_value(row) > self._rank_value(previous):
                per_member[row["actor"]] = row
        ranked = sorted(per_member.values(), key=lambda row: (-self._rank_value(row), row["uid"]))
        result["total"] = len(ranked)
        result["entries"] = self._rank_entries(ranked, roster)
        result["shown"] = min(result["total"], TOP_LIMIT)
        result["pages"] = max(1, (result["shown"] + PAGE_SIZE - 1) // PAGE_SIZE)
        result["empty_reason"] = None
        result["truncated"] = result["total"] > TOP_LIMIT
        return result

    def text(
        self,
        board: dict,
        *,
        page: int = 1,
        ranks: dict | None = None,
        global_failed: bool = False,
    ) -> str:
        """Render the text version (also the fallback when the card cannot render)."""
        head = self._header(board, page)
        if board["empty_reason"]:
            return "\n".join([head, self._empty_line(board), DEFAULT_TIP])
        rows = self._page_rows(board, page)
        lines = [head]
        for row in rows:
            line = f"{row['rank']}. {row['name']}　N{row['level']}　{row['time']}　{row['mode']}"
            if ranks is not None:
                line += f"　全服 {ranks.get(row.get('_uid', '')) or '—'}"
            lines.append(line)
        lines.append(self._coverage(board))
        if board.get("truncated"):
            lines.append(f"只显示前 {TOP_LIMIT} 名。")
        if global_failed:
            lines.append("全服排名暂时取不到。")
        lines.append(DEFAULT_TIP)
        return "\n".join(lines)

    def card(self, board: dict, *, page: int = 1, ranks: dict | None = None) -> dict:
        """Build the view model for ``astrbot/hard-rank``; no raw UID inside.

        ``ranks`` maps a raw UID to Ark's ``"32 / 105078"``. Missing keys and a
        failed lookup both render as a dash, so the column stays in place.
        """
        season = board["season"] or {}
        # 说明框只放口径，不把操作提示塞进标题区；提示留在卡片底部。
        meta = []
        if (board["pages"] or 1) > 1:
            meta.append(f"第 {page} / {board['pages']} 页")
        if board["level"]:
            meta.append(f"只看 N{board['level']}")
        else:
            meta.append("全档混排 · 难度优先")
        view = {
            "title": "本群幽境危战榜",
            "season": self._season_title(board),
            "dates": (
                f"{stamp(season['start'])} - {stamp(season['end'])}"
                if season
                else ""
            ),
            "meta": meta,
            "modeLabel": CARD_MODE_LABELS.get(board["mode"], "最佳成绩"),
            "source": "本群米游社战绩 · 全服名次 Ark",
            "rows": self._card_rows(board, page, ranks),
            "empty": None,
            "coverage": self._coverage(board),
            "tip": DEFAULT_TIP if board["level"] else f"{DEFAULT_TIP} 只看某一档：#幽境排名 N6。",
        }
        if board["empty_reason"]:
            view["rows"] = []
            view["meta"] = []  # 空榜不显示页码和档位，说明框只留赛季与入榜步骤
            view["empty"] = {
                "ring": "0",
                "title": "本群还没有人上榜" if board["empty_reason"] == "no_rows" else "这档还没有记录",
                "body": (
                    "榜单会自动读取本群已绑定、存过米游社登录的账号，这次还没拉到成绩。"
                    if board["coverage"]["credentialed"]
                    else "本群还没有带米游社登录的原神账号，先 #扫码登录 再回来看榜。"
                ),
                "steps": [
                    {"no": "1", "title": "绑定原神 UID", "desc": "发 #扫码登录 或 #绑定 UID，绑定一次就行。"},
                    {
                        "no": "2",
                        "title": "完成米游社登录",
                        "desc": "#扫码登录 会一起存下读战绩要用的登录，缺它读不到成绩。",
                    },
                    {
                        "no": "3",
                        "title": "发 #幽境排名",
                        "desc": "机器人自动读取本群已绑定账号的本期成绩。",
                    },
                ],
            }
        return view

    # --- 内部：读库与排名 ---

    def _rows(self, actors: list[str], game: str) -> list[dict]:
        """Read every stored row for these accounts, in 300-key batches."""
        columns = (
            "actor,uid,schedule_id,name,start_at,end_at,mode,level,seconds,bosses,captured_at"
        )
        rows = []
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            for offset in range(0, len(actors), 300):
                batch = actors[offset : offset + 300]
                marks = ",".join("?" for _ in batch)
                for row in db.execute(
                    f"SELECT {columns} FROM hard_challenge WHERE game=? AND actor IN ({marks})",
                    (game, *batch),
                ):
                    rows.append(dict(row))
        return rows

    def _seasons(self, game: str) -> list[dict]:
        """Every season this bot has ever seen, whether or not anyone played it."""
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in db.execute(
                    "SELECT schedule_id,name,start_at,end_at FROM season WHERE game=?",
                    (game,),
                )
            ]

    @staticmethod
    def _windows(rows: list[dict], seasons: list[dict]) -> dict:
        """Collapse rows and remembered seasons into one window per ``schedule_id``."""
        windows = {}
        for season in seasons:
            windows[season["schedule_id"]] = {
                "id": season["schedule_id"],
                "name": season["name"],
                "start": season["start_at"],
                "end": season["end_at"],
            }
        for row in rows:
            window = windows.setdefault(
                row["schedule_id"],
                {"id": row["schedule_id"], "name": row["name"], "start": row["start_at"], "end": row["end_at"]},
            )
            window["start"] = min(window["start"], row["start_at"])
            window["end"] = max(window["end"], row["end_at"])
        return windows

    @staticmethod
    def _season(windows: dict, want: str) -> dict:
        """Pick the season by its own date window, never by array order.

        The service returns ``[本期, 上期]`` but a member may have been away for
        several seasons, so "current" is whichever window contains now, and
        "previous" is the newest window that ended before it started. Between two
        seasons (a gap) the newest ended window is shown and labelled 已结束.
        """
        now = int(time.time())
        ordered = sorted(windows.values(), key=lambda item: item["start"])
        running = [item for item in ordered if item["start"] <= now <= item["end"]]
        current = running[-1] if running else None
        if current is None:
            latest = ordered[-1]
            return {**latest, "state": "ended"}
        if want == "previous":
            ended = [item for item in ordered if item["end"] < current["start"]]
            if ended:
                return {**ended[-1], "state": "previous"}
        return {**current, "state": "current"}

    @staticmethod
    def _rank_value(row: dict) -> int:
        return score(row["level"], row["seconds"])

    def _rank_entries(self, ranked: list[dict], roster: dict) -> list[dict]:
        """Turn sorted rows into display entries with tie-aware ranks."""
        entries, previous_value, previous_rank = [], None, 0
        for index, row in enumerate(ranked, start=1):
            value = self._rank_value(row)
            rank = previous_rank if value == previous_value else index
            previous_value, previous_rank = value, rank
            member = roster.get(row["actor"], {})
            entries.append(
                {
                    "rank": rank,
                    "name": member.get("name") or mask_uid(row["uid"]),
                    "uid": mask_uid(row["uid"]),
                    "_uid": row["uid"],  # 只用于对照全服名次，卡片发出前会丢掉。
                    "avatar_url": qq_avatar_url(member.get("qq", "")),  # 同名群友也按各自 QQ 号取头像。
                    "mode": MODE_LABELS.get(row["mode"], ""),
                    "mode_class": "multi" if row["mode"] == "mp" else "solo",
                    "level": row["level"],
                    "level_top": row["level"] >= 6,
                    "medal": medal_name(row["level"], row["seconds"]),
                    "seconds": row["seconds"],
                    "time": clock_time(row["seconds"]),
                }
            )
        return entries

    # --- 内部：文案 ---

    def _season_title(self, board: dict) -> str:
        season = board["season"]
        if not season:
            return "本期"
        label = {"current": "本期", "previous": "上期", "ended": "已结束"}[season["state"]]
        return f"{label}「{season['name']}」"

    def _header(self, board: dict, page: int) -> str:
        season = board["season"] or {}
        lines = [f"本群幽境危战榜 · {self._season_title(board)}"]
        parts = []
        if season:
            parts.append(f"{day(season['start'])} ~ {day(season['end'])}")
        parts.append(MODE_LABELS.get(board["mode"], "最佳成绩"))
        if board["level"]:
            parts.append(f"只看 N{board['level']}")
        parts.append(f"第 {page}/{board['pages'] or 1} 页")
        lines.append(" · ".join(parts))
        return "\n".join(lines)

    def _empty_line(self, board: dict) -> str:
        if board["level"]:
            return f"群里还没有 N{board['level']} 的记录。"
        if not board["coverage"]["credentialed"]:
            return "本群还没有带米游社登录的原神账号：先 #扫码登录，再发 #幽境排名。"
        return "还没有拉到成绩：发 #幽境排名 会自动补齐已绑定账号的当前赛季战绩。"

    def _coverage(self, board: dict) -> str:
        cover = board["coverage"]
        if board["level"]:
            # 按档过滤时「上榜人数」和「本期有记录的人数」本来就不是一回事，
            # 只报这一档有几个人，免得 0 人上榜和有 1 个记录并排出现。
            return (
                f"N{board['level']} 共 {board['total']} 人 · "
                f"群内 {cover['bindings']} 个原神账号已绑定"
            )
        state = (board["season"] or {}).get("state")
        which = "本期" if state == "current" else "该期"
        return (
            f"共 {board['total']} 人上榜 · 群内 {cover['bindings']} 个原神账号已绑定，"
            f"其中 {cover['recorded']} 个有{which}记录"
        )

    def _page_rows(self, board: dict, page: int) -> list[dict]:
        start = (max(1, page) - 1) * PAGE_SIZE
        return board["entries"][start : start + PAGE_SIZE]

    def page_uids(self, board: dict, page: int) -> list[str]:
        """Raw UIDs on this page, for a global-rank lookup. Not for display."""
        return [str(row.get("_uid") or "") for row in self._page_rows(board, page) if row.get("_uid")]

    def _card_rows(self, board: dict, page: int, ranks: dict | None) -> list[dict]:
        """Copy display rows and attach the Ark label. The raw UID stays out."""
        shown = []
        for row in self._page_rows(board, page):
            item = {key: value for key, value in row.items() if key != "_uid"}
            item["global_rank"] = (ranks or {}).get(row.get("_uid", "")) or "—"
            shown.append(item)
        return shown
