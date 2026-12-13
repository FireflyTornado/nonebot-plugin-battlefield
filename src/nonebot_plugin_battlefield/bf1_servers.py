import re
from dataclasses import dataclass, field, fields
from datetime import datetime
from itertools import islice
from typing import Literal

from nonebot import logger

from .bf1_values import asset_url, count, label
from .gametools import Failure, GameToolsError

ServerKind = Literal["servers", "server", "status"]
SERVER_ENDPOINTS: dict[ServerKind, str] = {
    "servers": "servers",
    "server": "detailedserver",
    "status": "status",
}
SERVER_PLATFORMS = ("pc", "ps4", "xboxone")
SEARCH_REGIONS = ("all", "asia", "eu", "nam", "sam", "au", "oc")
SLOT_FILTERS = {value.casefold(): value for value in ("none", "oneToFive", "sixToTen", "tenPlus")}
SEARCH_LIMIT = 10
GAME_ID_PATTERN = re.compile(r"[0-9]{1,20}")
MAX_SEARCH_ROWS = 64
MAX_ROTATION_ROWS = 128
MAX_SETTINGS_PER_GROUP = 64
MAX_STATUS_REGIONS = 32
SETTING_GROUPS = ("Misc", "Scales", "Weapons", "Vehicles", "Kits")


@dataclass(frozen=True, slots=True)
class ServerSearch:
    keyword: str
    platform: str | None = None
    region: str | None = None
    limit: int = 5
    mode: str | None = None
    slots: str | None = None
    text: bool = False


@dataclass(frozen=True, slots=True)
class ServerQuery:
    game_id: str
    platform: str | None = None
    view: Literal["rotation", "settings"] | None = None
    text: bool = False


@dataclass(frozen=True, slots=True)
class StatusQuery:
    platform: str | None = None


ServerRequest = ServerSearch | ServerQuery | StatusQuery


def game_id(value: object) -> str | None:
    if isinstance(value, str) and GAME_ID_PATTERN.fullmatch(value) and value.strip("0"):
        return value
    return None


def server_request(
    query: ServerRequest, default_platform: str, language: str
) -> tuple[ServerKind, dict[str, str]]:
    params = {"platform": query.platform or default_platform}
    if isinstance(query, StatusQuery):
        return "status", params
    params["lang"] = language
    if isinstance(query, ServerQuery):
        return "server", params | {"gameid": query.game_id}
    params.update(name=query.keyword, limit=str(query.limit))
    if query.region not in (None, "all"):
        params["region"] = query.region
    if query.mode is not None:
        params["gamemode_filters"] = query.mode
    if query.slots is not None:
        params["player_filters"] = query.slots
    return "servers", params


@dataclass(frozen=True, slots=True)
class ServerSummary:
    game_id: str
    name: str | None
    map_name: str | None
    mode: str | None
    region: str | None
    players: int | None
    capacity: int | None
    queue: int | None
    official: bool | None
    map_image_url: str | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class ServerResults:
    platform: str
    servers: tuple[ServerSummary, ...]
    queried_at: datetime | None = field(default=None, compare=False)
    source: str = "GameTools"
    used_backup: bool = False


@dataclass(frozen=True, slots=True)
class RotationEntry:
    map_name: str
    mode: str | None


@dataclass(frozen=True, slots=True)
class ServerSetting:
    group: str
    name: str
    value: str


@dataclass(frozen=True, slots=True)
class ServerDetails:
    server: ServerSummary
    platform: str
    server_id: str | None
    description: str | None
    favorites: int | None
    rotation: tuple[RotationEntry, ...] | None
    settings: tuple[ServerSetting, ...] | None
    rotation_truncated: bool
    settings_truncated: bool
    queried_at: datetime | None = field(default=None, compare=False)
    source: str = "GameTools"
    used_backup: bool = False


@dataclass(frozen=True, slots=True)
class StatusCounts:
    players: int | None
    servers: int | None
    official_players: int | None
    official_servers: int | None
    community_players: int | None
    community_servers: int | None


@dataclass(frozen=True, slots=True)
class RegionStatus:
    code: str
    name: str | None
    counts: StatusCounts


@dataclass(frozen=True, slots=True)
class OnlineStatus:
    platform: str
    total: StatusCounts | None
    regions: tuple[RegionStatus, ...]
    source: str = "GameTools"
    used_backup: bool = False


ServerResult = ServerResults | ServerDetails | OnlineStatus


def _invalid(kind: ServerKind) -> GameToolsError:
    logger.warning("[Battlefield] BF1 {} 响应没有可用数据或结构无效", kind)
    return GameToolsError(Failure.INVALID_DATA)


