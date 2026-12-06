import re
import shlex
from dataclasses import dataclass

from .bf1 import QueryKind
from .bf1_details import (
    DEFAULT_EQUIPMENT_LIMIT,
    MAX_EQUIPMENT_LIMIT,
    MAX_EQUIPMENT_NAME,
    MAX_OTHER_LIMIT,
)
from .bf1_servers import (
    SEARCH_LIMIT,
    SEARCH_REGIONS,
    SERVER_PLATFORMS,
    SLOT_FILTERS,
    ServerKind,
    ServerQuery,
    ServerRequest,
    ServerSearch,
    StatusQuery,
    game_id,
)
from .bf1_values import label

ALIASES: dict[str, QueryKind] = {
    "stats": "stats",
    "战绩": "stats",
    "weapons": "weapons",
    "武器": "weapons",
    "vehicles": "vehicles",
    "载具": "vehicles",
    "classes": "classes",
    "兵种": "classes",
    "modes": "modes",
    "模式": "modes",
}
SERVER_ALIASES: dict[str, ServerKind] = {
    "servers": "servers",
    "服务器": "servers",
    "server": "server",
    "服务器详情": "server",
    "status": "status",
    "在线": "status",
}
MODE_CODES = (
    "Conquest",
    "BreakthroughLarge",
    "Breakthrough",
    "Rush",
    "Domination",
    "TeamDeathMatch",
    "Possession",
    "TugOfWar",
    "ZoneControl",
    "AirAssault",
)
MODE_FILTERS = {mode.casefold(): mode for mode in MODE_CODES} | {
    "征服": "Conquest",
    "operations": "BreakthroughLarge",
    "行动": "BreakthroughLarge",
    "突袭": "Rush",
    "团队死斗": "TeamDeathMatch",
}
USAGE = "用法 /bf1 stats|weapons|vehicles|classes|modes [玩家]，或 servers|server|status。详见 /bfhelp。"
SEARCH_USAGE = "用法 /bf1 servers <服务器关键词> [--region 地区] [--platform 平台] [--mode 模式] [--slots 空位] [--limit 1–10]。"
SERVER_USAGE = "用法 /bf1 server <GameID> [--platform 平台] [--rotation 或 --settings]。"
STATUS_USAGE = "用法 /bf1 status [--platform pc|ps4|xboxone]。"
EQUIPMENT_USAGE = '装备查询可加 --limit <1–10> 或 --name "完整装备名称"，每次只用一个选项。'
IMAGE_EQUIPMENT_USAGE = '图片支持 --rows 1–10、--cols 1–3、--limit 1–20，或 --name "完整装备名称"。'
MAX_IMAGE_EQUIPMENT = 20
MAX_COMMAND_LENGTH = 400


