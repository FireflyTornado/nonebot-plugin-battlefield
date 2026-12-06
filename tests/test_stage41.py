import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx

from nonebot_plugin_battlefield import names
from nonebot_plugin_battlefield.bf1 import BF1Service
from nonebot_plugin_battlefield.bf1_aggregate import parse_aggregate
from nonebot_plugin_battlefield.bf1_details import equipment_matches, parse_details
from nonebot_plugin_battlefield.bindings import BindingService
from nonebot_plugin_battlefield.config import Config
from nonebot_plugin_battlefield.database import APPLICATION_ID, BindingDatabase
from nonebot_plugin_battlefield.formatting import format_details
from nonebot_plugin_battlefield.gametools import Failure, GameToolsClient, GameToolsError
from nonebot_plugin_battlefield.names import display_name
from nonebot_plugin_battlefield.rendering.assets import MAX_DOWNLOAD, RESOURCES, AssetManager
from nonebot_plugin_battlefield.rendering.models import player_card
from scripts.prepare_bf1_catalog import correlate

USER = ("OneBot V11", "123")
PERSONA = 9000000000041
ACCOUNT = 9000000000042
AVATAR = "https://eaavatarservice.akamaized.net/redacted/stage41-profile"
IDENTITY = {"id": PERSONA, "userId": ACCOUNT}
FIXTURE = Path(__file__).with_name("fixtures") / "stage41-equipment.json"


