from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from time import monotonic, time

from .bf1_aggregate import BF1Aggregate, DetailSection, SectionState
from .bf1_bf_manager_servers import parse_bf_manager_server, server_endpoint
from .bf1_details import (
    MAX_DETAIL_ROWS,
    MAX_EQUIPMENT_NAME,
    DetailStats,
    VehicleStats,
    WeaponStats,
    parse_details,
)
from .bf1_provider import (
    Player,
    PlayerIdentity,
    PlayerQueryKind,
    PlayerResult,
    PlayerScope,
    PlayerSnapshot,
)
from .bf1_servers import ServerKind, ServerResult
from .bf1_stats import BF1Stats
from .bf1_values import (
    asset_url,
    label,
    log_field_issues,
    metric,
    percent_ratio,
    positive_id,
    quotient,
    stat_count,
)
from .bf_manager import BFManagerClient
from .bindings import validate_eaid
from .gametools import Failure, FailureCause, GameToolsError
from .rendering.equipment import equipment_url

BF_MANAGER_SOURCE = "bf-manager"
SUPPORTED_VIEWS = frozenset({"stats", "weapons", "vehicles"})
CAREER_VIEWS = frozenset({"stats", "all", "classes", "modes"})
CLASS_COUNTERS = dict(
    assault="as", medic="md", support="sp", scout="sc", tanker="tk", pilot="pt", cavalry="cv"
)
MODE_COUNTERS = {
    "conquest": ("Conquest", "mgc", "sc_conquest"),
    "operations": ("Operations", "mgb", "sc_operations"),
    "rush": ("Rush", "mgr", "sc_rush"),
    "frontlines": ("Frontlines", "mgf", "sc_tugofwar"),
    "domination": ("Domination", "mgdo", "sc_domination"),
    "war_pigeons": ("War Pigeons", "Poss", "sc_possession"),
    "team_deathmatch": ("Team Deathmatch", "mgtd", "sc_deathmatch"),
    "air_assault": ("Air Assault", "mgaas", None),
}
CAREER_SECONDS_KEYS = (
    "c_as__sa_g",
    "c_md__sa_g",
    "c_sp__sa_g",
    "c_sc__sa_g",
    "c_tk__sa_g",
    "c_pt__sa_g",
    "c_cv__sa_g",
    "c_kfk__sa_g",
)


@dataclass(frozen=True, slots=True)
class BFManagerProfile:
    identity: PlayerIdentity
    name: str | None
    avatar_url: str | None
    cache_until: float | None
    verified_at: float = 0


def _section(data: dict[str, object], name: str) -> dict[str, object]:
    value = data.get(name)
    return value if isinstance(value, dict) else {}


def _verify_identity(
    data: dict[str, object], scope: PlayerScope, expected: int, *, required: bool = True
) -> None:
    platform = data.get("platform")
    if ((required or "persona_id" in data) and positive_id(data.get("persona_id")) != expected) or (
        "platform" in data
        and (not isinstance(platform, str) or platform.casefold() != scope.platform)
    ):
        raise GameToolsError(Failure.IDENTITY_MISMATCH)


def _percent_from_ratio(value: object) -> float | None:
    number = metric(value)
    return number * 100 if number is not None and number <= 1 else None


