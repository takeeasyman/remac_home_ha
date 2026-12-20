"""实体公共基类，以及设备字段的解析工具。

这里集中放设备模型的解析逻辑（唯一标识、状态、开关路数），
switch.py / sensor.py 都复用，避免各平台各写一遍。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN,
    MANUFACTURER,
    UNSUPPORTED_CATEGORY_KEYWORDS,
    UNSUPPORTED_MODEL_PREFIXES,
)

if TYPE_CHECKING:
    # 只在类型检查时导入，避免 entity <-> coordinator 循环导入
    from .coordinator import RemacDataUpdateCoordinator

DeviceDict = dict[str, Any]


# ---------------------------------------------------------------------------
# 设备字段解析
# ---------------------------------------------------------------------------
def device_key(device: DeviceDict) -> str:
    """设备稳定唯一键：优先 identifier（Zigbee MAC / 云 ID），其次 devCode。"""
    return str(device.get("identifier") or device.get("devCode") or "")


def device_name(device: DeviceDict) -> str:
    """设备显示名。"""
    return str(device.get("devName") or device.get("identifier") or "睿住设备")


def get_td_status(device: DeviceDict) -> DeviceDict:
    """取 tdStatus（设备全量状态），非法时返回空字典。"""
    status = device.get("tdStatus")
    return status if isinstance(status, dict) else {}


def to_bool(value: Any) -> bool | None:
    """把 0/1、"on"/"off"、True/False 归一成 bool，无法识别返回 None。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "on", "true", "open", "yes"):
            return True
        if text in ("0", "off", "false", "close", "closed", "no"):
            return False
        try:
            return bool(int(text))
        except ValueError:
            return None
    return None


def infer_switch_channels(device: DeviceDict) -> int:
    """推断开关路数。

    优先看设备对象的 switches 字段（数组或字典）；
    其次从 tdStatus 里的 switch_N 键探测；都没有则当作 1 路。
    """
    switches = device.get("switches")
    if isinstance(switches, (list, tuple)) and switches:
        return len(switches)
    if isinstance(switches, dict) and switches:
        return len(switches)

    channels = 0
    for key in get_td_status(device):
        if not isinstance(key, str) or not key.startswith("switch_"):
            continue
        suffix = key.split("_", 1)[1]
        if suffix.isdigit():
            channels = max(channels, int(suffix))
    return channels or 1


def switch_channel_name(device: DeviceDict, channel: int) -> str | None:
    """取某一路开关的自定义名称（设备上报的 switches[].name）。

    多路面板每一路通常有自己的名字（例如“书房一路开关”），
    拿不到时返回 None，由上层退回默认命名。
    """
    switches = device.get("switches")
    if isinstance(switches, dict):
        entry = switches.get(str(channel)) or switches.get(channel)
        if isinstance(entry, dict) and entry.get("name"):
            return str(entry["name"])
        return None
    if not isinstance(switches, (list, tuple)):
        return None

    for entry in switches:
        if not isinstance(entry, dict):
            continue
        try:
            endpoint = int(entry.get("endpoint"))
        except (TypeError, ValueError):
            continue
        if endpoint == channel and entry.get("name"):
            return str(entry["name"])
    if len(switches) >= channel:
        entry = switches[channel - 1]
        if isinstance(entry, dict) and entry.get("name"):
            return str(entry["name"])
    return None


def switch_channel_state(device: DeviceDict, channel: int) -> bool | None:
    """读取某一路开关状态，兼容多种上报结构。

    tdStatus 里可能是：
      - {"switch_1": {"OnOff": 0}}   （开关面板实测结构）
      - {"switch_1": 1}              （扁平值）
      - {"OnOff": 1}                 （单路设备直接上报）
    """
    status = get_td_status(device)
    raw = status.get(f"switch_{channel}")

    if isinstance(raw, dict):
        for key in ("OnOff", "onOff", "onoff", "power"):
            if key in raw:
                return to_bool(raw[key])
        return None
    if raw is not None:
        return to_bool(raw)

    # 单路设备的状态键可能不带 switch_ 前缀
    if channel == 1:
        for key in ("OnOff", "onOff", "onoff"):
            if key in status:
                return to_bool(status[key])
    return None


