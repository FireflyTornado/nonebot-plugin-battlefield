"""Bounded asynchronous admission around CPU-bound Pillow rendering."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from nonebot import logger

from ..config import Config
from .assets import AssetManager
from .models import Card
from .pillow import PillowRenderer


class ImageService:
    def __init__(
        self,
        config: Config,
        *,
        assets: AssetManager | None = None,
        renderer: Callable[[Card, dict[str, bytes]], bytes] | None = None,
    ) -> None:
        workers = config.battlefield_render_workers
        self.assets = assets if assets is not None else AssetManager(config)
        self.render = (
            renderer
            if renderer is not None
            else PillowRenderer(
                config.battlefield_image_font_path, config.battlefield_display_timezone
            )
        )
        self._executor = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="battlefield-image"
        )
        self._workers = asyncio.Semaphore(workers)
        self._timeout = config.battlefield_render_timeout
        self._capacity = workers + config.battlefield_render_waiting
        self._next_warning: dict[str, float] = {}
        self._jobs: set[asyncio.Task[bytes]] = set()
        self._closed = False

    @property
    def pending(self) -> int:
        return len(self._jobs)

    def _warn(self, reason: str) -> None:
        now = asyncio.get_running_loop().time()
        if self._next_warning.get(reason, 0) <= now:
            self._next_warning[reason] = now + 30
            logger.warning(
                "[Battlefield] event=render_failed reason={} pending={}", reason, self.pending
            )

    async def image(self, card: Card) -> bytes | None:
        if self._closed:
            return None
        if self.pending >= self._capacity:
            self._warn("queue_full")
            return None
        start = asyncio.get_running_loop().time()
        task = asyncio.create_task(self._run(card, start + self._timeout * 0.8))
        self._jobs.add(task)
        task.add_done_callback(self._complete)
        try:
            async with asyncio.timeout(self._timeout):
                return await asyncio.shield(task)
        except TimeoutError:
            self._cancel(task)
            self._warn("timeout")
        except asyncio.CancelledError:
            self._cancel(task)
            current = asyncio.current_task()
            if not self._closed or (current is not None and current.cancelling()):
                raise
        except Exception as exc:
            self._warn("renderer")
            logger.debug("[Battlefield] render_error={}", type(exc).__name__)
        finally:
            logger.debug(
                "[Battlefield] event=render view={} ms={:.1f}",
                type(card.body).__name__,
                (asyncio.get_running_loop().time() - start) * 1000,
            )
        return None

    async def _run(self, card: Card, deadline: float) -> bytes:
        async with self._workers:
            images = await self.assets.resolve(
                card.media(),
                missing=card.missing_media(),
                equipment=card.equipment(),
                deadline=deadline,
                avatar=card.identity.avatar_url if card.identity else None,
            )
            future = asyncio.wrap_future(self._executor.submit(self.render, card, images))
            try:
                return await asyncio.shield(future)
            except asyncio.CancelledError:
                # ThreadPoolExecutor cannot interrupt native code. Keep its slot booked
                # until the Future actually completes, even if the chat already got text.
                await asyncio.gather(future, return_exceptions=True)
                raise

    @staticmethod
    def _cancel(task: asyncio.Task) -> None:
        if not task.done() and not task.cancelling():
            task.cancel()

    def _complete(self, task: asyncio.Task[bytes]) -> None:
        self._jobs.discard(task)
        if not task.cancelled():
            task.exception()

    async def aclose(self) -> None:
        self._closed = True
        tasks = tuple(self._jobs)
        for task in tasks:
            self._cancel(task)
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self._executor.shutdown(wait=False, cancel_futures=True)
            await self.assets.aclose()