def _career(data: dict[str, object], profile: BFManagerProfile) -> BF1Stats:
    summary = _section(data, "summary")
    combat = _section(data, "combat")
    misc = _section(data, "misc")
    raw_value = data.get("raw")
    raw = raw_value if isinstance(raw_value, dict) else None

    def confirmed(row: dict[str, object], field: str, raw_key: str) -> object:
        if raw is not None and metric(raw.get(raw_key)) is None:
            return None
        return row.get(field)

    def basic(field: str, raw_key: str) -> int | None:
        return stat_count(confirmed(summary, field, raw_key))

    kills = basic("kills", "kills")
    deaths = basic("deaths", "c___d_g")
    wins = basic("wins", "c_mwin__roo_g")
    losses = basic("losses", "c_mlos__roo_g")
    played = stat_count(confirmed(misc, "rounds_played", "c___ro_g"))
    completed = stat_count(confirmed(misc, "rounds_completed", "c___roo_g"))
    seconds = stat_count(summary.get("time_played_seconds"))
    if raw is not None and any(metric(raw.get(key)) is None for key in CAREER_SECONDS_KEYS):
        seconds = None
    sps = metric(confirmed(summary, "sps", "score"))
    rank = basic("rank", "rank")
    if all(
        value is None for value in (rank, kills, deaths, wins, losses, seconds, played, completed)
    ):
        raise GameToolsError(Failure.INVALID_DATA)
    has_accuracy = raw is None or all(
        stat_count(raw.get(key)) is not None for key in ("c___shw_g", "c___sfw_g")
    )
    headshots = stat_count(confirmed(combat, "headshots", "c___hsh_g"))
    return BF1Stats(
        player_name=profile.name,
        rank=rank,
        seconds_played=seconds,
        kills=kills,
        deaths=deaths,
        kd=metric(summary.get("kd")) if kills is not None and deaths is not None else None,
        kpm=metric(summary.get("kpm")) if kills is not None and seconds is not None else None,
        spm=metric(sps * 60) if sps is not None and seconds is not None else None,
        win_percent=percent_ratio(wins, wins + losses)
        if wins is not None and losses is not None
        else None,
        persona_id=profile.identity.persona_id,
        platform=profile.identity.scope.platform,
        avatar_url=profile.avatar_url,
        accuracy_percent=_percent_from_ratio(combat.get("accuracy")) if has_accuracy else None,
        headshot_percent=_percent_from_ratio(combat.get("headshot_rate"))
        if headshots is not None and kills is not None
        else None,
        rounds_played=played,
        rounds_completed=completed,
        wins=wins,
        losses=losses,
        kills_per_round=quotient(kills, played),
        skill=metric(confirmed(summary, "skill", "skill")),
        best_class=label(summary.get("best_class")),
        headshot_kills=headshots,
        longest_headshot_m=metric(confirmed(summary, "longest_headshot_meters", "c___hsd_ghva")),
        highest_kill_streak=basic("max_killstreak", "c___k_ghvs"),
        dogtags_taken=basic("dogtags", "c___dt_g"),
        heals=basic("heals", "c___h_g"),
        revives=basic("revives", "c___re_g"),
        repairs=basic("repairs", "c___r_g"),
        kill_assists=basic("assists", "c___kak_g"),
        avenger_kills=stat_count(confirmed(combat, "avenger_kills", "c___ak_g")),
        savior_kills=stat_count(confirmed(combat, "savior_kills", "c___sk_g")),
        vehicles_destroyed=stat_count(confirmed(combat, "vehicles_destroyed", "c_av__de_g")),
        source=BF_MANAGER_SOURCE,
        queried_at=datetime.now(UTC),
    )