def is_unsupported_device(device: DeviceDict) -> bool:
    """空调 / 窗帘 / 浴霸等本期不生成可控实体的设备。

    具体的命令结构缺口见 const.py 里的 TODO。
    """
    model = str(device.get("modelId") or "").lower()
    if any(model.startswith(prefix) for prefix in UNSUPPORTED_MODEL_PREFIXES):
        return True
    if "curtain" in model:
        return True

    category = str(device.get("devCatagory") or device.get("aiCatagory") or "").lower()
    return any(keyword in category for keyword in UNSUPPORTED_CATEGORY_KEYWORDS)


# ---------------------------------------------------------------------------
# 实体基类
# ---------------------------------------------------------------------------
class RemacEntity(CoordinatorEntity):
    """所有云邻e家实体的公共基类。"""

    # 只在类型检查层面收窄 coordinator 类型，运行时不依赖 coordinator 模块
    coordinator: RemacDataUpdateCoordinator

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: RemacDataUpdateCoordinator,
        device: DeviceDict,
    ) -> None:
        super().__init__(coordinator)
        self._device = device
        self._device_key = device_key(device)

    @property
    def remac_device(self) -> DeviceDict:
        """最新一次轮询拿到的设备快照，取不到时退回创建时的初值。"""
        data = self.coordinator.data or {}
        return data.get(self._device_key, self._device)

    @property
    def device_info(self) -> DeviceInfo:
        """设备注册信息：devName 作名称，房间作 suggested_area，网关作 via_device。"""
        device = self.remac_device
        info = DeviceInfo(
            identifiers={(DOMAIN, self._device_key)},
            name=device_name(device),
            manufacturer=MANUFACTURER,
        )

        model = device.get("modelId")
        if model:
            info["model"] = str(model)

        version = device.get("deviceVer")
        if version:
            info["sw_version"] = str(version)

        identifier = device.get("identifier")
        if identifier:
            info["serial_number"] = str(identifier)

        domain = device.get("domain")
        if isinstance(domain, dict) and domain.get("domainName"):
            info["suggested_area"] = str(domain["domainName"])

        master = device.get("master")
        if isinstance(master, dict) and master.get("devCode"):
            # 网关（智慧屏）本身不建实体，只作为上级设备关联
            info["via_device"] = (DOMAIN, str(master["devCode"]))

        return info

    @property
    def available(self) -> bool:
        """协调器成功 + 设备在线才可用。"""
        if not super().available:
            return False
        online = get_td_status(self.remac_device).get("onlineStatus")
        return to_bool(online) is not False


# ---------------------------------------------------------------------------
# 平台通用装载器
# ---------------------------------------------------------------------------
async def async_setup_dynamic_entities(
    coordinator: RemacDataUpdateCoordinator,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    build_entities: Callable[[DeviceDict], list[CoordinatorEntity]],
) -> None:
    """按设备列表批量创建实体，并在后续轮询中补齐新出现的设备/通道。

    build_entities 负责把“一台设备”翻译成“若干实体”，
    实体自身必须在构造时设置 unique_id，这里用 unique_id 去重。
    """
    known_unique_ids: set[str] = set()

    def _collect_new_entities() -> list[CoordinatorEntity]:
        entities: list[CoordinatorEntity] = []
        for device in (coordinator.data or {}).values():
            for entity in build_entities(device):
                unique_id = entity.unique_id
                if not unique_id or unique_id in known_unique_ids:
                    continue
                known_unique_ids.add(unique_id)
                entities.append(entity)
        return entities

    async_add_entities(_collect_new_entities())

    @callback
    def _async_handle_coordinator_update() -> None:
        new_entities = _collect_new_entities()
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_async_handle_coordinator_update))
