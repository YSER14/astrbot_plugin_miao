"""Fetch official Genshin character art into the plugin's character-art overlay.

Why: `#角色名` renders a character card, and miao only reads the picture from
`resources/character-img/<角色名>/` (or the optional `miao-res-plus` pack). The
locked upstream commit ships art for 84 of its own 127 characters and the
community pack is older than the Natlan / Nod-Krai cast, so a newer character
answers `<名字>暂无角色图片`. Pictures fetched here land in

    character-art/<角色名>/01.webp（本仓库根）

and `miao/prepare.py`'s `copy_character_art()` copies them into the runtime when
it is rebuilt.

本文件是 qq-robot-hub 根目录同名脚本的插件仓库适配版：落点改为本仓库的
character-art/，保存路径推断相应改小；hub 侧脚本仍按部署路径落盘。

Usage:

    python scripts/fetch_character_art.py 玛薇卡 茜特菈莉
    python scripts/fetch_character_art.py --dry-run 伊涅芙

Images come from the public bilibili Genshin wiki (`Special:FilePath`), which
mirrors the official 立绘. Transparent gacha splashes are composited onto a
gradient built from the picture's own average colour, because the card template
paints text over the background; opaque art is used as-is. Nothing is fetched
for names the wiki does not know — the script reports them and exits non-zero.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

WIKI = "https://wiki.biligame.com/ys/api.php"
RAW = "https://wiki.biligame.com/ys/Special:FilePath/"
PLUGIN = Path(__file__).resolve().parents[1] / "character-art"
# 抽卡立绘是透明底、没有印刷体标题，卡面最干净；其余按优先级往下退。
PREFERRED = ("抽卡立绘", "立绘", "无背景-角色")
MAX_WIDTH = 1600
WEBP_QUALITY = 88


def open_with_retry(url: str, timeout: int) -> bytes:
    """Read a URL, retrying the wiki's transient blocks (it answers 567 on bursts).

    Args:
        url: Absolute URL to read.
        timeout: Per-attempt timeout in seconds.

    Returns:
        The response body.

    Raises:
        Exception: The last error after three attempts.
    """
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                return response.read()
        except Exception as error:          # 567 是 wiki 的限流页，等一下再来
            last = error
            time.sleep(3 * (attempt + 1))
    raise last


def wiki_images(name: str) -> list[str]:
    """List the file names used by one character's wiki page.

    Args:
        name: Character name as it appears in miao's meta.

    Returns:
        File names on that page, or an empty list when the page does not exist.
    """
    query = urllib.parse.urlencode(
        {"action": "parse", "page": name, "prop": "images", "format": "json"}
    )
    payload = json.loads(open_with_retry(f"{WIKI}?{query}", 30).decode("utf-8"))
    return payload.get("parse", {}).get("images", [])


def pick(name: str, files: list[str]) -> str | None:
    """Choose the most card-friendly picture for one character.

    Args:
        name: Character name.
        files: File names reported by the wiki page.

    Returns:
        The chosen file name, or None when nothing suitable is on the page.
    """
    for keyword in PREFERRED:
        wanted = [f for f in files if f.startswith(name) and keyword in f
                  and f.lower().endswith((".png", ".jpg"))]
        if wanted:
            # `<名字>立绘2` 之类是同一角色的第二张，取文件名最短的那张（通常是主图）。
            return sorted(wanted, key=len)[0]
    return None


def fetch(file_name: str) -> Image.Image:
    """Download one wiki file and decode it.

    Args:
        file_name: File name on the wiki.

    Returns:
        The decoded image.
    """
    url = RAW + urllib.parse.quote(file_name)
    return Image.open(io.BytesIO(open_with_retry(url, 60)))


def average_colour(image: Image.Image) -> tuple[int, int, int]:
    """Average colour of the visibly opaque pixels.

    Args:
        image: Source image, any mode.

    Returns:
        An ``(r, g, b)`` triple.
    """
    rgba = image.convert("RGBA")
    small = rgba.resize((32, 32))
    pixels = small.load()
    total = [0, 0, 0]
    count = 0
    for y in range(small.height):
        for x in range(small.width):
            r, g, b, a = pixels[x, y]
            if a < 128:                 # 透明像素不算进平均色，否则背景被拉黑
                continue
            total[0] += r
            total[1] += g
            total[2] += b
            count += 1
    if not count:
        return (40, 36, 64)
    return tuple(channel // count for channel in total)


def backplate(size: tuple[int, int], colour: tuple[int, int, int]) -> Image.Image:
    """Build the gradient behind a transparent character.

    Args:
        size: Canvas size.
        colour: Average colour of the character, used as the gradient hue.

    Returns:
        An opaque RGB image of ``size``.
    """
    width, height = size
    dark = tuple(int(c * 0.22) for c in colour)     # 上沿压暗，标题字才看得清
    light = tuple(min(255, int(c * 0.62)) for c in colour)
    canvas = Image.new("RGB", size)
    draw = ImageDraw.Draw(canvas)
    for y in range(height):
        t = y / max(1, height - 1)
        draw.line([(0, y), (width, y)],
                  fill=tuple(int(dark[i] + (light[i] - dark[i]) * t) for i in range(3)))
    glow = Image.new("L", size, 0)
    ImageDraw.Draw(glow).ellipse(
        [width * 0.2, height * 0.02, width * 0.8, height * 0.96], fill=80
    )
    glow = glow.filter(ImageFilter.GaussianBlur(max(size) // 12))
    canvas = Image.composite(Image.new("RGB", size, light), canvas, glow)
    return canvas


def compose(image: Image.Image) -> Image.Image:
    """Turn downloaded art into a card background.

    Args:
        image: Downloaded picture.

    Returns:
        An RGB image ready to be saved as webp.
    """
    if image.mode in ("RGBA", "LA", "P") and (
        image.mode != "P" or "transparency" in image.info
    ):
        rgba = image.convert("RGBA")
        canvas = backplate(rgba.size, average_colour(rgba)).convert("RGBA")
        canvas.alpha_composite(rgba)     # 透明立绘垫在渐变上，卡面才有底色
        image = canvas
    return image.convert("RGB")


def save(image: Image.Image, name: str) -> str:
    """Scale and write ``character-art/<名字>/01.webp``.

    Args:
        image: Card-ready image.
        name: Character name (directory name).

    Returns:
        The written path, relative to the repository root.
    """
    width, height = image.size
    if width > MAX_WIDTH:
        image = image.resize((MAX_WIDTH, round(height * MAX_WIDTH / width)), Image.LANCZOS)
    target = PLUGIN / name / "01.webp"
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target, "WEBP", quality=WEBP_QUALITY, method=6)
    return str(target.relative_to(PLUGIN.parents[0]))


def main() -> int:
    """Fetch the requested names and report what was skipped.

    Returns:
        0 when every requested name produced a picture, 1 otherwise.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="+")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    skipped = []
    for name in args.names:
        try:
            files = wiki_images(name)
            chosen = pick(name, files)
            if not chosen:
                skipped.append(f"{name}: 页面没有可用立绘（{len(files)} 个文件）")
                continue
            if args.dry_run:
                print(f"{name}: 将使用 {chosen}")
                continue
            image = compose(fetch(chosen))
            print(f"{name}: {chosen} -> {save(image, name)} {image.size}")
        except Exception as error:          # 单个角色失败不该带走整批
            skipped.append(f"{name}: {type(error).__name__} {error}")
            if "567" in str(error):         # 撞到限流就退一会儿，别让后面全废
                time.sleep(15)
        time.sleep(1.2)                     # 不压 wiki：实测 0.3s 会撞 567
    for line in skipped:
        print(f"跳过 {line}", file=sys.stderr)
    return 1 if skipped else 0


if __name__ == "__main__":
    raise SystemExit(main())
