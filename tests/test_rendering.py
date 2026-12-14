import asyncio
import json
import os
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image

from nonebot_plugin_battlefield.bf1_aggregate import parse_aggregate
from nonebot_plugin_battlefield.bf1_details import ClassStats, DetailStats
from nonebot_plugin_battlefield.commands import InvalidQuery, parse_command
from nonebot_plugin_battlefield.config import Config
from nonebot_plugin_battlefield.formatting import format_details
from nonebot_plugin_battlefield.rendering.assets import (
    MAX_DOWNLOAD,
    RESOURCES,
    AssetManager,
    DiskCache,
    approved_url,
    asset_filename,
    decode_image,
)
from nonebot_plugin_battlefield.rendering.cards import Cards
from nonebot_plugin_battlefield.rendering.layout import Box, Fonts, Text
from nonebot_plugin_battlefield.rendering.models import (
    INFANTRY,
    PLOT_HEIGHT,
    class_list,
    player_card,
)
from nonebot_plugin_battlefield.rendering.pillow import PillowRenderer
from nonebot_plugin_battlefield.rendering.service import ImageService

FIXTURE = Path(__file__).with_name("fixtures") / "bf1" / "all.json"
TIME = datetime(2026, 12, 6, 0, 0, tzinfo=UTC)
HOST = "cdn.gametools.network"
IMAGE_URL = f"https://{HOST}/classes/bf1/white/Assault.png"
PUBLIC_TEST_IP = "1.1.1.1"


def png(size=(20, 20)) -> bytes:
    with Image.new("RGBA", size, "#ddc6aa") as image, BytesIO() as result:
        image.save(result, "PNG")
        return result.getvalue()


def aggregate():
    return parse_aggregate(json.loads(FIXTURE.read_bytes()), platform="pc", queried_at=TIME)


def text_labels(tree):
    if isinstance(tree, Text):
        yield from tree.lines
    if isinstance(tree, Box):
        for child in tree.children:
            yield from text_labels(child)


