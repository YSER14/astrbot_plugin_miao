"""Shared view-model contracts and text fallbacks for the native image cards.

Why this file exists
--------------------
A card template must never receive a raw service payload or an account object.
Each ``*_view`` function below copies only the fields the template is allowed to
show into a small dictionary.  Missing fields stay missing (the template hides
them); they are not turned into zero.

``send_card`` is the only place that talks to the renderer.  If the worker is
unavailable, times out, returns something that is not an image, or the platform
refuses the image, it sends the caller's existing text version instead.  Data
errors raised while building a view-model happen before ``send_card`` and are
deliberately not caught here.

Example::

    view = daily_note_view("gs", uid, data)
    await send_card(
        engine, event, "daily-note", view, reply,
        notes_text("gs", mask_uid(uid), data),
    )

The fallback text is built before ``send_card`` runs, so it must already be
safe to show: the callers pass ``mask_uid(uid)`` to the text formatter while
the service query keeps the real UID.
"""

from __future__ import annotations

import logging

from .engine import EngineError
from .weapon_overview import STAR_LABELS, WEAPON_TYPES

LOG = logging.getLogger(__name__)

CARD_TEMPLATES = frozenset(
    {"daily-note", "hard-rank", "simulation-result", "weapon-detail", "weapon-overview"}
)
# 卡面数据从哪来：daily-note/simulation-result/weapon-overview/hard-rank 的视图在本文件
# 的 ``*_view`` 里拼；``weapon-detail`` 的模型由 ``weapon_detail.card_model`` 给——那把
# 武器的全部字段都在上游 meta 里，先摊成展示模型再交过来，这里只管渲染。
GAME_NAMES = {"gs": "原神", "sr": "星铁", "zzz": "绝区零"}
KIND_LABELS = {"character": "角色池", "weapon": "武器池", "standard": "常驻池"}
SIMULATION_NOTICE = "线性软保底模拟；不会写入真实抽卡记录。"
WEAPON_NOTICE = "米游社只返回当前已装备的武器，不包含未装备库存。"


def mask_uid(uid) -> str:
    """Mask a UID for display while keeping it recognisable to its owner.

    ``100000000`` becomes ``100***000``.  Short or missing values become
    ``***`` so a card never prints a complete account identifier.
    """
    text = str(uid or "").strip()
    if len(text) <= 6:
        return "***" if text else "***"
    return text[:3] + "*" * (len(text) - 6) + text[-3:]


def duration(value) -> str:
    """Format a service-provided number of seconds without inventing missing data."""
    try:
        seconds = max(0, int(value))
    except (TypeError, ValueError):
        return "未知"
    if seconds == 0:
        return "已回满"
    minutes = (seconds + 59) // 60
    return f"{minutes // 60}小时{minutes % 60}分" if minutes >= 60 else f"{minutes}分"


