import asyncio
import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import Enum
from time import monotonic

import httpx
from nonebot import logger

from .config import Config

RETRYABLE_STATUS = {500, 502, 503, 504}
MAX_RESPONSE_BYTES = 512 * 1024
AUTH_COOLDOWN = 300


class Failure(Enum):
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    UNSUPPORTED = "unsupported"
    AMBIGUOUS_IDENTITY = "ambiguous_identity"
    NOT_FOUND = "not_found"
    NAME_UNVERIFIED = "name_unverified"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    API_UNAVAILABLE = "upstream_unavailable"
    INVALID_DATA = "invalid_data"
    INCOMPLETE_CATEGORY = "incomplete_category"
    IDENTITY_MISMATCH = "identity_mismatch"
    BUSY = "busy"


class FailureCause(Enum):
    NETWORK = "network_error"
    HTTP = "http_error"
    API = "api_error"
    STRUCTURE = "invalid_structure"
    MISSING = "missing_required_data"


class GameToolsError(Exception):
    def __init__(self, reason: Failure, *, cause: FailureCause | None = None) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.cause = cause or (FailureCause.STRUCTURE if reason is Failure.INVALID_DATA else None)


class PermissionBackoff:
    def __init__(self) -> None:
        self.until = 0.0
        self.reason = Failure.UNAUTHORIZED

    def check(self) -> None:
        if monotonic() < self.until:
            raise GameToolsError(self.reason)

    def observe(self, status: int, source: str) -> None:
        if status in (401, 403) and monotonic() >= self.until:
            self.reason = Failure.UNAUTHORIZED if status == 401 else Failure.FORBIDDEN
            self.until = monotonic() + AUTH_COOLDOWN
            logger.warning(
                "[Battlefield] {} HTTP {}，暂停认证探测 {} 秒", source, status, AUTH_COOLDOWN
            )


@dataclass(frozen=True, slots=True)
class JSONResponse:
    data: dict[str, object]
    cache_until: float | None


def _header_seconds(value: str) -> int | None:
    return int(value) if value.isascii() and value.isdecimal() and len(value) <= 10 else None


def _cache_until(headers: httpx.Headers) -> float | None:
    directives = {}
    for item in headers.get("Cache-Control", "").split(","):
        name, _, value = item.strip().lower().partition("=")
        directives[name] = value.strip('"')
    now = monotonic()
    if directives.keys() & {"no-store", "no-cache", "private"}:
        return now
    maximum = _header_seconds(directives.get("max-age", ""))
    age = _header_seconds(headers.get("Age", "")) or 0
    return now + max(0, maximum - age) if maximum is not None else None


def _invalid_json_constant(_: str) -> None:
    raise ValueError("non-finite JSON constant")


def _retry_after(value: str | None) -> float:
    if value:
        try:
            delay = float(value)
        except ValueError:
            try:
                date = parsedate_to_datetime(value)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=UTC)
                delay = (date - datetime.now(UTC)).total_seconds()
            except (ValueError, OverflowError):
                return 5
        if math.isfinite(delay):
            return max(1, delay)
    return 5


class GameToolsClient:
    def __init__(self, config: Config, *, transport: httpx.AsyncBaseTransport | None = None):
        self._warnings: dict[str, float] = {}
        self.request_timeout = config.battlefield_request_timeout
        self.http = httpx.AsyncClient(
            base_url=str(config.battlefield_api_base_url),
            timeout=httpx.Timeout(
                self.request_timeout,
                connect=min(config.battlefield_connect_timeout, self.request_timeout),
            ),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=8),
            headers={"Accept-Encoding": "identity"},
            transport=transport,
        )
        self._limited_until = 0.0
        self._permission = PermissionBackoff()

    @property
    def rate_limited(self) -> bool:
        return monotonic() < self._limited_until

    def _warn(self, message: str, *args) -> None:
        now = monotonic()
        if self._warnings.get(message, 0) <= now:
            self._warnings[message] = now + 30
            logger.warning(message, *args)
        else:
            logger.debug(message, *args)

    async def get_json(self, path: str, params: dict[str, str]) -> dict[str, object]:
        return (await self.get_response(path, params)).data

    async def get_response(
        self, path: str, params: dict[str, str], *, retry: bool = True
    ) -> JSONResponse:
        for attempt in range(1, 3 if retry else 2):
            self._permission.check()
            if self.rate_limited:
                raise GameToolsError(Failure.RATE_LIMITED)
            cause = None
            logger.debug(
                "[Battlefield] event=upstream_request source=gametools endpoint={} attempt={}",
                path,
                attempt,
            )
            try:
                async with asyncio.timeout(self.request_timeout):
                    async with self.http.stream("GET", path, params=params) as response:
                        if response.is_success:
                            expires = _cache_until(response.headers)
                            return JSONResponse(await self._read_json(path, response), expires)
            except (TimeoutError, httpx.TimeoutException):
                failure = Failure.TIMEOUT
                self._warn("[Battlefield] GameTools 请求超时 {}（第 {} 次）", path, attempt)
            except httpx.RequestError as exc:
                failure = Failure.API_UNAVAILABLE
                cause = FailureCause.NETWORK
                self._warn(
                    "[Battlefield] GameTools 网络请求失败 {}（{}，第 {} 次）",
                    path,
                    type(exc).__name__,
                    attempt,
                )
            else:
                status = response.status_code
                self._permission.observe(status, "GameTools")
                self._permission.check()
                if status == 404:
                    logger.debug("[Battlefield] GameTools 返回 HTTP 404 {}", path)
                    raise GameToolsError(Failure.NOT_FOUND, cause=FailureCause.HTTP)
                if status in (405, 501):
                    raise GameToolsError(Failure.UNSUPPORTED, cause=FailureCause.HTTP)
                self._warn("[Battlefield] GameTools 请求失败 {}（HTTP {}）", path, status)
                retry_after = response.headers.get("Retry-After")
                if status == 429 or (status == 503 and retry_after):
                    self._limited_until = max(
                        self._limited_until,
                        monotonic() + _retry_after(retry_after),
                    )
                    if status == 429:
                        raise GameToolsError(Failure.RATE_LIMITED)
                    raise GameToolsError(Failure.API_UNAVAILABLE, cause=FailureCause.HTTP)
                failure = Failure.API_UNAVAILABLE
                cause = FailureCause.HTTP
                if status not in RETRYABLE_STATUS:
                    break
            if retry and attempt == 1:
                await asyncio.sleep(0.25)
        raise GameToolsError(failure, cause=cause)

    async def _read_json(self, path: str, response: httpx.Response) -> dict[str, object]:
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            self._warn("[Battlefield] GameTools 返回未请求的内容编码 {}", path)
            raise GameToolsError(Failure.INVALID_DATA)
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                self._warn("[Battlefield] GameTools 响应超过大小限制 {}", path)
                raise GameToolsError(Failure.INVALID_DATA)
            body.extend(chunk)
        try:
            data = json.loads(body, parse_constant=_invalid_json_constant)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            self._warn("[Battlefield] GameTools 返回无效 JSON 对象 {}", path)
            raise GameToolsError(Failure.INVALID_DATA)
        if data.get("errors") or data.get("error"):
            raise GameToolsError(Failure.INVALID_DATA, cause=FailureCause.API)
        return data

    async def aclose(self) -> None:
        await self.http.aclose()
