"""云邻e家（睿住 REMAC）集成常量。"""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "remac_home"
MANUFACTURER: Final = "睿住智能（REMAC）"

# ---------------------------------------------------------------------------
# 云端基础信息
# ---------------------------------------------------------------------------
BASE_URL: Final = "https://app.smartmideazy.com"

# 所有 POST 的 query string 固定携带 appId / src / stamp
APP_ID: Final = "1010"
SRC: Final = "23"

# 通用请求头
LANGUAGE: Final = "zh_CN"
USER_AGENT: Final = "SmartLifeCommunity/3.4.0 (iPhone; iOS 27.4; Scale/3.00)"
X_PACKAGES_ENV: Final = "xxxx"

# App 上报的客户端信息，其中 deviceId 在运行时用配置项填充
APP_AGENT_TEMPLATE: Final = {
    "buildVersion": "260617.2",
    "os": "27.4",
    "clientType": "iOS",
    "model": "iPhone17,3",
    "version": "3.4.0",
}

# ---------------------------------------------------------------------------
# 接口路径（全部 POST + JSON）
# ---------------------------------------------------------------------------
# 取 RSA 公钥，无需鉴权
PATH_RSA_CONFIG: Final = "/sl/home/config/getConfig"
# 手机号 + 密码登录，无需鉴权
PATH_LOGIN: Final = "/sl/cas/authorize/token"
# 刷新令牌，无需鉴权（refreshToken + deviceId 即凭证）
PATH_TOKEN_REFRESH: Final = "/sl/cas/authorize/token/refresh"
# 以下接口都需要 authorization 头
PATH_HOUSE_LIST: Final = "/sl/home/house/list"
PATH_DEVICE_LIST: Final = "/sl/home/device/v2/list"
PATH_DEVICE_CONTROL: Final = "/sl/home/device/gateway/control"

# device/v2/list 需要显式声明返回哪些字段，其中 switches 用于推断开关路数
DEVICE_LIST_FIELDS: Final = [
    "domain",
    "house",
    "master",
    "status",
    "switches",
    "orviboUid",
    "remote",
    "isVirtual",
    "extraAttr",
    "td",
]

# ---------------------------------------------------------------------------
# 轮询与网络
# ---------------------------------------------------------------------------
# 默认 60 秒。设备状态读的是云端缓存，不唤醒终端设备，所以调长间隔不会增加
# 设备耗电，只会影响「在别处操作后 HA 多久同步到」；在 HA 里开关有乐观更新兜底。
DEFAULT_SCAN_INTERVAL: Final = timedelta(seconds=60)
# 选项里允许的取值范围（秒）
MIN_SCAN_INTERVAL: Final = 30
MAX_SCAN_INTERVAL: Final = 600
DEFAULT_TIMEOUT: Final = 20

# ---------------------------------------------------------------------------
# 配置项
# ---------------------------------------------------------------------------
# 登录表单字段（密码只在登录瞬间使用，绝不写入 config entry）
CONF_MOBILE: Final = "mobile"
CONF_PASSWORD: Final = "password"
CONF_CLIENT_NAME: Final = "client_name"
# 登录成功后由服务端下发的一对令牌，access 约 2 小时、refresh 约 60 天
CONF_ACCESS_TOKEN: Final = "access_token"
CONF_REFRESH_TOKEN: Final = "refresh_token"
# 每个 config entry 独立生成的客户端标识，参与服务端会话归属判定
CONF_DEVICE_ID: Final = "device_id"
CONF_HOUSE_ID: Final = "house_id"
CONF_HOUSE_NAME: Final = "house_name"
# 存在 entry.options 里（与登录信息分开），用户可在集成选项页调整
CONF_SCAN_INTERVAL: Final = "scan_interval"

# 客户端名只是给用户自己看的标识，默认值仅用于表单预填
DEFAULT_CLIENT_NAME: Final = "Home Assistant"

# ---------------------------------------------------------------------------
# 云端错误码
# ---------------------------------------------------------------------------
# 令牌失效（实测）。刷新成功后旧 accessToken 立即失效，所以任何业务接口
# 返回 3000 都意味着“需要用 refreshToken 换一对新令牌”。
AUTH_ERROR_CODES: Final = frozenset({3000})
# 账号不存在（实测："用户不存在，请注册(11005)"）
ERROR_ACCOUNT_NOT_FOUND: Final = 3156

# ---------------------------------------------------------------------------
# 设备类型判定
# ---------------------------------------------------------------------------
# 以下设备本期只生成 Status 传感器，不生成可控实体
UNSUPPORTED_MODEL_PREFIXES: Final = (
    "0xac",  # 美的/睿住空调，例如 0xAC-msmart
    "dooya.curtain",  # 杜亚窗帘电机
    "remac.curtain",
    "midea.curtain",
)
UNSUPPORTED_CATEGORY_KEYWORDS: Final = (
    "curtain",
    "air_conditioner",
    "airconditioner",
    "bath_heater",
)

# ---------------------------------------------------------------------------
# TODO(空调 / 窗帘 / 浴霸等未支持的设备类型)
# ---------------------------------------------------------------------------
# 这些设备的状态能从 tdStatus 完整拿到，但控制命令结构还需要抓包确认，
# 因此本期既不生成实体，也不下发命令（避免把设备搞成异常状态）。
#
# 空调（modelId 以 0xAC 开头，如 0xAC-msmart）：
#   tdStatus 已确认的键：power / setTemper / curTemper / operationMode / windSpeed /
#   dry / eco / purifier / natural_wind / wind_swing_* / error_code ...
#   control 的 command 结构未知，候选写法：
#     {"power": "on"} / {"power": 1}
#     {"setTemper": 2600}（注意单位是 0.01℃，2700 = 27℃）
#     {"operationMode": "cool"}（cool / heat / auto / dry / fan）
#     {"windSpeed": "middle"}（auto / low / middle / high）
#   是否需要用 {"applianceid": "..."} 携带子设备号、是否要一次下发多个键、
#   是否需要类似 {"switch_1": {...}} 的外层包装，全部待抓包确认。
#
# 窗帘（配置中心里出现过 dooya.curtain.001/002/003，description 为
#   curtain_level 或 curtain_percent）：
#   候选写法 {"curtain_1": {"CurtainPosition": 0-100}}，开合/停止指令待确认。
#
# 浴霸（示例设备“主卫浴霸面板”，identifier 1C34F1FFFE6AC8D0）：
#   照明/取暖/换气/吹风各自对应哪一路 switch_N 或独立键名，待确认。
#
# 落地方式：抓包拿到真实 gateway/control 请求体后，在 switch.py 旁边新增
# climate.py / cover.py 等平台，并把命令构造函数集中放到一个映射表里复用。
#
# TODO(短信验证码登录)：服务端另有验证码登录通道，尚未抓包，
# 补齐后可在 config_flow 里加一个认证方式选择步骤。
