"""Select and bound display records before resolving any media."""

from dataclasses import dataclass, replace
from datetime import datetime
from math import ceil
from typing import Literal

from ..bf1_aggregate import BF1Aggregate
from ..bf1_details import (
    DEFAULT_EQUIPMENT_LIMIT,
    MAX_EQUIPMENT_LIMIT,
    ClassStats,
    DetailStats,
    ModeStats,
    VehicleStats,
    WeaponStats,
    equipment_matches,
)
from ..bf1_servers import ServerDetails, ServerQuery, ServerResults, ServerSearch, ServerSummary
from ..bf1_stats import BF1Stats
from .equipment import equipment_image as equipment_image

EquipmentKind = Literal["weapons", "vehicles"]
Equipment = WeaponStats | VehicleStats
INFANTRY = ("Assault", "Medic", "Support", "Scout")
PLOT_HEIGHT = 276


@dataclass(frozen=True, slots=True)
class Identity:
    player_name: str | None
    platform: str | None
    queried_at: datetime | None
    rank: int | None = None
    seconds_played: int | None = None
    avatar_url: str | None = None
    source: str = "GameTools"
    used_backup: bool = False

    @classmethod
    def from_stats(cls, stats: BF1Stats | DetailStats) -> "Identity":
        if isinstance(stats, BF1Stats):
            return cls(
                stats.player_name,
                stats.platform,
                stats.queried_at,
                stats.rank,
                stats.seconds_played,
                stats.avatar_url,
                stats.source,
                stats.used_backup,
            )
        return cls(
            stats.player_name,
            stats.platform,
            stats.queried_at,
            avatar_url=stats.avatar_url,
            source=stats.source,
            used_backup=stats.used_backup,
        )


@dataclass(frozen=True, slots=True)
class EquipmentList:
    kind: EquipmentKind
    entries: tuple[Equipment, ...]
    detail: bool = False
    partial: bool = False


@dataclass(frozen=True, slots=True)
class Career:
    stats: BF1Stats
    weapons: EquipmentList | None
    vehicles: EquipmentList | None
    career_available: bool = True


@dataclass(frozen=True, slots=True)
class ClassList:
    entries: tuple[ClassStats, ...]
    shares: dict[str, float] | None
    heights: dict[str, int]


@dataclass(frozen=True, slots=True)
class ModeList:
    entries: tuple[ModeStats, ...]
    partial: bool


@dataclass(frozen=True, slots=True)
class SearchCard:
    result: ServerResults
    request: ServerSearch


@dataclass(frozen=True, slots=True)
class ServerCard:
    result: ServerDetails
    request: ServerQuery


@dataclass(frozen=True, slots=True)
class Card:
    identity: Identity | None
    body: Career | EquipmentList | ClassList | ModeList | SearchCard | ServerCard

    def equipment(self) -> tuple[Equipment, ...]:
        body = self.body
        if isinstance(body, Career):
            return tuple(
                item for group in (body.weapons, body.vehicles) if group for item in group.entries
            )
        return body.entries if isinstance(body, EquipmentList) else ()

    def media(self) -> tuple[str, ...]:
        keys = ["banner"]
        if self.identity is not None:
            keys.extend(("avatar", self.identity.avatar_url))
        body = self.body
        if isinstance(body, Career):
            for listing in (body.weapons, body.vehicles):
                if listing is not None:
                    keys.extend(equipment_image(item) for item in listing.entries)
        elif isinstance(body, EquipmentList):
            keys.extend(equipment_image(item) for item in body.entries)
        elif isinstance(body, ClassList):
            keys.append("classes-poster")
            keys.extend(entry.image_url for entry in body.entries)
        elif isinstance(body, SearchCard):
            keys.extend(map_key(server) for server in body.result.servers[: body.request.limit])
        elif isinstance(body, ServerCard) and body.request.view is None:
            keys.append(map_key(body.result.server))
        return tuple(dict.fromkeys(key for key in keys if key))

    def missing_media(self) -> tuple[str, ...]:
        missing = []
        if self.identity is not None and not self.identity.avatar_url:
            missing.append("avatar")
        body = self.body
        if isinstance(body, Career):
            listings = (body.weapons, body.vehicles)
        else:
            listings = (body,) if isinstance(body, EquipmentList) else ()
        for listing in listings:
            if listing is not None and any(not equipment_image(entry) for entry in listing.entries):
                missing.append(listing.kind)
        if isinstance(body, ClassList) and any(not entry.image_url for entry in body.entries):
            missing.append("classes")
        return tuple(missing)


