"""配置流程：手机号 + 密码登录 → 选择家庭；以及令牌失效后的重新登录。"""

from __future__ import annotations

import logging
from typing import Any, Mapping
from uuid import uuid4

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    RemacApi,
    RemacApiError,
    RemacAuthError,
    RemacConnectionError,
    RemacCredentialsError,
    RemacError,
)
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_CLIENT_NAME,
    CONF_DEVICE_ID,
    CONF_HOUSE_ID,
    CONF_HOUSE_NAME,
    CONF_MOBILE,
    CONF_PASSWORD,
    CONF_REFRESH_TOKEN,
    CONF_SCAN_INTERVAL,
    DEFAULT_CLIENT_NAME,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .coordinator import resolve_scan_interval

_LOGGER = logging.getLogger(__name__)


def _login_schema(
    default_mobile: str = "",
    default_client_name: str = DEFAULT_CLIENT_NAME,
) -> vol.Schema:
    """登录表单：手机号 + 密码 + 可选的客户端名（密码用掩码输入框）。"""
    # 只在有值时才给默认值，否则空字符串会让字段变成“可选”
    mobile_key = (
        vol.Required(CONF_MOBILE, default=default_mobile)
        if default_mobile
        else vol.Required(CONF_MOBILE)
    )
    return vol.Schema(
        {
            mobile_key: str,
            vol.Required(CONF_PASSWORD): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
            vol.Optional(CONF_CLIENT_NAME, default=default_client_name): str,
        }
    )


