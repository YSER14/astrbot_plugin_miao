"""Install the pinned Genshin encyclopedia sources inside the private Miao runtime.

Example: python miao/prepare_encyclopedia.py --runtime /path/to/runtime
Existing data does not get replaced. Seed BookDex after installing and updating the bridge.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import quote
from urllib.request import Request, urlopen


SOURCES = {
    "atlas": (
        "Atlas",
        "https://gitee.com/Nwflower/atlas.git",
        "016e49357666e0823791abdf28fbb3b2efe68225",
    ),
    "bookdex": (
        "bookdex-plugin",
        "https://github.com/KexinyingLife/bookdex-plugin.git",
        "f55c196c5d1e7d00ddfe0f251d28b7572f9031bb",
    ),
    "nanoka": (
        "gi-nanoka-plugin",
        "https://gitee.com/wisped/gi-nanoka-plugin.git",
        "500ff10111139be99ca57c8404670b580590738a",
    ),
}
ATLAS_ASSETS_REF = "3cfb3a3a09a01d00dea99b8d5501c303b58e988b"
ATLAS_ASSETS = "https://raw.githubusercontent.com/Nwflower/Genshin-Atlas/" + ATLAS_ASSETS_REF


def command(arguments: list[str], *, timeout: int = 240) -> None:
    """Run an install command with a fixed argument list."""
    subprocess.run(arguments, check=True, timeout=timeout)


def pinned_source(destination: Path, url: str, pin: str, checkout: Path | None):
    """Check out the expected commit and discard Git internals from runtime."""
    clone = str(checkout.resolve()) if checkout else url
    options = ["--no-local"] if checkout else ["--depth", "1"]
    working = destination.parent / "source-checkout"
    command(["git", "-c", "core.longpaths=true", "clone", *options, clone, str(working)])
    current = subprocess.check_output(
        ["git", "-C", str(working), "rev-parse", "HEAD"], text=True
    ).strip()
    if current != pin:
        if checkout:
            raise ValueError(f"{checkout} HEAD {current} does not match {pin}")
        command(["git", "-C", str(working), "fetch", "--depth", "1", "origin", pin])
        command(["git", "-C", str(working), "checkout", "--detach", pin])
    if subprocess.check_output(
        ["git", "-C", str(working), "status", "--porcelain"], text=True
    ).strip():
        raise ValueError(f"Pin {pin} did not produce a clean tree")
    shutil.copytree(working, destination, ignore=shutil.ignore_patterns(".git"))


def replace_once(file: Path, old: str, new: str) -> None:
    """Match the precise upstream integration point before changing its platform call."""
    value = file.read_text(encoding="utf-8")
    if value.count(old) != 1:
        raise ValueError(f"Unexpected upstream fragment in {file.name}")
    file.write_text(value.replace(old, new, 1), encoding="utf-8")


def download_metadata(relative: str, target: Path) -> None:
    """Store the resource pack index from its pinned public source."""
    url = f"{ATLAS_ASSETS}/{quote(relative)}"
    request = Request(url, headers={"User-Agent": "Xiaoye-Genshin-Encyclopedia"})
    with urlopen(request, timeout=25) as response:
        payload = response.read(1024 * 1024 + 1)
    if not payload or len(payload) > 1024 * 1024:
        raise ValueError("Unexpected Atlas metadata size")
    if target.suffix == ".json":
        json.loads(payload)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)


def setup_atlas(vendor: Path, settings: dict) -> dict:
    """Keep Atlas matching, index navigation and original enemy formulas."""
    resources = vendor / "Genshin-Atlas"
    for relative in (
        "LICENSE", "path.json", "index/enemy.yaml", "index/weapon.yaml",
        "index/artifact.yaml", "index/card.yaml", "index/food.yaml",
    ):
        download_metadata(relative, resources / relative)
    source = vendor / "apps/atlas.js"
    replace_once(
        source,
        "import gsCfg from '../../genshin/model/gsCfg.js'",
        "import { atlasAsset } from '../../../bridge/genshin-encyclopedia.mjs'\n"
        "const gsCfg = { getRole: () => false }",
    )
    replace_once(
        source,
        "import puppeteer from '../../../lib/puppeteer/puppeteer.js'",
        "import { atlasIndexImage } from '../../../bridge/genshin-encyclopedia.mjs'\n"
        "const puppeteer = { screenshot: atlasIndexImage }",
    )
    replace_once(
        source,
        "if (fs.existsSync(path)) {\n              // 回复图片\n"
        "              this.reply(global.segment.image('file://' + path))",
        "let cachedImage = await atlasAsset(path)\n"
        "            if (cachedImage) {\n"
        "              await this.reply(global.segment.image(cachedImage))",
    )
    replace_once(
        vendor / "model/reply.js",
        'import Common from "../../../lib/common/common.js";',
        'import { atlasForward } from "../../../bridge/genshin-encyclopedia.mjs";',
    )
    replace_once(
        vendor / "model/reply.js",
        "Common.makeForwardMsg(this.e, MsgArray, '请点击查看内容')",
        "atlasForward(this.e, MsgArray, '请点击查看内容')",
    )
    return {"assets": ATLAS_ASSETS_REF}


def setup_bookdex(vendor: Path, settings: dict) -> dict:
    """Use upstream BookDex with the existing Chromium and its document parser."""
    dependencies = vendor.parent / "bookdex-dependencies"
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise RuntimeError("npm is required to install the original BookDex dependency")
    command([
        npm, "install", "--prefix", str(dependencies), "--ignore-scripts",
        "--no-audit", "--no-fund", "--save-exact", "mammoth@1.13.0",
    ])
    shutil.move(dependencies / "node_modules", vendor / "node_modules")
    adapter = vendor / "node_modules/puppeteer"
    adapter.mkdir()
    (adapter / "package.json").write_text(
        '{"type":"module","exports":"./index.js"}', encoding="utf-8"
    )
    (adapter / "index.js").write_text(
        """import fs from 'node:fs';
