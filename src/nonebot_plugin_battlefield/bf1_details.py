from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from nonebot import logger

from .bf1_values import count, label, per_minute, percent, percent_ratio, played_seconds, win_ratio
from .gametools import Failure, GameToolsError

DetailKind = Literal["weapons", "vehicles", "classes", "modes"]
MAX_DETAIL_ROWS = 512
MAX_EQUIPMENT_NAME = 100
DEFAULT_EQUIPMENT_LIMIT = 5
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


@dataclass(frozen=True, slots=True)
class VehicleStats:
    name: str
    category: str | None
    kills: int | None
    destroyed: int | None
    seconds_played: int | None
    kpm: float | None


@dataclass(frozen=True, slots=True)
class ClassStats:
    name: str
    kills: int | None
    seconds_played: int | None
    score: int | None
    kpm: float | None


@dataclass(frozen=True, slots=True)
class ModeStats:
    name: str
    wins: int | None
    losses: int | None
    win_percent: float | None
    score: int | None


DetailEntry = WeaponStats | VehicleStats | ClassStats | ModeStats


@dataclass(frozen=True, slots=True)
class DetailStats:
    kind: DetailKind
    player_name: str | None
    entries: tuple[DetailEntry, ...]


def _weapon(row: dict[str, object]) -> WeaponStats | None:
    name = label(row.get("weaponName"), MAX_EQUIPMENT_NAME)
    kills = count(row.get("kills"))
    seconds = count(row.get("timeEquipped"))
    headshots = count(row.get("headshotKills"))
    accuracy_value = row.get("accuracy")
    accuracy = percent(accuracy_value)
    if accuracy_value is None:
        accuracy = percent_ratio(count(row.get("shotsHit")), count(row.get("shotsFired")))
    headshot_value = row.get("headshots")
    headshot_percent = percent(headshot_value)
    if headshot_value is None:
        headshot_percent = percent_ratio(headshots, kills)
    kpm = per_minute(row.get("killsPerMinute"), kills, seconds)
    if name is None or all(
        v is None for v in (kills, seconds, accuracy, headshots, headshot_percent, kpm)
    ):
        return None
    return WeaponStats(
        name, label(row.get("type")), kills, seconds, accuracy, headshots, headshot_percent, kpm
    )


def _vehicle(row: dict[str, object]) -> VehicleStats | None:
    name = label(row.get("vehicleName"), MAX_EQUIPMENT_NAME)
    kills, destroyed, seconds = (count(row.get(key)) for key in ("kills", "destroyed", "timeIn"))
    kpm = per_minute(row.get("killsPerMinute"), kills, seconds)
    if name is None or all(v is None for v in (kills, destroyed, seconds, kpm)):
        return None
    return VehicleStats(name, label(row.get("type")), kills, destroyed, seconds, kpm)


def _class(row: dict[str, object]) -> ClassStats | None:
    name = label(row.get("className"))
    kills, score = count(row.get("kills")), count(row.get("score"))
    seconds = played_seconds(row.get("secondsPlayed"), row.get("timePlayed"))
    kpm = per_minute(row.get("kpm"), kills, seconds)
    if name is None or all(v is None for v in (kills, seconds, score, kpm)):
        return None
    return ClassStats(name, kills, seconds, score, kpm)


def _mode(row: dict[str, object]) -> ModeStats | None:
    name = label(row.get("gamemodeName"))
    wins, losses, score = (count(row.get(key)) for key in ("wins", "losses", "score"))
    win_value = row.get("winPercent")
    win_percent = percent(win_value)
    if win_value is None:
        win_percent = win_ratio(wins, losses)
    if name is None or all(v is None for v in (wins, losses, win_percent, score)):
        return None
    return ModeStats(name, wins, losses, win_percent, score)


PARSERS: dict[DetailKind, tuple[str, Callable[[dict[str, object]], DetailEntry | None]]] = {
    "weapons": ("weapons", _weapon),
    "vehicles": ("vehicles", _vehicle),
    "classes": ("classes", _class),
    "modes": ("gamemodes", _mode),
}


def parse_details(kind: DetailKind, data: dict[str, object]) -> DetailStats:
    key, parse = PARSERS[kind]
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
    if len(entries) != len(rows):
        logger.debug("[Battlefield] BF1 {} 跳过 {} 条无效记录", kind, len(rows) - len(entries))
    return DetailStats(kind, label(data.get("userName")), entries)


def equipment_matches(entries: tuple[DetailEntry, ...], name: str) -> tuple[DetailEntry, ...]:
    normalized = " ".join(name.casefold().split())
    return tuple(
        entry for entry in entries if " ".join(entry.name.casefold().split()) == normalized
    )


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
