"""Install original Yunzai-genshin layouts and assets in a private Miao runtime.

Get the tar.gz for SOURCE_COMMIT from GitHub, then run:
    python miao/prepare_yunzai.py --archive <tar.gz> --dest <miao-runtime>
Only the reviewed templates and their image/font dependencies are copied.
"""

from __future__ import annotations

import argparse
import json
import shutil
import tarfile
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory


SOURCE_COMMIT = "0290a17cd42c52671e3130fe4a0a5aa38a64faa4"
SOURCE_ARCHIVE = f"https://codeload.github.com/TimeRainStarSky/Yunzai-genshin/tar.gz/{SOURCE_COMMIT}"

TEMPLATES = (
    "html/player/daily-note-gs",
    "html/player/daily-note-sr",
    "ZZZero/html/dailyNote/note",
    "html/calculator/calculator-sr",
    "html/avatar/weapon",
    "html/gacha/gacha-trial",
    "html/player/role-explore",
    "ZZZero/html/buddy/buddy",
)
FILES = {
    "README.md",
    *(f"resources/{template}.{extension}" for template in TEMPLATES for extension in ("html", "css")),
    "resources/html/layout/default.html",
    "resources/html/layout/genshin.html",
    "resources/html/calculator/skillbg.png",
    "resources/font/HYWenHei-55W.ttf",
    "resources/font/tttgbnumber.ttf",
    "resources/img/deck/七圣召唤.png",
    "resources/ZZZero/img/other/A.png",
    "resources/ZZZero/img/other/S.png",
    "resources/ZZZero/img/other/fill.png",
}
DIRECTORIES = (
    "resources/img/gacha/items/",
    "resources/img/other/",
    "resources/StarRail/img/note/",
    "resources/ZZZero/img/dailyNote/",
    "resources/ZZZero/img/buddy/",
)


def install(archive: Path, runtime: Path) -> Path:
    """Stage the selected files before publishing the complete resource directory."""
    plugins = runtime / "plugins"
    if not (plugins / "miao-plugin" / "resources").is_dir():
        raise ValueError("Prepare the Miao runtime before installing Yunzai-genshin assets")
    target = plugins / "yunzai-genshin"
    with TemporaryDirectory(prefix=".yunzai-", dir=plugins) as temporary:
        stage = Path(temporary) / target.name
        copied = set()
        with tarfile.open(archive) as source:
            for member in source:
                name = PurePosixPath(member.name)
                if not member.isfile() or name.parts[0] != f"Yunzai-genshin-{SOURCE_COMMIT}":
                    continue
                relative = PurePosixPath(*name.parts[1:])
                key = relative.as_posix()
                if ".." in relative.parts or key in copied:
                    raise ValueError("Unexpected Yunzai archive path")
                if key not in FILES and not key.startswith(DIRECTORIES):
                    continue
                file = stage.joinpath(*relative.parts)
                file.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(member) as source_file, file.open("wb") as output:
                    shutil.copyfileobj(source_file, output)
                copied.add(key)
        if FILES - copied or any(not any(key.startswith(prefix) for key in copied) for prefix in DIRECTORIES):
            raise ValueError(f"Incomplete Yunzai-genshin archive: {sorted(FILES - copied)}")
        (stage / "source.json").write_text(json.dumps({"url": SOURCE_ARCHIVE, "files": sorted(copied)}), encoding="utf-8")
        if target.exists():
            if any(not (target / key).is_file() or (stage / key).read_bytes() != (target / key).read_bytes() for key in copied):
                raise ValueError("Existing Yunzai-genshin resource directory differs from this archive")
            return target
        stage.rename(target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--dest", required=True, type=Path)
    args = parser.parse_args()
    print(install(args.archive, args.dest))
