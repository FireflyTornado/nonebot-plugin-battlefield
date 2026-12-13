from .bf1_servers import (
    OnlineStatus,
    ServerDetails,
    ServerQuery,
    ServerRequest,
    ServerResult,
    ServerResults,
    ServerSearch,
    ServerSummary,
    StatusCounts,
)
from .formatting import source_label
from .names import bilingual_name

MAX_SERVER_MESSAGE = 1800
MAX_VISIBLE_ROTATION = 25
MAX_VISIBLE_SETTINGS = 30
REGION_NAMES = {
    "asia": "亚洲",
    "eu": "欧洲",
    "nam": "北美洲",
    "sam": "南美洲",
    "au": "澳大利亚",
    "oc": "大洋洲",
    "afr": "非洲",
    "ac": "南极洲",
}
SETTING_NAMES = {
    "Misc": "通用",
    "Scales": "倍率",
    "Weapons": "武器",
    "Vehicles": "载具",
    "Kits": "兵种",
}


def _clip(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _region(code: str, name: str | None = None) -> str:
    return REGION_NAMES.get(code.casefold(), name or code)


def _counts(players: int | None, servers: int | None) -> str:
    parts = []
    if players is not None:
        parts.append(f"玩家 {players:,}")
    if servers is not None:
        parts.append(f"服务器 {servers:,}")
    return " · ".join(parts)


def _summary(server: ServerSummary) -> list[str]:
    parts = [
        bilingual_name(group, value)
        for group, value in (("maps", server.map_name), ("modes", server.mode))
        if value is not None
    ]
    if server.region is not None:
        parts.append(_region(server.region))
    if server.players is not None and server.capacity is not None:
        parts.append(f"玩家 {server.players}/{server.capacity}")
    elif server.players is not None:
        parts.append(f"玩家 {server.players}")
    elif server.capacity is not None:
        parts.append(f"容量 {server.capacity}")
    if server.queue is not None:
        parts.append(f"排队 {server.queue}")
    if server.official is not None:
        parts.append("官方" if server.official else "社区")
    return parts


def _bounded_rows(
    lines: list[str], rows: list[str], limit: int, *, upstream_truncated: bool = False
) -> str:
    length = sum(len(line) + 1 for line in lines)
    shown = 0
    for row in rows[:limit]:
        if length + len(row) + 1 > MAX_SERVER_MESSAGE - 45:
            break
        lines.append(row)
        length += len(row) + 1
        shown += 1
    if upstream_truncated:
        lines.append(f"已显示前 {shown} 条，列表受长度限制。")
    elif shown < len(rows):
        lines.append(f"显示 {shown} / {len(rows)} 条。")
    return "\n".join(lines)


def _search(result: ServerResults, limit: int) -> str:
    lines = [
        f"《战地1》服务器搜索（{result.platform.upper()}）",
        source_label(result.source, result.used_backup),
    ]
    if not result.servers:
        return "\n".join([*lines, "没有找到匹配的服务器。"])
    rows = []
    for server in result.servers:
        rows.append(
            "\n".join(
                [
                    f"• {_clip(server.name or '服务器', 100)}",
                    "｜".join([f"GameID {server.game_id}", *_summary(server)]),
                ]
            )
        )
    return _bounded_rows(lines, rows, limit)


def _detail(result: ServerDetails, view: str | None) -> str:
    server = result.server
    title = {"rotation": "地图轮换", "settings": "服务器设置"}.get(view, "服务器详情")
    lines = [
        f"《战地1》{title}（{result.platform.upper()}）",
        source_label(result.source, result.used_backup),
    ]
    if server.name is not None:
        lines.append(server.name)
    lines.append(f"GameID {server.game_id}")
    if view == "rotation":
        if result.rotation is None:
            return "\n".join([*lines, f"{result.source} 未提供可用的地图轮换。"])
        if not result.rotation:
            return "\n".join([*lines, "地图轮换为空。"])
        rows = [
            f"{i}. {bilingual_name('maps', entry.map_name)}"
            + (f"｜{bilingual_name('modes', entry.mode)}" if entry.mode else "")
            for i, entry in enumerate(result.rotation, start=1)
        ]
        return _bounded_rows(
            lines, rows, MAX_VISIBLE_ROTATION, upstream_truncated=result.rotation_truncated
        )
    if view == "settings":
        if result.settings is None:
            return "\n".join([*lines, f"{result.source} 未提供可用的服务器设置。"])
        if not result.settings:
            return "\n".join([*lines, "服务器设置为空。"])
        rows = [
            f"{SETTING_NAMES[entry.group]} · {entry.name} {entry.value}"
            for entry in result.settings
        ]
        return _bounded_rows(
            lines, rows, MAX_VISIBLE_SETTINGS, upstream_truncated=result.settings_truncated
        )
    if result.server_id is not None:
        lines.append(f"ServerID {result.server_id}")
    if parts := _summary(server):
        lines.append("｜".join(parts))
    if result.favorites is not None:
        lines.append(f"收藏 {result.favorites:,}")
    if result.description is not None:
        lines.append(f"描述 {result.description}")
    return "\n".join(lines)


def _status_row(name: str, counts: StatusCounts) -> str:
    parts = [name]
    if total := _counts(counts.players, counts.servers):
        parts.append(total)
    if official := _counts(counts.official_players, counts.official_servers):
        parts.append(f"官方 {official}")
    if community := _counts(counts.community_players, counts.community_servers):
        parts.append(f"社区 {community}")
    return "｜".join(parts)


def _status(result: OnlineStatus) -> str:
    lines = [
        f"《战地1》在线状态（{result.platform.upper()}）",
        source_label(result.source, result.used_backup),
    ]
    if result.total is None:
        lines.append(f"{result.source} 未提供该平台的全球总计。")
    else:
        lines.append(_status_row("全球", result.total))
    rows = [
        _status_row(_region(region.code, region.name), region.counts) for region in result.regions
    ]
    return _bounded_rows(lines, rows, len(rows))


def format_server_result(result: ServerResult, request: ServerRequest) -> str:
    if isinstance(result, ServerResults) and isinstance(request, ServerSearch):
        return _search(result, request.limit)
    if isinstance(result, ServerDetails) and isinstance(request, ServerQuery):
        return _detail(result, request.view)
    if isinstance(result, OnlineStatus):
        return _status(result)
    raise ValueError("Server response type does not match its query")
