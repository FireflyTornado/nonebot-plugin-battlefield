# 0.5.0.dev0 Ubuntu 原地升级与回退

## 安装和升级

在 Ubuntu 24.04 上使用实际运行 NoneBot 的 Python 3.11 或更新版本。停止 Bot，备份配置及 SQLite 绑定库。若使用 WAL，将与数据库同目录的 WAL 一起备份，或用 SQLite 在线备份创建一致副本。保留实机已验收的 0.4.0 Wheel，沿用原虚拟环境、OneBot V11 连接和工作目录。

```sh
python -m pip install --upgrade ./nonebot_plugin_battlefield-0.5.0.dev0-py3-none-any.whl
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
- 首次重启可沿用原配置，以纯 GameTools 验证查询。确认授权覆盖实际群聊后，设置 `BATTLEFIELD_BF_MANAGER_ENABLED=true`。通过 systemd 的受限环境文件或宿主密钥工具将 `BATTLEFIELD_BF_MANAGER_API_KEY` 注入进程。密钥环境文件应由服务管理者保管，权限设为 `0600`，与 NoneBot dotenv 分开。
- 主备顺序用 `BATTLEFIELD_PRIMARY_PROVIDER` 设置。bf-manager 缓存默认 0，正值以站方许可为准。按实际配额配置每分钟和每日预算，多个实例共用同一 Key 时须分配额度。

## 验证与回退

1. 重启后核对版本号和启用的来源。用现有绑定及经核实的 `#PersonaID` 分别运行 `/bf1 stats` 和 `/bf1 stats --text`，核对来源标识。
2. 在 QQ 检查武器与载具的 5/10 项列表、兵种海报及服务器视图。启用 bf-manager 后，可用已知有 Burton LMR 的玩家验证两种变体。
3. 如需临时停用 bf-manager，设置 `BATTLEFIELD_BF_MANAGER_ENABLED=false` 并重启。如需回退版本，停止 Bot、备份当前绑定库、撤除 bf-manager 专用配置和凭据注入，再安装保留的正式 0.4.0 Wheel。

```sh
python -m pip install --force-reinstall --no-deps ./nonebot_plugin_battlefield-0.4.0-py3-none-any.whl
python -m pip check
```

使用命令中的 `--no-deps` 前，确认宿主已有回退版本需要的全部依赖。重启后核对版本与已有绑定。
