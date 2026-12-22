"""云邻e家（睿住 REMAC）Home Assistant 集成入口。"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import RemacApi
from .const import CONF_ACCESS_TOKEN, CONF_DEVICE_ID, CONF_REFRESH_TOKEN
from .coordinator import RemacDataUpdateCoordinator, resolve_scan_interval

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.SWITCH]

# 登录与令牌生命周期：
#   1. config_flow 用手机号 + 密码登录，把 accessToken/refreshToken/deviceId 写进 entry；
#   2. 启动时直接用 entry 里的 accessToken，失效（errorCode 3000）时 api 自动刷新；
#   3. 刷新会同时轮换两个令牌，coordinator 负责成对写回 entry；
#   4. 刷新失败抛 ConfigEntryAuthFailed，HA 进入 reauth 让用户重新输密码。


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """选项变更后重载条目，让新的轮询间隔立即生效。

    令牌轮换同样经由 async_update_entry 触发本回调，但那只会改 data，
    算出来的间隔与当前一致，因此这里直接返回，避免每 2 小时被无谓重载一次。
    """
    coordinator = entry.runtime_data
    if coordinator is None:
        return
    if coordinator.update_interval == resolve_scan_interval(entry):
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """创建 API 客户端与轮询协调器，并转发到各平台。"""
    refresh_token = str(entry.data.get(CONF_REFRESH_TOKEN) or "")
    if not refresh_token:
        # 老版本 entry 或者数据被改坏，直接走重新登录
        raise ConfigEntryAuthFailed("配置中缺少 refreshToken，请重新登录")

    session = async_get_clientsession(hass)
    api = RemacApi(
        session=session,
        access_token=entry.data.get(CONF_ACCESS_TOKEN) or None,
        refresh_token=refresh_token,
        device_id=entry.data.get(CONF_DEVICE_ID),
    )
    coordinator = RemacDataUpdateCoordinator(hass, entry, api)

    # 首次拉取：网络问题会抛 ConfigEntryNotReady，令牌失效会抛 ConfigEntryAuthFailed
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    # 选项（轮询间隔）变更后走重载，而不是原地改 update_interval
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """卸载集成（aiohttp session 由 HA 统一管理，无需关闭）。"""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
