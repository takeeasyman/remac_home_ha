"""云邻e家（睿住 REMAC）云 API 客户端。

认证模型（已实测）：
1. 手机号 + 密码登录：密码先用服务端下发的 RSA 公钥做 PKCS#1 v1.5 加密，
   再整体 Base64 提交；无需鉴权。
2. 登录返回 accessToken（约 2 小时）+ refreshToken（约 60 天）。
3. 刷新令牌会**同时轮换** accessToken 与 refreshToken，且旧 accessToken
   立即失效，因此上层必须把新的一对令牌一次性写回 config entry
   （见 coordinator 里的令牌回调）。

注意：服务端是单会话策略，HA 登录会把手机 App 上的会话顶下线。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import random
from datetime import datetime
from typing import Any, Callable
from uuid import uuid4

import aiohttp
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .const import (
    APP_AGENT_TEMPLATE,
    APP_ID,
    AUTH_ERROR_CODES,
    BASE_URL,
    DEFAULT_TIMEOUT,
    DEVICE_LIST_FIELDS,
    ERROR_ACCOUNT_NOT_FOUND,
    LANGUAGE,
    PATH_DEVICE_CONTROL,
    PATH_DEVICE_LIST,
    PATH_HOUSE_LIST,
    PATH_LOGIN,
    PATH_RSA_CONFIG,
    PATH_TOKEN_REFRESH,
    SRC,
    USER_AGENT,
    X_PACKAGES_ENV,
)

_LOGGER = logging.getLogger(__name__)

# 令牌更新回调：(accessToken, refreshToken)，两个值必须一起处理
TokenUpdatedCallback = Callable[[str, str], None]


class RemacError(Exception):
    """所有云邻e家异常的基类。"""


class RemacAuthError(RemacError):
    """令牌失效或刷新失败。

    属于“可重试/可恢复”的鉴权问题：重新登录一次即可恢复。
    """


class RemacCredentialsError(RemacError):
    """账号或密码错误（含账号不存在），重试没有意义。"""


class RemacConnectionError(RemacError):
    """网络异常或服务端返回非预期 HTTP 状态。"""


class RemacApiError(RemacError):
    """云端返回 errorCode != 0，且不属于鉴权问题。"""

    def __init__(self, error_code: int, message: str) -> None:
        super().__init__(f"errorCode={error_code}, msg={message}")
        self.error_code = error_code
        self.message = message


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------
def _now_stamp() -> str:
    """接口要求的本地时间戳，格式 YYYYMMDDHHMMSS。"""
    return datetime.now().strftime("%Y%m%d%H%M%S")


def _new_msg_id() -> str:
    """生成 App 风格的 msgId：<YYYYMMDDHHMMSS>.<6 位数字>。"""
    return f"{_now_stamp()}.{random.randint(0, 999999):06d}"


def _is_auth_error(error_code: int) -> bool:
    """判断 errorCode 是否代表令牌失效。

    只用实测确认的 3000，不再按 msg 关键字猜测：像“请先登录”这类业务错误
    如果被误判成令牌失效，会把正常会话清掉并触发无谓的重新登录。
    """
    return error_code in AUTH_ERROR_CODES


def _parse_result_error(result: dict[str, Any]) -> tuple[int, str]:
    """从响应体里取出 (errorCode, msg)，缺失时按成功处理。"""
    raw_code = result.get("errorCode", 0)
    try:
        code = int(raw_code or 0)
    except (TypeError, ValueError):
        code = -1
    return code, str(result.get("msg") or "")


def _to_pem(public_key_b64: str) -> bytes:
    """把服务端下发的 Base64(SPKI) 包成 PEM（先去掉可能存在的换行/空格）。"""
    body = "".join(public_key_b64.split())
    lines = [
        "-----BEGIN PUBLIC KEY-----",
        *(body[index : index + 64] for index in range(0, len(body), 64)),
        "-----END PUBLIC KEY-----",
        "",
    ]
    return "\n".join(lines).encode()


def encrypt_password(plain_password: str, public_key_b64: str) -> str:
    """密码加密：RSA/ECB/PKCS#1 v1.5，输出标准 Base64。

    无 IV、无盐、不做二次哈希，与服务端行为一致。
    """
    public_key = serialization.load_pem_public_key(_to_pem(public_key_b64))
    if not isinstance(public_key, rsa.RSAPublicKey):
        raise RemacApiError(-1, "服务端下发的公钥不是 RSA 公钥")

    ciphertext = public_key.encrypt(
        plain_password.encode("utf-8"), padding.PKCS1v15()
    )
    return base64.b64encode(ciphertext).decode()


# ---------------------------------------------------------------------------
# API 客户端
# ---------------------------------------------------------------------------
class RemacApi:
    """云邻e家云 API 封装（一个实例对应一个家庭 + 一套令牌）。"""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        access_token: str | None = None,
        refresh_token: str | None = None,
        device_id: str | None = None,
    ) -> None:
        self._session = session
        self._access_token = access_token
        self._refresh_token = refresh_token
        self._device_id = device_id or uuid4().hex
        self._refresh_lock = asyncio.Lock()
        self._token_updated_callback: TokenUpdatedCallback | None = None
        # 登录 / 刷新时返回的用户信息，便于日志与调试
        self.user_info: dict[str, Any] = {}

    # -- 令牌 ---------------------------------------------------------------
    @property
    def access_token(self) -> str | None:
        """当前 accessToken，未登录/未刷新过时为 None。"""
        return self._access_token

    @property
    def refresh_token_value(self) -> str:
        """当前 refreshToken（可能是轮换后的新值）。"""
        return self._refresh_token or ""

    @property
    def device_id(self) -> str:
        """上报给云端的设备标识（pushData.deviceId / idValue）。

        每个 config entry 独立生成，避免与手机端共用而被互相顶下线。
        """
        return self._device_id

    def set_token_updated_callback(self, callback: TokenUpdatedCallback) -> None:
        """注册令牌更新回调，用于把轮换后的一对令牌写回 config entry。"""
        self._token_updated_callback = callback

    def _store_tokens(self, data: dict[str, Any], *, require_refresh: bool) -> None:
        """把响应里的令牌落到实例上，并把新的一对令牌通知给上层。"""
        access_token = data.get("accessToken")
        if not access_token:
            raise RemacAuthError("云端响应中缺少 accessToken")
        new_refresh_token = data.get("refreshToken")

        if require_refresh and not new_refresh_token:
            raise RemacAuthError("云端响应中缺少 refreshToken")

        self._access_token = str(access_token)
        if new_refresh_token:
            self._refresh_token = str(new_refresh_token)
        self.user_info = data

        if self._token_updated_callback is not None:
            self._token_updated_callback(self._access_token, self.refresh_token_value)

    # -- 登录 ---------------------------------------------------------------
    async def fetch_rsa_public_key(self) -> str:
        """取登录用的 RSA 公钥。

        resp.data.rsa.publicKey 是字符串数组，实际用的是第一个元素，
        内容是 Base64 编码的 SPKI 公钥。
        """
        data = await self._post(PATH_RSA_CONFIG, {"type": "rsa"}, need_auth=False)
        rsa_config = data.get("rsa") if isinstance(data, dict) else None
        public_key = (
            rsa_config.get("publicKey") if isinstance(rsa_config, dict) else None
        )

        if isinstance(public_key, (list, tuple)):
            public_key = public_key[0] if public_key else None
        if isinstance(public_key, str) and public_key.strip():
            return public_key.strip()

        raise RemacApiError(-1, "getConfig 响应中缺少 rsa.publicKey")

    async def login(self, login_id: str, password: str) -> dict[str, Any]:
        """手机号 + 密码登录，成功后本实例可直接调用业务接口。

        任何 errorCode != 0 都按凭据问题处理（配置阶段统一提示 invalid_auth），
        只有网络异常才允许用户“稍后重试”。
        """
        public_key = await self.fetch_rsa_public_key()
        payload = {
            "loginId": str(login_id),
            "password": encrypt_password(password, public_key),
            "clientId": "",
            "pushData": {"deviceId": self._device_id},
            "encrypt": True,
        }

        try:
            data = await self._post(PATH_LOGIN, payload, need_auth=False)
        except RemacConnectionError:
            raise
        except RemacApiError as err:
            if err.error_code == ERROR_ACCOUNT_NOT_FOUND:
                raise RemacCredentialsError("账号不存在，请先在 App 中注册") from err
            raise RemacCredentialsError(f"登录失败: {err}") from err
        except RemacAuthError as err:
            raise RemacCredentialsError(f"登录失败: {err}") from err

        if not isinstance(data, dict):
            raise RemacAuthError("登录响应格式异常")
        self._store_tokens(data, require_refresh=True)
        _LOGGER.debug(
            "登录成功，userId=%s，accessToken 有效期=%ss，refreshToken 有效期=%ss",
            data.get("userId"),
            data.get("expires"),
            data.get("expires_re"),
        )
        return data

    async def refresh_token(self) -> dict[str, Any]:
        """用 refreshToken 换一对新令牌（accessToken 与 refreshToken 同时轮换）。

        刷新接口自身的非 0 返回一律视为令牌不可用，交给上层触发重新登录；
        网络异常保持原样抛出，避免因为一次断网就要求用户重新登录。
        """
        if not self._refresh_token:
            raise RemacAuthError("缺少 refreshToken，需要重新登录")

        async with self._refresh_lock:
            payload = {
                "refreshToken": self._refresh_token,
                "idKey": "uuid",
                "idValue": self._device_id,
            }
            try:
                data = await self._post(
                    PATH_TOKEN_REFRESH,
                    payload,
                    need_auth=False,
                    allow_refresh=False,
                )
            except RemacConnectionError:
                raise
            except RemacError as err:
                raise RemacAuthError(f"刷新令牌失败: {err}") from err

            if not isinstance(data, dict):
                raise RemacAuthError("刷新令牌响应格式异常")

            self._store_tokens(data, require_refresh=True)
            _LOGGER.debug(
                "令牌刷新成功，accessToken 有效期=%ss", data.get("expires")
            )
            return data

    # -- 业务接口 -----------------------------------------------------------
    async def list_houses(self) -> list[dict[str, Any]]:
        """家庭列表（配置流程里用来选房子）。"""
        data = await self._post(PATH_HOUSE_LIST, {})
        houses = data.get("houses") if isinstance(data, dict) else None
        if not isinstance(houses, list):
            raise RemacApiError(-1, "家庭列表响应中缺少 houses 字段")
        return [house for house in houses if isinstance(house, dict)]

    async def list_devices(self, house_id: str | int) -> list[dict[str, Any]]:
        """某户下的全部设备（含 tdStatus 全量状态）。"""
        payload = {
            "houseId": str(house_id),
            "fields": list(DEVICE_LIST_FIELDS),
        }
        data = await self._post(PATH_DEVICE_LIST, payload)
        if not isinstance(data, list):
            raise RemacApiError(-1, "设备列表响应不是数组")
        return [device for device in data if isinstance(device, dict)]

    async def control(
        self,
        dev_code: str,
        identifier: str,
        command: dict[str, Any],
    ) -> None:
        """下发控制命令，例如 {"switch_1": {"OnOff": 1}}。"""
        payload = {
            "devCode": str(dev_code),
            "requestOrigin": "plugin",
            "identifier": str(identifier),
            "command": command,
            "applianceid": "",
        }
        await self._post(PATH_DEVICE_CONTROL, payload)

    # -- 底层请求 -----------------------------------------------------------
    def _build_headers(self, need_auth: bool) -> dict[str, str]:
        """拼装通用请求头。"""
        app_agent = dict(APP_AGENT_TEMPLATE)
        app_agent["deviceId"] = self._device_id
        headers = {
            "content-type": "application/json",
            "language": LANGUAGE,
            "user-agent": USER_AGENT,
            "x-packages-env": X_PACKAGES_ENV,
            "app-agent": json.dumps(
                app_agent, separators=(",", ":"), ensure_ascii=False
            ),
        }
        if need_auth and self._access_token:
            headers["authorization"] = self._access_token
        return headers

    @staticmethod
    def _build_url(path: str) -> str:
        """拼装带 appId / src / stamp 的完整 URL。"""
        return f"{BASE_URL}{path}?appId={APP_ID}&src={SRC}&stamp={_now_stamp()}"

    async def _async_request(
        self,
        path: str,
        body: dict[str, Any],
        *,
        need_auth: bool,
    ) -> tuple[int, dict[str, Any]]:
        """发一次请求，返回 (HTTP 状态, 解析后的 JSON)。"""
        url = self._build_url(path)
        headers = self._build_headers(need_auth)

        try:
            timeout = aiohttp.ClientTimeout(total=DEFAULT_TIMEOUT)
            async with self._session.post(
                url, json=body, headers=headers, timeout=timeout
            ) as response:
                status = response.status
                text = await response.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise RemacConnectionError(f"请求 {path} 失败: {err}") from err

        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None

        if not isinstance(parsed, dict):
            # 401/403 的响应体可能不是 JSON，交给上层按 HTTP 状态处理
            if status in (401, 403):
                return status, {}
            raise RemacApiError(
                -1, f"响应不是合法 JSON（HTTP {status}）: {text[:200]}"
            )

        return status, parsed

    async def _post(
        self,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        need_auth: bool = True,
        allow_refresh: bool = True,
    ) -> Any:
        """统一的 POST 请求。

        - 自动补 msgId（每次发送重新生成）、拼 query、拼通用头；
        - errorCode != 0 时抛 RemacApiError；
        - 命中 3000（或 HTTP 401/403）时刷新令牌并**只重试一次**；
          重试仍失败则抛 RemacAuthError，由上层转成 ConfigEntryAuthFailed。
        """
        payload = dict(payload or {})
        can_retry = need_auth and allow_refresh

        # 需要鉴权但还没有 accessToken（例如刚重启）时先换一次
        if need_auth and self._access_token is None:
            if not can_retry:
                raise RemacAuthError("缺少 accessToken，且当前不允许刷新令牌")
            await self.refresh_token()

        attempts = 2 if can_retry else 1
        last_auth_error: RemacAuthError | None = None

        for attempt in range(attempts):
            body = dict(payload)
            body["msgId"] = _new_msg_id()

            status, result = await self._async_request(
                path, body, need_auth=need_auth
            )

            if status in (401, 403):
                last_auth_error = RemacAuthError(
                    f"接口 {path} 返回 HTTP {status}，令牌无效"
                )
            else:
                error_code, message = _parse_result_error(result)
                if error_code == 0:
                    return result.get("data")
                if _is_auth_error(error_code):
                    last_auth_error = RemacAuthError(
                        f"云端判定令牌失效: errorCode={error_code}, msg={message}"
                    )
                else:
                    _LOGGER.debug(
                        "接口 %s 返回错误: errorCode=%s, msg=%s",
                        path,
                        error_code,
                        message,
                    )
                    raise RemacApiError(error_code, message)

            if attempt + 1 >= attempts:
                break

            _LOGGER.debug(
                "接口 %s 鉴权失败（%s），刷新令牌后重试一次", path, last_auth_error
            )
            await self.refresh_token()

        raise last_auth_error or RemacAuthError(f"接口 {path} 鉴权失败")
