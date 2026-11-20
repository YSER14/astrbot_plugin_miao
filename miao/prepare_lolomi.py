"""Install only the reviewed Lolomi damage engine into a prepared Miao runtime.

Usage: python miao/prepare_lolomi.py --source <checkout> --dest <runtime>
This stages a new install; it does not overwrite an existing engine or player data.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

COMMIT = "22cb14e7571678ef152707d50c46bffab58e12ba"
EXACT = {
    "LICENSE", "package.json", "components/Constellation.js", "config/system/config.yaml",
}
DIRECTORIES = {"damage", "llm-data", "llm-engine", "llm-models"}


def edit(root: Path, relative: str, replacements: dict[str, str]) -> None:
    """Guard the changes against unexpected upstream file contents."""
    target = root / relative
    source = target.read_text(encoding="utf-8")
    for old, new in replacements.items():
        if source.count(old) != 1:
            raise ValueError(f"Unexpected source in {relative}: {old}")
        source = source.replace(old, new)
    target.write_text(source, encoding="utf-8")


def adapt(root: Path) -> None:
    """Keep Lolomi metadata, rule selection and settings local to its engine."""
    index = root / "llm-models/LlmDataIndex.js"
    source = index.read_text(encoding="utf-8")
    blocks = (
        ("    let miaoChar = Meta.create", "  /**\n   * 将 lolomi 角色别名"),
        ("    let miaoWeapon = Meta.create", "  /**\n   * 面板变换功能"),
        ("    LlmDataIndex._artiMerged = LlmDataIndex.mergeArtiToMiao", "  /**\n   * 将 lolomi 圣遗物数据"),
    )
    for start, stop in blocks:
        left = source.index(start)
        right = source.index(stop, left)
        source = source[:left] + "  },\n\n" + source[right:]
    index.write_text(source, encoding="utf-8")
    edit(root, "llm-models/LlmDataIndex.js", {
        "await Data.importDefault(`${resPath}/weapon/${type}/calc.js`, pluginName)":
            "(await import(`../${resPath}/weapon/${type}/calc.js`)).default",
        "await Data.importDefault(`${resPath}/artifact/calc.js`, pluginName)":
            "(await import(`../${resPath}/artifact/calc.js`)).default",
    })
    for module, imported in (
        ("LlmDataIndex", "Data, Meta"),
        ("LlmCharMeta", "Data"),
        ("LlmWeaponMeta", "Data"),
    ):
        edit(root, f"llm-models/{module}.js", {
            f"import {{ {imported} }} from '../../miao-plugin/components/index.js'":
                "import Data from './LocalData.js'",
        })
    (root / "llm-models/LocalData.js").write_text(
        "import fs from 'node:fs'\n"
        "export default { readJSON: (file) => JSON.parse(fs.readFileSync(new URL('../' + file, import.meta.url), 'utf8')) }\n",
        encoding="utf-8",
    )
    edit(root, "llm-models/ProfileDmgLite.js", {
        "const cfgPath = ProfileDmg.dmgRulePath(ruleName, this.char?.game)":
            "const cfgPath = this.resolveRule(ruleName)",
        "defDmgIdx: cfg.defDmgIdx || -1": "defDmgIdx: cfg.defDmgIdx ?? -1",
        "detail.userIdx || defDmgIdx": "detail.userIdx ?? defDmgIdx",
        "      let basicRet = lodash.merge({}, ret[detail.userIdx] || ret[defDmgIdx])":
            "      let basicRet = lodash.merge({}, ret[detail.userIdx] || ret[defDmgIdx])\n"
            "      if (!Number.isFinite(basicRet.dmg) || !Number.isFinite(basicRet.avg)) {\n"
            "        throw new MiaoError('这一项不是伤害数值，请选择其他序号。')\n"
            "      }",
    })
    edit(root, "llm-engine/DmgAttr.js", {
        "import { Format, Meta } from '../../miao-plugin/components/index.js'":
            "import { Format } from '../../miao-plugin/components/index.js'\n"
            "import Meta from '../llm-models/LlmMeta.js'",
    })
    edit(root, "components/Constellation.js", {
        "details, ruleSnapshot } = calcData": "details, ruleSnapshot, enemyLv } = calcData",
        "ruleSnapshot?.ruleVersion || '', profileKey": "ruleSnapshot?.ruleVersion || '', enemyLv, profileKey",
        "originalProfile, ruleSnapshot) {": "originalProfile, ruleSnapshot, enemyLv) {",
        "        mode: 'single',": "        enemyLv,\n        mode: 'single',",
        "isUpgrade: percentageChange > 0": "isUpgrade: simResult.avg > currentDmgResult.avg",
        "}, CLEANUP_INTERVAL)": "}, CLEANUP_INTERVAL).unref()",
    })
    constellation = root / "components/Constellation.js"
    source, count = re.subn(
        r"(\bprofile,\s+ruleSnapshot)(?=\s*\))",
        r"\1, enemyLv",
        constellation.read_text(encoding="utf-8"),
    )
    if count != 3:
        raise ValueError("Unexpected Lolomi constellation calls")
    constellation.write_text(source, encoding="utf-8")
    (root / "components/index.js").write_text(
        "export { default as Config } from './Config.js'\n", encoding="utf-8",
    )
    (root / "components/Config.js").write_text(
        """import fs from 'node:fs'
import YAML from 'yaml'

function read(relative) {
  const file = new URL(relative, import.meta.url)
  return fs.existsSync(file) ? YAML.parse(fs.readFileSync(file, 'utf8')) : {}
}
const settings = Object.freeze({
  ...read('../config/system/config.yaml'), ...read('../config/config.yaml'), engineMode: 'lolomi'
})
export default { getConfig: () => settings }
""", encoding="utf-8",
    )


def install(source: Path, runtime: Path) -> Path:
    """Verify the source tree, then publish the prepared engine in one rename."""
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", "-C", str(source), *args])

    if git("rev-parse", "HEAD").decode().strip() != COMMIT or git(
        "status", "--porcelain", "--untracked-files=no",
    ).strip():
        raise ValueError(f"Expected a clean Lolomi checkout at {COMMIT}")
    plugins = runtime.resolve() / "plugins"
    if not (plugins / "miao-plugin/package.json").is_file():
        raise ValueError("Prepare the Miao runtime before installing Lolomi")
    target = plugins / "lolomi-calc"
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(prefix=".lolomi-", dir=plugins) as temporary:
        staged = Path(temporary) / target.name
        for name in git("ls-files", "-z").decode().rstrip("\0").split("\0"):
            relative = Path(name)
            if name not in EXACT and not (
                relative.parts[0] in DIRECTORIES
                and (relative.suffix in {".js", ".json"} or relative.name == "LICENSE")
            ):
                continue
            original = source / relative
            if original.is_symlink():
                raise ValueError(f"Unexpected symlink: {relative}")
            copy = staged / relative
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, copy)
        adapt(staged)
        staged.rename(target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--dest", type=Path, required=True)
    args = parser.parse_args()
    print(install(args.source, args.dest))
