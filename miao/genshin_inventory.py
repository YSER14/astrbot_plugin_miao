"""原神材料、Boss 和注册时间的 QQ 指令。

例：GenshinInventory(runtime, accounts, gateway, engine).handle(event, reply)。
指令使用当前本人绑定。群 Boss 排名只汇总该群主动查询的记录。
"""

from __future__ import annotations

import re

import httpx

from .cards import mask_uid
from .engine import EngineError
from .genshin_material_pack import MATERIAL_CATEGORIES, MaterialPack
from .genshin_registration import GenshinRegistration, registration_display
from .genshin_world_boss import WorldBosses

MATERIAL = re.compile(
    rf"^#?(?:原神)?({'|'.join(MATERIAL_CATEGORIES)}|全部)?(?:材料|素材)背包(升序|降序)?$",
    re.IGNORECASE,
)
BOSS = re.compile(r"^#?(?:原神)?(?:世界)?\s*boss\s*击杀(排行)?$", re.IGNORECASE)
REGISTRATION = re.compile(r"^#?(刷新)?(?:我的)?(?:原神)?注册时间$")
DISPLAY_CATEGORY = {
    category: label
    for label, categories in MATERIAL_CATEGORIES.items()
    for category in categories
}


async def send_pages(event, reply, title: str, lines: list[str]):
    """用本插件原有合并转发发送长表，短结果直接显示。"""
    pages, page = [], title
    for line in lines:
        if len(page) + len(line) + 1 > 1050:
            pages.append(page)
            page = title
        page += "\n" + line
    pages.append(page)
    if len(pages) == 1:
        await reply(pages[0])
        return
    await reply(
        {
            "type": "forward",
            "nodes": [
                {"user_id": event.self_id, "nickname": "喵喵", "message": message}
                for message in pages
            ],
        }
    )


def material_lines(groups, weekly, category, order, map_ok, calculator_ok):
    """显示选中分类与上游库存口径。未取得的数据源会标记为缺失。"""
    lines = []
    if not map_ok:
        lines.append("大地图库存暂不可用，以下为养成计算器可查的部分。")
    if not calculator_ok:
        lines.append("养成计算器数据不完整，部分材料或周本分组可能缺失。")
    else:
        lines.append("养成计算器的持有量受官方上限影响。")
    if category == "周本" and weekly:
        ordered = sorted(
            weekly.items(),
            key=lambda entry: sum(count for _, count in entry[1]),
            reverse=order != "升序",
        )
        for boss, items in ordered:
            lines.append(f"【{boss}】合计 {sum(count for _, count in items):,}")
            lines.extend(f"{name} × {count:,}" for name, count in items)
        mapped_names = {name for entries in weekly.values() for name, _ in entries}
        groups = {
            "weekly": [
                (name, count)
                for name, count in groups.get("weekly", [])
                if name not in mapped_names
            ]
        }
    for key in MATERIAL_CATEGORIES.get(category, groups):
        items = groups.get(key)
        if items:
            lines.append(f"【{DISPLAY_CATEGORY.get(key, key)}】")
            lines.extend(f"{name} × {count:,}" for name, count in items)
    if not any(line.startswith("【") for line in lines):
        lines.append("本次返回中没有这个分类的材料。")
    return lines


class GenshinInventory:
    """匹配原版指令并把身份、错误提示和输出接入 AstrBot。"""

    def __init__(self, runtime, accounts, gateway, engine=None):
        self.accounts = accounts
        self.materials = MaterialPack(runtime, accounts, gateway)
        self.bosses = WorldBosses(accounts, gateway)
        self.registration = GenshinRegistration(accounts)

    async def handle(self, event, reply, *, roster=None) -> bool:
        if event.game != "gs":
            return False
        material = MATERIAL.fullmatch(event.text)
        boss = BOSS.fullmatch(event.text)
        registration = REGISTRATION.fullmatch(event.text)
        if not (material or boss or registration):
            return False

        if boss and boss[1]:
            if event.private or not event.group_id:
                await reply("世界 Boss 击杀排行请在要查询的群里发送。")
                return True
            try:
                ranks = self.bosses.leaders(event, await roster() if roster else [])
            except EngineError:
                await reply("暂时无法取得当前群成员，稍后再试。")
                return True
            lines = [
                f"{name} · {count:,} 次 · {member}" for name, count, member in ranks
            ]
            if not lines:
                lines = ["群内还没有记录，群成员可以发送 #世界Boss击杀 加入统计。"]
            await send_pages(event, reply, "世界 Boss 击杀排行", lines)
            return True

        owned = self.accounts.selected(event.actor, "gs")
        if not owned or not owned["has_credentials"]:
            await reply("请先通过扫码登录本人原神账号。")
            return True
        uid = str(owned["uid"])
        masked = mask_uid(uid)
        try:
            if boss:
                regions = await self.bosses.read(event, uid)
                lines = [
                    line
                    for region, entries in regions
                    for line in (
                        f"【{region}】",
                        *(f"{name} × {count:,}" for name, count in entries),
                    )
                ]
                title = f"世界 Boss 击杀 · {masked}"
            elif registration:
                stamp, stale = await self.registration.read(
                    event.actor, uid, refresh=bool(registration[1])
                )
                lines = [registration_display(stamp)]
                if stale:
                    lines.append("本次刷新失败，显示此前核验的日期。")
                title = f"原神注册时间 · {masked}"
            else:
                groups, weekly, map_ok, calculator_ok = await self.materials.read(
                    event.actor, uid
                )
                category = (material[1] or "").casefold()
                lines = material_lines(
                    groups, weekly, category, material[2], map_ok, calculator_ok
                )
                title = f"原神{category}材料背包 · {masked}"
        except ValueError as error:
            await reply(str(error))
            return True
        except httpx.HTTPError:
            await reply("米游社接口暂时不可用，请稍后重试。")
            return True
        await send_pages(event, reply, title, lines)
        return True
