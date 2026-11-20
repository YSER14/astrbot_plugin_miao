"""Owner-only Mora and Liangshi update chain with a source whitelist.

Chat never supplies a URL. Fetches go to a temporary tree, pass a structure
check, then replace the installed copy atomically. A failed swap restores the
previous tree. The AstrBot process is not restarted; only the calculation
worker is closed and reopened.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from datetime import datetime
from pathlib import Path

from .maintenance import git
from .prepare_addons import SOURCES, patch_liangshi, patch_mora

LOG = logging.getLogger(__name__)
COMMIT = re.compile(r"^[0-9a-f]{40}$")
UPDATE_RE = re.compile(
    r"^#(?:摩拉|梁氏)(?:强制)?更新(?:日志)?$|^#(?:强制)?更新摩拉资源$|^#(?:摩拉|梁氏)回退$|^#回退摩拉资源$"
)
REQUIRED = {
    "mora-plugin": ("apps/roleGuides.js", "apps/bannerSchedule.js", "components/index.js"),
    "mora-plugin-res": (),
    "liangshi-calc": ("components/LSconfig.js", "damage"),
}


def allowed_sources() -> dict[str, str]:
    """Return the reviewed checkout URLs keyed by extension name."""
    return {name: str(meta["url"]) for name, meta in SOURCES.items()}


def parse_update_command(text: str) -> dict | None:
    """Map a chat command to an extension action without reading a URL."""
    raw = (text or "").strip()
    if not UPDATE_RE.fullmatch(raw):
        return None
    force = "强制" in raw
    if raw.endswith("更新日志"):
        name = "liangshi-calc" if "梁氏" in raw else "mora-plugin"
        return {"action": "changelog", "name": name, "force": False}
    if raw.endswith("回退") or raw == "#回退摩拉资源":
        if "梁氏" in raw:
            name = "liangshi-calc"
        elif "资源" in raw:
            name = "mora-plugin-res"
        else:
            name = "mora-plugin"
        return {"action": "rollback", "name": name, "force": False}
    if "资源" in raw:
        return {"action": "update", "name": "mora-plugin-res", "force": force}
    if "梁氏" in raw:
        return {"action": "update", "name": "liangshi-calc", "force": force}
    return {"action": "update", "name": "mora-plugin", "force": force}


def install_path(runtime: Path, name: str) -> Path:
    """Return the owned install path for one whitelisted extension."""
    runtime = Path(runtime).resolve()
    if name == "mora-plugin-res":
        target = runtime / "plugins" / "mora-plugin" / "resources" / "mora-plugin-res"
    else:
        target = runtime / "plugins" / name
    resolved = target.resolve()
    if not resolved.is_relative_to(runtime):
        raise ValueError("扩展安装路径越出运行目录。")
    return target


def current_commit(runtime: Path, name: str) -> str:
    """Read the installed commit from the receipt or ownership marker."""
    receipt = Path(runtime) / "addon-receipt.json"
    if receipt.is_file():
        data = json.loads(receipt.read_text(encoding="utf-8"))
        entry = (data.get("sources") or {}).get(name) or {}
        commit = str(entry.get("commit") or "")
        if COMMIT.fullmatch(commit):
            return commit
    marker = install_path(runtime, name) / ".astrbot-addon-owner.json"
    if marker.is_file():
        commit = str(json.loads(marker.read_text(encoding="utf-8")).get("commit") or "")
        if COMMIT.fullmatch(commit):
            return commit
    return ""


def iter_source_files(source: Path):
    """Yield safe relative files from a fetched tree, ignoring Git metadata."""
    source = source.resolve()
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(source).as_posix()
        if relative == ".git" or relative.startswith(".git/"):
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(source):
            raise ValueError("扩展来源包含不安全文件。")
        yield relative, path


def should_copy(name: str, relative: str) -> bool:
    """Apply the same reviewed file filters as first-time preparation."""
    top = relative.split("/", 1)[0]
    if name == "mora-plugin-res" and top in {"StarRail", "ZenlessZoneZero"}:
        return False
    if name == "liangshi-calc":
        suffix = Path(relative).suffix.lower()
        if suffix not in {".js", ".json", ".yaml", ".yml", ".md", ".txt", ".html", ".css", ""}:
            return False
    return True


def preserve_user_config(current: Path, staged: Path) -> None:
    """Keep locally edited Liangshi/Mora config files across an update."""
    if not current.is_dir():
        return
    for relative in ("config/config.yaml",):
        src = current / relative
        if src.is_file():
            dest = staged / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
    user = current / "config" / "user"
    if user.is_dir():
        dest = staged / "config" / "user"
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(user, dest)


def validate_staged(name: str, staged: Path) -> None:
    """Reject an empty or incomplete tree before it can replace the install."""
    staged = staged.resolve()
    if not staged.is_dir() or not any(path.is_file() for path in staged.rglob("*")):
        raise ValueError("下载的扩展包为空或结构无效。")
    for relative in REQUIRED[name]:
        path = staged / relative
        if relative.endswith((".js", ".json", ".yaml", ".yml", ".md")):
            if not path.is_file():
                raise ValueError("扩展包缺少必要文件。")
        elif not path.exists():
            raise ValueError("扩展包缺少必要目录。")


def write_owner(staged: Path, name: str, commit: str, source: str) -> None:
    marker = staged / ".astrbot-addon-owner.json"
    marker.write_text(
        json.dumps(
            {"owner": "astrbot_plugin_miao", "source": name, "commit": commit, "url": source},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def update_receipt(runtime: Path, name: str, commit: str) -> None:
    path = Path(runtime) / "addon-receipt.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if data and data.get("owner") not in {None, "astrbot_plugin_miao"}:
        raise ValueError("运行目录没有喵喵扩展所有权标记。")
    data["owner"] = "astrbot_plugin_miao"
    sources = data.setdefault("sources", {})
    meta = dict(SOURCES[name])
    meta["commit"] = commit
    previous = sources.get(name) or {}
    if "files" in previous:
        meta["files"] = previous["files"]
    sources[name] = meta
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def changelog_text(runtime: Path, name: str) -> str:
    """Report the installed commit and a local changelog excerpt, if any."""
    commit = current_commit(runtime, name) or "未知"
    title = {"mora-plugin": "Mora", "mora-plugin-res": "Mora 资源", "liangshi-calc": "梁氏"}[name]
    lines = [f"{title}当前版本：{commit[:8] if COMMIT.fullmatch(commit) else commit}"]
    target = install_path(runtime, name)
    for filename in ("CHANGELOG.md", "changelog.md", "CHANGELOG"):
        path = target / filename
        if not path.is_file():
            continue
        excerpt = [
            line.rstrip()
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[:36]
        ]
        if excerpt:
            lines.append("")
            lines.extend(excerpt)
        break
    else:
        lines.append("安装目录里没有更新日志文件。")
    return "\n".join(lines)


class AddonUpdate:
    """Serialize Mora/Liangshi updates and keep the previous tree for rollback."""

    def __init__(self, runtime: Path, engine):
        self.root = Path(runtime).resolve()
        self.engine = engine
        self.lock = asyncio.Lock()

    def _backup_root(self) -> Path:
        path = self.root.parent / "update-backups"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _pointer(self, name: str) -> Path:
        return self._backup_root() / f"addon-{name}.latest"

    def _remember_backup(self, name: str, backup: Path) -> None:
        pointer = self._pointer(name)
        resolved = backup.resolve()
        if not resolved.is_relative_to(self._backup_root()):
            raise ValueError("备份路径越出更新备份目录。")
        pointer.write_text(str(resolved), encoding="utf-8")

    def _latest_backup(self, name: str) -> Path | None:
        pointer = self._pointer(name)
        if not pointer.is_file():
            return None
        raw = pointer.read_text(encoding="utf-8").strip()
        backup = Path(raw)
        if not backup.is_dir():
            return None
        resolved = backup.resolve()
        if not resolved.is_relative_to(self._backup_root()):
            raise ValueError("备份路径越出更新备份目录。")
        return resolved

    async def latest_commit(self, name: str) -> str:
        url = allowed_sources()[name]
        answer = await git("ls-remote", "--exit-code", url, "HEAD", timeout=45)
        commit = answer.split()[0] if answer.strip() else ""
        if not COMMIT.fullmatch(commit):
            raise ValueError("上游没有返回有效提交。")
        return commit

    async def checkout(self, name: str) -> tuple[Path, str]:
        url = allowed_sources()[name]
        if url not in set(allowed_sources().values()):
            raise ValueError("更新来源不在白名单内。")
        from .maintenance import Maintenance

        helper = Maintenance(self.root, self.engine)
        return await helper.checkout(url, name)

    def stage(self, name: str, source: Path, commit: str) -> Path:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        staged = self.root.parent / "update-staging" / f"addon-{name}-{stamp}"
        if staged.exists():
            raise ValueError("暂存目录已存在。")
        staged.mkdir(parents=True)
        copied = 0
        for relative, path in iter_source_files(source):
            if not should_copy(name, relative):
                continue
            dest = staged / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
            copied += 1
        if not copied:
            shutil.rmtree(staged, ignore_errors=True)
            raise ValueError("下载的扩展包为空或结构无效。")
        if name == "mora-plugin":
            patch_mora(staged)
        elif name == "liangshi-calc":
            patch_liangshi(staged)
        preserve_user_config(install_path(self.root, name), staged)
        write_owner(staged, name, commit, allowed_sources()[name])
        validate_staged(name, staged)
        return staged

    async def reload_worker(self) -> None:
        if self.engine is None:
            return
        closer = getattr(self.engine, "close", None)
        if callable(closer):
            await closer()
        await self.engine.request("catalog", {})

    async def update(self, name: str, *, force: bool = False) -> str:
        if name not in SOURCES:
            raise ValueError("未知的扩展包。")
        marker = self.root / "runtime-receipt.json"
        if not marker.is_file() or json.loads(marker.read_text(encoding="utf-8")).get("owner") != "astrbot_plugin_miao":
            raise ValueError("运行目录没有喵喵所有权标记。")
        previous = current_commit(self.root, name)
        latest = await self.latest_commit(name)
        if latest == previous and not force:
            short = latest[:8]
            return f"已是当前上游版本 {short}，无需重复下载。"
        source, commit = await self.checkout(name)
        if commit == previous and not force:
            return f"已是当前上游版本 {commit[:8]}，无需重复下载。"
        staged = self.stage(name, source, commit)
        target = install_path(self.root, name)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = self._backup_root() / f"addon-{name}-{stamp}"
        target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.exists()
        receipt = self.root / "addon-receipt.json"
        receipt_snapshot = receipt.read_text(encoding="utf-8") if receipt.is_file() else None
        if existed:
            if COMMIT.fullmatch(previous):
                write_owner(target, name, previous, allowed_sources()[name])
            target.rename(backup)
        try:
            staged.rename(target)
            update_receipt(self.root, name, commit)
            await self.reload_worker()
        except BaseException:
            if target.exists():
                failed = self.root.parent / "update-staging" / f"addon-{name}-{stamp}-failed"
                try:
                    target.rename(failed)
                except OSError:
                    pass
            if backup.exists():
                backup.rename(target)
            if receipt_snapshot is not None:
                receipt.write_text(receipt_snapshot, encoding="utf-8")
            raise
        if existed:
            self._remember_backup(name, backup)
        old = previous[:8] if previous else "无"
        return (
            f"{name} 已从 {old} 更新到 {commit[:8]}。"
            "计算服务已重新加载，无需重启整个机器人。"
        )

    async def rollback(self, name: str) -> str:
        backup = self._latest_backup(name)
        if backup is None:
            return "没有可回退的备份。"
        target = install_path(self.root, name)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        parking = self.root.parent / "update-staging" / f"addon-{name}-rollback-{stamp}"
        if target.exists():
            target.rename(parking)
        try:
            backup.rename(target)
            marker = target / ".astrbot-addon-owner.json"
            commit = ""
            if marker.is_file():
                commit = str(json.loads(marker.read_text(encoding="utf-8")).get("commit") or "")
            if COMMIT.fullmatch(commit):
                update_receipt(self.root, name, commit)
            await self.reload_worker()
        except BaseException:
            if target.exists() and parking.exists():
                target.rename(backup)
                parking.rename(target)
            raise
        shown = commit[:8] if COMMIT.fullmatch(commit) else "备份"
        return f"{name} 已回退到 {shown}。计算服务已重新加载，无需重启整个机器人。"

    async def handle(self, event, reply) -> bool:
        action = parse_update_command(event.text.strip())
        if not action:
            return False
        if not event.is_master:
            await reply("资源更新需要主人权限。")
            return True
        if action["action"] == "changelog":
            await reply(changelog_text(self.root, action["name"]))
            return True
        if self.lock.locked():
            await reply("已有更新正在进行。")
            return True
        async with self.lock:
            if action["action"] != "rollback":
                await reply("正在从固定来源准备更新并核对。")
            try:
                if action["action"] == "rollback":
                    result = await self.rollback(action["name"])
                else:
                    result = await self.update(action["name"], force=action["force"])
                await reply(result)
            except (ValueError, RuntimeError, TimeoutError, OSError) as error:
                LOG.warning("Addon update stopped: %s", str(error))
                await reply("更新没有完成；原版本和用户数据仍保留，请检查更新日志后重试。")
        return True
