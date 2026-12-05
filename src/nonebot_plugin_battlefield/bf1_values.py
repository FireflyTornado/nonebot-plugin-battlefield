import math
import re

MAX_INT64 = (1 << 63) - 1
TIME_PLAYED = re.compile(
    r"(?:(\d{1,8}) days?, )?(\d{1,8}):([0-5]\d):([0-5]\d)(?:\.\d{1,6})?", re.ASCII
)
FORMATTED_PERCENT = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,6})?%")


def count(value: object) -> int | None:
    if type(value) is int and 0 <= value <= MAX_INT64:
        return value
    return None


def metric(value: object) -> float | None:
    if type(value) is int:
        integer = count(value)
        return float(integer) if integer is not None else None
    if type(value) is float and math.isfinite(value) and 0 <= value <= MAX_INT64:
        return value
    return None


def label(value: object, limit: int = 64) -> str | None:
    if not isinstance(value, str) or len(value) > limit or not value.isprintable():
        return None
    return value.strip() or None


def played_seconds(seconds: object, formatted: object) -> int | None:
    numeric = count(seconds)
    if numeric is not None:
        return numeric
    if isinstance(formatted, str) and (match := TIME_PLAYED.fullmatch(formatted)):
        days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
        return ((days * 24 + hours) * 60 + minutes) * 60 + seconds
    return None


def percent(value: object) -> float | None:
    if isinstance(value, str) and FORMATTED_PERCENT.fullmatch(value):
        value = float(value[:-1])
    numeric = metric(value)
    return numeric if numeric is not None and numeric <= 100 else None


def percent_ratio(numerator: int | None, denominator: int | None) -> float | None:
    if numerator is not None and denominator and numerator <= denominator:
        return 100 * numerator / denominator
    return None


def win_ratio(wins: int | None, losses: int | None) -> float | None:
    if wins is None or losses is None:
        return None
    return percent_ratio(wins, wins + losses)


def per_minute(value: object, kills: int | None, seconds: int | None) -> float | None:
    if value is None and kills is not None and seconds:
        return 60 * kills / seconds
    return metric(value)
