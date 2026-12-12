import asyncio
import json
from collections import deque
from dataclasses import dataclass
from time import monotonic

import httpx

from .config import BF_MANAGER_HOST, Config, trusted_bf_manager_url
from .gametools import (
    MAX_RESPONSE_BYTES,
    Failure,
    GameToolsError,
    _invalid_json_constant,
    _retry_after,
)

STATUS_FAILURES = {
    401: Failure.UNAUTHORIZED,
    403: Failure.FORBIDDEN,
    404: Failure.NOT_FOUND,
    429: Failure.RATE_LIMITED,
}


@dataclass(frozen=True, slots=True)
class BFManagerResponse:
    data: dict[str, object]
    cache_until: float | None


def _header_seconds(value: str) -> int | None:
    return int(value) if value.isascii() and value.isdecimal() and len(value) <= 10 else None


def _cache_ttl_cap(headers: httpx.Headers) -> float | None:
    directives = {}
    for item in headers.get("Cache-Control", "").split(","):
        name, _, value = item.strip().lower().partition("=")
        directives[name] = value.strip('"')
    if "no-store" in directives or "no-cache" in directives:
        return 0
    maximum = _header_seconds(directives.get("max-age", ""))
    age = _header_seconds(headers.get("Age", "")) or 0
    return max(0, maximum - age) if maximum is not None else None


class BFManagerClient:
    def __init__(self, config: Config, *, transport: httpx.AsyncBaseTransport | None = None):
        url = trusted_bf_manager_url(config.battlefield_bf_manager_api_base_url)
        key = config.battlefield_bf_manager_api_key
        if key is None:
            raise ValueError("bf-manager API Key 无效")
        value = key.get_secret_value()
        if (
            not value
            or not value.isascii()
            or not value.isprintable()
            or any(char.isspace() for char in value)
        ):
            raise ValueError("bf-manager API Key 无效")
        self._key = key
        self._timeout = config.battlefield_bf_manager_request_timeout
        self._http = httpx.AsyncClient(
            base_url=str(url).rstrip("/")
            + ("/" if url.path and url.path.rstrip("/") else "/api/v1/"),
            timeout=self._timeout,
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=8),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self._limited_until = 0.0
        self._windows = (
            (60, config.battlefield_bf_manager_requests_per_minute, deque()),
            (86400, config.battlefield_bf_manager_requests_per_day, deque()),
        )

    def _available_at(self, now: float) -> float:
        available = self._limited_until
        for period, maximum, issued in self._windows:
            while issued and issued[0] + period <= now:
                issued.popleft()
            if len(issued) >= maximum:
                available = max(available, issued[0] + period)
        return available

    @property
    def rate_limited(self) -> bool:
        now = monotonic()
        return self._available_at(now) > now

    async def get_json(self, path: str, params: dict[str, str] | None = None) -> BFManagerResponse:
        if self._http.is_closed:
            raise GameToolsError(Failure.API_UNAVAILABLE)
        now = monotonic()
        if self._available_at(now) > now:
            raise GameToolsError(Failure.RATE_LIMITED)
        request = self._http.build_request(
            "GET", path, params=params, headers={"Accept-Encoding": "identity"}
        )
        url = request.url
        if (
            url.scheme != "https"
            or url.host != BF_MANAGER_HOST
            or url.port not in (None, 443)
            or url.userinfo
            or not url.path.startswith("/api/v1/bf1/")
        ):
            raise GameToolsError(Failure.FORBIDDEN)
        secret = self._key.get_secret_value()
        request.headers["X-API-Key"] = secret
        for _, _, issued in self._windows:
            issued.append(now)

        try:
            async with asyncio.timeout(self._timeout):
                response = await self._http.send(request, stream=True)
                try:
                    self._observe_limit(response)
                    if response.status_code != 200:
                        raise GameToolsError(
                            STATUS_FAILURES.get(response.status_code, Failure.API_UNAVAILABLE)
                        )
                    cap = _cache_ttl_cap(response.headers)
                    cache_until = monotonic() + cap if cap is not None else None
                    data = await self._read_json(response, secret)
                    return BFManagerResponse(data, cache_until)
                finally:
                    await response.aclose()
        except (TimeoutError, httpx.TimeoutException):
            raise GameToolsError(Failure.TIMEOUT) from None
        except httpx.HTTPError:
            raise GameToolsError(Failure.API_UNAVAILABLE) from None

    def _observe_limit(self, response: httpx.Response) -> None:
        headers = response.headers
        delay = 0.0
        if headers.get("RateLimit-Remaining") == "0":
            reset = _header_seconds(headers.get("RateLimit-Reset", ""))
            delay = max(1, reset if reset is not None else 60)
        retry = headers.get("Retry-After")
        if response.status_code == 429 or (response.status_code == 503 and retry):
            delay = max(delay, _retry_after(retry))
        if delay:
            self._limited_until = max(self._limited_until, monotonic() + delay)

    @staticmethod
    async def _read_json(response: httpx.Response, secret: str) -> dict[str, object]:
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise GameToolsError(Failure.INVALID_DATA)
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                raise GameToolsError(Failure.INVALID_DATA)
            body.extend(chunk)
        try:
            data = json.loads(body, parse_constant=_invalid_json_constant)
            if (
                not isinstance(data, dict)
                or "error" in data
                or json.dumps(secret)[1:-1] in json.dumps(data, allow_nan=False)
            ):
                raise ValueError
        except (ValueError, RecursionError):
            raise GameToolsError(Failure.INVALID_DATA) from None
        return data

    async def aclose(self) -> None:
        await self._http.aclose()
