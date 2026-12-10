"""Prepare an owned runtime from a verified, isolated upstream Git checkout.

Example:
    python prepare.py --source <miao-checkout> --dest <isolated-runtime>

This never executes Yunzai, migrates old player files, or installs dependencies.
Install the runtime's locked npm dependencies separately after preparation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

SOURCE_COMMIT = "7d550cf762be7e9c42af803c6da5109e5e43d37c"
SOURCE_REPO = "https://github.com/yoimiya-kokomi/miao-plugin"
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
# 三个「旅行者」形态各自有一份明细 data.json，索引里它们的 eta 是同一个值。
TRAVELER_FORMS = ("旅行者", "空", "荧")
# 插件自带的角色立绘目录（`#角色名` 卡片用）。上游那份只带老角色，增量包又更老，
# 新角色只能由我们自己补，补完还要在每次重建运行目录时搬回去。
CHARACTER_ART = "character-art"
ART_SUFFIXES = frozenset({".webp", ".png", ".jpg", ".jpeg"})


def add_release_time(destination: Path, receipt: dict):
    """Copy the index release time into the three traveler datasheets.

    上游 ``Character.isRelease`` 只认 ``meta.eta``：有 eta 才按上线时间算，没有就退到
    ``Cfg.notReleasedData``，而那个值是写死的 false。旅行者/空/荧 的明细
    ``resources/meta-gs/character/<名字>/data.json`` 整份盖掉索引条目却漏了 eta，于是
    isRelease 恒为 false；``apps/profile/ProfileDetail.js`` 拿到 false 直接回
    「角色尚未实装」并 return，连米游社展柜都不查。2026-11-16 线上「主角面板」正是走到
    这里（主角是旅行者的别名）。

    索引 ``character/data.json`` 里这三条的 eta 都在（1600135200000，2020-09-15），
    所以只把这一个字段插进明细，其余字节保持原样，也不碰别的角色。

    Args:
        destination: The prepared runtime directory.
        receipt: Preparation receipt; the applied corrections are appended here.

    Raises:
        ValueError: If the index no longer carries a release time for these
            forms, or a datasheet no longer matches the expected layout.
    """
    resources = destination / "plugins" / "miao-plugin" / "resources" / "meta-gs" / "character"
    index = json.loads((resources / "data.json").read_text(encoding="utf-8"))
    released = {}
    for key, entry in index.items():
        released[entry.get("name")] = (key, entry.get("eta"))
    for name in TRAVELER_FORMS:
        key, eta = released.get(name, (None, None))
        if not key or not eta:
            raise ValueError(f"Meta index no longer records the release time of {name}")
        target = resources / name / "data.json"
        text = target.read_text(encoding="utf-8")
        before = f'  "id": {key},\n  "name": "{name}",'
        after = f'  "id": {key},\n  "eta": {eta},\n  "name": "{name}",'
        if before not in text:
            if '"eta"' not in text:
                raise ValueError(f"Traveler datasheet layout drifted: {name}/data.json")
        else:
            if text.count(before) != 1:
                raise ValueError(f"Ambiguous traveler datasheet: {name}/data.json")
            target.write_text(text.replace(before, after), encoding="utf-8")
        label = f"resources/meta-gs/character/{name}/data.json: traveler release time"
        if label not in receipt["adaptations"]:
            receipt["adaptations"].append(label)


def copy_character_art(destination: Path, receipt: dict, *, plugin_root: Path = PLUGIN_ROOT) -> list[str]:
    """Copy this plugin's own character art into the runtime's miao resources.

    Why this exists: ``#角色名`` is a character card, and ``CharImg.getCardImg``
    only looks inside ``resources/character-img/<name>`` (plus the optional
    ``miao-res-plus`` pack). The locked upstream commit carries art for 84 of its
    own 127 characters and the community supplement predates the Natlan/Nod-Krai
    cast, so a newer character falls through to
    ``<name>暂无角色图片`` and answers nothing else (measured 2026-11-19 with
    丝柯克). Art upstream does not ship lives in ``character-art/<name>/`` inside
    this plugin and is copied here, so a rebuilt runtime behaves like the
    deployed one instead of silently losing the pictures.

    Args:
        destination: The prepared runtime directory.
        receipt: Preparation receipt; copied paths are appended here.
        plugin_root: Plugin directory holding ``character-art/``.

    Returns:
        The copied paths, relative to the miao-plugin directory.
    """
    source_root = plugin_root / CHARACTER_ART
    if not source_root.is_dir():
        return []
    target_root = destination / "plugins" / "miao-plugin" / "resources" / "character-img"
    copied = []
    for character in sorted(entry for entry in source_root.iterdir() if entry.is_dir()):
        name = character.name                      # 目录名就是角色名，与 meta 里的名字一致
        if name.startswith("."):                   # .git / .cache 这类不是角色
            continue
        for image in sorted(character.iterdir()):
            if not image.is_file() or image.suffix.lower() not in ART_SUFFIXES:
                continue                           # 说明文档之类的非图片文件不搬
            target = target_root / name / image.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(image, target)         # 覆盖同名文件：运行目录是我们自己的
            copied.append(f"resources/character-img/{name}/{image.name}")
    if copied:
        receipt["character_art"] = copied
    return copied


def prepare(source: Path, destination: Path, *, expected_commit: str | None = None) -> dict:
    """Copy tracked files and apply exact, recorded compatibility adaptations.

    Args:
        source: A clean checkout at the locked Miao commit.
        destination: A new directory or an owned runtime of the same commit.

    Returns:
        A preparation receipt with the source commit and available file counts.

    Raises:
        ValueError: If ownership, source state, or an exact patch check fails.
    """
    source, destination = source.resolve(), destination.resolve()
    if (
        source == destination
        or source in destination.parents
        or destination in source.parents
    ):
        raise ValueError("Source and runtime must be separate directories")
    commit = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
    ).strip()
    expected = expected_commit or SOURCE_COMMIT  # Only the fixed-source updater supplies a fetched immutable commit.
    if commit != expected or not re.fullmatch(r"[0-9a-f]{40}", expected):
        raise ValueError("Unexpected upstream commit")
    status = subprocess.check_output(
        ["git", "-C", str(source), "status", "--porcelain", "--untracked-files=no"],
        text=True,
    )
    if status.strip():
        raise ValueError("Upstream checkout has tracked changes")
    marker = destination / "runtime-receipt.json"
    if destination.exists() and any(destination.iterdir()):
        if not marker.is_file():
            raise ValueError("Refusing to overwrite an unowned runtime directory")
        saved = json.loads(marker.read_text(encoding="utf-8"))
        if (
            saved.get("owner") != "astrbot_plugin_miao"
            or saved.get("source_commit") != expected
        ):
            raise ValueError("A different runtime needs a separate staging directory")
        receipt = saved
        if not saved.get("assets_complete"):
            paths = (
                subprocess.check_output(
                    [
                        "git",
                        "-C",
                        str(source),
                        "ls-tree",
                        "-r",
                        "--name-only",
                        "-z",
                        "HEAD",
                    ]
                )
                .decode()
                .rstrip("\0")
                .split("\0")
            )
            missing = 0
            for relative in paths:
                origin = source / relative
                target = destination / "plugins" / "miao-plugin" / relative
                if target.exists():
                    continue
                if not origin.is_file():
                    missing += 1
                    continue
                if origin.is_symlink() or not origin.resolve().is_relative_to(source):
                    raise ValueError("Upstream file escapes its checkout")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(origin, target)
                saved["original_sha256"][relative] = hashlib.sha256(
                    target.read_bytes()
                ).hexdigest()
            receipt["copied_files"] = len(saved["original_sha256"])
            receipt["missing_files"] = missing
            receipt["assets_complete"] = missing == 0
            marker.write_text(
                json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    else:
        destination.mkdir(parents=True, exist_ok=True)
        paths = (
            subprocess.check_output(
                ["git", "-C", str(source), "ls-tree", "-r", "--name-only", "-z", "HEAD"]
            )
            .decode()
            .rstrip("\0")
            .split("\0")
        )
        tracked = {}
        missing = []
        vendor = destination / "plugins" / "miao-plugin"
        for relative in paths:
            origin = source / relative
            if not origin.is_file():
                missing.append(relative)
                continue
            if origin.is_symlink() or not origin.resolve().is_relative_to(source):
                raise ValueError("Upstream file escapes its checkout")
            target = vendor / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(origin, target)
            tracked[relative] = hashlib.sha256(target.read_bytes()).hexdigest()

        version = vendor / "components" / "Version.js"
        content = version.read_text(encoding="utf-8")
        old = "const yunzaiVersion = packageJson.version"
        if content.count(old) != 1 or content.count("let Version = {") != 1:
            raise ValueError("Version compatibility patch no longer applies")
        content = content.replace(
            old,
            "const yunzaiVersion = packageJson.astrbotVersion || packageJson.version",
        )
        content = content.replace(
            "let Version = {",
            "// The adapter implements the Miao runtime contract without running Yunzai.\nif (packageJson.name === 'astrbot-miao-runtime') { name = 'AstrBot'; isMiao = true }\n\nlet Version = {",
        )
        version.write_text(content, encoding="utf-8")
        receipt = {
            "owner": "astrbot_plugin_miao",
            "source_repo": SOURCE_REPO,
            "source_commit": expected,
            "copied_files": len(tracked),
            "missing_files": len(missing),
            "assets_complete": not missing,
            "original_sha256": tracked,
            "adaptations": ["components/Version.js: AstrBot runtime identity"],
        }
        marker.write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # Every entry is (upstream text, replacement, note). The note lands in the
    # receipt, so an operator can tell a runtime shim from a data correction.
    adaptations = {
        "models/Base.js": (
            "  _getCache (uuid = '', time = 10 * 60) {\n",
            "  _getCache (uuid = '', time = 10 * 60) {\n    if (globalThis.miaoCacheKey) uuid = globalThis.miaoCacheKey(uuid)\n",
            "isolated AstrBot runtime compatibility",
        ),
        "components/Data.js": (
            "  return root\n}",
            "  if (globalThis.miaoDataRoot && root === `${_path}/`) return globalThis.miaoDataRoot()\n  return root\n}",
            "isolated AstrBot runtime compatibility",
        ),
        "models/serv/api/EnkaApi.js": (
            "HttpsProxyAgent ? HttpsProxyAgent.default : undefined",
            "HttpsProxyAgent ? (HttpsProxyAgent.HttpsProxyAgent || HttpsProxyAgent.default) : undefined",
            "isolated AstrBot runtime compatibility",
        ),
        # The default 官服 profile source is MiniGG. Measured 2026-11-01: that host
        # answers without avatarInfoList while enka.network answers in full, so a
        # fresh install reports "展柜未开启" for a player whose showcase is public.
        "models/serv/Serv.js": (
            "let defServKey = isGs ? ['mgg', 'mgg', 'enka']",
            "let defServKey = isGs ? ['enka', 'enka', 'enka']",
            "default GS showcase source is enka, measured 2026-11-01",
        ),
        "models/serv/ProfileReq.js": (
            "          const character = await mys.getCharacter()\n          const character_ids = lodash.map(character.list, (c) => c.id)",
            "          if (!mys) { self._isReq = false; return false }\n          const character = await mys.getCharacter()\n          if (!character || !Array.isArray(character.list) || character.list.length === 0) {\n            self._isReq = false\n            if (!this.e._isReplyed) { await this.e.reply('米游社未返回角色列表，本次保留已有缓存'); this.e._isReplyed = true }\n            return false\n          }\n          const character_ids = lodash.map(character.list, (c) => c.id)",
            "keep the cached panel when 米游社 returns no character list",
        ),
        # Upstream 850d854 wrote the 7.2 pool end date as 22026-11-24 (one digit
        # too many). The gacha card prints from/to verbatim, so the typo would
        # reach users as a nonsense year; the gacha stats also bucket by that date.
        # Both strings carry the `to: '` prefix on purpose — see the guard below.
        "resources/meta-gs/info/pool.js": (
            "to: '22026-11-24 17:59:59'",
            "to: '2026-11-24 17:59:59'",
            "upstream 7.2 pool end-date typo (22026) corrected to 2026",
        ),
    }
    for relative, (before, after, note) in adaptations.items():
        # "already applied" is decided by looking for `after` in the file. That only
        # works while `after` cannot be found in the unpatched text: measured
        # 2026-11-05, a bare "2026-11-24" sits inside "22026-11-24", so the typo
        # shipped while the receipt claimed it was corrected. Refuse such a pair.
        if after in before:
            raise ValueError(
                f"Adaptation for {relative} cannot be verified: replacement is inside the original text"
            )
        target = destination / "plugins" / "miao-plugin" / relative
        content = target.read_text(encoding="utf-8")
        if after not in content:
            if content.count(before) != 1:
                raise ValueError(
                    f"Compatibility adaptation no longer applies: {relative}"
                )
            target.write_text(content.replace(before, after), encoding="utf-8")
        label = f"{relative}: {note}"
        if label not in receipt["adaptations"]:
            receipt["adaptations"].append(label)
    add_release_time(destination, receipt)
    for relative in ("apps/profile/ProfileCommon.js", "models/serv/ProfileReq.js"):
        target = destination / "plugins" / "miao-plugin" / relative
        content = target.read_text(encoding="utf-8")
        target.write_text(
            content.replace("米游社更新面板", "更新面板"), encoding="utf-8"
        )
        label = f"{relative}: unified panel update command hints"
        if label not in receipt["adaptations"]:
            receipt["adaptations"].append(label)
    marker.write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Adapter updates are safe to repeat; player files and custom config are not copied again.
    bridge = destination / "bridge"
    bridge.mkdir(exist_ok=True)
    for file in (PLUGIN_ROOT / "worker").glob("*.mjs"):
        shutil.copyfile(file, bridge / file.name)
    # 帮助叠加层：worker/help-config.js 是 scripts/gen_miao_help.py 从 help_card.py
    # 渲染出来的生成产物，只有落到 miao-plugin 读的自定义配置位置才生效；这样重新
    # prepare 运行目录不会再把「我们自己的组」丢掉。
    shutil.copyfile(
        PLUGIN_ROOT / "worker" / "help-config.js",
        destination / "plugins" / "miao-plugin" / "config" / "help.js",
    )
    templates = destination / "plugins" / "miao-plugin" / "resources" / "astrbot"
    templates.mkdir(parents=True, exist_ok=True)
    for file in (PLUGIN_ROOT / "worker" / "templates").glob("*.html"):
        shutil.copyfile(file, templates / file.name)
    # 难度徽记跟模板走，渲染时从 resources/astrbot/medals/ 读取。
    medals = PLUGIN_ROOT / "worker" / "templates" / "medals"
    if medals.is_dir():
        medal_dir = templates / "medals"
        medal_dir.mkdir(parents=True, exist_ok=True)
        for file in medals.glob("*.png"):
            shutil.copyfile(file, medal_dir / file.name)
    shutil.copyfile(PLUGIN_ROOT / "worker" / "package.json", destination / "package.json")
    lock = PLUGIN_ROOT / "worker" / "package-lock.json"
    if lock.is_file():
        shutil.copyfile(lock, destination / lock.name)
    common = destination / "lib" / "common"
    common.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PLUGIN_ROOT / "worker" / "common.mjs", common / "common.js")
    for relative in (
        "data/UserData",
        "data/PlayerData/gs",
        "data/PlayerData/sr",
        "data/gachaJson",
        "data/srJson",
        "temp/html",
        "output",
    ):
        (destination / relative).mkdir(parents=True, exist_ok=True)
    copy_character_art(destination, receipt)       # 角色立绘：上游没有的那几个自己补
    return {key: value for key, value in receipt.items() if key != "original_sha256"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--dest", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.source, args.dest), ensure_ascii=False, indent=2))