class RemacHomeConfigFlow(ConfigFlow, domain=DOMAIN):
    """云邻e家配置流程：先登录，再选择要同步的家庭。"""

    VERSION = 1

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> RemacHomeOptionsFlow:
        """集成卡片上的「配置」按钮入口。"""
        return RemacHomeOptionsFlow()

    def __init__(self) -> None:
        super().__init__()
        # 每个 flow（最终落成一个 config entry）独立生成 deviceId
        self._device_id: str = uuid4().hex
        self._api: RemacApi | None = None
        self._houses: list[dict[str, Any]] = []
        self._device_counts: dict[str, int | None] = {}
        self._mobile: str = ""
        self._client_name: str = DEFAULT_CLIENT_NAME
        self._reauth_entry: ConfigEntry | None = None

    # -- 共用逻辑 -----------------------------------------------------------
    def _create_api(self, device_id: str) -> RemacApi:
        """登录阶段只需要 session 与 deviceId，令牌由 login() 填充。"""
        return RemacApi(
            session=async_get_clientsession(self.hass),
            device_id=device_id,
        )

    async def _async_login_and_load_houses(
        self,
        user_input: Mapping[str, Any],
        device_id: str,
        errors: dict[str, str],
        *,
        count_devices: bool = True,
    ) -> bool:
        """登录 → 拉家庭列表（→ 统计每户设备数），失败时把错误写进 errors。

        登录会轮换服务端会话，所以成功后必须保存 self._api，
        后续一律使用它的令牌，而不是用户输入的任何凭据。
        """
        mobile = str(user_input.get(CONF_MOBILE) or "").strip()
        password = str(user_input.get(CONF_PASSWORD) or "")
        client_name = (
            str(user_input.get(CONF_CLIENT_NAME) or "").strip() or DEFAULT_CLIENT_NAME
        )

        if not mobile or not password:
            errors["base"] = "invalid_auth"
            return False

        try:
            api = self._create_api(device_id)
            await api.login(mobile, password)
            houses = await api.list_houses()
        except RemacCredentialsError as err:
            _LOGGER.warning("登录云邻e家失败：%s", err)
            errors["base"] = "invalid_auth"
            return False
        except RemacAuthError as err:
            _LOGGER.warning("登录后鉴权异常：%s", err)
            errors["base"] = "invalid_auth"
            return False
        except RemacConnectionError as err:
            _LOGGER.warning("连接云邻e家失败：%s", err)
            errors["base"] = "cannot_connect"
            return False
        except RemacApiError as err:
            _LOGGER.warning("云邻e家接口返回错误：%s", err)
            errors["base"] = "api_error"
            return False
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception("登录云邻e家时出现未预期的异常")
            errors["base"] = "unknown"
            return False

        if not houses:
            errors["base"] = "no_houses"
            return False

        self._api = api
        self._houses = houses
        self._mobile = mobile
        self._client_name = client_name
        self._device_counts = (
            await self._async_count_devices(api, houses) if count_devices else {}
        )
        return True

    async def _async_count_devices(
        self,
        api: RemacApi,
        houses: list[dict[str, Any]],
    ) -> dict[str, int | None]:
        """统计每个家庭的设备数，供下拉框标注。

        串行发请求：并发请求时令牌轮换会互相顶掉，得不偿失。
        统计失败的家庭记为 None，下拉框里显示“设备数未知”。
        """
        counts: dict[str, int | None] = {}
        for house in houses:
            house_id = house.get("houseId")
            if house_id is None:
                continue
            key = str(house_id)
            try:
                counts[key] = len(await api.list_devices(key))
            except RemacError as err:
                _LOGGER.debug("统计家庭 %s 的设备数失败：%s", key, err)
                counts[key] = None
        return counts

    def _device_count_text(self, house_id: str) -> str:
        """下拉框里的设备数描述。"""
        count = self._device_counts.get(house_id)
        if count is None:
            return "设备数未知"
        if count == 0:
            return "暂无设备"
        return f"{count} 台设备"

    def _house_options(self) -> dict[str, str]:
        """家庭下拉框选项：houseId -> houseName（设备数）。"""
        options: dict[str, str] = {}
        for house in self._houses:
            house_id = house.get("houseId")
            if house_id is None:
                continue
            key = str(house_id)
            name = str(house.get("houseName") or key)
            options[key] = f"{name}（{self._device_count_text(key)}）"
        return options

    def _token_data(self) -> dict[str, Any]:
        """当前这一对令牌 + 登录信息，写 entry 时必须整块一起写。"""
        api = self._api
        return {
            CONF_ACCESS_TOKEN: api.access_token if api else "",
            CONF_REFRESH_TOKEN: api.refresh_token_value if api else "",
            CONF_DEVICE_ID: self._device_id,
            CONF_MOBILE: self._mobile,
            CONF_CLIENT_NAME: self._client_name,
        }

    # -- 首次配置 -----------------------------------------------------------
    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """第一步：手机号 + 密码登录。"""
        errors: dict[str, str] = {}

        if user_input is not None and await self._async_login_and_load_houses(
            user_input, self._device_id, errors
        ):
            return await self.async_step_house()

        return self.async_show_form(
            step_id="user",
            # 失败时保留手机号便于修改，密码框始终留空
            data_schema=_login_schema(
                str((user_input or {}).get(CONF_MOBILE) or "").strip()
            ),
            errors=errors,
        )

    async def async_step_house(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """第二步：从家庭列表里选一个（选项里标注设备数）。"""
        if self._api is None or not self._houses:
            # 正常情况下不会发生（上一步已登录并拉过家庭列表），防御性回退
            return await self.async_step_user()

        if user_input is not None:
            house_id = str(user_input.get(CONF_HOUSE_ID))
            house_name = self._house_options().get(house_id, house_id)

            await self.async_set_unique_id(house_id)
            self._abort_if_unique_id_configured()

            data = self._token_data()
            data[CONF_HOUSE_ID] = house_id
            data[CONF_HOUSE_NAME] = house_name
            return self.async_create_entry(title=house_name, data=data)

        return self.async_show_form(
            step_id="house",
            data_schema=vol.Schema(
                {vol.Required(CONF_HOUSE_ID): vol.In(self._house_options())}
            ),
        )

    # -- 重新登录 -----------------------------------------------------------
    async def async_step_reauth(
        self,
        entry_data: Mapping[str, Any],
    ) -> ConfigFlowResult:
        """令牌彻底失效（被顶下线 / refreshToken 过期）时由 HA 自动触发。"""
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        if self._reauth_entry is not None:
            # 沿用原来的 deviceId，保持同一个客户端身份
            self._device_id = (
                str(self._reauth_entry.data.get(CONF_DEVICE_ID) or "").strip()
                or uuid4().hex
            )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """让用户重新输入密码，成功后原地更新配置并重载。"""
        errors: dict[str, str] = {}
        entry = self._reauth_entry
        if entry is None:
            return self.async_abort(reason="reauth_failed")

        if user_input is not None and await self._async_login_and_load_houses(
            user_input,
            self._device_id,
            errors,
            count_devices=False,
        ):
            data = dict(entry.data)
            data.update(self._token_data())
            return self.async_update_reload_and_abort(entry, data=data)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_login_schema(
                str(entry.data.get(CONF_MOBILE) or ""),
                str(entry.data.get(CONF_CLIENT_NAME) or DEFAULT_CLIENT_NAME),
            ),
            errors=errors,
        )


class RemacHomeOptionsFlow(OptionsFlow):
    """选项流程：只暴露轮询间隔。

    间隔改动写进 entry.options，由 __init__.py 的 update listener 重载条目生效。
    """

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        current_seconds = int(resolve_scan_interval(self.config_entry).total_seconds())
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL, default=current_seconds
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=MIN_SCAN_INTERVAL,
                            max=MAX_SCAN_INTERVAL,
                            step=10,
                            unit_of_measurement="秒",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    )
                }
            ),
        )
