"""Prepare fixed upstream extensions inside an already owned Miao runtime.

This copies and adapts source/resources only. It starts no bot, imports no
account data, runs no upstream install hooks, and preserves mutable config.
Example: python prepare_addons.py --dest runtime --mora checkout --mora-res assets
    --liangshi checkout
"""

from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
import shutil
import subprocess
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SOURCES = {
    "mora-plugin": {
        "url": "https://gitee.com/Rrrrrrray/mora-plugin",
        "commit": "e75e320de71d3743bfabae77504ce7c0928aca84",
        "license": "GPL-3.0",
    },
    "mora-plugin-res": {
        "url": "https://gitee.com/Rrrrrrray/mora-plugin-res",
        "commit": "85231a2a1dc2ea0c1c67568a97ac3e144e734b72",
        "license": "upstream asset attributions",
    },
    "liangshi-calc": {
        "url": "https://gitee.com/liangshi233/liangshi-calc",
        "commit": "0e10d4f56b991e194d3595aedfeeed91cf08dbfa",
        "license": "MIT",
    },
}


def edit(root: Path, relative: str, before: str, after: str, *, count: int = 1):
    """Apply one reviewed adaptation and fail on unexpected upstream drift."""
    target = root / relative
    text = target.read_text(encoding="utf-8-sig")
    if text.count(before) != count:
        raise ValueError(f"Unexpected source while adapting {relative}")
    target.write_text(text.replace(before, after), encoding="utf-8")


def patch_mora(root: Path):
    """Reuse Mora models without loading its Yunzai bootstrap or configuration."""
    edit(
        root,
        "components/index.js",
        "import common from './common.js'",
        "import common from '../../../lib/common/common.js'",
    )
    edit(
        root,
        "components/Changelog.js",
        "const isV3 = yzInfo.version[0] === '3'",
        "const isV3 = true",
    )
    edit(root, "model/config.js", "import chokidar from 'chokidar'\n", "")
    for target in (root / "model").glob("*.js"):
        text = target.read_text(encoding="utf-8-sig")
        text = text.replace(
            "'../../genshin/model/gsCfg.js'", "'../../../bridge/mora-genshin.mjs'"
        )
        target.write_text(text, encoding="utf-8")
    text = (root / "model/roleGuide.js").read_text(encoding="utf-8")
    begin = text.index("    // 适配miaoYZ\n", text.index("  dirPath (name, res, add)"))
    end = text.index("    const olds", begin)
    text = text[:begin] + text[end:]
    text = text.replace("let dir = _.take(fs.readdirSync(defpath), 4)", "let dir = []")
    text = text.replace(
        "let _def = `${defpath}${idx + 1}/${name}.jpg`",
        "let _def = `${this.path}/${o}/${name}.jpg`",
    )
    (root / "model/roleGuide.js").write_text(text, encoding="utf-8")
    edit(
        root,
        "model/banner.js",
        "weapon = Weapon.get(name)",
        "weapon = Weapon.get(name, this.game)",
    )
    edit(
        root,
        "model/banner.js",
        "if (!pool) return false",
        "if (!pool) { await this.e.reply('当前资料源没有该角色或武器的卡池历史。'); return false }",
    )
    edit(
        root,
        "model/breadShop.js",
        "let at = data.at || _.sample(others)",
        "let at = data.at || _.sample(others)\n      if (!at || !cache[at] || String(at) === String(qq)) return '请指定一位已经参与面包店的其他群友。'",
        count=2,
    )
    file = root / "apps/abyssVersion.js"
    text = file.read_text(encoding="utf-8")
    text = text.replace("[1-9]\\.\\\\d", "[1-9]\\\\.\\\\d")
    text = text.replace(
        "await this.checkRes(this.path)",
        "if (!await this.checkRes(this.path)) return true",
    )
    text = text.replace("深渊?阵容", "(?:深渊)?阵容")
    text = text.replace("历代12${room}最低输出量.png", "历代12${room}最低输出量.jpg")
    text = text.replace("    if (!room) return false", "    if (!room) room = '层'")
    text = text.replace("  async checkRes (path) {", "  async checkRes (path) {")
    text = text.replace(
        "      return false\n    }\n  }\n}",
        "      return false\n    }\n    return true\n  }\n}",
    )
    file.write_text(text, encoding="utf-8")
    for file in root.rglob("*.js"):
        text = file.read_text(encoding="utf-8-sig")
        if "t.akashadata.com/xstatic/json/static_card_dict.js" in text:
            file.write_text(
                text.replace(
                    "t.akashadata.com/xstatic/json/static_card_dict.js",
                    "akashadata.com/xstatic/json/static_card_dict.js",
                ),
                encoding="utf-8",
            )


