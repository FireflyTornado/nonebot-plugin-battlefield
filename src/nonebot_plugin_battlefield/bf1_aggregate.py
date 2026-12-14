from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from nonebot import logger

from .bf1_details import PARSERS, DetailKind, DetailStats, parse_details
from .bf1_stats import BF1Stats, parse_stats
from .gametools import Failure, GameToolsError


class SectionState(StrEnum):
    AVAILABLE = "available"
    EMPTY = "empty"
    PARTIAL = "partial"
    MISSING = "missing"
    INVALID = "invalid"


@dataclass(frozen=True, slots=True)
class DetailSection:
    state: SectionState
    data: DetailStats | None = None


@dataclass(frozen=True, slots=True)
class BF1Aggregate:
    stats: BF1Stats
    weapons: DetailSection
    vehicles: DetailSection
    classes: DetailSection
    modes: DetailSection
    career_available: bool = True

    def section(self, kind: DetailKind) -> DetailSection:
        return getattr(self, kind)


def _parse_section(kind: DetailKind, data: dict[str, object], stats: BF1Stats) -> DetailSection:
    field, _ = PARSERS[kind]
    if field not in data:
        return DetailSection(SectionState.MISSING)
    try:
        detail = parse_details(
            kind,
            data,
            platform=stats.platform,
            queried_at=stats.queried_at,
            career_seconds=stats.seconds_played,
        )
    except GameToolsError as exc:
        if exc.reason is not Failure.INVALID_DATA:
            raise
        return DetailSection(SectionState.INVALID)
    if detail.skipped_rows:
        return DetailSection(SectionState.PARTIAL, detail)
    return DetailSection(SectionState.AVAILABLE if detail.entries else SectionState.EMPTY, detail)


def parse_aggregate(
    data: dict[str, object],
    *,
    platform: str | None = None,
    queried_at: datetime | None = None,
    require_name: bool = True,
) -> BF1Aggregate:
    stats = parse_stats(data, platform=platform, queried_at=queried_at)
    if require_name and stats.player_name is None:
        logger.warning("[Battlefield] BF1 聚合响应缺少玩家名称")
        raise GameToolsError(Failure.INVALID_DATA)
    return BF1Aggregate(
        stats,
        _parse_section("weapons", data, stats),
        _parse_section("vehicles", data, stats),
        _parse_section("classes", data, stats),
        _parse_section("modes", data, stats),
    )