def _equipment(
    data: dict[str, object], profile: BFManagerProfile, kind: PlayerQueryKind
) -> DetailStats:
    if kind not in data:
        raise GameToolsError(Failure.INVALID_DATA, cause=FailureCause.MISSING)
    rows = data[kind]
    if not isinstance(rows, list) or len(rows) > MAX_DETAIL_ROWS:
        raise GameToolsError(Failure.INVALID_DATA)
    log_field_issues(
        BF_MANAGER_SOURCE,
        kind,
        (row for row in rows if isinstance(row, dict)),
        {"name": label, "image": equipment_url, "kills": stat_count, "time_seconds": metric},
    )
    items: list[WeaponStats | VehicleStats] = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or (name := label(row.get("name"), MAX_EQUIPMENT_NAME)) is None
        ):
            continue
        category = label(row.get("category"))
        seconds = metric(row.get("time_seconds"))
        kills = stat_count(row.get("kills"))
        # Exact display variants are usable only within this source's current equipment view.
        source_id = label(row.get("guid"), 100) or f"{category or ''}\x1f{name}"
        whole_seconds = int(seconds) if seconds is not None else None
        kpm = metric(kills * 60 / seconds) if kills is not None and seconds else None
        image = (
            equipment_url(row.get("image")) if kind == "weapons" else asset_url(row.get("image"))
        )
        if kind == "weapons":
            headshots = stat_count(row.get("headshots"))
            hits = stat_count(row.get("hits"))
            shots = stat_count(row.get("shots"))
            accuracy = metric(row.get("accuracy"))
            if row.get("accuracy") is None:
                accuracy = quotient(hits, shots, 100)
            items.append(
                WeaponStats(
                    name,
                    category,
                    kills,
                    whole_seconds,
                    accuracy if shots != 0 else None,
                    headshots,
                    percent_ratio(headshots, kills),
                    kpm,
                    image_url=image,
                    source_id=source_id,
                    shots_hit=hits,
                    shots_fired=shots,
                    hits_per_kill=quotient(hits, kills),
                    reported_seconds=seconds,
                )
            )
        elif kind == "vehicles":
            items.append(
                VehicleStats(
                    name,
                    category,
                    kills,
                    stat_count(row.get("destroyed")),
                    whole_seconds,
                    kpm,
                    image_url=image,
                    source_id=source_id,
                    reported_seconds=seconds,
                )
            )
    if rows and not items:
        raise GameToolsError(Failure.INVALID_DATA)
    if items and not any(
        value is not None
        for item in items
        for value in (
            item.kills,
            item.reported_seconds,
            item.headshot_kills if isinstance(item, WeaponStats) else item.destroyed,
            item.accuracy_percent if isinstance(item, WeaponStats) else None,
            item.shots_hit if isinstance(item, WeaponStats) else None,
            item.shots_fired if isinstance(item, WeaponStats) else None,
        )
    ):
        raise GameToolsError(Failure.INVALID_DATA, cause=FailureCause.MISSING)
    identities = Counter(item.source_id.casefold() for item in items if item.source_id)
    return DetailStats(
        kind,
        profile.name,
        tuple(
            replace(item, source_id=None)
            if item.source_id and identities[item.source_id.casefold()] > 1
            else item
            for item in items
        ),
        platform=profile.identity.scope.platform,
        persona_id=profile.identity.persona_id,
        avatar_url=profile.avatar_url,
        skipped_rows=len(rows) - len(items),
        source=BF_MANAGER_SOURCE,
        queried_at=datetime.now(UTC),
    )


def _career_detail(
    data: dict[str, object],
    profile: BFManagerProfile,
    kind: PlayerQueryKind,
    *,
    seconds: int | None,
    queried_at: datetime,
) -> DetailStats:
    field, target = ("soldiers", "classes") if kind == "classes" else ("modes", "gamemodes")
    rows = data.get(field)
    if field not in data:
        raise GameToolsError(Failure.INVALID_DATA, cause=FailureCause.MISSING)
    if not isinstance(rows, list) or len(rows) > MAX_DETAIL_ROWS:
        raise GameToolsError(Failure.INVALID_DATA)
    raw = data.get("raw")

    def known(row: dict, key: str, counter: str) -> object:
        return (
            row.get(key)
            if not isinstance(raw, dict) or metric(raw.get(counter)) is not None
            else None
        )

    mapped: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            mapped.append({})
            continue
        if kind == "classes":
            name = label(row.get("class"))
            if name is None:
                mapped.append({})
                continue
            code = CLASS_COUNTERS.get(name.casefold())
            mapped.append(
                {
                    "className": name,
                    "kills": known(row, "kills", f"c_{code}__ks_g") if code else row.get("kills"),
                    "score": known(row, "score", f"sc_{name.casefold()}")
                    if code
                    else row.get("score"),
                    "secondsPlayed": known(row, "time_seconds", f"c_{code}__sa_g")
                    if code
                    else row.get("time_seconds"),
                }
            )
        else:
            name = label(row.get("mode"))
            display, code, score_key = MODE_COUNTERS.get(name or "", (name, None, None))
            wins = known(row, "wins", f"c_mwin_{code}_roo_g") if code else row.get("wins")
            losses = known(row, "losses", f"c_mlos_{code}_roo_g") if code else row.get("losses")
            mapped.append(
                {
                    "gamemodeName": display,
                    "wins": wins,
                    "losses": losses,
                    "score": known(row, "score", score_key) if score_key else row.get("score"),
                    "winPercent": _percent_from_ratio(row.get("win_rate"))
                    if wins is not None and losses is not None
                    else None,
                }
            )
    result = parse_details(
        "classes" if kind == "classes" else "modes",
        {
            target: mapped,
            "id": profile.identity.persona_id,
            "userName": profile.name,
            "avatar": profile.avatar_url,
        },
        platform=profile.identity.scope.platform,
        queried_at=queried_at,
        career_seconds=seconds,
    )
    return replace(result, source=BF_MANAGER_SOURCE)