def patch_liangshi(root: Path):
    """Keep original codecs/formulas with scoped files and no startup monkeypatch."""
    (root / "components/LSconfig.js").write_text(
        "export { LSconfig as default } from '../../../bridge/liangshi.mjs';\n",
        encoding="utf-8",
    )
    (root / "components/index.js").write_text(
        "export { LSconfig, Format } from '../../../bridge/liangshi.mjs';\n",
        encoding="utf-8",
    )
    for file in root.rglob("*.js"):
        text = file.read_text(encoding="utf-8-sig")
        relative = posixpath.relpath(
            "bridge/liangshi-fs.mjs",
            "plugins/liangshi-calc/" + file.relative_to(root).parent.as_posix(),
        )
        if not relative.startswith("."):
            relative = "./" + relative
        text = re.sub(r"from\s*(['\"])(?:node:)?fs\1", "from '" + relative + "'", text)
        if file.name == "TeamBuff.js" and "let TeamData = null" in text:
            location = re.search(r"fs\.readFileSync\('([^']+TeamData\.json)'", text)
            if not location:
                raise ValueError("Unexpected team snapshot format")
            text, count = re.subn(
                r"let TeamData = null\s*try\s*\{[\s\S]*?\}\s*catch\s*\(err\)\s*\{[\s\S]*?\n\}",
                "const TeamData = globalThis.miaoTeamData("
                + json.dumps(location[1], ensure_ascii=False)
                + ")",
                text,
                count=1,
            )
            if count != 1:
                raise ValueError("Team snapshot adaptation failed")
        if file.name == "TeamJson.js":
            text = text.replace("return TeamData", "return TeamData || {}")
        file.write_text(text, encoding="utf-8")
    # All imports are personal simulations, even when an unsigned code embeds a
    # real UID. The original codec and its optional RSA signature check remain.
    file = root / "apps/panel/panel.js"
    text = file.read_text(encoding="utf-8")
    text = text.replace(
        "if (!cfg.DisabledRankingProtection)",
        "uid = '100000000'; source = 'customize'; if (false)",
    )
    text = text.replace("uid < 100000010 && !e.isMaster", "uid < 100000010 && false")
    text = text.replace(
        "export async function exportPanel (e, gameText, data, uid) {",
        """export async function exportPanel (e, gameText, data, uid) {
  // Empty equipment is real panel data, not a missing character. Keep the
  // upstream code format, filling only absent equipment slots with zeroes.
  data = structuredClone(data)
  if (!data.weapon || !data.talent) { await e.reply('面板缺少武器或天赋数据，请先 #更新面板。'); return false }
  data.artis ||= {}
  const slots = gameText === '原神' ? 5 : 6
  for (let idx = 1; idx <= slots; idx++) {
    const item = data.artis[idx]
    data.artis[idx] = item && (item.name || item.id)
      ? { ...item, attrIds: item.attrIds || [] }
      : { name: '', id: '10000', level: 0, star: 0, mainId: 0, attrIds: [] }
  }
""",
    )
    # The original packing accidentally repeats the goblet's level for the
    # circlet, and its integer fields discard leading zeroes for empty slots.
    text = text.replace(
        "data.artis[4].level * 21 + data.artis[4]?.level",
        "data.artis[4].level * 21 + data.artis[5]?.level",
    )
    text = re.sub(
        r"artisID([1-5]) = await ArtisIDNameKey\((data\.artis\[[1-5]\]\?\.name, artisJson)\)",
        r"artisID\1 = String(await ArtisIDNameKey(\2)).padStart(6, '0')",
        text,
    )
    text = text.replace(
        "for (let ix = 0; ix < i.length; ix += 6)",
        "i = i.padStart(30, '0'); for (let ix = 0; ix < i.length; ix += 6)",
    )
    text = text.replace(
        "    let artisLv = artisKey(k, 21),",
        """    // Recover the leading zeroes removed by upstream's decimal BigInt
    // field. Slot stars and the substat counts make the layout unambiguous.
    const stars = artisKey(j, 6), candidates = []
    for (let zeroes = 0; zeroes <= 10; zeroes++) {
      const field = '0'.repeat(zeroes) + o
      if (field.length < 11) continue
      const mains = [field.slice(0, 2), field.slice(2, 4), field.slice(4, 6)]
      if (!mains.every((main, idx) => stars[idx + 2] ? Boolean(artisMainIdMap[main]) : main === '00')) continue
      const counts = field.slice(6, 11).split('').map(Number)
      if (!counts.every((count, idx) => count <= 9 && (stars[idx] || count === 0))) continue
      if (field.length !== 11 + 2 * counts.reduce((sum, count) => sum + count, 0)) continue
      candidates.push(field)
    }
    if (candidates.length !== 1) { await e.reply('分享码的圣遗物字段无效或不完整，未修改任何面板。'); return false }
    o = candidates[0]
    let artisLv = artisKey(k, 21),""",
    )
    text = text.replace(
        "artisAt.slice(5).match(/.{1,2}/g)", "(artisAt.slice(5).match(/.{1,2}/g) || [])"
    )
    text = text.replace("if (b[a][g] === y)", "if (mode ? Number(b[a][g]) === Number(y) : b[a][g] === y)")
    file.write_text(text, encoding="utf-8")
    file = root / "apps/sharePanel.js"
    text = file.read_text(encoding="utf-8").replace("if (e.isMaster)", "if (true)")
    file.write_text(text, encoding="utf-8")
    broken = root / "damage/liangshi-gs/水主/calc_basic.js"
    if broken.exists():
        edit(
            root,
            broken.relative_to(root).as_posix(),
            "from '../../index.js'",
            "from '../index.js'",
        )


