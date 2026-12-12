from dataclasses import dataclass, field, fields
from datetime import datetime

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
from .gametools import Failure, GameToolsError


@dataclass(frozen=True, slots=True)
class BF1Stats:
    player_name: str | None
    rank: int | None
    seconds_played: int | None
    kills: int | None
    deaths: int | None
    kd: float | None
    kpm: float | None
    spm: float | None
    win_percent: float | None
    persona_id: int | None = None
    user_id: int | None = None
    platform: str | None = None
    avatar_url: str | None = None
    rank_name: str | None = None
    rank_image_url: str | None = None
    rank_progress: int | None = None
    rank_progress_target: int | None = None
    accuracy_percent: float | None = None
    headshot_percent: float | None = None
    rounds_played: int | None = None
    wins: int | None = None
    losses: int | None = None
    kills_per_round: float | None = None
    skill: float | None = None
    infantry_kill_death_ratio: float | None = None
    infantry_kills_per_minute: float | None = None
    best_class: str | None = None
    headshot_kills: int | None = None
    longest_headshot_m: float | None = None
    highest_kill_streak: int | None = None
    dogtags_taken: int | None = None
    heals: int | None = None
    revives: int | None = None
    repairs: int | None = None
    kill_assists: int | None = None
    avenger_kills: int | None = None
    savior_kills: int | None = None
    award_score: int | None = None
    bonus_score: int | None = None
    squad_score: int | None = None
    queried_at: datetime | None = field(default=None, compare=False)
    source: str = "GameTools"
    rounds_completed: int | None = None
    vehicles_destroyed: int | None = None
    used_backup: bool = False

    @property
    def rank_progress_percent(self) -> float | None:
        return percent_ratio(self.rank_progress, self.rank_progress_target)


_METADATA = {
    "player_name",
    "persona_id",
    "user_id",
    "platform",
    "avatar_url",
    "rank_name",
    "rank_image_url",
    "rank_progress",
    "rank_progress_target",
    "best_class",
    "queried_at",
    "source",
    "rounds_completed",
    "vehicles_destroyed",
    "used_backup",
}
_STAT_FIELDS = tuple(item.name for item in fields(BF1Stats) if item.name not in _METADATA)


def parse_stats(
    data: dict[str, object], *, platform: str | None = None, queried_at: datetime | None = None
) -> BF1Stats:
    seconds = played_seconds(data.get("secondsPlayed"), data.get("timePlayed"))
    kills, deaths = stat_count(data.get("kills")), stat_count(data.get("deaths"))
    wins, losses = stat_count(data.get("wins")), stat_count(data.get("loses"))
    headshot_kills = stat_count(data.get("headShots"))
    rounds = stat_count(data.get("roundsPlayed"))
    headshot_value = data.get("headshots")
    headshot_percent = (
        percent_ratio(headshot_kills, kills) if headshot_value is None else percent(headshot_value)
    )
    kd = data.get("killDeath")
    win_percent = data.get("winPercent")
    stats = BF1Stats(
        player_name=label(data.get("userName")),
        rank=stat_count(data.get("rank")),
        seconds_played=seconds,
        kills=kills,
        deaths=deaths,
        kd=quotient(kills, deaths) if kd is None else metric(kd),
        kpm=per_minute(data.get("killsPerMinute"), kills, seconds),
        spm=metric(data.get("scorePerMinute")),
        win_percent=win_ratio(wins, losses) if win_percent is None else percent(win_percent),
        persona_id=positive_id(data.get("id")),
        user_id=positive_id(data.get("userId")),
        platform=platform,
        avatar_url=asset_url(data.get("avatar")),
        rank_name=label(data.get("rankName")),
        rank_image_url=asset_url(data.get("rankImg")),
        rank_progress=stat_count(data.get("currentRankProgress")),
        rank_progress_target=stat_count(data.get("totalRankProgress")),
        accuracy_percent=percent(data.get("accuracy")),
        headshot_percent=None if kills == 0 else headshot_percent,
        rounds_played=rounds,
        wins=wins,
        losses=losses,
        kills_per_round=quotient(kills, rounds),
        skill=metric(data.get("skill")),
        infantry_kill_death_ratio=metric(data.get("infantryKillDeath")),
        infantry_kills_per_minute=metric(data.get("infantryKillsPerMinute")),
        best_class=label(data.get("bestClass")),
        headshot_kills=headshot_kills,
        longest_headshot_m=metric(data.get("longestHeadShot")),
        highest_kill_streak=stat_count(data.get("highestKillStreak")),
        dogtags_taken=stat_count(data.get("dogtagsTaken")),
        heals=stat_count(data.get("heals")),
        revives=stat_count(data.get("revives")),
        repairs=stat_count(data.get("repairs")),
        kill_assists=stat_count(data.get("killAssists")),
        avenger_kills=stat_count(data.get("avengerKills")),
        savior_kills=stat_count(data.get("saviorKills")),
        award_score=stat_count(data.get("awardScore")),
        bonus_score=stat_count(data.get("bonusScore")),
        squad_score=stat_count(data.get("squadScore")),
        queried_at=queried_at,
    )
    missing = [name for name in _STAT_FIELDS if getattr(stats, name) is None]
    if len(missing) == len(_STAT_FIELDS):
        logger.warning("[Battlefield] BF1 数据解析失败，响应没有可用的战绩字段")
        raise GameToolsError(Failure.INVALID_DATA)
    if missing:
        logger.debug("[Battlefield] BF1 响应缺少可用字段 {}", ", ".join(missing))
    return stats
