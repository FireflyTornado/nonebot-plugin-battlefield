# 0.5.0rc1 Ubuntu 原地升级与回退

## 安装和升级

在 Ubuntu 24.04 上使用实际运行 NoneBot 的 Python 3.11 或更新版本。停止 Bot，备份配置及 SQLite 绑定库。若使用 WAL，将与数据库同目录的 WAL 一起备份，或用 SQLite 在线备份创建一致副本。保留正在使用的 dev3 Wheel，沿用原虚拟环境、OneBot V11 连接和工作目录。

```sh
python -m pip install --upgrade ./nonebot_plugin_battlefield-0.5.0rc1-py3-none-any.whl
python -m pip check
```

宿主的外部插件模块名为 `nonebot_plugin_battlefield`，命令前缀为 `/`。依赖和 SQLite v2 结构沿用 0.4.0。离线升级时使用与目标解释器、CPU 架构及操作系统相符的依赖 Wheel。

## 配置与本地文件

配置项及默认值见 [README](README.md#配置) 和 [.env.example](.env.example)。

- `BATTLEFIELD_DEFAULT_LANGUAGE` 未设置时使用 `zh-tw`。已有的显式语言设置继续生效。图片和文字采用同一套词表与 OpenCC 转换。
- `BATTLEFIELD_DB_PATH` 指向持久化绑定库。相对路径以插件加载时的宿主工作目录为基准。升级时沿用原路径。
- `BATTLEFIELD_OUTPUT_MODE` 可在全局设为 `text`，图片指令也可按次使用 `--text`。图片模式默认 2 个渲染线程和 8 个等待名额。
- `BATTLEFIELD_REMOTE_IMAGES` 默认关闭。将有权使用的海报、头像和其他素材放入配置的本地目录。启用远程图片时，为每个实例配置独立的缓存目录。
- `BATTLEFIELD_NAME_CATALOG_PATH` 可指向本地已审核译名表。实际 `.env`、绑定数据库、缓存、素材及生成的词表应留在宿主数据目录。API 原始快照和评审图使用本地忽略目录，源码仓库仅保留脱敏回归 fixture。
- 首次重启可沿用原配置，以纯 GameTools 验证查询。确认授权覆盖实际群聊后，在宿主的 `.env` 中设置 `BATTLEFIELD_BF_MANAGER_ENABLED=true` 和 `BATTLEFIELD_BF_MANAGER_API_KEY`。MC-QQ-Tools 使用 `bot/.env`。在 Ubuntu 将含 Key 的文件权限设为 `0600`。普通 NoneBot 使用该方式时须让启动日志保持 `INFO` 或更高，并确保自定义日志输出也过滤启动配置。也可继续通过 systemd 环境文件或宿主密钥工具注入，同名进程环境变量优先。
- 主备顺序用 `BATTLEFIELD_PRIMARY_PROVIDER` 设置。bf-manager 缓存默认 0，正值以站方许可为准。按实际配额配置每分钟和每日预算，多个实例共用同一 Key 时须分配额度。
- 获准分层缓存后可分别设置 `BATTLEFIELD_BF_MANAGER_IDENTITY_CACHE_TTL` 和 `BATTLEFIELD_BF_MANAGER_PROFILE_CACHE_TTL`。获准持久化身份后再开启 `BATTLEFIELD_BF_MANAGER_PERSIST_BINDINGS=true`。启用时，插件为已有数据库生成同目录的 `<库文件名>.v2-*.backup`，检查备份完整性，并在同一事务内建立证据扩展及触发器。原有表和 SQLite `user_version=2` 继续使用。

- `BATTLEFIELD_DISPLAY_TIMEZONE=Asia/Shanghai` 为默认展示时区，原配置可保持不变。换为其他 IANA 时区前确认系统 tzdata 可用。仅图片显示发生变化。
- 远程素材保持默认关闭。核对授权后可启用，或按 [装备补图说明](README.md#装备图片与本地补图) 放置本地图。bf-manager 冷查综合图通常需要 3 个数据请求，冷 EAID 另需搜索和反查。主备顺序和限制沿用 dev3。

## 从 dev3 升级的配置检查

继续使用原来的虚拟环境、SQLite v2 文件、缓存路径、密钥注入和主备顺序。先运行 `sha256sum nonebot_plugin_battlefield-0.5.0rc1-py3-none-any.whl` 与验收报告核对。安装后用 `python -m pip show nonebot-plugin-battlefield` 确认版本。

显式配置的旧值仍优先生效。若原文件中写有 3 秒和 12 秒，删除这两行以采用新默认值，或改成以下设置。

```dotenv
BATTLEFIELD_ASSET_TIMEOUT=5
BATTLEFIELD_RENDER_TIMEOUT=20
```

4 核、4 GB、5 Mbps 共用主机建议先保持 4 路下载、2 个渲染线程、8 个等待名额、128 MiB 缓存。首次验收对比同一玩家冷、热两次十项图片，检查进程常驻内存、CPU、打开文件数及缓存目录大小。不要为排障直接扩容并发或清空缓存。头像 7 天，静态图片 90 天，过期静态图刷新失败可复用至写入后 120 天。详情见 [图片刷新与排障](README.md#图片刷新与排障)。

如果出现限流，按来源检查配额和 Retry-After。单项图片出错可在冷却结束后复查。仅插件调试输出可用于诊断，避免开启会输出完整配置的宿主启动 DEBUG。

## 验证与回退

1. 重启后核对版本号与主备顺序。选一个已绑定且改名的玩家，分别用当前 EAID、旧 EAID 和 `#PersonaID` 查 `stats`、`weapons`、`vehicles`、`classes` 及 `modes`，核对 PID、图文结果及来源标识。
2. 在 QQ 验证武器与载具默认 10 项和 `--limit 5` 列表、综合图、兵种海报、服务器搜索及地图轮换、设置和在线概览。再检查一次 PS4 或 Xbox One 查询的 GameTools 能力回退。启用 bf-manager 后用 `/bf1 stats HanYue_Mewo` 验证两类前三、来源和页脚时间，再用武器及载具专项对照。核对两种 Burton LMR 分开计数且共用资源。用 `/bf1 stats 0FC9GAL --text` 验证文字输出。
3. 如需临时停用 bf-manager，设置 `BATTLEFIELD_BF_MANAGER_ENABLED=false` 并重启。回退版本时先停 Bot 并备份当前绑定库，再安装保留的 dev3 Wheel。dev3 可继续使用同一 SQLite v2 文件及其中的绑定证据。恢复原有超时配置，dev3 将按原先七天策略处理旧缓存。

```sh
python -m pip install --force-reinstall --no-deps ./nonebot_plugin_battlefield-0.5.0.dev3-py3-none-any.whl
python -m pip check
```

回到 0.4.0 时替换 Wheel 文件名，并撤除 bf-manager 专用配置和凭据注入。使用 `--no-deps` 前确认宿主已有回退版本需要的全部依赖。重启后核对版本与已有绑定。

只有需要将数据库恢复到扩展前状态时才使用 `.v2-*.backup`。先在停机状态保留当前库及其配套 WAL／SHM 文件，将备份复制为一个独立的新数据库文件并用 `PRAGMA quick_check` 验证，再把 `BATTLEFIELD_DB_PATH` 指向该文件。该文件以备份时间为界，之后新增或更新的绑定应从当前库保留。从 v1 直接升级时先创建 `.v1-*.backup`。
