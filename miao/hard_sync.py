"""幽境战绩自动补齐：谁发排名，就按已绑定名单把有登录的账号拉一遍。

以前要本人发一次 `#幽境` 才会进本群榜，群里想看榜得挨个催。现在发 `#幽境排名`
时，`Commands` 先把本群已绑定、存过米游社登录的账号交给这里，按节流和限量拉一遍；
网关拿到回包就自动落库（`Hoyolab._remember_hard_challenge`），出榜时这些人已经在上面。

只有本人登录才能读 `hard_challenge`（私有战绩接口），所以这里从不借别人的 Cookie：
每个账号用的就是它自己存下的那份。公开 UID 绑定（没有登录）在上游一律回 -100，
所以 `owners()` 先把它们剔掉，一次请求都不发。

调用示例::

    sync = HardSync(gateway, store, accounts, hour=5, minute=7)
    due = sync.pending(bindings, platform="aiocqhttp", bot="10001")  # 这次要补几个
    tally = await sync.fill(bindings, platform="aiocqhttp", bot="10001")
    tally = await sync.refresh_all()          # 每日全量，按 credentials 枚举
    sync.start()                              # 每天一次（面板里打开 auto_hard_rank）
    await sync.close()

为什么和 `hard_rank.py` 分开：那边只存数据、算排名，一个请求都不发；谁该被问、
多久问一次、一次问几个，是「补齐」这件事，单独一个文件接手者才找得到。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .accounts import Accounts, actor_key
from .hard_rank import HardRank
from .hoyolab import Hoyolab

LOG = logging.getLogger(__name__)
LOCAL = ZoneInfo("Asia/Shanghai")

# 同一账号半小时内只读一次：连发几条排名不该反复请求米游社。
FRESH_SECONDS = 1800
# 一条命令最多补 8 个：再多，发命令的人就要干等十几秒才能看到榜。
ASK_LIMIT = 8
# 同时 4 路，各用各的 CK，和这 4 个人自己发 #幽境 是同样性质的请求。
CONCURRENCY = 4
# 单账号超时就跳过，用已有快照出榜；不能因为一个人卡住整条命令。
ASK_TIMEOUT = 8.0


class HardSync:
    """Fill the group board from every logged-in binding, slowly and rarely."""

    def __init__(
        self,
        gateway: Hoyolab,
        store: HardRank,
        accounts: Accounts,
        *,
        hour: int = 5,
        minute: int = 7,
        fresh_seconds: float = FRESH_SECONDS,
        limit: int = ASK_LIMIT,
        concurrency: int = CONCURRENCY,
        timeout: float = ASK_TIMEOUT,
    ):
        self.gateway = gateway
        self.store = store
        self.accounts = accounts
        self.hour = hour % 24
        self.minute = minute % 60
        self.fresh_seconds = fresh_seconds
        self.limit = limit
        self.concurrency = max(1, concurrency)
        self.timeout = timeout
        self.task: asyncio.Task | None = None
        self.stopping = False

    # --- 名单 ---

    @staticmethod
    def owners(bindings: list[dict], platform: str, bot: str) -> list[dict]:
        """Turn verified member bindings into accounts worth asking.

        Args:
            bindings: ``for_members`` output for the current group (``qq``,
                ``uid``, ``has_credentials``).
            platform: Trusted platform instance of the original group event.
            bot: Receiving bot identity.

        Returns:
            One ``{actor, game, uid}`` per logged-in binding, deduplicated. Public
            UID bindings are dropped here: they cannot answer a private 幽境 query.
        """
        seen, owners = set(), []
        for binding in bindings:
            if not binding.get("has_credentials"):
                continue                                     # 没登录读不到战绩，别白问
            qq = str(binding.get("qq") or "").strip()
            uid = str(binding.get("uid") or "").strip()
            if not qq or not uid:
                continue
            owner = {"actor": actor_key(platform, bot, qq), "game": "gs", "uid": uid}
            key = (owner["actor"], uid)
            if key in seen:
                continue                                     # 同一个人绑了两个 UID 才各算一次
            seen.add(key)
            owners.append(owner)
        return owners

    def pending(self, bindings: list[dict], *, platform: str, bot: str) -> list[dict]:
        """Return the accounts this command would ask right now (no network)."""
        return self.store.due(
            self.owners(bindings, platform, bot),
            fresh_seconds=self.fresh_seconds,
            limit=self.limit,
        )

    # --- 拉取 ---

    async def fill(
        self, bindings: list[dict], *, platform: str, bot: str, limit: int | None = None
    ) -> dict:
        """Ask up to ``limit`` stale accounts of this group; never raises.

        Args:
            bindings: The group's verified bindings, straight from the roster.
            platform: Trusted platform instance of the original group event.
            bot: Receiving bot identity.
            limit: Override for one call; ``None`` keeps the configured cap.

        Returns:
            ``{due, done, failed}`` counts. ``due`` is what this call actually
            tried, not how many accounts the group has.
        """
        owners = self.owners(bindings, platform, bot)
        return await self._ask(owners, self.limit if limit is None else limit)

    async def refresh_all(self) -> dict:
        """Ask every logged-in Genshin binding once, whoever is in which group."""
        owners = [
            {"actor": owner["actor"], "game": owner["game"], "uid": owner["uid"]}
            for owner in self.accounts.credential_owners()
            if owner["game"] == "gs"
        ]
        return await self._ask(owners, limit=None)

    async def _ask(self, owners: list[dict], limit: int | None) -> dict:
        """Ask the stale ones concurrently; the gateway stores each successful hit."""
        due = self.store.due(
            owners, fresh_seconds=self.fresh_seconds, limit=limit
        )
        tally = {"due": len(due), "done": 0, "failed": 0}
        if not due:
            return tally
        gate = asyncio.Semaphore(self.concurrency)           # 限并发，别把米游社当靶子

        async def one(owner: dict) -> None:
            async with gate:
                if await self._pull(owner):
                    tally["done"] += 1
                else:
                    tally["failed"] += 1

        await asyncio.gather(*(one(owner) for owner in due))
        LOG.info(
            "Miao hard challenge fill: due=%s done=%s failed=%s",
            tally["due"],
            tally["done"],
            tally["failed"],
        )
        return tally

    async def _pull(self, owner: dict) -> bool:
        """Ask once with the owner's own login; a failure only skips that account."""
        try:
            packet = await asyncio.wait_for(
                self.gateway.query(
                    owner["actor"], owner["game"], owner["uid"], "hard_challenge"
                ),
                self.timeout,
            )
        except TimeoutError:
            return False                                     # 超时的跳过，榜照常出
        except Exception:
            LOG.warning("Miao hard challenge fill failed for one account; it retries next time")
            return False
        return isinstance(packet, dict) and packet.get("retcode") == 0

    # --- 每日一次（可选） ---

    def start(self):
        """Start the single timer; repeated calls never create a second one."""
        if self.task is None or self.task.done():
            self.stopping = False
            self.task = asyncio.get_running_loop().create_task(self._loop())

    async def close(self):
        """Cancel and await the timer; stored records are kept."""
        self.stopping = True
        task, self.task = self.task, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _loop(self):
        while not self.stopping:
            try:
                await asyncio.sleep(self._seconds_until_next())
                if self.stopping:
                    return
                await self.refresh_all()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.warning("Miao hard challenge refresh round failed; it retries tomorrow")

    def _seconds_until_next(self, now: datetime | None = None) -> float:
        """Seconds until the next local run time, always positive."""
        now = now or datetime.now(LOCAL)
        target = now.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return (target - now).total_seconds()
