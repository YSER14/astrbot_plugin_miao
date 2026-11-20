
"""Use the confirmed App QR for ordinary login and CN Genshin wish history.

#扫码登录 saves both credentials in private and group conversations. Existing
logins may also use #抽卡授权. Each grant belongs to one owner and UID and is
invalidated when their ordinary login changes. #撤销抽卡授权 removes it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from .accounts import game_server

PASSPORT = "https://passport-api.miyoushe.com/account/ma-cn-passport/app"
PASSPORT_AUTH = "https://passport-api.mihoyo.com/account/auth/api"
AUTHKEY_URL = "https://api-takumi.mihoyo.com/binding/api/genAuthKey"
CN_GS = {"cn_gf01", "cn_qd01"}
# The wish WebView grant uses the CN LK2 request profile. Reference: Axiu
# passportApi.js (ca1dc277) authKey headers; SDK constructs the signature.
WEBVIEW_SALT = "sjdNFJB7XxyDWGIAk0eTV8AOCfMJmyEo"


class WishAuthorizationError(ValueError):
    """A safe, human-readable failure from the supplemental login."""


def sdk_headers() -> dict[str, str]:
    """Reuse the same Passport identity as the existing pinned QR client."""
    from genshin.client.components.auth.client import auth_utility

    return dict(auth_utility.QRCODE_HEADERS)


async def request(url: str, body: dict | None, headers: dict, *, cookies=None) -> dict:
    """Return service data without propagating identifiers or credential text."""
    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=10) as client:
            if body is None:
                response = await client.get(url, headers=headers, cookies=cookies)
            else:
                response = await client.post(url, json=body, headers=headers, cookies=cookies)
            response.raise_for_status()
            payload = response.json()
        result = payload.get("data")
        if payload.get("retcode") != 0 or not isinstance(result, dict):
            raise WishAuthorizationError("米哈游未接受本次抽卡授权，请重新发 #扫码登录。")
        if result.get("need_realperson") or (result.get("realname_info") or {}).get("required"):
            raise WishAuthorizationError("米哈游要求额外验证，请在官方客户端完成后再扫码。")
        return result
    except WishAuthorizationError:
        raise
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        raise WishAuthorizationError("抽卡授权服务暂不可用，请稍后再试。") from None


def confirmed_account(confirmed: dict) -> tuple[str, str, str]:
    """Read identity and the App token only after the user confirmed the QR."""
    account = confirmed.get("user_info") or {}
    if confirmed.get("status") != "Confirmed" or not isinstance(account, dict):
        raise WishAuthorizationError("米哈游尚未确认本次扫码。")
    aid = str(account.get("aid") or account.get("account_id") or account.get("uid") or "")
    mid = account.get("mid") or ""
    if not aid.isdigit() or not isinstance(mid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", mid):
        raise WishAuthorizationError("米哈游扫码确认资料不完整，请重新扫码。")
    tokens = confirmed.get("tokens")
    tokens = (
        [item for item in tokens if isinstance(item, dict)]
        if isinstance(tokens, list) else []
    )
    # 有具名项时按名字选择；App QR 的协议类型 1 对应 SToken。
    token = next(
        (item.get("token") for item in tokens if item.get("name") == "stoken_v2"),
        None,
    ) or next(
        (item.get("token") for item in tokens
         if item.get("name") == "stoken" or (not item.get("name") and str(item.get("token_type", item.get("type"))) == "1")),
        None,
    )
    # The app route issued a QR for token_types=1; some versions omit the name
    # from the single token. Never fall back when a different type is named.
    if not token and len(tokens) == 1 and not any(
        name in tokens[0] for name in ("name", "token_type", "type")
    ):
        token = tokens[0].get("token")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_+/=.~-]{10,8192}", token):
        raise WishAuthorizationError("扫码已确认，但米哈游没有返回可用的抽卡授权。")
    return aid, mid, token


async def query_credentials(confirmed: dict) -> dict[str, str]:
    """Exchange the confirmed App session for the ordinary query credentials.

    These endpoints issue legacy-named tokens. Keep them under their real names
    and carry the account mid as identity metadata, never label them as V2 tokens.
    """
    from genshin.utility.ds import generate_passport_ds

    aid, mid, token = confirmed_account(confirmed)
    cookies = {"stuid": aid, "mid": mid, "stoken": token}
    headers = sdk_headers()
    token_data = await request(PASSPORT_AUTH + "/getLTokenBySToken", None, headers, cookies=cookies)
    cookie_data = await request(
        PASSPORT_AUTH + "/getCookieAccountInfoBySToken", None,
        {**headers, "x-rpc-client_type": "2", "DS": generate_passport_ds({})}, cookies=cookies,
    )
    ltoken, cookie_token = token_data.get("ltoken"), cookie_data.get("cookie_token")
    if (
        str(cookie_data.get("uid") or "") != aid
        or not all(isinstance(v, str) and v and v != token for v in (ltoken, cookie_token))
    ):
        raise WishAuthorizationError("普通查询票据不完整，原绑定保留。可重试或发 #网页登录。")
    return {
        "ltuid": aid, "account_id": aid, "ltmid_v2": mid, "account_mid_v2": mid,
        "ltoken": ltoken, "cookie_token": cookie_token,
    }


class WishQr:
    """Create and poll one official app QR, using the existing QR lifecycle."""

    def __init__(self):
        self.headers = sdk_headers()

    async def _create_qrcode(self):
        data = await request(PASSPORT + "/createQRLogin", {}, self.headers)
        url, ticket = data.get("url"), data.get("ticket")
        parsed = urlsplit(url) if isinstance(url, str) else None
        if (
            not parsed or parsed.scheme != "https" or parsed.username is not None
            or parsed.hostname not in {"user.mihoyo.com", "user.miyoushe.com"}
            or parse_qs(parsed.query).get("token_types") != ["1"]
            or not isinstance(ticket, str) or not 10 <= len(ticket) <= 128
        ):
            raise WishAuthorizationError("米哈游返回的抽卡授权二维码无效。")
        return SimpleNamespace(url=url, ticket=ticket)

    async def _check_qrcode(self, ticket):
        result = await request(PASSPORT + "/queryQRLoginStatus", {"ticket": ticket}, self.headers)
        return result.get("status"), result


class WishAuthorization:
    """Persist only an explicitly authorized Genshin grant per sender and UID."""

    qr_client = WishQr

    def __init__(self, accounts, folder: Path):
        self.accounts = accounts
        self.folder = folder.resolve()

    def _path(self, actor: str, uid: str) -> Path:
        scope = hashlib.sha256(json.dumps([actor, uid]).encode()).hexdigest()
        return self.folder / f"{scope}.json"

    def _login(self, actor: str, uid: str) -> tuple[str, str, str]:
        cookies = self.accounts.credentials(actor, "gs", uid)
        if not cookies or game_server("gs", uid) not in CN_GS:
            raise WishAuthorizationError("请先用 #扫码登录 绑定并选中自己的国服原神账号。")
        aids = {cookies[key] for key in ("account_id_v2", "ltuid_v2", "account_id", "ltuid") if cookies.get(key)}
        mids = {cookies[key] for key in ("account_mid_v2", "ltmid_v2") if cookies.get(key)}
        if len(aids) != 1 or len(mids) != 1:
            raise WishAuthorizationError("米游社登录资料不完整，请重新 #扫码登录。")
        aid, mid = next(iter(aids)), next(iter(mids))
        if not aid.isdigit() or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", mid):
            raise WishAuthorizationError("米游社登录资料不完整，请重新 #扫码登录。")
        digest = hashlib.sha256(json.dumps(cookies, sort_keys=True).encode()).hexdigest()
        return aid, mid, digest

    def revoke(self, actor: str, uid: str):
        self._path(actor, uid).unlink(missing_ok=True)

    async def authorize(self, actor: str, uid: str, confirmed: dict):
        """Check the same account and make a test grant before persisting the token."""
        aid, mid, digest = self._login(actor, uid)
        scan_aid, scan_mid, token = confirmed_account(confirmed)
        if (aid, mid) != (scan_aid, scan_mid):
            raise WishAuthorizationError("扫码账号与当前绑定的米游社账号不同，未保存抽卡授权。")
        await self._authkey(uid, aid, mid, token)
        if self._login(actor, uid)[2] != digest:
            raise WishAuthorizationError("扫码期间绑定登录已变更，请重新发 #扫码登录。")
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix" and self.folder.stat().st_mode & 0o077:
            raise WishAuthorizationError("抽卡授权存储目录权限异常，未保存授权。")
        with tempfile.NamedTemporaryFile(
            mode="w", dir=self.folder, encoding="utf-8", delete=False
        ) as tmp:
            try:
                json.dump({"token": token, "login": digest}, tmp)
                tmp.flush()
                tmp.close()
                os.replace(tmp.name, self._path(actor, uid))
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    async def authkey(self, actor: str, uid: str) -> str | None:
        """Return a temporary authkey. A changed or revoked web login cannot use the saved grant."""
        path = self._path(actor, uid)
        if not path.is_file():
            return None
        try:
            aid, mid, digest = self._login(actor, uid)
        except WishAuthorizationError:
            self.revoke(actor, uid)
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["login"] != digest:
            self.revoke(actor, uid)
            return None
        return await self._authkey(uid, aid, mid, data["token"])

    async def _authkey(self, uid: str, aid: str, mid: str, token: str) -> str:
        from genshin.utility.ds import generate_dynamic_secret

        headers = sdk_headers()
        headers.update(
            {
                "x-rpc-client_type": "5",
                "Origin": "https://webstatic.mihoyo.com",
                "Referer": "https://app.mihoyo.com",
                "x-rpc-app_version": "2.70.1",
                "DS": generate_dynamic_secret(salt=WEBVIEW_SALT),
            }
        )
        data = await request(
            AUTHKEY_URL,
            {"game_uid": int(uid), "region": game_server("gs", uid),
             "game_biz": "hk4e_cn", "auth_appid": "webview_gacha"},
            headers,
            cookies={"stoken": token, "stuid": aid, "mid": mid},
        )
        key = data.get("authkey")
        if not isinstance(key, str) or not 10 <= len(key) <= 8192:
            raise WishAuthorizationError("米哈游没有返回可用的抽卡授权，请重新扫码。")
        return unquote(key)
