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
USAGE = "用法 /bf1 stats|weapons|vehicles|classes|modes [EAID 或 #PersonaID]。详见 /bfhelp。"
EQUIPMENT_USAGE = '装备查询可加 --limit <1–10> 或 --name "完整装备名称"，每次只用一个选项。'
MAX_COMMAND_LENGTH = 400


class InvalidQuery(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class QueryCommand:
    kind: QueryKind
    player: str | None = None
    limit: int = MAX_OTHER_LIMIT
    equipment_name: str | None = None


def parse_command(text: str | None) -> QueryCommand:
    if text is None or len(text) > MAX_COMMAND_LENGTH:
        raise InvalidQuery(USAGE)
    words = text.split(maxsplit=1)
    kind = ALIASES.get(words[0].casefold()) if words else None
    if kind is None:
        raise InvalidQuery(USAGE)
    remainder = words[1] if len(words) == 2 else ""
    if kind not in {"weapons", "vehicles"}:
        args = remainder.split()
        if len(args) > 1:
            raise InvalidQuery(USAGE)
        return QueryCommand(kind, args[0] if args else None)

    try:
        args = shlex.split(remainder, comments=False)
    except ValueError:
        raise InvalidQuery(
            "参数引号未闭合或转义不完整。含空格的装备名称请用英文引号括起来。"
        ) from None

    player = None
    if args and args[0] == "--":
        # 单独的 -- 允许查询以两个连字符开头的 EAID。
        args.pop(0)
        if not args:
            raise InvalidQuery(USAGE)
        player = args.pop(0)
    elif args and not args[0].startswith("--"):
        player = args.pop(0)
    if not args:
        return QueryCommand(kind, player, DEFAULT_EQUIPMENT_LIMIT)
    if len(args) != 2:
        raise InvalidQuery(EQUIPMENT_USAGE)
    option, value = args
    if option == "--limit":
        if re.fullmatch(r"[1-9][0-9]?", value) is None or int(value) > MAX_EQUIPMENT_LIMIT:
            raise InvalidQuery(f"--limit 请输入 1–{MAX_EQUIPMENT_LIMIT} 之间的整数。")
        return QueryCommand(kind, player, int(value))
    if option == "--name":
        name = label(value, MAX_EQUIPMENT_NAME)
        if name is None or name.startswith("--"):
            raise InvalidQuery("--name 需要有效的完整装备名称。")
        return QueryCommand(kind, player, equipment_name=name)
    raise InvalidQuery(EQUIPMENT_USAGE)