class CardTests(unittest.TestCase):
    def test_layout_options_and_text_compatibility(self):
        for command, expected in (
            ("武器 AuditPlayer", 10),
            ("vehicles #42", 10),
            ("weapons #42 --limit 10", 10),
            ("vehicles --limit 1", 1),
            ("载具 --text", 10),
            ("weapons --limit 5", 5),
        ):
            self.assertEqual(parse_command(command).limit, expected)
        self.assertEqual(parse_command("weapons --text").limit, 10)
        self.assertEqual(parse_command("weapons --limit 10 --text").limit, 10)
        self.assertEqual(
            parse_command('weapons AuditPlayer --text --name "SMLE MKIII"').equipment_name,
            "SMLE MKIII",
        )
        self.assertTrue(parse_command("战绩 #42 --text").text)
        self.assertTrue(parse_command('服务器 "Anime Server" --text --limit 10').text)
        self.assertTrue(parse_command("服务器详情 12345 --text --settings").text)
        for invalid in (
            "weapons --rows 5",
            "vehicles --cols 1",
            "weapons --limit 0",
            "vehicles --limit 11",
            "weapons --text --limit 11",
            "vehicles --rows 2 --text",
            "weapons --limit 5 --name SMLE",
            "weapons --cols 2 --cols 1",
            "stats --text --text",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(InvalidQuery):
                parse_command(invalid)

    def test_card_footer_and_partial_aggregate(self):
        snapshot = aggregate()
        card = player_card(replace(snapshot, vehicles=replace(snapshot.vehicles, data=None)))
        fonts = Fonts(RESOURCES / "NotoSansSC.ttf")
        tree = Cards(fonts, {}).compose(card)
        labels = tuple(text_labels(tree))
        self.assertIn("数据暂不可用", labels)
        self.assertEqual(
            tuple(text_labels(tree.children[1].children[-1])),
            ("数据来源 GameTools · 请求时间 2026-12-06 08:00:00",),
        )
        image = PillowRenderer()(card, {"banner": b"invalid", "avatar": png()})
        with Image.open(BytesIO(image)) as result:
            self.assertEqual(result.width, 700)
            result.verify()

    def test_equipment_matching_ranking_and_large_counts(self):
        snapshot = aggregate()
        weapons = snapshot.weapons.data
        rows = weapons.entries
        unusual = replace(rows[0], name="装备超长名称 Automatico" * 9, kills=2**63 - 1)
        duplicate = replace(weapons, entries=(rows[0], rows[0], *rows[1:]))
        self.assertIsNone(player_card(duplicate, name=rows[0].name))
        self.assertIsNone(player_card(weapons, name="no equipment"))
        self.assertTrue(player_card(weapons, name=rows[0].name).body.detail)
        self.assertEqual(len(player_card(weapons).body.entries), 10)
        card = player_card(replace(weapons, entries=(unusual, *rows[1:])), limit=10)
        self.assertEqual(card.body.entries[0], unusual)
        self.assertEqual(len(card.body.entries), 10)
        self.assertLessEqual(len(card.media()), 12)
        labels = tuple(text_labels(Cards(Fonts(RESOURCES / "NotoSansSC.ttf"), {}).compose(card)))
        result = " ".join(labels)
        self.assertIn("★ 92,233,720,368,547,758", result)

    def test_equipment_cards_share_single_column_and_six_weapon_metrics(self):
        snapshot = aggregate()
        fonts = Fonts(RESOURCES / "NotoSansSC.ttf")
        cards = Cards(fonts, {})
        weapons = player_card(snapshot.weapons.data, limit=10)
        listing = cards.compose(weapons).children[1].children[1]
        self.assertEqual(listing.axis, "column")
        self.assertEqual(len(listing.children), 10)
        self.assertEqual(listing.children[0].children[0].axis, "row")
        values = set(text_labels(listing.children[0]))
        self.assertTrue({"击杀", "KPM", "命中率", "爆头率", "每击杀命中", "使用时长"} <= values)
        self.assertIn("暂无装备图", values)
        self.assertIn("★ 5", values)
        career = cards.compose(player_card(snapshot)).children[1].children
        self.assertEqual(career[3].children[0], listing.children[0])
        self.assertEqual(len(career[3].children), 3)
        self.assertEqual(len(career[5].children), 3)
        self.assertTrue(all("摧毁载具" in set(text_labels(row)) for row in career[5].children))

    def test_named_weapon_keeps_numeric_zero_and_unknown_fields_distinct(self):
        detail = aggregate().weapons.data
        row = replace(
            detail.entries[0], name="很长的装备名称" * 11, kills=0, kpm=0, accuracy_percent=None
        )
        card = player_card(replace(detail, entries=(row,)), name=row.name)
        node = Cards(Fonts(RESOURCES / "NotoSansSC.ttf"), {}).compose(card)
        labels = tuple(text_labels(node))
        self.assertTrue({"武器详情", "0", "0.00", "★ 0", "—", "暂无装备图"} <= set(labels))
        self.assertIn(row.name, "".join(labels))

    def test_classes_extreme_zero_and_missing(self):
        rows = tuple(
            ClassStats(name, 0, i, 0, 0) for name, i in zip(INFANTRY, (0, 0, 0, 100), strict=True)
        )
        result = DetailStats("classes", "AuditPlayer", rows, "pc", TIME)
        chart = class_list(result)
        self.assertEqual(list(chart.heights.values()), [0, 0, 0, PLOT_HEIGHT])
        card = player_card(result)
        labels = tuple(text_labels(Cards(Fonts(RESOURCES / "NotoSansSC.ttf"), {}).compose(card)))
        self.assertIn("100.0%", labels)
        self.assertIn("0.0%", labels)
        self.assertFalse(any("为分母" in label for label in labels))
        for modified in (
            rows[:-1],
            (*rows, rows[0]),
            tuple(replace(row, seconds_played=0) for row in rows),
            tuple(replace(row, seconds_played=None) for row in rows),
        ):
            broken = class_list(replace(result, entries=modified))
            self.assertIsNone(broken.shares)
            self.assertEqual(broken.heights, {})

    def test_classes_image_shows_only_infantry_and_keeps_text_records(self):
        result = aggregate().classes.data
        result = replace(
            result,
            entries=(
                *result.entries,
                ClassStats("Pilot", 0, 999, 0, 0, image_url=IMAGE_URL),
            ),
        )
        card = player_card(result)
        infantry = replace(
            result, entries=tuple(row for row in result.entries if row.name in INFANTRY)
        )
        self.assertEqual(card, player_card(infantry))
        self.assertNotIn(IMAGE_URL, card.media())
        labels = set(text_labels(Cards(Fonts(RESOURCES / "NotoSansSC.ttf"), {}).compose(card)))
        self.assertTrue({"突击兵", "医护兵", "支援兵", "侦察兵"} <= labels)
        self.assertTrue({"其他兵种", "飞行员", "坦克兵", "骑兵"}.isdisjoint(labels))
        self.assertIn("飞行员", format_details(result, "pc", limit=12))


class AssetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.content = png()

    def manager(self, handler, resolver=None, **kwargs):
        config = Config(
            battlefield_remote_images=True,
            battlefield_image_cache_dir=self.directory / "cache",
            **kwargs,
        )
        assets = AssetManager(
            config,
            transport=httpx.MockTransport(handler),
            resolver=resolver or AsyncMock(return_value=PUBLIC_TEST_IP),
        )
        self.addAsyncCleanup(assets.aclose)
        return assets

    async def test_coalescing_disk_hit_corruption_and_shutdown(self):
        started, gate = asyncio.Event(), asyncio.Event()
        requests = []

        async def handler(request):
            self.assertEqual(request.url.host, PUBLIC_TEST_IP)
            self.assertEqual(request.headers["host"], HOST)
            self.assertEqual(request.extensions["sni_hostname"], HOST)
            requests.append(request)
            started.set()
            await gate.wait()
            return httpx.Response(200, content=self.content)

        assets = self.manager(handler)
        jobs = [asyncio.create_task(assets.resolve((IMAGE_URL,))) for _ in range(6)]
        await asyncio.wait_for(started.wait(), 3)
        jobs[0].cancel()
        gate.set()
        await asyncio.gather(*jobs, return_exceptions=True)
        self.assertEqual(len(requests), 1)
        path = assets.cache.directory / asset_filename(IMAGE_URL)
        self.assertEqual(path.read_bytes(), self.content)
        self.assertEqual((await assets.resolve((IMAGE_URL,)))[IMAGE_URL], self.content)
        self.assertEqual(len(requests), 1)
        path.write_bytes(b"corrupt")
        self.assertEqual((await assets.resolve((IMAGE_URL,)))[IMAGE_URL], self.content)
        self.assertEqual(len(requests), 2)
        await assets.aclose()
        self.assertTrue(assets.http.is_closed)

    async def test_refuses_redirects_bad_format_and_excessive_size(self):
        seen = []
        replies = {
            "redirect": httpx.Response(302, headers={"location": "https://example.test"}),
            "type": httpx.Response(200, content=b"<html>unknown</html>"),
            "size": httpx.Response(200, headers={"content-length": str(MAX_DOWNLOAD + 1)}),
            "pixels": httpx.Response(200, content=png((4100, 1))),
        }

        def handler(request):
            key = request.url.path.removeprefix("/")
            seen.append(key)
            return replies[key]

        assets = self.manager(handler)
        keys = tuple(f"https://{HOST}/{key}" for key in replies)
        self.assertEqual(await assets.resolve(keys), {})
        self.assertCountEqual(seen, replies.keys())
        self.assertEqual(await assets.resolve(keys), {})
        self.assertEqual(len(seen), len(keys))

    async def test_origin_rules_and_local_precedence(self):
        for url in (
            "http://cdn.gametools.network/a",
            "https://cdn.gametools.network.example.test/a",
            "https://cdn.gametools.network:444/a",
            "https://cdn.gametools.network@127.0.0.1/a",
            "https://127.0.0.1/a",
            "https://cdn.gametools.network/a#fragment",
        ):
            with self.subTest(url=url):
                self.assertIsNone(approved_url(url))
        self.assertIsNotNone(approved_url(IMAGE_URL))
        handler = AsyncMock()
        resolver = AsyncMock(return_value="192.0.2.1")
        assets = self.manager(handler, resolver, battlefield_image_assets_dir=self.directory)
        self.assertEqual(await assets.resolve((IMAGE_URL,)), {})
        handler.assert_not_called()
        (self.directory / asset_filename(IMAGE_URL)).write_bytes(self.content)
        self.assertEqual(await assets.resolve((IMAGE_URL,)), {IMAGE_URL: self.content})
        handler.assert_not_called()
        resolver.assert_awaited_once()

    def test_rc_defaults_and_overrides(self):
        config = Config()
        self.assertEqual(
            (config.battlefield_asset_timeout, config.battlefield_render_timeout), (5, 20)
        )
        config = Config(battlefield_asset_timeout=3, battlefield_render_timeout=12)
        self.assertEqual(
            (config.battlefield_asset_timeout, config.battlefield_render_timeout), (3, 12)
        )

    async def test_retry_once_and_coalesce(self):
        for first in (httpx.ConnectError("private"), httpx.ReadTimeout("private"), 503):
            calls = []

            def respond(req, calls=calls, first=first):
                calls.append(req)
                if len(calls) == 1:
                    if isinstance(first, int):
                        return httpx.Response(first)
                    raise first
                return httpx.Response(200, content=self.content)

            assets = self.manager(respond, battlefield_image_cache_mib=0)
            answers = await asyncio.gather(*(assets.resolve((IMAGE_URL,)) for _ in range(10)))
            self.assertTrue(all(a.get(IMAGE_URL) == self.content for a in answers))
            self.assertEqual(len(calls), 2)

    async def test_permanent_and_transient_cooldowns(self):
        for status in (401, 403, 404, 500, 502, 504):
            handler = AsyncMock(side_effect=lambda _, status=status: httpx.Response(status))
            assets = self.manager(handler)
            start = time.monotonic()
            for _ in range(2):
                self.assertEqual(await assets.resolve((IMAGE_URL,)), {})
            self.assertEqual(handler.await_count, 2 if status >= 500 else 1)
            self.assertAlmostEqual(
                assets._failed[IMAGE_URL] - start, 30 if status >= 500 else 600, delta=2
            )

    async def test_retry_after_blocks_only_same_host(self):
        for status in (429, 503):

            def respond(req, status=status):
                if req.headers["host"] == HOST:
                    return httpx.Response(status, headers={"Retry-After": "42"})
                return httpx.Response(200, content=self.content)

            handler = AsyncMock(side_effect=respond)
            assets = self.manager(
                handler, battlefield_asset_workers=1, battlefield_image_cache_mib=0
            )
            other = "https://eaassets-a.akamaihd.net/x.png"
            self.assertEqual(
                await assets.resolve((IMAGE_URL, IMAGE_URL + "2", other)), {other: self.content}
            )
            self.assertAlmostEqual(assets._limited[HOST] - time.monotonic(), 42, delta=2)
            self.assertEqual(handler.await_count, 2)

    def aged(self, assets, key, days):
        assets.cache.store(key, self.content)
        path = assets.cache.directory / asset_filename(key)
        stamp = time.time() - days * 86400
        os.utime(path, (stamp, stamp))
        return path

    async def test_legacy_timestamp_classification_and_atomic_refresh(self):
        new = png((10, 10))
        handler = AsyncMock(side_effect=lambda _: httpx.Response(200, content=new))
        assets = self.manager(handler)
        avatar = "https://eaavatarservice.akamaized.net/x"
        self.aged(assets, avatar, 8)
        self.aged(assets, IMAGE_URL, 89)
        result = await assets.resolve((IMAGE_URL, avatar))
        self.assertEqual(result, {IMAGE_URL: self.content, avatar: new})
        path = self.aged(assets, IMAGE_URL, 91)
        results = await asyncio.gather(*(assets.resolve((IMAGE_URL,)) for _ in range(5)))
        self.assertTrue(all(r[IMAGE_URL] == new for r in results))
        self.assertEqual(handler.await_count, 2)
        self.assertEqual(path.read_bytes(), new)

    async def test_expired_static_fallback_and_cutoff(self):
        handler = AsyncMock(side_effect=lambda _: httpx.Response(503))
        assets = self.manager(handler)
        path = self.aged(assets, IMAGE_URL, 91)
        stamp = path.stat().st_mtime
        for _ in range(2):
            self.assertEqual(await assets.resolve((IMAGE_URL,)), {IMAGE_URL: self.content})
        self.assertEqual(path.stat().st_mtime, stamp)
        self.assertEqual(handler.await_count, 2)
        self.aged(assets, IMAGE_URL, 121)
        self.assertEqual(await assets.resolve((IMAGE_URL,)), {})
        self.assertFalse(path.exists())
        avatar = "https://eaavatarservice.akamaized.net/avatar"
        self.aged(assets, avatar, 8)
        self.assertEqual(await assets.resolve((avatar,)), {})

    async def test_budget_partial_success_and_cancel(self):
        good = IMAGE_URL + "good"

        async def respond(req):
            if req.url.path.endswith("good"):
                return httpx.Response(200, content=self.content)
            await asyncio.Event().wait()

        assets = self.manager(respond, battlefield_render_timeout=0.7, battlefield_asset_workers=2)
        results = await asyncio.wait_for(assets.resolve((good, IMAGE_URL, IMAGE_URL + "2")), 1.5)
        self.assertEqual(results, {good: self.content})
        await assets.aclose()
        self.assertFalse(assets._pending or assets._waiters)

    def test_refresh_failure_preserves_old_file_and_file_limit(self):
        cache = DiskCache(self.directory, 100000)
        with patch("nonebot_plugin_battlefield.rendering.assets.MAX_FILES", 2):
            for key in ("a", "b", "c"):
                cache.store(key, self.content)
            self.assertEqual(len(list(self.directory.iterdir())), 2)
            with patch.object(Path, "replace", side_effect=OSError), self.assertRaises(OSError):
                cache.store("c", png((2, 2)))
            self.assertEqual(cache.read("c"), self.content)
            self.assertEqual(len(list(self.directory.iterdir())), 2)

    def test_disk_capacity_and_atomic_outputs(self):
        cache = DiskCache(self.directory / "bounded", len(self.content) * 2)
        for i in range(6):
            cache.store(str(i), self.content)
        paths = tuple(cache.directory.iterdir())
        self.assertEqual(len(paths), 2)
        self.assertTrue(all(path.suffix == ".img" for path in paths))
        self.assertEqual(cache.read("5"), self.content)
        self.assertIsNone(cache.read("0"))
        with self.assertRaises(ValueError):
            decode_image(png((2060, 2060)))


class RenderServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_and_cancellation_preserve_running_slot(self):
        means = Config(
            battlefield_render_timeout=0.15,
            battlefield_render_workers=1,
            battlefield_render_waiting=1,
        )
        entered, gate = Event(), Event()
        calls = []

        def render(*args):
            calls.append(args)
            entered.set()
            gate.wait(5)
            return b"rendered"

        service = ImageService(means, renderer=render)
        self.addAsyncCleanup(service.aclose)
        self.addCleanup(gate.set)
        card = player_card(aggregate())
        active = asyncio.create_task(service.image(card))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            queued = asyncio.create_task(service.image(card))
            await asyncio.sleep(0)
            self.assertEqual(service.pending, 2)
            self.assertIsNone(await service.image(card))
            queued.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await queued
            self.assertIsNone(await active)
            self.assertEqual(service.pending, 1)
            self.assertEqual(len(calls), 1)
            closing = asyncio.create_task(service.aclose())
            await asyncio.sleep(0)
            self.assertFalse(closing.done())
            self.assertIsNone(await service.image(card))
        finally:
            gate.set()
        await closing
        self.assertEqual(service.pending, 0)
        self.assertTrue(service.assets.http.is_closed)


class EquipmentMediaTests(unittest.IsolatedAsyncioTestCase):
    def test_multiple_hits_per_shot(self):
        from nonebot_plugin_battlefield.bf1_details import parse_details

        rows = [
            dict(weaponName="A", kills=3, shotsHit=6, shotsFired=4, accuracy=value)
            for value in (None, 150, 300)
        ]
        records = parse_details("weapons", {"weapons": rows}).entries
        self.assertEqual([r.accuracy_percent for r in records], [150, 150, None])
        self.assertEqual(records[0].hits_per_kill, 2)

    def test_display_time_and_index(self):
        from nonebot_plugin_battlefield.rendering.equipment import INDEX, equipment_image

        fonts = Fonts(RESOURCES / "NotoSansSC.ttf")
        self.assertEqual(Cards(fonts, {}, "UTC").timestamp(TIME), "2026-12-06 00:00:00")
        self.assertEqual(Cards(fonts, {}).timestamp(TIME), "2026-12-06 08:00:00")
        with self.assertRaises(ValueError):
            Config(battlefield_display_timezone="../bad")
        weapon = replace(aggregate().weapons.data.entries[0], image_url=None, source_id=None)
        url = equipment_image(replace(weapon, source_id=INDEX[0]["id"]))
        self.assertTrue(approved_url(url))
        self.assertIsNone(approved_url(url + "?bogus"))
        self.assertIsNone(approved_url(url.replace("weapons", "players")))
        for name in ("伯頓 LMR（壕溝）", "伯顿 LMR（瞄准镜）", "Burton LMR Optical"):
            self.assertEqual(equipment_image(replace(weapon, name=name)), url)
        self.assertIsNone(equipment_image(replace(weapon, name="Burton LMR Opt")))
        self.assertIsNone(
            equipment_image(replace(weapon, name="Burton LMR Optical", source_id="another"))
        )

    async def test_local_index_precedence_and_remote_failure(self):
        from nonebot_plugin_battlefield.rendering.equipment import (
            equipment_image,
            local_keys,
            read_index,
        )

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        folder = root / "equipment"
        folder.mkdir()
        item = replace(
            aggregate().weapons.data.entries[0],
            name="Burton LMR Trench",
            source_id=None,
            image_url=None,
        )
        url = equipment_image(item)
        key = local_keys(item)[0]
        index = folder / "index.json"
        index.write_text(json.dumps({key: "art.png"}))
        (folder / "art.png").write_bytes(png())
        requests = []

        def fail(request):
            requests.append(request)
            return httpx.Response(404)

        cfg = Config(
            battlefield_image_assets_dir=root,
            battlefield_remote_images=True,
            battlefield_image_cache_dir=root / "cache",
        )
        assets = AssetManager(
            cfg,
            transport=httpx.MockTransport(fail),
            resolver=AsyncMock(return_value=PUBLIC_TEST_IP),
        )
        self.addAsyncCleanup(assets.aclose)
        self.assertIn(key, await assets.resolve((url,), equipment=(item,)))
        self.assertFalse(requests)
        index.write_text(json.dumps({key: "../art.png"}))
        with self.assertRaises(ValueError):
            read_index(folder)
        for _ in range(2):
            self.assertEqual(await assets.resolve((url,), equipment=(item,)), {})
        self.assertEqual(len(requests), 1)
        self.assertNotIn("authorization", requests[0].headers)
        self.assertNotIn("x-api-key", requests[0].headers)

    async def test_known_local_only_images_without_index(self):
        from nonebot_plugin_battlefield.rendering.equipment import (
            equipment_image,
            local_filename,
            local_keys,
        )

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        folder = root / "equipment"
        folder.mkdir()
        weapon = replace(aggregate().weapons.data.entries[0], image_url=None, source_id=None)
        vehicle = replace(aggregate().vehicles.data.entries[0], image_url=None, source_id=None)
        assets = AssetManager(Config(battlefield_image_assets_dir=root))
        self.addAsyncCleanup(assets.aclose)
        for base, name, code, filename in (
            (weapon, "Gas Mask", "wSPMask", "gas-mask.png"),
            (
                weapon,
                "Howell 自動步槍（狙擊手）",
                "8DFC892E-00AE-47EC-A1D3-B866D40EE587",
                "howell-sniper.png",
            ),
            (vehicle, "SK45 岸防砲", "swCC", "sk45.png"),
        ):
            row = replace(base, name=name)
            self.assertIsNone(equipment_image(row))
            self.assertEqual(local_filename(row), filename)
            self.assertEqual(local_filename(replace(base, source_id=code)), filename)
            self.assertEqual(await assets.resolve((), equipment=(row,)), {})
            (folder / filename).write_bytes(png())
            self.assertIn(local_keys(row)[0], await assets.resolve((), equipment=(row,)))
        self.assertIsNone(local_filename(replace(weapon, name="SK45 岸防炮")))
        self.assertIsNone(local_filename(replace(weapon, name="Howell Automatic Factory")))
