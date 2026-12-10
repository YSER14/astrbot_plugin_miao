"""Own account and daily-game commands that have no native Miao handler.

The original MIT worker remains the sole owner of panels, damage and scoring.
These commands share its bindings and query gateway rather than implementing a
second account system. Replies contain no private credential material.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from datetime import datetime

import httpx

from . import activities, weapon_detail
from . import codes as codes_module
from .accounts import Accounts
from .cards import GAME_NAMES as NAMES
from .cards import daily_note_view, duration, mask_uid, send_card, transformer_left
from .engine import EngineError
from .global_rank import stygian_ranks
from .hard_rank import summary as hard_rank_summary
from .hoyolab import Hoyolab
from .ledger import (
    LOCAL,
    format_ledger_stats,
    ledger_snapshot,
    load_ledger_rows,
    select_ledger_rows,
    summarize_ledgers,
)
from .messages import Incoming, at_reply
from .settings import NATIVE_COMMANDS
from .wishes import Wishes

LEDGER_MONTH_NAMES = {
    "一": "1",
    "二": "2",
    "两": "2",
    "三": "3",
    "四": "4",
    "五": "5",
    "六": "6",
    "七": "7",
    "八": "8",
    "九": "9",
    "十": "10",
    "十一": "11",
    "十二": "12",
}

PRIVATE_INPUT = re.compile(
    r"(?:ltoken(?:_v2)?|cookie_token(?:_v2)?|stoken(?:_v2)?|authkey)\s*=", re.I
)
# The archive parser rejects larger documents too; this stops the download first.
ARCHIVE_LIMIT = 32 * 1024 * 1024
# Upstream rules: #上传<角色>照片 / #上传<角色>面板图
UPLOAD = re.compile(r"^上传.*(?:照片|面板图)$")
# Upstream rule for #原图; without a quoted card it returns false and stays silent.
ORIGINAL = re.compile(r"^(?:获取|给我|我要|求|发|发下|发个|发一下)?原图(?:吧|呗)?$")

# 原版战斗卡：这几条裸命令交给上游出图（不是原生文字），命令名要与用户输入的正文完全一致。
# 上游自己认「单人 / 多人 / 最佳 / 上期」这些参数，写了参数的命令不命中这里，本来就直接交给上游。
BATTLE_CARDS = frozenset(
    {
        "剧诗",
        "剧诗数据",
        "剧诗圣牌",
        "剧诗圣牌收藏",
        "圣牌收藏",
        "幻想剧诗",
        "幻想真境剧诗",
        "幽境",
        "幽境危战",
        "幽境危战数据",
    }
)


def expedition_line(index: int, item: dict) -> str:
    """One expedition: its service-provided name when given, else its slot number."""
    label = item.get("name") or f"派遣{index}"
    if item.get("status") == "Finished":
        return f"{label}：已完成"
    remain = item.get("remained_time", item.get("remaining_time"))
    return (
        f"{label}：剩余{duration(remain)}" if remain is not None else f"{label}：进行中"
    )


def notes_text(game: str, uid: str, data: dict) -> str:
    """Present known real-time fields; omit unsupported or absent fields.

    ``uid`` is printed exactly as given.  The image-card fallback passes
    ``mask_uid(...)`` so a failed render never prints a full account id, while
    the plain text command keeps passing the real one.
    """
    lines = [f"{NAMES[game]}实时便笺 · {uid}"]

    def pair(label, current, maximum, source=data):
        if current in source and maximum in source:
            lines.append(f"{label}：{source[current]}/{source[maximum]}")

    if game == "gs":
        pair("树脂", "current_resin", "max_resin")
        if "resin_recovery_time" in data:
            lines.append(f"恢复：{duration(data['resin_recovery_time'])}")
        pair("每日委托", "finished_task_num", "total_task_num")
        pair("洞天宝钱", "current_home_coin", "max_home_coin")
        pair("派遣", "current_expedition_num", "max_expedition_num")
        if "is_extra_task_reward_received" in data:
            lines.append(
                "委托额外奖励："
                + ("已领取" if data["is_extra_task_reward_received"] else "未领取")
            )
        pair("周本减半", "remain_resin_discount_num", "resin_discount_num_limit")
        if "home_coin_recovery_time" in data:
            lines.append(f"宝钱回满：{duration(data['home_coin_recovery_time'])}")
        transformer = data.get("transformer", {})
        if transformer.get("obtained") and "recovery_time" in transformer:
            recovery = transformer["recovery_time"]
            if recovery.get("reached"):
                lines.append("参量质变仪：可使用")
            else:
                left = transformer_left(recovery)
                lines.append("参量质变仪：冷却中" + (f"，剩余{left}" if left else ""))
    elif game == "sr":
        pair("开拓力", "current_stamina", "max_stamina")
        if "stamina_recover_time" in data:
            lines.append(f"恢复：{duration(data['stamina_recover_time'])}")
        if "current_reserve_stamina" in data:
            lines.append(f"后备开拓力：{data['current_reserve_stamina']}")
        pair("每日实训", "current_train_score", "max_train_score")
        pair("模拟宇宙积分", "current_rogue_score", "max_rogue_score")
        pair("差分宇宙积分", "rogue_tourn_weekly_cur", "rogue_tourn_weekly_max")
        pair("派遣", "accepted_epedition_num", "total_expedition_num")
    else:
        energy = data.get("energy", {})
        pair("电量", "current", "max", energy.get("progress", energy))
        if "restore" in energy:
            lines.append(f"恢复：{duration(energy['restore'])}")
        pair("每日活跃", "current", "max", data.get("vitality", {}))
        if "card_sign" in data:
            lines.append(
                "刮刮卡："
                + {
                    "CardSignDone": "已完成",
                    "CardSignNotDone": "未完成",
                    "CardSignNo": "未完成",
                }.get(data["card_sign"], "状态未知")
            )
        state = data.get("vhs_sale", {}).get(
            "sale_state", data.get("video_store_state")
        )
        if state:
            lines.append(
                "录像店："
                + {
                    "SaleStateDone": "可领取收益",
                    "SaleStateNo": "等待营业",
                    "SaleStateDoing": "营业中",
                }.get(state, "状态未知")
            )
    expeditions = data.get("expeditions", [])
    if expeditions:
        completed = sum(item.get("status") == "Finished" for item in expeditions)
        lines.append(f"已完成派遣：{completed}/{len(expeditions)}")
        for index, item in enumerate(expeditions, 1):
            lines.append(f"  {expedition_line(index, item)}")
    if len(lines) == 1:
        lines.append("接口未返回可展示的便笺字段。")
    return "\n".join(lines)


# Currency names differ per game; the ledger endpoints share one response shape.
LEDGER_UNITS = {
    "gs": ("原石", "摩拉"),
    "sr": ("星琼", "信用点"),
    "zzz": ("菲林", "丁尼"),
}


def stamp(node) -> str:
    """Format a service date object, or return 未知 when it is not a full date."""
    if not isinstance(node, dict):
        return "未知"
    try:
        return (
            f"{int(node['year'])}-{int(node['month']):02d}-{int(node['day']):02d} "
            f"{int(node['hour']):02d}:{int(node['minute']):02d}"
        )
    except (KeyError, TypeError, ValueError):
        return "未知"


def ledger_text(game: str, uid: str, data: dict) -> str:
    """Present a monthly ledger. Month totals come from the API, never from sums."""
    name = NAMES[game]
    if game != "gs":
        try:
            snapshot = ledger_snapshot(game, data)
        except ValueError:
            return f"{name}账本没有返回有效的月份和货币数据，本次不展示数字。"
        lines = [f"{name} {uid} · {snapshot['month']} 账本"]
        lines.extend(
            f"{currency} {amount}"
            for currency, amount in snapshot["currencies"].items()
        )
        block = data.get("month_data") or {}
        if game == "sr" and type(block.get("last_hcoin")) is int:
            lines.append(
                f"上月：星琼 {block['last_hcoin']}，通票 {block.get('last_rails_pass', '未知')}"
            )
        groups = block.get("group_by" if game == "sr" else "income_components", [])
        source_names = {
            "daily_activity_rewards": "日常",
            "growth_rewards": "养成",
            "shiyu_rewards": "式舆防卫战",
            "mail_rewards": "邮件",
            "hollow_rewards": "零号空洞",
            "event_rewards": "活动",
            "other_rewards": "其他",
        }
        for row in groups:
            lines.append(
                f"{row.get('action_name') or source_names.get(row.get('action'), row.get('action', '其他'))}：{row.get('num', '未知')}（{row.get('percent', '未知')}%）"
            )
        return "\n".join(lines)
    unit, mora_unit = LEDGER_UNITS[game]
    month_data = data.get("month_data") or {}
    day_data = data.get("day_data") or {}
    month = data.get("data_month", data.get("month", "?"))
    lines = [f"{name} {uid} · {month} 月账本"]
    if "current_primogems" not in month_data:
        lines.append("账本接口返回的结构和预期不同，本次不展示数字。")
        return "\n".join(lines)
    lines.append(
        f"{unit} {month_data.get('current_primogems')}，"
        f"{mora_unit} {month_data.get('current_mora')}"
    )
    if "last_primogems" in month_data:
        previous = data.get("data_last_month", "上月")
        lines.append(
            f"上月（{previous} 月）：{unit} {month_data['last_primogems']}，"
            f"{mora_unit} {month_data.get('last_mora')}"
        )
    rate = month_data.get("primogems_rate")
    if isinstance(rate, int):
        lines.append(f"{unit}比上月 {rate:+d}%")
    groups = [row for row in month_data.get("group_by") or [] if row.get("num")]
    if groups:
        lines.append("来源：")
        for row in sorted(groups, key=lambda item: -item.get("num", 0)):
            lines.append(
                f"  {row.get('action', '未知')} {row['num']}"
                f"（{row.get('percent', 0)}%）"
            )
    else:
        lines.append("这个月还没有收入记录。")
    if "last_primogems" in day_data:
        lines.append(
            f"今天 {day_data.get('current_primogems', 0)}，"
            f"昨天 {day_data['last_primogems']}"
        )
    return "\n".join(lines)


def role_combat_text(uid: str, data: dict) -> str:
    """Present Imaginarium Theater progress for the current and previous period."""
    lines = [f"原神 {uid} · 幻想真境剧诗"]
    if not data.get("is_unlock"):
        lines.append("这个赛季还没解锁。")
        return "\n".join(lines)
    for index, entry in enumerate((data.get("data") or [])[:2]):
        if not isinstance(entry, dict):
            continue
        schedule = entry.get("schedule") or {}
        stat = entry.get("stat") or {}
        label = "本期" if index == 0 else "上期"
        lines.append(
            f"{label}（第 {schedule.get('schedule_id', '?')} 期） "
            f"{stamp(schedule.get('start_date_time'))} ~ "
            f"{stamp(schedule.get('end_date_time'))}"
        )
        if not entry.get("has_data"):
            lines.append("  没有战斗记录。")
            continue
        lines.append(
            f"  难度 {stat.get('difficulty_id', 0)}，"
            f"最高到第 {stat.get('max_round_id', 0)} 幕，"
            f"勋章 {stat.get('medal_num', 0)}"
        )
        extra = [
            f"花牌 {stat['coin_num']}" if "coin_num" in stat else "",
            f"助战 {stat['rent_cnt']}" if "rent_cnt" in stat else "",
            f"额外角色 {stat['avatar_bonus_num']}"
            if "avatar_bonus_num" in stat
            else "",
        ]
        extra = [item for item in extra if item]
        if extra:
            lines.append("  " + "，".join(extra))
    tarot = data.get("tarot_card_state") or {}
    if tarot.get("total_num"):
        lines.append(f"塔罗牌解锁 {tarot.get('curr_num', 0)}/{tarot['total_num']}")
    return "\n".join(lines)


def hard_challenge_text(uid: str, data: dict) -> str:
    """Present 幽境危战 single-player best times; 多人 is not reported here."""
    lines = [f"原神 {uid} · 幽境危战"]
    if not data.get("is_unlock"):
        lines.append("这个赛季还没解锁。")
        return "\n".join(lines)
    entries = data.get("data") or []
    if not entries:
        lines.append("接口没有返回赛季数据。")
        return "\n".join(lines)
    for index, entry in enumerate(entries[:2]):
        if not isinstance(entry, dict):
            continue
        schedule = entry.get("schedule") or {}
        label = "本期" if index == 0 else "上期"
        state = "" if schedule.get("is_valid") else "（已结束）"
        lines.append(
            f"{label}{state}「{schedule.get('name', '未知赛季')}」 "
            f"{stamp(schedule.get('start_date_time'))} ~ "
            f"{stamp(schedule.get('end_date_time'))}"
        )
        recorded = False
        # 只报单人：多人成绩不上这一条（2026-11-17 按要求收紧，数据仍照常入库）。
        for key, mode in (("single", "单人"),):
            block = entry.get(key) or {}
            if not isinstance(block, dict):
                continue
            if not block.get("has_data"):
                continue
            recorded = True
            best = block.get("best") or {}
            if best:
                seconds = best.get("second")
                cleared = (
                    f"{seconds // 60}分{seconds % 60}秒"
                    if isinstance(seconds, int)
                    else "未知"
                )
                lines.append(
                    f"  {mode}最佳：难度 {best.get('difficulty', '?')}，用时 {cleared}"
                )
            bosses = [
                boss.get("name")
                for boss in block.get("challenge") or []
                if isinstance(boss, dict) and boss.get("name")
            ]
            if bosses:
                lines.append(f"  {mode}关卡：" + "、".join(bosses))
        if not recorded:
            lines.append("  没有挑战记录。")
    return "\n".join(lines)


# The service returns element keys in English; unknown values stay out of the text.
ELEMENTS = {
    "Pyro": "火",
    "Hydro": "水",
    "Anemo": "风",
    "Electro": "雷",
    "Dendro": "草",
    "Cryo": "冰",
    "Geo": "岩",
}


def tarot_text(uid: str, data: dict) -> str:
    """List the 月谕圣牌 a role_combat payload carries, unlocked first."""
    tarot = data.get("tarot_card_state") or {}
    cards = [row for row in tarot.get("list") or [] if isinstance(row, dict)]
    total = tarot.get("total_num")
    if not cards or not isinstance(total, int):
        return "接口没有返回圣牌收藏数据。"
    opened = [row for row in cards if row.get("is_unlock")]
    closed = [row for row in cards if not row.get("is_unlock")]
    lines = [f"原神 {uid} · 月谕圣牌 {len(opened)}/{total}"]
    if opened:
        lines.append("已解锁：")
        for row in opened:
            name = str(row.get("name") or "?").strip()
            count = row.get("unlock_num")
            lines.append(
                f"  {name}（{count}）" if isinstance(count, int) else f"  {name}"
            )
    if closed:
        lines.append(
            "未解锁："
            + "、".join(str(row.get("name") or "?").strip() for row in closed)
        )
    return "\n".join(lines)


def deck_text(uid: str, data: dict) -> str:
    """Present the TCG deck list. Unnamed decks keep the service's own id."""
    decks = [row for row in data.get("deck_list") or [] if isinstance(row, dict)]
    lines = [f"原神 {uid} · 七圣召唤卡组（{len(decks)} 组）"]
    if not decks:
        lines.append("接口没有返回卡组。")
        return "\n".join(lines)
    for index, deck in enumerate(decks, 1):
        name = (
            str(deck.get("name") or "").strip() or f"未命名卡组 {deck.get('id', index)}"
        )
        state = "可用" if deck.get("is_valid") else "已失效"
        cards = [
            str(card.get("name")).strip()
            for card in deck.get("avatar_cards") or []
            if isinstance(card, dict) and card.get("name")
        ]
        lines.append(f"{index}. {name}（{state}）")
        if cards:
            lines.append("   角色牌：" + "、".join(cards))
        actions = [
            card for card in deck.get("action_cards") or [] if isinstance(card, dict)
        ]
        if actions:
            lines.append(f"   行动牌：{len(actions)} 种")
        code = str(deck.get("share_code") or "").strip()
        if code:
            lines.append(f"   分享码：{code}")
    return "\n".join(lines)