def version_one(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE bindings(adapter TEXT NOT NULL, user_id TEXT NOT NULL,"
            "eaid TEXT NOT NULL, PRIMARY KEY(adapter,user_id))"
        )
        conn.execute("INSERT INTO bindings VALUES (?,?,?)", (*USER, "OldPlayer"))
        conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        conn.execute("PRAGMA user_version = 1")


class IdentityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "bindings.sqlite3"
        self.database = BindingDatabase(self.path)
        self.bindings = BindingService(self.database)
        self.requests = []

    def make_service(self, respond, **options):
        def record(request):
            self.requests.append((request.url.path, dict(request.url.params)))
            return respond(request.url.path, request.url.params)

        config = Config(**options)
        service = BF1Service(
            GameToolsClient(config, transport=httpx.MockTransport(record)), self.bindings, config
        )
        self.addAsyncCleanup(service.aclose)
        return service

    async def test_backup_migration_anchor_and_rebind(self):
        version_one(self.path)
        await self.database.initialize()
        await self.database.initialize()
        (backup,) = self.path.parent.glob("*.v1-*.backup")
        with closing(sqlite3.connect(backup)) as snapshot:
            self.assertEqual(snapshot.execute("PRAGMA user_version").fetchone(), (1,))
            self.assertEqual(
                snapshot.execute("SELECT eaid FROM bindings").fetchone(), ("OldPlayer",)
            )
        self.assertEqual(await self.bindings.lookup(USER, "pc"), ("OldPlayer", None))

        def initial(_path, params):
            self.assertEqual(params["name"], "OldPlayer")
            return httpx.Response(200, json=IDENTITY | {"userName": "OldPlayer", "kills": 9})

        await self.make_service(initial).stats_for(USER)
        self.assertEqual(await self.bindings.lookup(USER, "pc"), ("OldPlayer", PERSONA))
        self.assertEqual(await self.bindings.lookup(USER, "ps4"), ("OldPlayer", None))

        def after_rename(_path, params):
            self.assertEqual(params["playerid"], str(PERSONA))
            return httpx.Response(200, json=IDENTITY | {"userName": "RenamedPlayer", "kills": 20})

        result = await self.make_service(after_rename).stats_for(USER)
        self.assertEqual(result.player_name, "RenamedPlayer")
        self.assertEqual(await self.bindings.get(USER), "OldPlayer")
        await self.bindings.bind(USER, "OtherPlayer")
        await self.bindings.remember(USER, "OldPlayer", "pc", PERSONA)
        self.assertEqual(await self.bindings.lookup(USER, "pc"), ("OtherPlayer", None))
        await self.bindings.remember(USER, "OtherPlayer", "pc", PERSONA)
        await self.bindings.unbind(USER)
        await self.bindings.bind(USER, "OtherPlayer")
        self.assertEqual(await self.bindings.lookup(USER, "pc"), ("OtherPlayer", None))

    async def test_backup_failure_preserves_v1(self):
        version_one(self.path)
        with patch.object(self.database, "_backup_v1", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                await self.database.initialize()
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (1,))
            self.assertEqual(
                conn.execute("SELECT name FROM sqlite_schema WHERE name='identities'").fetchall(),
                [],
            )

    async def test_exact_resolver_correlates_different_canonical_name_and_fills_avatar(self):
        def respond(path, params):
            if path == "/bf1/player/":
                self.assertEqual(params["skip_battlelog"], "true")
                return httpx.Response(
                    200, json=IDENTITY | {"userName": "CurrentPlayer", "avatar": AVATAR}
                )
            return httpx.Response(200, json=IDENTITY | {"userName": "OldPlayer", "weapons": []})

        service = self.make_service(respond)
        result = await service.query_for(None, "weapons", "CurrentPlayer")
        self.assertEqual(
            (result.persona_id, result.user_id, result.avatar_url), (PERSONA, ACCOUNT, AVATAR)
        )
        self.assertIn(AVATAR, player_card(result).media())
        self.assertIs(result, await service.query_for(None, "weapons", "CURRENTPLAYER"))
        self.assertIs(result, await service.query_for(None, "weapons", PERSONA))
        self.assertEqual([path for path, _ in self.requests], ["/bf1/weapons/", "/bf1/player/"])

    async def test_unknown_or_conflicting_identity_has_no_cache_or_binding(self):
        cases = [
            (
                "similar",
                {"userName": "PlayerTwo", **IDENTITY},
                {"userName": "PlayerToo", **IDENTITY},
            ),
            (
                "account",
                {"userName": "PlayerTwo", "id": PERSONA, "userId": 99},
                {"userName": "CurrentPlayer", **IDENTITY},
            ),
        ]
        await self.database.initialize()
        await self.bindings.bind(USER, "CurrentPlayer")
        for label, detail, identity in cases:
            with self.subTest(label=label):

                def respond(path, _params, identity=identity, detail=detail):
                    return httpx.Response(
                        200,
                        json=identity if path.endswith("/player/") else detail | {"vehicles": []},
                    )

                service = self.make_service(respond)
                with self.assertRaises(GameToolsError) as caught:
                    await service.query_for(USER, "vehicles")
                self.assertIs(caught.exception.reason, Failure.IDENTITY_MISMATCH)
                self.assertEqual(len(service._names), 0)
                self.assertEqual(await self.bindings.lookup(USER, "pc"), ("CurrentPlayer", None))

        def reject_numeric(_path, _params):
            return httpx.Response(200, json=IDENTITY | {"platform": "ps4", "kills": 0})

        with self.assertRaises(GameToolsError) as caught:
            await self.make_service(reject_numeric).stats_for(None, PERSONA)
        self.assertIs(caught.exception.reason, Failure.IDENTITY_MISMATCH)

    async def test_name_404_recovers_only_after_exact_player_lookup(self):
        def respond(path, params):
            if path == "/bf1/player/":
                self.assertEqual(params["name"], "CurrentPlayer")
                return httpx.Response(200, json=IDENTITY | {"userName": "CurrentPlayer"})
            if "name" in params:
                return httpx.Response(404)
            self.assertEqual(params["playerid"], str(PERSONA))
            return httpx.Response(200, json=IDENTITY | {"userName": "OldPlayer", "kills": 50})

        service = self.make_service(respond)
        stats = await service.get_stats("CurrentPlayer")
        self.assertEqual((stats.persona_id, stats.kills), (PERSONA, 50))
        self.assertIs(stats, await service.get_stats("CurrentPlayer"))
        self.assertEqual(
            [path for path, _ in self.requests], ["/bf1/stats/", "/bf1/player/", "/bf1/stats/"]
        )


class AuditedEquipmentTests(unittest.TestCase):
    def test_upstream_gap_is_preserved_in_models_and_card_ranking(self):
        sample = json.loads(FIXTURE.read_bytes())
        summary = parse_aggregate(sample["all"])
        weapons = parse_details("weapons", sample["weapons"])
        vehicles = parse_details("vehicles", sample["vehicles"])
        self.assertEqual(summary.weapons.data.entries, weapons.entries)
        self.assertEqual(summary.vehicles.data.entries, vehicles.entries)
        by_name = {row.name: row.kills for row in weapons.entries}
        self.assertFalse(any("burton" in name.casefold() for name in by_name))
        self.assertEqual(by_name["M1909 Benét–Mercié Telescopic"], 217)
        card = player_card(summary)
        self.assertEqual([row.kills for row in card.body.weapons.entries], [391, 385, 350])
        planes = [row.kills for row in vehicles.entries if row.category == "Attack plane"]
        self.assertEqual(sorted(planes, reverse=True), [729, 698, 452])
        self.assertEqual(sum(planes), 1879)
        body = player_card(vehicles).body
        self.assertEqual([row.kills for row in body.entries][:3], [990, 729, 698])

    def test_variants_are_ranked_as_reported_and_aliases_keep_ambiguity(self):
        sample = json.loads(FIXTURE.read_bytes())["weapons"]
        sample["weapons"] += [
            {
                "weaponName": "Burton LMR Trench",
                "type": "Lmg",
                "kills": 1342,
                "guid": "fixture-trench",
            },
            {
                "weaponName": "Burton LMR Optical",
                "type": "Lmg",
                "kills": 756,
                "guid": "fixture-optical",
            },
            {"weaponName": "Pickaxe", "type": "Field kit", "kills": 2},
        ]
        stats = parse_details("weapons", sample)
        self.assertEqual([row.kills for row in player_card(stats).body.entries[:2]], [1342, 756])
        for name in ("波頓 LMR（戰壕）", "波顿 LMR(战壕)", "burton lmr trench"):
            (entry,) = equipment_matches(stats.entries, name)
            self.assertEqual((entry.kills, entry.source_id), (1342, "fixture-trench"))
        self.assertEqual(display_name("weapons", "Pickaxe"), "鹤嘴锄")
        self.assertEqual(display_name("weapons", "Unlisted"), "Unlisted")
        for alias in ("鹤嘴锄", "鶴嘴鋤", "Pickaxe"):
            text = format_details(stats, "pc", limit=5, equipment_name=alias)
            self.assertIn("找到 2 条", text)
            self.assertIn("Field kit", text)

    def test_catalog_builder_does_not_pair_indistinguishable_variants_by_position(self):
        english = IDENTITY | {
            "weapons": [
                {"weaponName": "Variant A", "kills": 0, "image": "shared"},
                {"weaponName": "Variant B", "kills": 0, "image": "shared"},
                {"weaponName": "Variant C", "kills": 10, "image": "unique"},
            ]
        }
        traditional = IDENTITY | {
            "weapons": [
                {"weaponName": "範例丙", "kills": 10, "image": "unique"},
                {"weaponName": "範例乙", "kills": 0, "image": "shared"},
                {"weaponName": "範例甲", "kills": 0, "image": "shared"},
            ]
        }
        sections, ambiguous = correlate(english, traditional)
        self.assertEqual(sections, {"weapons": {"Variant C": "範例丙"}})
        self.assertEqual(ambiguous, {"weapons": 2})
        with self.assertRaises(ValueError):
            correlate(english, traditional | {"id": PERSONA + 1})

    def test_local_catalog_keeps_official_display_and_adds_search_aliases(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(names, "_NAMES", names._NAMES),
        ):
            path = Path(directory) / "catalog.json"
            entry = {"zh_cn": "试验名", "zh_tw": "試驗名", "source": "test"}
            data = {
                "version": 1,
                "sources": {"test": "Fixture"},
                "entries": {"weapons": {"Pickaxe": entry, "Other": entry}},
            }
            path.write_text(json.dumps(data), encoding="utf-8")
            names.load_local_catalog(path)
            self.assertEqual(names.display_name("weapons", "Pickaxe"), "鹤嘴锄")
            self.assertTrue(names.matches_name("weapons", "Pickaxe", "試驗名"))
            self.assertEqual(names.display_name("weapons", "Other"), "试验名")
            path.write_text(json.dumps(data | {"version": 2}), encoding="utf-8")
            with self.assertRaises(ValueError):
                names.load_local_catalog(path)
            self.assertEqual(names.display_name("weapons", "Other"), "试验名")


class AssetDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_poster_and_reason_codes_leave_fallback_available(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        poster = root / "classes-poster.png"
        poster.write_bytes((RESOURCES / "banner.png").read_bytes())
        origin = "https://cdn.gametools.network/"

        def respond(request):
            if request.url.path == "/slow.png":
                raise httpx.ReadTimeout("fixture", request=request)
            if request.url.path == "/large.png":
                return httpx.Response(200, headers={"content-length": str(MAX_DOWNLOAD + 1)})
            return httpx.Response(200, content=b"invalid")

        async def resolver(_host):
            return "1.1.1.1"

        config = Config(battlefield_image_assets_dir=root, battlefield_image_cache_mib=0)
        transport = httpx.MockTransport(respond)
        assets = AssetManager(config, transport=transport, resolver=resolver)
        self.addAsyncCleanup(assets.aclose)
        with patch("nonebot_plugin_battlefield.rendering.assets.logger") as logs:
            media = await assets.resolve(
                ("classes-poster", origin + "slow.png"), missing=("avatar",)
            )
            self.assertEqual(media["classes-poster"], poster.read_bytes())
            poster.unlink()
            await assets.resolve(("classes-poster",))
            assets.remote = True
            await assets.resolve(
                (
                    "https://unknown.invalid/pic.png",
                    origin + "slow.png",
                    origin + "large.png",
                    origin + "bad.png",
                )
            )
            reasons = {call.args[2] for call in logs.log.call_args_list}
        self.assertEqual(
            reasons,
            {
                "local_path",
                "origin_rejected",
                "timeout",
                "too_large",
                "decode_failed",
                "upstream_missing",
                "remote_disabled",
            },
        )
