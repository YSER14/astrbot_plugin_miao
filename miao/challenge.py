"""Recover from Miyoushe 1034 by solving the geetest challenge automatically.

A 1034 means this account/device has to pass one icon-click verification before
private record APIs answer again. The recognizer needs cv2, scipy and ddddocr,
which must not be imported into the bot process, so it runs as a short-lived
subprocess (``solver/solve_captcha.py``). This module only orchestrates:

1. Re-send the failing endpoint once to read ``x-trace-id`` (1034 is expected).
2. ``createVerification`` with that trace and the endpoint path.
3. Solve the captcha in the subprocess.
4. ``verifyVerification`` to turn the validate token into a trusted device.
5. Tell the caller to retry its original request.

Recovery keeps the game's own official request path, game identifier and device
context. A different error is never mistaken for an accepted probe.

Concurrent 1034s are serialized per account, and a solved account is considered
trusted for ``ttl`` seconds; a failed solve backs off for ``backoff`` seconds so
a broken captcha cannot turn into a request storm.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

HOST = "https://api-takumi-record.mihoyo.com/game_record/app"
CHALLENGE_GAME = "2"
RECORD_BASES = {
    "gs": f"{HOST}/genshin/api",
    "sr": f"{HOST}/hkrpg/api",
    "zzz": "https://api-takumi-record.mihoyo.com/event/game_record_zzz/api/zzz",
}
CHALLENGE_GAMES = {
    "gs": "2",
    "sr": "6",
    "zzz": "8",
}  # SDK game IDs; never infer them from a UID.
CHALLENGE_CODES = {
    1034,
    10035,
}  # 10041 is an account access restriction; 5003 is a device rejection.
VERIFIED_TTL = 300.0
FAILURE_BACKOFF = 120.0
SOLVER_TIMEOUT = 35.0
REQUEST_PREFIXES = {
    "api-takumi-record.mihoyo.com": (
        "/game_record/app/",
        "/event/game_record_zzz/api/zzz/",
    ),
    "api-takumi.mihoyo.com": (
        "/event/e20200928calculate/",
        "/event/rpgcalc/",
        "/event/srledger/",
        "/event/nap_ledger/",
        "/event/luna/",
    ),
    "api-takumi.miyoushe.com": ("/event/rpgcalc/",),
    "hk4e-api.mihoyo.com": ("/event/ys_ledger/",),
}  # Only fixed domestic services already exposed by the authenticated gateway.


@dataclass(frozen=True)
class SolvedProof:
    """The solver may refresh the challenge while obtaining its validate token."""

    validate: str
    challenge: str


@dataclass(frozen=True)
class ChallengeRequest:
    """Keep the SDK's exact request in memory for a context-preserving probe.

    Attributes:
        url: Fixed official SDK URL, never a chat-supplied verification URL.
        method: HTTP method observed immediately before the rejected request.
        body: Original JSON body, including a failed batch or dynamic period ID.
        params: Original query parameters, retaining the selected game's identity.
        headers: Original request headers; these are never written to logs.
    """

    url: str
    method: str
    body: dict | None
    params: dict | None
    headers: dict


def dynamic_secret(body, query) -> str:
    """Sign one record request. Imported lazily so offline tests need no SDK."""
    from genshin.utility.ds import generate_cn_dynamic_secret

    return generate_cn_dynamic_secret(body, query)


def _value(response, name: str, default=None):
    """Read ``response.data`` / ``response.headers`` whether SDK-shaped or plain."""
    container = getattr(response, name, None)
    if container is None and isinstance(response, dict):
        container = response.get(name)
    return default if container is None else container


class Challenge:
    """Orchestrate one 1034 recovery; the captcha itself is a subprocess."""

    def __init__(
        self,
        runner: Callable[[str, str], Awaitable[str | SolvedProof | None]] | None = None,
        *,
        ttl: float = VERIFIED_TTL,
        backoff: float = FAILURE_BACKOFF,
        solver_timeout: float = SOLVER_TIMEOUT,
    ):
        self._locks: dict[str, asyncio.Lock] = {}
        self._verified: dict[str, float] = {}
        self._proofs: dict[str, str] = {}
        self._failed: dict[str, float] = {}
        self._runner = runner
        self.ttl = ttl
        self.backoff = backoff
        self.solver_timeout = solver_timeout
        # Kill switch for an operator who wants the old manual message back
        # without editing code: restart the container with MIAO_AUTO_CAPTCHA=0.
        self.enabled = os.environ.get("MIAO_AUTO_CAPTCHA", "1") != "0"

    @staticmethod
    def solver_dir() -> Path | None:
        """Locate the solver: env override, plugin tree, then AstrBot plugin data."""
        here = Path(__file__).resolve().parent
        override = os.environ.get("MIAO_SOLVER_DIR")
        candidates = [
            Path(override) if override else None,
            here / "solver",
            here.parent / "solver",
            Path("/AstrBot/data/plugin_data/astrbot_plugin_miao/solver"),
        ]
        for candidate in candidates:
            if candidate is not None and (candidate / "solve_captcha.py").is_file():
                return candidate
        return None

    async def solve(self, gt: str, challenge: str) -> str | SolvedProof | None:
        """Solve one challenge in a cancellable isolated subprocess.

        Args:
            gt: Site identifier supplied by the official verification response.
            challenge: Challenge identifier from the same response.

        Returns:
            The validated proof and its possibly refreshed challenge, or None.

        Raises:
            asyncio.CancelledError: After killing and reaping a cancelled solver.
        """
        if self._runner is not None:
            return await self._runner(gt, challenge)
        directory = self.solver_dir()
        if directory is None:
            logger.warning(
                "Miao captcha solver is not installed; keeping the manual path"
            )
            return None
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(directory / "solve_captcha.py"),
            "--gt",
            gt,
            "--challenge",
            challenge,
            "--verbose",
            cwd=str(directory),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(
                process.communicate(), self.solver_timeout
            )
        except (TimeoutError, asyncio.CancelledError) as error:
            if process.returncode is None:
                process.kill()  # Do not leave model processes behind when the QQ request expires.
            await process.wait()
            if isinstance(error, asyncio.CancelledError):
                raise
            logger.warning(
                "Miao captcha solver timed out after %ss", self.solver_timeout
            )
            return None
        solver_error, attempts = "no_output", 0
        for line in out.decode("utf-8", "replace").splitlines():
            if line.startswith("{"):
                try:
                    data = json.loads(line)
                except ValueError:
                    continue
                if isinstance(data.get("attempt"), int):
                    attempts = max(attempts, data["attempt"] + 1)
                    counts = {
                        name: value
                        for name in ("hints", "icons")
                        if isinstance(value := data.get(name), int)
                    }
                    outcome = data.get("result")
                    metrics = {
                        name: round(value, 3)
                        for name in ("minimum_score", "assignment_margin")
                        if isinstance(value := data.get(name), (float, int))
                        and 0 <= value <= 10
                    }
                    logger.info(
                        "Miao captcha attempt=%s counts=%s metrics=%s result=%s",
                        data["attempt"],
                        counts,
                        metrics,
                        outcome
                        if isinstance(outcome, str)
                        and outcome in {"success", "fail", "forbidden"}
                        else "pending",
                    )  # Retain recognition diagnostics without image paths or proof values.
                if data.get("validate"):
                    return SolvedProof(
                        str(data["validate"]), str(data.get("challenge") or challenge)
                    )
                if isinstance(data.get("error"), str):
                    category = data["error"].split(":", 1)[0]
                    solver_error = (
                        category
                        if category.isascii()
                        and category.isidentifier()
                        and len(category) < 50
                        else "not_solved"
                    )
        logger.warning(
            "Miao captcha solver failed: category=%s exit=%s attempts=%s stderr=%s",
            solver_error,
            process.returncode,
            attempts,
            bool(err),
        )
        return None

    def apply_cached(self, client, key: str) -> bool:
        """Apply a recent granted proof before the normal request is attempted.

        Args:
            client: SDK client bound to this exact credential owner and game.
            key: Owner, game, UID and credential digest supplied by the gateway.

        Returns:
            Whether a still-current proof was attached to the client.
        """
        if (
            not self.enabled
            or time.monotonic() - self._verified.get(key, -1e9) >= self.ttl
        ):
            return False
        token = self._proofs.get(key)
        if not token:
            return False  # A probe returning zero does not grant reusable proof.
        client.custom_headers = {
            **getattr(client, "custom_headers", {}),
            "x-rpc-challenge": token,
        }
        return True

    def invalidate(self, client, key: str, *, failed: bool = False):
        """Discard a proof that the upstream rejected on an actual request.

        Args:
            client: SDK client carrying the rejected proof, if any.
            key: Immutable owner and credential scope of that proof.
            failed: Whether the completed recovery also failed and needs a cooldown.
        """
        self._verified.pop(key, None)
        self._proofs.pop(key, None)
        if failed:
            self._failed[key] = time.monotonic()
        client.custom_headers = {
            name: value
            for name, value in getattr(client, "custom_headers", {}).items()
            if name.lower() != "x-rpc-challenge"
        }

    async def recover(
        self,
        client,
        cookies: dict,
        headers: dict,
        uid: str,
        endpoint: str,
        method: str,
        payload: dict,
        key: str,
        *,
        game: str = "gs",
        request: ChallengeRequest | None = None,
    ) -> bool:
        """Recover one rejected request without trusting a locally cached rejection.

        Args:
            client: SDK client bound to the current credential owner.
            cookies: This owner's credentials, retained only in memory.
            headers: This owner's registered device context.
            uid: Selected game UID retained for the existing caller contract.
            endpoint: Fixed record endpoint used when no SDK request was captured.
            method: HTTP method of that fallback record endpoint.
            payload: Authorized fallback record payload.
            key: Owner, game, UID and credential digest used for locks and proofs.
            game: Explicit game key, never inferred from another account.
            request: Exact observed SDK request, including dynamic period or batch.

        Returns:
            Whether the caller may retry; a granted proof is attached to the client.
        """
        if not self.enabled:
            return False
        rejected = getattr(client, "custom_headers", {}).get("x-rpc-challenge")
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            if self._proofs.get(key) != rejected and self.apply_cached(client, key):
                # Another waiting request may have obtained a new proof while this one queued.
                return True
            self.invalidate(
                client, key
            )  # A real rejection takes precedence over the local TTL.
            if now - self._failed.get(key, -1e9) < self.backoff:
                return False
            try:
                solved = await self._recover(
                    client, cookies, headers, endpoint, method, payload, game, request
                )
            except Exception as error:  # network/protocol failure: keep the manual path
                logger.warning("Miao 1034 recovery failed: %s", type(error).__name__)
                solved = False
            if solved:
                if token := getattr(client, "custom_headers", {}).get(
                    "x-rpc-challenge"
                ):
                    logger.info("Miao automatic verification accepted; game=%s", game)
                    self._verified[key] = time.monotonic()
                    self._proofs[key] = token
                else:
                    logger.info(
                        "Miao verification probe is already accepted; game=%s", game
                    )
                self._failed.pop(key, None)
            else:
                self._failed[key] = time.monotonic()
            return solved

    async def _recover(
        self,
        client,
        cookies,
        headers,
        endpoint,
        method,
        payload,
        game="gs",
        request=None,
    ) -> bool:
        url = f"{RECORD_BASES[game]}/{endpoint}"  # Retry the original game's path, not Genshin's path.
        body = payload if method == "POST" else None
        query = payload if method == "GET" else None
        if request is not None:
            parsed = urlsplit(request.url)
            prefixes = REQUEST_PREFIXES.get(parsed.hostname, ())
            if (
                parsed.scheme != "https"
                or parsed.port not in {None, 443}
                or parsed.username is not None
                or parsed.password is not None
                or not parsed.path.startswith(prefixes)
                or request.method not in {"GET", "POST"}
            ):
                logger.warning(
                    "Miao verification refused an unsupported SDK request target"
                )
                return False
            url, method = request.url, request.method
            body, query = request.body, request.params
            headers = dict(
                request.headers
            )  # This is the exact failing SDK request, not an inferred operation.
        if getattr(client, "region", None) is not None:
            from genshin.utility.ds import get_ds_headers

            defaults = get_ds_headers(
                data=body, params=query, region=client.region, lang=client.lang
            )
            headers = {
                **defaults,
                "User-Agent": client.USER_AGENT,
                "Referer": "https://webstatic.mihoyo.com/",
                **dict(client.custom_headers),
                **headers,
            }  # Raw probes retain the SDK request's registered context.

        probe_headers = {
            name: value
            for name, value in headers.items()
            if name.lower() != "x-rpc-challenge"
        }
        if request is None or url.startswith(RECORD_BASES[game]):
            probe_headers = {
                name: value
                for name, value in probe_headers.items()
                if name.lower() != "ds"
            }
            probe_headers["DS"] = dynamic_secret(body, query)
        probe = await self._send(
            client,
            method,
            url,
            cookies,
            probe_headers,
            body=body,
            params=query,
        )
        code = _value(probe, "data", {}).get("retcode")
        if code == 0:
            return True
        if code not in CHALLENGE_CODES:
            return False  # A 5003, expired login or unknown failure is not success.
        trace = _value(probe, "headers", {}).get("x-trace-id")
        if not isinstance(trace, str) or not trace or "\n" in trace or "\r" in trace:
            logger.warning(
                "Miao verification probe did not supply a usable trace; game=%s", game
            )
            return False

        headers = {
            name: value
            for name, value in headers.items()
            if name.lower() not in {"ds", "x-rpc-challenge"}
        }  # Verification endpoints use their own signature, even for calculator or ledger probes.

        marker = {
            "x-rpc-challenge_game": CHALLENGE_GAMES[game],
            "x-rpc-challenge_path": url,
            "x-rpc-challenge_trace": trace,
        }
        service = f"{HOST}/card/wapi"
        create_endpoint, verify_endpoint = "createVerification", "verifyVerification"
        creation = {"is_high": "true"}
        if game in {"sr", "zzz"}:
            # These official record clients use toolcomsrv, not Genshin's card API.
            service = "https://api-takumi.mihoyo.com/event/toolcomsrv/risk"
            create_endpoint, verify_endpoint = "createGeetest", "verifyGeetest"
            creation["app_key"] = {
                "sr": "hkrpg_game_record",
                "zzz": "game_record_zzz",
            }[game]
        created = await self._send(
            client,
            "GET",
            f"{service}/{create_endpoint}",
            cookies,
            {
                **headers,
                "DS": dynamic_secret(None, creation),
                **marker,
            },
            params=creation,
        )
        public = _value(created, "data", {}).get("data") or {}
        if _value(created, "data", {}).get("retcode") != 0:
            logger.warning(
                "Miao verification creation was rejected; game=%s code=%s",
                game,
                _value(created, "data", {}).get("retcode"),
            )
            return False
        if not public.get("gt") or not public.get("challenge"):
            return False

        solved = await self.solve(str(public["gt"]), str(public["challenge"]))
        if not solved:
            return False
        validate = solved.validate if isinstance(solved, SolvedProof) else solved
        proof = {
            "geetest_challenge": solved.challenge
            if isinstance(solved, SolvedProof)
            else str(public["challenge"]),
            "geetest_validate": validate,
            "geetest_seccode": validate + "|jordan",
        }
        if "app_key" in creation:
            proof["app_key"] = creation["app_key"]
        verified = await self._send(
            client,
            "POST",
            f"{service}/{verify_endpoint}",
            cookies,
            {**headers, "DS": dynamic_secret(proof, None), **marker},
            body=proof,
        )
        data = _value(verified, "data", {})
        granted = data.get("data") or {}
        token = granted.get("challenge")
        if data.get("retcode") == 0 and game == "zzz" and not token:
            # The official ZZZ flow reloads after acceptance without requiring a
            # returned proof. The gateway still requires the actual retry to pass.
            return True
        if data.get("retcode") != 0 or not isinstance(token, str) or not token:
            logger.warning(
                "Miao verification submission was rejected; game=%s code=%s",
                game,
                data.get("retcode"),
            )
            return False
        client.custom_headers = {
            **getattr(client, "custom_headers", {}),
            "x-rpc-challenge": token,
        }
        return (
            True  # The same SDK client carries the granted proof on the actual retry.
        )

    async def recover_daily(self, client, gt: str, challenge: str, key: str) -> bool:
        """Use the SDK's dedicated daily-sign proof protocol once, without re-signing rewards.

        Args:
            client: Authorized SDK client whose sign request raised DailyGeetestTriggered.
            gt: Challenge site identifier from the official daily-sign response.
            challenge: Challenge identifier from that same response.
            key: Owner/game/UID/credential scope, separate from record proofs.

        Returns:
            Whether the SDK accepted the sign request carrying the solved proof.
        """
        if not self.enabled:
            return False
        key = (
            "daily|" + key
        )  # A rejected record proof never suppresses the separate daily protocol.
        async with self._locks.setdefault(key, asyncio.Lock()):
            if time.monotonic() - self._failed.get(key, -1e9) < self.backoff:
                return False
            solved = await self.solve(gt, challenge)
            if not solved:
                self._failed[key] = time.monotonic()
                return False
            validate = solved.validate if isinstance(solved, SolvedProof) else solved
            try:
                await client.claim_daily_reward(
                    reward=False,
                    challenge={
                        "geetest_challenge": solved.challenge
                        if isinstance(solved, SolvedProof)
                        else challenge,
                        "geetest_validate": validate,
                        "geetest_seccode": validate + "|jordan",
                    },
                )
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.warning(
                    "Miao daily verification submission failed: %s",
                    type(error).__name__,
                )
                self._failed[key] = time.monotonic()
                return False
            self._failed.pop(key, None)
            return True

    @staticmethod
    async def _send(client, method, url, cookies, headers, *, body=None, params=None):
        manager = client.cookie_manager
        current = getattr(manager, "cookies", None)
        if current is None:
            current = manager.cookies = dict(cookies)
        # Raw SDK requests use a DummyCookieJar and do not retain Set-Cookie.
        # Keep the security session on this client through probe, create and retry.
        working = {**cookies, **current}
        async with asyncio.timeout(10):
            response = await manager._raw_request(
                method,
                url,
                headers=headers,
                cookies=working,
                **({"json": body} if body is not None else {}),
                **({"params": params} if params is not None else {}),
            )
        current.update(
            {
                str(name): str(getattr(value, "value", value))
                for name, value in _value(response, "cookies", {}).items()
            }
        )
        return response
