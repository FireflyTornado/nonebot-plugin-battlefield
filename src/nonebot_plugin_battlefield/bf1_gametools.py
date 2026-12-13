from datetime import UTC, datetime
from time import monotonic

from nonebot import logger

from .bf1_aggregate import parse_aggregate
from .bf1_details import parse_details
from .bf1_provider import Player, PlayerIdentity, PlayerQueryKind, PlayerScope, PlayerSnapshot
from .bf1_stats import parse_stats
from .bf1_values import asset_url, label, log_field_issues, positive_id, stat_count
from .gametools import Failure, FailureCause, GameToolsClient, GameToolsError, JSONResponse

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
    data: dict[str, object],
    scope: PlayerScope,
    persona_id: int | None = None,
    *,
    strict: bool = False,
) -> PlayerIdentity:
    actual_id = positive_id(data.get("id"))
    platform = data.get("platform")
    if strict and data.get("id") is None:
        raise GameToolsError(Failure.INVALID_DATA, cause=FailureCause.MISSING)
    if (
        actual_id is None
        or (persona_id is not None and actual_id != persona_id)
        or (strict and "platform" in data and platform is None)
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
        self,
        scope: PlayerScope,
        player: Player,
        kind: PlayerQueryKind,
        language: str,
        *,
        single_request: bool = False,
    ) -> PlayerSnapshot:
        if scope.game != "bf1" or scope.source != self.source:
            raise GameToolsError(Failure.IDENTITY_MISMATCH)
        endpoint, numeric = ENDPOINTS[kind]
        path = f"{scope.game}/{endpoint}/"
        params = {"platform": scope.platform, "lang": language}
        if numeric:
            params["format_values"] = "false"
        if isinstance(player, int):
            response = await self._client.get_response(
                path, params | {"playerid": str(player)}, retry=not single_request
            )
            identity = _verify_identity(response.data, scope, player, strict=single_request)
        else:
            response, identity = await self._fetch_by_name(
                scope,
                player,
                path,
                params,
                single_request=single_request,
            )

        data = response.data
        queried_at = datetime.now(UTC)
        if kind in ("stats", "all"):
            log_field_issues(
                self.source,
                kind,
                (data,),
                {
                    "userName": label,
                    "avatar": asset_url,
                    "rank": stat_count,
                    "kills": stat_count,
                    "deaths": stat_count,
                },
            )
            if single_request and any(
                stat_count(data.get(field)) is None for field in ("kills", "deaths")
            ):
                malformed = any(
                    data.get(field) is not None and stat_count(data.get(field)) is None
                    for field in ("kills", "deaths")
                )
                cause = FailureCause.STRUCTURE if malformed else FailureCause.MISSING
                raise GameToolsError(Failure.INVALID_DATA, cause=cause)
        if kind in ("weapons", "vehicles") and isinstance(rows := data.get(kind), list):
            log_field_issues(
                self.source,
                kind,
                (row for row in rows if isinstance(row, dict)),
                {"image": asset_url, "kills": stat_count},
            )
        if kind == "all":
            result = parse_aggregate(
                data,
                platform=scope.platform,
                queried_at=queried_at,
                require_name=not single_request,
            )
        elif kind == "stats":
            result = parse_stats(data, platform=scope.platform, queried_at=queried_at)
        else:
            result = parse_details(kind, data, platform=scope.platform, queried_at=queried_at)
        cap = response.cache_until
        return PlayerSnapshot(
            identity, result, max(0, cap - monotonic()) if cap is not None else None
        )

    async def _resolve_name(
        self, scope: PlayerScope, name: str
    ) -> tuple[PlayerIdentity, str | None, float | None]:
        response = await self._client.get_response(
            f"{scope.game}/player/",
            {"name": name, "platform": scope.platform, "skip_battlelog": "true"},
        )
        data = response.data
        if not _matches_name(data, name):
            raise GameToolsError(Failure.IDENTITY_MISMATCH)
        return (
            _verify_identity(data, scope),
            asset_url(data.get("avatar")),
            response.cache_until,
        )

    async def _fetch_by_name(
        self,
        scope: PlayerScope,
        name: str,
        path: str,
        params: dict[str, str],
        *,
        single_request: bool,
    ) -> tuple[JSONResponse, PlayerIdentity]:
        response = None
        try:
            response = await self._client.get_response(
                path, params | {"name": name}, retry=not single_request
            )
        except GameToolsError as exc:
            if single_request or exc.reason is not Failure.NOT_FOUND:
                raise
        if single_request:
            assert response is not None
            identity = _verify_identity(response.data, scope, strict=True)
            if not _matches_name(response.data, name):
                raise GameToolsError(Failure.NAME_UNVERIFIED)
            return response, identity
        if (
            response is not None
            and _matches_name(response.data, name)
            and positive_id(response.data.get("id"))
        ):
            return response, _verify_identity(response.data, scope)

        try:
            resolved, avatar, identity_cap = await self._resolve_name(scope, name)
        except GameToolsError as exc:
            if response is not None and exc.reason is Failure.NOT_FOUND:
                raise GameToolsError(Failure.IDENTITY_MISMATCH) from None
            raise
        if response is None or positive_id(response.data.get("id")) != resolved.persona_id:
            response = await self._client.get_response(
                path, params | {"playerid": str(resolved.persona_id)}
            )
        data = response.data
        identity = _verify_identity(data, scope, resolved.persona_id)
        if resolved.user_id is not None:
            if identity.user_id is not None and identity.user_id != resolved.user_id:
                raise GameToolsError(Failure.IDENTITY_MISMATCH)
            if identity.user_id is None:
                data = data | {"userId": resolved.user_id}
                identity = resolved
        if avatar is not None and not asset_url(data.get("avatar")):
            data = data | {"avatar": avatar}
        caps = [cap for cap in (identity_cap, response.cache_until) if cap is not None]
        return JSONResponse(data, min(caps, default=None)), identity