class InvalidQuery(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class EquipmentGrid:
    rows: int = 5
    cols: int = 2
    limit: int = MAX_IMAGE_EQUIPMENT

    @property
    def capacity(self) -> int:
        return min(self.rows * self.cols, self.limit, MAX_IMAGE_EQUIPMENT)


@dataclass(frozen=True, slots=True)
class QueryCommand:
    kind: QueryKind
    player: str | None = None
    limit: int = MAX_OTHER_LIMIT
    equipment_name: str | None = None
    text: bool = False
    grid: EquipmentGrid | None = None
    by_category: bool = False


def parse_command(text: str | None, *, image: bool = True) -> QueryCommand | ServerRequest:
    if text is None or len(text) > MAX_COMMAND_LENGTH:
        raise InvalidQuery(USAGE)
    words = text.split(maxsplit=1)
    command = words[0].casefold() if words else ""
    remainder = words[1] if len(words) == 2 else ""
    if command in SERVER_ALIASES:
        return _server_command(SERVER_ALIASES[command], remainder)
    kind = ALIASES.get(command)
    if kind is None:
        raise InvalidQuery(USAGE)
    if kind not in {"weapons", "vehicles"}:
        args = remainder.split()
        text_only = "--text" in args
        if args.count("--text") > 1:
            raise InvalidQuery("参数 --text 只能填写一次。")
        if text_only:
            args.remove("--text")
        if len(args) > 1:
            raise InvalidQuery(USAGE)
        return QueryCommand(kind, args[0] if args else None, text=text_only)

    try:
        args = shlex.split(remainder, comments=False)
    except ValueError:
        raise InvalidQuery(
            "参数引号未闭合或转义不完整。含空格的装备名称请用英文引号括起来。"
        ) from None

    # Allow the output flag before a player or among the other options.
    first_text = bool(args and args[0] == "--text")
    if first_text:
        args.pop(0)
    player = None
    if args and args[0] == "--":
        # 单独的 -- 允许查询以两个连字符开头的 EAID。
        args.pop(0)
        if not args:
            raise InvalidQuery(USAGE)
        player = args.pop(0)
    elif args and not args[0].startswith("--"):
        player = args.pop(0)
    options = {"--text": ""} if first_text else {}
    tail = iter(args)
    for option in tail:
        if option in options:
            raise InvalidQuery(f"参数 {option} 只能填写一次。")
        if option == "--text" or (kind == "vehicles" and option == "--by-category"):
            options[option] = ""
        elif option in {"--limit", "--name", "--rows", "--cols"}:
            options[option] = next(tail, "")
        else:
            usage = IMAGE_EQUIPMENT_USAGE if image and "--text" not in options else EQUIPMENT_USAGE
            raise InvalidQuery(usage)
    text_only = "--text" in options
    by_category = "--by-category" in options
    image = image and not text_only
    if "--name" in options:
        if by_category:
            raise InvalidQuery("--name 用于具体型号，请去掉 --by-category 后查询。")
        if options.keys() & {"--limit", "--rows", "--cols"}:
            raise InvalidQuery(
                "按完整名称查询与网格/数量参数冲突，每次只用一种查询方式（原用法每次只用一个选项）。"
            )
        name = label(options["--name"], MAX_EQUIPMENT_NAME)
        if name is None or name.startswith("--"):
            raise InvalidQuery("--name 需要有效的完整装备名称。")
        return QueryCommand(kind, player, equipment_name=name, text=text_only)
    max_limit = MAX_IMAGE_EQUIPMENT if image else MAX_EQUIPMENT_LIMIT
    limit = _bounded_option(options, "--limit", max_limit)
    if not image:
        if options.keys() & {"--rows", "--cols"}:
            raise InvalidQuery("--rows 和 --cols 仅用于图片模式。")
        return QueryCommand(
            kind, player, limit or DEFAULT_EQUIPMENT_LIMIT, text=text_only, by_category=by_category
        )
    cols = _bounded_option(options, "--cols", 3)
    rows = _bounded_option(options, "--rows", 10)
    if limit is not None and cols is None and rows is None:
        rows = (limit + 1) // 2
    grid = EquipmentGrid(rows or 5, cols or 2, limit or MAX_IMAGE_EQUIPMENT)
    return QueryCommand(
        kind,
        player,
        min(limit or DEFAULT_EQUIPMENT_LIMIT, MAX_EQUIPMENT_LIMIT),
        grid=grid,
        by_category=by_category,
    )


def _bounded_option(options: dict[str, str], option: str, maximum: int) -> int | None:
    value = options.get(option)
    if value is None:
        return None
    if re.fullmatch(r"[1-9][0-9]?", value) is None or int(value) > maximum:
        raise InvalidQuery(f"{option} 请输入 1–{maximum} 之间的整数。")
    return int(value)


def _server_command(kind: ServerKind, text: str) -> ServerRequest:
    try:
        args = shlex.split(text, comments=False)
    except ValueError:
        raise InvalidQuery("参数引号未闭合或转义不完整。请使用配对的英文引号。") from None

    start = next((i for i, arg in enumerate(args) if arg.startswith("--")), len(args))
    positionals = args[:start]
    allowed = {"--platform"}
    if kind == "servers":
        allowed |= {"--region", "--mode", "--slots", "--limit"}
    flags = {"--rotation", "--settings"} if kind == "server" else set()
    if kind != "status":
        flags.add("--text")
    options: dict[str, str] = {}
    tail = iter(args[start:])
    for option in tail:
        if option not in allowed and option not in flags:
            raise InvalidQuery("未知参数或选项位置不正确。请用 /bfhelp 查看支持的参数。")
        if option in options:
            raise InvalidQuery(f"参数 {option} 只能填写一次。")
        if option in flags:
            options[option] = ""
            continue
        value = next(tail, "")
        if not value or value.startswith("--"):
            raise InvalidQuery(f"参数 {option} 缺少值。")
        options[option] = value

    platform = options.get("--platform")
    if platform is not None:
        platform = platform.casefold()
        if platform not in SERVER_PLATFORMS:
            raise InvalidQuery("平台须为 pc、ps4 或 xboxone。")
    if kind == "status":
        if positionals:
            raise InvalidQuery(STATUS_USAGE)
        return StatusQuery(platform)
    if kind == "server":
        if len(positionals) != 1:
            raise InvalidQuery(SERVER_USAGE)
        identifier = game_id(positionals[0])
        if identifier is None:
            raise InvalidQuery(
                "GameID 须为 1–20 位 ASCII 数字且不能全为零，请使用搜索结果中的 GameID。"
            )
        rotation, settings = "--rotation" in options, "--settings" in options
        if rotation and settings:
            raise InvalidQuery("--rotation 和 --settings 每次只能使用一个。")
        return ServerQuery(
            identifier,
            platform,
            "rotation" if rotation else "settings" if settings else None,
            "--text" in options,
        )

    keyword = label(" ".join(positionals), 128)
    if keyword is None:
        raise InvalidQuery(SEARCH_USAGE)
    if "://" in keyword or keyword.startswith(("/", "\\")):
        raise InvalidQuery("请填写服务器名称关键词。")
    region = options.get("--region")
    if region is not None:
        region = region.casefold()
        if region not in SEARCH_REGIONS:
            raise InvalidQuery("地区须为 all、asia、eu、nam、sam、au 或 oc。")
    limit = options.get("--limit", "5")
    if re.fullmatch(r"[1-9][0-9]?", limit) is None or int(limit) > SEARCH_LIMIT:
        raise InvalidQuery(f"--limit 请输入 1–{SEARCH_LIMIT} 之间的整数。")
    mode = options.get("--mode")
    if mode is not None:
        mode = MODE_FILTERS.get("".join(mode.casefold().split()))
        if mode is None:
            raise InvalidQuery(
                "无效的游戏模式。常用模式为 Conquest、Operations、Rush、TeamDeathMatch。"
            )
    slots = options.get("--slots")
    if slots is not None:
        slots = SLOT_FILTERS.get(slots.casefold())
        if slots is None:
            raise InvalidQuery("空位筛选须为 none、oneToFive、sixToTen 或 tenPlus。")
    return ServerSearch(keyword, platform, region, int(limit), mode, slots, "--text" in options)
