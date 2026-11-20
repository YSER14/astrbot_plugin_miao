"""Export owned histories through native files and acknowledged SL uploads.

The real AstrBot File component passes through the final send guard. Only inside
the transport is its owned temporary path encoded for SnowLuma, so no shared
container path or fabricated message ID is required.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
from pathlib import Path
from uuid import uuid4

from .accounts import Accounts
from .engine import EngineError
from .messages import Incoming
from .wishes import GAME_KEYS, Wishes

LIMIT = 32 * 1024 * 1024
PATTERN = re.compile(
    r"^#(?:原神|星铁|绝区零)?(?P<force>强制)?导出(?:抽卡)?记录(?:json)?(?P<version>v2|v4(?:\.2)?)?(?:\s+(?P<uid>\d{8,10}))?$",
    re.I,
)


def export_directory(root: Path, actor: str) -> Path:
    """Derive an opaque directory from the exact trusted platform/bot/sender key."""
    key = hashlib.sha256(actor.encode()).hexdigest()
    return Path(root).resolve() / "output" / "exports" / key


async def upload_archive(
    bot, incoming: Incoming, root: Path, path: Path, name: str
) -> dict:
    """Send one owned JSON file once and require SnowLuma's actual file receipt."""
    path = Path(path).resolve()
    if (
        not path.is_relative_to(export_directory(root, incoming.actor))
        or not path.is_file()
        or path.suffix != ".json"
    ):
        raise EngineError("Archive does not belong to this sender")
    if path.stat().st_size > LIMIT:
        raise EngineError("Archive exceeds the transfer limit")
    payload = await asyncio.to_thread(path.read_bytes)
    if len(payload) > LIMIT:
        raise EngineError("Archive exceeds the transfer limit")
    filename = re.sub(r"[^\w.\-]", "_", name)[:180]
    if not filename.endswith(".json"):
        raise EngineError("Invalid archive filename")
    parameters = {
        "file": "base64://" + base64.b64encode(payload).decode(),
        "name": filename,
        "self_id": incoming.self_id,
    }
    method = "upload_group_file" if incoming.group_id else "upload_private_file"
    parameters["group_id" if incoming.group_id else "user_id"] = int(
        incoming.group_id or incoming.user_id
    )
    receipt = await bot.call_action(method, **parameters)
    if (
        not isinstance(receipt, dict)
        or receipt.get("status") == "failed"
        or receipt.get("retcode", 0) != 0
    ):
        raise EngineError("Archive upload failed")
    result = receipt.get("data", receipt)
    if not isinstance(result, dict) or not result.get("file_id"):
        raise EngineError("Archive upload receipt is missing")
    return result


class Exports:
    """Serialize one sender's selected account without changing stored history."""

    def __init__(self, accounts: Accounts, wishes: Wishes, root: Path):
        self.accounts = accounts
        self.wishes = wishes
        self.root = Path(root).resolve()

    async def handle(self, incoming: Incoming, reply) -> bool:
        """Preserve the legacy group confirmation and v2/v4 command spellings."""
        match = PATTERN.fullmatch(incoming.text)
        if not match:
            return False
        if incoming.group_id and not match["force"]:
            prefix = {"gs": "#", "sr": "*", "zzz": "%"}[incoming.game]
            await reply(
                f"建议私聊导出；确认要发到本群时，请发送「{prefix}强制导出记录」。"
            )
            return True
        # 导出的文件只装你自己那份抽卡记录；@ 谁都不会换成别人的存档。
        selected = self.accounts.selected(incoming.actor, incoming.game, match["uid"])
        if not selected:
            await reply("请先绑定需要导出的游戏UID；不能导出未绑定或他人的账号。")
            return True
        uid = selected["uid"]
        document = self.wishes.export(incoming.actor, game=incoming.game, uid=uid)
        group = next(iter(document.get(GAME_KEYS[incoming.game], [])), None)
        if not group or not group["list"]:
            await reply("该账号还没有可导出的抽卡记录。")
            return True
        if (match["version"] or "").lower() == "v2":
            if (
                incoming.game == "zzz"
                or (
                    incoming.game == "sr"
                    and any(row["gacha_type"] in {"21", "22"} for row in group["list"])
                )
                or (
                    incoming.game == "gs"
                    and any(row["gacha_type"] == "500" for row in group["list"])
                )
            ):
                await reply("这些卡池无法用旧版格式完整表示，请使用导出记录v4。")
                return True
            info = {
                key: value
                for key, value in document["info"].items()
                if key != "version"
            }
            info.update(
                {
                    "uid": uid,
                    "lang": group["lang"],
                    "region_time_zone": group["timezone"],
                    "srgf_version" if incoming.game == "sr" else "uigf_version": "v1.0"
                    if incoming.game == "sr"
                    else "v2.3",
                }
            )
            document = {"info": info, "list": group["list"]}
        encoded = json.dumps(document, ensure_ascii=False, indent=2).encode()
        if len(encoded) > LIMIT:
            await reply(
                "导出文件超过32MiB，未发送，也未截断记录。请使用终端导出完整档案。"
            )
            return True
        directory = export_directory(self.root, incoming.actor)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{uuid4().hex}.json"
        try:
            with path.open("xb") as stream:
                stream.write(encoded)
            await reply(
                {
                    "type": "file",
                    "file": path.as_uri(),
                    "name": f"uigf-{incoming.game}-{uid}.json",
                }
            )
        finally:
            path.unlink(missing_ok=True)
        return True
