"""按名字查一把原神武器：识别入口、向上游内核取数、给出卡面模型与文字回落。

上游只有一个数据来源，Python 这边一个字都不复制：

* ``models/Weapon.js`` 用 ``Meta`` 的别名表把「飞雷」认成「飞雷之弦振」
  （``resources/meta-gs/weapon/alias.js`` 的 ``abbr``）；
* 图片、满级数值、精炼文案、突破材料都在
  ``resources/meta-gs/weapon/<类型目录>/<武器名>/`` 里；
* 这里只把 worker 返回的字段摊成中文，渲染由 ``weapon-detail`` 卡片负责。

调用示例::

    from .weapon_detail import parse_query, lookup, card_model, detail_text

    name = parse_query("飞雷")                        # -> "飞雷"
    payload = await lookup(engine, name)              # 查不到是 None
    model = card_model(payload)                       # 模板与文字共用这一份
    await send_card(engine, event, "weapon-detail", model, reply, detail_text(model))

``lookup`` 返回 ``None`` 有三种情况，调用方一律当作「这条消息不归武器卡管」，
让消息继续往下走（上游规则、其它插件、大模型）：名字不是武器、worker 没准备好、
worker 报错或超时。
"""

from __future__ import annotations

import logging

from .engine import EngineError

LOG = logging.getLogger(__name__)

# 武器副属性的中文说法。上游 attrMap 只有圣遗物那一份，而武器的 bonusKey 实测
# 只有这八种取值（257 把武器：atkPct/cpct/cdmg/hpPct/defPct/mastery/recharge/phy，
# 另有 10 把三星没有副属性），所以这张表就是全部。
BONUS_LABELS = {
    "atkPct": "攻击力",
    "hpPct": "生命值",
    "defPct": "防御力",
    "cpct": "暴击率",
    "cdmg": "暴击伤害",
    "mastery": "元素精通",
    "recharge": "元素充能效率",
    "phy": "物理伤害加成",
}

STAR_LABELS = {5: "五星", 4: "四星", 3: "三星", 2: "二星", 1: "一星"}
NOTICE = "数值取 90 级满突破；图片与文案来自本机 meta，未联网。"

# 显式写法：`#武器 飞雷`、`#武器详情 飞雷`、`#查武器 飞雷`。
EXPLICIT = ("武器详情", "武器资料", "查武器", "武器")


def parse_query(text: str) -> str | None:
    """认出这条消息要查哪把武器，认不出返回 ``None``。

    Args:
        text: 已经剥掉 ``#`` 与游戏前缀的消息正文，例如 ``"飞雷"``。

    Returns:
        交给 worker 的名字（可以是全名，也可以是上游别名）；不是武器查询时返回
        ``None``。这里不判断名字存不存在——那是内核的事，查不到就让消息继续往下走。
    """
    body = str(text or "").strip().strip("「」『』\"' ")
    if not body:
        return None
    for prefix in EXPLICIT:  # 显式写法先剥前缀，剩下的部分才是名字
        if body == prefix:
            return None  # 只写关键词没写名字：不接管，让帮助或上游去回答
        if body.startswith(prefix):
            return body[len(prefix) :].strip().strip("「」『』\"' ") or None
    # 裸名字：`#飞雷`。只认「没有空白、不是 #/@、没有数字」的 1~12 字串，别的一律
    # 不进 worker——上游的指令都带关键字，剩下的纯名字只可能是武器。
    if len(body) > 12 or any(ch.isspace() or ch in "#@" or ch.isdigit() for ch in body):
        return None
    return body


async def lookup(engine, name: str, game: str = "gs") -> dict | None:
    """问 worker 要一把武器的数据；查不到或问不动都返回 ``None``。

    Args:
        engine: 插件持有的 worker 句柄（可能还没启动）。
        name: 用户写的名字，可以是别名（飞雷、雾切）。
        game: 目前只接原神（``gs``）；星铁光锥的 meta 结构不同，另行处理。

    Returns:
        worker 给出的武器字典，至少含 ``name``；否则 ``None``。
    """
    root = getattr(engine, "root", None)
    # 没准备的运行目录下 request 会先拉起 worker 再失败，每条消息留一行告警；
    # 这里用 main.py 的同一条判据先看一眼。测试里的假引擎没有 root，当作可用。
    if engine is None or game != "gs" or (root is not None and not (root / "bridge" / "main.mjs").is_file()):
        return None
    try:
        payload = await engine.request("weapon_detail", {"name": name, "game": game})
    except (EngineError, TimeoutError, OSError) as error:
        LOG.warning("Miao weapon lookup failed: %s", type(error).__name__)
        return None
    if not isinstance(payload, dict) or not payload.get("name"):
        return None
    return payload


