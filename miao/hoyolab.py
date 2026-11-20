"""Adapt the pinned HoYoLab SDK without passing credentials to the JS worker.

Examples:
    gateway = Hoyolab(accounts)
    result = await gateway.query(actor, "gs", uid, "dailyNote", {})

The supported operation table is deliberately closed: worker parameters cannot
choose URLs, replace the account owner, or select another account's Cookie.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable, Mapping

from .accounts import Accounts, game_server
from .challenge import CHALLENGE_CODES, Challenge, ChallengeRequest

QUERY_BUDGET = 40.0  # Leave room inside the worker's 45-second callback deadline.
logger = logging.getLogger(__name__)

RECORDS = {
    "gs": {
        "index": ("index", "GET"),
        "character": ("character/list", "POST"),
        "characterDetail": ("character/detail", "POST"),
        "spiralAbyss": ("spiralAbyss", "GET"),
        "role_combat": ("role_combat", "GET"),
        "hard_challenge": ("hard_challenge", "GET"),
        "hard_challenge_popularity": ("hard_challenge/popularity", "GET"),
        "dailyNote": ("dailyNote", "GET"),
        "basicInfo": ("gcg/basicInfo", "GET"),
        "deckList": ("gcg/deckList", "GET"),
        "avatar_cardList": ("gcg/cardList", "GET"),
        "action_cardList": ("gcg/cardList", "GET"),
    },
    "sr": {
        "index": ("index", "GET"),
        "basicInfo": ("role/basicInfo", "GET"),
        "character": ("avatar/basic", "GET"),
        "avatarInfo": ("avatar/info", "GET"),
        "dailyNote": ("note", "GET"),
        "spiralAbyss": ("challenge", "GET"),
        "challenge_story": ("challenge_story", "GET"),
        "challenge_boss": ("challenge_boss", "GET"),
        "challenge_peak": ("challenge_peak", "GET"),
        "rogue": ("rogue", "GET"),
        "rogue_locust": ("rogue_locust", "GET"),
        "rogue_nous": ("rogue_nous", "GET"),
        "rogue_magic": ("rogue_magic", "GET"),
        "rogue_tourn": ("rogue_tourn", "GET"),
        "grid_fight": ("grid_fight", "GET"),
    },
    "zzz": {
        "index": ("index", "GET"),
        "dailyNote": ("note", "GET"),
        "character": ("avatar/basic", "GET"),
        "avatarInfo": ("avatar/info", "GET"),
        "buddy": ("buddy/info", "GET"),
        "shiyu": ("hadal_info_v2", "GET"),
        "deadly": ("hadal_mem_detail_v2", "GET"),
        "holo": ("holo_boss_detail", "GET"),
        "hollow": ("abyss_abstract", "GET"),
        "lost_void": ("abysss2_abstract", "GET"),
        "exploration": ("exploration_detail", "GET"),
        "tower": ("climbing_tower_detail", "GET"),
        "zenkov": ("zenkov_abstract_info", "GET"),
    },
}

ERRORS = {
    -100: "米游社登录已失效，请重新登录。",
    -101: "米游社登录已失效，请重新登录。",
    10001: "米游社登录已失效，请重新登录。",
    # Official UI separates device/account risk (5003) from a solvable challenge (1034).
    5003: "米游社拒绝了本次设备或安全校验（5003）。登录凭据仍保留，但本次没有取得请求的数据。",
    10102: "该账号未开放对应战绩或实时便笺。",
    10103: "未找到该游戏角色。",
    10104: "该账号未开放对应战绩或实时便笺。",
    1034: "米游社自动安全验证暂未通过，请稍后重试。",
    10035: "米游社自动安全验证暂未通过（10035），请稍后重试。",
    10041: "米游社暂时限制了该账号的访问（10041），请稍后重试；登录凭据仍保留。",
    -5003: "今天已经签到。",
}

# Legacy explicit device headers. Empty values are omitted. A matched device
# pair must come from a real client registration; a public sample is not proof
# of device validity. The official web SDK also registers brand-new browsers,
# so prior gameplay on that device is not a requirement established by evidence.
DEVICE_HEADERS = {
    "x-rpc-device_fp": "",
    "x-rpc-device_id": "",
}


def device_headers() -> dict:
    """Return only the device header pairs that carry a real value."""
    return {key: value for key, value in DEVICE_HEADERS.items() if value}


class IncompleteRoster(ValueError):
    """Reject a partial detail response before the worker updates any profiles."""


def sdk_client(
    cookies: dict,
    game: str,
    uid: str | None,
    server: str,
    *,
    headers: dict | None = None,
):
    """Create the actual pinned SDK client, loading its optional dependency lazily."""
    import genshin

    games = {
        "gs": genshin.Game.GENSHIN,
        "sr": genshin.Game.STARRAIL,
        "zzz": genshin.Game.ZZZ,
    }
    chinese = server in {"cn_gf01", "cn_qd01", "prod_gf_cn", "prod_qd_cn"}
    return genshin.Client(
        cookies,
        game=games[game],
        uid=int(uid) if uid is not None else None,
        region=genshin.Region.CHINESE if chinese else genshin.Region.OVERSEAS,
        lang="zh-cn",
        headers=headers,
    )


def failure(code: int, message: str) -> dict:
    """Return the original Miao response shape without private exception text."""
    return {"retcode": code, "message": message}


def envelope(result) -> dict:
    """Normalize one SDK result into the Miao reply shape."""
    if hasattr(result, "model_dump"):
        result = result.model_dump(mode="json")
    elif hasattr(result, "_asdict"):
        result = result._asdict()
    if not isinstance(result, (Mapping, list, type(None))):
        raise ValueError("Unexpected SDK result")
    return {"retcode": 0, "data": result or {}}


def positive_id(value) -> int:
    """Validate numeric character IDs before constructing an upstream payload."""
    if (
        isinstance(value, bool)
        or not str(value).isdigit()
        or not 0 < int(value) < 1_000_000_000
    ):
        raise ValueError("Invalid character ID")
    return int(value)


def record_payload(game: str, uid: str, operation: str, data: dict) -> dict:
    """Project supplied arguments onto the supported record API contract."""
    payload = {"role_id": int(uid), "server": game_server(game, uid)}
    if game == "zzz" and operation in {
        "deadly",
        "holo",
        "lost_void",
        "exploration",
        "tower",
        "zenkov",
    }:
        payload = {
            "uid": int(uid),
            "region": game_server(game, uid),
        }  # These official endpoints use the newer identity contract.
        if operation in {"tower", "zenkov"}:
            payload["lang"] = "zh-cn"
    if operation in {
        "spiralAbyss",
        "challenge_story",
        "challenge_boss",
        "challenge_peak",
        "shiyu",
        "deadly",
        "holo",
    }:
        schedule = int(
            data.get("schedule_type", 3 if operation == "challenge_peak" else 1)
        )
        if schedule not in ({1, 3} if operation == "challenge_peak" else {1, 2}):
            raise ValueError("Invalid schedule")
        payload["schedule_type"] = schedule
    if game == "sr" and operation.startswith("rogue"):
        payload.update(
            need_detail="true", schedule_type=int(data.get("schedule_type", 3))
        )
        if payload["schedule_type"] not in {1, 2, 3}:
            raise ValueError("Invalid universe period")
    if game == "sr" and operation in {
        "spiralAbyss",
        "challenge_story",
        "challenge_boss",
    }:
        payload["need_all"] = (
            "true"  # Include floor and formation details, not just the summary.
        )
    if operation in {"role_combat", "hard_challenge"}:
        payload["need_detail"] = "true" if data.get("need_detail", True) else "false"
    if operation == "characterDetail":
        ids = data.get("character_ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 200:
            raise ValueError("Invalid character IDs")
        payload["character_ids"] = [positive_id(value) for value in ids]
    if operation == "avatar_cardList":
        payload.update(
            limit=999,
            offset=0,
            need_avatar="true",
            need_action="false",
            need_stats="true",
        )
    if operation == "action_cardList":
        payload.update(
            limit=999,
            offset=0,
            need_avatar="false",
            need_action="true",
            need_stats="true",
        )
    if operation == "avatarInfo":
        if game == "sr":
            payload["need_wiki"] = "true"
        elif game == "zzz":
            ids = data.get("id_list")
            if not isinstance(ids, list) or not 1 <= len(ids) <= 100:
                raise ValueError("Invalid agent IDs")
            payload["id_list[]"] = [positive_id(value) for value in ids]
    return payload


class Hoyolab:
    """Authorize each request using the immutable sender and selected game UID."""

    def __init__(
        self,
        accounts: Accounts,
        *,
        factory: Callable = sdk_client,
        timeout: float = 25,
        challenge: Challenge | None = None,
        records=None,
    ):
        self.accounts = accounts
        self.factory = factory
        self.timeout = timeout
        # Automatic 1034 recovery is on by default; tests and offline callers can
        # pass a Challenge with a stub runner, or False-like object to disable it.
        self.challenge = Challenge() if challenge is None else challenge
        # 幽境群榜的落库口：三条入口（原生文字 / 上游出图 / 公共授权）都走 query()，
        # 所以只在网关这里登记一次，业务层不用各自再写一遍。None 表示不记账。
        self.records = records

    async def verify_credentials(
        self, actor: str, game: str, uid: str, cookies: dict
    ) -> dict:
        """Store a Cookie only after the service reports this exact owned account.

        Raises:
            ValueError: If login failed or the returned account does not match.
        """
        server = game_server(game, uid)
        if (
            not cookies
            or len(json.dumps(cookies)) > 32_768
            or not all(
                isinstance(key, str) and isinstance(value, str)
                for key, value in cookies.items()
            )
        ):
            raise ValueError("Invalid login data")
        try:
            async with asyncio.timeout(self.timeout):
                client = self.factory(cookies, game, uid, server)
                found = await client.get_game_accounts()
        except Exception:
            raise ValueError("Login could not be verified") from None
        game_names = {"gs": "genshin", "sr": "hkrpg", "zzz": "nap"}
        matched = next(
            (
                item
                for item in found
                if str(item.uid) == uid
                and item.server == server
                and getattr(item.game, "value", item.game) == game_names[game]
            ),
            None,
        )
        if matched is None:
            raise ValueError("Login does not own the selected game account")
        self.accounts.put_credentials(actor, game, uid, cookies)
        return {"game": game, "uid": uid, "server": server, "verified": True}

    async def bind_login(
        self, actor: str, game: str, cookies: dict, preferred_uid: str | None = None
    ) -> dict | None:
        """Discover and bind supported CN roles from a confirmed QR login.

        Args:
            actor: Trusted sender who owns the QR session.
            game: Command game, used only for an optional UID selection preference.
            cookies: Credentials returned by the confirmed QR login.
            preferred_uid: Optional default preference, never proof of ownership.

        Returns:
            Public binding metadata and selected UIDs, or None when no supported
            CN roles exist. Existing bindings are retained in either case.

        Raises:
            ValueError: If login data or the authenticated role lookup fails.
        """
        if (
            game not in RECORDS
            or not cookies
            or len(json.dumps(cookies)) > 32_768
            or not all(
                isinstance(key, str) and isinstance(value, str)
                for key, value in cookies.items()
            )
        ):
            raise ValueError("Invalid login data")
        try:
            async with asyncio.timeout(self.timeout):
                client = self.factory(
                    cookies, game, None, "cn_gf01" if game == "gs" else "prod_gf_cn"
                )
                found = await client.get_game_accounts()
        except Exception:
            raise ValueError("Login accounts could not be discovered") from None
        games = {"genshin": "gs", "hkrpg": "sr", "nap": "zzz"}
        discovered = {}
        for item in found:
            kind = games.get(getattr(item.game, "value", item.game))
            if kind is None or item.server not in {
                "cn_gf01",
                "cn_qd01",
                "prod_gf_cn",
                "prod_qd_cn",
            }:
                continue
            uid = str(item.uid)
            if game_server(kind, uid) != item.server:
                raise ValueError("Login account region does not match its UID")
            discovered[(kind, uid)] = {
                "game": kind,
                "uid": uid,
                "server": item.server,
                "level": int(getattr(item, "level", 0)),
            }
        if not discovered:
            return None
        roles = list(discovered.values())
        defaults = {}
        for kind in sorted({role["game"] for role in roles}):
            candidates = [role for role in roles if role["game"] == kind]
            # Match the SDK's default policy: select the highest-level role.
            selected = max(candidates, key=lambda role: role["level"])
            if kind == game and (kind, preferred_uid) in discovered:
                selected = discovered[(kind, preferred_uid)]
            defaults[kind] = selected["uid"]
        self.accounts.put_login(actor, cookies, roles, defaults)
        return {"accounts": roles, "defaults": defaults}

    async def prepare_login_devices(
        self, actor: str, roles: list[dict], *, registrar=None
    ) -> list[dict]:
        """Register the login's CN Miyoushe devices without changing credentials.

        Existing matched devices are reused. A successful record or an explicit
        challenge confirms registration; other failures never fabricate a device.
        """
        from .record_device import register_device

        results, registered = [], None
        for role in roles:
            game, uid = role["game"], role["uid"]
            if game_server(game, uid) not in {
                "cn_gf01",
                "cn_qd01",
                "prod_gf_cn",
                "prod_qd_cn",
            }:
                continue
            if self.accounts.record_context(actor, game, uid):
                results.append({"uid": uid, "state": "retained"})
                continue
            cookies = self.accounts.credentials(actor, game, uid)
            if not cookies:
                results.append({"uid": uid, "state": "failed", "retcode": -100})
                continue  # Never register a device for a role without this actor's login.
            try:
                async with asyncio.timeout(self.timeout):
                    headers = self.accounts.request_context(actor, game, uid)
                    if not headers:
                        if registered is None:
                            registered = self.accounts.check_record_context(
                                await (registrar or register_device)()
                            )
                        headers = registered
                    client = self.factory(
                        cookies, game, uid, game_server(game, uid), headers=headers
                    )
                    code, count = 0, None
                    try:
                        payload = await self._query(
                            client,
                            game,
                            uid,
                            "character" if game == "gs" else "dailyNote",
                            {},
                        )
                        if game == "gs":
                            ids = [positive_id(row["id"]) for row in payload["list"]]
                            if not ids or len(ids) != len(set(ids)):
                                raise IncompleteRoster()
                            count = len(ids)
                    except asyncio.CancelledError:
                        raise
                    except Exception as error:
                        response = getattr(error, "response", {})
                        code = (
                            response.get("retcode", -1)
                            if isinstance(response, Mapping)
                            else -1
                        )
                    if self.accounts.credentials(actor, game, uid) != cookies:
                        results.append({"uid": uid, "state": "login_changed"})
                        continue
                    if code == 0 or code in CHALLENGE_CODES:
                        self.accounts.put_record_context(actor, game, uid, headers)
                        results.append(
                            {
                                "uid": uid,
                                "state": "registered"
                                if code == 0
                                else "verification_required",
                                "retcode": code,
                                "characters": count,
                            }
                        )
                    else:
                        results.append({"uid": uid, "state": "failed", "retcode": code})
            except asyncio.CancelledError:
                raise
            except Exception as error:
                results.append(
                    {
                        "uid": uid,
                        "state": "failed",
                        "retcode": -3 if isinstance(error, TimeoutError) else -1,
                    }
                )
        return results

    async def query(
        self, actor: str, game: str, uid: str, operation: str, data: dict | None = None
    ) -> dict:
        """Execute one allowlisted operation and return the raw Miao envelope.

        No SDK exception, raw HTTP body, or Cookie is returned through RPC.
        """
        client = None
        headers: dict = {}
        cookies: dict = {}
        observed: dict[str, ChallengeRequest] = {}
        original_hook = None
        deadline = asyncio.get_running_loop().time() + QUERY_BUDGET
        try:
            server = game_server(game, uid)
            if (
                not isinstance(data or {}, dict)
                or len(json.dumps(data or {})) > 131_072
            ):
                raise ValueError("Invalid operation data")
            data = data or {}
            supported = operation in RECORDS[game] or operation in {
                "ys_ledger",
                "sign",
                "sign_info",
            }
            supported |= game == "gs" and operation in {
                "detail",
                "avatarSkill",
                "compute",
            }
            supported |= game == "sr" and operation in {"detail", "compute"}
            supported |= game == "zzz" and operation == "threshold"
            supported |= game == "gs" and operation in {"blueprint", "furnishings"}
            if not supported:
                return failure(-2, "此游戏尚未接入该查询类型。")
            cookies = self.accounts.credentials(actor, game, uid)
            if not cookies:
                return failure(
                    -100,
                    "此查询需要该账号本人的米游社登录；公开UID绑定不包含登录权限。",
                )
            async with asyncio.timeout(
                min(
                    self.timeout, max(0.0, deadline - asyncio.get_running_loop().time())
                )
            ):
                # The SDK overwrites per-request app/UA defaults. Its constructor
                # headers are applied last, preserving the registered context.
                headers = self.accounts.request_context(actor, game, uid)
                client = self.factory(
                    cookies,
                    game,
                    uid,
                    server,
                    **({"headers": headers} if headers else {}),
                )
                key = f"{actor}|{game}|{uid}|{hashlib.sha256(json.dumps(cookies, sort_keys=True).encode()).hexdigest()}"
                if self.challenge and operation != "sign":
                    self.challenge.apply_cached(client, key)
                original_hook = getattr(client, "_request_hook", None)
                if original_hook is not None:

                    async def remember_request(
                        method, url, *, params=None, data=None, **kwargs
                    ):
                        observed["request"] = ChallengeRequest(
                            str(url),
                            str(method).upper(),
                            dict(data) if data is not None else None,
                            dict(params) if params is not None else None,
                            dict(kwargs.get("headers") or {}),
                        )  # Keep only this authorized client's exact current SDK request.
                        await original_hook(
                            method, url, params=params, data=data, **kwargs
                        )

                    client._request_hook = remember_request
                result = await self._query(client, game, uid, operation, data)
                packet = envelope(result)
            self._remember_hard_challenge(actor, game, uid, operation, packet)
            return packet
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if isinstance(exc, IncompleteRoster):
                return failure(
                    -4,
                    "米游社没有返回完整的角色详情，本次未更新全量面板，保留已有缓存。",
                )
            response = getattr(exc, "response", {})
            code = response.get("retcode") if isinstance(response, Mapping) else None
            daily = (
                (str(exc.gt), str(exc.challenge))
                if operation == "sign"
                and getattr(exc, "gt", None)
                and getattr(exc, "challenge", None)
                else None
            )  # The SDK's DailyGeetestTriggered can carry retcode=0 plus an embedded risk result.
            if (code in CHALLENGE_CODES or daily) and client is not None and cookies:
                # One automatic attempt: solve the device challenge, then retry.
                # Any failure inside keeps the original 1034 message below.
                retried = await self._retry_after_challenge(
                    client,
                    actor,
                    game,
                    uid,
                    operation,
                    data,
                    headers or {},
                    cookies,
                    request=observed.get("request"),
                    daily=daily,
                    deadline=deadline,
                )
                if retried is not None:
                    return retried
                if daily:
                    return failure(1034, ERRORS[1034])
            if isinstance(code, int) and code in ERRORS:
                if code in {-100, -101, 10001} and operation == "ys_ledger":
                    return failure(
                        code,
                        "账本使用的授权票据已失效；战绩登录、账号绑定和历史仍保留，请重新扫码补齐账本授权。",
                    )
                return failure(code, ERRORS[code])
            if isinstance(exc, TimeoutError):
                return failure(-3, "米游社查询超时，请稍后重试。")
            return failure(-1, "米游社查询失败，请检查账号状态或稍后重试。")
        finally:
            if client is not None and original_hook is not None:
                client._request_hook = original_hook  # Do not retain closures or private arguments after completion.

    def _remember_hard_challenge(
        self, actor: str, game: str, uid: str, operation: str, packet: dict
    ) -> None:
        """Keep one successful 幽境 reply for the group board.

        The group board never asks the service anything itself: it only re-ranks
        what an owner already fetched, so an account joins the board the moment
        it runs ``#幽境`` once. A storage failure must not fail the query.
        """
        if self.records is None or operation != "hard_challenge":
            return
        if not isinstance(packet, dict) or packet.get("retcode") != 0:
            return
        try:
            self.records.save(actor, game, uid, packet.get("data") or {})
        except Exception as error:  # noqa: BLE001 - 记不下来也不能把这次查询搞挂
            logger.warning(
                "Miao hard challenge record was not saved: %s", type(error).__name__
            )

    async def _retry_after_challenge(
        self,
        client,
        actor: str,
        game: str,
        uid: str,
        operation: str,
        data: dict | None,
        headers: dict,
        cookies: dict,
        *,
        request: ChallengeRequest | None = None,
        daily: tuple[str, str] | None = None,
        deadline: float | None = None,
    ) -> dict | None:
        """Solve the 1034 challenge and rerun the same query, or None on failure."""
        if not self.challenge or (
            operation not in RECORDS[game] and request is None and daily is None
        ):
            return None
        if operation == "sign" and daily is None:
            return None  # Never probe a mutating sign endpoint; its embedded proof has a dedicated SDK protocol.
        if game_server(game, uid) not in {
            "cn_gf01",
            "cn_qd01",
            "prod_gf_cn",
            "prod_qd_cn",
        }:
            return None  # The overseas MMT protocol differs from this registered CN-device flow.
        key = f"{actor}|{game}|{uid}|{hashlib.sha256(json.dumps(cookies, sort_keys=True).encode()).hexdigest()}"
        try:
            async with asyncio.timeout_at(
                deadline or asyncio.get_running_loop().time() + QUERY_BUDGET
            ):
                if daily:
                    return (
                        envelope(None)
                        if await self.challenge.recover_daily(client, *daily, key)
                        else None
                    )
                endpoint, method = RECORDS[game].get(operation, ("", "GET"))
                payload = (
                    record_payload(game, uid, operation, data or {})
                    if request is None
                    else {}
                )
                recovered = await self.challenge.recover(
                    client,
                    cookies,
                    headers,
                    uid,
                    endpoint,
                    method,
                    payload,
                    key,
                    game=game,
                    request=request,
                )
                if not recovered:
                    return None
                return envelope(await self._query(client, game, uid, operation, data))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.challenge.invalidate(client, key, failed=True)
            logger.warning(
                "Miao automatic verification retry failed; game=%s operation=%s error=%s",
                game,
                operation,
                type(error).__name__,
            )
            response = getattr(error, "response", {})
            code = response.get("retcode") if isinstance(response, Mapping) else None
            if isinstance(code, int) and code in ERRORS:
                if code in {-100, -101, 10001} and operation == "ys_ledger":
                    return failure(
                        code,
                        "账本使用的授权票据已失效；战绩登录、账号绑定和历史仍保留，请重新扫码补齐账本授权。",
                    )
                return failure(code, ERRORS[code])
            return None

    async def verify_record_context(
        self, actor: str, game: str, uid: str, headers: dict
    ) -> dict:
        """Verify the full roster before saving an administrator's device context.

        Args:
            actor: Trusted credential owner.
            game: Currently only the verified CN Genshin contract is supported.
            uid: This owner's selected game UID.
            headers: Registered device pair and matching client identity.

        Returns:
            Counts of successfully retrieved characters and details, with no IDs.

        Raises:
            ValueError: If ownership, context, region, or complete-roster checks fail.
        """
        headers = self.accounts.check_record_context(headers)
        server = game_server(game, uid)
        cookies = self.accounts.credentials(actor, game, uid)
        if game != "gs" or server not in {"cn_gf01", "cn_qd01"} or not cookies:
            raise ValueError("Record context requires an owned CN Genshin login")
        try:
            async with asyncio.timeout(self.timeout):
                client = self.factory(cookies, game, uid, server, headers=headers)
                roster = await self._query(client, game, uid, "character", {})
                ids = [positive_id(row["id"]) for row in roster["list"]]
                details = await self._query(
                    client, game, uid, "characterDetail", {"character_ids": ids}
                )
        except Exception:
            raise ValueError(
                "Full roster could not verify the device context"
            ) from None
        if self.accounts.credentials(actor, game, uid) != cookies:
            raise ValueError("Login changed while verifying the device context")
        self.accounts.put_record_context(actor, game, uid, headers)
        return {"characters": len(ids), "details": len(details["list"])}

    async def _query(self, client, game: str, uid: str, operation: str, data: dict):
        if game == "zzz" and operation == "threshold":
            return await client.get_threshold_simulation(
                uid=int(uid), previous=data.get("schedule_type") == 2, raw=True
            )  # SDK resolves the live period ID and response version.
        if game == "gs" and operation in {"blueprint", "furnishings"}:
            code = str(data.get("code", ""))
            if not code.isdigit() or not 1 <= len(code) <= 20:
                raise ValueError("Invalid replica code")
            region = game_server(
                game, uid
            )  # The selected account owns the region choice.
            if operation == "blueprint":
                return {
                    "furnishings": [
                        item.model_dump(mode="json")
                        for item in await client.get_teapot_replica_blueprint(
                            int(code), region=region
                        )
                    ]
                }
            return (
                await client.furnishings_calculator()
                .with_replica(int(code), region=region)
                .calculate()
            )
        if game == "gs" and operation == "characterDetail":
            payload = record_payload(game, uid, operation, data)
            requested = list(dict.fromkeys(payload["character_ids"]))
            collected, merged = {}, None
            for offset in range(0, len(requested), 20):
                batch = requested[offset : offset + 20]
                extra = device_headers()
                result = await client.request_game_record(
                    "character/detail",
                    method="POST",
                    data={**payload, "character_ids": batch},
                    **({"headers": extra} if extra else {}),
                )
                rows = result.get("list") if isinstance(result, Mapping) else None
                if not isinstance(rows, list) or any(
                    not isinstance(row, Mapping) for row in rows
                ):
                    raise IncompleteRoster()
                # Raw detail DTOs keep identity under base; SDK model parsing
                # flattens that field, but the worker consumes the original DTO.
                returned = {
                    str(row.get("base", {}).get("id")): row
                    for row in rows
                    if isinstance(row.get("base"), Mapping)
                }
                if set(returned) != {str(value) for value in batch} or len(
                    returned
                ) != len(rows):
                    raise IncompleteRoster()
                if merged is None:
                    merged = dict(result)
                collected.update(returned)
            return {**merged, "list": [collected[str(value)] for value in requested]}
        if operation in RECORDS[game]:
            endpoint, method = RECORDS[game][operation]
            payload = record_payload(game, uid, operation, data)
            extra = device_headers()
            return await client.request_game_record(
                endpoint,
                method=method,
                **({"headers": extra} if extra else {}),
                **({"data": payload} if method == "POST" else {"params": payload}),
            )
        if operation == "ys_ledger":
            month = data.get("month")
            if month is not None and (
                not str(month).isdigit() or len(str(month)) not in {1, 2, 6}
            ):
                raise ValueError("Invalid ledger month")
            if game == "zzz":
                host = (
                    "https://api-takumi.mihoyo.com"
                    if game_server(game, uid) == "prod_gf_cn"
                    else "https://sg-public-api.hoyolab.com"
                )
                return await client.request_hoyolab(
                    host + "/event/nap_ledger/month_info",
                    params={
                        "uid": int(uid),
                        "region": game_server(game, uid),
                        "month": str(month) if month else "",
                    },
                )  # The pinned SDK's NAP_LEDGER route is overseas-only; keep CN credentials on the domestic route.
            return await client.request_ledger(int(uid), month=month)
        if operation == "sign":
            return await client.claim_daily_reward(
                reward=False
            )  # Reward-list failures must never repeat an accepted sign request.
        if operation == "sign_info":
            return await client.get_reward_info()
        if game == "sr" and operation in {"detail", "compute"}:
            host = (
                "https://api-takumi.miyoushe.com"
                if game_server(game, uid) in {"prod_gf_cn", "prod_qd_cn"}
                else "https://sg-public-api.hoyolab.com"
            )
            if operation == "detail":
                tab = data.get("tab_from", "TabOwned")
                if tab not in {"TabOwned", "TabAll"}:
                    raise ValueError("Invalid calculator tab")
                return await client.request_hoyolab(
                    host + "/event/rpgcalc/avatar/detail",
                    method="GET",
                    params={
                        "game": "hkrpg",
                        "lang": "zh-cn",
                        "item_id": positive_id(data.get("avatar_id")),
                        "tab_from": tab,
                        "change_target_level": 0,
                        "uid": uid,
                        "region": game_server(game, uid),
                    },
                )
            body = starrail_compute_payload(
                data.get("body"), uid, game_server(game, uid)
            )
            return await client.request_hoyolab(
                host + "/event/rpgcalc/compute",
                method="POST",
                params={"game": "hkrpg"},
                data=body,
            )
        if operation == "detail":
            return await client.request_calculator(
                "sync/avatar/detail",
                method="GET",
                params={
                    "uid": uid,
                    "region": game_server(game, uid),
                    "avatar_id": positive_id(data.get("avatar_id")),
                },
            )
        if operation == "avatarSkill":
            return await client.request_calculator(
                "avatarSkill/list",
                method="GET",
                params={"avatar_id": positive_id(data.get("avatar_id"))},
            )
        if operation == "compute":
            body = data.get("body")
            if (
                not isinstance(body, dict)
                or not isinstance(body.get("items"), list)
                or not 1 <= len(body["items"]) <= 100
            ):
                raise ValueError("Invalid calculator items")
            body = {
                "items": body["items"],
                "uid": uid,
                "region": game_server(game, uid),
            }
            return await client.request_calculator(
                "batch_compute", api_version=3, data=body
            )
        raise ValueError("Unsupported operation")


def starrail_compute_payload(body, uid: str, server: str) -> dict:
    """Project rpgcalc inputs and inject the trusted selected role context.

    The modern calculator supplies UID and region for inventory context. Neither
    can be replaced by the worker's body. Genshin batch items and URLs are removed.
    """
    if not isinstance(body, dict) or not isinstance(body.get("avatar"), dict):
        raise ValueError("Invalid Star Rail calculator body")

    def item(source, maximum, minimum=1):
        if not isinstance(source, dict):
            raise ValueError("Invalid calculator item")
        current, target = source.get("cur_level"), source.get("target_level")
        if (
            type(current) is not int
            or type(target) is not int
            or not minimum <= current <= target <= maximum
        ):
            raise ValueError("Invalid calculator levels")
        return {
            "item_id": positive_id(source.get("item_id")),
            "cur_level": current,
            "target_level": target,
        }

    skills = body.get("skill_list", [])
    if not isinstance(skills, list) or len(skills) > 100:
        raise ValueError("Invalid calculator skills")
    result = {
        "game": "hkrpg",
        "uid": uid,
        "region": server,
        "avatar": item(body["avatar"], 80),
        "skill_list": [item(skill, 15, 0) for skill in skills],
    }
    if "equipment" in body:
        result["equipment"] = item(body["equipment"], 80)
    return result
