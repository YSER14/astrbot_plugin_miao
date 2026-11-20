"""Owner-controlled kernel/resource updates with backups and worker restart.

Maintenance(runtime, engine).handle(incoming, reply) uses only fixed sources.
It prepares a separate tree before replacing the kernel; account databases,
player caches and custom pictures are never update targets.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from . import prepare as preparation

KERNEL_SOURCE = "https://github.com/yoimiya-kokomi/miao-plugin.git"
RESOURCE_SOURCE = "https://gitee.com/yoimiya-kokomi/miao-res-plus.git"
LOG = logging.getLogger(__name__)


async def git(*arguments: str, timeout=180) -> str:
    """Run argument-only Git operations; never expose stderr or accept chat URLs."""
    process = await asyncio.create_subprocess_exec(
        "git",
        *map(str, arguments),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout)
    except BaseException:
        process.kill()
        await process.wait()
        raise
    if process.returncode:
        raise RuntimeError("固定来源的 Git 操作失败。")
    return out.decode("utf-8", "replace").strip()


class Maintenance:
    """Serialize updates and retain the previous complete vendor directory."""

    def __init__(self, runtime: Path, engine):
        self.root, self.engine = Path(runtime).resolve(), engine
        self.lock = asyncio.Lock()

    async def checkout(self, source: str, label: str) -> tuple[Path, str]:
        cache = self.root.parent / "update-cache" / label
        cache.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        if cache.exists():
            actual = await git("-C", str(cache), "remote", "get-url", "origin")
            if actual != source:
                raise ValueError("更新缓存来源不匹配。")
            try:
                await git("-C", str(cache), "rev-parse", "--verify", "HEAD")
            except RuntimeError:
                cache.rename(cache.with_name(label + ".incomplete-" + stamp))
                # An interrupted clone has a remote but no valid HEAD. Retain it
                # for inspection and prepare a new cache without poisoning retries.
        if not cache.exists():
            staged = cache.with_name(label + ".fetching-" + stamp)
            await git("clone", "--depth=1", source, str(staged), timeout=600)
            await git("-C", str(staged), "rev-parse", "--verify", "HEAD")
            staged.rename(cache)
        else:
            await git("-C", str(cache), "fetch", "--depth=1", "origin", timeout=600)
            await git("-C", str(cache), "checkout", "--detach", "FETCH_HEAD")
        return cache, await git("-C", str(cache), "rev-parse", "HEAD")

    async def update_kernel(self, *, force=False) -> str:
        """Validate a separate kernel and replace only the owned vendor tree."""
        marker = self.root / "runtime-receipt.json"
        receipt = json.loads(marker.read_text(encoding="utf-8"))
        if receipt.get("owner") != "astrbot_plugin_miao":
            raise ValueError("运行目录没有喵喵所有权标记。")
        latest = await self.latest_kernel()
        if latest == receipt["source_commit"] and not force:
            return f"已是当前上游版本 {latest[:8]}。"
        source, commit = await self.checkout(KERNEL_SOURCE, "miao-plugin")
        if commit == receipt["source_commit"] and not force:
            return f"已是当前上游版本 {commit[:8]}。"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        staging = self.root.parent / "update-staging" / stamp
        await asyncio.to_thread(
            preparation.prepare, source, staging, expected_commit=commit
        )
        current, candidate = (
            self.root / "plugins/miao-plugin",
            staging / "plugins/miao-plugin",
        )
        owned = receipt["original_sha256"]
        adapted = {entry.split(":", 1)[0] for entry in receipt.get("adaptations", [])}
        for path in current.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(current).as_posix()
            custom = relative not in owned or relative == "config/cfg.js"
            if (
                relative in owned
                and relative not in adapted
                and not custom
                and hashlib.sha256(path.read_bytes()).hexdigest() != owned[relative]
                and not force
            ):
                raise ValueError(f"存在本地修改 {relative}，普通更新已停止。")
            if custom:
                dest = candidate / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(
                    path, dest
                )  # Custom help, tokens and character-img files remain with their owner.
        backup = self.root.parent / "update-backups" / stamp
        backup.mkdir(parents=True)
        shutil.copyfile(marker, backup / marker.name)
        await self.engine.close()  # Subsequent imports must use the new kernel.
        current.rename(backup / "miao-plugin")
        try:
            candidate.rename(current)
            os.replace(staging / marker.name, marker)
            await self.engine.request(
                "catalog", {}
            )  # Validate actual module loading before reporting success.
        except BaseException:
            await self.engine.close()
            if current.exists():
                current.rename(staging / "failed-kernel")
            (backup / "miao-plugin").rename(current)
            shutil.copyfile(backup / marker.name, marker)
            raise
        return f"喵喵已更新至 {commit[:8]}，内核已重新加载；原版本已备份。"

    async def latest_kernel(self) -> str:
        """An ordinary no-op update must not download all game artwork first."""
        answer = await git(
            "ls-remote", "--exit-code", KERNEL_SOURCE, "HEAD", timeout=45
        )
        commit = answer.split()[0] if answer.strip() else ""
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("上游没有返回有效提交。")
        return commit

    async def update_resources(self) -> str:
        """Install the author's original resource source; keep custom images separate."""
        source, commit = await self.checkout(RESOURCE_SOURCE, "miao-res-plus")
        target = self.root / "plugins/miao-plugin/resources/miao-res-plus"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        staged = self.root.parent / "update-staging" / ("resources-" + stamp)
        await asyncio.to_thread(
            shutil.copytree, source, staged, ignore=shutil.ignore_patterns(".git")
        )
        backup = self.root.parent / "update-backups" / ("resources-" + stamp)
        backup.parent.mkdir(parents=True, exist_ok=True)
        await self.engine.close()
        if target.exists():
            target.rename(backup)
        try:
            staged.rename(target)
            (target / ".astrbot-resource-owner.json").write_text(
                json.dumps({"source": RESOURCE_SOURCE, "commit": commit}),
                encoding="utf-8",
            )
        except BaseException:
            if target.exists():
                target.rename(staged.with_name(staged.name + "-failed"))
            if backup.exists():
                backup.rename(target)
            raise
        return f"图像增量包已更新至 {commit[:8]}；自定义图库保留。"

    async def handle(self, event, reply) -> bool:
        text = event.text.strip()
        if not re.fullmatch(
            r"#喵喵(?:强制)?(?:更新|更新图像|图像更新|api)", text, re.I
        ):
            return False
        if not event.is_master:
            await reply("此操作需要主人权限。")
            return True
        if text.lower() == "#喵喵api":
            receipt = json.loads(
                (self.root / "runtime-receipt.json").read_text(encoding="utf-8")
            )
            health = await self.engine.request("health", {})
            await reply(
                f"喵喵内核：{receipt['source_commit'][:8]}\n计算服务：{'正常' if health.get('protocol') == 1 else '异常'}\n来源文件：{receipt['copied_files']}\n账号接口按游戏及本人登录查询。私有喵 API token 不通过明文 HTTP 状态接口发送。"
            )
            return True
        if self.lock.locked():
            await reply("已有更新正在进行。")
            return True
        async with self.lock:
            await reply("正在从固定来源准备更新并核对。")
            try:
                result = (
                    await self.update_resources()
                    if "图像" in text
                    else await self.update_kernel(force="强制" in text)
                )
                await reply(result)
            except (ValueError, RuntimeError, TimeoutError, OSError) as error:
                LOG.warning(
                    "Miao update stopped: %s", str(error)
                )  # Errors here contain only fixed sources and owned relative filenames.
                await reply(
                    "更新没有完成；原版本和用户数据仍保留，请检查更新日志后重试。"
                )
        return True
