from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from nonebot import logger

from .bf1_values import (
    asset_url,
    label,
    metric,
    per_minute,
    percent,
    percent_ratio,
    played_seconds,
    positive_id,
    quotient,
    stat_count,
    win_ratio,
)
from .gametools import Failure, FailureCause, GameToolsError
from .names import class_name, matches_name

DetailKind = Literal["weapons", "vehicles", "classes", "modes"]
MAX_DETAIL_ROWS = 512
MAX_EQUIPMENT_NAME = 100
DEFAULT_EQUIPMENT_LIMIT = 10
MAX_EQUIPMENT_LIMIT = 10
MAX_OTHER_LIMIT = 12


@dataclass(frozen=True, slots=True)
class WeaponStats:
    name: str
    category: str | None
    kills: int | None
    seconds_played: int | None
    accuracy_percent: float | None
    headshot_kills: int | None
    headshot_percent: float | None
    kpm: float | None
    image_url: str | None = None
    shots_fired: int | None = None
    shots_hit: int | None = None
    hits_per_kill: float | None = None
    reported_accuracy_percent: float | None = field(default=None, compare=False, repr=False)
    reported_headshot_percent: float | None = field(default=None, compare=False, repr=False)
    source_id: str | None = None
    reported_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class VehicleStats:
    name: str
    category: str | None
    kills: int | None
    destroyed: int | None
    seconds_played: int | None
    kpm: float | None
    image_url: str | None = None
    source_id: str | None = None
    is_category: bool = False
    reported_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class ClassStats:
    name: str
    kills: int | None
    seconds_played: int | None
    score: int | None
    kpm: float | None
    image_url: str | None = None
    alt_image_url: str | None = None
    spm: float | None = None
    career_time_percent: float | None = None


@dataclass(frozen=True, slots=True)
class ModeStats:
    name: str
    wins: int | None
    losses: int | None
    win_percent: float | None
    score: int | None
    decided_rounds: int | None = None
    reported_win_percent: float | None = field(default=None, compare=False, repr=False)


DetailEntry = WeaponStats | VehicleStats | ClassStats | ModeStats


@dataclass(frozen=True, slots=True)
class DetailStats:
    kind: DetailKind
    player_name: str | None
    entries: tuple[DetailEntry, ...]
    platform: str | None = None
    queried_at: datetime | None = field(default=None, compare=False)
    skipped_rows: int = 0
    persona_id: int | None = None
    user_id: int | None = None
    avatar_url: str | None = None
    source: str = "GameTools"
    used_backup: bool = False


def _hits_per_kill(value: object, hits: int | None, kills: int | None) -> float | None:
    if not kills:
        return None
    computed = quotient(hits, kills)
    if value is None:
        return computed
    reported = metric(value)
    if reported is not None and computed is not None and abs(reported - computed) > 0.0051:
        logger.debug("[Battlefield] BF1 武器每击杀命中数与命中及击杀计数不一致")
        return None
    return reported


def _source_id(row: dict[str, object]) -> str | None:
    raw = row.get("id")
    number = positive_id(raw)
    return label(row.get("guid"), 100) or (str(number) if number else label(raw, 100))


def _weapon(row: dict[str, object]) -> WeaponStats | None:
    name = label(row.get("weaponName"), MAX_EQUIPMENT_NAME)
    kills = stat_count(row.get("kills"))
    seconds = stat_count(row.get("timeEquipped"))
    headshots = stat_count(row.get("headshotKills"))
    shots_fired = stat_count(row.get("shotsFired"))
    shots_hit = stat_count(row.get("shotsHit"))
    accuracy_value = row.get("accuracy")
    accuracy = percent(accuracy_value)
    if accuracy_value is None:
        accuracy = quotient(shots_hit, shots_fired, 100)
    elif accuracy is None and shots_hit is not None and shots_fired:
        reported = metric(accuracy_value)
        calculated = quotient(shots_hit, shots_fired, 100)
        if reported and reported > 100 and calculated and abs(reported - calculated) <= 0.051:
            accuracy = reported
    headshot_value = row.get("headshots")
    headshot_percent = percent(headshot_value)
    if headshot_value is None:
        headshot_percent = percent_ratio(headshots, kills)
    kpm = per_minute(row.get("killsPerMinute"), kills, seconds)
    hits_per_kill = _hits_per_kill(row.get("hitVKills"), shots_hit, kills)
    if name is None or all(
        v is None
        for v in (
            kills,
            seconds,
            accuracy,
            headshots,
            headshot_percent,
            kpm,
            shots_fired,
            shots_hit,
        )
    ):
        return None
    return WeaponStats(
        name,
        label(row.get("type")),
        kills,
        seconds,
        None if shots_fired == 0 else accuracy,
        headshots,
        None if kills == 0 else headshot_percent,
        kpm,
        image_url=asset_url(row.get("image")),
        shots_fired=shots_fired,
        shots_hit=shots_hit,
        hits_per_kill=hits_per_kill,
        reported_accuracy_percent=accuracy if shots_fired == 0 else None,
        reported_headshot_percent=headshot_percent if kills == 0 else None,
        source_id=_source_id(row),
    )


