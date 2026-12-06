"""Resolve trusted local images and optional media from approved HTTPS origins."""

import asyncio
import ipaddress
import os
import re
import socket
import tempfile
from collections import OrderedDict
from collections.abc import Callable
from functools import cached_property, partial
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import monotonic, time
from urllib.parse import urlsplit

import httpx
from PIL import Image

from ..config import Config

RESOURCES = Path(__file__).with_name("resources")
STATIC_NAMES = {"banner", "avatar", "classes-poster"}
HOSTS = frozenset(
    {"eaassets-a.akamaihd.net", "eaavatarservice.akamaized.net", "cdn.gametools.network"}
)
SUFFIX_FORMATS = ("PNG", "JPEG", "WEBP")
MAX_DOWNLOAD = 2 * 1024**2
MAX_LOCAL = 4 * 1024**2
MAX_PIXELS = 4_000_000
MAX_FILES = 512
MAX_PENDING = 64
CACHE_TTL = 7 * 24 * 3600
FAIL_TTL = 60
CACHE_FILENAME = re.compile(r"[a-f0-9]{64}\.img")


def asset_filename(key: str) -> str:
    return sha256(key.encode()).hexdigest() + ".img"


def approved_url(key: str) -> httpx.URL | None:
    if len(key) > 1024 or any(ord(char) < 33 or char == "\\" for char in key):
        return None
    try:
        parts = urlsplit(key)
        if (
            parts.scheme != "https"
            or parts.hostname not in HOSTS
            or parts.port not in (None, 443)
            or parts.username is not None
            or parts.fragment
            or not parts.path
            or parts.netloc.endswith(":")
        ):
            return None
        url = httpx.URL(key)
    except (ValueError, httpx.InvalidURL):
        return None
    return url if url.host == parts.hostname else None


async def public_address(host: str) -> str:
    answers = await asyncio.get_running_loop().getaddrinfo(
        host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
    )
    ips = {ipaddress.ip_address(item[4][0]) for item in answers}
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
        raise ValueError("unexpected image origin address")
    return str(min(ips, key=lambda ip: (ip.version, int(ip))))


def decode_image(content: bytes) -> Image.Image:
    with Image.open(BytesIO(content), formats=SUFFIX_FORMATS) as image:
        if image.width * image.height > MAX_PIXELS or max(image.size) > 4096:
            raise ValueError("image dimensions exceed the limit")
        if getattr(image, "n_frames", 1) != 1:
            raise ValueError("animated images are not supported")
        return image.convert("RGBA")


def _checked_file(path: Path, size: int, *, expires: bool = False) -> bytes | None:
    try:
        stat = path.stat()
        if path.is_symlink() or not path.is_file() or stat.st_size > size:
            return None
        if expires and time() - stat.st_mtime >= CACHE_TTL:
            return None
        with path.open("rb") as stream:
            content = stream.read(size + 1)
        if len(content) > size:
            return None
        decode_image(content).close()
        return content
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


class DiskCache:
    def __init__(self, directory: Path, capacity: int) -> None:
        self.directory = directory
        self.capacity = capacity

    def read(self, key: str) -> bytes | None:
        if not self.capacity:
            return None
        path = self.directory / asset_filename(key)
        content = _checked_file(path, min(self.capacity, MAX_DOWNLOAD), expires=True)
        if content is None:
            path.unlink(missing_ok=True)
        else:
            # Order reads by access time while retaining the original modification time for TTL.
            os.utime(path, (time(), path.stat().st_mtime))
        return content

    def trim(self, *, reserve: int = 0) -> None:
        if not self.directory.is_dir():
            return
        entries = []
        for path in self.directory.iterdir():
            if not CACHE_FILENAME.fullmatch(path.name) or path.is_symlink() or not path.is_file():
                continue
            stat = path.stat()
            if time() - stat.st_mtime >= CACHE_TTL:
                path.unlink(missing_ok=True)
            else:
                entries.append((stat.st_atime, stat.st_size, path))
        entries.sort(reverse=True)
        size = count = 0
        for _, length, path in entries:
            if size + length + reserve > self.capacity or count >= MAX_FILES - bool(reserve):
                path.unlink(missing_ok=True)
            else:
                size += length
                count += 1

    def store(self, key: str, content: bytes) -> None:
        if not self.capacity or len(content) > self.capacity:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        self.trim(reserve=len(content))
        with tempfile.NamedTemporaryFile(
            dir=self.directory, prefix=".write-", delete=False
        ) as file:
            pending = Path(file.name)
            try:
                file.write(content)
                file.close()
                pending.replace(self.directory / asset_filename(key))
            finally:
                pending.unlink(missing_ok=True)


async def _disk(operation: Callable, *args):
    # Wait for an already-started disk operation before shutting down the cache.
    work = asyncio.create_task(asyncio.to_thread(operation, *args))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        await asyncio.gather(work, return_exceptions=True)
        raise


