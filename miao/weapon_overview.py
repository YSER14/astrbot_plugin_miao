"""Summarize equipped Genshin weapons the way Yunzai weapon.js does.

Miyoushe only returns weapons currently worn by owned characters. This module
never invents unequipped inventory, star filters, or missing rarity/type.
"""

from __future__ import annotations

import re

WEAPON_TYPES = ("单手剑", "双手剑", "长柄武器", "弓", "法器")
TYPE_BY_CODE = {1: "单手剑", 2: "双手剑", 3: "长柄武器", 4: "法器", 5: "弓"}
TYPE_BY_PREFIX = {"11": "单手剑", "12": "双手剑", "13": "长柄武器", "14": "法器", "15": "弓"}
STAR_TOKENS = (("五星", 5), ("5星", 5), ("四星", 4), ("4星", 4))
STAR_LABELS = {5: "五星", 4: "四星"}
ACTIVITY_WEAPONS = frozenset(
    {
        "降临之剑",
        "掠食者",
        "嘟嘟可故事集",
        "风花之颂",
        "腐殖之剑",
        "衔珠海皇",
        "「渔获」",
        "竭泽",
        "辰砂之纺锤",
        "证誓之明瞳",
        "落霞",
        "笼钓瓶一心",
        "风信之锋",
        "东花坊时雨",
        "饰铁之花",
        "鹮穿之喙",
        "灰河渡手",
        "无垠蔚蓝之歌",
        "「究极霸王超级魔剑」",
    }
)


def _int(value):
    return value if type(value) is int else None



def parse_weapon_command(text: str) -> tuple[bool, frozenset[int] | None]:
    """Recognize weapon-overview commands and any requested star filter."""
    if text == "背包武器":
        return True, None
    match = re.fullmatch(
        r"((?:我的|五星|四星|5星|4星)*)武器(?:背包)?(?:\s+\d{1,20})?",
        text,
    )
    if not match:
        return False, None
    found = {rarity for token, rarity in STAR_TOKENS if token in match[1]}
    return True, frozenset(found) if found else None


def weapon_type_name(weapon: dict) -> str | None:
    """Read an official type label, or infer it from type id / weapon id prefix."""
    label = weapon.get("type_name") or weapon.get("weapon_type_name")
    if isinstance(label, str) and label in WEAPON_TYPES:
        return label
    code = weapon.get("type", weapon.get("weapon_type"))
    if isinstance(code, str) and code in WEAPON_TYPES:
        return code
    if type(code) is int and code in TYPE_BY_CODE:
        return TYPE_BY_CODE[code]
    ident = weapon.get("id")
    if ident is not None:
        return TYPE_BY_PREFIX.get(str(ident)[:2])
    return None


def _read_character(row: dict) -> dict:
    base = row.get("base") if isinstance(row.get("base"), dict) else {}
    return {
        "name": base.get("name") or row.get("name") or "角色",
        "level": _int(base.get("level", row.get("level"))),
        "rarity": _int(base.get("rarity", row.get("rarity"))),
    }


def _read_weapon(row: dict) -> dict:
    weapon = row.get("weapon") if isinstance(row.get("weapon"), dict) else {}
    affix = weapon.get("affix_level", weapon.get("affix"))
    return {
        "name": weapon.get("name") or "未返回武器",
        "level": _int(weapon.get("level")),
        "rarity": _int(weapon.get("rarity")),
        "affix": _int(affix),
        "type": weapon_type_name(weapon),
    }


def _sort_keys(character: dict, weapon: dict) -> tuple[int, int]:
    weapon_level = weapon["level"] or 0
    weapon_rarity = weapon["rarity"] or 0
    affix = weapon["affix"] or 0
    role_level = character["level"] or 0
    role_rarity = character["rarity"] or 0
    first = weapon_level + (weapon_rarity - 4) * 20
    if weapon_level >= 20:
        first += role_level
    if weapon["name"] not in ACTIVITY_WEAPONS:
        first += affix * 5
    primary = (
        weapon_rarity * 1000000
        + affix * 100000
        + weapon_level * 1000
        + role_rarity * 100
        + role_level
    )
    return primary, first


def build_weapon_overview(rows, rarities: frozenset[int] | None = None) -> dict:
    """Keep equipped weapons at rarity 2+ and optionally keep one star rating."""
    items = []
    count = {"five": 0, "four": 0, "three": 0}
    for name in WEAPON_TYPES:
        count[name] = 0
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        character = _read_character(row)
        weapon = _read_weapon(row)
        if weapon["rarity"] is not None and weapon["rarity"] <= 1:
            continue
        if rarities is not None and weapon["rarity"] not in rarities:
            continue
        if weapon["rarity"] == 5:
            count["five"] += 1
        elif weapon["rarity"] == 4:
            count["four"] += 1
        elif weapon["rarity"] == 3:
            count["three"] += 1
        if weapon["type"] in count:
            count[weapon["type"]] += 1
        primary, first = _sort_keys(character, weapon)
        items.append(
            {
                "role_name": character["name"],
                "role_level": character["level"],
                "role_rarity": character["rarity"],
                "name": weapon["name"],
                "rarity": weapon["rarity"],
                "level": weapon["level"],
                "affix_level": weapon["affix"],
                "type": weapon["type"],
                "sort": primary,
                "firstSort": first,
            }
        )
    items.sort(key=lambda item: (item["sort"], item["firstSort"]), reverse=True)
    return {"list": items, "count": count}


def _fmt_level(value) -> str:
    return f"Lv.{value}" if type(value) is int else "Lv.未知"


def format_weapon_overview(
    uid: str, data: dict, rarities: frozenset[int] | None = None
) -> str:
    """Plain-text counterpart of Yunzai's equipped-weapon card."""
    items = data.get("list") or []
    count = data.get("count") or {}
    if rarities:
        label = "/".join(STAR_LABELS[item] for item in sorted(rarities, reverse=True))
        equipped = f"已装备 {len(items)} 把{label}"
    else:
        equipped = f"已装备 {len(items)} 把"
    lines = [
        f"武器总览 UID {uid}（{equipped}；米游社不提供未装备库存）",
        f"五星 {count.get('five', 0)} · 四星 {count.get('four', 0)} · 三星 {count.get('three', 0)}",
        " · ".join(f"{name} {count.get(name, 0)}" for name in WEAPON_TYPES),
    ]
    if not items:
        lines.append("没有可展示的已装备武器。")
        return "\n".join(lines)
    for item in items:
        rarity = f"★{item['rarity']}" if type(item["rarity"]) is int else "★?"
        affix = (
            f"精炼{item['affix_level']}"
            if type(item["affix_level"]) is int
            else "精炼未知"
        )
        lines.append(
            f"{item['role_name']} {_fmt_level(item['role_level'])} · {item['name']} {rarity} {_fmt_level(item['level'])} {affix}"
        )
    return "\n".join(lines)
