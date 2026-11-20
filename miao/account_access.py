"""Explicit game-account associations, public-query grants and owner inspection.

AccountAccess(accounts, gateway).handle(event, reply) records bilateral consent
for a dedicated linked-note command. A grant never shares Cookie material or
permits signing, exporting, deleting or modifying another person's account.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time

from .accounts import actor_key, game_server
from .commands import notes_text

PUBLIC_OPERATIONS = {
    "index",
    "character",
    "characterDetail",
    "avatarInfo",
    "spiralAbyss",
    "role_combat",
    "hard_challenge",
    "hard_challenge_popularity",
}


class AccountAccess:
    """Consent and inspection reuse the existing accounts database transaction."""

    def __init__(self, accounts, gateway):
        self.accounts, self.gateway = accounts, gateway
        self.cleanup = {}
        with sqlite3.connect(accounts.path) as db:
            db.executescript(
                "CREATE TABLE IF NOT EXISTS account_links(owner TEXT,peer TEXT,game TEXT,accepted INTEGER,expires REAL,PRIMARY KEY(owner,peer,game)); CREATE TABLE IF NOT EXISTS public_queries(scope TEXT,game TEXT,uid TEXT,owner TEXT,PRIMARY KEY(scope,game,uid));"
            )

    def public_owner(self, game: str, uid: str, platform: str, bot: str) -> str | None:
        with sqlite3.connect(self.accounts.path) as db:
            row = db.execute(
                "SELECT owner FROM public_queries WHERE scope=? AND game=? AND uid=?",
                (json.dumps([platform, bot]), game, uid),
            ).fetchone()
        return (
            row[0]
            if row
            and json.loads(row[0])[:2] == [platform, bot]
            and self.accounts.credentials(row[0], game, uid)
            else None
        )

    def linked(self, owner: str, peer: str, game: str) -> bool:
        with sqlite3.connect(self.accounts.path) as db:
            row = db.execute(
                "SELECT accepted FROM account_links WHERE accepted=1 AND game=? AND ((owner=? AND peer=?) OR (owner=? AND peer=?))",
                (game, owner, peer, peer, owner),
            ).fetchone()
        return bool(row and row[0])

    async def expired_login(self, owner: dict) -> bool:
        """Require login discovery to fail too; a stale ledger token is insufficient."""
        cookies = self.accounts.credentials(owner["actor"], owner["game"], owner["uid"])
        try:
            client = self.gateway.factory(
                cookies,
                owner["game"],
                owner["uid"],
                game_server(owner["game"], owner["uid"]),
            )
            await client.get_game_accounts()  # Valid ltoken credentials must survive an expired cookie_token or sign-in route.
            return False
        except Exception as error:
            response = getattr(error, "response", {})
            return isinstance(response, dict) and response.get("retcode") in {
                -100,
                -101,
                10001,
            }

    async def handle(self, event, reply) -> bool:
        if not event.text.startswith("#"):
            return False
        text = re.sub(r"^#(?:原神|星铁|绝区零)?", "", event.text).strip()
        link = re.fullmatch(
            r"(账号关联|接受账号关联|解除账号关联|关联便笺)\s+(\d{5,12})", text
        )
        grant = re.fullmatch(r"(开放|关闭)公共查询\s+(\d{8,10})", text)
        owner_command = text in {
            "用户统计",
            "检查失效登录",
            "清理失效登录 确认",
            "公共查询列表",
        }
        if not link and not grant and not owner_command and text != "关联账号":
            return False
        if not event.private:
            await reply("账号关联、公共查询授权和账号管理请在私聊操作。")
            return True
        if (grant or owner_command) and not event.is_master:
            await reply("此操作需要主人权限。")
            return True
        if link:
            operation, user = link.groups()
            if user == event.user_id:
                await reply("无需关联自己的账号。")
                return True
            peer = actor_key(event.platform, event.self_id, user)
            with sqlite3.connect(self.accounts.path) as db:
                if operation == "账号关联":
                    db.execute(
                        "INSERT OR REPLACE INTO account_links VALUES(?,?,?,?,?)",
                        (event.actor, peer, event.game, 0, time.time() + 600),
                    )
                    message = f"关联申请已记录，有效 10 分钟。请对方本人私聊发送同游戏的 #接受账号关联 {event.user_id}。接受后允许双方用 #关联便笺 QQ 互查本游戏便笺；不开放签到、抽卡或修改权限。"
                elif operation == "接受账号关联":
                    row = db.execute(
                        "SELECT expires FROM account_links WHERE owner=? AND peer=? AND game=? AND accepted=0",
                        (peer, event.actor, event.game),
                    ).fetchone()
                    if not row or row[0] < time.time():
                        message = "没有该用户发来的有效关联申请。"
                    else:
                        db.execute(
                            "UPDATE account_links SET accepted=1 WHERE owner=? AND peer=? AND game=?",
                            (peer, event.actor, event.game),
                        )
                        message = "已接受本游戏便笺互查关联；任何一方可用 #解除账号关联 QQ 撤销。"
                elif operation == "解除账号关联":
                    db.execute(
                        "DELETE FROM account_links WHERE game=? AND ((owner=? AND peer=?) OR (owner=? AND peer=?))",
                        (event.game, event.actor, peer, peer, event.actor),
                    )
                    message = "关联已解除，后续查询不再获得对方的账号权限。"
                else:
                    message = None
            if message is not None:
                await reply(message)
                return True
            if not self.linked(event.actor, peer, event.game):
                await reply("双方尚未接受本游戏的便笺互查关联。")
                return True
            selected = self.accounts.selected(peer, event.game)
            if not selected:
                await reply("对方还没有绑定该游戏账号。")
                return True
            result = await self.gateway.query(
                peer, event.game, selected["uid"], "dailyNote"
            )
            if not self.linked(event.actor, peer, event.game):
                await reply("关联已撤销，本次不再展示对方便笺。")
                return True
            await reply(
                notes_text(event.game, selected["uid"], result["data"])
                if result["retcode"] == 0
                else result["message"]
            )
            return True
        scope = json.dumps([event.platform, event.self_id])
        with sqlite3.connect(self.accounts.path) as db:
            if grant:
                operation, uid = grant.groups()
                if operation == "关闭":
                    db.execute(
                        "DELETE FROM public_queries WHERE scope=? AND game=? AND uid=?",
                        (scope, event.game, uid),
                    )
                    message = "该 UID 的公共查询授权已关闭。"
                elif not self.accounts.credentials(event.actor, event.game, uid):
                    message = "只能将你本人已登录的该游戏 UID 设为专用公共查询账号。"
                else:
                    db.execute(
                        "INSERT OR REPLACE INTO public_queries VALUES(?,?,?,?)",
                        (scope, event.game, uid, event.actor),
                    )
                    message = f"已为 {uid} 开放只读角色和战绩查询；不开放便笺、签到、抽卡、养成背包或账号修改。"
            elif text == "用户统计":
                rows = db.execute(
                    "SELECT game,count(*),sum(cookies IS NOT NULL) FROM accounts GROUP BY game"
                ).fetchall()
                message = "\n".join(
                    f"{game}：绑定 {count}，保存登录 {logged}"
                    for game, count, logged in rows
                )
            elif text == "公共查询列表":
                rows = db.execute(
                    "SELECT game,uid FROM public_queries WHERE scope=?", (scope,)
                ).fetchall()
                message = (
                    "\n".join(f"{game} {uid}" for game, uid in rows)
                    or "没有公共查询授权。"
                )
            elif text == "关联账号":
                rows = db.execute(
                    "SELECT owner,peer,game FROM account_links WHERE accepted=1 AND (owner=? OR peer=?)",
                    (event.actor, event.actor),
                ).fetchall()
                message = (
                    "\n".join(
                        f"{game} · QQ {json.loads(peer if owner == event.actor else owner)[2]}"
                        for owner, peer, game in rows
                    )
                    or "没有已接受的关联。"
                )
            else:
                message = None
        if message is not None:
            await reply(message)
            return True
        if text == "检查失效登录":
            expired = []
            for owner in self.accounts.credential_owners():
                if json.loads(owner["actor"])[:2] != [event.platform, event.self_id]:
                    continue  # Never clean another bot instance's credentials.
                result = await self.gateway.query(
                    owner["actor"], owner["game"], owner["uid"], "sign_info"
                )
                if result["retcode"] in {
                    -100,
                    -101,
                    10001,
                } and await self.expired_login(owner):
                    secret = self.accounts.credentials(
                        owner["actor"], owner["game"], owner["uid"]
                    )
                    expired.append(
                        (
                            owner,
                            hashlib.sha256(
                                json.dumps(secret, sort_keys=True).encode()
                            ).hexdigest(),
                        )
                    )
            self.cleanup[event.actor] = (time.monotonic(), expired)
            await reply(
                f"确认失效登录 {len(expired)} 个；风控或网络错误未列入。需要清理时 5 分钟内发送 #清理失效登录 确认，绑定 UID 和历史记录会保留。"
            )
            return True
        stamp, expired = self.cleanup.pop(event.actor, (0, []))
        if time.monotonic() - stamp > 300:
            await reply("检查结果已过期，请先执行 #检查失效登录。")
            return True
        cleared = 0
        with sqlite3.connect(self.accounts.path) as db:
            for owner, digest in expired:
                row = db.execute(
                    "SELECT cookies FROM accounts WHERE actor=? AND game=? AND uid=?",
                    (owner["actor"], owner["game"], owner["uid"]),
                ).fetchone()
                if (
                    not row
                    or not row[0]
                    or hashlib.sha256(
                        json.dumps(json.loads(row[0]), sort_keys=True).encode()
                    ).hexdigest()
                    != digest
                ):
                    continue
                db.execute(
                    "UPDATE accounts SET cookies=NULL WHERE actor=? AND game=? AND uid=?",
                    (owner["actor"], owner["game"], owner["uid"]),
                )
                db.execute(
                    "DELETE FROM record_contexts WHERE actor=? AND game=? AND uid=?",
                    (owner["actor"], owner["game"], owner["uid"]),
                )
                cleared += 1
        await reply(
            f"已清理 {cleared} 个仍然失效且未重新登录的凭据；账号绑定和历史保留。"
        )
        return True
