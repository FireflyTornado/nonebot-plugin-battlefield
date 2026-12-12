from datetime import UTC, datetime

from nonebot import logger

from .bf1_aggregate import parse_aggregate
from .bf1_details import parse_details
from .bf1_provider import Player, PlayerIdentity, PlayerQueryKind, PlayerScope, PlayerSnapshot
from .bf1_stats import parse_stats
from .bf1_values import asset_url, label, positive_id
from .gametools import Failure, GameToolsClient, GameToolsError

GAMETOOLS_SOURCE = "gametools"
ENDPOINTS: dict[PlayerQueryKind, tuple[str, bool]] = {
    "stats": ("stats", True),
    "all": ("all", True),
    "weapons": ("weapons", True),
    "vehicles": ("vehicles", False),
    "classes": ("classes", False),
    "modes": ("gamemode", True),
}


def _matches_name(data: dict[str, object], name: str) -> bool:
    return (label(data.get("userName")) or "").casefold() == name.casefold()


def _verify_identity(
    data: dict[str, object], scope: PlayerScope, persona_id: int | None = None
) -> PlayerIdentity:
    actual_id = positive_id(data.get("id"))
    platform = data.get("platform")
    if (
        actual_id is None
        or (persona_id is not None and actual_id != persona_id)
        or (
            platform is not None
            and (not isinstance(platform, str) or platform.casefold() != scope.platform)
        )
    ):
        logger.warning("[Battlefield] BF1 响应 Persona ID 或平台与请求不一致")
        raise GameToolsError(Failure.IDENTITY_MISMATCH)
    return PlayerIdentity(scope, actual_id, positive_id(data.get("userId")))


class GameToolsPlayerProvider:
    source = GAMETOOLS_SOURCE

    def __init__(self, client: GameToolsClient) -> None:
        self._client = client

    @property
    def rate_limited(self) -> bool:
        return self._client.rate_limited

    async def fetch_player(
        self, scope: PlayerScope, player: Player, kind: PlayerQueryKind, language: str
    ) -> PlayerSnapshot:
        if scope.game != "bf1" or scope.source != self.source:
            raise GameToolsError(Failure.IDENTITY_MISMATCH)
        endpoint, numeric = ENDPOINTS[kind]
        path = f"{scope.game}/{endpoint}/"
        params = {"platform": scope.platform, "lang": language}
        if numeric:
            params["format_values"] = "false"
        if isinstance(player, int):
            data = await self._client.get_json(path, params | {"playerid": str(player)})
            identity = _verify_identity(data, scope, player)
        else:
            data, identity = await self._fetch_by_name(scope, player, path, params)

        queried_at = datetime.now(UTC)
        if kind == "all":
            result = parse_aggregate(data, platform=scope.platform, queried_at=queried_at)
        elif kind == "stats":
            result = parse_stats(data, platform=scope.platform, queried_at=queried_at)
        else:
            result = parse_details(kind, data, platform=scope.platform, queried_at=queried_at)
        return PlayerSnapshot(identity, result)

    async def _resolve_name(
        self, scope: PlayerScope, name: str
    ) -> tuple[PlayerIdentity, str | None]:
        data = await self._client.get_json(
            f"{scope.game}/player/",
            {"name": name, "platform": scope.platform, "skip_battlelog": "true"},
        )
        if not _matches_name(data, name):
            raise GameToolsError(Failure.IDENTITY_MISMATCH)
        return _verify_identity(data, scope), asset_url(data.get("avatar"))

    async def _fetch_by_name(
        self, scope: PlayerScope, name: str, path: str, params: dict[str, str]
    ) -> tuple[dict[str, object], PlayerIdentity]:
        data = None
        try:
            data = await self._client.get_json(path, params | {"name": name})
        except GameToolsError as exc:
            if exc.reason is not Failure.NOT_FOUND:
                raise
        if data is not None and _matches_name(data, name) and positive_id(data.get("id")):
            return data, _verify_identity(data, scope)

        try:
            resolved, avatar = await self._resolve_name(scope, name)
        except GameToolsError as exc:
            if data is not None and exc.reason is Failure.NOT_FOUND:
                raise GameToolsError(Failure.IDENTITY_MISMATCH) from None
            raise
        if data is None or positive_id(data.get("id")) != resolved.persona_id:
            data = await self._client.get_json(
                path, params | {"playerid": str(resolved.persona_id)}
            )
        identity = _verify_identity(data, scope, resolved.persona_id)
        if resolved.user_id is not None:
            if identity.user_id is not None and identity.user_id != resolved.user_id:
                raise GameToolsError(Failure.IDENTITY_MISMATCH)
            if identity.user_id is None:
                data = data | {"userId": resolved.user_id}
                identity = resolved
        if avatar is not None and not asset_url(data.get("avatar")):
            data = data | {"avatar": avatar}
        return data, identity
