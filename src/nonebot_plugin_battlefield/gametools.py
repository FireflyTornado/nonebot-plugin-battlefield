import asyncio
import math
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import Enum
from time import monotonic

import httpx
from nonebot import logger

from .config import Config

RETRYABLE_STATUS = {500, 502, 503, 504}


class Failure(Enum):
    NOT_FOUND = "player_not_found"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    API_UNAVAILABLE = "upstream_unavailable"
    INVALID_DATA = "invalid_data"
    BUSY = "busy"


class GameToolsError(Exception):
    def __init__(self, reason: Failure) -> None:
        super().__init__(reason.value)
        self.reason = reason


def _retry_after(value: str | None) -> float:
    if value:
        try:
            delay = float(value)
        except ValueError:
            try:
                date = parsedate_to_datetime(value)
                delay = (date.astimezone(UTC) - datetime.now(UTC)).total_seconds()
            except (ValueError, OverflowError):
                return 5
        if math.isfinite(delay):
            return max(1, delay)
    return 5


class GameToolsClient:
    def __init__(self, config: Config, *, transport: httpx.AsyncBaseTransport | None = None):
        self.request_timeout = config.battlefield_request_timeout
        self.http = httpx.AsyncClient(
            base_url=str(config.battlefield_api_base_url),
            timeout=httpx.Timeout(
                self.request_timeout,
                connect=min(config.battlefield_connect_timeout, self.request_timeout),
            ),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=8),
            transport=transport,
        )
        self._limited_until = 0.0

    async def get_json(self, path: str, params: dict[str, str]) -> dict[str, object]:
        for attempt in (1, 2):
            if monotonic() < self._limited_until:
                raise GameToolsError(Failure.RATE_LIMITED)
            try:
                async with asyncio.timeout(self.request_timeout):
                    response = await self.http.get(path, params=params)
            except (TimeoutError, httpx.TimeoutException):
                failure = Failure.TIMEOUT
                logger.warning("[Battlefield] GameTools 请求超时 {}（第 {} 次）", path, attempt)
            except httpx.RequestError as exc:
                failure = Failure.API_UNAVAILABLE
                logger.warning(
                    "[Battlefield] GameTools 网络请求失败 {}（{}，第 {} 次）",
                    path,
                    type(exc).__name__,
                    attempt,
                )
            else:
                if response.is_success:
                    return self._decode(path, response)
                status = response.status_code
                if status == 404:
                    logger.debug("[Battlefield] GameTools 未找到玩家 {}", path)
                    raise GameToolsError(Failure.NOT_FOUND)
                logger.warning("[Battlefield] GameTools 请求失败 {}（HTTP {}）", path, status)
                if status == 429:
                    self._limited_until = max(
                        self._limited_until,
                        monotonic() + _retry_after(response.headers.get("Retry-After")),
                    )
                    raise GameToolsError(Failure.RATE_LIMITED)
                failure = Failure.API_UNAVAILABLE
                if status not in RETRYABLE_STATUS:
                    break
            if attempt == 1:
                await asyncio.sleep(0.25)
        raise GameToolsError(failure)

    @staticmethod
    def _decode(path: str, response: httpx.Response) -> dict[str, object]:
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            logger.warning("[Battlefield] GameTools 返回无效 JSON 对象 {}", path)
            raise GameToolsError(Failure.INVALID_DATA)
        return data

    async def aclose(self) -> None:
        await self.http.aclose()
