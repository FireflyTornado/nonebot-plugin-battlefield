# nonebot-plugin-battlefield

为 NoneBot2 提供战地系列共用的 EAID 绑定，以及《战地1》的玩家战绩、服务器搜索、服务器详情和在线统计。`0.3.0` 使用 OneBot V11 接收群聊和私聊消息，默认查询 PC 平台，以中文纯文本回复。

## 指令

| 指令 | 功能 | BF1 子指令中文别名 |
| --- | --- | --- |
| `/bfbind <EAID>` | 保存或更换查询用的 EAID。重复提交同一 EAID 时提示已绑定。 | |
| `/bfunbind` | 解除当前绑定。重复解绑会提示当前没有绑定。 | |
| `/bfme` | 查看当前绑定。 | |
| `/bfhelp` | 查看指令和选项。 | |
| `/bf1 stats [玩家]` | 基础战绩。 | `战绩` |
| `/bf1 weapons [玩家]` | 武器战绩，默认按击杀数取前 5 项。 | `武器` |
| `/bf1 vehicles [玩家]` | 载具战绩，默认按击杀数取前 5 项。 | `载具` |
| `/bf1 classes [玩家]` | 兵种战绩。 | `兵种` |
| `/bf1 modes [玩家]` | 游戏模式战绩。 | `模式` |
| `/bf1 servers <关键词>` | 搜索服务器，可按地区、平台、模式或空位筛选。 | `服务器` |
| `/bf1 server <GameID>` | 查询服务器详情，可切换到轮换地图或设置。 | `服务器详情` |
| `/bf1 status` | 查询指定平台的全球及各地区在线统计。 | `在线` |

五种查询均支持省略玩家、填写 EAID 或填写 `#PersonaID`。省略时使用当前绑定。直接指定的玩家不会写入绑定。Persona ID 对应 GameTools 的 `playerid` 参数，接受 `1` 到 `9223372036854775807` 的 ASCII 正整数，须加 `#` 前缀且无前导零。纯数字但没有 `#` 的输入仍按 EAID 校验。

```text
/bf1 stats
/bf1 stats #794397421
/bf1 weapons ExampleEAID --limit 10
/bf1 weapons --name "SMLE MKIII"
/bf1 vehicles ExampleEAID --name "Heavy Tank"
/bf1 兵种
/bf1 模式 #794397421
```

武器和载具可以指定 `--limit 1` 到 `--limit 10`，或使用 `--name "完整装备名称"`。选项放在可选的玩家参数后，每次用一个选项。名称包含空格时用英文单引号或双引号括起来。匹配时忽略大小写和连续空白的差异，按完整名称匹配。多条同名记录会提示重名并列出最多三条候选。以 `--` 开头的 EAID 在装备查询中可以用单独的 `--` 标记，例如 `/bf1 weapons -- --Example`。

装备击杀数相同的条目并列，保持上游顺序，下一名次按实际占用的条数计算。截取上限时，并列条目也计入条数。缺少击杀数的有效条目排在零击杀条目之后，且无名次。兵种和模式按上游顺序各最多列 12 项。详细战绩消息最多 1,800 字符，受长度限制时会提示展示条数。

