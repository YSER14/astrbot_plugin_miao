"""安装固定原版小游戏和媒体资料到本插件私有运行目录。

使用 python miao/prepare_genshin_media.py --sources .tmp/genshin-media-upstream
--runtime <预备运行目录>。目录内应有 artifacts、guess、voices、cos 四份固定检出，
guess 也可使用 GitHub 对应提交的 guess.zip。生成物供已有 Node worker 加载。
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from zipfile import ZipFile


SOURCES = {
    "artifacts": ("https://gitee.com/xiaoye12123/xiaoye-plugin", "073fcf6df1be1f71a79c6b55c57d89d6e75e7c00"),
    "guess": ("https://github.com/Small-JiaJia/guess-plugin", "48d127b579e263bbede34164e2eda7caf078eda4"),
    "voices": ("https://gitee.com/this_e/xhh", "f898ce6d08ee7a09bede98ef6e9f493d770560d0"),
    "cos": ("https://gitee.com/xianxincoder/xianxin-plugin", "f80aa6d5d61f5cf6a35b9ddd4b3aba532279f501"),
}
BOOKDEX_VOICE_FILES = {
    "parse-entities.js": "54e7aecaec41fdadb79167e84505699ba17ca873e8eb3cb9f756ec0162362fec",
    "text-volumes.js": "a0c724ee77462b11d24458e1ea986705240217948e88241b841149dccc6e3abe",
}


def source_dir(sources: Path, name: str, staging: Path) -> Path:
    """Verify the clean checkout's pin, or extract the pinned guess archive."""
    source = sources / name
    commit = SOURCES[name][1]
    if name == "guess" and not source.is_dir() and (sources / "guess-src").is_dir():
        return verify_sparse_guess(sources, commit)
    if name == "guess" and not source.is_dir():
        package = sources / "guess.zip"
        prefix = f"guess-plugin-{commit}/"
        source = staging / name
        with ZipFile(package) as archive:
            for item in archive.infolist():
                if item.is_dir() or not item.filename.startswith(prefix):
                    continue
                rel = Path(item.filename.removeprefix(prefix))
                if rel.is_absolute() or ".." in rel.parts or rel.drive:
                    raise ValueError(f"Unexpected guess archive path {rel}")
                target = source / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(item))
        if not (source / "apps/core.js").is_file():
            raise ValueError("guess.zip does not contain the pinned checkout")
        return source
    head = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    dirty = subprocess.check_output(["git", "-C", str(source), "status", "--porcelain"], text=True)
    if head != commit or dirty:
        raise ValueError(f"{name} must be a clean checkout of {commit}")
    return source


def verify_sparse_guess(sources: Path, commit: str) -> Path:
    """Accept a sparse original asset pack, verifying every file's Git blob ID."""
    source = sources / "guess-src"
    tree = json.loads((sources / "guess-tree.json").read_text(encoding="utf-8"))
    if tree["sha"] != commit or tree.get("truncated"):
        raise ValueError("guess-tree.json does not describe the pinned revision")
    entries = {item["path"]: item["sha"] for item in tree["tree"] if item["type"] == "blob"}
    for file in source.rglob("*"):
        if file.is_file():
            content = file.read_bytes()
            prefix = f"blob {len(content)}\0".encode()
            digest = hashlib.sha1(prefix + content, usedforsecurity=False).hexdigest()
            if digest != entries.get(file.relative_to(source).as_posix()):
                raise ValueError(f"guess source file has unexpected content: {file.name}")
    return source


def copy_parts(source: Path, target: Path, files: tuple[str, ...]) -> None:
    """Keep original source and licensing beside the deployable resources."""
    target.mkdir(parents=True, exist_ok=True)
    for name in ("README.md", "LICENSE"):
        if (source / name).is_file():
            shutil.copyfile(source / name, target / name)
    for name in files:
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        if (source / name).is_dir():
            shutil.copytree(source / name, destination)
        else:
            shutil.copyfile(source / name, destination)


def transform(file: Path, replacements: dict[str, str]) -> None:
    """Fail before deployment if a pinned compatibility anchor has changed."""
    text = file.read_text(encoding="utf-8")
    for old, new in replacements.items():
        if old not in text:
            raise ValueError(f"Missing compatibility anchor in {file.name}: {old[:80]}")
        text = text.replace(old, new)
    file.write_text(text, encoding="utf-8", newline="\n")


