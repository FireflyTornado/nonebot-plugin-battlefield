# 0.4.0 部署与回退

## 安装和升级

使用实际运行 NoneBot 的 Python 3.11 或更新版本。在 Ubuntu 24.04 上沿用宿主虚拟环境、OneBot V11 连接和工作目录。升级前备份绑定数据库和宿主配置，保留当前可用的 Wheel。

```sh
python -m pip install --upgrade ./nonebot_plugin_battlefield-0.4.0-py3-none-any.whl
python -m pip check
```

安装会校验现有依赖并补齐 OpenCC。离线部署时使用与目标解释器、CPU 架构及操作系统相符的依赖 Wheel。宿主的外部插件模块名为 `nonebot_plugin_battlefield`，命令前缀为 `/`。SQLite v2 兼容 dev2 和 dev3，已有 EAID 与平台 Persona ID 随当前绑定库保留。

## 配置与本地文件

配置项及默认值见 [README](README.md#配置) 和 [.env.example](.env.example)。

- `BATTLEFIELD_DEFAULT_LANGUAGE` 未设置时使用 `zh-tw`。已有的显式语言设置继续生效。图片和文字采用同一套词表与 OpenCC 转换。
- `BATTLEFIELD_DB_PATH` 指向持久化绑定库。相对路径以插件加载时的宿主工作目录为基准。升级时沿用原路径。
- `BATTLEFIELD_OUTPUT_MODE` 可在全局设为 `text`，图片指令也可按次使用 `--text`。图片模式默认 2 个渲染线程和 8 个等待名额。
- `BATTLEFIELD_REMOTE_IMAGES` 默认关闭。将有权使用的海报、头像和其他素材放入配置的本地目录。启用远程图片时，为每个实例配置独立的缓存目录。
- `BATTLEFIELD_NAME_CATALOG_PATH` 可指向本地已审核译名表。实际 `.env`、绑定数据库、缓存、素材及生成的词表应留在宿主数据目录。API 原始快照和评审图使用本地忽略目录，源码仓库仅保留脱敏回归 fixture。

## 验证与回退

1. 重启后核对启动日志的版本号。验证原有绑定、`#PersonaID` 查询、图片和按次文字回复。
2. 在 QQ 中检查武器与载具的 5/10 项列表、兵种海报与服务器视图。图像质量和长图显示以目标 OneBot 实例为准。
3. 如需回退，停止 Bot 并备份当前绑定库，再安装提前保留的 dev3 Wheel。回到 dev2 时，文件名改为相应 dev2 Wheel。

```sh
python -m pip install --force-reinstall --no-deps ./nonebot_plugin_battlefield-0.4.0.dev3-py3-none-any.whl
python -m pip check
```

使用命令中的 `--no-deps` 前，确认宿主已有回退版本需要的全部依赖。重启后核对版本与已有绑定。