def prepare(
    sources: dict[str, Path], destination: Path, *, all_games: bool = False
) -> dict:
    """Verify fixed Git trees, copy assets and install reviewed compatibility files."""
    destination = destination.resolve()
    receipt = json.loads(
        (destination / "runtime-receipt.json").read_text(encoding="utf-8")
    )
    if receipt.get("owner") != "astrbot_plugin_miao":
        raise ValueError("Extensions require an owned Miao runtime")
    saved_path = destination / "addon-receipt.json"
    saved = (
        json.loads(saved_path.read_text(encoding="utf-8"))
        if saved_path.exists()
        else {}
    )
    if saved and saved.get("owner") != "astrbot_plugin_miao":
        raise ValueError("Unknown extension runtime owner")
    output = {"owner": "astrbot_plugin_miao", "sources": {}}
    for name, metadata in SOURCES.items():
        source = sources[name].resolve()
        commit = subprocess.check_output(
            ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
        ).strip()
        if (
            commit != metadata["commit"]
            or subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(source),
                    "status",
                    "--porcelain",
                    "--untracked-files=no",
                ],
                text=True,
            ).strip()
        ):
            raise ValueError(
                "Extension source does not match its fixed clean commit: " + name
            )
        target = (
            destination
            / "plugins"
            / (
                "mora-plugin/resources/mora-plugin-res"
                if name == "mora-plugin-res"
                else name
            )
        )
        if target.is_symlink() or not target.resolve().is_relative_to(destination):
            raise ValueError("Extension target escapes runtime")
        files = (
            subprocess.check_output(["git", "-C", str(source), "ls-files", "-z"])
            .decode()
            .rstrip("\0")
            .split("\0")
        )
        owner_file = target / ".astrbot-addon-owner.json"
        owner = {"owner": "astrbot_plugin_miao", "source": name, "commit": commit}
        if target.exists() and name not in saved.get("sources", {}):
            if owner_file.exists():
                if json.loads(owner_file.read_text(encoding="utf-8")) != owner:
                    raise ValueError("Unexpected extension ownership: " + name)
            else:
                # A first preparation can stop before its receipt is complete.
                # Only adopt a partial tree consisting entirely of exact files
                # from this verified source, never private or modified data.
                for current in target.rglob("*"):
                    if current.is_dir():
                        continue
                    relative = current.relative_to(target).as_posix()
                    original = source / relative
                    if (
                        current.is_symlink()
                        or relative not in files
                        or not original.is_file()
                        or current.read_bytes() != original.read_bytes()
                    ):
                        raise ValueError(
                            "Refusing to overwrite an unowned extension directory: "
                            + name
                        )
        target.mkdir(parents=True, exist_ok=True)
        owner_file.write_text(json.dumps(owner), encoding="utf-8")
        hashes, total = {}, 0
        for relative in files:
            if relative.startswith(".git"):
                continue
            path = source / relative
            # 素材包里星铁 161MB、绝区零 154MB，而接进来的四个 Mora 功能只服务原神
            # （攻略/卡池/历代深渊/配队）。默认不拷这两棵目录，体积从 636MB 降到 321MB；
            # 以后真要做多游戏攻略，加 --all-games 重新准备即可。
            if (
                name == "mora-plugin-res"
                and not all_games
                and relative.split("/", 1)[0] in {"StarRail", "ZenlessZoneZero"}
            ):
                continue
            if (
                name == "liangshi-calc"
                and not path.exists()
                and path.suffix.lower() not in {".js", ".json", ".yaml", ".yml"}
            ):
                continue
            # Liangshi's help is consolidated into Miao, so its PSD and original
            # art assets are not needed to reuse its calculation/codec sources.
            if name == "liangshi-calc" and path.suffix.lower() not in {
                ".js",
                ".json",
                ".yaml",
                ".yml",
                ".md",
                ".txt",
                ".html",
                ".css",
                "",
            }:
                continue
            if (
                path.is_symlink()
                or not path.resolve().is_relative_to(source)
                or not path.is_file()
            ):
                raise ValueError(
                    "Missing or unsafe extension source: " + name + "/" + relative
                )
            data = path.read_bytes()
            hashes[relative] = hashlib.sha256(data).hexdigest()
            total += len(data)
            dest = target / relative
            if dest.exists() and (
                relative.startswith("config/user/") or relative == "config/config.yaml"
            ):
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        if name == "mora-plugin":
            patch_mora(target)
        elif name == "liangshi-calc":
            patch_liangshi(target)
        output["sources"][name] = {
            **metadata,
            "files": len(hashes),
            "bytes": total,
            "original_sha256": hashes,
        }
        # Save ownership after each complete extension so a failed later source
        # can be repaired without treating copied assets as an unknown runtime.
        saved_path.write_text(
            json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    for file in (PLUGIN_ROOT / "worker").glob("*.mjs"):
        shutil.copyfile(file, destination / "bridge" / file.name)
    plugin_base = destination / "lib/plugins/plugin.js"
    plugin_base.parent.mkdir(parents=True, exist_ok=True)
    plugin_base.write_text(
        "export { default } from '../../plugins/miao-plugin/components/common/Plugin.js';\n",
        encoding="utf-8",
    )
    renderer = destination / "lib/puppeteer/puppeteer.js"
    renderer.parent.mkdir(parents=True, exist_ok=True)
    renderer.write_text(
        "export { default } from '../../bridge/legacy-render.mjs';\n", encoding="utf-8"
    )
    return {
        name: {key: value for key, value in details.items() if key != "original_sha256"}
        for name, details in output["sources"].items()
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", required=True, type=Path)
    for flag in ("mora", "mora-res", "liangshi"):
        parser.add_argument("--" + flag, required=True, type=Path)
    parser.add_argument(
        "--all-games",
        action="store_true",
        help="也拷星铁/绝区零素材（多占 315MB，当前四个 Mora 功能用不到）",
    )
    args = parser.parse_args()
    locations = dict(zip(SOURCES, (args.mora, args.mora_res, args.liangshi)))
    print(
        json.dumps(
            prepare(locations, args.dest, all_games=args.all_games),
            ensure_ascii=False,
            indent=2,
        )
    )