def prepare_artifacts(source: Path, target: Path) -> None:
    """Keep original rolls, upgrades, saved album, odds settings and artwork."""
    copy_parts(source, target, (
        "apps/syw.js", "apps/save.js", "apps/set.js", "model", "def/config.yaml",
        "resources/data", "resources/img", "resources/font", "resources/html/syw", "resources/html/set",
    ))
    (target / "config").mkdir()
    (target / "resources/userData").mkdir()
    for app in ("syw", "save", "set"):
        transform(target / f"apps/{app}.js", {
            "../../../lib/plugins/plugin.js": "../../../bridge/genshin-media-compat.mjs",
            "../../../lib/puppeteer/puppeteer.js": "../../../bridge/genshin-media-render.mjs",
        })
    transform(target / "model/init.js", {"await init()": "// 已由安装脚本准备用户配置。"})
    transform(target / "model/readConfig.js", {
        "import chokidar from 'chokidar'": "import { validateOdds } from '../../../bridge/genshin-media-compat.mjs'",
        "if (this.config[key]) return this.config[key]": "// 用户配置可在私有运行目录修改，每次读取当前文件。",
        "this.watch(file, name, type)": "// AstrBot 复用一个 worker，无需每个原版插件开监听。",
        "fs.writeFileSync(file, YAML.stringify(data), 'utf8')": (
            "validateOdds(data);\n"
            "      fs.writeFileSync(file + '.tmp', YAML.stringify(data), 'utf8');\n"
            "      fs.renameSync(file + '.tmp', file)"
        ),
        "const watcher = chokidar.watch(file)": "return; // 兼容层不创建文件监听。\n    const watcher = null",
        "return false\n    }\n    return true": "throw error\n    }\n    return true",
    })
    transform(target / "apps/syw.js", {
        "if (!ArtifactsDomain) {": "if (!ArtifactsDomain) {\n                    await e.reply('没有找到该圣遗物副本，请用 #查看副本别名。');",
        "if (num > 20) {": "if (num < 1) num = 1;\n            if (num > 20) {",
    })
    transform(target / "apps/save.js", {
        "if (targetId == id)": "if (String(textToNumber(targetId)) === id)",
        "let targetId = e.msg.replace": "let deleted = false;\n        let targetId = e.msg.replace",
        "e.reply('删除成功~', true)": "deleted = true;\n                    e.reply('删除成功~', true)",
        "e.reply(`删除失败\\n${err}`, true)": "e.reply('没有找到要删除的圣遗物。', true)",
        "        return true\n\n    }\n}": "        if (!deleted) await e.reply('没有找到要删除的圣遗物。', true);\n        return true\n    }\n}",
    })
    transform(target / "model/syw.js", {
        "await this.getRandomItem(viceList, [10, 10, 10, 10, 10, 10, 10, 10, 10, 10])": (
            "await this.getRandomItem(data.viceList, [10, 10, 10, 10, 10, 10, 10, 10, 10, 10])"
        ),
        "i * 1, { EX: exTime }": "String(i), { EX: exTime }",
        "Number(data) + i, { EX: exTime }": "String(Number(data) + i), { EX: exTime }",
    })
    transform(target / "apps/set.js", {
        "e.msg.includes(sywData.viceList[i])": "e.msg.includes(sywData.viceList[i].option)",
    })
    shutil.copyfile(target / "def/config.yaml", target / "config/config.yaml")


def prepare_guess(source: Path, target: Path) -> None:
    """Load the original game, keeping dependencies fixed and removing its npm cron."""
    copy_parts(source, target, ("apps", "data", "resources", "package.json"))
    transform(target / "apps/guess.js", {
        "../../../lib/plugins/plugin.js": "../../../../bridge/genshin-media-compat.mjs",
    })
    transform(target / "apps/core.js", {
        """const jsonPath = path.join(GENSHIN_CHARACTER_DIR, name, 'data.json')
    if (!fs.existsSync(jsonPath)) return null""": """const files = [
        path.join(GENSHIN_CHARACTER_DIR, name, 'data.json'),
        path.resolve('plugins/miao-plugin/resources/meta-gs/character', name, 'data.json')
    ]
    const jsonPath = files.find(file => fs.existsSync(file))
    if (!jsonPath) return null""",
    })
    transform(target / "apps/image.js", {
        "export function checkImageExists(mode, name) {": (
            "export function checkImageExists(mode, name) {\n    if (!readDataJson(name)) return false"
        ),
        "export function hasBirthdayImages(name) {": (
            "export function hasBirthdayImages(name) {\n    if (!readDataJson(name)) return false"
        ),
        """const num = Math.floor(Math.random() * 6) + 1
        const p = path.join(GENSHIN_CHARACTER_DIR, name, 'icons', `cons-${num}.webp`)
        return fs.existsSync(p) ? p : null""": """const icons = Array.from({ length: 6 }, (_, i) =>
            path.join(GENSHIN_CHARACTER_DIR, name, 'icons', `cons-${i + 1}.webp`)).filter(file => fs.existsSync(file))
        return icons.length ? randomItem(icons) : null""",
    })
    transform(target / "apps/shadow.js", {
        "loadedNames.filter(name => checkShadowImageExists(name))": (
            "loadedNames.filter(name => checkShadowImageExists(name) && getExtraData(name))"
        ),
    })
    language = target / "apps/language.js"
    text = language.read_text(encoding="utf-8")
    start, end = text.index("let updateTaskStarted"), text.index("startWeeklyUpdateTask()\n")
    text = text[:start] + "// 依赖随固定部署更新。\n" + text[end + len("startWeeklyUpdateTask()\n"):]
    text = text.replace("import { exec } from 'child_process'\n", "")
    text = text.replace("import cron from 'node-cron'\n", "")
    language.write_text(text, encoding="utf-8", newline="\n")
    manifest = target / "package.json"
    manifest.write_text(json.dumps({
        "name": "guess-plugin",
        "private": True,
        "type": "module",
        "dependencies": {"d3-delaunay": "6.0.4", "sharp": "0.33.5", "genshin-db": "5.2.15"},
    }, indent=2) + "\n", encoding="utf-8")


