"""Daily on-host backup of the plugin's own data files.

The 2026-11-01 incident deleted the only real login because no data backup
existed. This task keeps rotating snapshots of the plugin's sqlite databases using
sqlite's backup API (WAL-safe), verifies each copy by reopening it and comparing
row counts, and prunes older generations.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

LOG = logging.getLogger(__name__)
LOCAL = ZoneInfo("Asia/Shanghai")
DATA_FILES = (
    "accounts.sqlite3",
    "wishes.sqlite3",
    "signins.sqlite3",
    "ledger.sqlite3",
    "achievements.sqlite3",
    "hard_challenge.sqlite3",  # 群幽境危战榜快照 + 每个账号的拉取时刻（probe 表）
    "subscriptions.sqlite3",
    "simulations.sqlite3",
    "paylog.sqlite3",
)


def row_counts(path: Path) -> dict[str, int]:
    """Return table row counts so a copy can be compared with its source."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = [
            row[0]
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        ]
        return {
            name: con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            for name in tables
        }
    finally:
        # `with` only commits; on Windows an open handle blocks deletion.
        con.close()


@dataclass(frozen=True)
class BackupResult:
    """One verified snapshot generation."""

    directory: Path
    files: tuple[str, ...]
    rows: int

    @property
    def verified(self) -> bool:
        return bool(self.files) and self.rows >= 0


def snapshot(
    source_dir: Path, keep: int = 7, today: datetime | None = None
) -> BackupResult:
    """Create one verified generation and prune older ones beyond ``keep``.

    Args:
        source_dir: The plugin data directory holding the sqlite files.
        keep: How many generations to keep (including this one).
        today: Override the stamp for tests.

    Returns:
        The created generation. An empty ``files`` tuple means nothing existed
        to back up.

    Raises:
        ValueError: If any copy does not read back with identical row counts.
    """
    now = today or datetime.now(LOCAL)
    stamp = now.strftime("%Y%m%d-%H%M")
    source_dir = Path(source_dir)
    dest = source_dir / "backups" / stamp
    dest.mkdir(parents=True, exist_ok=True)

    written: list[str] = []
    rows = 0
    for name in DATA_FILES:
        source = source_dir / name
        if not source.is_file():
            continue
        target = dest / name
        src = sqlite3.connect(source)
        copy = sqlite3.connect(target)
        try:
            src.backup(copy)
            # Single-file output: a WAL copy grows sidecars as soon as it is read.
            copy.execute("PRAGMA journal_mode=DELETE")
        finally:
            # sqlite3 connections must be closed explicitly; `with` only commits.
            copy.close()
            src.close()
        before = row_counts(source)
        after = row_counts(target)
        if before != after:
            raise ValueError(
                f"{name}: backup does not match source ({before} vs {after})"
            )
        written.append(name)
        rows += sum(after.values())

    _prune(dest.parent, keep)
    return BackupResult(directory=dest, files=tuple(written), rows=rows)


def _prune(generations: Path, keep: int) -> None:
    """Delete older generation directories, newest ``keep`` survive."""
    dirs = sorted(
        (path for path in generations.iterdir() if path.is_dir()),
        key=lambda path: path.name,
        reverse=True,
    )
    for stale in dirs[keep:]:
        try:
            # sqlite files can be read-only; Windows also refuses to remove
            # directories whose files are read-only without clearing the bit.
            for file in stale.rglob("*"):
                if file.is_file():
                    file.chmod(0o644)
            stale.chmod(0o755)
            shutil.rmtree(stale)
        except OSError as error:
            raise ValueError(f"could not prune {stale.name}: {error}") from error


class DataBackup:
    """Own one daily timer that snapshots the data files."""

    def __init__(
        self, source_dir: Path, *, hour: int = 4, minute: int = 17, keep: int = 7
    ):
        self.source_dir = Path(source_dir)
        self.hour = hour % 24
        self.minute = minute % 60
        self.keep = keep
        self.task: asyncio.Task | None = None
        self.stopping = False

    def start(self):
        """Start the single timer; repeated calls never create a second one."""
        if self.task is None or self.task.done():
            self.stopping = False
            self.task = asyncio.get_running_loop().create_task(self._loop())

    async def close(self):
        """Cancel and await the timer; existing generations are kept."""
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
                snapshot(self.source_dir, self.keep)
            except asyncio.CancelledError:
                raise
            except Exception:
                # One failed round must not stop tomorrow's backup.
                LOG.warning("Miao data backup round failed; it retries tomorrow")

    def _seconds_until_next(self, now: datetime | None = None) -> float:
        """Seconds until the next local run time, always positive."""
        now = now or datetime.now(LOCAL)
        target = now.replace(
            hour=self.hour, minute=self.minute, second=0, microsecond=0
        )
        if target <= now:
            target += timedelta(days=1)
        return (target - now).total_seconds()