def card_model(payload: dict) -> dict:
    """把 worker 的原始字典整成卡面和文字共用的展示模型。

    只做三件事：去掉上游文案里的标签、数字按游戏里的样子写、缺项就不出现。
    数值来自 ``Weapon.calcAttr(90, 满突破)``，不是这里算的。

    Args:
        payload: ``lookup`` 的返回值。

    Returns:
        模板直接可用的字典；``stats``/``affixes``/``materials`` 可能为空列表。
    """
    def plain(text) -> str:
        """上游文案里的 ``<nobr>``/``<br/>``/``<strong>`` 换成纯文本与换行。"""
        value = str(text or "")
        for tag in ("<br/>", "<br>", "<br />"):
            value = value.replace(tag, "\n")
        for tag in ("<nobr>", "</nobr>", "<strong>", "</strong>"):
            value = value.replace(tag, "")
        return value.strip()

    star = payload.get("star")
    star_text = STAR_LABELS.get(star, "") if type(star) is int else ""
    type_label = str(payload.get("type_label") or "").strip()

    stats = []
    try:
        attack = str(int(round(float(payload.get("attack")))))
    except (TypeError, ValueError):
        attack = ""
    if attack:
        stats.append({"label": "基础攻击", "value": attack})
    bonus_label = BONUS_LABELS.get(str(payload.get("bonus_key") or ""), "")
    try:
        bonus_value = f"{float(payload.get('bonus_value')):.1f}%"
    except (TypeError, ValueError):
        bonus_value = ""
    if bonus_label and bonus_value:
        stats.append({"label": bonus_label, "value": bonus_value})

    affixes = []
    for entry in payload.get("affixes") or []:
        text = plain(entry.get("text")) if isinstance(entry, dict) else ""
        if not text:
            continue
        level = entry.get("level")
        affixes.append(
            {"label": f"精炼 {level} 阶" if type(level) is int else "精炼", "text": text}
        )

    materials = []
    for entry in payload.get("materials") or []:
        # worker 给的是 [{kind, name, icon}]；icon 可能是空串（上游没有这条材料），
        # 那就只留名字，模板会少画一张图而不是画个坏图标。
        name = str((entry or {}).get("name") or "").strip() if isinstance(entry, dict) else ""
        if name:
            materials.append({"name": name, "icon": str(entry.get("icon") or "")})

    return {
        "name": str(payload.get("name") or ""),
        "type_label": type_label,
        "star": star if type(star) is int else 0,
        "subtitle": " · ".join(part for part in (type_label, star_text) if part),
        "images": payload.get("images") or {},
        "stats": stats,
        "affix_title": str(payload.get("affix_title") or "").strip(),
        "affixes": affixes,
        "materials": materials,
        "lore": plain(payload.get("desc")),
        "notice": NOTICE,
    }


def detail_text(model: dict) -> str:
    """纯文字版武器资料，出图失败时原样发出去。

    Args:
        model: ``card_model`` 的返回值。

    Returns:
        多行文字；缺哪一项就少哪一行，不补「未知」。
    """
    lines = [f"{model['name']}（{model['subtitle']}）" if model["subtitle"] else model["name"]]
    if model["stats"]:
        lines.append(" · ".join(f"{row['label']} {row['value']}" for row in model["stats"]))
    if model["affix_title"]:
        lines.append(model["affix_title"])
    for entry in model["affixes"]:
        lines.append(f"{entry['label']}：{entry['text']}")
    if model["materials"]:
        lines.append("突破材料：" + " / ".join(item["name"] for item in model["materials"]))
    if model["lore"]:
        lines.append(model["lore"])
    lines.append(model["notice"])
    return "\n".join(lines)
