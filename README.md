# nonebot-plugin-battlefield

为 NoneBot2 提供战地系列共用的 EAID 绑定，以及《战地1》的玩家战绩、服务器搜索、服务器详情和在线统计。通过 OneBot V11 接收群聊和私聊消息，默认查询 PC 平台。`0.4.0.dev2` 本地测试版默认以 Pillow 渲染图片，支持按次或全局切换为中文纯文本。

## 指令

| 指令 | 功能 | BF1 子指令中文别名 |
| --- | --- | --- |
| `/bfbind <EAID>` | 保存或更换查询用的 EAID。重复提交同一 EAID 时提示已绑定。 | |
| `/bfunbind` | 解除当前绑定。重复解绑会提示当前没有绑定。 | |
| `/bfme` | 查看当前绑定。 | |
| `/bfhelp` | 查看指令和选项。 | |
| `/bf1 stats [玩家]` | 图片展示基础战绩及击杀前三武器、载具。文字展示原基础战绩。 | `战绩` |
| `/bf1 weapons [玩家]` | 武器战绩，图片默认 2 列 × 5 行，文字默认 5 项。 | `武器` |
| `/bf1 vehicles [玩家]` | 载具战绩，图片默认 2 列 × 5 行，文字默认 5 项。 | `载具` |
| `/bf1 classes [玩家]` | 兵种战绩。 | `兵种` |
| `/bf1 modes [玩家]` | 游戏模式战绩。 | `模式` |
| `/bf1 servers <关键词>` | 搜索服务器，可按地区、平台、模式或空位筛选。 | `服务器` |
| `/bf1 server <GameID>` | 查询服务器详情，可切换到轮换地图或设置。 | `服务器详情` |
| `/bf1 status` | 查询指定平台的全球及各地区在线统计。 | `在线` |

五种查询均支持省略玩家、填写 EAID 或填写 `#PersonaID`。省略时使用当前绑定。直接指定的玩家不会写入绑定。Persona ID 对应 GameTools 的 `playerid` 参数，接受 `1` 到 `9223372036854775807` 的 ASCII 正整数，须加 `#` 前缀且无前导零。纯数字但没有 `#` 的输入仍按 EAID 校验。

```text
/bf1 stats
/bf1 stats #794397421 --text
/bf1 weapons ExampleEAID --limit 13
/bf1 vehicles --rows 3 --cols 3 --limit 8
/bf1 vehicles --by-category --text
/bf1 weapons --name "SMLE MKIII"
/bf1 vehicles ExampleEAID --name "Heavy Tank"
/bf1 兵种
/bf1 模式 #794397421
```

`stats`、`weapons`、`vehicles`、`classes`、`modes`、`servers` 和 `server` 可加 `--text`，例如 `/bf1 server 11545730430276 --rotation --text`。

武器和载具可使用 `--name "完整装备名称"` 或数量和网格选项，放在可选的玩家参数后。带空格的名称用英文单引号或双引号括住。名称可用上游英文、词表收录的简体或繁体写法。匹配忽略大小写和连续空白差异。多条匹配记录会列出最多三条候选。以 `--` 开头的 EAID 可用单独的 `--` 标记，例如 `/bf1 weapons -- --Example`。

`vehicles --by-category` 可按攻击机、轰炸机等类别汇总，与 `--text`、数量及网格参数兼容。汇总限 PC 上已核对的 44 个型号或固定武器，要求同一响应中清单完整、型号标识各出现一次。击杀、摧毁和使用秒数分别相加，某字段缺失时该项总数也缺失。KPM 由合计击杀和使用时间重算，勤务之星每 100 击杀计 1 星。摧毁量是当前类别各型号的统计之和，生涯摧毁量由基础战绩独立提供。使用 `vehicles --name "型号全名"` 可查看具体型号。

