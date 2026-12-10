"""读取 Ark 的原神 / 星铁全服角色面板样本。

示例：#全服排行 雷神 伤害 10、#星铁全服排行 黄泉 评分、#全服统计 玛薇卡。
#全服名次 雷神 只按主动请求查询当前绑定的 UID。榜单和统计只传角色 ID。
角色面板复用公开样本绘图，并可显示同一账号主动查过的名次。
API 契约参考：https://github.com/NotIvny/ark-plugin/tree/dc759685bcb9ea9b673ac4cdce97516402a03456
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from collections import OrderedDict

import httpx

from .cards import mask_uid
from .engine import EngineError

LOG = logging.getLogger(__name__)
API = "https://ark.ivny.cn/rank/"
VERSION = "2.1.0"
GAME_PREFIX = r"#(?:星铁|原神)?"
PREFIX = re.compile(GAME_PREFIX + r"(?:角色)?全服(?P<action>排行|排名|统计|名次)(?P<query>.*)")
SUFFIX = re.compile(GAME_PREFIX + r"(?P<query>[^\s#]{1,24}?)全服(?P<action>排行|排名)")
HELP = (
    "全服角色排行 · Ark 面板样本\n"
    "#全服排行 雷神 伤害 10\n"
    "#星铁全服排行 黄泉 评分\n"
    "#全服统计 玛薇卡\n"
    "#全服名次 雷神（向 Ark 查询当前绑定 UID 的已有名次）\n"
    "排行可选伤害或评分，最多显示 20 名。"
)
METRICS = {"伤害": "dmg_avg", "评分": "mark_score"}
PERCENTILES = (1, 5, 10, 20, 30, 50, 70, 90, 95, 99)
SAMPLE_NOTE = "来源：Ark 社区公开面板样本"


class GlobalRank:
    def __init__(self, engine, accounts):
        self.engine = engine
        self.accounts = accounts
        self.public = OrderedDict()
        self.personal_ranks = OrderedDict()
        # 公开榜按角色和指标缓存，限制请求频率并合并同一时刻的重复请求。
        self.public_lock = asyncio.Lock()

    async def handle(self, incoming, reply) -> bool:
        """处理全服榜、样本统计或个人名次；普通群榜继续走原处理器。"""
        if incoming.game not in ("gs", "sr") or incoming.event_type != "message":
            return False
        match = PREFIX.fullmatch(incoming.text) or SUFFIX.fullmatch(incoming.text)
        if not match:
            return False
        action, query = match["action"], match["query"].strip()
        if not query or query == "帮助":
            await reply(HELP)
            return True
        try:
            name, metric, limit = parse_query(action, query)
            character = await self.engine.request(
                "character", {"game": incoming.game, "name": name}, timeout=10
            )
            if not character or character["game"] != incoming.game:
                await reply(f"未识别角色「{name}」，试试游戏内的角色名称。")
                return True
            await reply(await self.lookup(incoming, action, character, metric, limit))
        except ValueError as error:
            await reply(str(error))
        except (EngineError, TimeoutError, httpx.HTTPError, ArkError) as error:
            LOG.warning("Miao global rank unavailable: %s", type(error).__name__)
            await reply("全服榜数据暂不可用，请稍后重试。")
        return True

    async def lookup(self, incoming, action, character, metric, limit):
        """使用喵喵已解析的角色名和 ID，读取最合适的 Ark 榜单。"""
        primary = character["id"]
        candidates = character.get("wire_candidates") or [primary]
        # 星铁开拓者沿用群榜的奇数 ID。增强版先查自己的榜，再查基础 ID。
        ordered = (*candidates, primary) if len(candidates) > 1 else (primary, *candidates)
        identifiers = tuple(dict.fromkeys(map(int, ordered)))
        name = character["name"]
        if action == "名次":
            binding = self.accounts.selected(incoming.actor, incoming.game)
            if not binding:
                return "请先绑定要查询的游戏 UID。"
            return await self.personal(name, identifiers, str(binding["uid"]), incoming.actor)
        if action in ("排行", "排名"):
            for ident in identifiers:
                board = await self.read_public("custom", incoming.game, ident, metric)
                if board and board.get("rows"):
                    return leaderboard(name, metric, board, limit)
        for ident in identifiers:
            stats = await self.read_public("specific", incoming.game, ident)
            if any(stats.values()):
                intro = "排行明细暂不可用，以下为样本统计。\n" if action != "统计" else ""
                return intro + statistics(name, stats)
        return f"Ark 暂无「{name}」的已收录面板样本。"

    async def read_public(self, route, game, ident, metric=""):
        """限制匿名榜额度，短期复用榜单或上游额度状态。"""
        key = (route, game, ident, metric)
        async with self.public_lock:
            saved = self.public.get(key)
            if saved and saved[0] > time.monotonic():
                self.public.move_to_end(key)
                return saved[1]
            if route == "custom":
                payload = {"charId": ident, "game": game, "data": {
                    "rank": {"col": METRICS[metric], "order": "desc"},
                    "filter": [],
                    "nums": 20,
                }}
                try:
                    response = await post(route, payload)
                    data = response.get("data") if isinstance(response, dict) and response.get("retcode") == 0 else None
                except (ArkError, httpx.HTTPError):
                    data = None  # TOP 行不可读时还能用不限这项额度的统计接口。
                if (
                    not isinstance(data, dict)
                    or str(data.get("charId")) != str(ident)
                    or data.get("sortCol") != METRICS[metric]
                    or data.get("isSr") is not (game == "sr")
                    or not isinstance(data.get("rows"), list)
                ):
                    data = None
            else:
                response = await post(route, {"id": ident, "percent": 0})
                data = {
                    label: document
                    for label, document in zip(("评分", "伤害"), rank_data(response))
                }
            self.public[key] = (time.monotonic() + (3600 if data else 120), data)
            self.public.move_to_end(key)
            if len(self.public) > 256:
                self.public.popitem(last=False)
            return data

    async def panel(self, ident: int, actor: str, uid: str):
        """面板只向 Ark 发角色 ID。个人名次取自发送者主动查询后的短时缓存。"""
        try:
            stats = await asyncio.wait_for(self.read_public("specific", "gs", ident), timeout=2)
        except (TimeoutError, httpx.HTTPError, ArkError):
            return []
        saved = self.personal_ranks.get((actor, uid, ident))
        ranks = saved[1] if saved and saved[0] > time.monotonic() else {}
        return [
            chart for label in ("伤害", "评分")
            if (chart := panel_chart(label, stats.get(label), ranks.get(label)))
        ]

    async def personal(self, name, identifiers, uid: str, actor: str):
        """向上游查询已收录名次。update=0 不提交或刷新面板。"""
        for ident in identifiers:
            self.personal_ranks.pop((actor, uid, ident), None)
        for ident in identifiers:
            response = await post("data", {"id": ident, "uid": uid, "update": 0, "query": "all"})
            lines = []
            ranks = {}
            for label, entry in zip(("伤害", "评分"), rank_data(response, nested=False)):
                if not entry:
                    continue
                rank = str(entry.get("rank", ""))
                if re.fullmatch(r"[0-9 ,/，]+", rank) and len(rank) <= 32:
                    lines.append(f"{label}名次 {rank} · 数值 {number(entry.get('score'))}")
                    ranks[label] = rank
            if lines:
                self.personal_ranks[(actor, uid, ident)] = (time.monotonic() + 600, ranks)
                if len(self.personal_ranks) > 256:
                    self.personal_ranks.popitem(last=False)
                return "\n".join([f"{name} · 全服名次 · UID {mask_uid(uid)}", *lines, SAMPLE_NOTE])
        return f"Ark 尚未收录当前 UID 的「{name}」面板。"


class ArkError(RuntimeError):
    """上游服务响应无法读取。"""


async def post(route, payload):
    """请求固定的公开 API；请求体只用调用方明确列出的数据。"""
    async with httpx.AsyncClient(timeout=7) as client:
        response = await client.post(API + route, json={**payload, "version": VERSION})
        response.raise_for_status()
        try:
            return response.json()
        except ValueError as error:
            raise ArkError("Invalid Ark response") from error


# 同一 UID 的幽境全服名次短时间内不会变，重复看榜不再打接口。
_STYGIAN_TTL = 600
_stygian_cache: OrderedDict[str, tuple[float, str]] = OrderedDict()


def stygian_rank_label(item) -> str:
    """Turn one Ark stygian row into ``32 / 105078``, or ``""`` when it has no rank."""
    if not isinstance(item, dict) or item.get("retcode") != 100:
        return ""
    rank = item.get("rank")
    total = item.get("sum")
    if type(rank) is not int or not 0 < rank <= 10_000_000:
        return ""
    if type(total) is int and 0 < total <= 10_000_000:
        return f"{rank} / {total}"
    return str(rank)


def _remember_stygian(uid: str, label: str) -> None:
    _stygian_cache[uid] = (time.monotonic() + _STYGIAN_TTL, label)
    _stygian_cache.move_to_end(uid)
    if len(_stygian_cache) > 512:
        _stygian_cache.popitem(last=False)


async def _fetch_stygian(uids: list[str]) -> dict[str, str] | None:
    """Ask Ark once per 30 UIDs. ``None`` means the reply could not be trusted."""
    found: dict[str, str] = {}
    for offset in range(0, len(uids), 30):
        batch = uids[offset : offset + 30]
        try:
            response = await post("stygian", {"uid": batch})
        except (ArkError, httpx.HTTPError):
            return None
        if not isinstance(response, dict):
            return None
        code = response.get("retcode")
        if code == 102:
            for uid in batch:
                found[uid] = ""
            continue
        rows = response.get("data")
        if code != 100 or not isinstance(rows, list) or len(rows) < len(batch):
            return None
        for uid, item in zip(batch, rows):
            found[uid] = stygian_rank_label(item)
    return found


async def stygian_ranks(uids: list[str]) -> dict[str, str] | None:
    """Look up Ark's public 幽境名次 for these UIDs.

    Returns:
        ``uid -> "32 / 105078"``. UIDs Ark has not ranked are omitted.
        ``None`` when the service cannot be read, so the card can say so
        instead of pretending every player is unranked.
    """
    ordered: list[str] = []
    seen: set[str] = set()
    for uid in uids:
        text = str(uid or "").strip()
        if text.isdigit() and 8 <= len(text) <= 10 and text not in seen:
            seen.add(text)
            ordered.append(text)
    if not ordered:
        return {}
    now = time.monotonic()
    found: dict[str, str] = {}
    pending: list[str] = []
    for uid in ordered:
        cached = _stygian_cache.get(uid)
        if cached and cached[0] > now:
            _stygian_cache.move_to_end(uid)
            if cached[1]:
                found[uid] = cached[1]
            continue
        pending.append(uid)
    if not pending:
        return found
    fetched = await _fetch_stygian(pending)
    if fetched is None:
        return found or None
    for uid, label in fetched.items():
        _remember_stygian(uid, label)
        if label:
            found[uid] = label
    return found


def parse_query(action: str, query: str) -> tuple[str, str, int]:
    """读取「角色 [伤害/评分] [条数]」。名字和条数在调用网络前校验。"""
    parts = query.split()
    name = parts.pop(0)
    if len(name) > 24 or not re.fullmatch(r"[\w·・\-]+", name):
        raise ValueError("请填写角色名称，例如 #全服排行 雷神。")
    if action in ("统计", "名次") and parts:
        raise ValueError("该命令只需要一个角色名称。")
    metric = parts.pop(0) if parts and parts[0] in METRICS else "伤害"
    if len(parts) > 1 or parts and (
        not re.fullmatch(r"[0-9]{1,2}", parts[0]) or not 1 <= int(parts[0]) <= 20
    ):
        raise ValueError("请写「角色 [伤害或评分] [1～20]」，例如 #全服排行 雷神 评分 10。")
    return name, metric, int(parts[0]) if parts else 10


def rank_data(response, *, nested=True):
    """校验 Ark 的双指标响应，保留成功项并保留它所在的指标位置。"""
    if not isinstance(response, list):
        return []
    return [
        (entry.get("data", {}) if nested else entry)
        if isinstance(entry, dict) and entry.get("retcode") == 100
        and (not nested or isinstance(entry.get("data"), dict)) else {}
        for entry in response[:2]
    ]


def number(value) -> str:
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return "—"
    return f"{numeric:,.2f}" if math.isfinite(numeric) else "—"


def caption(value) -> str:
    """只保留适合出现在一行 QQ 文本里的公开标签。"""
    return re.sub(r"[^\w·・（）() /+.%‐-]", "", str(value or ""))[:36]


def panel_chart(label, data, rank):
    """将实测分位映射到 360×80 的折线。各榜独立使用自己的纵轴。"""
    if not data or type(data.get("total")) is not int or data["total"] <= 0:
        return None
    scores = data.get("scores")
    if not isinstance(scores, list):
        return None
    points = []
    for percentile, value in zip(PERCENTILES, scores):
        if type(value) not in (int, float, str):
            continue
        try:
            score = float(value)
        except (ValueError, OverflowError):
            continue
        if 0 <= score <= 1e15:
            points.append((percentile, score))
    if len(points) < 2:
        return None
    low = min(score for _, score in points)
    high = max(score for _, score in points)
    height = high - low
    coordinates = []
    for percentile, score in points:
        x = 6 + (percentile - 1) * 348 / 98
        y = 74 - 68 * (score - low) / height if height else 40
        coordinates.append(f"{x:.1f},{y:.1f}")
    thresholds = dict(points)
    return {
        "title": "伤害排名" if label == "伤害" else "圣遗物评分排名",
        "scenario": caption(data.get("name")) if label == "伤害" else "",
        "total": f"{data['total']:,}",
        "rank": rank,
        "curve": " ".join(coordinates),
        "top10": number(thresholds[10]) if 10 in thresholds else "",
        "top50": number(thresholds[50]) if 50 in thresholds else "",
    }


def leaderboard(name, metric, board, limit) -> str:
    """按上游顺序显示榜单，UID 即使由上游返回完整值也要打码。"""
    rows = board["rows"]
    if not isinstance(rows, list):
        raise ArkError("Invalid Ark rows")
    title = f"{name} · 全服{metric}排行"
    skill = caption(board.get("dmgTitle")) if metric == "伤害" else ""
    if skill:
        title += f" · {skill}"
    lines = [title]
    for index, row in enumerate(rows[:limit], 1):
        if not isinstance(row, dict):
            raise ArkError("Invalid Ark row")
        raw_uid = str(row.get("uid", ""))
        uid = mask_uid(raw_uid) if re.fullmatch(r"[0-9*]{8,12}", raw_uid) else "***"
        weapon = caption(row.get("weapon_name"))
        progress = f"{number(row.get(METRICS[metric]))} · UID {uid}"
        if type(row.get("cons")) is int and 0 <= row["cons"] <= 6:
            progress += f" · {row['cons']}{'魂' if board.get('isSr') else '命'}"
        if weapon:
            progress += f" · {weapon}"
        lines.append(f"{index}. {progress}")
    return "\n".join([*lines, SAMPLE_NOTE])


def statistics(name, stats) -> str:
    """显示样本量、榜首和常用分位门槛。"""
    lines = [f"{name} · 全服样本统计"]
    for label, data in stats.items():
        if not data or type(data.get("total")) is not int or data["total"] <= 0:
            continue
        skill = caption(data.get("name")) if label == "伤害" else ""
        title = f"{label}（{skill}）" if skill else label
        lines.append(f"{title} · {data['total']:,} 份 · 榜首 {number(data.get('top1'))}")
        scores = data.get("scores")
        if isinstance(scores, list):
            thresholds = [f"前{level}% {number(score)}"
                          for level, score in zip(PERCENTILES, scores) if level in (1, 10, 50)]
            if thresholds:
                lines.append(" / ".join(thresholds))
    return "\n".join([*lines, SAMPLE_NOTE]) if len(lines) > 1 else f"Ark 暂无「{name}」的已收录面板样本。"