def _career_section(
    data: dict[str, object],
    profile: BFManagerProfile,
    stats: BF1Stats,
    kind: PlayerQueryKind,
    queried_at: datetime,
) -> DetailSection:
    try:
        detail = _career_detail(
            data, profile, kind, seconds=stats.seconds_played, queried_at=queried_at
        )
    except GameToolsError as exc:
        state = SectionState.MISSING if exc.cause is FailureCause.MISSING else SectionState.INVALID
        return DetailSection(state)
    if detail.skipped_rows:
        return DetailSection(SectionState.PARTIAL, detail)
    return DetailSection(SectionState.AVAILABLE if detail.entries else SectionState.EMPTY, detail)


class BFManagerPlayerProvider:
    source = BF_MANAGER_SOURCE

    def __init__(self, client: BFManagerClient) -> None:
        self._client = client

    @property
    def rate_limited(self) -> bool:
        return self._client.rate_limited

    def supports(self, scope: PlayerScope, kind: PlayerQueryKind) -> bool:
        return scope == PlayerScope("bf1", "pc", self.source) and (
            kind in CAREER_VIEWS or kind in SUPPORTED_VIEWS
        )

    async def resolve_identity(self, scope: PlayerScope, player: Player) -> BFManagerProfile:
        if scope != PlayerScope("bf1", "pc", self.source):
            raise GameToolsError(Failure.UNSUPPORTED)
        search_cap = None
        if isinstance(player, str):
            name = validate_eaid(player)
            search = await self._client.get_json("bf1/players/search", {"name": name})
            candidates = search.data.get("personas")
            if not isinstance(candidates, list) or any(
                not isinstance(candidate, dict) for candidate in candidates
            ):
                raise GameToolsError(Failure.INVALID_DATA)
            exact = [
                candidate
                for candidate in candidates
                if (label(candidate.get("display_name")) or "").casefold() == name.casefold()
            ]
            if not exact:
                raise GameToolsError(Failure.NOT_FOUND)
            if len(exact) != 1:
                raise GameToolsError(Failure.AMBIGUOUS_IDENTITY)
            persona_id = positive_id(exact[0].get("persona_id"))
            if persona_id is None:
                raise GameToolsError(Failure.IDENTITY_MISMATCH)
            _verify_identity(exact[0], scope, persona_id)
            search_cap = search.cache_until
        else:
            persona_id = positive_id(player)
            if persona_id is None:
                raise GameToolsError(Failure.IDENTITY_MISMATCH)

        profile = await self._client.get_json(f"bf1/players/{persona_id}")
        _verify_identity(profile.data, scope, persona_id)
        if (name := label(profile.data.get("display_name"))) is None:
            raise GameToolsError(Failure.INVALID_DATA)
        caps = [cap for cap in (search_cap, profile.cache_until) if cap is not None]
        return BFManagerProfile(
            PlayerIdentity(scope, persona_id, None),
            name,
            asset_url(profile.data.get("avatar_url")),
            min(caps, default=None),
            time(),
        )

    async def fetch_player(
        self,
        scope: PlayerScope,
        player: Player,
        kind: PlayerQueryKind,
        language: str,
        *,
        direct_pid: bool = False,
    ) -> PlayerSnapshot:
        if not self.supports(scope, kind):
            raise GameToolsError(Failure.UNSUPPORTED)
        if direct_pid and isinstance(player, int):
            if positive_id(player) is None:
                raise GameToolsError(Failure.IDENTITY_MISMATCH)
            profile = BFManagerProfile(PlayerIdentity(scope, player, None), None, None, None)
        else:
            profile = await self.resolve_identity(scope, player)
        path = f"bf1/stats/{profile.identity.persona_id}"
        response = await self._client.get_json(path if kind in CAREER_VIEWS else f"{path}/{kind}")
        result = self._parse_specialty(response.data, profile, kind)
        stats = result.stats if isinstance(result, BF1Aggregate) else result
        if (
            direct_pid
            and isinstance(stats, BF1Stats)
            and (stats.kills is None or stats.deaths is None)
        ):
            row = _section(response.data, "summary")
            malformed = any(
                row.get(field) is not None and stat_count(row.get(field)) is None
                for field in ("kills", "deaths")
            )
            cause = FailureCause.STRUCTURE if malformed else FailureCause.MISSING
            raise GameToolsError(Failure.INVALID_DATA, cause=cause)
        caps = [cap for cap in (profile.cache_until, response.cache_until) if cap is not None]
        remaining = max(0, min(caps) - monotonic()) if caps else None
        return PlayerSnapshot(profile.identity, result, remaining)

    @staticmethod
    def _parse_specialty(
        data: dict[str, object], profile: BFManagerProfile, kind: PlayerQueryKind
    ) -> PlayerResult:
        scope, pid = profile.identity.scope, profile.identity.persona_id
        if kind in CAREER_VIEWS:
            row = _section(data, "summary")
            _verify_identity(data, scope, pid, required=False)
        else:
            row = data
        if kind in ("stats", "all"):
            log_field_issues(
                BF_MANAGER_SOURCE,
                kind,
                (row,),
                {
                    "display_name": label,
                    "rank": stat_count,
                    "kills": stat_count,
                    "deaths": stat_count,
                },
            )
        if row.get("persona_id") is None:
            raise GameToolsError(Failure.INVALID_DATA, cause=FailureCause.MISSING)
        _verify_identity(row, scope, pid)
        profile = replace(
            profile,
            name=profile.name or label(row.get("display_name")),
            avatar_url=profile.avatar_url or asset_url(row.get("avatar_url")),
        )
        if kind not in CAREER_VIEWS:
            return _equipment(data, profile, kind)
        if kind in ("classes", "modes"):
            seconds = stat_count(row.get("time_played_seconds"))
            raw = data.get("raw")
            if isinstance(raw, dict) and any(
                metric(raw.get(key)) is None for key in CAREER_SECONDS_KEYS
            ):
                seconds = None
            return _career_detail(
                data, profile, kind, seconds=seconds, queried_at=datetime.now(UTC)
            )
        stats = _career(data, profile)
        if kind == "stats":
            return stats
        queried_at = stats.queried_at or datetime.now(UTC)
        missing = DetailSection(SectionState.MISSING)
        return BF1Aggregate(
            stats,
            missing,
            missing,
            _career_section(data, profile, stats, "classes", queried_at),
            _career_section(data, profile, stats, "modes", queried_at),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def fetch_server(
        self,
        kind: ServerKind,
        params: dict[str, str],
    ) -> tuple[ServerResult, float | None]:
        path, filters = server_endpoint(kind, params)
        response = await self._client.get_json(path, filters)
        result = parse_bf_manager_server(kind, response.data, params)
        return replace(result, source=self.source), response.cache_until