EAID 绑定仅用于快捷查询。保存时校验格式，查询时由 GameTools 判断玩家是否存在。每个「适配器名称 + 发送者用户 ID」可保存一个 EAID，同一个 QQ 用户可跨群聊和私聊使用绑定，不同用户也可以绑定同一个 EAID。匿名群消息可以直接指定玩家查询。EAID 接受 4–16 位英文字母、数字、下划线或连字符，至少含一个字母或数字，大小写按原样保存和查询。[EA 帮助](https://help.ea.com/en/articles/ea-account/how-to-create-ea-id/)

### 服务器搜索、详情和在线状态

三类服务器指令可直接使用，包括匿名群消息。平台默认为 `BATTLEFIELD_DEFAULT_PLATFORM`，也可在每条指令使用 `--platform pc`、`--platform ps4` 或 `--platform xboxone`。

```text
/bf1 servers Conquest
/bf1 服务器 "All Maps" --region asia --platform pc --limit 10
/bf1 servers Operations --mode Operations --slots oneToFive
/bf1 server 11545730430276 --platform pc
/bf1 服务器详情 11545730430276 --rotation
/bf1 server 11545730430276 --settings
/bf1 status
/bf1 在线 --platform ps4
/bf1 status --platform xboxone
```

搜索关键词可以包含空格，选项放在关键词之后。可用英文引号包住关键词，默认向上游请求 5 条，`--limit` 可设为 1–10。列表保留 GameTools 返回顺序，消息过长时只显示前面的完整条目。

| 搜索选项 | 取值 |
| --- | --- |
| `--region` | `all`（默认不限）、`asia`、`eu`、`nam`、`sam`、`au`、`oc`。这组值来自 BF1 搜索接口说明，在线统计可能列出更多区域。 |
| `--mode` | `Conquest`、`BreakthroughLarge`、`Breakthrough`、`Rush`、`Domination`、`TeamDeathMatch`、`Possession`、`TugOfWar`、`ZoneControl`、`AirAssault`。`Operations` 和 `行动` 会发送 `BreakthroughLarge`，也接受 `征服`、`突袭` 和 `团队死斗`。 |
| `--slots` | `none`、`oneToFive`、`sixToTen`、`tenPlus`，一次指定一种 GameTools 空位筛选。 |

详情使用搜索结果给出的 GameID，并选择同一平台。示例 ID 仅用于展示语法，服务器重开或关闭后请重新搜索。GameID 按 1–20 位 ASCII 数字字符串传递，保留原样且不能全为零。ServerID、GameID 和玩家 Persona ID 各自独立。地图轮换和设置为单独视图，`--rotation` 与 `--settings` 每次可选一个。

## 安装和加载

需要 Python 3.11 或更新版本。在宿主 Bot 所用的环境安装本仓库源码或已构建的 Wheel。

```sh
python -m pip install .
python -m pip install path/to/nonebot_plugin_battlefield-0.3.0-py3-none-any.whl
```

### MC-QQ-Tools

通过宿主的通用外部插件配置加载。`bot/.env` 中已有 `EXTERNAL_PLUGINS` 时，将插件模块名加入原有 JSON 数组。已安装并启用 0.2.0 的实例可直接沿用此配置。

```ini
EXTERNAL_PLUGINS=["nonebot_plugin_battlefield"]
```

### 其他 NoneBot2 实例

在 `nonebot.init()` 和 OneBot V11 适配器注册后、运行前调用 `nonebot.load_plugin("nonebot_plugin_battlefield")`。采用 NoneBot CLI 管理插件的项目也可以在 `pyproject.toml` 的 `[tool.nonebot]` 中将模块名加入 `plugins`。宿主的 `COMMAND_START` 应包含 `/`。

## 配置

0.2.0 的配置项保持有效，两项服务器缓存设置可按需覆盖。可通过宿主 `.env` 或进程环境变量设置。示例见 [.env.example](.env.example)。

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| `BATTLEFIELD_API_BASE_URL` | `https://api.gametools.network` | GameTools API 的 HTTP(S) 基础地址。 |
| `BATTLEFIELD_CONNECT_TIMEOUT` | `3` | 连接超时秒数，最长 60 秒，且受单次请求整体超时限制。 |
| `BATTLEFIELD_REQUEST_TIMEOUT` | `8` | 单次 HTTP 尝试整体超时秒数，最长 60 秒，含读取响应。 |
| `BATTLEFIELD_DEFAULT_PLATFORM` | `pc` | 接受 `pc`、`ps4`、`xboxone`。主机平台的游戏名称可能与 EAID 不同。 |
| `BATTLEFIELD_DEFAULT_LANGUAGE` | `zh-cn` | GameTools 语言标签。装备和模式名称使用上游返回值，回复中的指标标签使用中文。 |
| `BATTLEFIELD_CACHE_TTL` | `60` | 玩家战绩缓存秒数，范围 0–3,600。 |
| `BATTLEFIELD_SERVER_CACHE_TTL` | `10` | 服务器搜索和详情缓存秒数，范围 0–300。 |
| `BATTLEFIELD_STATUS_CACHE_TTL` | `30` | 在线统计缓存秒数，范围 0–300。 |
| `BATTLEFIELD_DB_PATH` | `data/battlefield/bindings.sqlite3` | 绑定数据库。相对路径以插件加载时的宿主工作目录为基准。 |

## GameTools 字段映射

一次命令只请求对应的 BF1 接口。玩家战绩接口发送 `platform`、`lang`，并在 `name` 和 `playerid` 之间选择一项。`oid` 和响应的 `userId` 是独立标识，用户输入的 `#PersonaID` 只传入 `playerid`。字段映射结合 OpenAPI 和真实响应核对。[Swagger](https://api.gametools.network/docs) · [OpenAPI](https://api.gametools.network/openapi.json)

| 指令 | 接口 | 传 `format_values=false` | 上游字段及含义 |
| --- | --- | --- | --- |
| `stats` | `/bf1/stats/` | 是 | `userName` 玩家名，`rank` 等级，`secondsPlayed` / `timePlayed` 时长，`kills` / `deaths` 击杀和死亡，`killDeath` 击杀死亡比，`killsPerMinute` KPM，`scorePerMinute` SPM，`winPercent` 胜率。`wins` / `loses` 可用于推导胜率。 |
| `weapons` | `/bf1/weapons/` | 是 | `weapons[]` 的 `weaponName` 名称，`type` 类别，`kills` 击杀，`timeEquipped` 装备秒数，`killsPerMinute` KPM，`accuracy` 命中率，`headshotKills` 爆头击杀数，`headshots` 爆头率。`shotsHit` / `shotsFired` 可用于推导命中率。 |
| `vehicles` | `/bf1/vehicles/` | | `vehicles[]` 的 `vehicleName` 名称，`type` 类别，`kills` 击杀，`destroyed` 摧毁数，`timeIn` 使用秒数，`killsPerMinute` KPM。 |
| `classes` | `/bf1/classes/` | | `classes[]` 的 `className` 兵种，`kills` 击杀，`secondsPlayed` / `timePlayed` 时长，`score` 得分，`kpm` KPM。 |
| `modes` | `/bf1/gamemode/` | 是 | `gamemodes[]` 的 `gamemodeName` 模式名，`wins` / `losses` 胜负场，`winPercent` 胜率，`score` 得分。模式名与得分来自实测响应，当前 OpenAPI 的 `FrostbiteGamemodeInfo` 未声明它们。 |

明细先采用上游有效数值。数值百分比 `51.84` 和带百分号的 `"51.84%"` 都显示为 `51.84%`。比率字段缺失或为 `null` 时，只在分子、分母可靠且分母大于零的情况下推导。格式化时长可解析天、小时、分钟、秒和小数秒，显示到秒。有效的 `0` 会显示，非法字段会省略。空数组显示暂无战绩。非空数组如果没有任何可解析记录，会提示上游数据异常。

支持 `lang` 的接口会使用配置值，GameTools 的某些条目在 `zh-cn` 下仍使用英文。精确筛选应使用实际返回的装备全名。同名条目可能代表不同记录，例如公开测试样本包含重复的 `Ammo Pouch`。

### 服务器接口及统计口径

| 指令 | 接口及请求参数 | 实际返回字段 |
| --- | --- | --- |
| `servers` | `GET /bf1/servers/`，`name`、`platform`、`limit`、`lang`，按需传 `region`、`gamemode_filters`、`player_filters`。 | `servers[]` 中 `prefix` 名称、`currentMap` 地图、`mode` 模式、`region` 地区、`playerAmount` 玩家数、`maxPlayers` 容量、`inQue` 排队数、`gameId`、`official`。也识别 OpenAPI 示例的 `maxPlayerAmount` 容量字段。 |
| `server` | `GET /bf1/detailedserver/`，`gameid`、`platform`、`lang`。实测只传 GameID 即可定位，无需附带 `name`。 | `prefix`、`description`、`gameId`、`serverId`、`region`、`currentMap`、`mode`、`playerAmount`、`maxPlayerAmount`、`inQueue`、`official`、`favorites`。实测 `favorites` 为数字字符串，也接受整数。`rotation[]` 使用 `mapname` 和 `mode`。`settings` 使用上游定义的五个分组。 |
| `status` | `GET /bf1/status/`，只传 `platform`。 | `regions` 实测为区域字典，兼容文档示例中的数组。`ALL` 表示该平台全球总计，其他键为地区。`amounts.soldierAmount`、`serverAmount` 分别是玩家和服务器数。`diceSoldierAmount`、`diceServerAmount` 及 `communitySoldierAmount`、`communityServerAmount` 用于官方和社区分类。 |

在线数是 GameTools 采集到的 BF1 服务器数据。总计直接取该平台的 `ALL`，官方与社区数据单列，排队和观战人数有独立字段，均不加进玩家数。上游缺少总计时仅列出可用地区，缺失地区不按零处理。PC、PS4、Xbox One 分别查询，接口没有提供可核实的采集时间。搜索与详情的接口说明标注上游有约 10 秒缓存。[GameTools Swagger](https://api.gametools.network/docs)

搜索返回空数组时回复没有匹配结果。详情的 GameID 失效或服务器无法查询时提示重新搜索。搜索不逐个获取详情，明细视图复用同一个详情响应。

## 缓存、并发与资源限制

- 整个插件共用一个 HTTP 连接池、8 个在途查询额度和 256 项成功缓存。缓存键由游戏、查询类型与实际 API 参数组成。服务器搜索的关键词、筛选条件和请求数分别隔离。地图轮换和设置只影响展示，复用 GameID 的详情缓存。在线接口只使用平台区分缓存。
- 玩家战绩、服务器、在线统计默认分别缓存 60、10、30 秒。对应 TTL 设为 `0` 时仍合并并发同一查询。正常空搜索可缓存，失败结果不缓存。查询均由指令触发。
- 网络错误、超时和部分 5xx 状态最多重试一次。429 依据 `Retry-After` 暂停整个插件向 GameTools 发起新请求，缺少有效值时默认暂停 5 秒。
- 请求流式读取最多 512 KiB 的 JSON，要求 API 或镜像遵循 `Accept-Encoding: identity`。服务器消息上限为 1,800 字符，描述、列表和单项字符串也有独立上限。插件关闭时取消未完成查询并释放网络资源。
- SQLite 使用原有复合主键、参数化 SQL 和事务，文件操作在线程中执行。数据库结构仍为 v1。日志使用 `[Battlefield]` 标识，记录失败类别而不输出完整上游响应。

## Ubuntu 原地升级与回退

从 0.2.0 升级可沿用原 `EXTERNAL_PLUGINS`、`BATTLEFIELD_*` 设置和绑定库。把两个版本的 Wheel 放到发布目录，先用 `systemctl show` 核对实际 Bot 服务、解释器和工作目录，并确认已有依赖健康。下面的路径采用 MC-QQ-Tools 的 systemd 模板，`wheel_dir` 需替换为实际路径。

```sh
bot_python=/opt/mc-qq-auth/bot/.venv/bin/python
wheel_dir=/path/to/release
sudo systemctl show mc-qq-bot.service -p ExecStart -p WorkingDirectory
sudo "$bot_python" -m pip check
```

可使用 SQLite 的 `.backup` 命令备份实际 `BATTLEFIELD_DB_PATH`。默认路径示例如下，配置为其他路径时使用实际文件。

```sh
db=/opt/mc-qq-auth/bot/data/battlefield/bindings.sqlite3
sudo sqlite3 -readonly "$db" ".backup '${db}.before-0.3.0.bak'"
```

安装 Wheel，检查依赖，然后重启 Bot 服务。`--no-deps` 适用于已正常运行 0.2.0 且通过 `pip check` 的环境，可保留宿主锁定的共享依赖版本。

```sh
sudo "$bot_python" -m pip install --no-deps --upgrade \
  "$wheel_dir/nonebot_plugin_battlefield-0.3.0-py3-none-any.whl"
sudo "$bot_python" -m pip check
sudo systemctl restart mc-qq-bot.service
sudo journalctl -u mc-qq-bot.service -n 80 --no-pager
```

确认 `[EXTERNAL_PLUGINS]` 显示加载成功并检查 QQ 连接。先用已绑定账户发送 `/bfme` 和 `/bf1 stats`，再用未绑定账户搜索服务器，复制返回的 GameID 并选择同一平台查看详情、轮换和设置。分别查询 PC、PS4 和 Xbox One 的在线状态，并核对总计、地区与分类。

回退时，在同一虚拟环境安装 0.2.0 Wheel，通过依赖检查后重启 Bot。0.2.0 可直接读写现有 SQLite 文件。

```sh
sudo "$bot_python" -m pip install --no-deps \
  "$wheel_dir/nonebot_plugin_battlefield-0.2.0-py3-none-any.whl"
sudo "$bot_python" -m pip check
sudo systemctl restart mc-qq-bot.service
```

## 本地检查与打包

自动化测试使用临时 SQLite、模拟 HTTP 和 OneBot 消息事件。

```sh
python -m pip install -e ".[dev]"
python -m pip check
python -m ruff check src tests
python -m ruff format --check src tests
python -m compileall -q src tests
python -m unittest discover -v
python -m build
```

`dist/` 会生成 `nonebot_plugin_battlefield-0.3.0-py3-none-any.whl` 和 `nonebot_plugin_battlefield-0.3.0.tar.gz`。