def plain_text(value) -> str:
    """Strip the card descriptions' HTML so a chat message stays readable."""
    if not isinstance(value, str):
        return ""
    text = re.sub(r"<img[^>]*>", "", value)
    text = re.sub(r"</?color[^>]*>", "", text)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def cost_text(costs) -> str:
    """Join cost numbers without guessing what an unknown cost type means."""
    values = [
        str(cost["cost_value"])
        for cost in costs or []
        if isinstance(cost, dict) and isinstance(cost.get("cost_value"), int)
    ]
    return " + ".join(values)


def deck_detail_text(uid: str, data: dict, index: int) -> str:
    """Show one deck's cards. An out-of-range index reports the real count."""
    decks = [row for row in data.get("deck_list") or [] if isinstance(row, dict)]
    if not 1 <= index <= len(decks):
        return f"没有第 {index} 组卡组；这个账号目前有 {len(decks)} 组。"
    deck = decks[index - 1]
    name = str(deck.get("name") or "").strip() or f"未命名卡组 {deck.get('id', index)}"
    state = "可用" if deck.get("is_valid") else "已失效"
    lines = [f"原神 {uid} · 七圣卡组 {index}「{name}」（{state}）"]
    for card in deck.get("avatar_cards") or []:
        if not isinstance(card, dict) or not card.get("name"):
            continue
        head = f"● {card['name']}"
        if isinstance(card.get("hp"), int):
            head += f" HP{card['hp']}"
        if isinstance(card.get("proficiency"), int):
            head += f" 熟练度{card['proficiency']}"
        lines.append(head)
        for skill in card.get("card_skills") or []:
            if not isinstance(skill, dict):
                continue
            tag = str(skill.get("tag") or "").strip()
            label = (
                f"{tag}｜{skill.get('name')}" if tag else str(skill.get("name") or "")
            )
            if label:
                lines.append(f"   {label}")
    actions = [
        card for card in deck.get("action_cards") or [] if isinstance(card, dict)
    ]
    if actions:
        lines.append(f"行动牌 {len(actions)} 种：")
        for card in actions:
            row = str(card.get("name") or "?").strip()
            cost = cost_text(card.get("action_cost"))
            lines.append(f"   消耗 {cost}｜{row}" if cost else f"   {row}")
    code = str(deck.get("share_code") or "").strip()
    if code:
        lines.append(f"分享码：{code}")
    lines.append("看单张牌用「#七圣卡牌 牌名」。")
    return "\n".join(lines)