import puppeteer from 'puppeteer-core';
const settings = () => JSON.parse(fs.readFileSync('runtime-settings.json', 'utf8'));
export default { launch(options) {
  const config = settings();
  return puppeteer.launch({
    ...options, headless: true, executablePath: config.browser_executable,
    args: [...new Set([...(options.args || []), '--disable-dev-shm-usage'])],
  });
} };
""",
        encoding="utf-8",
    )
    return {"mammoth": "1.13.0"}


def setup_nanoka(vendor: Path, settings: dict) -> dict:
    """Install the original Selenium screenshots and expose its catalog functions."""
    command([
        sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
        "--target", str(vendor / "pydeps"), "selenium==4.53.0",
    ])
    bin_dir = vendor / "bin"
    config = {
        "chrome": {"path": settings.get("browser_executable", "")},
        "screenshot": {"language": "zh", "device_scale_factor": 1},
        "python": {"path": sys.executable},
    }
    (bin_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
    with (vendor / "apps/nanoka-cc-updater.js").open("a", encoding="utf-8") as file:
        file.write("\nexport { CATEGORIES, fetchLatestVersion, fetchJson, getCategoryApiUrl };\n")
    with (vendor / "apps/nanoka-query.js").open("a", encoding="utf-8") as file:
        file.write("\nexport { _fuzzyMatch };\n")
    replace_once(
        vendor / "apps/nanoka-query.js", "fileParts.push(segment.file(img))",
        "fileParts.push(segment.image(img))",
    )
    return {"selenium": "4.53.0"}


def install(runtime: Path, name: str, source: Path | None) -> None:
    """Install one source transactionally without touching existing user data."""
    folder, url, pin = SOURCES[name]
    plugins = runtime / "plugins"
    plugins.mkdir(parents=True, exist_ok=True)
    destination = plugins / folder
    receipt_name = ".xiaoye-encyclopedia.json"
    receipt = destination / receipt_name
    if receipt.is_file() and json.loads(receipt.read_text(encoding="utf-8")).get("commit") == pin:
        print(f"{name}: {pin} already available", flush=True)
        return
    if destination.exists():
        raise FileExistsError(f"{destination} is already in use")
    settings = json.loads((runtime / "runtime-settings.json").read_text(encoding="utf-8-sig"))
    setup = {"atlas": setup_atlas, "bookdex": setup_bookdex, "nanoka": setup_nanoka}[name]
    with tempfile.TemporaryDirectory(prefix=".encyclopedia-", dir=plugins) as staging:
        vendor = Path(staging) / folder
        pinned_source(vendor, url, pin, source)
        details = setup(vendor, settings)
        (vendor / receipt_name).write_text(
            json.dumps({"source": url, "commit": pin, **details}, indent=2) + "\n",
            encoding="utf-8",
        )
        vendor.rename(destination)
    print(f"{name}: {pin} prepared", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--only", nargs="+", choices=SOURCES, default=list(SOURCES))
    for name in SOURCES:
        parser.add_argument(f"--{name}-source", type=Path)
    args = parser.parse_args()
    for name in args.only:
        install(args.runtime.resolve(), name, getattr(args, f"{name}_source"))


if __name__ == "__main__":
    main()
