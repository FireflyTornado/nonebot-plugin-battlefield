# nonebot-plugin-battlefield

为 NoneBot2 提供战地系列共用的 EAID 绑定，以及《战地1》的玩家战绩、服务器搜索、服务器详情和在线统计。通过 OneBot V11 接收群聊和私聊消息，默认查询 PC 平台。`0.5.0rc1` 默认以 Pillow 渲染图片，支持按次或全局切换为中文纯文本。

## 指令

| 指令 | 功能 | BF1 子指令中文别名 |
| --- | --- | --- |
| `/bfbind <EAID>` | 保存或更换查询用的 EAID。重复提交同一 EAID 时提示已绑定。 | |
| `/bfunbind` | 解除当前绑定。重复解绑会提示当前没有绑定。 | |
| `/bfme` | 查看当前绑定。 | |
| `/bfhelp` | 查看指令和选项。 | |
| `/bf1 stats [玩家]` | 图片展示基础战绩及击杀前三武器、载具。文字展示原基础战绩。 | `战绩` |
| `/bf1 weapons [玩家]` | 武器战绩，图片单列横排，图片和文字默认均显示 10 项。 | `武器` |
| `/bf1 vehicles [玩家]` | 载具战绩，图片单列横排，图片和文字默认均显示 10 项。 | `载具` |
| `/bf1 classes [玩家]` | 兵种战绩。 | `兵种` |
| `/bf1 modes [玩家]` | 游戏模式战绩。 | `模式` |
| `/bf1 servers <关键词>` | 搜索服务器，可按地区、平台、模式或空位筛选。 | `服务器` |
| `/bf1 server <GameID>` | 查询服务器详情，可切换到轮换地图或设置。 | `服务器详情` |
| `/bf1 status` | 查询指定平台的全球及各地区在线统计。 | `在线` |

五种玩家查询均支持省略玩家、填写 EAID 或填写 `#PersonaID`。省略时使用当前绑定。直接指定的玩家不会写入绑定。Persona ID 对应 GameTools 的 `playerid` 参数，接受 `1` 到 `9223372036854775807` 的 ASCII 正整数，须加 `#` 前缀且无前导零。纯数字但没有 `#` 的输入仍按 EAID 校验。

```text
/bf1 stats
/bf1 stats #794397421 --text
/bf1 weapons ExampleEAID --limit 10
/bf1 vehicles --limit 8
/bf1 vehicles --by-category --text
/bf1 weapons --name "SMLE MKIII"
/bf1 vehicles ExampleEAID --name "Heavy Tank"
/bf1 兵种
/bf1 模式 #794397421
```

`stats`、`weapons`、`vehicles`、`classes`、`modes`、`servers` 和 `server` 可加 `--text`，例如 `/bf1 server 11545730430276 --rotation --text`。

武器和载具可使用 `--name "完整装备名称"` 或 `--limit 1–10`，放在可选的玩家参数后。带空格的名称用英文单引号或双引号括住。名称可用完整英文、简体或繁体写法。匹配忽略大小写和连续空白差异。多条匹配记录会列出最多三条候选。以 `--` 开头的 EAID 可用单独的 `--` 标记，例如 `/bf1 weapons -- --Example`。

`vehicles --by-category` 可按攻击机、轰炸机等类别汇总，与 `--text` 和 `--limit` 兼容。汇总限 PC 上已核对的 44 个型号或固定武器，要求同一响应中清单完整、型号标识各出现一次。击杀、摧毁和使用秒数分别相加，某字段缺失时该项总数也缺失。KPM 由合计击杀和使用时间重算。摧毁量是当前类别各型号的统计之和，生涯摧毁量由基础战绩独立提供。使用 `vehicles --name "型号全名"` 可查看具体型号。

- 装备图片每行一件，按击杀数降序展示。`--limit` 默认为 10，可选 1–10，对图片、文字和降级回复生效。
- `--name` 查询单件详情，与 `--limit` 互斥。
- 兵种图片展示四大步兵。竖柱以四大步兵的时长总和为分母，分母为零或任一步兵时长缺失时省略比例。文字查询仍列出飞行员、坦克兵和骑兵等现有记录。

装备击杀数相同的条目并列，保持上游顺序，下一名次按实际占用的条数计算。截取上限时，并列条目也计入条数。缺少击杀数的有效条目排在零击杀条目之后，且无名次。兵种和模式按上游顺序各最多列 12 项。详细战绩消息最多 1,800 字符，受长度限制时会提示展示条数。