- 图片模式接受 `--rows 1–10`、`--cols 1–3`、`--limit 1–20`。仅指定 `--limit` 时保持两列并自动计算行数。显式指定行或列时，另一个维度沿用默认值，显示数量受网格容量、`--limit` 和 20 项总上限约束。
- `--name` 查询独立单件详情，与 `--limit`、`--rows`、`--cols` 互斥。文字列表仅接受 `--limit 1–10`，默认 5 项。图片降级到文字时保留单件选择和显式数量意图，文字最多展示 10 件。
- 图中的勤务星是击杀换算，每 100 击杀计 1 星，击杀未知时省略。兵种竖柱以四大步兵的时长总和为分母，飞行员、坦克兵和骑兵分别列出。分母为零或任一步兵时长缺失时省略比例。

装备击杀数相同的条目并列，保持上游顺序，下一名次按实际占用的条数计算。截取上限时，并列条目也计入条数。缺少击杀数的有效条目排在零击杀条目之后，且无名次。兵种和模式按上游顺序各最多列 12 项。详细战绩消息最多 1,800 字符，受长度限制时会提示展示条数。

EAID 绑定仅用于快捷查询。保存时校验格式，查询时由 GameTools 核实身份。历史 EAID 会保留。已核实的绑定优先按该平台的 Persona ID 查询。每个「适配器名称 + 发送者用户 ID」可保存一个 EAID，同一个 QQ 用户可跨群聊和私聊使用绑定，不同用户也可以绑定同一个 EAID。匿名群消息可以直接指定玩家查询。EAID 接受 4–16 位英文字母、数字、下划线或连字符，至少含一个字母或数字，大小写按原样保存和查询。 [EA 帮助](https://help.ea.com/en/articles/ea-account/how-to-create-ea-id/)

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
python -m pip install path/to/nonebot_plugin_battlefield-0.4.0.dev2-py3-none-any.whl
```

### MC-QQ-Tools

通过宿主的通用外部插件配置加载。`bot/.env` 中已有 `EXTERNAL_PLUGINS` 时，将插件模块名加入原有 JSON 数组。已安装并启用 0.3.0 的实例可沿用此配置。

```ini
EXTERNAL_PLUGINS=["nonebot_plugin_battlefield"]
```

### 其他 NoneBot2 实例

在 `nonebot.init()` 和 OneBot V11 适配器注册后、运行前调用 `nonebot.load_plugin("nonebot_plugin_battlefield")`。采用 NoneBot CLI 管理插件的项目也可以在 `pyproject.toml` 的 `[tool.nonebot]` 中将模块名加入 `plugins`。宿主的 `COMMAND_START` 应包含 `/`。

## 配置

0.3.0 的配置项继续有效。可通过宿主 `.env` 或进程环境变量设置。示例见 [.env.example](.env.example)。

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
| `BATTLEFIELD_OUTPUT_MODE` | `image` | 管理员可设为 `text`，沿用原有文字查询。 |
| `BATTLEFIELD_RENDER_WORKERS` / `BATTLEFIELD_RENDER_WAITING` | `2` / `8` | 并发处理图片和等待任务的额度，范围 1–4 / 0–32。 |
| `BATTLEFIELD_RENDER_TIMEOUT` | `12` | 从入队到 PNG 交付的总等待秒数，最大 60 秒。 |
| `BATTLEFIELD_IMAGE_CACHE_DIR` / `BATTLEFIELD_IMAGE_CACHE_MIB` | `data/battlefield/image-cache` / `128` | 远程素材缓存目录及 MiB 上限。设为 0 时停用远程磁盘缓存。各运行实例应使用独立的可写缓存目录。 |
| `BATTLEFIELD_REMOTE_IMAGES` | `false` | 对已核对使用条件的上游素材启用下载。允许域名见下方。 |
| `BATTLEFIELD_ASSET_WORKERS` / `BATTLEFIELD_ASSET_TIMEOUT` | `4` / `3` | 素材并发上限和每项网络请求的总秒数，范围 1–8 / 大于 0 至 15。 |
| `BATTLEFIELD_NAME_CATALOG_PATH` | 可选 | 运营者核对来源及使用条件后的本地第 1 版译名 JSON。 |
| `BATTLEFIELD_IMAGE_ASSETS_DIR` | 未设置 | 运营者有权使用的本地图像目录。 |
| `BATTLEFIELD_IMAGE_FONT_PATH` | Wheel 随附 Noto Sans SC | 可指定本地 TTF/OTF。相对路径基准同数据库路径。 |

### 本地装备译名资料库

内置第 1 版词表记录已核对的公开称谓、来源和查询别名。运营者可从与 Wheel 对应的源码检出 [生成工具](scripts/prepare_bf1_catalog.py)，使用获准处理的本地 JSON 或人工审核 TSV 构建扩展词表。生成器以同一 Persona ID 和 User ID 下的双语响应做交叉核对，使用实际装备标识或统计及素材字段匹配武器变体，地图用两语种共有的地图封面路径。来源未提供译名、身份不能唯一确定或字段已变动时需查证后补录。完整游戏本地化包的导出和再分发权限尚未确认，Wheel 仅随附内置的小型词表。 [GameTools ReDoc](https://api.gametools.network/redoc) · [OpenCC](https://github.com/BYVoid/OpenCC) · [EA 内容政策](https://help.ea.com/en/articles/security-and-rules/ea-content-policy/)

使用已安装的 OpenCC 命令行，在 Bot 运行环境以外生成 JSON。Windows 上可在单独环境安装官方 Python `OpenCC` 后将 `--opencc opencc` 改为 `--opencc-python`。

```sh
python scripts/prepare_bf1_catalog.py \
  --pair en-player.json zh-tw-player.json \
  --pair en-second-player.json zh-tw-second-player.json \
  --map-pair en-servers.json zh-tw-servers.json \
  --source '填写快照来源及允许本地处理的依据' \
  --opencc opencc --output bf1-local-v1.json --report coverage.json
```

有获准使用的完整清单时，可单独使用 `--reviewed verified.tsv --reviewed-source '填写清单来源及使用依据'`，也可与双语快照合用补齐缺项。TSV 表头依次为 `group`、`id`、`en`、`zh_tw`，列之间用制表符。`group` 为 `weapons`（包含武器变体、配备、近战及投掷物）、`vehicles`（包含固定武器）、`classes`、`modes`、`maps` 或 `categories`。每行填写该组唯一的装备或数据源标识，以及核实的英文、繁体名称。输出为新文件，覆盖率按实际观察条目计算，单独列出未匹配及仅人工核对的名称。

复制生成的 JSON 至宿主数据目录，设置 `BATTLEFIELD_NAME_CATALOG_PATH` 并重启 Bot。检查 `[Battlefield] 已验证并加载本地译名表` 日志中的条数，再用同一装备的英文、繁中、简中全名分别测试 `--name`，并查看图片、文字输出。校验失败会记录告警并回到内置词表。要回退词表，将配置改回前一份已核验的 JSON 或删除此配置后重启。

### 图片素材

Wheel 内置原创横幅、占位头像及 SIL OFL 许可的完整 Noto Sans SC。运营者提供的 `banner.png`、`avatar.png`、`classes-poster.png` 放在素材目录即可覆盖相应位置。兵种海报推荐约 16:9，四个人物按突击、医护、支援、侦察排列。缺海报时用主题底色绘制同样的竖柱和数据，缺装备图时显示同款图片缺失的占位。

指定其他本地素材时，以完整上游 URL 的 UTF-8 SHA-256 加 `.img` 命名。服务器没有地图 URL 时可使用 `map:<上游地图名称>` 算同样的文件名。素材优先读取运营者文件。开启远程后仅从 `eaassets-a.akamaihd.net`、`eaavatarservice.akamaized.net`、`cdn.gametools.network` 下载符合限制的 HTTPS 图片。部署使用游戏内容前需核对许可，并在提供服务的位置标明独立关系。 [EA 内容政策](https://help.ea.com/en/articles/security-and-rules/ea-content-policy/) · [Noto Sans SC 字体及许可](https://github.com/google/fonts/tree/a85815a42757630ce188fdad368c2dfc444d4773/ofl/notosanssc)

## GameTools 字段映射

综合图片优先走 `/bf1/all/`，基础数据有效时允许专项段缺失。无效聚合可按既有数据层规则回到基础战绩。独立专项图片可复用同玩家标识、平台、语言和原始字段口径的有效聚合分段。文字版继续走下表接口。玩家查询发送 `platform`、`lang`，并在 `name` 和 `playerid` 之间选择一项。`oid` 和响应的 `userId` 是独立标识。缓存保留原始取数时间，卡片底部只显示该时间。 [Swagger](https://api.gametools.network/docs) · [OpenAPI](https://api.gametools.network/openapi.json)

| 指令 | 接口 | 传 `format_values=false` | 上游字段及含义 |
| --- | --- | --- | --- |
| `stats` | `/bf1/stats/` | 是 | `userName` 玩家名，`rank` 等级，`secondsPlayed` / `timePlayed` 时长，`kills` / `deaths` 击杀和死亡，`killDeath` 击杀死亡比，`killsPerMinute` KPM，`scorePerMinute` SPM，`winPercent` 胜率。`wins` / `loses` 可用于推导胜率。 |
| `weapons` | `/bf1/weapons/` | 是 | `weapons[]` 的 `weaponName` 名称，`type` 类别，`kills` 击杀，`timeEquipped` 装备秒数，`killsPerMinute` KPM，`accuracy` 命中率，`headshotKills` 爆头击杀数，`headshots` 爆头率。`shotsHit` / `shotsFired` 可用于推导命中率。 |
| `vehicles` | `/bf1/vehicles/` | | `vehicles[]` 的 `vehicleName` 名称，`type` 类别，`kills` 击杀，`destroyed` 摧毁数，`timeIn` 使用秒数，`killsPerMinute` KPM。 |
| `classes` | `/bf1/classes/` | | `classes[]` 的 `className` 兵种，`kills` 击杀，`secondsPlayed` / `timePlayed` 时长，`score` 得分，`kpm` KPM。 |
| `modes` | `/bf1/gamemode/` | 是 | `gamemodes[]` 的 `gamemodeName` 模式名，`wins` / `losses` 胜负场，`winPercent` 胜率，`score` 得分。模式名与得分来自实测响应，当前 OpenAPI 的 `FrostbiteGamemodeInfo` 未声明它们。 |

明细先采用上游有效数值。数值百分比 `51.84` 和带百分号的 `"51.84%"` 都显示为 `51.84%`。比率字段缺失或为 `null` 时，只在分子、分母可靠且分母大于零的情况下推导。格式化时长可解析天、小时、分钟、秒和小数秒，显示到秒。有效的 `0` 会显示，非法字段会省略。空数组显示暂无战绩。非空数组如果没有任何可解析记录，会提示上游数据异常。

支持 `lang` 的接口会使用配置值，GameTools 的某些条目在 `zh-cn` 下仍使用英文。精确筛选应使用实际返回的装备全名。同名条目可能代表不同记录，例如公开测试样本包含重复的 `Ammo Pouch`。

GameTools 可按经核实的 `#PersonaID` 查询，已有 Persona ID 的绑定会沿用该标识。样本中部分改名后的 EAID 未被 GameTools 索引，部分装备也缺上游行。此版本继续使用 GameTools；社区 bf-manager 的身份与武器接口仍需确认持续调用条件，未用于线上查询。已生成的译名表可翻译有记录的装备。 [GameTools ReDoc](https://api.gametools.network/redoc) · [bf-manager 的 Tenko 客户端](https://pypi.org/project/tenko-plugin-bf1/0.1.22/)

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
- SQLite 使用原有复合主键、参数化 SQL 和事务，文件操作在线程中执行。沿用 dev1 的 v2 数据库和已核实的 Persona ID，v1 数据库按既有流程备份后迁移。日志使用 `[Battlefield]` 标识，启动时输出已加载的包版本，错误日志仅记录必要的类别。
- PNG 在线程池渲染，限制为 1200×7000、840 万像素、5 MiB。排队、执行和已经超时但仍在工作的线程始终计入额度。图片忙、生成失败或 OneBot 明确拒绝时直接用已有数据降级为文字。投递结果不明时不重发。
- 素材独立限流，使用 512 项及配置字节上限的磁盘 LRU，正缓存至多 7 天，失败缓存 60 秒。仅允许静态 PNG/JPEG/WebP，远程每件最多 2 MiB，解码最多 400 万像素，拒绝重定向和非公网解析结果。同 URL 合并，临时文件同目录原子替换。

## Ubuntu 24.04 实机验证与升级计划

先在与生产环境同样规格的 Ubuntu 24.04 验证实例使用 Python 3.12、宿主锁定依赖，以及独立测试绑定库和 OneBot 连接。用 `python -m pip check` 和下列命令确认解释器及 Pillow 版本。对 4 核 4 GB 共享服务器先使用默认 2 个渲染线程、8 个等待额度。

```sh
python -m pip check
python -c "import sys, PIL; print(sys.version, PIL.__version__)"
python -m pip install --no-deps --upgrade /path/to/nonebot_plugin_battlefield-0.4.0.dev2-py3-none-any.whl
python -m pip check
```

1. 复制测试用 `bindings.sqlite3`，核对 `/bfme`、指定玩家、绑定玩家、`--text` 和全局 `text` 模式。观察启动日志中的 `0.4.0.dev2`，检查已绑定的 Persona ID 和 `vehicles --by-category`。
2. 在真机 QQ 中检查综合三列、武器 2×5、20 项边界、载具、兵种竖柱、模式、服务器表格及详情三种视图。确认 OneBot 接受内存 Base64 PNG，检查 QQ 压缩后的长卡可读性。
3. 在测试环境跑离线基准并记录 RSS、队列占用、P95 和文字降级。设置测试素材目录以后再验海报及授权装备，模拟断网、缺图、无效字体及重启。
4. 实机通过后安排生产窗口。核对宿主的 systemd 单元、实际解释器和工作目录，先用 SQLite `.backup` 备份绑定库。保持现有 `EXTERNAL_PLUGINS`、数据库路径和依赖锁，使用实际 Bot 虚拟环境安装经确认的 Wheel，通过 `pip check` 后重启并查看日志。
5. 若图片不适合当前宿主，设置 `BATTLEFIELD_OUTPUT_MODE=text` 并重启。若需回退到仅支持 v1 绑定库的旧 Wheel，先停止 Bot 并备份当前数据库，再恢复已校验的 v1 备份，安装旧 Wheel 并运行依赖检查。恢复较早的备份会丢失此后发生的绑定变更。

dev1 的图片功能已在 Ubuntu 和真实 QQ 验证。dev2 为本地测试包，等待本轮 Ubuntu 和 QQ 复测。

## 本地检查与打包

自动化测试使用临时 SQLite、模拟 HTTP 和 OneBot 消息事件。

```sh
python -m pip install -e ".[dev]"
python -m pip check
python -m ruff check src tests scripts
python -m ruff format --check src tests scripts
python -m compileall -q src tests
python -m unittest discover -v
python -m build
```

`python -m build --wheel` 在 `dist/` 生成阶段测试 Wheel。构建包含正式源码、内置译名索引及五个随附资源。回归测试和脱敏 fixture 在源码仓库运行。
