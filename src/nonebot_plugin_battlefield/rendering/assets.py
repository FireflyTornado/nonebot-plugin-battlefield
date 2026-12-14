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
from nonebot import logger
from PIL import Image

from ..config import Config
from .equipment import (
    PUBLIC_IMAGES,
    Equipment,
    equipment_image,
    local_filename,
    local_keys,
    read_index,
)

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


class AssetError(ValueError):
    """A fixed diagnostic reason that contains no asset URL or local path."""


def asset_filename(key: str) -> str:
    return sha256(key.encode()).hexdigest() + ".img"


def approved_url(key: str) -> httpx.URL | None:
    if len(key) > 1024 or any(ord(char) < 33 or char == "\\" for char in key):
        return None
    try:
        parts = urlsplit(key)
        if (
            parts.scheme != "https"
            or (parts.hostname not in HOSTS and key not in PUBLIC_IMAGES)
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


def _read_file(path: Path, size: int, *, expires: bool = False) -> bytes | None:
    stat = path.stat()
    if path.is_symlink() or not path.is_file():
        raise AssetError("local_path")
    if stat.st_size > size:
        raise AssetError("too_large")
    if expires and time() - stat.st_mtime >= CACHE_TTL:
        return None
    with path.open("rb") as stream:
        content = stream.read(size + 1)
    if len(content) > size:
        raise AssetError("too_large")
    try:
        decode_image(content).close()
        return content
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise AssetError("decode_failed") from exc


class DiskCache:
    def __init__(self, directory: Path, capacity: int) -> None:
        self.directory = directory
        self.capacity = capacity

    def read(self, key: str) -> bytes | None:
        if not self.capacity:
            return None
        path = self.directory / asset_filename(key)
        try:
            content = _read_file(path, min(self.capacity, MAX_DOWNLOAD), expires=True)
        except (OSError, AssetError):
            content = None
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
        self._diagnostics: OrderedDict[tuple[str, str], float] = OrderedDict()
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

    def _local_images(self, keys: tuple[str, ...]) -> tuple[dict[str, bytes], set[tuple[str, str]]]:
        found = {}
        issues = set()
        local = self.local
        if local is not None and not local.is_dir():
            issues.add(("local_path", "assets_dir"))
            local = None
        for key in keys:
            image = None
            if local is not None:
                filename = f"{key}.png" if key in STATIC_NAMES else asset_filename(key)
                subject = key if key in STATIC_NAMES else "local_override"
                try:
                    image = _read_file(local / filename, MAX_LOCAL)
                except FileNotFoundError:
                    if key == "classes-poster":
                        issues.add(("local_path", subject))
                except AssetError as exc:
                    issues.add((str(exc), subject))
                except OSError:
                    issues.add(("local_path", subject))
            if image is None:
                image = self.bundled.get(key)
            if image is not None:
                found[key] = image
        return found, issues

    @cached_property
    def bundled(self) -> dict[str, bytes]:
        images = {}
        for key in ("banner", "avatar"):
            try:
                images[key] = (RESOURCES / f"{key}.png").read_bytes()
            except OSError:
                pass
        return images

    def _note(self, reason: str, subject: str) -> None:
        key = (reason, subject)
        now = monotonic()
        if self._diagnostics.get(key, 0) > now:
            return
        self._diagnostics[key] = now + FAIL_TTL
        self._diagnostics.move_to_end(key)
        if len(self._diagnostics) > MAX_FILES:
            self._diagnostics.popitem(last=False)
        level = "WARNING" if reason == "local_path" else "DEBUG"
        logger.log(level, "[Battlefield] 素材 {}（{}）", reason, subject)

    def _equipment_files(self, entries: tuple[Equipment, ...]):
        directory = self.local / "equipment"
        try:
            index = read_index(directory)
        except FileNotFoundError:
            index = {}
        except (OSError, ValueError, RecursionError):
            return {}, {("local_path", "equipment_index")}, set()
        local, issues, covered = {}, set(), set()
        for entry in entries:
            keys = local_keys(entry)
            filename = next((index[k] for k in keys if k in index), None)
            url = equipment_image(entry)
            filename = filename or local_filename(entry)
            if not filename:
                continue
            try:
                local[keys[0]] = _read_file(directory / filename, MAX_LOCAL)
                covered.add(url)
            except FileNotFoundError:
                continue
            except AssetError as exc:
                issues.add((str(exc), "equipment"))
            except OSError:
                issues.add(("local_path", "equipment"))
        uncovered = {
            equipment_image(entry) for entry in entries if local_keys(entry)[0] not in local
        }
        return local, issues, covered - uncovered

    async def resolve(
        self,
        keys: tuple[str, ...],
        *,
        missing: tuple[str, ...] = (),
        equipment: tuple[Equipment, ...] = (),
    ) -> dict[str, bytes]:
        if self._closed:
            return {}
        found, issues = await _disk(self._local_images, keys)
        if self.local and equipment:
            overrides, errors, covered = await _disk(self._equipment_files, equipment)
            found.update(overrides)
            issues.update(errors)
            keys = tuple(key for key in keys if key not in covered)
        for reason, subject in issues:
            self._note(reason, subject)
        for subject in missing:
            self._note("upstream_missing", subject)
        pending = []
        for key in keys:
            if key in found or key in STATIC_NAMES or key.startswith("map:"):
                continue
            url = approved_url(key)
            if url is None:
                self._note("origin_rejected", "remote")
            elif not self.remote:
                self._note("remote_disabled", url.host)
            else:
                pending.append(key)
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
                try:
                    image = await _disk(decode_image, content)
                    image.close()
                except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                    raise AssetError("decode_failed") from exc
            except (TimeoutError, httpx.TimeoutException):
                reason = "timeout"
            except AssetError as exc:
                reason = str(exc)
            except (OSError, ValueError, httpx.HTTPError):
                reason = "network_error"
            else:
                try:
                    async with self._disk_lock:
                        await _disk(self.cache.store, key, content)
                except OSError:
                    pass
                return content
            url = approved_url(key)
            self._note(reason, url.host if url is not None else "remote")
            if not self._closed:
                self._failed[key] = monotonic() + FAIL_TTL
                self._failed.move_to_end(key)
                if len(self._failed) > MAX_FILES:
                    self._failed.popitem(last=False)
            return None

    async def _download(self, key: str) -> bytes:
        url = approved_url(key)
        if url is None:
            raise AssetError("origin_rejected")
        host = url.host
        try:
            address = await self._resolver(host)
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise AssetError("origin_rejected") from exc
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise AssetError("origin_rejected")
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
                raise AssetError(
                    f"http_{response.status_code}" if response.status_code != 200 else "encoding"
                )
            if int(response.headers.get("content-length", "0")) > MAX_DOWNLOAD:
                raise AssetError("too_large")
            content = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                if len(content) + len(chunk) > MAX_DOWNLOAD:
                    raise AssetError("too_large")
                content.extend(chunk)
            return bytes(content)

    async def aclose(self) -> None:
        self._closed = True
        jobs = tuple(self._pending.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        self._failed.clear()
        self._diagnostics.clear()
        await self.http.aclose()
