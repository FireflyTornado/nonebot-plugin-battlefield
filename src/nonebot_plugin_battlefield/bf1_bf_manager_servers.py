from .bf1_servers import SETTING_GROUPS, ServerKind, ServerResult, parse_server_result
from .bf1_values import count
from .gametools import Failure, FailureCause, GameToolsError

REGIONS = {"asia": "Asia", "eu": "EU", "nam": "NAm", "sam": "SAm", "oc": "OC"}
SLOTS = {"none": "none", "oneToFive": "1-5", "sixToTen": "6-10", "tenPlus": "10+"}


def server_endpoint(kind: ServerKind, params: dict[str, str]) -> tuple[str, dict[str, str]]:
    if params["platform"] != "pc":
        raise GameToolsError(Failure.UNSUPPORTED)
    if kind == "status":
        return "bf1/overview", {}
    if kind == "server":
        return f"bf1/servers/{int(params['gameid'])}", {}
    search = {"name": params["name"], "limit": params["limit"], "include_empty": "true"}
    if region := params.get("region"):
        if region not in REGIONS:
            raise GameToolsError(Failure.UNSUPPORTED)
        search["regions"] = REGIONS[region]
    if mode := params.get("gamemode_filters"):
        search["modes"] = mode
    if slots := params.get("player_filters"):
        if slots not in SLOTS:
            raise GameToolsError(Failure.UNSUPPORTED)
        search["slots"] = SLOTS[slots]
    return "bf1/servers", search


def _id(value: object) -> str | None:
    return str(value) if type(value) is int and 0 < value < 10**20 else None


def _summary(data: dict[str, object]) -> dict[str, object]:
    return {
        "gameId": _id(data.get("game_id")),
        "prefix": data.get("name"),
        "currentMap": data.get("map_display_name") or data.get("map_name"),
        "mode": data.get("mode_display_name") or data.get("game_mode"),
        "region": data.get("region"),
        "playerAmount": data.get("player_count"),
        "maxPlayerAmount": data.get("max_player_count"),
        "inQueue": data.get("queue_count"),
        "inQue": data.get("queue_count"),
        "official": data.get("is_official"),
        "currentMapImage": data.get("map_image_url"),
        "url": data.get("map_image_url"),
    }


def _detail(data: dict[str, object], requested: str) -> dict[str, object]:
    summary = data.get("summary")
    if not isinstance(summary, dict):
        raise GameToolsError(Failure.INVALID_DATA)
    row = _summary(summary)
    if row["gameId"] != requested:
        raise GameToolsError(Failure.INVALID_DATA)
    extras = data.get("extras")
    rotation = data.get("map_rotation")
    settings = data.get("settings")
    row.update(
        serverId=_id(summary.get("server_id")),
        description=data.get("description") or summary.get("description"),
        favorites=extras.get("bookmark_count") if isinstance(extras, dict) else None,
        rotation=[
            {
                "mapname": item.get("map_display_name") or item.get("map_name"),
                "mode": item.get("mode_display_name") or item.get("game_mode"),
            }
            for item in rotation
            if isinstance(item, dict)
        ]
        if isinstance(rotation, list)
        else None,
        settings={
            group: {
                key: str(value) if type(value) in (float, int, bool) else value
                for key, value in items.items()
            }
            for group, items in settings.items()
            if group in SETTING_GROUPS and isinstance(items, dict)
        }
        if isinstance(settings, dict)
        and (not settings or any(isinstance(settings.get(group), dict) for group in SETTING_GROUPS))
        else None,
    )
    if isinstance(rotation, list) and rotation and not row["rotation"]:
        row["rotation"] = None
    return row


def _status(data: dict[str, object]) -> dict[str, object]:
    if data.get("available") is False:
        raise GameToolsError(Failure.INVALID_DATA, cause=FailureCause.MISSING)
    if data.get("available") is not True:
        raise GameToolsError(Failure.INVALID_DATA)
    players, servers = data.get("players"), data.get("servers")
    if not isinstance(players, dict) or not isinstance(servers, dict):
        raise GameToolsError(Failure.INVALID_DATA)
    if count(players.get("total")) is None or count(servers.get("total")) is None:
        raise GameToolsError(Failure.INVALID_DATA, cause=FailureCause.MISSING)
    regions = {
        code: {"amounts": {"soldierAmount": players.get(key), "serverAmount": servers.get(key)}}
        for code, key in (("ALL", "total"), ("Asia", "asia"), ("EU", "eu"), ("other", "other"))
    }
    regions["other"]["regionName"] = "其他地区"
    regions["ALL"]["amounts"].update(
        diceSoldierAmount=players.get("official"),
        diceServerAmount=servers.get("official"),
        communitySoldierAmount=players.get("private"),
        communityServerAmount=servers.get("private"),
    )
    return {"regions": regions}


def parse_bf_manager_server(
    kind: ServerKind, data: dict[str, object], params: dict[str, str]
) -> ServerResult:
    if kind == "status":
        return parse_server_result(kind, _status(data), params)
    if kind == "server":
        requested = str(int(params["gameid"]))
        return parse_server_result(kind, _detail(data, requested), params | {"gameid": requested})
    items = data.get("items")
    if not isinstance(items, list):
        cause = FailureCause.MISSING if "items" not in data else FailureCause.STRUCTURE
        raise GameToolsError(Failure.INVALID_DATA, cause=cause)
    # A malformed item may be skipped, but a nonempty response cannot become a successful empty search.
    rows = [_summary(item) if isinstance(item, dict) else {} for item in items]
    return parse_server_result(kind, {"servers": rows}, params)
