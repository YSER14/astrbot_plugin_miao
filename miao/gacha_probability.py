"""原神和星铁限定池的抽卡期望、预算达成概率和累计曲线。

QQ 示例：#抽卡概率 角色 2 水位 35 明光 2 武器 1 命定 1 预算 160
调用：calculate(*parse("sr", "光锥 1 水位 25 预算 60"))。
武器按已定轨、全程保留定轨计算。软保底和未公开的明光概率属于估算。
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import re
from bisect import bisect_left
from dataclasses import dataclass, field
from functools import cache
from itertools import accumulate
from math import fsum

from .engine import EngineError

LOG = logging.getLogger(__name__)
COMMAND = re.compile(r"^#(?:星铁|原神)?抽卡(?P<action>期望|概率曲线|概率)(?P<args>.*)", re.S)
TOKEN = re.compile(r"(角色|武器|光锥|水位|大保底|小保底|明光|命定|预算)\s*(?:[:：=]\s*)?([0-9]{1,4})?")
HELP = (
    "限定池抽卡计算\n"
    "#抽卡期望 角色 1 水位 35 大保底 预算 80\n"
    "#抽卡概率 角色 2 明光 2 武器 1 水位 20 命定 1 预算 160\n"
    "#星铁抽卡概率 角色 2 光锥 1 水位 30 预算 180\n"
    "角色填还差几只（1～7），武器或光锥填还差几把（1～5）。"
    "水位、大保底、明光和命定写在对应池子后，可省略。"
    "明光填估计的阶段 0～3，原神武器按已定轨计算。"
)
MODEL_NOTE = "软保底及捕获明光阶段按社区模型估算。"


@dataclass(frozen=True)
class Pool:
    label: str
    hard: int
    base: float
    soft: int
    step: float
    featured: float


# 基础率和硬保底来自公告。软保底采用 GGanalysis 的社区采样估计：
# https://github.com/OneBST/GGanalysis/tree/main/GGanalysis/games
POOLS = {
    "gs": {
        "角色": Pool("角色", 90, .006, 74, .06, .5),
        "武器": Pool("武器", 80, .007, 63, .07, .375),
    },
    "sr": {
        "角色": Pool("角色", 90, .006, 74, .06, .5),
        "光锥": Pool("光锥", 80, .008, 66, .07, .75),
    },
}


@dataclass
class Target:
    pool: Pool
    copies: int
    pity: int = 0
    guaranteed: bool = False
    glow: int = 0
    fate: int = 0
    fields: set[str] = field(default_factory=set, repr=False)

    def describe(self) -> str:
        text = f"{self.pool.label} ×{self.copies} · 水位 {self.pity} · "
        if self.pool.label == "武器":
            return text + f"{'UP保底' if self.guaranteed else '小保底'} · 命定 {self.fate}"
        return text + ("大保底" if self.guaranteed else "小保底") + (
            f" · 明光 {self.glow}" if self.pool is POOLS["gs"]["角色"] else ""
        )


@dataclass(frozen=True)
class Result:
    targets: list[Target]
    cumulative: list[float]
    mean: float
    budget: int | None

    @property
    def hard(self) -> int:
        return len(self.cumulative) - 1

    def quantile(self, chance: float) -> int:
        return bisect_left(self.cumulative, chance)

    def chance(self, pulls: int) -> float:
        return self.cumulative[min(pulls, self.hard)]

    def summary(self, game: str) -> str:
        title = "星铁跃迁" if game == "sr" else "原神祈愿"
        lines = [title + " · 限定池", *(target.describe() for target in self.targets)]
        lines.append(f"期望 {self.mean:.1f} 抽 · 最迟 {self.hard} 抽达成")
        lines.append("达到 " + " / ".join(
            f"{level}%：{self.quantile(level / 100)} 抽" for level in (50, 75, 90, 95)
        ))
        if self.budget is not None:
            lines.append(f"{self.budget} 抽内达成：{percentage(self, self.budget)}")
        return "\n".join([*lines, MODEL_NOTE])


def parse(game: str, text: str) -> tuple[list[Target], int | None]:
    """把命令转成每池独立的当前水位、保底状态及目标数量。"""
    targets = {}
    current = None
    budget = None
    position = 0
    while (rest := text[position:].lstrip()):
        match = TOKEN.match(rest)
        if match is None:
            raise ValueError("有无法识别的参数，请发送 #抽卡概率 查看用法。")
        position = len(text) - len(rest) + match.end()
        key, raw = match.groups()
        value = int(raw) if raw is not None else None
        if key in ("角色", "武器", "光锥"):
            if key not in POOLS[game]:
                raise ValueError("原神用「武器」，星铁用「光锥」。")
            if key in targets or value is None or not 1 <= value <= (7 if key == "角色" else 5):
                raise ValueError("每种池子只能写一次，数量为角色 1～7、武器或光锥 1～5。")
            current = Target(POOLS[game][key], value)
            targets[key] = current
            continue
        if key == "预算":
            if budget is not None or value is None or value > 2500:
                raise ValueError("预算请填一次，范围为 0～2500 抽。")
            budget = value
            continue
        if current is None:
            raise ValueError("请先写角色、武器或光锥的目标数量。")
        set_progress(current, key, value)
    if not targets:
        raise ValueError("请填写要抽的角色、武器或光锥数量。")
    return list(targets.values()), budget


def set_progress(target: Target, key: str, value: int | None) -> None:
    """设置当前池的一个进度字段，拒绝重复或不适用的参数。"""
    field_name = "保底" if key in ("大保底", "小保底") else key
    if field_name in target.fields:
        raise ValueError(f"{target.pool.label}的{field_name}只能写一次。")
    target.fields.add(field_name)
    if field_name == "保底" and value is None:
        target.guaranteed = key == "大保底"
    elif key == "水位" and value is not None and 0 <= value < target.pool.hard:
        target.pity = value
    elif key == "明光" and target.pool is POOLS["gs"]["角色"] and value in range(4):
        target.glow = value
    elif key == "命定" and target.pool.label == "武器" and value in (0, 1):
        target.fate = value
    else:
        raise ValueError(
            f"{target.pool.label}的「{key}」无效。水位须为 0～{target.pool.hard - 1}，"
            "保底不用写数字，明光限原神角色（0～3），命定限原神武器（0～1）。"
        )


@cache
def five_star(pool: Pool, pity: int) -> list[float]:
    """从当前水位到下一个五星的等待抽数分布，索引是抽数。"""
    waiting = [0.0]
    remaining = 1.0
    for pull in range(pity + 1, pool.hard + 1):
        increase = max(0, pull - pool.soft + 1) * pool.step
        # 武器样本的拟合线会在 80 抽前碰到 100%，保留极小尾部至官方硬保底。
        rate = 1.0 if pull == pool.hard else min(.999, pool.base + increase)
        waiting.append(remaining * rate)  # 前面全部未出五星，这一抽出五星。
        remaining *= 1 - rate
    return waiting


def add_convolution(output: list[float], left: list[float], right: list[float], chance: float = 1.0) -> None:
    """把两段相继发生的等待时间相加，并按分支概率累加到输出。"""
    for elapsed, mass in enumerate(left):
        if not mass:
            continue
        scaled = mass * chance
        for delay, weight in enumerate(right):
            output[elapsed + delay] += scaled * weight


@cache
def two_five_stars(pool: Pool, pity: int) -> list[float]:
    """先歪一个五星再从零水位等保底，得到两段等待的总分布。"""
    first, second = five_star(pool, pity), five_star(pool, 0)
    both = [0.0] * (len(first) + len(second) - 1)
    add_convolution(both, first, second)
    return both


def branches(target: Target, initial: bool, glow: int):
    """取得下一份目标后，列出明光阶段、所等五星个数和分支概率。"""
    if initial and (target.fate or (target.guaranteed and target.pool.label != "武器")):
        return [(glow, 1, 1.0)]  # 大保底不改变明光阶段。
    if target.pool is POOLS["gs"]["角色"]:
        # 社区数据模型：自然赢减一级、歪加一级、触发明光回到 1。
        # 第 2 阶段救回 1/11 的本应歪池，令长期小保底 UP 率吻合 55%。
        rescue = (0.0, 0.0, 1 / 11, 1.0)[glow]
        return [
            (max(0, glow - 1), 1, .5),
            (1, 1, .5 * rescue),
            (min(3, glow + 1), 2, .5 * (1 - rescue)),
        ]
    # 原神武器的 UP 保底只会把五星限制在两把 UP 中。歪后满命定才必出目标。
    featured = .5 if initial and target.guaranteed else target.pool.featured
    return [(0, 1, featured), (0, 2, 1 - featured)]


def pool_distribution(target: Target) -> list[float]:
    """逐份抽取目标，按明光阶段保留已用抽数的概率质量。"""
    by_glow = {target.glow: [1.0]}
    for copy in range(target.copies):
        next_glow = {}
        pity = target.pity if copy == 0 else 0
        for glow, previous in by_glow.items():
            for next_stage, stars, chance in branches(target, copy == 0, glow):
                if not chance:
                    continue
                waiting = five_star(target.pool, pity) if stars == 1 else two_five_stars(target.pool, pity)
                output = next_glow.setdefault(next_stage, [])
                output.extend([0.0] * (len(previous) + len(waiting) - 1 - len(output)))
                add_convolution(output, previous, waiting, chance)
        by_glow = next_glow
    length = max(map(len, by_glow.values()))
    mass = [0.0] * length
    for branch in by_glow.values():
        for pulls, chance in enumerate(branch):
            mass[pulls] += chance
    return mass


def calculate(targets: list[Target], budget: int | None) -> Result:
    """计算抽齐所有指定目标的抽数分布，双池总抽数使用卷积。"""
    mass = pool_distribution(targets[0])
    if len(targets) == 2:
        other = pool_distribution(targets[1])
        combined = [0.0] * (len(mass) + len(other) - 1)
        add_convolution(combined, mass, other)
        mass = combined
    total = fsum(mass)
    mean = fsum(pulls * probability for pulls, probability in enumerate(mass)) / total
    cumulative = [min(1.0, probability / total) for probability in accumulate(mass)]
    cumulative[-1] = 1.0
    return Result(targets, cumulative, mean, budget)


def percentage(result: Result, pulls: int) -> str:
    if pulls >= result.hard:
        return "100%"
    probability = result.chance(pulls)
    if probability >= .99995:
        return ">99.99%"
    if 0 < probability < .00005:
        return "<0.01%"
    return f"{probability:.2%}"


def draw(result: Result, game: str) -> bytes:
    """生成内存里的 PNG 供 AstrBot 发图，期间不写用户文件。"""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1000, 670), "#111b2c")
    canvas = ImageDraw.Draw(image)
    font_path = "C:/Windows/Fonts/msyh.ttc" if os.name == "nt" else (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
    )
    title, body, axis = (
        ImageFont.truetype(font_path, size, index=0 if os.name == "nt" else 2)
        for size in (36, 24, 19)
    )
    text, muted, cyan, gold = "#f1f5fc", "#b0c0d7", "#6de7db", "#f9ca76"
    x0, y0, x1, y1 = 95, 194, 949, 516
    game_title = "星铁跃迁" if game == "sr" else "原神祈愿"
    canvas.text((50, 27), game_title + " · 限定抽卡概率", font=title, fill=text)
    for index, target in enumerate(result.targets):
        canvas.text((52, 82 + index * 31), target.describe(), font=body, fill=muted)
    for level in (0, 25, 50, 75, 100):
        y = round(y1 - level * (y1 - y0) / 100)
        canvas.line((x0, y, x1, y), fill="#34435a", width=1)
        canvas.text((x0 - 10, y), f"{level}%", font=axis, fill=muted, anchor="rm")
    extent = max(result.hard, result.budget or 0)
    for pulls in sorted({round(extent * index / 5) for index in range(6)}):
        x = round(x0 + pulls / extent * (x1 - x0))
        canvas.text((x, y1 + 11), str(pulls), font=axis, fill=muted, anchor="mt")
    canvas.text((x1, y1 + 38), "投入抽数", font=axis, fill=muted, anchor="rt")
    points = [
        (x0 + pulls / extent * (x1 - x0), y1 - probability * (y1 - y0))
        for pulls, probability in enumerate(result.cumulative)
    ]
    if extent > result.hard:
        points.append((x1, y0))
    canvas.line(points, fill=cyan, width=4)
    if result.budget is not None:
        x = x0 + result.budget / extent * (x1 - x0)
        y = y1 - result.chance(result.budget) * (y1 - y0)
        canvas.line((x, y, x, y1), fill=gold, width=2)
        canvas.ellipse((x - 5, y - 5, x + 5, y + 5), fill=gold)
        canvas.text((946, 152), f"预算 {result.budget} 抽 · {percentage(result, result.budget)}",
                    font=body, fill=gold, anchor="rt")
    canvas.text((52, 556), f"期望 {result.mean:.1f} 抽  /  最迟 {result.hard} 抽", font=body, fill=text)
    percentiles = "    ".join(f"{level}% · {result.quantile(level / 100)} 抽" for level in (50, 75, 90, 95))
    canvas.text((52, 592), percentiles, font=body, fill=cyan)
    canvas.text((52, 630), MODEL_NOTE, font=axis, fill=muted)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


async def handle(incoming, reply) -> bool:
    """接收抽卡计算命令，优先按请求发数字或概率图。"""
    match = COMMAND.fullmatch(incoming.text)
    if incoming.event_type != "message" or incoming.game not in POOLS or not match:
        return False
    arguments = match["args"].strip()
    if not arguments or arguments == "帮助":
        await reply(HELP)
        return True
    if len(arguments) > 140:
        await reply("参数太长，请发送 #抽卡概率 查看用法。")
        return True
    try:
        targets, budget = parse(incoming.game, arguments)
    except ValueError as error:
        await reply(str(error))
        return True
    result = await asyncio.to_thread(calculate, targets, budget)
    if match["action"] != "期望":
        try:
            png = await asyncio.to_thread(draw, result, incoming.game)
            await reply({"type": "image", "file": "base64://" + base64.b64encode(png).decode("ascii")})
            return True
        except (ImportError, OSError, EngineError, TimeoutError):
            LOG.warning("Miao gacha probability chart unavailable; using text")
    await reply(result.summary(incoming.game))
    return True
