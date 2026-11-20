"""HoyoMaterialPack 原神材料背包。

MaterialPack(runtime, accounts, gateway).read(actor, uid) 返回分类、周本分组和数据源状态。
根据 devil233-ui/HoyoMaterialPack d17a146779757d2efb28ed2eae0c7a3123a830ed，
沿用大地图的材料数量、养成计算器的差额、喵喵的材料字典和原版的合并口径。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

import httpx

from .accounts import game_server

HOST = "https://api-takumi.mihoyo.com"
MAP_PATH = HOST + "/common/map_user/ys_obc/v1"
MAP_ARGS = {"map_id": 2, "app_sn": "ys_obc", "lang": "zh-cn"}
CALCULATOR = HOST + "/event/e20200928calculate/v1"
MAP_REFERER = "https://act.mihoyo.com"
CALCULATOR_REFERER = "https://webstatic.mihoyo.com"
COMPUTE_BATCH = 100
LABEL_TTL = 86_400
MATERIAL_CATEGORIES = {
    "周本": ("weekly",),
    "天赋": ("talent",),
    "武器": ("weapon",),
    "特产": ("specialty",),
    "boss": ("boss",),
    "角色突破": ("gem",),
    "培养": ("monster", "normal"),
    "矿物": ("ore",),
    "木材": ("wood",),
    "道具": ("adventureItem",),
    "其他": ("other",),
}
TREE_TYPES = (
    ("特产", "specialty"),
    ("矿物", "ore"),
    ("武器突破", "weapon"),
    ("角色培养", "boss"),
    ("角色突破", "gem"),
    ("收集物", "adventureItem"),
    ("宝箱", "adventureItem"),
    ("道具", "adventureItem"),
    ("普通", "normal"),
    ("精英", "monster"),
    ("首领", "monster"),
    ("角色与武器培养", "monster"),
    ("木材", "wood"),
)


def map_labels(nodes: list, parents: tuple = ()) -> dict:
    """将大地图树压成标签 ID 到名称和分类路径。"""
    labels = {}
    for node in nodes:
        ancestry = (*parents, node["name"])
        if node.get("children"):
            labels.update(map_labels(node["children"], ancestry))
        else:
            labels[str(node["id"])] = (node["name"], "-".join(ancestry))
    return labels


def calculator_items(rows: list[dict], kind: str) -> list[dict]:
    """沿用原版的满级计算项目，用计算需求和差额反推材料持有量。"""
    items = []
    for row in rows:
        if type(row.get("id")) is not int or row["id"] in {117, 118}:
            continue
        if kind == "avatar":
            if row.get("name") == "旅行者":
                continue
            skills = [
                {"id": skill["group_id"], "level_current": 1, "level_target": 10}
                for skill in row.get("skill_list") or []
                if skill.get("max_level", 0) > 1 and skill.get("group_id")
            ]
            if skills:
                items.append(
                    {
                        "avatar_id": row["id"],
                        "avatar_level_current": 1,
                        "avatar_level_target": 90,
                        "skill_list": skills,
                    }
                )
        else:
            maximum = (
                70 if row.get("weapon_level", 5) <= 2 else (row.get("max_level") or 90)
            )
            items.append(
                {
                    "weapon": {
                        "id": row["id"],
                        "level_current": 1,
                        "level_target": maximum,
                    }
                }
            )
    return items


def material_name_index(runtime: Path) -> dict:
    """读取现有喵喵原神材料字典，保留同组各稀有度条目。"""
    path = runtime / "plugins/miao-plugin/resources/meta-gs/material/data.json"
    if not path.is_file():
        return {}
    records = json.loads(path.read_text(encoding="utf-8"))
    return {
        str(item[key]): item
        for family in records.values()
        for item in [family, *family.get("items", {}).values()]
        for key in ("name", "id")
        if key in item
    }


def classify(name: str, ident: str, labels: dict, metadata: dict) -> str:
    if name == "智识之冕":
        return "talent"
    if name == "摩拉":
        return "other"
    kind = (metadata.get(name) or {}).get("type")
    if kind in {
        "boss",
        "gem",
        "weapon",
        "monster",
        "normal",
        "talent",
        "specialty",
        "weekly",
    }:
        return kind
    if re.search(r"的(教导|指引|哲学)$", name):
        return "talent"
    _, parent = labels.get(ident, ("", ""))
    return next((kind for label, kind in TREE_TYPES if label in parent), "other")


def grouped_materials(counts: dict, calculations: list, labels: dict, metadata: dict):
    """按原版取两来源的较大数量，按周本来源分组，同类材料按 ID 排序。"""
    merged = {}
    weekly_names = {}
    for ident, count in counts.items():
        if type(count) is not int or count <= 0:
            continue
        item = metadata.get(ident) or {}
        name = labels.get(ident, ("", ""))[0] or item.get("name")
        if name:
            merged[name] = (ident, count)

    for result in calculations:
        for sources in (result.get("overall_material_consume") or {}).values():
            for source in sources or []:
                if (
                    not isinstance(source, dict)
                    or source.get("material_source") != "MT_WEEKLY_DUNGEON"
                ):
                    continue
                boss = (source.get("monster") or {}).get("monster_name")
                if boss:
                    weekly_names.update(
                        {str(mat["id"]): boss for mat in source.get("consume") or []}
                    )
        for item in result.get("overall_consume") or []:
            name = item.get("name")
            wanted = item.get("num")
            lacking = item.get("lack_num")
            if (
                not isinstance(name, str)
                or type(wanted) is not int
                or type(lacking) is not int
            ):
                continue
            owned = wanted - lacking
            if owned >= 0 and (name not in merged or owned > merged[name][1]):
                merged[name] = (str(item.get("id") or ""), owned)
    groups, weekly = {}, {}
    for name, (ident, count) in sorted(
        merged.items(),
        key=lambda pair: (
            pair[0] != "摩拉",
            pair[0] == "智识之冕",
            -int(pair[1][0]) if pair[1][0].isdecimal() else 0,
        ),
    ):
        boss = weekly_names.get(ident)
        category = "weekly" if boss else classify(name, ident, labels, metadata)
        item = (name, count)
        groups.setdefault(category, []).append(item)
        if boss:
            weekly.setdefault(boss, []).append(item)
    return groups, weekly


def response_data(response: httpx.Response) -> dict:
    """只接受成功的官方结构。错误响应只保留数字状态。"""
    response.raise_for_status()
    payload = response.json()
    value = payload.get("data")
    if payload.get("retcode") != 0 or not isinstance(value, dict):
        code = payload.get("retcode")
        raise ValueError(
            f"官方接口返回 {code}" if type(code) is int else "官方接口响应无法解析"
        )
    return value


class MaterialPack:
    """客户端只向米哈游固定接口发请求，计算器复用本插件的所有权校验。"""

    def __init__(self, runtime, accounts, gateway):
        self.runtime = Path(runtime)
        self.accounts = accounts
        self.gateway = gateway
        self.labels = {}
        self.labels_at = 0.0
        self.slots = asyncio.Semaphore(2)

    async def _labels(self, client) -> dict:
        if not self.labels or time.monotonic() - self.labels_at > LABEL_TTL:
            payload = response_data(
                await client.get(MAP_PATH + "/map/label/tree", params=MAP_ARGS)
            )
            self.labels = map_labels(payload["tree"])
            self.labels_at = time.monotonic()
        return self.labels

    async def _counts(self, client, actor, uid, cookies) -> dict:
        # 原版大地图接口从登录推断角色，一份 Cookie 对应多个已绑定 UID 时需要服务端确认。
        same_account = [
            role["uid"]
            for role in self.accounts.list(actor, "gs")
            if role["has_credentials"]
            and self.accounts.credentials(actor, "gs", role["uid"]) == cookies
        ]
        data = response_data(
            await client.get(
                MAP_PATH + "/user/sync_game_material_info",
                params=MAP_ARGS,
                headers={"Referer": MAP_REFERER},
            )
        )
        reported = str(data.get("game_uid") or data.get("role_id") or "")
        if (reported and reported != uid) or (not reported and len(same_account) > 1):
            raise ValueError("大地图未确认所选 UID")
        return data["material_info"]

    async def _catalog(self, client, kind) -> list[dict]:
        body = {"page": 1, "size": 1000}
        if kind == "avatar":
            body["is_all"] = True
        else:
            body["weapon_levels"] = [1, 2, 3, 4, 5]
        data = response_data(
            await client.post(
                f"{CALCULATOR}/{kind}/list",
                json=body,
                headers={"Referer": CALCULATOR_REFERER},
            )
        )
        return calculator_items(data["list"], kind)

    async def read(self, actor: str, uid: str):
        cookies = self.accounts.credentials(actor, "gs", uid)
        if not cookies:
            raise ValueError("材料背包查询需要本人扫码登录。")
        if game_server("gs", uid).startswith("os_"):
            raise ValueError("原版材料背包使用国服米游社大地图和养成计算器。")
        async with self.slots:
            async with httpx.AsyncClient(
                cookies=cookies, timeout=12, follow_redirects=False, trust_env=False
            ) as client:
                labels, counts, avatars, weapons = await asyncio.gather(
                    self._labels(client),
                    self._counts(client, actor, uid, cookies),
                    self._catalog(client, "avatar"),
                    self._catalog(client, "weapon"),
                    return_exceptions=True,
                )
            calculations = []
            complete = True
            for items in (avatars, weapons):
                if not isinstance(items, list) or not items:
                    complete = False
                    continue
                for start in range(0, len(items), COMPUTE_BATCH):
                    result = await self.gateway.query(
                        actor,
                        "gs",
                        uid,
                        "compute",
                        {"body": {"items": items[start : start + COMPUTE_BATCH]}},
                    )
                    payload = result.get("data") or {}
                    if (
                        result.get("retcode") == 0
                        and payload.get("has_user_info")
                        and isinstance(payload.get("overall_consume"), list)
                    ):
                        calculations.append(payload)
                    else:
                        complete = False
        if self.accounts.credentials(actor, "gs", uid) != cookies:
            raise ValueError("查询期间登录已变化，请重试。")
        if not isinstance(counts, dict) and not calculations:
            raise ValueError(
                "大地图和养成计算器都未返回背包库存，请检查米游社授权后重试。"
            )
        groups, weekly = grouped_materials(
            counts if isinstance(counts, dict) else {},
            calculations,
            labels if isinstance(labels, dict) else {},
            material_name_index(self.runtime),
        )
        return (
            groups,
            weekly,
            isinstance(counts, dict) and isinstance(labels, dict),
            bool(calculations) and complete,
        )
