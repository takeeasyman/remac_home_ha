"""诊断用传感器：每台设备一个 Status 实体，把 tdStatus 全量展开到属性里。"""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import RemacDataUpdateCoordinator
from .entity import (
    DeviceDict,
    RemacEntity,
    async_setup_dynamic_entities,
    device_key,
    get_td_status,
    to_bool,
)

# 设备对象上除 tdStatus 之外、对排查问题有用的字段
_DEVICE_META_KEYS = (
    "devCode",
    "identifier",
    "modelId",
    "devCatagory",
    "aiCatagory",
    "devType",
    "deviceVer",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """每台设备（含空调/窗帘等未支持控制的设备）都生成一个状态传感器。"""
    coordinator: RemacDataUpdateCoordinator = entry.runtime_data

    def _build_entities(device: DeviceDict) -> list[SensorEntity]:
        key = device_key(device)
        if not key:
            return []
        return [RemacStatusSensor(coordinator, device, f"{key}_status")]

    await async_setup_dynamic_entities(
        coordinator, entry, async_add_entities, _build_entities
    )


class RemacStatusSensor(RemacEntity, SensorEntity):
    """原生值表示在线状态，属性里展开全部状态键，便于调试和后续扩展。"""

    _attr_translation_key = "status"
    _attr_icon = "mdi:cloud-search-outline"

    def __init__(
        self,
        coordinator: RemacDataUpdateCoordinator,
        device: DeviceDict,
        unique_id: str,
    ) -> None:
        super().__init__(coordinator, device)
        self._attr_unique_id = unique_id

    @property
    def native_value(self) -> str:
        online = get_td_status(self.remac_device).get("onlineStatus")
        if online is None:
            return "unknown"
        return "online" if to_bool(online) else "offline"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        device = self.remac_device
        attributes: dict[str, Any] = dict(get_td_status(device))

        domain = device.get("domain")
        attributes["room"] = (
            str(domain.get("domainName")) if isinstance(domain, dict) else None
        )
        for key in _DEVICE_META_KEYS:
            if key in device:
                attributes[key] = device[key]
        return attributes
