"""AstrBot owns Miao events and permissions; the worker owns game computation.

The development plugin is disabled by default. Prepare its owned runtime before
enabling a specific test scope. No login, QQ send, or background task runs merely
because this module is imported.
"""

from __future__ import annotations

import re
import sys
import time
from itertools import groupby
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from astrbot.api import AstrBotConfig, logger, sp
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, StarTools, register
from astrbot.core.star.session_plugin_manager import SessionPluginManager

from .miao.account_access import PUBLIC_OPERATIONS, AccountAccess
from .miao.accounts import Accounts, actor_key, game_server
from .miao.addons import Addons, worker_settings
from .miao.chronicle import Chronicle
from .miao.commands import Commands
from .miao.databackup import DataBackup
from .miao.delivery import send_reply
from .miao.engine import (
    Engine,
    EngineError,
    install_log_redaction,
    remove_log_redaction,
)
from .miao.exports import Exports, upload_archive
from .miao import gacha_probability
from .miao.game_tools import GameTools
from .miao.global_rank import GlobalRank
from .miao.growth import Growth
from .miao.guides import Guides
from .miao.hard_rank import HardRank
from .miao.hard_sync import HardSync
from .miao.hoyolab import Hoyolab
from .miao.ledger import LedgerCollect
from .miao.login import Logins
from .miao.maintenance import Maintenance
from .miao.messages import (
    Incoming,
    game_chain,
    mask_chain,
    mask_known,
    miao_segments,
    single_challenge,
)
from .miao.news import News
from .miao.notify import Targets
from .miao.rankings import Rankings, qq_avatar_url
from .miao.records import Records
from .miao.settings import (
    CHAT_ALIASES,
    CHAT_TOGGLES,
    OFF_WORDS,
    SWITCH_TITLES,
    config_schema,
)
from .miao.simulation import Simulation
from .miao.subscriptions import Subscriptions
from .miao.tasks import SignIn
from .miao.wishes import Wishes

NAME = "astrbot_plugin_miao"

# 命令末尾用户输入的**那一个**账号 id：`#面板123456789`、`#星铁抽卡记录 123456789`。
# 只取这一个参数，不重扫正文里的 9/10 位数字——正文由 mask_chain 按绑定表打码，
# 盲扫会把 QQ 号、消息 id、时间戳和文件名一起改坏（第二轮的老问题）。
COMMAND_UID = re.compile(r"(?<![0-9])(\d{9,10})\s*$")

# 「@ 了别人也能读的那几项」：面板族，加上剧诗与幽境出图要用的取数。
# 名单只在这里定义一次：往这里加一项，等于允许群里用被 @ 的那个人自己的 CK 读这一项，
# 所以抽卡记录、便笺、签到这类只属于本人的查询一律不在名单里。
MENTION_READS = frozenset(
    {
        "character",
        "characterDetail",
        "avatarInfo",
        "hard_challenge",
        "hard_challenge_popularity",
        "role_combat",
    }
)


def command_uid(text: str) -> str:
    """Return the one account id the user typed at the end of a command.

    Args:
        text: The original plain command text (``Incoming.text``).

    Returns:
        The trailing 9/10 digit id, or ``""`` when the command names none.
    """
    match = COMMAND_UID.search(str(text or ""))
    return match.group(1) if match else ""


def mask_command_uid(chain, text):
    """Mask that one typed id in the outgoing text, bound or not.

    ``mask_chain`` 只知道绑定表里的 id；命令却可以点名一个本机从未绑定的 id
    （查别人的角色、删一个已经解绑的本地面板）。那几处回执原先照原样打印 id：
    删面板成功回执、面板查无数据、抽卡记录的 UID 行、角色查询失败，以及把
    ``#删除面板<id>`` 原样打出来的按钮回退文字。这里复用同一个 walker 再跑一遍，
    只多认这一个 id；查询、缓存键和导出文件名仍旧拿原始 id。

    Args:
        chain: ``MessageChain`` already masked with the known bindings.
        text: The original plain command text (``Incoming.text``).

    Returns:
        The same chain, with that one id masked wherever it is display text.
    """
    uid = command_uid(text)  # 命令没带 id 就一点不动
    return mask_chain(chain, [uid]) if uid else chain