def iter_tcg_cards(data: dict):
    """Yield unique cards from a collection payload or from returned decks."""
    seen = set()
    rows = []
    for card in data.get("card_list") or []:
        if isinstance(card, dict):
            rows.append(("card_list", card))
    for deck in data.get("deck_list") or []:
        if not isinstance(deck, dict):
            continue
        for key in ("avatar_cards", "action_cards"):
            for card in deck.get(key) or []:
                if isinstance(card, dict):
                    rows.append((key, card))
    for key, card in rows:
        ident = (key, card.get("id"), card.get("name"))
        if ident in seen:
            continue
        seen.add(ident)
        yield card


def resolve_tcg_card(data: dict, wanted: str):
    """Match a card name or an exact skill name; return the card and skill label."""
    target = wanted.strip()
    cards = list(iter_tcg_cards(data))
    matches = [card for card in cards if str(card.get("name") or "").strip() == target]
    via_skill = None
    if not matches:
        for card in cards:
            hit = next(
                (
                    skill
                    for skill in card.get("card_skills") or []
                    if isinstance(skill, dict)
                    and str(skill.get("name") or "").strip() == target
                ),
                None,
            )
            if hit:
                matches = [card]
                via_skill = str(hit.get("name") or "").strip()
                break
    if not matches:
        return None, None, cards
    return matches[0], via_skill, cards