def map_key(server: ServerSummary) -> str | None:
    return server.map_image_url or (f"map:{server.map_name}" if server.map_name else None)


def _ranked(result: DetailStats, limit: int) -> tuple[Equipment, ...]:
    rows = (
        entry
        for entry in result.entries
        if isinstance(entry, (WeaponStats, VehicleStats))
        and (
            any(
                value is not None and value > 0
                for value in (
                    entry.kills,
                    entry.seconds_played,
                    entry.shots_fired if isinstance(entry, WeaponStats) else entry.destroyed,
                    entry.shots_hit if isinstance(entry, WeaponStats) else None,
                    entry.headshot_kills if isinstance(entry, WeaponStats) else None,
                )
            )
        )
    )
    return tuple(
        sorted(rows, key=lambda entry: -1 if entry.kills is None else entry.kills, reverse=True)[
            :limit
        ]
    )


def _equipment(
    result: DetailStats, kind: EquipmentKind, limit: int, name: str | None
) -> EquipmentList | None:
    if name is None:
        return EquipmentList(kind, _ranked(result, limit), partial=bool(result.skipped_rows))
    matches = equipment_matches(result.entries, name)
    if len(matches) != 1 or not isinstance(matches[0], (WeaponStats, VehicleStats)):
        return None
    return EquipmentList(kind, (matches[0],), detail=True)


def class_list(result: DetailStats) -> ClassList:
    entries = tuple(
        entry
        for entry in result.entries
        if isinstance(entry, ClassStats) and entry.name in INFANTRY
    )
    by_name = {entry.name: entry.seconds_played for entry in entries}
    seconds = {name: value for name, value in by_name.items() if value is not None}
    total = sum(seconds.values())
    shares = heights = None
    if len(entries) == len(seconds) == len(INFANTRY) and total > 0:
        shares = {name: 100 * seconds[name] / total for name in INFANTRY}
        scale = max(10, ceil(max(shares.values()) / 10) * 10)
        heights = {name: round(PLOT_HEIGHT * part / scale) for name, part in shares.items()}
    # Keep at most one record per label and suppress data from duplicate entries.
    counts = {name: sum(row.name == name for row in entries) for name in INFANTRY}
    return ClassList(tuple(row for row in entries if counts[row.name] == 1), shares, heights or {})


def _preview(detail: DetailStats | None, kind: EquipmentKind) -> EquipmentList | None:
    if not detail:
        return None
    ranked = tuple(row for row in _ranked(detail, 3) if row.kills is not None)
    if not ranked and any(row.kills is None and row.seconds_played for row in detail.entries):
        return None
    return EquipmentList(kind, ranked, partial=bool(detail.skipped_rows))


def player_card(
    result: BF1Aggregate | BF1Stats | DetailStats,
    *,
    limit: int = DEFAULT_EQUIPMENT_LIMIT,
    name: str | None = None,
) -> Card | None:
    if isinstance(result, BF1Aggregate):
        stats = result.stats
        weapons = _preview(result.weapons.data, "weapons")
        vehicles = _preview(result.vehicles.data, "vehicles")
        identity = Identity.from_stats(stats)
        parts = {"生涯": stats.source} if result.career_available else {}
        for label, section in (("武器", result.weapons), ("载具", result.vehicles)):
            if section.data is not None:
                parts[label] = section.data.source
        if len(set(parts.values())) > 1:
            sources = " / ".join(f"{key} {value}" for key, value in parts.items())
            identity = replace(identity, source=f"混合（{sources}）", used_backup=False)
        return Card(identity, Career(stats, weapons, vehicles, result.career_available))
    identity = Identity.from_stats(result)
    if isinstance(result, BF1Stats):
        return Card(identity, Career(result, None, None))
    if result.kind in ("weapons", "vehicles"):
        selection = _equipment(result, result.kind, max(1, min(limit, MAX_EQUIPMENT_LIMIT)), name)
        return Card(identity, selection) if selection is not None else None
    if result.kind == "classes":
        return Card(identity, class_list(result))
    rows = tuple(entry for entry in result.entries if isinstance(entry, ModeStats))[:12]
    return Card(
        identity, ModeList(rows, bool(result.skipped_rows or len(result.entries) > len(rows)))
    )