def _text(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    # 只处理有界前缀，并将换行及其他空白折叠为单行文字。
    prefix = value[:limit]
    cleaned = " ".join("".join(c for c in prefix if c.isprintable() or c.isspace()).split())
    if not cleaned:
        return None
    return cleaned + "…" if len(value) > limit else cleaned


def _summary(data: dict[str, object], identifier: str, *, detail: bool) -> ServerSummary:
    official = data.get("official")
    capacity = count(data.get("maxPlayerAmount" if detail else "maxPlayers"))
    if capacity is None and not detail:
        # 搜索的 OpenAPI 示例使用 maxPlayerAmount，实时响应使用 maxPlayers。
        capacity = count(data.get("maxPlayerAmount"))
    return ServerSummary(
        game_id=identifier,
        name=_text(data.get("prefix"), 256),
        map_name=label(data.get("currentMap")),
        mode=label(data.get("mode")),
        region=label(data.get("region"), 16),
        players=count(data.get("playerAmount")),
        capacity=capacity,
        queue=count(data.get("inQueue" if detail else "inQue")),
        official=official if type(official) is bool else None,
        map_image_url=asset_url(data.get("currentMapImage" if detail else "url")),
    )


def _parse_search(data: dict[str, object], platform: str) -> ServerResults:
    rows = data.get("servers")
    if not isinstance(rows, list) or len(rows) > MAX_SEARCH_ROWS:
        raise _invalid("servers")
    servers = []
    for row in rows:
        if isinstance(row, dict) and (identifier := game_id(row.get("gameId"))) is not None:
            entry = _summary(row, identifier, detail=False)
            if entry.name is not None:
                servers.append(entry)
    if rows and not servers:
        raise _invalid("servers")
    if len(servers) != len(rows):
        logger.debug("[Battlefield] BF1 搜索忽略 {} 条无效服务器", len(rows) - len(servers))
    return ServerResults(platform, tuple(servers))


def _rotation(value: object) -> tuple[tuple[RotationEntry, ...] | None, bool]:
    if not isinstance(value, list):
        return None, False
    entries = tuple(
        RotationEntry(name, label(row.get("mode")))
        for row in value[:MAX_ROTATION_ROWS]
        if isinstance(row, dict) and (name := label(row.get("mapname"))) is not None
    )
    return (entries if entries or not value else None), len(value) > MAX_ROTATION_ROWS


def _settings(value: object) -> tuple[tuple[ServerSetting, ...] | None, bool]:
    if not isinstance(value, dict):
        return None, False
    entries = []
    truncated = False
    empty_group = False
    for group in SETTING_GROUPS:
        row = value.get(group)
        if not isinstance(row, dict):
            continue
        empty_group |= not row
        truncated |= len(row) > MAX_SETTINGS_PER_GROUP
        for key, entry in islice(row.items(), MAX_SETTINGS_PER_GROUP):
            name, setting = label(key), label(entry)
            if name is not None and setting is not None:
                entries.append(ServerSetting(group, name, setting))
    return (tuple(entries) if entries or not value or empty_group else None), truncated


def _detail(data: dict[str, object], platform: str, requested_id: str) -> ServerDetails:
    returned_id = data.get("gameId")
    if returned_id is not None and game_id(returned_id) != requested_id:
        raise _invalid("server")
    returned_platform = data.get("platform")
    if isinstance(returned_platform, str) and returned_platform.casefold() in SERVER_PLATFORMS:
        if returned_platform.casefold() != platform:
            raise _invalid("server")
    info = _summary(data, requested_id, detail=True)
    # 至少有匹配的回传 GameID 或实际的服务器名称，才视为可用详情。
    if returned_id is None and info.name is None:
        raise _invalid("server")
    rotation, rotation_truncated = _rotation(data.get("rotation"))
    settings, settings_truncated = _settings(data.get("settings"))
    favorites = data.get("favorites")
    if isinstance(favorites, str) and re.fullmatch(r"[0-9]{1,19}", favorites):
        favorites = int(favorites)
    return ServerDetails(
        server=info,
        platform=platform,
        server_id=label(data.get("serverId")),
        description=_text(data.get("description"), 320),
        favorites=count(favorites),
        rotation=rotation,
        settings=settings,
        rotation_truncated=rotation_truncated,
        settings_truncated=settings_truncated,
    )


def _status(data: dict[str, object], platform: str) -> OnlineStatus:
    rows = data.get("regions")
    if isinstance(rows, dict) and len(rows) <= MAX_STATUS_REGIONS:
        entries = rows.items()
    elif isinstance(rows, list) and len(rows) <= MAX_STATUS_REGIONS:
        # 文档的旧响应示例使用数组，区域代码在每条的 region 中。
        entries = ((None, row) for row in rows)
    else:
        raise _invalid("status")
    total = None
    regions = {}
    for key, row in entries:
        if not isinstance(row, dict) or not isinstance(amounts := row.get("amounts"), dict):
            continue
        code = label(row.get("region"), 16) or label(key, 16)
        if code is None or not re.fullmatch(r"[a-zA-Z0-9_-]+", code):
            continue
        if key is not None and (not isinstance(key, str) or key.casefold() != code.casefold()):
            continue
        counts = StatusCounts(
            players=count(amounts.get("soldierAmount")),
            servers=count(amounts.get("serverAmount")),
            official_players=count(amounts.get("diceSoldierAmount")),
            official_servers=count(amounts.get("diceServerAmount")),
            community_players=count(amounts.get("communitySoldierAmount")),
            community_servers=count(amounts.get("communityServerAmount")),
        )
        if all(getattr(counts, f.name) is None for f in fields(counts)):
            continue
        normalized = code.casefold()
        if normalized == "all":
            if total is None:
                total = counts
        elif normalized not in regions:
            regions[normalized] = RegionStatus(normalized, label(row.get("regionName")), counts)
    if total is None and not regions:
        raise _invalid("status")
    return OnlineStatus(platform, total, tuple(regions.values()))


def parse_server_result(
    kind: ServerKind, data: dict[str, object], params: dict[str, str]
) -> ServerResult:
    platform = params["platform"]
    if kind == "servers":
        return _parse_search(data, platform)
    if kind == "server":
        return _detail(data, platform, params["gameid"])
    return _status(data, platform)