def transformer_left(recovery: dict) -> str:
    """Join the service's Day/Hour/Minute/Second countdown, skipping zero parts."""
    parts = []
    for key, unit in (("Day", "天"), ("Hour", "小时"), ("Minute", "分"), ("Second", "秒")):
        try:
            amount = int(recovery.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if amount > 0:
            parts.append(f"{amount}{unit}")
    return "".join(parts[:2])


def _plain(value):
    """Return a printable primitive, or None when the service returned no value."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float, str)):
        text = str(value).strip()
        return text or None
    return None


def _row(rows: list[dict], label: str, value) -> None:
    """Append one label/value row only when the value really exists."""
    text = _plain(value)
    if text is not None:
        rows.append({"label": label, "value": text})


def _pair(rows: list[dict], label: str, current: str, maximum: str, source: dict) -> None:
    """Append a ``current/maximum`` row only when both service fields exist."""
    if current not in source or maximum not in source:
        return
    left, right = _plain(source[current]), _plain(source[maximum])
    if left is None or right is None:
        return
    rows.append({"label": label, "value": f"{left}/{right}"})


def _expedition(index: int, item: dict) -> dict:
    """Keep only the expedition name and a human status, never the raw icon URL."""
    label = _plain(item.get("name")) or f"派遣{index}"
    if item.get("status") == "Finished":
        status = "已完成"
    else:
        remain = item.get("remained_time", item.get("remaining_time"))
        status = f"剩余{duration(remain)}" if remain is not None else "进行中"
    return {"label": label, "status": status}


def daily_note_view(game: str, uid, data: dict) -> dict:
    """Build the daily-note card contract from one service payload.

    The card shows only the fields the text version already presents.  A field
    that is absent from the service response is omitted; a zero is shown only
    when the service explicitly returned zero.

    Raises:
        TypeError: If the payload is not a mapping.
    """
    if not isinstance(data, dict):
        raise TypeError("daily note payload must be a mapping")
    rows: list[dict] = []
    if game == "gs":
        _pair(rows, "树脂", "current_resin", "max_resin", data)
        if "resin_recovery_time" in data:
            _row(rows, "恢复", duration(data["resin_recovery_time"]))
        _pair(rows, "每日委托", "finished_task_num", "total_task_num", data)
        _pair(rows, "洞天宝钱", "current_home_coin", "max_home_coin", data)
        _pair(rows, "派遣", "current_expedition_num", "max_expedition_num", data)
        if "is_extra_task_reward_received" in data:
            _row(
                rows,
                "委托额外奖励",
                "已领取" if data["is_extra_task_reward_received"] else "未领取",
            )
        _pair(rows, "周本减半", "remain_resin_discount_num", "resin_discount_num_limit", data)
        if "home_coin_recovery_time" in data:
            _row(rows, "宝钱回满", duration(data["home_coin_recovery_time"]))
        transformer = data.get("transformer")
        if (
            isinstance(transformer, dict)
            and transformer.get("obtained")
            and isinstance(transformer.get("recovery_time"), dict)
        ):
            recovery = transformer["recovery_time"]
            if recovery.get("reached"):
                _row(rows, "参量质变仪", "可使用")
            else:
                left = transformer_left(recovery)
                _row(rows, "参量质变仪", "冷却中" + (f"，剩余{left}" if left else ""))
    elif game == "sr":
        _pair(rows, "开拓力", "current_stamina", "max_stamina", data)
        if "stamina_recover_time" in data:
            _row(rows, "恢复", duration(data["stamina_recover_time"]))
        if "current_reserve_stamina" in data:
            _row(rows, "后备开拓力", data["current_reserve_stamina"])
        _pair(rows, "每日实训", "current_train_score", "max_train_score", data)
        _pair(rows, "模拟宇宙积分", "current_rogue_score", "max_rogue_score", data)
        _pair(rows, "差分宇宙积分", "rogue_tourn_weekly_cur", "rogue_tourn_weekly_max", data)
        _pair(rows, "派遣", "accepted_epedition_num", "total_expedition_num", data)
    else:
        energy = data.get("energy")
        if isinstance(energy, dict):
            progress = energy.get("progress") if isinstance(energy.get("progress"), dict) else energy
            _pair(rows, "电量", "current", "max", progress)
            if "restore" in energy:
                _row(rows, "恢复", duration(energy["restore"]))
        vitality = data.get("vitality")
        if isinstance(vitality, dict):
            _pair(rows, "每日活跃", "current", "max", vitality)
        if "card_sign" in data:
            _row(
                rows,
                "刮刮卡",
                {
                    "CardSignDone": "已完成",
                    "CardSignNotDone": "未完成",
                    "CardSignNo": "未完成",
                }.get(data["card_sign"], "状态未知"),
            )
        sale = data.get("vhs_sale")
        state = sale.get("sale_state") if isinstance(sale, dict) else data.get("video_store_state")
        if state:
            _row(
                rows,
                "录像店",
                {
                    "SaleStateDone": "可领取收益",
                    "SaleStateNo": "等待营业",
                    "SaleStateDoing": "营业中",
                }.get(state, "状态未知"),
            )

    expeditions = []
    for index, item in enumerate(data.get("expeditions") or [], 1):
        if isinstance(item, dict):
            expeditions.append(_expedition(index, item))

    masked = mask_uid(uid)
    return {
        "title": "实时便笺",
        "game": str(game or ""),
        "game_label": GAME_NAMES.get(game, str(game or "")),
        "uid": masked,
        "subtitle": f"UID {masked}",
        "rows": rows,
        "expeditions": expeditions,
        "notice": "" if rows or expeditions else "接口未返回可展示的便笺字段。",
    }


def simulation_result_view(
    kind: str,
    pool: dict,
    results,
    pity5,
    used,
    limit,
) -> dict:
    """Build the simulation-result card from the draws already spent.

    ``results`` is the exact ``(rank, name)`` list produced for this request.
    The view never contains a banner object, a player object, or a credential.
    """
    items = []
    for rank, name in results:
        items.append({"rank": int(rank), "name": str(name)})
    kind_label = KIND_LABELS.get(kind, "角色池")
    banner = ""
    if isinstance(pool, dict):
        version = _plain(pool.get("version")) or ""
        half = _plain(pool.get("half")) or ""
        banner = " ".join(part for part in (version, half) if part)
    view = {
        "title": "模拟抽卡结果",
        "badge": "模拟",
        "kind": str(kind or ""),
        "kind_label": kind_label,
        "subtitle": kind_label + (f" · {banner}" if banner else ""),
        "items": items,
        "draw_count": len(items),
        "five_star_count": sum(item["rank"] == 5 for item in items),
        "notice": SIMULATION_NOTICE,
    }
    if type(pity5) is int:
        view["pity5"] = pity5
    if type(used) is int and type(limit) is int:
        view["progress"] = f"{used}/{limit}"
    return view


def weapon_overview_view(uid, data: dict, rarities=None) -> dict:
    """Build the equipped-weapon card from ``build_weapon_overview`` output.

    The builder already filtered to equipped weapons and sorted them; this
    function preserves that order and never re-filters or re-sorts.
    """
    if not isinstance(data, dict):
        raise TypeError("weapon overview payload must be a mapping")
    items = []
    for item in data.get("list") or []:
        row = {}
        for key in (
            "role_name",
            "role_level",
            "role_rarity",
            "name",
            "rarity",
            "level",
            "affix_level",
            "type",
        ):
            value = item.get(key)
            if value is not None and value != "":
                row[key] = value
        if row.get("name"):
            items.append(row)

    counts = {}
    raw_count = data.get("count")
    if isinstance(raw_count, dict):
        for key in ("five", "four", "three"):
            if type(raw_count.get(key)) is int:
                counts[key] = raw_count[key]

    types = []
    if isinstance(raw_count, dict):
        for name in WEAPON_TYPES:
            if type(raw_count.get(name)) is int:
                types.append({"name": name, "count": raw_count[name]})

    masked = mask_uid(uid)
    label = ""
    if rarities:
        label = "/".join(
            STAR_LABELS[item] for item in sorted(rarities, reverse=True) if item in STAR_LABELS
        )
    subtitle = f"UID {masked} · 已装备 {len(items)} 把" + (label if label else "")
    return {
        "title": "武器总览",
        "uid": masked,
        "subtitle": subtitle,
        "counts": counts,
        "types": types,
        "items": items,
        "notice": WEAPON_NOTICE,
        "empty": not items,
    }


async def send_card(engine, event, template: str, data: dict, reply, text: str) -> bool:
    """Render one card, falling back to ``text`` when rendering or sending fails.

    Returns:
        ``True`` when the image was accepted by ``reply``; ``False`` when the
        text fallback was sent instead.  Data errors are not caught here.
    """
    if template not in CARD_TEMPLATES:
        raise ValueError(f"Unknown card template: {template}")
    if engine is None:
        await reply(text)
        return False
    try:
        image = await engine.request(
            "card",
            {
                "template": template,
                "event": event.worker_payload(),
                "data": data,
            },
        )
    except (EngineError, TimeoutError, OSError) as error:
        LOG.warning("Miao card %s render failed: %s", template, type(error).__name__)
        await reply(text)
        return False
    if not isinstance(image, dict) or image.get("type") != "image" or not image.get("file"):
        LOG.warning("Miao card %s returned no image; using text", template)
        await reply(text)
        return False
    try:
        await reply(image)
    except Exception as error:  # noqa: BLE001 - any delivery failure gets the text version
        LOG.warning("Miao card %s delivery failed: %s", template, type(error).__name__)
        await reply(text)
        return False
    return True