def format_tcg_card(uid: str, card: dict, via_skill: str | None) -> str:
    """Render one card using only fields the payload actually provided."""
    lines = [
        f"\u539f\u795e {uid} \u00b7 \u4e03\u5723\u5361\u724c\u300c{card['name']}\u300d"
    ]
    if via_skill:
        lines.append(
            f"\uff08\u6309\u6280\u80fd\u540d\u300c{via_skill}\u300d\u627e\u5230\u8fd9\u5f20\u89d2\u8272\u724c\uff09"
        )
    cost = cost_text(card.get("action_cost"))
    if cost:
        lines.append(f"\u6d88\u8017\uff1a{cost}")
    if isinstance(card.get("hp"), int) and card["hp"]:
        lines.append(f"\u751f\u547d\uff1a{card['hp']}")
    if isinstance(card.get("proficiency"), int) and card.get("card_skills"):
        lines.append(f"\u719f\u7ec3\u5ea6\uff1a{card['proficiency']}")
    if isinstance(card.get("num"), int):
        lines.append(f"\u6301\u6709\uff1a{card['num']}")
    if isinstance(card.get("use_count"), int):
        lines.append(f"\u4f7f\u7528\uff1a{card['use_count']}")
    for skill in card.get("card_skills") or []:
        if not isinstance(skill, dict) or not skill.get("name"):
            continue
        tag = f"{skill['tag']}\uff5c" if skill.get("tag") else ""
        lines.append(f"{tag}{skill['name']}")
        body = plain_text(skill.get("desc"))
        if body:
            lines.append(f"  {body}")
    body = plain_text(card.get("desc"))
    if body:
        lines.append(body)
    sources = [
        str(item).strip()
        for item in card.get("card_sources") or []
        if isinstance(item, str) and item.strip()
    ]
    if sources:
        lines.append("\u6765\u6e90\uff1a" + "\u3001".join(sources))
    return "\n".join(lines)


def tcg_card_text(
    uid: str, data: dict, wanted: str, *, source: str = "\u5361\u7ec4"
) -> str:
    """Look one card up by exact name, without fuzzy guessing or invented fields."""
    target = wanted.strip()
    card, via_skill, cards = resolve_tcg_card(data, target)
    if not card:
        names = sorted(
            {
                str(item.get("name")).strip()
                for entry in cards
                for item in [entry, *(entry.get("card_skills") or [])]
                if isinstance(item, dict) and item.get("name")
            }
        )
        sample = "\u3001".join(names[:8])
        return (
            f"{source}\u91cc\u6ca1\u6709\u53eb\u300c{target}\u300d\u7684\u724c\u6216\u6280\u80fd\u3002"
            + (f"\u73b0\u6709\uff1a{sample}\u2026" if sample else "")
        )
    return format_tcg_card(uid, card, via_skill)


def owned_collection_cards(data: dict) -> list:
    """Keep named owned cards; hide zero-count rows and skip nameless entries."""
    cards = []
    for card in data.get("card_list") or []:
        if not isinstance(card, dict):
            continue
        if not str(card.get("name") or "").strip():
            continue
        num = card.get("num")
        if isinstance(num, int) and num <= 0:
            continue
        cards.append(card)
    return cards


def format_owned_card(card: dict) -> str:
    """One collection row: name plus only typed numeric fields that exist."""
    head = f"\u25cf {str(card.get('name')).strip()}"
    extras = []
    if isinstance(card.get("hp"), int):
        extras.append(f"HP{card['hp']}")
    if isinstance(card.get("proficiency"), int):
        extras.append(f"\u719f\u7ec3\u5ea6{card['proficiency']}")
    if isinstance(card.get("use_count"), int):
        extras.append(f"\u4f7f\u7528{card['use_count']}")
    if isinstance(card.get("num"), int):
        extras.append(f"\u6301\u6709{card['num']}")
    cost = cost_text(card.get("action_cost"))
    if cost:
        extras.append(f"\u6d88\u8017{cost}")
    if extras:
        head += " " + " ".join(extras)
    return head


def tcg_collection_text(uid: str, basic, *, avatars=None, actions=None) -> str:
    """Summarize collection progress and list owned cards without inventing counts."""
    lines = [f"\u539f\u795e {uid} \u00b7 \u4e03\u5723\u53ec\u5524\u6536\u85cf"]
    basic = basic or {}
    nickname = str(basic.get("nickname") or "").strip()
    if nickname:
        lines.append(f"\u6635\u79f0\uff1a{nickname}")
    if isinstance(basic.get("level"), int):
        lines.append(f"\u7b49\u7ea7\uff1a{basic['level']}")

    def progress(gained_key: str, total_key: str, label: str) -> None:
        gained, total = basic.get(gained_key), basic.get(total_key)
        if isinstance(gained, int) and isinstance(total, int):
            lines.append(f"{label}\uff1a{gained}/{total}")
        elif isinstance(gained, int):
            lines.append(f"{label}\uff1a\u5df2\u5f97 {gained}")
        elif isinstance(total, int):
            lines.append(f"{label}\uff1a\u603b\u6570 {total}")

    progress("avatar_card_num_gained", "avatar_card_num_total", "\u89d2\u8272\u724c")
    progress("action_card_num_gained", "action_card_num_total", "\u884c\u52a8\u724c")
    if avatars is not None:
        cards = owned_collection_cards(avatars)
        lines.append(f"\u5df2\u6709\u89d2\u8272\u724c\uff08{len(cards)}\uff09")
        if cards:
            lines.extend(format_owned_card(card) for card in cards)
        else:
            lines.append(
                "\u63a5\u53e3\u6ca1\u6709\u8fd4\u56de\u5df2\u6709\u89d2\u8272\u724c\u3002"
            )
    if actions is not None:
        cards = owned_collection_cards(actions)
        lines.append(f"\u5df2\u6709\u884c\u52a8\u724c\uff08{len(cards)}\uff09")
        if cards:
            lines.extend(format_owned_card(card) for card in cards)
        else:
            lines.append(
                "\u63a5\u53e3\u6ca1\u6709\u8fd4\u56de\u5df2\u6709\u884c\u52a8\u724c\u3002"
            )
    return "\n".join(lines)


def hard_challenge_roles_text(uid: str, data: dict) -> str:
    """List the characters the service returns for the current 幽境危战 season."""
    rows = [row for row in data.get("avatar_list") or [] if isinstance(row, dict)]
    lines = [f"原神 {uid} · 幽境危战本期角色（{len(rows)}）"]
    if not rows:
        lines.append("接口没有返回角色。")
        return "\n".join(lines)
    names = []
    for row in rows:
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        element = ELEMENTS.get(row.get("element"))
        names.append(f"{name}（{element}）" if element else name)
    if not names:
        lines.append("接口没有返回可展示的角色名。")
        return "\n".join(lines)
    lines.append("、".join(names))
    return "\n".join(lines)


