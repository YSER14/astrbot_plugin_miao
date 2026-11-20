"""Plugin-Example 世界 Boss 查询与每只 Boss 的群最高击杀数。

上游 Tloml-Starry/Plugin-Example d89418bd5b8498393ad3a6bc2ec38d60a1da41ec。
WorldBosses(accounts, gateway).read(event, uid) 读取官方 index 的 world_explorations，
并为在本群主动查询过的账号保存快照。凭据仍由本插件的账号网关处理。
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .accounts import actor_key
from .cards import mask_uid

# 原版随 devil233-ui/resources 提供的地区排序和排除项。没有列到的新地区排在后面。
REGION_ORDER = (
    "蒙德",
    "龙脊雪山",
    "璃月",
    "稻妻",
    "渊下宫",
    "层岩巨渊",
    "须弥",
    "枫丹",
    "沉玉谷",
    "纳塔",
)
EXCLUDED_REGIONS = {
    "沉玉谷·上谷",
    "沉玉谷·南陵",
    "来歆山",
    "层岩巨渊·地下矿区",
    "旧日之海",
}


def world_bosses(data: dict) -> list[tuple[str, list[tuple[str, int]]]]:
    """提取官方计数。未返回的数量无从推断，跳过相应条目。"""
    regions = []
    for region in data.get("world_explorations") or []:
        name = region.get("name") or ""
        if not name or name in EXCLUDED_REGIONS:
            continue
        bosses = []
        for boss in region.get("boss_list") or []:
            boss_name = boss.get("name")
            count = boss.get("kill_num")
            if (
                isinstance(boss_name, str)
                and boss_name
                and type(count) is int
                and count >= 0
            ):
                bosses.append((boss_name, count))
        if bosses:
            regions.append((name, bosses))
    order = {name: i for i, name in enumerate(REGION_ORDER)}
    return sorted(regions, key=lambda entry: order.get(entry[0], len(order)))


class WorldBosses:
    """保存独立群榜，并按当前群成员及仍存在的账号绑定过滤。"""

    def __init__(self, accounts, gateway):
        self.accounts = accounts
        self.gateway = gateway
        self.path = Path(accounts.path).with_name("genshin_world_boss.sqlite3")

    def _connection(self):
        db = sqlite3.connect(self.path)
        db.execute(
            "CREATE TABLE IF NOT EXISTS snapshots "
            "(room TEXT, actor TEXT, uid TEXT, bosses TEXT NOT NULL, "
            "PRIMARY KEY(room, actor, uid))"
        )
        return db

    @staticmethod
    def _room(event) -> str:
        return actor_key(event.platform, event.self_id, event.group_id)

    async def read(self, event, uid: str):
        result = await self.gateway.query(event.actor, "gs", uid, "index")
        if result["retcode"] != 0:
            raise ValueError(result["message"])
        regions = world_bosses(result["data"])
        if not regions:
            raise ValueError("米游社战绩未返回世界 Boss 击杀数，群榜快照未更新。")
        if event.group_id and not event.private:
            bosses = {}
            for _, entries in regions:
                for name, count in entries:
                    bosses[name] = max(count, bosses.get(name, 0))
            with closing(self._connection()) as db, db:
                db.execute(
                    "INSERT INTO snapshots VALUES(?,?,?,?) ON CONFLICT(room,actor,uid) "
                    "DO UPDATE SET bosses=excluded.bosses",
                    (
                        self._room(event),
                        event.actor,
                        uid,
                        json.dumps(bosses, ensure_ascii=False),
                    ),
                )
        return regions

    def leaders(self, event, roster: list[dict]) -> list[tuple[str, int, str]]:
        if not self.path.is_file() or not roster:
            return []
        active = {
            (person["actor"], person["uid"]): str(person.get("name") or "").strip()
            for person in roster
            if person.get("actor")
            and person.get("uid")
            and person.get("has_credentials", True)
        }
        with closing(self._connection()) as db:
            snapshots = db.execute(
                "SELECT actor,uid,bosses FROM snapshots WHERE room=? ORDER BY actor,uid",
                (self._room(event),),
            ).fetchall()
        leaders = {}
        for actor, uid, document in snapshots:
            if (actor, uid) not in active:
                continue
            member = " ".join(active[(actor, uid)].split())[:32] or mask_uid(uid)
            for boss, count in json.loads(document).items():
                if boss not in leaders or count > leaders[boss][0]:
                    leaders[boss] = (count, member)
        return [
            (boss, count, member)
            for boss, (count, member) in sorted(
                leaders.items(), key=lambda entry: (-entry[1][0], entry[0])
            )
        ]