def prepare_official_voices(source: Path, target: Path) -> None:
    """Extract BookDex's original official wiki voice and HTML adapters."""
    directory = source / "lib/bookdex/core"
    texts = {}
    for name, digest in BOOKDEX_VOICE_FILES.items():
        content = (directory / name).read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError(f"Wrong pinned BookDex source: {name}")
        texts[name] = content.decode("utf-8")
    target.mkdir()
    originals = target / "original"
    copy_parts(source, originals, tuple(f"lib/bookdex/core/{name}" for name in BOOKDEX_VOICE_FILES))
    voices = texts["parse-entities.js"].split("function parseRoleVoices", 1)[1].split("function pickDefaultVoiceTab", 1)[0]
    html = texts["text-volumes.js"].split("function htmlToText", 1)[1].split("function escapeHtml", 1)[0]
    (target / "parse.mjs").write_text(
        "// Original BookDex role_voice and HTML conversion. Source kept in original/.\n"
        f"function htmlToText{html}\nexport function parseRoleVoices{voices}",
        encoding="utf-8", newline="\n",
    )


def prepare_media(sources: dict[str, Path], target: Path, bookdex: Path) -> None:
    """Load upstream public feed and voice catalog with bounded fetch."""
    voices = target / "voices"
    copy_parts(sources["voices"], voices, (
        "system/yyjson.js", "system/default/gs_en_id.yaml", "system/default/gs_js_names.yaml",
    ))
    transform(voices / "system/yyjson.js", {
        "import fetch from 'node-fetch';": "import { voiceFetch as fetch } from '../../../../bridge/genshin-media-compat.mjs';",
        "import { yaml } from '#xhh'": "import { voiceYaml as yaml } from '../../../../bridge/genshin-media-compat.mjs';",
        "/<td>VoiceOver<\\/td>(.*?)<h2>Stories<\\/h2>/)[1]": "/<td>VoiceOver<\\/td>(.*?)<h2>Stories<\\/h2>/s)?.[1];\n        if (!arr) return false",
    })
    cosplay = target / "cos"
    copy_parts(sources["cos"], cosplay, ("model/mys.js",))
    transform(cosplay / "model/mys.js", {
        'import base from "./base.js";': "class base {}",
        'import { segment } from "oicq";': "const { segment } = globalThis;",
        'import fetch from "node-fetch";': "import { cosFetch as fetch } from '../../../../bridge/genshin-media-compat.mjs';",
        'import puppeteer from "../../../lib/puppeteer/puppeteer.js";': "const puppeteer = undefined;",
        'import common from "../../../lib/common/common.js";': "const common = undefined;",
        "cover: item.cover.url,": "cover: item.cover?.url,",
    })
    prepare_guess(sources["guess"], target / "guess")
    prepare_official_voices(bookdex, target / "official-voices")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", required=True, type=Path)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--bookdex", required=True, type=Path, help="Pinned bookdex fork checkout")
    args = parser.parse_args()
    plugins = args.runtime.resolve() / "plugins"
    plugins.mkdir(parents=True, exist_ok=True)
    destinations = ("xiaoye-plugin", "genshin-media")
    for name in destinations:
        if (plugins / name).exists():
            raise FileExistsError(f"Prepare media in staging so live state remains intact: {plugins / name}")
    with tempfile.TemporaryDirectory(prefix=".genshin-media-", dir=plugins) as folder:
        staging = Path(folder)
        sources = {name: source_dir(args.sources.resolve(), name, staging) for name in SOURCES}
        prepare_artifacts(sources["artifacts"], staging / "xiaoye-plugin")
        prepare_media(sources, staging / "genshin-media", args.bookdex.resolve())
        (staging / "genshin-media/sources.json").write_text(
            json.dumps(SOURCES, indent=2) + "\n", encoding="utf-8",
        )
        installed = []
        try:
            for name in destinations:
                for attempt in range(5):
                    try:
                        (staging / name).rename(plugins / name)
                        break
                    except PermissionError:
                        if attempt == 4:
                            raise
                        # Windows can briefly keep copied originals open during scanning.
                        time.sleep(0.2 * (attempt + 1))
                installed.append(name)
        except OSError:
            for name in installed:
                (plugins / name).rename(staging / name)
            raise


if __name__ == "__main__":
    main()
