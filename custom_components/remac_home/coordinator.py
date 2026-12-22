"""轮询协调器：周期性拉取整户设备状态，并负责令牌持久化。"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import RemacApi, RemacApiError, RemacAuthError, RemacConnectionError
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_CLIENT_NAME,
    CONF_HOUSE_ID,
    CONF_REFRESH_TOKEN,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .entity import device_key

_LOGGER = logging.getLogger(__name__)

# device_key(identifier/devCode) -> 设备完整对象（含 tdStatus）
DeviceSnapshot = dict[str, dict[str, Any]]

# TODO(空调 / 窗帘 / 浴霸)：本期只做状态透出（sensor.Status）+ 开关实体。
# 这三类设备的 control 命令结构尚未抓包确认（候选结构见 const.py 末尾的说明），
# 在补上对应平台之前不要下发任何命令，避免把设备置于异常状态。


def resolve_scan_interval(entry: ConfigEntry) -> timedelta:
    """轮询间隔：优先取 options 里的用户设置，缺失或越界时回退/裁剪。

    单独抽成函数，__init__.py 判断「选项是否真的改了间隔」时复用同一套规则，
    避免两处各写一遍换算逻辑。
    """
    try:
        seconds = int(entry.options.get(CONF_SCAN_INTERVAL))
    except (TypeError, ValueError):
        return DEFAULT_SCAN_INTERVAL
    return timedelta(seconds=max(MIN_SCAN_INTERVAL, min(MAX_SCAN_INTERVAL, seconds)))


class RemacDataUpdateCoordinator(DataUpdateCoordinator[DeviceSnapshot]):
    """按配置的间隔轮询整户设备列表，默认 60 秒。"""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: RemacApi,
    ) -> None:
        client_name = str(entry.data.get(CONF_CLIENT_NAME) or entry.title)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}-{client_name}",
            update_interval=resolve_scan_interval(entry),
            # 状态没变就不广播：绝大多数时间开关面板的 tdStatus 完全一致，
            # 每轮都通知会让每个实体重写 state、重复序列化全部属性，
            # 白白撑大 recorder 数据库。若云端响应里含每次都变的时间戳，
            # 深比较会恒不相等，退化为默认行为，不会出错。
            always_update=False,
        )
        self.api = api
        self.house_id = str(entry.data[CONF_HOUSE_ID])
        # 令牌一旦轮换就立刻落盘，否则插件重启后旧 refreshToken 已失效
        api.set_token_updated_callback(self._handle_token_updated)

    @callback
    def _handle_token_updated(self, access_token: str, refresh_token: str) -> None:
        """把轮换后的 accessToken 与 refreshToken **成对、一次性**写回 config entry。

        服务端刷新后旧 accessToken 立即失效且 refreshToken 同时轮换，
        少写任何一个都会让下次启动或下次请求直接掉线，所以这里只调用一次
        async_update_entry，并且两个值放在同一份 data 里一起提交。
        """
        entry = self.config_entry
        if entry is None:
            return
        if (
            entry.data.get(CONF_ACCESS_TOKEN) == access_token
            and entry.data.get(CONF_REFRESH_TOKEN) == refresh_token
        ):
            return

        data = dict(entry.data)
        data[CONF_ACCESS_TOKEN] = access_token
        data[CONF_REFRESH_TOKEN] = refresh_token
        self.hass.config_entries.async_update_entry(entry, data=data)
        _LOGGER.debug("已保存轮换后的 accessToken / refreshToken")

    async def _async_update_data(self) -> DeviceSnapshot:
        try:
            devices = await self.api.list_devices(self.house_id)
        except RemacAuthError as err:
            # 刷新也救不回来：抛给 HA 触发 reauth，让用户重新输入密码
            raise ConfigEntryAuthFailed(str(err)) from err
        except RemacConnectionError as err:
            raise UpdateFailed(f"连接云邻e家失败: {err}") from err
        except RemacApiError as err:
            raise UpdateFailed(f"云邻e家接口返回错误: {err}") from err

        snapshot: DeviceSnapshot = {}
        for device in devices:
            key = device_key(device)
            if not key:
                _LOGGER.debug("设备缺少 devCode/identifier，已跳过: %s", device)
                continue
            snapshot[key] = device
        return snapshot
