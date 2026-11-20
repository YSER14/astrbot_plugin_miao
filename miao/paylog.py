"""Summarize Genshin crystal top-ups and monthly cards from official logs.

The upstream Yunzai payLog reads GetCrystalLog plus 680-primogem battle-pass
entries from GetPrimogemLog, using a customer-service (csc) authkey. This
module only aggregates rows already fetched through that same official chain;
it never invents amounts or contacts the network itself.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

# Crystal counts and first-purchase doubles, in Yunzai payLogData.js order:
# battle pass (大月卡), welkin (小月卡), then 648/328/198/98/30/6 packs.
CRYSTAL_AMOUNTS = (680, 300, 8080, 3880, 2240, 1090, 330, 60)
DOUBLE_AMOUNTS = (0, 0, 12960, 6560, 3960, 1960, 600, 120)
RMB_PRICES = (68, 30, 648, 328, 198, 98, 30, 6)
TIER_LABELS = ("大月卡", "小月卡", "648", "328", "198", "98", "30", "6")
BATTLE_PASS_CRYSTALS = 680


def _row_amount(row) -> int:
    if isinstance(row, dict):
        raw = row.get("add_num", row.get("amount"))
    else:
        raw = getattr(row, "amount", None)
        if raw is None:
            raw = getattr(row, "add_num", None)
    return int(raw)


def _row_id(row) -> int:
    if isinstance(row, dict):
        raw = row.get("id", 0)
    else:
        raw = getattr(row, "id", 0)
    return int(raw)


def _row_time(row) -> datetime:
    if isinstance(row, dict):
        value = row.get("datetime", row.get("time"))
    else:
        value = getattr(row, "time", None)
        if value is None:
            value = getattr(row, "datetime", None)
    if isinstance(value, datetime):
        return value
    text = str(value or "")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError("充值记录缺少有效时间，未保存。")


def _classify(amount: int) -> int | None:
    for index, expected in enumerate(CRYSTAL_AMOUNTS):
        if amount == expected or amount == DOUBLE_AMOUNTS[index]:
            return index
    return None


def filtrate_pay_data(crystal_rows, primogem_rows, uid: str) -> dict:
    """Group official produce-side rows the way Yunzai payLogData.filtrateData does."""
    combined = []
    for row in crystal_rows or []:
        combined.append(row)
    for row in primogem_rows or []:
        if _row_amount(row) == BATTLE_PASS_CRYSTALS:
            combined.append(row)
    if not combined:
        raise ValueError("未获取到您的任何充值数据")
    combined = sorted(combined, key=_row_id)
    month_data: list[dict] = []
    crystal = 0
    current_key = None
    bucket = None
    for row in combined:
        amount = _row_amount(row)
        if amount < 0:
            continue
        when = _row_time(row)
        key = (when.year, when.month)
        if key != current_key:
            current_key = key
            bucket = {
                "year": when.year,
                "month": f"{when.month}月",
                "payNum": [0] * len(CRYSTAL_AMOUNTS),
            }
            month_data.append(bucket)
        index = _classify(amount)
        if index is None:
            continue
        bucket["payNum"][index] += 1
        if amount != BATTLE_PASS_CRYSTALS:
            crystal += amount
    for item in month_data:
        item["rmb"] = sum(
            count * price for count, price in zip(item["payNum"], RMB_PRICES)
        )
    return {"uid": str(uid), "crystal": crystal, "monthData": month_data}


def month_spending(data: dict) -> list[dict]:
    """Return each month with its RMB total, matching Yunzai getBarData."""
    return [
        {"type": item["month"], "year": item.get("year"), "sales": item.get("rmb", 0)}
        for item in data.get("monthData", [])
    ]


def total_rmb(data: dict) -> int:
    return sum(item["sales"] for item in month_spending(data))


def tier_totals(data: dict) -> list[tuple[str, int]]:
    totals = [0] * len(TIER_LABELS)
    for item in data.get("monthData", []):
        for index, count in enumerate(item.get("payNum", [])):
            totals[index] += count
    return list(zip(TIER_LABELS, totals))


def format_pay_text(data: dict) -> str:
    """Plain-text counterpart of Yunzai's payLog image (no chart)."""
    spending = month_spending(data)
    total = total_rmb(data)
    lines = [
        f"充值统计 UID {data.get('uid', '')}",
        f"总消费 ￥{total}",
        f"总结晶 {data.get('crystal', 0)}",
    ]
    if spending:
        peak = max(spending, key=lambda row: row["sales"])
        lines.append(f"消费最多 {peak['type']}（￥{peak['sales']}）")
    counted = [f"{name} {count}" for name, count in tier_totals(data) if count]
    if counted:
        lines.append("累计：" + " · ".join(counted))
    for item in data.get("monthData", []):
        parts = [
            f"{name} {count}"
            for name, count in zip(TIER_LABELS, item.get("payNum", []))
            if count
        ]
        detail = " · ".join(parts) if parts else "无识别出的档位"
        lines.append(f"{item['month']} ￥{item.get('rmb', 0)}")
        lines.append(f"  {detail}")
    return "\n".join(lines)


class PayLogStore:
    """Persist one summarized pay log per real sender and UID."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS pay_logs (
                    actor TEXT NOT NULL,
                    uid TEXT NOT NULL,
                    updated TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY(actor, uid)
                )
                """
            )

    def get(self, actor: str, uid: str) -> dict | None:
        with sqlite3.connect(self.path) as db:
            row = db.execute(
                "SELECT payload FROM pay_logs WHERE actor=? AND uid=?",
                (actor, uid),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, actor: str, uid: str, data: dict) -> None:
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        with sqlite3.connect(self.path) as db:
            db.execute(
                "INSERT OR REPLACE INTO pay_logs VALUES(?,?,datetime('now'),?)",
                (actor, uid, payload),
            )
