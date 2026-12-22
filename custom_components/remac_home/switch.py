"""开关平台：为每台开关类设备按路数生成 switch_N 实体。"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import RemacError
from .coordinator import RemacDataUpdateCoordinator
from .entity import (
    DeviceDict,
    RemacEntity,
    async_setup_dynamic_entities,
    device_key,
    infer_switch_channels,
    is_unsupported_device,
    switch_channel_name,
    switch_channel_state,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """按设备列表创建开关实体，并在后续轮询中补齐新增设备。"""
    coordinator: RemacDataUpdateCoordinator = entry.runtime_data

    def _build_entities(device: DeviceDict) -> list[SwitchEntity]:
        key = device_key(device)
        if not key or is_unsupported_device(device):
            return []
        return [
            RemacSwitch(coordinator, device, channel, f"{key}_switch_{channel}")
            for channel in range(1, infer_switch_channels(device) + 1)
        ]

    def _device_signature(device: DeviceDict) -> str:
        """设备 key + 开关路数。

        路数参与签名，多路面板首次只上报了部分通道时，后续补齐的通道也能建出来；
        路数不变时签名相同，整台设备不会重复构造实体。
        """
        key = device_key(device)
        return f"{key}:{infer_switch_channels(device)}" if key else ""

    await async_setup_dynamic_entities(
        coordinator,
        entry,
        async_add_entities,
        _build_entities,
        _device_signature,
    )


class RemacSwitch(RemacEntity, SwitchEntity):
    """一路开关。命令固定为 {"switch_N": {"OnOff": 0/1}}。"""

    def __init__(
        self,
        coordinator: RemacDataUpdateCoordinator,
        device: DeviceDict,
        channel: int,
        unique_id: str,
    ) -> None:
        super().__init__(coordinator, device)
        self._channel = channel
        self._attr_unique_id = unique_id
        # 云端状态有 1~3 秒延迟，下发后先乐观更新，等轮询到一致值再交还云端
        self._optimistic_state: bool | None = None

        channel_name = switch_channel_name(device, channel)
        if channel_name:
            self._attr_name = channel_name
        elif infer_switch_channels(device) > 1:
            self._attr_translation_key = "switch_channel"
            self._attr_translation_placeholders = {"channel": str(channel)}

    @property
    def is_on(self) -> bool | None:
        if self._optimistic_state is not None:
            return self._optimistic_state
        return switch_channel_state(self.remac_device, self._channel)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_send_command(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_send_command(False)

    @callback
    def _handle_coordinator_update(self) -> None:
        """云端状态跟上乐观值后，清除本地覆盖。"""
        if (
            self._optimistic_state is not None
            and switch_channel_state(self.remac_device, self._channel)
            == self._optimistic_state
        ):
            self._optimistic_state = None
        super()._handle_coordinator_update()

    async def _async_send_command(self, turn_on: bool) -> None:
        device = self.remac_device
        dev_code = str(device.get("devCode") or "")
        identifier = str(device.get("identifier") or "")
        if not dev_code or not identifier:
            raise HomeAssistantError(
                f"设备 {self.entity_id} 缺少 devCode/identifier，无法下发命令"
            )

        command = {f"switch_{self._channel}": {"OnOff": 1 if turn_on else 0}}
        try:
            await self.coordinator.api.control(dev_code, identifier, command)
        except RemacError as err:
            raise HomeAssistantError(f"下发开关命令失败: {err}") from err

        self._optimistic_state = turn_on
        self.async_write_ha_state()
        # 立即拉一次，尽量缩短界面与设备的不一致窗口
        await self.coordinator.async_request_refresh()