class Commands:
    """Handle account commands, reading the @ member and writing only the sender."""

    def __init__(
        self,
        accounts: Accounts,
        gateway: Hoyolab,
        wishes: Wishes | None = None,
        signins=None,
        growth=None,
        ledgers=None,
        switches=None,
    ):
        self.accounts = accounts
        self.gateway = gateway
        self.engine = None
        self.wishes = wishes
        self.signins = signins
        self.growth = growth
        self.ledgers = ledgers
        self.switches = switches
        self.battle_images = (
            False  # The initialized plugin enables the original battle-card owner.
        )
        # 幽境群榜由 main.py 注入；None 表示这台实例不接管排名命令。
        self.hard_rank = None
        # 补齐器同样由 main.py 注入：发排名时先把已绑定账号拉一遍，入榜不必本人发 #幽境。
        self.hard_sync = None
        # 面板里关掉 hard_rank 后立刻不再接管，不用重启插件。
        self.hard_rank_gate = None

    async def _hard_rank_reply(self, event, reply, plan, roster) -> None:
        """Render the group board, then fill this page's Ark global ranks."""
        if event.private or not event.group_id:
            await reply("幽境排名只能在群里看。")
            return
        if roster is None:
            await reply("群成员列表暂时取不到，稍后再试。")
            return
        try:
            bindings = await roster()
        except (EngineError, TimeoutError):
            await reply("群成员列表暂时取不到，稍后再试。")
            return
        # 先补齐再出榜：榜上应该是「绑定并登录过」的人，而不是「本人发过 #幽境」的人。
        # 补齐自带节流（半小时内只拉一次）和上限（一条命令最多 8 个），平常几乎不耗时。
        if self.hard_sync is not None:
            waiting = self.hard_sync.pending(
                bindings, platform=event.platform, bot=event.self_id
            )
            if waiting:
                await reply(
                    f"正在读取 {len(waiting)} 个已绑定账号的幽境战绩，榜马上出来…"
                )
                await self.hard_sync.fill(
                    bindings, platform=event.platform, bot=event.self_id
                )
        board = self.hard_rank.board(
            bindings,
            platform=event.platform,
            bot=event.self_id,
            season=plan["season"],
            mode=plan["mode"],
            level=plan["level"],
        )
        if board["empty_reason"] is None and plan["page"] > board["pages"]:
            await reply(f"只有 {board['pages']} 页。")
            return
        # 全服名次只查这一页的 UID。接口失败时榜照出，名次格用横线，文字里补一句。
        looked = await stygian_ranks(self.hard_rank.page_uids(board, plan["page"]))
        failed = looked is None
        ranks = {} if failed else looked
        text = self.hard_rank.text(
            board, page=plan["page"], ranks=None if failed else ranks, global_failed=failed
        )
        await send_card(
            self.engine,
            event,
            "hard-rank",
            self.hard_rank.card(board, page=plan["page"], ranks=None if failed else ranks),
            reply,
            text,
        )

    async def _weapon_reply(self, event, text: str, reply) -> bool:
        """发一张武器资料卡；这条消息不是武器查询就返回 False。

        武器资料不碰账号：数据、图片、文案全在本机 meta 里，所以不发指令的人也能查。

        Args:
            event: 归一化后的入站消息，用它的 ``game`` 决定查哪个游戏的 meta。
            text: 已剥掉 ``#`` 与游戏前缀的正文，例如 ``"飞雷"``。
            reply: 投递回调，卡片和文字回落都走它。

        Returns:
            True 表示内核认出了这把武器并且已经回过话；名字不是武器、worker 没准备
            好或查询失败时返回 False，消息照旧交给上游规则和大模型。
        """
        name = weapon_detail.parse_query(text)
        if name is None:
            return False
        payload = await weapon_detail.lookup(self.engine, name, event.game)
        if payload is None:
            return False
        model = weapon_detail.card_model(payload)  # 卡面与文字回落共用同一份展示模型
        await send_card(
            self.engine,
            event,
            "weapon-detail",
            model,
            reply,
            weapon_detail.detail_text(model),
        )
        return True

    async def _tcg_collection(
        self, actor: str, game: str, uid: str, kind: str
    ) -> tuple[int, str]:
        """Load basicInfo plus the requested card lists for this sender and UID."""
        basic = await self.gateway.query(actor, game, uid, "basicInfo", None)
        if basic["retcode"] != 0:
            return basic["retcode"], basic["message"]
        avatars = actions = None
        if kind in {"avatar", "all"}:
            result = await self.gateway.query(actor, game, uid, "avatar_cardList", None)
            if result["retcode"] != 0:
                return result["retcode"], result["message"]
            avatars = result["data"]
        if kind in {"action", "all"}:
            result = await self.gateway.query(actor, game, uid, "action_cardList", None)
            if result["retcode"] != 0:
                return result["retcode"], result["message"]
            actions = result["data"]
        return 0, tcg_collection_text(
            uid, basic.get("data"), avatars=avatars, actions=actions
        )

    async def _tcg_card_lookup(
        self, actor: str, game: str, uid: str, name: str
    ) -> tuple[int, str]:
        """Search the full collection first, then fall back to cards that appear in decks."""
        merged = {"card_list": []}
        last = {"retcode": 0, "message": ""}
        for operation in ("avatar_cardList", "action_cardList"):
            result = await self.gateway.query(actor, game, uid, operation, None)
            if result["retcode"] != 0:
                last = result
                continue
            payload = result.get("data") or {}
            for card in payload.get("card_list") or []:
                if isinstance(card, dict):
                    merged["card_list"].append(card)
        card, via_skill, _cards = resolve_tcg_card(merged, name)
        if card:
            return 0, format_tcg_card(uid, card, via_skill)
        result = await self.gateway.query(actor, game, uid, "deckList", None)
        if result["retcode"] != 0:
            if merged["card_list"]:
                return 0, tcg_card_text(uid, merged, name, source="收藏")
            err = result if result.get("retcode") else last
            return err["retcode"], err["message"]
        return 0, tcg_card_text(uid, result["data"], name)

    async def handle(
        self,
        event: Incoming,
        reply: Callable[[str], Awaitable[object]],
        roster: Callable[[], Awaitable[list]] | None = None,
    ) -> bool:
        """Return True only when this message was handled by the native service."""
        if PRIVATE_INPUT.search(event.original_text):
            await reply(
                "请通过受控登录入口配置游戏凭据，不在聊天中粘贴。抽卡链接请使用专门的记录导入入口。"
            )
            return True
        text = (
            re.sub(r"^#(?:原神|星铁|绝区零)?", "", event.text)
            if event.text.startswith("#")
            else ""
        )
        if not text:
            return False
        # 幽境群榜：只读本地快照再排序，名单由平台确认；开关关掉就整条让给别人。
        if self.hard_rank and (self.hard_rank_gate is None or self.hard_rank_gate()):
            plan = self.hard_rank.plan(text)
            if plan is not None:
                await self._hard_rank_reply(event, reply, plan, roster)
                return True
        # The upstream upload handlers expect a quoted image and throw without one.
        # Answering here keeps a missing attachment from surfacing as a worker error.
        if (
            UPLOAD.match(text)
            and not event.reply_id
            and not any(
                segment.get("type") in {"image", "file"} for segment in event.segments
            )
        ):
            await reply(
                "把图片和这条指令一起发，或者引用一张图再发；这条指令需要一张图。"
            )
            return True
        # #原图 reads the original behind a quoted card. Without a quote upstream
        # returns false, which lets the message fall through to the chat model.
        if ORIGINAL.match(text) and not event.reply_id:
            await reply("引用一张我发过的图再发 #原图，我才能找回它对应的原图。")
            return True
        game, actor = event.game, event.actor
        name = NAMES[game]
        if self.growth and self.growth.matches(event):
            try:
                await self.growth.handle(event, reply)
            except (EngineError, TimeoutError):
                await reply("星铁养成暂时无法完成，请稍后重试。")
            return True
        if text in {
            "兑换码",
            "直播兑换码",
            "兑换码查询",
            "兑换码口令",
            "星铁兑换码",
            "星穹铁道兑换码",
        }:
            # Official miyoushe endpoints; no account is involved in reading them.
            # The game prefix (星铁/…) was already stripped from `text`, so the
            # detection must look at the original text.
            game = (
                event.game
            )  # The event parser already resolves 原神/星铁/绝区零 prefixes.
            try:
                payload = await codes_module.fetch_codes(game)
            except codes_module.LiveError as error:
                await reply(str(error))
                return True
            except httpx.HTTPError:
                await reply("米游社兑换码接口暂时连不上，请稍后再试。")
                return True
            lines = [f"{payload['title']}（{len(payload['codes'])} 个）"]
            for entry in payload["codes"]:
                lines.append(
                    f"{entry['code']}　{entry['items']}"
                    if entry["items"]
                    else entry["code"]
                )
            if payload["article"]:
                lines.append(f"兑换入口与说明：{payload['article']}")
            lines.append("兑换码有时效，尽快在游戏内兑换。")
            await reply("\n".join(lines))
            return True
        if text in {"活动", "进行中活动", "活动列表"}:
            # In-game announcement lists are public; no account is involved.
            try:
                rows = await activities.fetch(datetime.now())
            except activities.ActivityError as error:
                await reply(
                    str(error)
                )  # A verification rejection never means there are no active events.
                return True
            except httpx.HTTPError:
                await reply("米游社活动接口暂时连不上，请稍后再试。")
                return True
            if not rows:
                await reply("三个游戏都没有查询到进行中的活动。")
                return True
            lines = ["进行中的活动（按结束时间排序）"]
            current = None
            for row in rows:
                if row.game != current:
                    current = row.game
                    lines.append(f"{activities.GAMES[current]['name']}：")
                left = (
                    f"剩{row.days}天{row.hours}小时"
                    if row.days
                    else f"剩{row.hours}小时"
                )
                lines.append(f"  {row.title}（{left}，{row.ends} 截止）")
            await reply("\n".join(lines))
            return True
        if text in {"原生功能", "原生指令", "喵喵功能"}:
            # The upstream help card is generated from its own rules, so the native
            # commands have no other place to be discovered.
            lines = ["原生功能（帮助卡片里没有这些）"]
            for group, items in NATIVE_COMMANDS:
                lines.append(f"{group}：{'、'.join(items)}")
            lines.append("完整清单先看 #帮助 的卡片，卡片没写的再看这里。")
            await reply("\n".join(lines))
            return True
        if text in {"喵喵开关", "开关状态"} and self.switches:
            rows = self.switches() or []
            if not rows:
                await reply("没有可显示的开关。")
                return True
            await reply(
                "\n".join(
                    ["喵喵开关（改：发「#喵喵设置 开关名 开/关」）"]
                    + [
                        f"{row['title']}：{'开' if row['value'] else '关'}"
                        for row in rows
                    ]
                )
            )
            return True
        # 入口：#原石统计、#札记统计、#今年原石统计、#去年原石统计、#星琼统计、#菲林统计
        stats_match = re.fullmatch(
            r"(?:(去年|今年|20\d{2}年))?(原石|札记|(?:星铁)?星琼|菲林)统计",
            text,
        )
        if stats_match and self.ledgers:
            token, unit = stats_match.groups()
            game = {
                "原石": "gs",
                "札记": "gs",
                "星琼": "sr",
                "星铁星琼": "sr",
                "菲林": "zzz",
            }[unit]
            name = NAMES[game]
            selected = self.accounts.selected(event.actor, game)
            if not selected:
                await reply(f"请先绑定{name} UID。")
                return True
            today = datetime.now(LOCAL).date()
            if token == "今年":
                year = today.year
            elif token == "去年":
                year = today.year - 1
            elif token:
                year = int(token[:4])
            else:
                year = None
            rows = load_ledger_rows(self.ledgers, event.actor, game, selected["uid"])
            chosen, truncated = select_ledger_rows(rows, year=year, today=today)
            if not rows:
                await reply(
                    "本地还没有账本记录。请先发送 #账本 或开启「账本自动采集」。"
                )
                return True
            if not chosen:
                label = {"gs": "原石", "sr": "星琼", "zzz": "菲林"}[game]
                await reply(
                    f"{selected['uid']} 在 {year} 年没有{label}统计数据。"
                    if year
                    else f"{selected['uid']} 近 12 个月没有{label}统计数据。"
                )
                return True
            await reply(
                format_ledger_stats(
                    game,
                    selected["uid"],
                    summarize_ledgers(chosen, game),
                    year=year,
                    truncated=truncated,
                )
            )
            return True
        if text in {"账本历史", "本地账本"} and self.ledgers:
            selected = self.accounts.selected(actor, game)
            if not selected:
                await reply(f"请先绑定{name} UID。")
                return True
            months = self.ledgers.months(actor, game, selected["uid"])
            if not months:
                await reply(
                    "本地还没有账本记录。在面板打开「账本自动采集」后，每天会存一次当月数字。"
                )
                return True
            lines = [f"{name} {selected['uid']} · 本地账本（{len(months)} 个月）"]
            for month in months:
                row = self.ledgers.get(actor, game, selected["uid"], month)
                if not row:
                    continue
                lines.append(
                    f"{month}："
                    + "，".join(
                        f"{key} {value}" for key, value in row["currencies"].items()
                    )
                    + f"（采集于 {row['collected']}）"
                )
            await reply("\n".join(lines))
            return True
        if text in {"签到记录", "自动签到记录"} and self.signins:
            from datetime import date

            rows = self.signins.history(event.actor, date.today())
            labels = {"ok": "成功", "already": "今天已签过", "failed": "失败"}
            await reply(
                "\n".join(
                    [f"今日米游社签到（{date.today().isoformat()}）"]
                    + [
                        f"{NAMES.get(row['game'], row['game'])} {row['uid']}："
                        f"{labels.get(row['status'], row['status'])}"
                        + (f"（{row['detail']}）" if row["detail"] else "")
                        for row in rows
                    ]
                )
                if rows
                else "今天还没有签到记录。"
            )
            return True
        if text in {"抽卡记录状态", "记录状态"} and self.wishes:
            selected = self.accounts.selected(actor, game)
            if not selected:
                await reply(f"请先绑定{name} UID。")
            else:
                rows = self.wishes.summary(actor, game, selected["uid"])
                await reply(
                    "\n".join(
                        [f"{name}本地抽卡记录 · {selected['uid']}"]
                        + [f"卡池 {row['pool']}：{row['count']} 条" for row in rows]
                    )
                    if rows
                    else "本地还没有该账号的抽卡记录。"
                )
                if not rows:
                    await reply(
                        "导入办法：把 UIGF 的 json 文件和「#导入抽卡记录」一起发过来。"
                    )
            return True
        if text in {"导入抽卡记录", "导入记录"} and self.wishes:
            files = [
                segment
                for segment in event.segments
                if segment.get("type") == "file" and segment.get("url")
            ]
            if not files:
                await reply(
                    "把 UIGF 的 json 文件跟这条指令一起发过来；只会读你自己这条消息里的附件。"
                )
                return True
            try:
                # Bounded streaming: the parser also refuses huge documents, but the
                # download must not pull an arbitrary file into memory first.
                async with httpx.AsyncClient(
                    timeout=60, follow_redirects=True
                ) as client:
                    async with client.stream("GET", files[0]["url"]) as response:
                        response.raise_for_status()
                        chunks, total = [], 0
                        async for chunk in response.aiter_bytes():
                            total += len(chunk)
                            if total > ARCHIVE_LIMIT:
                                raise ValueError("Archive exceeds limit")
                            chunks.append(chunk)
                document = json.loads(b"".join(chunks).decode("utf-8-sig"))
            except (ValueError, UnicodeDecodeError):
                await reply("这个文件不是可识别的 UIGF 存档，或者超过了大小限制。")
                return True
            except httpx.HTTPError:
                await reply("文件下载失败或链接已过期，请重新发送一次文件。")
                return True
            try:
                result = self.wishes.import_archive(event.actor, document)
            except ValueError as error:
                await reply(f"导入没有生效：{error}。原有记录未被改动。")
                return True
            await reply(
                f"已导入 {result['accounts']} 个账号：新增 {result['inserted']} 条，"
                f"重复 {result['duplicates']} 条。"
            )
            return True
        bound = re.fullmatch(r"绑定(?:uid)?[\s+]*(\d{8,10})", text, re.I)
        if bound:
            try:
                self.accounts.bind(actor, game, bound[1], default=True)
                await reply(f"已绑定{name} UID {bound[1]}，设为当前账号。")
            except ValueError:
                await reply(f"无法识别这个{name} UID，请检查位数及区服。")
            return True
        if re.fullmatch(r"绑定(?:uid)?", text, re.I):
            await reply(
                f"请发送 #{name if game != 'gs' else ''}绑定 你的UID；UID绑定不包含米游社登录。"
            )
            return True
        show = re.fullmatch(r"(?:我的)?uid(\d{0,2})", text, re.I)
        switch = re.fullmatch(r"(?:切换|默认)(?:uid)?[\s+]*(\d{1,2})", text, re.I)
        remove = re.fullmatch(r"(?:删除|解绑)uid[\s+]*(\d{0,2})", text, re.I)
        if show or switch or remove:
            entries = self.accounts.list(actor, game)
            match = switch or remove or show
            index = int(match[1]) - 1 if match[1] else None
            if index is not None and not 0 <= index < len(entries):
                await reply(
                    "账号序号不存在，请先查看 #"
                    + (name if game != "gs" else "")
                    + "uid。"
                )
                return True
            if remove:
                selected = (
                    entries[index]
                    if index is not None
                    else self.accounts.selected(actor, game)
                )
                if selected:
                    self.accounts.unbind(actor, game, selected["uid"])
                    await reply(
                        f"已解绑{name} UID {selected['uid']}，并删除该绑定的登录数据。"
                    )
                else:
                    await reply(f"还没有绑定{name} UID。")
            else:
                if index is not None:
                    self.accounts.select(actor, game, entries[index]["uid"])
                    entries = self.accounts.list(actor, game)
                await reply(
                    "\n".join(
                        [f"{name}账号"]
                        + [
                            f"{i}. {entry['uid']}{'（当前）' if entry['default'] else ''}"
                            for i, entry in enumerate(entries, 1)
                        ]
                    )
                    if entries
                    else f"还没有绑定{name} UID。"
                )
            return True
        if re.fullmatch(r"删除ck|删除c(?:oo)?k(?:ie)?", text, re.I):
            self.accounts.revoke(actor, game)
            await reply(f"已删除你在本机器人上的{name}登录数据，保留UID绑定。")
            return True
        if re.fullmatch(r"(?:检查|我的)?c(?:oo)?k(?:ie)?(?:状态)?", text, re.I):
            entries = self.accounts.list(actor, game)
            await reply(
                "\n".join(
                    [f"{name}登录状态（本地存储）"]
                    + [
                        f"{entry['uid']}：{'已保存，健康状态需查询验证' if entry['has_credentials'] else '未登录'}"
                        for entry in entries
                    ]
                )
                if entries
                else f"还没有绑定{name} UID。"
            )
            return True
        ledger_month = None
        ledger_match = re.fullmatch(
            r"(?:原石|星琼|菲林)?账本(?:\s*(\d{1,2}|20\d{4}))?", text
        )
        # 入口：#原石、#札记、#原石七月、#星琼
        legacy_ledger = re.fullmatch(
            r"(原石|札记|(?:星铁)?星琼|菲林)(?:\s*(\d{1,2}|十二|十一|十|[一二三四五六七八九两])月?)?",
            text,
        )
        if ledger_match:
            text = "账本"
            ledger_month = ledger_match[1]
        elif legacy_ledger:
            unit, token = legacy_ledger.groups()
            game = {
                "原石": "gs",
                "札记": "gs",
                "星琼": "sr",
                "星铁星琼": "sr",
                "菲林": "zzz",
            }[unit]
            name = NAMES[game]
            text = "账本"
            ledger_month = LEDGER_MONTH_NAMES.get(token, token) if token else None
        deck_index = None
        deck_match = re.fullmatch(
            r"七圣(?:召唤)?(?:查询)?(?:牌|卡)组(?:列表)?(?:\s*(\d{1,3}))?",
            text,
        )
        if deck_match:
            text = "七圣卡组"
            deck_index = int(deck_match[1]) if deck_match[1] else None
        card_name = None
        card_match = re.fullmatch(r"七圣(?:召唤)?卡牌\s*(.+)", text)
        if card_match:
            text = "七圣卡牌"
            card_name = card_match[1].strip()
        # 七圣召唤查询角色牌 / 七圣召唤查询行动牌
        collection_kind = None
        collection_match = re.fullmatch(
            r"七圣(?:召唤)?查询(?:(角色)|(行动))?(?:卡)?牌(?:列表)?",
            text,
        )
        if collection_match:
            text = "七圣收藏"
            if collection_match[1]:
                collection_kind = "avatar"
            elif collection_match[2]:
                collection_kind = "action"
            else:
                collection_kind = "all"
        operations = {
            "体力": "dailyNote",
            "查询体力": "dailyNote",
            "树脂": "dailyNote",
            "开拓力": "dailyNote",
            "电量": "dailyNote",
            "便笺": "dailyNote",
            "实时便笺": "dailyNote",
            "签到": "sign",
            "签到状态": "sign_info",
            "账本": "ys_ledger",
            "剧诗": "role_combat",
            "剧诗数据": "role_combat",
            "剧诗圣牌": "role_combat",
            "圣牌收藏": "role_combat",
            "剧诗圣牌收藏": "role_combat",
            "幻想剧诗": "role_combat",
            "幻想真境剧诗": "role_combat",
            "幽境": "hard_challenge",
            "幽境危战": "hard_challenge",
            "幽境危战数据": "hard_challenge",
            "更新幽境记录": "hard_challenge",
            "七圣卡组": "deckList",
            "七圣召唤卡组": "deckList",
            "七圣卡牌": "deckList",
            "七圣收藏": "tcgCollection",
            "幽境角色": "hard_challenge_popularity",
            "幽境可选角色": "hard_challenge_popularity",
        }
        operation = operations.get(text)
        # A read query answers for the member you @; only 签到 can change the
        # other person's account, so that one keeps acting on the sender.
        target = event.mentioned_user()
        if target and operation == "sign":
            target = ""
        # @ 了别人时还能不能出图：原版战斗卡（剧诗、幽境）都换人，只要 ta 自己存过
        # 米游社登录——上游那张卡是用账号本人的 CK 读私有战绩的，没登录就画不出来。
        member_ready = False
        if target and text in BATTLE_CARDS:
            member = self.accounts.selected(event.actor_of(target), game)  # ta 名下默认账号
            member_ready = bool(member and member["has_credentials"])  # 有 UID 且存过 CK 才算能画
        # 没有 @ 就照旧交给上游；有 @ 时只有 ta 能登录才让给上游，否则走下面的原生文字。
        if (
            self.battle_images
            and game == "gs"
            and text in BATTLE_CARDS
            and (not target or member_ready)
        ):
            return False  # The original handler supplies the complete image and period/mode selectors.
        if not operation:
            # 武器资料：`#飞雷`、`#飞雷之弦振`、`#武器 飞雷`。上游 68 条规则里没有一条认
            # 纯武器名，所以在这里接一次；查不到就回 False，消息照旧交给上游和大模型。
            return await self._weapon_reply(event, text, reply)
        if target:
            actor = event.actor_of(target)
        # Every game retains its own currency projection and account scope.
        selected = self.accounts.selected(actor, game)
        if not selected:
            await reply(
                at_reply(target, f"还没有绑定{name} UID。")
                if target
                else f"请先绑定{name} UID。"
            )
            return True
        if operation == "tcgCollection" or (operation == "deckList" and card_name):
            code, message = (
                await self._tcg_collection(
                    actor, game, selected["uid"], collection_kind or "all"
                )
                if operation == "tcgCollection"
                else await self._tcg_card_lookup(
                    actor, game, selected["uid"], card_name
                )
            )
            if code != 0:
                await reply(
                    at_reply(target, "这个账号没有米游社登录，查不到 ta 的数据。")
                    if target and code == -100
                    else message
                )
            else:
                await reply(message)
            return True
        result = await self.gateway.query(
            actor,
            game,
            selected["uid"],
            operation,
            {"month": ledger_month} if ledger_month else None,
        )
        if result["retcode"] != 0:
            # -100 means that member never lent this bot their Miyoushe login.
            await reply(
                at_reply(target, "这个账号没有米游社登录，查不到 ta 的数据。")
                if target and result["retcode"] == -100
                else result["message"]
            )
        elif operation == "dailyNote":
            view = daily_note_view(game, selected["uid"], result["data"])
            # The card may fail to render; its text fallback shows the masked UID
            # only.  The UID above still went to the service unmasked.
            fallback = notes_text(game, mask_uid(selected["uid"]), result["data"])
            await send_card(self.engine, event, "daily-note", view, reply, fallback)
        elif operation == "ys_ledger":
            await reply(ledger_text(game, selected["uid"], result["data"]))
        elif operation == "role_combat":
            if text in {"剧诗圣牌", "圣牌收藏", "剧诗圣牌收藏"}:
                await reply(tarot_text(selected["uid"], result["data"]))
            else:
                await reply(role_combat_text(selected["uid"], result["data"]))
        elif operation == "hard_challenge":
            if text == "更新幽境记录":
                await reply(hard_rank_summary(result["data"]))
            else:
                await reply(hard_challenge_text(selected["uid"], result["data"]))
        elif operation == "deckList":
            if card_name:
                await reply(tcg_card_text(selected["uid"], result["data"], card_name))
            elif deck_index:
                await reply(
                    deck_detail_text(selected["uid"], result["data"], deck_index)
                )
            else:
                await reply(deck_text(selected["uid"], result["data"]))
        elif operation == "hard_challenge_popularity":
            await reply(hard_challenge_roles_text(selected["uid"], result["data"]))
        elif operation == "sign":
            reward = result["data"]
            details = (
                f"：{reward.get('name', '')} × {reward['amount']}"
                if reward.get("name") and "amount" in reward
                else ""
            )
            await reply(f"{name}米游社签到成功{details}。")
        else:
            info = result["data"]
            await reply(
                f"{name}米游社签到：{'今日已签' if info.get('signed_in') else '今日未签'}；本月累计 {info.get('claimed_rewards', '未知')} 天。"
            )
        return True