class AssetManager:
    def __init__(
        self,
        config: Config,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver=public_address,
    ) -> None:
        self.local = config.battlefield_image_assets_dir
        self.remote = config.battlefield_remote_images
        self.timeout = config.battlefield_asset_timeout
        self.cache = DiskCache(
            config.battlefield_image_cache_dir, config.battlefield_image_cache_mib * 1024**2
        )
        self._resolver = resolver
        self._semaphore = asyncio.Semaphore(config.battlefield_asset_workers)
        self._disk_lock = asyncio.Lock()
        self._cache_checked = False
        self._pending: dict[str, asyncio.Task] = {}
        self._failed: OrderedDict[str, float] = OrderedDict()
        self._closed = False
        # The URL connects to a pinned, validated address. Disallow cross-origin TLS connection reuse.
        self.http = httpx.AsyncClient(
            timeout=self.timeout,
            follow_redirects=False,
            trust_env=False,
            limits=httpx.Limits(
                max_connections=config.battlefield_asset_workers, max_keepalive_connections=0
            ),
            transport=transport,
        )

    def _local_images(self, keys: tuple[str, ...]) -> dict[str, bytes]:
        found = {}
        for key in keys:
            image = None
            if self.local is not None:
                filename = f"{key}.png" if key in STATIC_NAMES else asset_filename(key)
                image = _checked_file(self.local / filename, MAX_LOCAL)
            if image is None:
                image = self.bundled.get(key)
            if image is not None:
                found[key] = image
        return found

    @cached_property
    def bundled(self) -> dict[str, bytes]:
        images = {}
        for key in ("banner", "avatar"):
            try:
                images[key] = (RESOURCES / f"{key}.png").read_bytes()
            except OSError:
                pass
        return images

    async def resolve(self, keys: tuple[str, ...]) -> dict[str, bytes]:
        if self._closed:
            return {}
        found = await _disk(self._local_images, keys)
        if not self.remote or self._closed:
            return found
        pending = tuple(key for key in keys if key not in found and approved_url(key) is not None)
        values = await asyncio.gather(*(self._get(key) for key in pending))
        found.update((key, image) for key, image in zip(pending, values, strict=True) if image)
        return found

    async def _get(self, key: str) -> bytes | None:
        if self._closed:
            return None
        task = self._pending.get(key)
        if task is None:
            if self._failed.get(key, 0) > monotonic() or len(self._pending) >= MAX_PENDING:
                return None
            task = asyncio.create_task(self._load(key))
            self._pending[key] = task
            task.add_done_callback(partial(self._complete, key))
        return await asyncio.shield(task)

    def _complete(self, key: str, task: asyncio.Task) -> None:
        self._pending.pop(key, None)
        if not task.cancelled():
            task.exception()

    async def _load(self, key: str) -> bytes | None:
        async with self._semaphore:
            try:
                async with self._disk_lock:
                    if not self._cache_checked:
                        await _disk(self.cache.trim)
                        self._cache_checked = True
                    cached = await _disk(self.cache.read, key)
                if cached is not None:
                    return cached
            except OSError:
                pass
            try:
                async with asyncio.timeout(self.timeout):
                    content = await self._download(key)
                image = await _disk(decode_image, content)
                image.close()
            except (
                TimeoutError,
                OSError,
                ValueError,
                SyntaxError,
                httpx.HTTPError,
                Image.DecompressionBombError,
            ):
                self._failed[key] = monotonic() + FAIL_TTL
                self._failed.move_to_end(key)
                if len(self._failed) > MAX_FILES:
                    self._failed.popitem(last=False)
                return None
            try:
                async with self._disk_lock:
                    await _disk(self.cache.store, key, content)
            except OSError:
                pass
            return content

    async def _download(self, key: str) -> bytes:
        url = approved_url(key)
        if url is None:
            raise ValueError("invalid image URL")
        host = url.host
        address = await self._resolver(host)
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise ValueError("unsupported network address")
        async with self.http.stream(
            "GET",
            url.copy_with(host=address),
            headers={"Host": host, "Accept-Encoding": "identity"},
            extensions={"sni_hostname": host},
        ) as response:
            if (
                response.status_code != 200
                or response.headers.get("content-encoding", "identity") != "identity"
            ):
                raise ValueError("unexpected image response")
            if int(response.headers.get("content-length", "0")) > MAX_DOWNLOAD:
                raise ValueError("image length exceeds the limit")
            content = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                if len(content) + len(chunk) > MAX_DOWNLOAD:
                    raise ValueError("image length exceeds the limit")
                content.extend(chunk)
            return bytes(content)

    async def aclose(self) -> None:
        self._closed = True
        jobs = tuple(self._pending.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        self._failed.clear()
        await self.http.aclose()