@register(NAME, "sombe", "喵喵与米哈游游戏功能迁移（开发版，默认关闭）", "0.2.0-dev1")
class MiaoPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.root = None
        self.accounts = None
        self.wishes = None
        self.engine = None
        self.gateway = None
        self.hard_sync = None
        self.commands = None
        self.addons = None
        self.logins = None
        self.signins = None
        self.targets = None
        self.ledgers = None
        self.backups = None
        self.subscriptions = None
        self.events: dict[str, tuple[AstrMessageEvent, Incoming]] = {}
        self.forward_refs: dict[str, set[str]] = {}

    async def initialize(self):
        """Open only this plugin's data; start no worker when disabled."""
        # 打码在 enabled 判断之前挂：关着的插件也会在导入配置、读库时打出凭据。
        install_log_redaction(__package__ or NAME)
        if not self.config.get("enabled", False):
            return
        data = StarTools.get_data_dir(NAME)
        # Optional pinned SDK installed with `--no-deps --target <data>/vendor`.
        # Keeping genshin off the image's site-packages means a plugin install or a
        # container rebuild cannot quietly change AstrBot's own shared dependencies.
        vendor = data / "vendor"
        if vendor.is_dir() and str(vendor) not in sys.path:
            sys.path.insert(0, str(vendor))
        self.root = Path(self.config.get("runtime_root") or data / "runtime").resolve()
        self.rankings = Rankings(self.root)
        self.accounts = Accounts(data / "accounts.sqlite3")
        # 幽境群榜：数据存本地，缺的由 hard_sync 用各账号自己的登录去补。
        self.hard_rank = HardRank(data / "hard_challenge.sqlite3")
        self.gateway = Hoyolab(self.accounts, records=self.hard_rank)
        # 补齐全靠各账号自己的登录：发 #幽境排名 时把本群已绑定的人拉一遍，
        # 所以入榜看的是「绑定并登录过」，不必本人再发 #幽境 才出现在榜上。
        self.hard_sync = HardSync(
            self.gateway,
            self.hard_rank,
            self.accounts,
            hour=int(
                5
                if self.config.get("hard_rank_hour") is None
                else self.config.get("hard_rank_hour")
            ),
            minute=int(
                7
                if self.config.get("hard_rank_minute") is None
                else self.config.get("hard_rank_minute")
            ),
        )
        self.wishes = Wishes(data / "wishes.sqlite3")
        # Timers have no event, so the owner's own private session is remembered.
        self.targets = Targets(data / "notify.json")
        self.signins = SignIn(
            self.accounts,
            self.gateway,
            data / "signins.sqlite3",
            hour=int(self.config.get("sign_hour") or 0),
            minute=int(self.config.get("sign_minute") or 0),
            notify=self.notify_owner,
            notify_daily=bool(self.config.get("notify_daily", False)),
        )
        self.commands = Commands(self.accounts, self.gateway, self.wishes, self.signins)
        # 群榜先把本群已绑定账号补齐，再读本地快照；面板里关掉开关后立刻不再接管。
        self.commands.hard_rank = self.hard_rank
        self.commands.hard_sync = self.hard_sync
        self.commands.hard_rank_gate = lambda: bool(self.config.get("hard_rank", True))
        raw_minute = self.config.get("ledger_minute")
        self.ledgers = LedgerCollect(
            self.accounts,
            self.gateway,
            data / "ledger.sqlite3",
            hour=int(self.config.get("ledger_hour") or 0),
            minute=int(17 if raw_minute is None else raw_minute),
        )
        self.commands.ledgers = self.ledgers.store
        self.commands.switches = self.switch_rows
        self.logins = Logins(self.accounts, self.gateway, self.root / "output")
        self.engine = Engine(
            self.root,
            node=self.config.get("node_executable") or "node",
            callback=self.callback,
        )
        self.commands.engine = self.engine  # Daily-note cards share the same renderer.
        self.addons = Addons(self.root, self.config, self.engine)
        self.commands.growth = Growth(self.accounts, self.gateway, self.engine)
        self.commands.battle_images = (
            True  # Route complete battle cards through the original Miao templates.
        )
        self.chronicle = Chronicle(
            self.accounts, self.gateway, self.engine
        )  # Additional games share the same credentials and renderer.
        self.maintenance = Maintenance(
            self.root, self.engine
        )  # Updates replace only the kernel after a separate preparation succeeds.
        self.records = Records(self.accounts, self.wishes, self.gateway, self.engine)
        self.exports = Exports(self.accounts, self.wishes, self.root)
        self.news = News()
        self.guides = Guides(data / "guide_prefs.sqlite3")
        self.account_access = AccountAccess(self.accounts, self.gateway)
        self.game_tools = GameTools(self.accounts, self.gateway, self.engine)
        self.global_rank = GlobalRank(self.engine, self.accounts)
        self.simulation = Simulation(data / "simulations.sqlite3", self.engine)
        self.subscriptions = Subscriptions(
            self.accounts,
            self.gateway,
            data / "subscriptions.sqlite3",
            self.send_subscription,
        )
        self.subscriptions.start()  # Empty subscriptions perform no network requests or deliveries.
        # Timers have no event, so arm the delivery target from the sole logged-in
        # owner when no real message has been captured yet.
        logger.info(
            "Miao push target: %s",
            self.targets.ensure(self.accounts.credential_owners()) or "none yet",
        )
        # Signing mutates the owner's account, so it only ever starts when asked.
        if self.config.get("auto_sign", False):
            self.signins.start()
        # Collection only reads, but it still runs on a timer, so it is opt-in.
        if self.config.get("auto_ledger", False):
            self.ledgers.start()
        # 每日把已登录账号的幽境战绩拉一遍；排名关掉时补了也没人看，所以两个开关都要开。
        if self.config.get("auto_hard_rank", False) and self.config.get("hard_rank", True):
            self.hard_sync.start()
        # The 2026-11-01 incident deleted the only real login with no data backup
        # to fall back on, so this one is unconditional: it protects user data and
        # switching it off has no benefit.
        self.backups = DataBackup(
            data,
            hour=int(self.config.get("backup_hour") or 4),
            minute=int(
                17
                if self.config.get("backup_minute") is None
                else self.config.get("backup_minute")
            ),
        )
        self.backups.start()

    def switch_rows(self) -> list[dict]:
        """Describe the chat-changeable switches without exposing other settings."""
        return [
            {
                "key": key,
                "title": title,
                "value": bool(self.config.get(key, False)),
            }
            for key, title in SWITCH_TITLES.items()
        ]

    async def notify_owner(self, text: str) -> bool:
        """Deliver one message to the stored owner session; False when unroutable."""
        target = self.targets.load() if self.targets else None
        text = mask_known(text, self.accounts.known_uids())   # 定时提醒也走同一套显示打码
        if not target or not text:
            return False
        try:
            return bool(
                await self.context.send_message(target, MessageChain().message(text))
            )
        except Exception:
            logger.warning("Miao owner notification could not be delivered")
            return False

    async def send_subscription(self, target: dict, text: str) -> bool:
        """Advance a reminder only after OneBot returns a real message receipt."""
        text = mask_known(text, self.accounts.known_uids())   # 推送正文同样只打已知账号 id
        if not self.config.get("enabled", False):
            return False
        if (
            target["group"]
            and not self.config.get("all_groups", False)
            and target["group"] not in self.config.get("groups", [])
        ):
            return False
        for platform in self.context.platform_manager.platform_insts:
            if platform.meta().id != target["platform"]:
                continue
            client = platform.get_client()
            group = target["group"]
            result = await client.call_action(
                "send_group_msg" if group else "send_private_msg",
                self_id=target["bot"],
                **(
                    {"group_id": int(group)}
                    if group
                    else {"user_id": int(target["user"])}
                ),
                message=[{"type": "text", "data": {"text": text}}],
            )
            body = result.get("data", result) if isinstance(result, dict) else {}
            return bool(body.get("message_id")) and result.get("retcode", 0) == 0
        return False

    async def allowed(self, event, incoming: Incoming) -> bool:
        """Apply session, scope, whitelist and silence gates before game handling."""
        if not self.config.get("enabled") or incoming.user_id == incoming.self_id:
            return False
        if incoming.private:
            if not self.config.get("all_private_users", False):
                gate = self.context.get_registered_star("astrbot_plugin_private_gate")
                if gate and gate.activated and not incoming.is_master:
                    return False
                if not incoming.is_master and incoming.user_id not in self.config.get(
                    "private_users", []
                ):
                    return False
            # Recognized game commands stop propagation in receive(). Unhandled
            # private chat still reaches the existing PrivateGate afterwards.
        elif not self.config.get(
            "all_groups"
        ) and incoming.group_id not in self.config.get("groups", []):
            return False
        origin = event.unified_msg_origin
        cfg = self.context.get_config(origin)
        settings = cfg.get("platform_settings", {})
        white = settings.get("id_whitelist", [])
        bypass = incoming.is_master and settings.get(
            "wl_ignore_admin_on_friend"
            if incoming.private
            else "wl_ignore_admin_on_group"
        )
        if (
            settings.get("enable_id_white_list")
            and white
            and not bypass
            and incoming.group_id not in white
            and origin not in white
        ):
            return False
        service = await sp.get_async(
            scope="umo", scope_id=origin, key="session_service_config", default={}
        )
        if service.get(
            "session_enabled"
        ) is False or not await SessionPluginManager.is_plugin_enabled_for_session(
            origin, NAME
        ):
            return False
        wake = self.context.get_registered_star("astrbot_plugin_wakepro")
        if wake and wake.activated and wake.star_cls:
            if {origin, incoming.user_id, incoming.group_id} & set(
                wake.star_cls.cfg.global_blacklist
            ):
                return False
            state = (
                wake.module.StateManager._groups.get(incoming.group_id)
                if wake.module
                else None
            )
            member = state.members.get(incoming.user_id) if state else None
            if state and (
                state.shutup_until > time.time()
                or (member and member.silence_until > time.time())
            ):
                return False
        return True

    @filter.event_message_type(filter.EventMessageType.ALL, priority=100002)
    async def receive(self, event: AstrMessageEvent):
        """Claim only known game messages before automatic wake or merge handlers."""
        if event.get_platform_name() != "aiocqhttp" or self.engine is None:
            return
        incoming = Incoming.from_event(event)
        try:
            if not await self.allowed(event, incoming):
                return
            if incoming.event_type not in {"message", "poke"}:
                return
            if incoming.event_type == "poke" and incoming.target_id != incoming.self_id:
                return
            self.events[incoming.token] = (event, incoming)
            # Only the owner's own private chat becomes the background target.
            if incoming.is_master and incoming.private and self.targets:
                self.targets.save(
                    Targets.private(event.get_platform_id(), incoming.user_id)
                )

            async def notify_login(message):
                if not await self.allowed(event, incoming):
                    raise EngineError("Login destination is no longer permitted")
                return await self.send(
                    event, incoming, message, quote=not incoming.private
                )

            async def retract_login_qr(message_id):
                result = await event.bot.call_action(
                    "delete_msg", message_id=message_id, self_id=incoming.self_id
                )
                # OneBot's successful delete action may return null data.
                if result is not None and (
                    not isinstance(result, dict)
                    or result.get("status") == "failed"
                    or result.get("retcode", 0) != 0
                ):
                    raise EngineError("QR message withdrawal failed")

            if incoming.text == "#推送测试" and incoming.is_master:
                target = self.targets.load() if self.targets else None
                sent = await self.notify_owner("这是推送测试消息。")
                if sent:
                    message = "推送测试已发到你的私聊。"
                elif target:
                    message = f"目标已记下（{target}），但平台没有接受这次发送。"
                else:
                    message = "还没有投递目标：先私聊我发一条消息，我才会记住往哪儿推。"
                await self.send(event, incoming, message)
                event.stop_event()
                return
            if await self.logins.handle(
                incoming, notify_login, retract=retract_login_qr
            ):
                event.stop_event()
                return
            if await self.maintenance.handle(
                incoming, lambda message: self.send(event, incoming, message)
            ):
                event.stop_event()
                return
            if getattr(self, "addons", None) and await self.addons.handle(
                incoming, lambda message: self.send(event, incoming, message)
            ):
                event.stop_event()
                return
            if await self.account_access.handle(
                incoming, lambda message: self.send(event, incoming, message)
            ):
                event.stop_event()
                return
            # 全服榜和抽卡计算先接管自己的指令，避免交给群榜或模拟抽卡。
            async def reply_planning(message):
                return await self.send(event, incoming, message)

            if await gacha_probability.handle(incoming, reply_planning):
                event.stop_event()
                return
            global_rank = getattr(self, "global_rank", None)
            if global_rank and await global_rank.handle(incoming, reply_planning):
                event.stop_event()
                return
            if await self.simulation.handle(
                incoming, lambda message: self.send(event, incoming, message)
            ):
                event.stop_event()
                return
            if await self.game_tools.handle(
                incoming, lambda message: self.send(event, incoming, message)
            ):
                event.stop_event()
                return
            if await self.subscriptions.handle(
                incoming, lambda message: self.send(event, incoming, message)
            ):
                event.stop_event()
                return
            if await self.news.handle(
                incoming, lambda message: self.send(event, incoming, message)
            ):
                event.stop_event()
                return
            if await self.guides.handle(
                incoming, lambda message: self.send(event, incoming, message)
            ):
                event.stop_event()
                return
            if await self.exports.handle(
                incoming, lambda message: self.send(event, incoming, message)
            ):
                event.stop_event()
                return
            if await self.records.handle(
                incoming,
                lambda message: self.send(event, incoming, message),
                lambda method, **params: event.bot.call_action(
                    method, self_id=incoming.self_id, **params
                ),
            ):
                event.stop_event()
                return
            if await self.chronicle.handle(
                incoming, lambda message: self.send(event, incoming, message)
            ):
                event.stop_event()
                return
            if await self.commands.handle(
                incoming,
                lambda message: self.send(event, incoming, message),
                roster=lambda: self.group_roster(event, incoming),
            ):
                event.stop_event()
                return
            if incoming.text == "#喵喵开发状态":
                if incoming.is_master:
                    await self.send(
                        event,
                        incoming,
                        "当前内核与功能请查 #喵喵api；新增玩法与工具请查 #原生功能。接口成功、卡片生成和真实 QQ 交互分别验收，详见 2026-11-06 实施记录。",
                    )
                    event.stop_event()
                return
            # Native account/login commands above work without the Node runtime.
            # Without this guard every other message would try to start a worker
            # that was never prepared and log a warning for each one.
            if not (self.engine.root / "bridge" / "main.mjs").is_file():
                return
            payload = incoming.worker_payload()
            # 幽境只报单人成绩：上游按「取较优」挑模式，这里把裸命令补成显式单人。
            payload["text"] = single_challenge(payload.get("text") or "")
            result = await self.engine.request(
                "dispatch",
                {
                    "event": payload,
                    "bare_help": bool(self.config.get("bare_help", False)),
                    "addons": worker_settings(self.config),
                },
            )
            if result.get("handled"):
                if result.get("rank_summary"):
                    logger.info("Miao group ranking: %s", result["rank_summary"])
                event.stop_event()
        except (EngineError, TimeoutError):
            # Never echo an upstream exception or claim a failed operation succeeded.
            logger.warning("Miao request failed or timed out")
            if (
                incoming.group_id
                and incoming.text.startswith("#")
                and any(word in incoming.text for word in ("排名", "排行", "最强"))
            ):
                event.stop_event()
                await self.send(event, incoming, "群排名暂不可用，请稍后重试。")
                return
            if incoming.text.startswith("#喵喵") or Growth.matches(incoming):
                event.stop_event()
                await self.send(
                    event, incoming, "喵喵运行环境暂不可用，请检查开发状态。"
                )
        finally:
            self.events.pop(incoming.token, None)
            self.forward_refs.pop(incoming.token, None)

    async def send(self, event, incoming: Incoming, payload, *, quote: bool = False):
        """Preserve game output and capture the real OneBot send receipt.

        Returns:
            The protocol response, including a real message_id when available.
        """
        chain = game_chain(payload, self.root)
        # 所有原生文字（commands / account_access / paylog / login …）都从这里出去，
        # 所以显示打码只在这一个边界做一次，不用在每个格式化点各写一遍。
        chain = mask_chain(chain, self.accounts.known_uids())
        # 绑定表不知道的 id 也要打码：命令末尾那一个参数就是本次请求要查/要删的 id。
        chain = mask_command_uid(chain, incoming.text)
        if not chain.chain:
            return {}
        if quote and incoming.message_id:
            from astrbot.api.message_components import Reply

            chain.chain.insert(0, Reply(id=incoming.message_id))
        response = {}

        async def transport(checked):
            nonlocal response
            from astrbot.api.message_components import File, Node, Nodes
            from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
                AiocqhttpMessageEvent,
            )

            target = (
                {"group_id": int(incoming.group_id)}
                if incoming.group_id
                else {"user_id": int(incoming.user_id)}
            )
            for forward, batch in groupby(
                checked.chain,
                key=lambda component: (
                    "file"
                    if isinstance(component, File)
                    else isinstance(component, (Node, Nodes))
                ),
            ):
                components = list(batch)
                if forward == "file":
                    for component in components:
                        path = Path(url2pathname(urlparse(component.file).path))
                        response = await upload_archive(
                            event.bot, incoming, self.root, path, component.name
                        )
                        event.set_extra(
                            "xiaoye_delivery_seq",
                            event.get_extra("xiaoye_delivery_seq", 0) + 1,
                        )
                    continue
                if forward:
                    segments = []
                    for component in components:
                        nodes = (
                            component.nodes
                            if isinstance(component, Nodes)
                            else [component]
                        )
                        segments.extend([await node.to_dict() for node in nodes])
                else:
                    segments = await AiocqhttpMessageEvent._parse_onebot_json(
                        checked.derive(components)
                    )
                if not segments:
                    continue
                method = (
                    (
                        "send_group_forward_msg"
                        if incoming.group_id
                        else "send_private_forward_msg"
                    )
                    if forward
                    else ("send_group_msg" if incoming.group_id else "send_private_msg")
                )
                receipt = await event.bot.call_action(
                    method,
                    **target,
                    self_id=incoming.self_id,
                    **({"messages": segments} if forward else {"message": segments}),
                )
                if (
                    not isinstance(receipt, dict)
                    or receipt.get("status") == "failed"
                    or receipt.get("retcode", 0) != 0
                ):
                    raise EngineError("Game output was not delivered")
                response = receipt.get("data", receipt)
                if not isinstance(response, dict) or not response.get("message_id"):
                    raise EngineError("Game delivery receipt is missing")
                event.set_extra(
                    "xiaoye_delivery_seq", event.get_extra("xiaoye_delivery_seq", 0) + 1
                )

        # Final project guards inspect real text/media; game pages skip CHAT compression.
        sent = await send_reply(event, chain, transport)
        if sent is False:
            raise EngineError("Game result was suppressed")
        return response or {}

    async def group_members(self, event, incoming: Incoming, game: str) -> dict:
        """List verified group members, their bindings and their display names.

        ``get_group_member_list`` is asked once per original event and cached on
        it, so the paged panel ranking and the 幽境 board share one platform call.
        Membership is always the platform's own answer: a stored binding alone
        never authorizes appearing in a group board.
        """
        key = "miao_group_members:" + game
        cached = event.get_extra(key)
        if cached is not None:
            return cached
        if not incoming.group_id:
            raise EngineError("Group command requires an original group event")
        raw = await event.bot.call_action(
            "get_group_member_list",
            group_id=int(incoming.group_id),
            self_id=incoming.self_id,
        )
        members = raw.get("data", raw) if isinstance(raw, dict) else raw
        if not isinstance(members, list):
            raise EngineError("Group membership is unavailable")
        names, users = {}, set()
        for member in members:
            if not isinstance(member, dict):
                continue
            user = str(member.get("user_id", ""))
            if not user.isdigit():
                continue
            users.add(user)
            names[user] = str(member.get("card") or member.get("nickname") or "").strip()
        if incoming.user_id not in users:
            raise EngineError("Sender is no longer a group member")
        bindings = self.accounts.for_members(
            incoming.platform, incoming.self_id, users, game
        )
        roster = [{**binding, "name": names.get(str(binding["qq"]), "")} for binding in bindings]
        payload = {"bindings": bindings, "roster": roster}
        event.set_extra(key, payload)
        return payload

    async def group_roster(self, event, incoming: Incoming) -> list[dict]:
        """Native commands get the same verified list, with the group card name."""
        payload = await self.group_members(event, incoming, "gs")
        return payload["roster"]

    async def callback(self, method: str, params: dict):
        """Resolve a worker call against its original trusted event only."""
        pair = self.events.get(params.get("event_key"))
        if pair is None:
            raise EngineError("Original event is no longer active")
        event, incoming = pair
        if not await self.allowed(event, incoming):
            raise EngineError("Original event is no longer permitted")
        if method == "panel_global_rank":
            char_id = params.get("char_id")
            if incoming.game != "gs" or type(char_id) is not int or not 10000000 <= char_id < 20000000:
                return []
            # 普通面板只查匿名分布。只有本人的面板才可展示本人主动查询过的名次。
            uid = "" if incoming.mentioned_user() else str(params.get("uid") or "")
            return await self.global_rank.panel(char_id, incoming.actor, uid)
        if method == "send":
            return await self.send(
                event, incoming, params.get("message"), quote=bool(params.get("quote"))
            )
        if method == "account_info":
            game = params.get("game", incoming.game)
            target_user = str(params.get("target_user") or incoming.user_id)
            if target_user != incoming.user_id and target_user not in incoming.mentions:
                raise EngineError(
                    "Query target was not addressed in the original message"
                )
            actor = actor_key(incoming.platform, incoming.self_id, target_user)
            uid = params.get("uid")
            bound = self.accounts.selected(actor, game, str(uid) if uid else None)
            uid = str(uid or (bound or {}).get("uid") or "")
            if not uid:
                return None
            game_server(game, uid)
            own = target_user == incoming.user_id
            public = self.account_access.public_owner(
                game, uid, incoming.platform, incoming.self_id
            )
            return {
                "uid": uid,
                "own": own and not public,
                # The credential that matters belongs to whoever owns this actor:
                # your own CK when you ask for yourself, theirs when you @ them.
                "has_credentials": bool(
                    self.accounts.credentials(actor, game, uid) or public
                ),
            }
        if method == "account_uids":
            # 本次请求已知的绑定账号：发送者自己的，加上这条消息 @ 的那个人。
            # 只回 uid/game/是否保存登录，不带任何凭据。worker 用它们做显示打码，
            # 也把用户复制回来的打码 id（如 120***789）还原成真实 id 再匹配指令。
            target_user = str(params.get("target_user") or incoming.user_id)
            if target_user != incoming.user_id and target_user not in incoming.mentions:
                raise EngineError(
                    "Query target was not addressed in the original message"
                )
            actors = [incoming.actor]
            if target_user != incoming.user_id:
                actors.append(
                    actor_key(incoming.platform, incoming.self_id, target_user)
                )
            seen, uids = set(), []
            for actor in actors:
                for entry in self.accounts.list(actor):
                    key = (entry["game"], entry["uid"])
                    if key in seen:
                        continue
                    seen.add(key)
                    uids.append(
                        {
                            "game": entry["game"],
                            "uid": entry["uid"],
                            "has_credentials": bool(entry["has_credentials"]),
                        }
                    )
            return {"uids": uids}
        if method == "game_api":
            target_user = str(params.get("target_user") or incoming.user_id)
            if target_user != incoming.user_id:
                if target_user not in incoming.mentions:
                    raise EngineError(
                        "Query target was not addressed in the original message"
                    )
                # 两处已写明的例外：面板族，和剧诗 / 幽境那张图要的取数。都只用
                # **被 @ 的那个人**自己的 CK 读 ta 自己的数据；抽卡记录、便笺、签到等仍只认发送者。
                if params.get("type") not in MENTION_READS:
                    return {"retcode": -100, "message": "此查询需要账号本人操作。"}
                actor = actor_key(incoming.platform, incoming.self_id, target_user)
            else:
                actor = incoming.actor
            if str(params.get("type") or "") in PUBLIC_OPERATIONS:
                public = self.account_access.public_owner(
                    params.get("game", incoming.game),
                    str(params.get("uid") or ""),
                    incoming.platform,
                    incoming.self_id,
                )
                if public and not self.accounts.credentials(
                    actor,
                    params.get("game", incoming.game),
                    str(params.get("uid") or ""),
                ):
                    actor = public  # Only a dedicated grant lends credentials for its exact UID and read allowlist.
            return await self.gateway.query(
                actor,
                params.get("game", incoming.game),
                str(params.get("uid") or ""),
                str(params.get("type") or ""),
                params.get("data"),
            )
        if method == "group_rank_profiles":
            game = params.get("game", incoming.game)
            if game not in {"gs", "sr"}:
                raise EngineError("Unsupported ranking game")
            payload = await self.group_members(event, incoming, game)
            return self.rankings.page(
                payload["bindings"],
                platform=incoming.platform,
                bot=incoming.self_id,
                game=game,
                offset=params.get("offset", 0),
            )
        if method == "gacha_sync":
            # Only the sender's own bound accounts; an explicit foreign UID gets nothing.
            game = params.get("game", incoming.game)
            uid = str(params.get("uid") or "")
            bound = {entry["uid"] for entry in self.accounts.list(incoming.actor, game)}
            if not self.wishes or uid not in bound:
                return {"pools": {}}
            return {"pools": self.wishes.pools(incoming.actor, game, uid)}
        if method == "config_read":
            if not incoming.is_master:
                raise EngineError("Owner permission is required")
            schema = config_schema()
            return {
                "schema": schema,
                "values": {key: self.config.get(key) for key in schema},
            }
        if method == "config_write":
            if not incoming.is_master:
                raise EngineError("Owner permission is required")
            parts = str(params.get("text") or "").split()
            key = CHAT_ALIASES.get(parts[0] if parts else "")
            if not key or key not in CHAT_TOGGLES:
                return {
                    "ok": False,
                    "reason": "聊天里只能改开关：启用 / 全部群 / 全部私聊 / 帮助别名 / 自动签到 / 签到推送 / 账本采集。其余请用面板。",
                }
            value = not (len(parts) > 1 and parts[1].lower() in OFF_WORDS)
            await self.config.save_config_async({key: value})
            # A saved flag alone changes nothing; the timer has to follow it.
            if key == "auto_sign" and self.signins:
                if value:
                    self.signins.start()
                else:
                    await self.signins.close()
            if key == "auto_ledger" and self.ledgers:
                if value:
                    self.ledgers.start()
                else:
                    await self.ledgers.close()
            logger.info("Miao switch changed by owner: %s=%s", key, value)
            return {"ok": True, "key": key, "value": value}
        if method == "admin":
            if not incoming.is_master:
                raise EngineError("Owner permission is required")
            raise EngineError(
                "Management must use the original authorized message handler"
            )
        if method == "get_reply":
            # No quote means the handler still runs; it reports its own "no image" hint.
            if not incoming.reply_id:
                return {"message": []}
            raw = await event.bot.call_action(
                "get_msg", message_id=incoming.reply_id, self_id=incoming.self_id
            )
            raw = raw.get("data", raw)
            if incoming.group_id:
                if str(raw.get("group_id") or "") != incoming.group_id:
                    raise EngineError("Quoted message belongs to another conversation")
            elif str(
                raw.get("user_id") or raw.get("sender", {}).get("user_id") or ""
            ) not in {incoming.user_id, incoming.self_id}:
                raise EngineError("Quoted message belongs to another sender")
            segments = miao_segments(raw.get("message"))
            self.forward_refs.setdefault(incoming.token, set()).update(
                segment["id"] for segment in segments if segment["type"] == "forward"
            )
            return {
                "message_id": str(raw.get("message_id", incoming.reply_id)),
                "message": segments,
            }
        if method == "get_forward":
            ident = str(params.get("id") or "")
            if ident not in self.forward_refs.get(incoming.token, set()):
                raise EngineError("Forward was not present in the quoted message")
            raw = await event.bot.call_action(
                "get_forward_msg", id=ident, self_id=incoming.self_id
            )
            raw = raw.get("data", raw)
            return [
                {"message": miao_segments(node.get("content", node.get("message", [])))}
                for node in raw.get("messages", [])[:100]
            ]
        if method == "avatar_url":
            url = qq_avatar_url(str(params.get("user_id") or ""))
            if not url:
                raise EngineError("Invalid avatar account")
            return url
        if method == "group_members" and incoming.group_id:
            return await event.bot.call_action(
                "get_group_member_list",
                group_id=int(incoming.group_id),
                self_id=incoming.self_id,
            )
        raise EngineError("Worker callback is not connected")

    async def terminate(self):
        """Cancel child work on unload without touching existing QQ services."""
        if self.subscriptions:
            await self.subscriptions.close()
            self.subscriptions = None
        if self.signins:
            await self.signins.close()
            self.signins = None
        if self.ledgers:
            await self.ledgers.close()
            self.ledgers = None
        if self.hard_sync:
            await self.hard_sync.close()
            self.hard_sync = None
        if self.backups:
            await self.backups.close()
            self.backups = None
        if self.logins:
            await self.logins.close()
            self.logins = None
        if self.engine:
            await self.engine.close()
            self.engine = None
        self.events.clear()
        self.forward_refs.clear()
        # 子进程和定时器都停了才摘 Filter：卸载过程中的收尾日志同样要打码。
        remove_log_redaction()
