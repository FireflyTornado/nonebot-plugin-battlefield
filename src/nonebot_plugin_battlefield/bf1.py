import asyncio
import math
import re
from collections import OrderedDict
from dataclasses import dataclass, fields
from functools import partial
from time import monotonic

from nonebot import logger

from .bindings import BindingService, validate_eaid
from .config import Config
from .database import UserKey
from .gametools import Failure, GameToolsClient, GameToolsError

CACHE_SIZE = 256
MAX_IN_FLIGHT = 8
BF1_STATS_PATH = "bf1/stats/"
TIME_PLAYED = re.compile(r"(?:(\d{1,8}) days?, )?(\d{1,8}):([0-5]\d):([0-5]\d)", re.ASCII)
Lookup = tuple[str, str]


class NoBinding(LookupError):
    pass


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


def _count(value: object) -> int | None:
    if type(value) is int and 0 <= value <= 2**63 - 1:
        return value
    return None


def _metric(value: object) -> float | None:
    if type(value) is int:
        count = _count(value)
        return float(count) if count is not None else None
    if type(value) is float and math.isfinite(value) and value >= 0:
        return value
    return None


def _seconds(data: dict[str, object]) -> int | None:
    seconds = _count(data.get("secondsPlayed"))
    if seconds is not None:
        return seconds
    time_played = data.get("timePlayed")
    if isinstance(time_played, str) and (match := TIME_PLAYED.fullmatch(time_played)):
        days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
        return ((days * 24 + hours) * 60 + minutes) * 60 + seconds
    return None


def _win_percent(data: dict[str, object]) -> float | None:
    value = data.get("winPercent")
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,6})?%", value):
        value = float(value[:-1])
    percent = _metric(value)
    if percent is not None and percent <= 100:
        return percent
    wins, losses = _count(data.get("wins")), _count(data.get("loses"))
    if wins is not None and losses is not None and wins + losses > 0:
        return 100 * wins / (wins + losses)
    return None


def parse_stats(data: dict[str, object]) -> BF1Stats:
    name = data.get("userName")
    player_name = name.strip() if isinstance(name, str) and name.isprintable() else ""
    seconds = _seconds(data)
    kills, deaths = _count(data.get("kills")), _count(data.get("deaths"))
    kd, kpm = _metric(data.get("killDeath")), _metric(data.get("killsPerMinute"))
    if kd is None and kills is not None and deaths:
        kd = kills / deaths
    if kpm is None and kills is not None and seconds:
        kpm = 60 * kills / seconds
    stats = BF1Stats(
        player_name=player_name if 0 < len(player_name) <= 64 else None,
        rank=_count(data.get("rank")),
        seconds_played=seconds,
        kills=kills,
        deaths=deaths,
        kd=kd,
        kpm=kpm,
        spm=_metric(data.get("scorePerMinute")),
        win_percent=_win_percent(data),
    )
    missing = {field.name for field in fields(stats) if getattr(stats, field.name) is None}
    if len(missing - {"player_name"}) == len(fields(stats)) - 1:
        logger.warning("[Battlefield] BF1 数据解析失败，响应没有可用的战绩字段")
        raise GameToolsError(Failure.INVALID_DATA)
    if missing:
        logger.debug("[Battlefield] BF1 响应缺少可用字段 {}", ", ".join(sorted(missing)))
    return stats


class BF1Service:
    def __init__(self, client: GameToolsClient, bindings: BindingService, config: Config) -> None:
        self.client = client
        self.bindings = bindings
        self.platform = config.battlefield_default_platform
        self.language = config.battlefield_default_language
        self.ttl = config.battlefield_cache_ttl
        self._cache: OrderedDict[Lookup, tuple[float, BF1Stats]] = OrderedDict()
        self._in_flight: dict[Lookup, asyncio.Task[BF1Stats]] = {}
        self._closed = False

    async def stats_for(self, user: UserKey | None, eaid: str | None = None) -> BF1Stats:
        if eaid is None:
            if user is None:
                raise NoBinding
            eaid = await self.bindings.get(user)
            if eaid is None:
                raise NoBinding
        return await self.get_stats(validate_eaid(eaid))

    async def get_stats(self, player: str | int) -> BF1Stats:
        if self._closed:
            raise GameToolsError(Failure.API_UNAVAILABLE)
        # GameTools stats 的 id 是 persona ID，对应 playerid 参数。
        key = ("playerid", str(player)) if isinstance(player, int) else ("name", player)
        cached = self._cache.get(key)
        if cached is not None:
            if cached[0] > monotonic():
                self._cache.move_to_end(key)
                return cached[1]
            del self._cache[key]
        task = self._in_flight.get(key)
        if task is not None and task.done():
            del self._in_flight[key]
            task = None
        if task is None:
            if len(self._in_flight) >= MAX_IN_FLIGHT:
                raise GameToolsError(Failure.BUSY)
            task = asyncio.create_task(self._fetch(key))
            self._in_flight[key] = task
            task.add_done_callback(partial(self._complete, key))
        return await asyncio.shield(task)

    def _complete(self, key: Lookup, task: asyncio.Task[BF1Stats]) -> None:
        if self._in_flight.get(key) is task:
            del self._in_flight[key]
        if not task.cancelled():
            task.exception()

    async def _fetch(self, key: Lookup) -> BF1Stats:
        data = await self.client.get_json(
            BF1_STATS_PATH,
            {
                key[0]: key[1],
                "platform": self.platform,
                "lang": self.language,
                "format_values": "false",
            },
        )
        stats = parse_stats(data)
        if self.ttl > 0:
            self._cache[key] = (monotonic() + self.ttl, stats)
            if len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return stats

    async def aclose(self) -> None:
        self._closed = True
        tasks = list(self._in_flight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.client.aclose()
