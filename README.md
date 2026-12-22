# 云邻e家 Home Assistant 集成（remac_home_ha）

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)

通过云邻e家（美的置业 · 睿住 REMAC Home OS）的云 API，把家里的 Zigbee 开关、传感器等设备接入 Home Assistant。

> **非官方集成**。接口来自社区对云邻e家 App 的分析，睿住官方随时可能变更协议导致集成失效，仅供学习与个人使用。

## 功能

- 手机号 + 密码登录，令牌自动刷新与持久化（accessToken 2 小时 / refreshToken 60 天轮换，无需反复登录）
- 自动发现所选家庭下的全部设备，按房间自动分区
- 开关类设备：按路数生成开关实体（多路面板每路一个，支持读取每路自定义名称）
- 每台设备一个「状态」诊断传感器，属性里展开全部设备状态（与 [midea_auto_cloud](https://github.com/sususweet/midea_auto_cloud) 的 Status 传感器思路一致）
- 下发命令后乐观更新状态，设备实际状态在下次轮询后自动对齐
- 轮询间隔默认 60 秒，可在集成「配置」页调整（30～600 秒）；读的是云端缓存，不会唤醒设备，调长间隔不影响设备耗电

## ⚠️ 独占模式（重要）

睿住云服务端为**账号级单会话**策略：本集成登录后，同一账号在手机 App 上的会话会被顶下线，反之亦然。

- 集成登录期间，手机 App 将无法使用（会提示重新登录）
- 在手机上重新登录 App 后，本集成的令牌失效，HA 会弹出「需要重新认证」，重新输入密码即可
- 适合「以 HA 为主控制端」的用法；如需两边同时用，请等待后续支持验证码登录或官方开放多会话

## 安装

### HACS（推荐）

1. HACS → 右上角 ⋮ → 自定义存储库（Custom repositories）
2. 仓库地址填 `https://github.com/takeeasyman/remac_home_ha`，类别选「集成」
3. 回到 HACS 搜索「云邻e家」并下载，然后重启 Home Assistant

### 手动安装

```bash
git clone https://github.com/takeeasyman/remac_home_ha.git
cp -r remac_home_ha/custom_components/remac_home <你的HA配置目录>/custom_components/
```

重启 Home Assistant 后：设置 → 设备与服务 → 添加集成 → 搜索「云邻e家」。

## 配置

1. 输入手机号和密码（密码仅在登录时使用 RSA 加密传输，不会明文保存；HA 中只保存令牌）
2. 从下拉框选择要同步的家庭（选项中会标注设备数量）

登录成功的令牌保存在 HA 配置存储中，刷新后自动轮换并写回，正常情况下不需要再次输入密码。

## 已支持 / 计划中

| 设备类型 | 状态 |
|---|---|
| 开关面板（含多路） | ✅ 可控 |
| 全部设备的状态传感器 | ✅ |
| 空调（`0xAC-msmart`） | 🚧 仅状态，控制待适配 |
| 窗帘（`dooya.curtain.*`） | 🚧 仅状态，控制待适配 |
| 浴霸面板 | 🚧 仅状态，控制待适配 |

空调 / 窗帘 / 浴霸的控制命令结构尚未确认，欢迎在 App 中操作这几类设备并抓包提 Issue 协助适配。

## 致谢

- [midea_auto_cloud](https://github.com/sususweet/midea_auto_cloud) — 集成结构与 Status 诊断传感器的设计参考
- [blutter](https://github.com/worawit/blutter) — Flutter AOT 逆向工具，登录协议分析依赖它

## License

[MIT](LICENSE)