def _vehicle(row: dict[str, object]) -> VehicleStats | None:
    name = label(row.get("vehicleName"), MAX_EQUIPMENT_NAME)
    kills, destroyed, seconds = (
        stat_count(row.get(key)) for key in ("kills", "destroyed", "timeIn")
    )
    kpm = per_minute(row.get("killsPerMinute"), kills, seconds)
    if name is None or all(v is None for v in (kills, destroyed, seconds, kpm)):
        return None
    return VehicleStats(
        name,
        label(row.get("type")),
        kills,
        destroyed,
        seconds,
        kpm,
        image_url=asset_url(row.get("image")),
        source_id=_source_id(row),
    )


def _class(row: dict[str, object]) -> ClassStats | None:
    name = label(row.get("className"))
    kills, score = stat_count(row.get("kills")), stat_count(row.get("score"))
    seconds = played_seconds(row.get("secondsPlayed"), row.get("timePlayed"))
    kpm = per_minute(row.get("kpm"), kills, seconds)
    if name is None or all(v is None for v in (kills, seconds, score, kpm)):
        return None
    return ClassStats(
        class_name(name),
        kills,
        seconds,
        score,
        kpm,
        image_url=asset_url(row.get("image")),
        alt_image_url=asset_url(row.get("altImage")),
        spm=quotient(score, seconds, scale=60),
    )


def _mode(row: dict[str, object]) -> ModeStats | None:
    name = label(row.get("gamemodeName"))
    wins, losses, score = (stat_count(row.get(key)) for key in ("wins", "losses", "score"))
    win_value = row.get("winPercent")
    win_percent = percent(win_value)
    if win_value is None:
        win_percent = win_ratio(wins, losses)
    if name is None or all(v is None for v in (wins, losses, win_percent, score)):
        return None
    rounds = stat_count(wins + losses) if wins is not None and losses is not None else None
    return ModeStats(
        name,
        wins,
        losses,
        None if rounds == 0 else win_percent,
        score,
        decided_rounds=rounds,
        reported_win_percent=win_percent if rounds == 0 else None,
    )


PARSERS: dict[DetailKind, tuple[str, Callable[[dict[str, object]], DetailEntry | None]]] = {
    "weapons": ("weapons", _weapon),
    "vehicles": ("vehicles", _vehicle),
    "classes": ("classes", _class),
    "modes": ("gamemodes", _mode),
}


def parse_details(
    kind: DetailKind,
    data: dict[str, object],
    *,
    platform: str | None = None,
    queried_at: datetime | None = None,
    career_seconds: int | None = None,
) -> DetailStats:
    key, parse = PARSERS[kind]
    if key not in data:
        raise GameToolsError(Failure.INVALID_DATA, cause=FailureCause.MISSING)
    rows = data.get(key)
    if not isinstance(rows, list) or len(rows) > MAX_DETAIL_ROWS:
        logger.warning("[Battlefield] BF1 {} 列表结构无效或超出长度限制", kind)
        raise GameToolsError(Failure.INVALID_DATA)
    entries = tuple(
        entry for row in rows if isinstance(row, dict) and (entry := parse(row)) is not None
    )
    if rows and not entries:
        logger.warning("[Battlefield] BF1 {} 列表没有可用记录", kind)
        raise GameToolsError(Failure.INVALID_DATA)
    skipped_rows = len(rows) - len(entries)
    if skipped_rows:
        logger.debug("[Battlefield] BF1 {} 跳过 {} 条无效记录", kind, skipped_rows)
    if kind == "classes" and career_seconds:
        entries = tuple(
            replace(entry, career_time_percent=percent_ratio(entry.seconds_played, career_seconds))
            if isinstance(entry, ClassStats)
            else entry
            for entry in entries
        )
    return DetailStats(
        kind,
        label(data.get("userName")),
        entries,
        platform,
        queried_at,
        skipped_rows,
        persona_id=positive_id(data.get("id")),
        user_id=positive_id(data.get("userId")),
        avatar_url=asset_url(data.get("avatar")),
    )


def equipment_matches(entries: tuple[DetailEntry, ...], name: str) -> tuple[DetailEntry, ...]:
    return tuple(
        entry
        for entry in entries
        if isinstance(entry, (WeaponStats, VehicleStats))
        and matches_name(
            "weapons" if isinstance(entry, WeaponStats) else "vehicles", entry.name, name
        )
    )


def equipment_identity(entry: DetailEntry, *, asset: bool = False) -> tuple[str, str] | None:
    if not isinstance(entry, (WeaponStats, VehicleStats)):
        return None
    if entry.source_id and not asset:
        return "id", entry.source_id.casefold()
    if entry.image_url:
        url = urlsplit(entry.image_url)
        if (
            url.scheme == "https"
            and url.netloc
            in {
                "eaassets-a.akamaihd.net",
                "cdn.gametools.network",
            }
            and url.path
            and not url.query
            and not url.fragment
        ):
            return "asset", entry.image_url
    return None


def rank_equipment(entries: tuple[DetailEntry, ...]) -> list[tuple[int | None, DetailEntry]]:
    equipment = (entry for entry in entries if isinstance(entry, (WeaponStats, VehicleStats)))
    ordered = sorted(
        equipment, key=lambda entry: -1 if entry.kills is None else entry.kills, reverse=True
    )
    ranked: list[tuple[int | None, DetailEntry]] = []
    last_kills = None
    rank = 0
    for index, entry in enumerate(ordered, start=1):
        if entry.kills != last_kills:
            rank = index
            last_kills = entry.kills
        ranked.append((rank if entry.kills is not None else None, entry))
    return ranked
