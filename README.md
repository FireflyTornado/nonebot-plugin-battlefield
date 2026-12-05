# nonebot-plugin-battlefield

为 NoneBot2 提供战地系列共用的 EAID 绑定和《战地1》基础战绩查询。`0.1.0` 通过 OneBot V11 接收群聊和私聊消息，默认查询 PC 平台，以中文纯文本回复。

## 第一阶段功能

| 指令 | 功能 |
| --- | --- |
| `/bfbind <EAID>` | 保存查询用的 EAID。重复提交同一 EAID 会提示已绑定，提交新的 EAID 会替换原绑定。 |
| `/bfunbind` | 解除当前用户的绑定。重复解绑时会提示当前没有绑定。 |
| `/bfme` | 查看当前用户的绑定。 |
| `/bf1 stats` | 查询已绑定账户的《战地1》基础战绩。 |
| `/bf1 stats <EAID>` | 直接查询指定玩家，任何绑定关系均保持原样。 |
| `/bfhelp` | 查看已支持的指令。 |

绑定用于快捷查询，保存时只做格式校验。账户存在性在查询时由 GameTools 判定，绑定本身不验证 EA 账户所有权。EAID 接受 4–16 位英文字母、数字、下划线或连字符，至少包含一个字母或数字，大小写按原样保存和查询。EA 官方说明了 EAID 的长度要求。[EA 帮助](https://help.ea.com/en/articles/ea-account/how-to-create-ea-id/)

每个「适配器名称 + 发送者用户 ID」只保存一个 EAID。同一个 QQ 用户可以从私聊或不同群使用同一绑定，不同用户可以绑定同一个 EAID。匿名群消息可以直接指定 EAID 查询，账户绑定操作需要可识别的发送者。

战绩消息可显示玩家名称、等级、游戏时长、击杀、死亡、K/D、KPM、SPM 和胜率。遇到部分字段缺失，只显示有可靠数据的项目。基础统计来自 GameTools，缺少比率时可以根据有效的击杀、死亡、游戏时长或胜负场次计算。无法计算的比率会省略。[GameTools BF1 战绩接口](https://skmtc.dev/gametools/apis/stats-api-for-the-battlefield-series/docs/bf1/stats/get)

## 安装和加载

需要 Python 3.11 或更新版本。现有 Bot 应使用它自己的虚拟环境安装插件。

```sh
# 从本仓库源代码安装
python -m pip install .

# 或者安装本项目构建的 wheel
python -m pip install path/to/nonebot_plugin_battlefield-0.1.0-py3-none-any.whl
```

在宿主完成 `nonebot.init()` 和 OneBot V11 适配器注册后、运行前加载插件。对于采用 NoneBot CLI 配置加载插件的项目，也可以把 `nonebot_plugin_battlefield` 加入 `pyproject.toml` 的 `[tool.nonebot]` 中的 `plugins` 列表。

```python
nonebot.load_plugin("nonebot_plugin_battlefield")
```

### 接入现有 `mc-qq-auth-repo` Bot

1. 在宿主所用的 Python 环境中安装插件。原 Bot 已使用 NoneBot2 的 `websockets` 驱动扩展和 OneBot V11。
2. 在宿主 `bot/bot.py` 的 `init_bot()` 中，保持在 `with chdir(BOT_DIR):` 块内，`driver.register_adapter(Adapter)` 之后加上上面的加载调用。该调用可与现有插件加载代码并列。
3. 将需要覆盖的配置写入宿主现有 `bot/.env`。如果宿主已有 `COMMAND_START`，请确认列表含 `/`。默认数据库路径在该宿主中解析为 `bot/data/battlefield/bindings.sqlite3`，也可在配置中指定单独的持久化目录。运行账户需要能够创建及写入该目录和文件。

宿主已注册适配器并配置 QQ 连接，插件随宿主启动和关闭。在部署账号下验证命令和目录权限即可。独立开发可使用任意已配置 OneBot V11 的测试 NoneBot2 实例。

## 配置

通过宿主加载的 `.env` 或进程环境变量设置。示例见 [.env.example](.env.example)。

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| `BATTLEFIELD_API_BASE_URL` | `https://api.gametools.network` | GameTools API 的 HTTP(S) 基础地址。 |
| `BATTLEFIELD_CONNECT_TIMEOUT` | `3` | HTTP 连接超时，单位秒，最长 60 秒，且受单次请求整体超时限制。 |
| `BATTLEFIELD_REQUEST_TIMEOUT` | `8` | 单次 HTTP 尝试整体超时，单位秒，最长 60 秒。 |
| `BATTLEFIELD_DEFAULT_PLATFORM` | `pc` | BF1 默认平台。可传 `pc`、`ps4` 或 `xboxone`，本阶段验证 PC 的 EAID 查询。主机平台的游戏名称与 EAID 可能不同，指令没有单独的平台参数。 |
| `BATTLEFIELD_DEFAULT_LANGUAGE` | `zh-cn` | 传给 GameTools 的语言标签。命令回复使用中文。 |
| `BATTLEFIELD_CACHE_TTL` | `60` | 成功结果的缓存时间，单位秒，范围 0–3600。设为 `0` 可关闭结果缓存，并发同一查询仍会合并。 |
| `BATTLEFIELD_DB_PATH` | `data/battlefield/bindings.sqlite3` | 独立 SQLite 路径。相对路径以插件加载时的宿主工作目录为基准。 |

## 数据与故障处理

- 绑定写入使用参数化 SQL、复合主键与 SQLite 事务，每个用户的并发绑定写入串行提交。数据库初始化会验证文件归属和结构版本，SQLite 操作在线程中执行。
- 战绩查询通过 `GET /bf1/stats/` 发送 `name`、`platform`、`lang` 和 `format_values=false`。该接口也支持 `playerid`，它对应响应的 `id`（BF1 Persona ID）。绑定库只保存通用 EAID，改名后可用 `/bfbind` 更新。[GameTools Swagger](https://api.gametools.network/docs)
- 插件共用一个异步 HTTP 客户端。网络错误、超时和部分 5xx 状态最多重试一次。收到 HTTP 429 时会按 `Retry-After` 等待，缺少有效值时暂停发起新查询 5 秒。失败结果不进入战绩缓存。同时最多处理 8 个不同玩家查询，进程内缓存最多保存 256 个近期成功结果。
- 日志使用 `[Battlefield]` 标识，区分初始化、网络、玩家未找到、数据解析和数据库错误。部分字段缺失和玩家未找到使用 DEBUG 级别。

## 本地检查与打包

在新建的虚拟环境中执行。自动化测试使用临时 SQLite、模拟 HTTP 响应和本地构造的 OneBot 消息事件。

```sh
python -m pip install -e ".[dev]"
python -m pip check
python -m ruff check src tests
python -m ruff format --check src tests
python -m compileall -q src tests
python -m unittest discover -v
python -m build
```

`python -m build` 在 `dist/` 生成 wheel 和源码包，可在独立环境安装和验证。

## 手动测试

1. 在测试 NoneBot2 实例中按上述方式加载插件，`BATTLEFIELD_DB_PATH` 指向测试目录。启动后确认数据库文件已生成，并发送 `/bfhelp` 核对指令。
2. 在尚未绑定的 QQ 账户中发送 `/bf1 stats`，确认回复包含 `/bfbind <EAID>`。再发送 `/bf1 stats <已知的 PC 玩家 EAID>`，确认直接查询成功且 `/bfme` 仍提示未绑定。
3. 发送 `/bfbind <已知的 PC 玩家 EAID>`，重复发送一次核对提示。分别从同一用户的私聊和群聊发送 `/bfme`，应看到同一个绑定。用另一个 QQ 账户发送 `/bfme`，应提示未绑定。
4. 发送 `/bf1 stats`，检查玩家名和可用战绩。再指定另一玩家进行查询，然后用 `/bfme` 确认绑定。发送 `/bfbind <另一 EAID>`，重启测试宿主后确认新绑定仍可读取。
5. 查询一个格式有效但不存在的 EAID，确认收到找不到玩家的提示。发送两次 `/bfunbind` 核对首次和重复解绑提示，再发送 `/bf1 stats` 核对未绑定提示。
