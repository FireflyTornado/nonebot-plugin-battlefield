import math
import re
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

from nonebot import logger

MAX_INT64 = (1 << 63) - 1
TIME_PLAYED = re.compile(
    r"(?:(\d{1,8}) days?, )?(\d{1,8}):([0-5]\d):([0-5]\d)(?:\.\d{1,6})?", re.ASCII
)
FORMATTED_PERCENT = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,6})?%")


def count(value: object) -> int | None:
    if type(value) is int and 0 <= value <= MAX_INT64:
        return value
    return None


def stat_count(value: object) -> int | None:
    if type(value) is float and 0 <= value <= MAX_INT64 and value.is_integer():
        return int(value)
    return count(value)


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


def positive_id(value: object) -> int | None:
    # Do not recover identifiers from JSON floats, which can have lost integer precision.
    return value if type(value) is int and 1 <= value <= MAX_INT64 else None


def asset_url(value: object) -> str | None:
    url = label(value, 2048)
    if url is None or any(char.isspace() for char in url) or "\\" in url:
        return None
    try:
        parts = urlsplit(url)
        if (
            parts.scheme in {"https", "http"}
            and parts.hostname
            and parts.username is None
            and parts.port != 0
        ):
            return url
    except ValueError:
        pass
    return None


def played_seconds(seconds: object, formatted: object) -> int | None:
    numeric = stat_count(seconds)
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


def quotient(numerator: int | None, denominator: int | None, scale: int = 1) -> float | None:
    if numerator is not None and denominator:
        return metric(scale * numerator / denominator)
    return None


def per_minute(value: object, total: int | None, seconds: int | None) -> float | None:
    if value is None:
        return quotient(total, seconds, scale=60)
    return metric(value)


def log_field_issues(
    source: str,
    view: str,
    rows: Iterable[dict],
    validators: dict[str, Callable[[object], object]],
) -> None:
    missing: dict[str, int] = {}
    invalid: dict[str, int] = {}
    for row in rows:
        for field, validate in validators.items():
            value = row.get(field)
            if value is None:
                missing[field] = missing.get(field, 0) + 1
            elif validate(value) is None:
                invalid[field] = invalid.get(field, 0) + 1
    if missing or invalid:
        logger.debug(
            "[Battlefield] event=field_issues source={} view={} missing={} invalid={}",
            source,
            view,
            missing,
            invalid,
        )
