"""Keep monthly ledger snapshots so history outlives the API's three-month window.

The live endpoint only offers the current month plus two older ones
(``optional_month``). Storing the numbers locally means a month stays readable
after it drops out of that window, and the stored value is always what the service
returned for that month — never a sum this code invented.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .accounts import Accounts
from .hoyolab import Hoyolab

LOG = logging.getLogger(__name__)
LOCAL = ZoneInfo("Asia/Shanghai")


def month_key(year: int, month: int) -> str:
    """Format one calendar month as the key used by the local store."""
    return f"{year:04d}-{month:02d}"


def ledger_snapshot(game: str, body: dict) -> dict:
    """Read service dates and currencies without relabeling passes as Mora.

    Returns month, currencies and raw service data; malformed totals fail before
    storage. Existing Genshin history keeps its original table and format.
    """
    value = str(body.get("data_month", ""))
    match = re.fullmatch(r"(20\d{2})[-/]?(0?[1-9]|1[0-2])", value)
    if match:
        key = month_key(int(match[1]), int(match[2]))
    else:
        date = str(body.get("date") or body.get("current_month") or "")
        if (
            not re.match(r"20\d{2}", date)
            or not value.isdigit()
            or not 1 <= int(value) <= 12
        ):
            raise ValueError("Ledger month unavailable")
        key = month_key(int(date[:4]), int(value))
    data = body.get("month_data") or {}
    if game == "gs":
        amounts = {
            "原石": data.get("current_primogems"),
            "摩拉": data.get("current_mora"),
        }
    elif game == "sr":
        amounts = {
            "星琼": data.get("current_hcoin"),
            "通票": data.get("current_rails_pass"),
        }
    else:
        names = {
            "PolychromesData": "菲林",
            "MatserTapeData": "母带",
            "BooponsData": "邦布券",
        }
        amounts = {
            names.get(row.get("data_type"), row.get("data_name")): row.get("count")
            for row in data.get("list", [])
        }
    if not amounts or any(
        not name or type(count) is not int or count < 0
        for name, count in amounts.items()
    ):
        raise ValueError("Ledger currency totals unavailable")
    return {"month": key, "currencies": amounts, "raw": body}


class LedgerStore:
    """Store one snapshot per sender, game, UID and month."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS ledger_months (
                    actor TEXT NOT NULL, game TEXT NOT NULL, uid TEXT NOT NULL,
                    month TEXT NOT NULL, primogems INTEGER NOT NULL,
                    mora INTEGER NOT NULL, collected TEXT NOT NULL, raw TEXT NOT NULL,
                    PRIMARY KEY(actor,game,uid,month)
                );
                CREATE TABLE IF NOT EXISTS ledger_currencies (
                    actor TEXT NOT NULL, game TEXT NOT NULL, uid TEXT NOT NULL,
                    month TEXT NOT NULL, currencies TEXT NOT NULL,
                    collected TEXT NOT NULL, raw TEXT NOT NULL,
                    PRIMARY KEY(actor,game,uid,month)
                );
            """)

    def months(self, actor: str, game: str, uid: str) -> list[str]:
        """Return stored months newest first."""
        with sqlite3.connect(self.path) as db:
            table = "ledger_months" if game == "gs" else "ledger_currencies"
            rows = db.execute(
                f"SELECT month FROM {table} WHERE actor=? AND game=? AND uid=?"
                " ORDER BY month DESC",
                (actor, game, uid),
            ).fetchall()
        return [row[0] for row in rows]

    def get(self, actor: str, game: str, uid: str, month: str) -> dict | None:
        """Return a stored snapshot, or None when that month was never collected."""
        with sqlite3.connect(self.path) as db:
            if game != "gs":
                row = db.execute(
                    "SELECT currencies,collected,raw FROM ledger_currencies WHERE actor=? AND game=? AND uid=? AND month=?",
                    (actor, game, uid, month),
                ).fetchone()
                return (
                    {
                        "currencies": json.loads(row[0]),
                        "collected": row[1],
                        "raw": json.loads(row[2]),
                    }
                    if row
                    else None
                )
            row = db.execute(
                "SELECT primogems,mora,collected,raw FROM ledger_months"
                " WHERE actor=? AND game=? AND uid=? AND month=?",
                (actor, game, uid, month),
            ).fetchone()
        if not row:
            return None
        return {
            "primogems": row[0],
            "mora": row[1],
            "collected": row[2],
            "raw": json.loads(row[3]),
            "currencies": {"原石": row[0], "摩拉": row[1]},
        }

    def save_currencies(
        self, actor: str, game: str, uid: str, snapshot: dict, collected: str
    ) -> bool:
        """Persist a multi-currency month without altering the old Genshin archive."""
        key = snapshot["month"]
        with sqlite3.connect(self.path) as db:
            existed = db.execute(
                "SELECT 1 FROM ledger_currencies WHERE actor=? AND game=? AND uid=? AND month=?",
                (actor, game, uid, key),
            ).fetchone()
            db.execute(
                "INSERT OR REPLACE INTO ledger_currencies VALUES(?,?,?,?,?,?,?)",
                (
                    actor,
                    game,
                    uid,
                    key,
                    json.dumps(snapshot["currencies"], ensure_ascii=False),
                    collected,
                    json.dumps(snapshot["raw"], ensure_ascii=False),
                ),
            )
        return not existed

    def save(
        self,
        actor: str,
        game: str,
        uid: str,
        month: str,
        *,
        primogems: int,
        mora: int,
        raw: dict,
        collected: str,
    ) -> bool:
        """Insert a month, or refresh it when the same month already exists."""
        with sqlite3.connect(self.path) as db:
            exists = db.execute(
                "SELECT 1 FROM ledger_months WHERE actor=? AND game=? AND uid=? AND month=?",
                (actor, game, uid, month),
            ).fetchone()
            db.execute(
                "INSERT OR REPLACE INTO ledger_months VALUES(?,?,?,?,?,?,?,?)",
                (
                    actor,
                    game,
                    uid,
                    month,
                    int(primogems),
                    int(mora),
                    collected,
                    json.dumps(raw, ensure_ascii=False, sort_keys=True),
                ),
            )
        return not exists


class LedgerCollect:
    """Own one daily timer that snapshots the current month for every owner."""

    def __init__(
        self,
        accounts: Accounts,
        gateway: Hoyolab,
        path: Path,
        *,
        hour: int = 0,
        minute: int = 17,
    ):
        self.accounts = accounts
        self.gateway = gateway
        self.store = LedgerStore(path)
        self.hour = hour % 24
        self.minute = minute % 60
        self.task: asyncio.Task | None = None
        self.stopping = False

    def start(self):
        """Start the single timer; repeated calls never create a second one."""
        if self.task is None or self.task.done():
            self.stopping = False
            self.task = asyncio.get_running_loop().create_task(self._loop())

    async def close(self):
        """Cancel and await the timer; stored months are kept."""
        self.stopping = True
        task, self.task = self.task, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _loop(self):
        while not self.stopping:
            try:
                await asyncio.sleep(self._seconds_until_next())
                if self.stopping:
                    return
                await self.collect()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.warning("Miao ledger collection round failed; it retries tomorrow")

    def _seconds_until_next(self, now: datetime | None = None) -> float:
        """Seconds until the next local run time, always positive."""
        now = now or datetime.now(LOCAL)
        target = now.replace(
            hour=self.hour, minute=self.minute, second=0, microsecond=0
        )
        if target <= now:
            target += timedelta(days=1)
        return (target - now).total_seconds()

    async def collect(self, today: date | None = None) -> dict:
        """Snapshot this month and any older month the service still offers.

        Only Genshin's ledger is collected: it is the one endpoint verified against
        a real account, and the other two games answer with a different shape.

        Args:
            today: Local date used only for the collection stamp.

        Returns:
            ``{new, updated, failed}`` counts for this round.
        """
        stamp = (today or date.today()).isoformat()
        tally = {"new": 0, "updated": 0, "failed": 0}
        for owner in self.accounts.credential_owners():
            if self.stopping:
                break
            try:
                await self._collect_owner(owner, stamp, tally)
            except asyncio.CancelledError:
                raise
            except Exception:
                tally["failed"] += 1
        if any(tally.values()):
            LOG.info(
                "Miao ledger collection: new=%s updated=%s failed=%s",
                tally["new"],
                tally["updated"],
                tally["failed"],
            )
        return tally

    async def _collect_owner(self, owner: dict, stamp: str, tally: dict):
        actor, uid = owner["actor"], owner["uid"]
        if owner["game"] != "gs":
            game = owner["game"]
            answer = await self.gateway.query(actor, game, uid, "ys_ledger")
            if answer["retcode"] != 0:
                tally["failed"] += 1
                return
            body = answer["data"]
            snapshot = ledger_snapshot(game, body)
            created = self.store.save_currencies(actor, game, uid, snapshot, stamp)
            tally["new" if created else "updated"] += 1
            for older in body.get("optional_month", []):
                key = str(older)
                if not re.fullmatch(r"20\d{2}[-/]?(?:0?[1-9]|1[0-2])", key):
                    continue  # Historical years must come from the service, never the current local year.
                result = await self.gateway.query(
                    actor,
                    game,
                    uid,
                    "ys_ledger",
                    {"month": key.replace("-", "").replace("/", "")},
                )
                if result["retcode"] != 0:
                    tally["failed"] += 1
                    continue
                snapshot = ledger_snapshot(game, result["data"])
                created = self.store.save_currencies(actor, game, uid, snapshot, stamp)
                tally["new" if created else "updated"] += 1
            return
        current = await self.gateway.query(actor, "gs", uid, "ys_ledger")
        if current["retcode"] != 0:
            tally["failed"] += 1
            return
        body = current["data"]
        month = body.get("data_month")
        year = self._year(body.get("date"), month)
        if type(month) is not int or year is None:
            tally["failed"] += 1
            return
        self._store(actor, uid, month_key(year, month), stamp, body, tally)
        # Older months stay reachable only while the service still lists them.
        # A month number larger than the current one would belong to last year, and
        # the endpoint cannot express that, so those are left alone on purpose.
        for older in body.get("optional_month") or []:
            if type(older) is not int or not 1 <= older <= month - 1:
                continue
            if self.store.get(actor, "gs", uid, month_key(year, older)):
                continue
            answer = await self.gateway.query(
                actor, "gs", uid, "ys_ledger", {"month": older}
            )
            if answer["retcode"] != 0:
                tally["failed"] += 1
                continue
            self._store(
                actor, uid, month_key(year, older), stamp, answer["data"], tally
            )

    @staticmethod
    def _year(value, month) -> int | None:
        """Take the year from the service date; never from the local clock."""
        if not isinstance(value, str) or len(value) < 4 or not value[:4].isdigit():
            return None
        year = int(value[:4])
        return year if 2000 <= year <= 2100 else None

    def _store(
        self, actor: str, uid: str, key: str, stamp: str, body: dict, tally: dict
    ):
        data = body.get("month_data") or {}
        primogems = data.get("current_primogems")
        mora = data.get("current_mora")
        if type(primogems) is not int or type(mora) is not int:
            tally["failed"] += 1
            return
        created = self.store.save(
            actor,
            "gs",
            uid,
            key,
            primogems=primogems,
            mora=mora,
            raw=data,
            collected=stamp,
        )
        tally["new" if created else "updated"] += 1


PRIMARY_CURRENCY = {"gs": "原石", "sr": "星琼", "zzz": "菲林"}
GAME_TITLES = {"gs": "原神", "sr": "星铁", "zzz": "绝区零"}


def _month_payload(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    inner = raw.get("month_data")
    return inner if isinstance(inner, dict) else raw


def _recent_month_keys(today: date, limit: int) -> list[str]:
    year, month = today.year, today.month
    keys = []
    for _ in range(limit):
        keys.append(month_key(year, month))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return keys


def load_ledger_rows(store: "LedgerStore", actor: str, game: str, uid: str) -> list[dict]:
    """Load stored months oldest-first, including the original month key."""
    rows = []
    for key in reversed(store.months(actor, game, uid)):
        item = store.get(actor, game, uid, key)
        if not item:
            continue
        row = dict(item)
        row["month"] = key
        rows.append(row)
    return rows


def select_ledger_rows(
    rows: list[dict], *, year: int | None = None, today: date | None = None, limit: int = 12
) -> tuple[list[dict], bool]:
    """Pick one year, or the latest ``limit`` calendar months ending at ``today``."""
    if year is not None:
        prefix = f"{year:04d}-"
        return [row for row in rows if str(row.get("month", "")).startswith(prefix)], False
    today = today or datetime.now(LOCAL).date()
    wanted = set(_recent_month_keys(today, limit))
    selected = [row for row in rows if row.get("month") in wanted]
    truncated = any(row.get("month") not in wanted for row in rows)
    return selected, truncated


def summarize_ledgers(rows: list[dict], game: str) -> dict:
    """Add stored monthly totals and source groups; never invent a missing month."""
    ordered = sorted(rows, key=lambda row: str(row.get("month", "")))
    currencies: dict[str, int] = {}
    for row in ordered:
        amounts = row.get("currencies") or {}
        if game == "gs" and "原石" not in amounts:
            amounts = {"原石": int(row.get("primogems") or 0), "摩拉": int(row.get("mora") or 0)}
        for name, value in amounts.items():
            if type(value) is int:
                currencies[name] = currencies.get(name, 0) + value
    primary = PRIMARY_CURRENCY.get(game)
    primary_total = currencies.get(primary, 0) if primary else 0
    draws = primary_total // 160
    if game == "sr":
        tickets = currencies.get("通票")
        if type(tickets) is not int:
            tickets = currencies.get("信用点", 0)
        if type(tickets) is int:
            draws += tickets
    peak = None
    if ordered:
        def peak_value(row):
            amounts = row.get("currencies") or {}
            if primary and primary in amounts:
                return amounts[primary]
            if game == "gs":
                return int(row.get("primogems") or 0)
            return max((v for v in amounts.values() if type(v) is int), default=0)

        peak_row = max(ordered, key=peak_value)
        peak = {"month": peak_row["month"], "value": peak_value(peak_row)}
    sources: dict[str, dict] = {}
    for row in ordered:
        for item in _month_payload(row.get("raw")).get("group_by") or []:
            if not isinstance(item, dict):
                continue
            name = item.get("action_name") or item.get("action") or "其他"
            count = item.get("num")
            if type(count) is not int:
                continue
            slot = sources.setdefault(
                name, {"action": name, "action_id": item.get("action_id"), "num": 0}
            )
            slot["num"] += count
    grouped = sorted(sources.values(), key=lambda item: -item["num"])
    total = sum(item["num"] for item in grouped)
    for item in grouped:
        item["percent"] = round(item["num"] * 100 / total) if total else 0
    return {
        "game": game,
        "months": ordered,
        "currencies": currencies,
        "draws": draws,
        "peak": peak,
        "sources": grouped,
    }


def format_ledger_stats(
    game: str,
    uid: str,
    summary: dict,
    *,
    year: int | None = None,
    truncated: bool = False,
) -> str:
    """Plain-text counterpart of Yunzai's ledger-count image."""
    title = GAME_TITLES.get(game, game)
    if year is not None:
        heading = f"{title} {uid} · {year}年统计（{len(summary['months'])} 个月）"
    else:
        heading = f"{title} {uid} · 累计统计（{len(summary['months'])} 个月）"
    lines = [heading]
    currencies = summary.get("currencies") or {}
    if "原石" in currencies:
        lines.append(f"累计原石 {currencies['原石']}（约 {summary.get('draws', 0)} 抽）")
    if "摩拉" in currencies:
        lines.append(f"累计摩拉 {currencies['摩拉']}")
    for name, value in currencies.items():
        if name in {"原石", "摩拉"}:
            continue
        extra = f"（约 {summary.get('draws', 0)} 抽）" if name == PRIMARY_CURRENCY.get(game) else ""
        lines.append(f"累计{name} {value}{extra}")
    peak = summary.get("peak")
    if peak:
        unit = PRIMARY_CURRENCY.get(game, "")
        lines.append(f"最多的月份 {peak['month']}：{unit} {peak['value']}".rstrip())
    if summary["months"]:
        lines.append("按月：")
        for row in summary["months"]:
            amounts = row.get("currencies") or {}
            if game == "gs" and not amounts:
                amounts = {"原石": row.get("primogems"), "摩拉": row.get("mora")}
            detail = "，".join(f"{name} {value}" for name, value in amounts.items())
            lines.append(f"  {row['month']}：{detail}")
    if summary.get("sources"):
        lines.append("来源：")
        for item in summary["sources"]:
            lines.append(f"  {item['action']} {item['num']}（{item['percent']}%）")
    if truncated:
        lines.append("仅展示近 12 个月；更早的月份请发送 #某年原石统计。")
    return "\n".join(lines)