EAID 绑定用于快捷查询。保存时校验格式，查询时由实际使用的数据源核实身份，保留用户填写的 EAID。含已核实 Persona ID 的绑定优先直接查询该平台的 PID。每个「适配器名称 + 发送者用户 ID」可保存一个 EAID，同一个 QQ 用户可跨群聊和私聊使用绑定，不同用户也可以绑定同一个 EAID。匿名群消息可以直接指定玩家查询。EAID 接受 4–16 位英文字母、数字、下划线或连字符，至少含一个字母或数字，大小写按原样保存和查询。 [EA 帮助](https://help.ea.com/en/articles/ea-account/how-to-create-ea-id/)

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

搜索关键词可以包含空格，选项放在关键词之后。可用英文引号包住关键词，默认向上游请求 5 条，`--limit` 可设为 1–10。列表保留所选来源的返回顺序，消息过长时只显示前面的完整条目。

| 搜索选项 | 取值 |
| --- | --- |
| `--region` | `all`（默认不限）、`asia`、`eu`、`nam`、`sam`、`au`、`oc`。这组值来自 BF1 搜索接口说明，在线统计可能列出更多区域。 |
| `--mode` | `Conquest`、`BreakthroughLarge`、`Breakthrough`、`Rush`、`Domination`、`TeamDeathMatch`、`Possession`、`TugOfWar`、`ZoneControl`、`AirAssault`。`Operations` 和 `行动` 会发送 `BreakthroughLarge`，也接受 `征服`、`突袭` 和 `团队死斗`。 |
| `--slots` | `none`、`oneToFive`、`sixToTen`、`tenPlus`，一次指定一种空位筛选。 |

详情使用搜索结果给出的 GameID，并选择同一平台。示例 ID 仅用于展示语法，服务器重开或关闭后请重新搜索。GameID 按 1–20 位 ASCII 数字字符串传递，保留原样且不能全为零。ServerID、GameID 和玩家 Persona ID 各自独立。地图轮换和设置为单独视图，`--rotation` 与 `--settings` 每次可选一个。

## 安装和加载

需要 Python 3.11 或更新版本。在宿主 Bot 所用的环境安装本仓库源码或已构建的 Wheel。插件直接运行依赖为 NoneBot2、OneBot V11 适配器、HTTPX、Pydantic、Pillow 和 OpenCC。构建与 lint 工具位于开发依赖组。

```sh
python -m pip install .
python -m pip install path/to/nonebot_plugin_battlefield-0.5.0rc1-py3-none-any.whl
```

### MC-QQ-Tools

通过宿主的通用外部插件配置加载。`bot/.env` 中已有 `EXTERNAL_PLUGINS` 时，将插件模块名加入原有 JSON 数组。已安装并启用 0.3.0 的实例可沿用此配置。

```ini
EXTERNAL_PLUGINS=["nonebot_plugin_battlefield"]
```

### 其他 NoneBot2 实例

在 `nonebot.init()` 和 OneBot V11 适配器注册后、运行前调用 `nonebot.load_plugin("nonebot_plugin_battlefield")`。采用 NoneBot CLI 管理插件的项目也可以在 `pyproject.toml` 的 `[tool.nonebot]` 中将模块名加入 `plugins`。宿主的 `COMMAND_START` 应包含 `/`。

## 配置

现有配置项继续有效。可通过宿主 `.env` 或进程环境变量设置。将实际配置、SQLite 绑定、缓存、授权素材及自定义译名保存在宿主环境，仓库内的本地数据可集中放在被忽略的 `data/` 下。示例见 [.env.example](.env.example)。

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| `BATTLEFIELD_API_BASE_URL` | `https://api.gametools.network` | GameTools API 的 HTTP(S) 基础地址。 |
| `BATTLEFIELD_CONNECT_TIMEOUT` | `3` | 连接超时秒数，最长 60 秒，且受单次请求整体超时限制。 |
| `BATTLEFIELD_REQUEST_TIMEOUT` | `8` | 单次 HTTP 尝试整体超时秒数，最长 60 秒，含读取响应。 |
| `BATTLEFIELD_DEFAULT_PLATFORM` | `pc` | 接受 `pc`、`ps4`、`xboxone`。主机平台的游戏名称可能与 EAID 不同。 |
| `BATTLEFIELD_DEFAULT_LANGUAGE` | `zh-tw` | GameTools 语言标签。显式配置继续生效。装备、模式与地图优先显示已审核译名，其余繁中用 OpenCC 转简体。 |
| `BATTLEFIELD_CACHE_TTL` | `60` | GameTools 玩家战绩缓存秒数，范围 0–3,600，受上游缓存指令约束。 |
| `BATTLEFIELD_IDENTITY_CACHE_TTL` | 沿用 GameTools 战绩 TTL | GameTools 的 EAID 到 Persona ID 映射有效期，范围 0–86,400 秒。 |
| `BATTLEFIELD_PROFILE_CACHE_TTL` | 沿用 GameTools 战绩 TTL | GameTools 玩家名称与头像资料有效期，范围 0–86,400 秒。 |
| `BATTLEFIELD_SERVER_CACHE_TTL` | `10` | 服务器搜索和详情缓存秒数，范围 0–300。 |
| `BATTLEFIELD_STATUS_CACHE_TTL` | `30` | 在线统计缓存秒数，范围 0–300。 |
| `BATTLEFIELD_DB_PATH` | `data/battlefield/bindings.sqlite3` | 绑定数据库。相对路径以插件加载时的宿主工作目录为基准。 |
| `BATTLEFIELD_OUTPUT_MODE` | `image` | 管理员可设为 `text`，沿用原有文字查询。 |
| `BATTLEFIELD_RENDER_WORKERS` / `BATTLEFIELD_RENDER_WAITING` | `2` / `8` | 并发处理图片和等待任务的额度，范围 1–4 / 0–32。 |
| `BATTLEFIELD_RENDER_TIMEOUT` | `20` | 从入队到 PNG 交付的总等待秒数，最大 60 秒。 |
| `BATTLEFIELD_IMAGE_CACHE_DIR` / `BATTLEFIELD_IMAGE_CACHE_MIB` | `data/battlefield/image-cache` / `128` | 远程素材缓存目录及 MiB 上限。设为 0 时停用远程磁盘缓存。各运行实例应使用独立的可写缓存目录。 |
| `BATTLEFIELD_DISPLAY_TIMEZONE` | `Asia/Shanghai` | 图片页脚使用 IANA 时区，显示到秒。可选 `UTC`。其他时区须有系统时区数据或 tzdata。 |
| `BATTLEFIELD_REMOTE_IMAGES` | `false` | 对已核对使用条件的上游素材启用下载。允许域名见下方。 |
| `BATTLEFIELD_ASSET_WORKERS` / `BATTLEFIELD_ASSET_TIMEOUT` | `4` / `5` | 素材并发上限和单次下载尝试秒数，范围 1–8 / 大于 0 至 15。 |
| `BATTLEFIELD_NAME_CATALOG_PATH` | 可选 | 运营者核对来源及使用条件后的本地第 1 版译名 JSON。 |
| `BATTLEFIELD_IMAGE_ASSETS_DIR` | 未设置 | 运营者有权使用的本地图像目录。 |
| `BATTLEFIELD_IMAGE_FONT_PATH` | Wheel 随附 Noto Sans SC | 可指定本地 TTF/OTF。相对路径基准同数据库路径。 |

### PC 战绩数据源

现有部署默认使用 GameTools。获准在目标群聊展示数据后，可在 Bot 的 `.env` 中将 `BATTLEFIELD_BF_MANAGER_ENABLED` 设为 `true` 并填写 `BATTLEFIELD_BF_MANAGER_API_KEY`。MC-QQ-Tools 使用 `bot/.env`。启用双源后，所有查询按 `BATTLEFIELD_PRIMARY_PROVIDER` 指定的顺序尝试。主源返回有效结果后结束该模块的查询。主源确实不支持该平台或筛选时从备用来源提供结果。图片和文字均标注实际来源，发生回退时标注「备用」。

| 环境变量 | 默认 | 用途 |
| --- | --- | --- |
| `BATTLEFIELD_PRIMARY_PROVIDER` | `bf-manager` | 双源启用时的首选来源。设为 `gametools` 可交换主备顺序。 |
| `BATTLEFIELD_BF_MANAGER_ENABLED` | `false` | 启用 bf-manager 作为 PC 玩家和服务器数据来源。关闭或缺少可用 Key 时使用纯 GameTools。 |
| `BATTLEFIELD_BF_MANAGER_API_BASE_URL` | `https://bfm.umrbotech.com` | 只接受该站点的 HTTPS 地址，可附 `/api/v1`。 |
| `BATTLEFIELD_BF_MANAGER_API_KEY` | 未设置 | 支持 Bot 的 `.env`。同名进程环境变量优先，显式空值可停用该 Key。 |
| `BATTLEFIELD_BF_MANAGER_REQUEST_TIMEOUT` | `10` | 每次请求的整体超时秒数，含响应读取。 |
| `BATTLEFIELD_BF_MANAGER_CACHE_TTL` | `0` | 战绩内存缓存秒数。获得缓存许可后才设为正值。 |
| `BATTLEFIELD_BF_MANAGER_IDENTITY_CACHE_TTL` | 沿用 bf-manager 战绩 TTL | EAID 与 Persona ID 映射有效期，范围 0–86,400 秒。获准后可独立设为 600 秒。 |
| `BATTLEFIELD_BF_MANAGER_PROFILE_CACHE_TTL` | 沿用 bf-manager 战绩 TTL | 玩家名称与头像资料有效期，范围 0–86,400 秒。获准后可独立设为 1,800 秒。 |
| `BATTLEFIELD_BF_MANAGER_PERSIST_BINDINGS` | `false` | 获得持久化使用许可后启用。首次实际查询核验 PC 绑定时保存来源、Persona ID、核验名称和时间。 |
| `BATTLEFIELD_BF_MANAGER_REQUESTS_PER_MINUTE` / `BATTLEFIELD_BF_MANAGER_REQUESTS_PER_DAY` | `60` / `2000` | 单进程滚动请求预算。多实例共用 Key 时，按站方额度分配预算。 |

将含 Key 的 `.env` 留在宿主本地。普通 NoneBot 可在插件加载前将全局配置写入 DEBUG 日志。使用 `.env` 保存 Key 时，将启动日志设为 `INFO` 或更高，并确保自定义日志输出也过滤启动配置。MC-QQ-Tools 的入口已屏蔽这段初始化日志。需要保留普通 NoneBot 的启动 DEBUG 日志时，只从进程环境提供 Key，dotenv 中省略该项。

双源模式下，综合图按模块判断是否需要备用来源。已验证的 PID 或含 PID 的绑定可直接进入目标接口。bf-manager 的冷 EAID 查询先做精确名称搜索和 PID 反查。后备接口接收已验证的 PID，身份未知时才使用精确 EAID。名字索引无法核实可尝试备用来源，玩家身份歧义、PID 或平台冲突会终止查询。合法空列表、已知零值、资料或图片缺失仍可返回。装备名称查询支持简体、繁体和英文，英文精确查询在 GameTools 优先请求英文列表。

bf-manager 的 PC 生涯接口提供基础战绩、兵种和模式。综合图按同一 PID 分别获取生涯、武器、载具，后两项按击杀数取前三。bf-manager 主源冷查 EAID 通常需要 2 次身份请求和 3 次并发数据请求，已知 PID 只需后 3 次。三个模块各自按主备顺序回退，合法空榜和图片缺失不触发回退。复用有效专项缓存和完整聚合分段，混合时页脚列出各模块来源。单模块失败时保留其余数据。文字战绩仍只取生涯。PC 服务器搜索、服务器详情和在线概览也支持 bf-manager。在线概览列出亚洲、欧洲及其他地区，澳大利亚单独筛选与主机平台查询由支持该条件的来源处理。

战绩、身份映射和展示资料分别计时，每来源各有 256 项 LRU 上限。获准后可以关闭战绩缓存，单独使用身份缓存。跨专项的同源身份解析与同键战绩分别合并，身份、战绩和服务器请求共用 8 个在途查询名额。站方的 `Cache-Control`、`Age`、`Retry-After` 和剩余额度响应约束复用及调用，401/403 暂停该来源 5 分钟。

启用绑定证据后，`/bfbind` 照常保存 EAID。首次核实当前名称和专项 PID 后，绑定可在重启后直接使用 PID。历史名称反查得到另一当前名称时，只对本次查询使用该身份。SQLite 的 bf-manager 绑定证据保存在可选的独立扩展表，原始绑定和 GameTools PID 保存在原表。历史对局列表及详情保留为后续独立读取能力。

### 本地装备译名资料库

内置第 1 版词表记录已核对的公开称谓、来源和查询别名。运营者可从与 Wheel 对应的源码检出 [生成工具](scripts/prepare_bf1_catalog.py)，使用获准处理的本地 JSON 或人工审核 TSV 构建扩展词表。生成器以同一 Persona ID 和 User ID 下的双语响应做交叉核对，使用实际装备标识或统计及素材字段匹配武器变体，地图用两语种共有的地图封面路径。来源未提供译名、身份不能唯一确定或字段已变动时需查证后补录。完整游戏本地化包的导出和再分发权限尚未确认，Wheel 仅随附内置的小型词表。 [GameTools ReDoc](https://api.gametools.network/redoc) · [OpenCC](https://github.com/BYVoid/OpenCC) · [EA 内容政策](https://help.ea.com/en/articles/security-and-rules/ea-content-policy/)

使用已安装的 OpenCC 命令行，在 Bot 运行环境以外生成 JSON。Windows 上可在单独环境安装官方 Python `OpenCC` 后将 `--opencc opencc` 改为 `--opencc-python`。

```sh
mkdir -p data/battlefield/names
python scripts/prepare_bf1_catalog.py \
  --pair data/battlefield/names/en-player.json data/battlefield/names/zh-tw-player.json \
  --pair data/battlefield/names/en-second-player.json data/battlefield/names/zh-tw-second-player.json \
  --map-pair data/battlefield/names/en-servers.json data/battlefield/names/zh-tw-servers.json \
  --source '填写快照来源及允许本地处理的依据' \
  --opencc opencc --output data/battlefield/names/bf1-local-v1.json --report data/battlefield/names/coverage.json
```

有获准使用的完整清单时，可单独使用 `--reviewed verified.tsv --reviewed-source '填写清单来源及使用依据'`，也可与双语快照合用补齐缺项。TSV 表头依次为 `group`、`id`、`en`、`zh_tw`，列之间用制表符。`group` 为 `weapons`（包含武器变体、配备、近战及投掷物）、`vehicles`（包含固定武器）、`classes`、`modes`、`maps` 或 `categories`。每行填写该组唯一的装备或数据源标识，以及核实的英文、繁体名称。输出为新文件，覆盖率按实际观察条目计算，单独列出未匹配及仅人工核对的名称。

复制生成的 JSON 至宿主数据目录，设置 `BATTLEFIELD_NAME_CATALOG_PATH` 并重启 Bot。检查 `[Battlefield] 已验证并加载本地译名表` 日志中的条数，再用同一装备的英文、繁中、简中全名分别测试 `--name`，并查看图片、文字输出。校验失败会记录告警并回到内置词表。要回退词表，将配置改回前一份已核验的 JSON 或删除此配置后重启。

### 装备图片与本地补图

装备图优先按 GUID 匹配，再按已核对的全名和词表别名匹配。两种 Burton LMR 共用一张图，战绩独立。另支持维和者。远程开关开启后，对 bf-manager 仅放行 `https://bfm.umrbotech.com/bf1/weapons/` 下索引列出的两个 PNG 精确地址，下载和缓存沿用独立图片客户端，不附带 API Key。Wheel 仅含映射，不分发这些游戏图片。

在 `BATTLEFIELD_IMAGE_ASSETS_DIR` 下创建 `equipment/`。可直接放置有权使用的 `WinchesterBurton-ce3988cc.png` 和 `Colt_SAA-ef15294c.png`。防毒面具、Howell 狙击手型和 SK45 岸防炮也可直接放入 `gas-mask.png`、`howell-sniper.png` 和 `sk45.png`。这三项仅提供本地映射。其他装备可复制 [示例索引](scripts/equipment-index.example.json) 为 `equipment/index.json`，删除不用的条目。键为 `weapons/id/<GUID>`、`vehicles/id/<标识>` 或相应的 `name/<完整名称>`，文件名仅用英文、数字、连字符、下划线和小写 png/jpg/jpeg/webp 扩展名。单图不超过 4 MiB，解码上限 400 万像素和单边 4096 像素。仅使用已获准的图片。

在源码开发环境（已安装 dev 依赖）运行 `python scripts/check_bf1_equipment.py data/battlefield/assets` 离线检查映射、文件路径和解码。路径替换为实际素材目录。命令退出码 0 表示全部通过。图片的内容和使用权须人工核对。

### 图片素材

Wheel 内置原创横幅、占位头像及 SIL OFL 许可的完整 Noto Sans SC。运营者提供的 `banner.png`、`avatar.png`、`classes-poster.png` 放在素材目录即可覆盖相应位置。兵种海报推荐约 16:9，四个人物按突击、医护、支援、侦察排列。缺海报时用主题底色绘制同样的竖柱和数据，缺装备图时显示同款图片缺失的占位。

指定其他本地素材时，以完整上游 URL 的 UTF-8 SHA-256 加 `.img` 命名。服务器没有地图 URL 时可使用 `map:<上游地图名称>` 算同样的文件名。素材优先读取运营者文件。开启远程后，通用图片仅从 `eaassets-a.akamaihd.net`、`eaavatarservice.akamaized.net`、`cdn.gametools.network` 下载符合限制的 HTTPS 图片。部署使用游戏内容前需核对许可，并在提供服务的位置标明独立关系。 [EA 内容政策](https://help.ea.com/en/articles/security-and-rules/ea-content-policy/) · [Noto Sans SC 字体及许可](https://github.com/google/fonts/tree/a85815a42757630ce188fdad368c2dfc444d4773/ofl/notosanssc)

## GameTools 字段映射

GameTools 综合图片冷查询优先走 `/bf1/all/`，仅缺段时按 PID 请求对应专项。无效聚合可按既有数据层规则回到基础战绩。独立专项图片可复用同玩家标识、平台、语言和原始字段口径的有效聚合分段。文字版继续走下表接口。玩家查询发送 `platform`、`lang`，并在 `name` 和 `playerid` 之间选择一项。`oid` 和响应的 `userId` 是独立标识。缓存保留原始取数时间，卡片底部只显示该时间。 [Swagger](https://api.gametools.network/docs) · [OpenAPI](https://api.gametools.network/openapi.json)

| 指令 | 接口 | 传 `format_values=false` | 上游字段及含义 |
| --- | --- | --- | --- |
| `stats` | `/bf1/stats/` | 是 | `userName` 玩家名，`rank` 等级，`secondsPlayed` / `timePlayed` 时长，`kills` / `deaths` 击杀和死亡，`killDeath` 击杀死亡比，`killsPerMinute` KPM，`scorePerMinute` SPM，`winPercent` 胜率。`wins` / `loses` 可用于推导胜率。 |
| `weapons` | `/bf1/weapons/` | 是 | `weapons[]` 的 `weaponName` 名称，`type` 类别，`kills` 击杀，`timeEquipped` 装备秒数，`killsPerMinute` KPM，`accuracy` 命中率，`headshotKills` 爆头击杀数，`headshots` 爆头率。`shotsHit` / `shotsFired` 可用于推导命中率。 |
| `vehicles` | `/bf1/vehicles/` | | `vehicles[]` 的 `vehicleName` 名称，`type` 类别，`kills` 击杀，`destroyed` 摧毁数，`timeIn` 使用秒数，`killsPerMinute` KPM。 |
| `classes` | `/bf1/classes/` | | `classes[]` 的 `className` 兵种，`kills` 击杀，`secondsPlayed` / `timePlayed` 时长，`score` 得分，`kpm` KPM。 |
| `modes` | `/bf1/gamemode/` | 是 | `gamemodes[]` 的 `gamemodeName` 模式名，`wins` / `losses` 胜负场，`winPercent` 胜率，`score` 得分。模式名与得分来自实测响应，当前 OpenAPI 的 `FrostbiteGamemodeInfo` 未声明它们。 |

武器每击杀命中优先读取 GameTools 的 `hitVKills` 并核对计数，缺少时按 `shotsHit / kills` 计算。bf-manager 武器样本仅有准确率，若同一记录明确提供 `hits` 可按 `hits / kills` 计算。击杀为零、命中缺失或数据矛盾时显示「—」。不通过命中率倒推次数。

明细先采用上游有效数值。数值百分比 `51.84` 和带百分号的 `"51.84%"` 都显示为 `51.84%`。比率字段缺失或为 `null` 时，只在分子、分母可靠且分母大于零的情况下推导。格式化时长可解析天、小时、分钟、秒和小数秒，显示到秒。有效的 `0` 会显示，非法字段会省略。空数组显示暂无战绩。非空数组如果没有任何可解析记录，会提示上游数据异常。

支持 `lang` 的接口默认请求 `zh-tw`。图片和文字使用同一译名流程，优先查内置已审核词条和运营者词表，再用 OpenCC `tw2s` 处理繁中游戏字段。玩家 EAID、服务器名称与描述保持原始内容。装备模型保留原始名称与标识，简繁转换产生同名时报告歧义。双源模式的 GameTools 英文全名查询直接使用英文列表，并应用同一词表。纯 GameTools 模式沿用英文回查。共享图片不用于区分变体。

### 已知上游数据限制

- **改名后的 EAID。** PC 验收样本曾出现新 EAID 返回 404、旧 EAID 仍能查到同一玩家的情况。已绑定并核实 Persona ID 的账号继续按该平台标识查询，也可直接使用 `#PersonaID`。身份无法核实时会提示查询失败，避免把其他玩家的数据挂到绑定上。
- **Burton LMR 覆盖。** GameTools 部分 PC 样本的聚合与武器专项同时缺少 Burton LMR 两个变体。bf-manager 武器专项实测返回战壕型与瞄准镜型，分别保留独立记录。统计和排行采用为该视图选中的来源。
- **名称与图像覆盖。** `zh-tw` 的部分条目仍返回英文。多个装备变体可能共用同一图片，名称也可能重复。无法唯一匹配时使用已验证的独立结果或提示歧义；已知错图会按缺图处理。
- **载具分类与在线统计。** 载具分类汇总依赖同一 PC 响应中的 44 项核对清单，清单缺项或重复时可改查单个型号。在线统计的地域分组与采样范围取决于选中来源。 [GameTools API](https://api.gametools.network/redoc)

### 服务器接口及统计口径

| 指令 | 接口及请求参数 | 实际返回字段 |
| --- | --- | --- |
| `servers` | `GET /bf1/servers/`，`name`、`platform`、`limit`、`lang`，按需传 `region`、`gamemode_filters`、`player_filters`。 | `servers[]` 中 `prefix` 名称、`currentMap` 地图、`mode` 模式、`region` 地区、`playerAmount` 玩家数、`maxPlayers` 容量、`inQue` 排队数、`gameId`、`official`。也识别 OpenAPI 示例的 `maxPlayerAmount` 容量字段。 |
| `server` | `GET /bf1/detailedserver/`，`gameid`、`platform`、`lang`。实测只传 GameID 即可定位，无需附带 `name`。 | `prefix`、`description`、`gameId`、`serverId`、`region`、`currentMap`、`mode`、`playerAmount`、`maxPlayerAmount`、`inQueue`、`official`、`favorites`。实测 `favorites` 为数字字符串，也接受整数。`rotation[]` 使用 `mapname` 和 `mode`。`settings` 使用上游定义的五个分组。 |
| `status` | `GET /bf1/status/`，只传 `platform`。 | `regions` 实测为区域字典，兼容文档示例中的数组。`ALL` 表示该平台全球总计，其他键为地区。`amounts.soldierAmount`、`serverAmount` 分别是玩家和服务器数。`diceSoldierAmount`、`diceServerAmount` 及 `communitySoldierAmount`、`communityServerAmount` 用于官方和社区分类。 |

在线数使用所选数据源的 BF1 快照。GameTools 提供的平台总计取 `ALL`，bf-manager 提供 PC 概览的 `total`。官方与社区数据单列，玩家数沿用来源各自的统计口径。上游缺少地区或可选合计时保持未知。 [GameTools Swagger](https://api.gametools.network/docs) · [bf-manager OpenAPI](https://bfm.umrbotech.com/api/v1/openapi.public.json)

搜索返回空数组时回复没有匹配结果。详情的 GameID 失效或服务器无法查询时提示重新搜索。搜索不逐个获取详情，明细视图复用同一个详情响应。

## 缓存、并发与资源限制

- 各来源独立维护 HTTP 连接池、限流和至多 256 项成功缓存，共享 8 个在途查询额度。缓存键由游戏、查询类型与实际 API 参数组成。服务器搜索的关键词、筛选条件和请求数分别隔离。纯 GameTools 可复用同一 GameID 详情。双源模式按轮换、设置等视图区分，避免缺段导致错误复用。在线接口只使用平台区分缓存。
- GameTools 玩家战绩、服务器、在线统计默认分别缓存 60、10、30 秒。bf-manager 缓存默认关闭，开通后还受上游缓存头限制。对应 TTL 设为 `0` 时仍合并并发同一查询。正常空搜索可缓存，失败结果不缓存。查询均由指令触发。
- 纯 GameTools 模式的网络错误、超时和部分 5xx 状态最多重试一次。双源模式直接按模块回退。429 依据 `Retry-After` 暂停整个插件向 GameTools 发起新请求，缺少有效值时默认暂停 5 秒。
- 请求流式读取最多 512 KiB 的 JSON，要求 API 或镜像遵循 `Accept-Encoding: identity`。服务器消息上限为 1,800 字符，描述、列表和单项字符串也有独立上限。插件关闭时取消未完成查询并释放网络资源。
- SQLite 使用原有复合主键、参数化 SQL 和事务，文件操作在线程中执行。沿用 dev1 的 v2 数据库和已核实的 Persona ID，v1 数据库按既有流程备份后迁移。日志使用 `[Battlefield]` 标识，启动时输出已加载的包版本，错误日志仅记录必要的类别。
- PNG 在线程池渲染，限制为 1200×7000、840 万像素、5 MiB。排队、执行和已经超时但仍在工作的线程始终计入额度。图片忙、生成失败或 OneBot 明确拒绝时直接用已有数据降级为文字。投递结果不明时不重发。
- 素材使用独立连接池，默认 4 路下载、最多 64 个不同 URL 在途。磁盘 LRU 最多 512 个文件且默认不超过 128 MiB。仅允许静态 PNG/JPEG/WebP，远程每件最多 2 MiB，解码最多 400 万像素，拒绝重定向和非公网解析结果。同 URL 合并，临时文件同目录原子替换。

### 图片刷新与排障

- 本地自定义图优先且不受远程有效期限制。沿用 dev3 的 URL 哈希文件名和写入时间。头像有效 7 天，超期后下载失败使用占位头像。装备、地图等静态图有效 90 天，刷新失败可用能解码且写入不足 120 天的旧图。达到 120 天的旧文件在读取或整理时清除，超容量可提前淘汰。新图校验成功后才替换目标。
- 单图超时、连接中断和 HTTP 500、502、503、504 在预算内退避 0.2 秒后最多重试一次。429 和带 Retry-After 的 503 按主机暂停，不立即重试，无法解析时默认 5 秒。暂时性失败冷却 30 秒，权限、404、非法图片等冷却 600 秒。超出整图预算时停止等待，保留已经拿到的图片和统计。
- 默认 20 秒从渲染入队开始计算，不含战绩 API 和 OneBot 投递。远程图片最迟在总预算的 80% 处停止等待，给 Pillow 留出余量。队列满或整图超时会直接降级文字。十项专项不会增加战绩 API 次数，冷缓存会下载更多图片。
- 缺图先检查远程开关、授权、本地目录、缓存写权限和宿主已有超时配置。在启动完成后单独开启插件 DEBUG，查看 `image_download` 的 host、attempt、result、ms 和 `image_stale_fallback`。出现 `queue_full`、`budget_exhausted` 或 `timeout` 时检查带宽、排队和实际生效的超时。不要清空仍可用的旧缓存。
- 数据不全时检查 `provider_failed`、`provider_selected`、`dashboard`、`query_cache` 和 `query_complete`。hit 为直接命中，projection 为聚合复用，joined 为等待相同在途请求。仅使用插件诊断信息，禁止上传完整启动日志、授权头和实际配置。

## 部署与回退

`0.5.0rc1` 沿用 SQLite v2 绑定库和宿主配置。可选的 bf-manager 绑定证据扩展会在更新旧库前创建备份。Ubuntu 24.04 原地升级、验证与回退见 [部署说明](DEPLOYMENT.md)。功能变更见 [CHANGELOG.md](CHANGELOG.md)。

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

`python -m build --wheel` 在 `dist/` 生成 Wheel。构建包含正式源码、内置译名、装备索引及五个随附资源。回归测试和脱敏 fixture 在源码仓库运行。原始 GameTools 响应、扩展词表、素材副本、评审图和本地虚拟环境保存在 `data/`、`experiments/` 或其他已忽略的目录中。
