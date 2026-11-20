"""One help/settings surface for the reviewed Mora and Liangshi add-ons.

``#喵喵帮助`` renders ``help_card.groups`` — the one list both help surfaces read —
and this module only decides who may ask plus the operator bits around the card.
Each entry is a ``(command line, what it answers)`` pair, which is exactly what
``worker/templates/addon-help.html`` prints.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .addon_update import AddonUpdate
from .help_card import groups as HELP
from .messages import Incoming


DEFAULT_PANEL_MODEL = "1"
PRESET_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
REFRESH_PRESET = re.compile(r"^#(?:梁氏|liangshi)?(刷新|重置|初始化|更新)预设面板$")
VERSION_PRESET = re.compile(
    r"^#(?:梁氏|liangshi)?(?:预设(?:面板)?版本|设置预设面板|切换预设面板)\s*(.*)$"
)


def list_preset_models(runtime: Path) -> list[str]:
    """Return whitelist names of preset folders under replace/data."""
    base = (Path(runtime) / "plugins" / "liangshi-calc" / "replace" / "data").resolve()
    if not base.is_dir():
        return []
    names: list[str] = []
    for child in base.iterdir():
        if not child.is_dir() or not PRESET_NAME.fullmatch(child.name):
            continue
        resolved = child.resolve()
        try:
            resolved.relative_to(base)
        except ValueError:
            continue
        if resolved == base:
            continue
        names.append(child.name)
    return sorted(names)


def resolve_panelmodel(requested, available: list[str], default: str = DEFAULT_PANEL_MODEL) -> tuple[str, bool, str]:
    """Resolve a requested preset folder name against directories that exist."""
    raw = "" if requested is None else str(requested).strip()
    fallback = default if default in available else (available[0] if available else default)
    if not PRESET_NAME.fullmatch(raw):
        return fallback, True, "invalid-name"
    if raw not in available:
        return fallback, True, "missing-dir"
    return raw, False, ""


def worker_settings(config) -> dict:
    """Expose only public feature choices, never the complete AstrBot config."""
    mode = str(config.get("calc_mode", "extended"))
    if mode not in {"extended", "complete", "team", "custom"}:
        mode = "extended"
    model = str(config.get("panelmodel", DEFAULT_PANEL_MODEL)).strip() or DEFAULT_PANEL_MODEL
    return {
        "mora_enabled": bool(config.get("mora_enabled", False)),
        "liangshi_enabled": bool(config.get("liangshi_enabled", False)),
        "calc_mode": mode,
        "panelmodel": model,
    }


class Addons:
    """Consolidate upstream help/version/admin aliases into the current plugin."""

    def __init__(self, runtime: Path, config, engine):
        self.root, self.config, self.engine = Path(runtime), config, engine
        self.updates = AddonUpdate(self.root, engine)

    def _list_message(self, current, available: list[str]) -> str:
        if not available:
            return "当前运行目录没有梁氏预设数据。"
        shown = str(current or DEFAULT_PANEL_MODEL)
        return (
            f"当前预设面板版本：{shown}\n"
            f"可用版本：{'、'.join(available)}\n"
            "主人可发送 #梁氏预设版本2 或 #梁氏预设版本li 切换，#刷新预设面板 覆盖写入模拟预设。"
        )

    def _switch_message(self, model: str, fallback: bool, reason: str, available: list[str]) -> str:
        extra = ""
        if fallback:
            extra = (
                "预设名非法，已回退到默认版本"
                if reason == "invalid-name"
                else "预设目录不存在，已回退到默认版本"
            ) + f" {model}。"
        else:
            extra = f"已切换预设面板版本为 {model}。"
        if available:
            extra += f" 可用版本：{'、'.join(available)}。"
        extra += " 发送 #刷新预设面板 会按该版本覆盖写入模拟预设。"
        return extra

    def _refresh_message(self, result) -> str:
        data = result or {}
        if data.get("reason") == "master-required" or data.get("ok") is False and data.get("reason") == "master-required":
            return "刷新预设面板需要主人权限。"
        model = data.get("model") or DEFAULT_PANEL_MODEL
        notice = ""
        if data.get("fallback"):
            notice = (
                "预设名非法，已回退到默认版本"
                if data.get("reason") == "invalid-name"
                else "预设目录不存在，已回退到默认版本"
            ) + f" {model}。"
        copied = int(data.get("copied") or 0)
        if copied:
            body = f"预设面板刷新完成，当前版本 {model}，已写入 {copied} 个模拟面板文件。发送 #预设面板 查看用法。"
        else:
            body = f"当前预设版本 {model} 没有可复制的面板文件。"
        return (notice + body) if notice else body

    async def handle(self, event: Incoming, reply) -> bool:
        text = event.text.strip()
        if await self.updates.handle(event, reply):
            return True
        flags = worker_settings(self.config)
        if not any(
            flags[key] for key in ("mora_enabled", "liangshi_enabled")
        ):
            return False
        # #米游帮助 / #米游功能 不在这里列：messages.game_text 已把它们改写成 #喵喵帮助，
        # 列在集合里也不会命中（两个死分支，2026-11-14 删）。
        if text in {
            "#喵喵帮助",
            "#摩拉帮助",
            "#梁氏帮助",
            "#liangshi帮助",
        }:
            image = await self.engine.request(
                "addon_help",
                {"event": event.worker_payload(), "groups": HELP, "addons": flags},
            )
            await reply(image)
            return True
        if text in {"#米游扩展状态", "#摩拉版本", "#梁氏版本"}:
            path = self.root / "addon-receipt.json"
            if not path.is_file():
                await reply("扩展资源尚未准备完成，现有喵喵功能继续可用。")
                return True
            receipt = json.loads(path.read_text(encoding="utf-8"))
            installed = receipt.get("sources", {})
            lines = ["米游游戏扩展"]
            for key, title, setting in [
                ("mora-plugin", "攻略/配队 Mora", "mora_enabled"),
                ("liangshi-calc", "预设/扩展计算 梁氏", "liangshi_enabled"),
            ]:
                state = (
                    "开启"
                    if self.config.get(setting, False) and key in installed
                    else "关闭/未安装"
                )
                lines.append(f"{title}：{state}")
            lines.extend(
                [
                    "真实群榜使用统一的原喵喵计算；预设、导入与个人组队状态不入真榜。",
                ]
            )
            await reply("\n".join(lines))
            return True
        if text == "#计算反馈":
            await reply(
                "梁氏计算问题可附角色、装备和具体条目反馈：https://gitee.com/liangshi233/liangshi-calc/issues"
            )
            return True
        if flags.get("liangshi_enabled") and REFRESH_PRESET.fullmatch(text):
            if not event.is_master:
                await reply("刷新预设面板需要主人权限。")
                return True
            result = await self.engine.request(
                "liangshi_refresh_presets",
                {"event": event.worker_payload(), "addons": flags},
            )
            await reply(self._refresh_message(result))
            return True
        matched = VERSION_PRESET.fullmatch(text)
        if flags.get("liangshi_enabled") and matched:
            available = list_preset_models(self.root)
            suffix = (matched.group(1) or "").strip()
            if suffix == "":
                await reply(self._list_message(flags.get("panelmodel"), available))
                return True
            if not event.is_master:
                await reply("切换预设面板版本需要主人权限。")
                return True
            model, fallback, reason = resolve_panelmodel(suffix, available)
            save = getattr(self.config, "save_config_async", None)
            if callable(save):
                await save({"panelmodel": model})
            else:
                self.config["panelmodel"] = model
            await reply(self._switch_message(model, fallback, reason, available))
            return True
        return False
