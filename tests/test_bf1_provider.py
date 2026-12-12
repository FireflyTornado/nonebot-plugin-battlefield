import asyncio
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import httpx

from nonebot_plugin_battlefield.bf1 import MAX_IN_FLIGHT, BF1Service
from nonebot_plugin_battlefield.bf1_provider import PlayerIdentity, PlayerScope, PlayerSnapshot
from nonebot_plugin_battlefield.bf1_stats import parse_stats
from nonebot_plugin_battlefield.config import Config
from nonebot_plugin_battlefield.gametools import Failure, GameToolsClient, GameToolsError

PERSONA = 9000000000001
ACCOUNT = 9000000000002
USER = ("OneBot V11", "123")
NAME = "ExactPlayer"


def profile(**fields):
    return {"userName": NAME, "id": PERSONA, "userId": ACCOUNT, "kills": 7} | fields


class FixtureProvider:
    source = "fixture"
    rate_limited = False

    def __init__(self):
        self.fetch_player = AsyncMock(side_effect=self._snapshot)

    async def _snapshot(self, scope, player, kind, language):
        persona_id = player if isinstance(player, int) else PERSONA
        identity = PlayerIdentity(scope, persona_id, ACCOUNT + 1)
        stats = parse_stats(
            profile(id=persona_id, userId=identity.user_id, kills=8),
            platform=scope.platform,
        )
        return PlayerSnapshot(identity, stats)


class PlayerProviderTests(unittest.IsolatedAsyncioTestCase):
    def service(self, respond, **options):
        config = Config()
        client = GameToolsClient(config, transport=httpx.MockTransport(respond))
        service = BF1Service(
            client, config=config, bindings=options.pop("bindings", None), **options
        )
        self.addAsyncCleanup(service.aclose)
        return service

    async def test_exact_cold_query_reuses_snapshot_only_in_its_platform(self):
        calls = []

        def respond(request):
            params = request.url.params
            calls.append((request.url.path, dict(params)))
            pc = params["platform"] == "pc"
            return httpx.Response(
                200, json=profile(platform=params["platform"], userId=ACCOUNT + (not pc))
            )

        service = self.service(respond)
        pc = await service.aggregate_for(None, NAME)
        self.assertIs(pc.stats, await service.query_for(None, "stats", NAME, reuse_aggregate=True))
        self.assertIs(pc, await service.aggregate_for(None, f"#{PERSONA}"))
        self.assertEqual(
            calls,
            [
                (
                    "/bf1/all/",
                    {
                        "platform": "pc",
                        "lang": "zh-tw",
                        "format_values": "false",
                        "name": NAME,
                    },
                )
            ],
        )

        service.platform = "ps4"
        ps4 = await service.query_for(None, "stats", NAME, reuse_aggregate=True)
        self.assertEqual((ps4.persona_id, ps4.user_id, ps4.platform), (PERSONA, ACCOUNT + 1, "ps4"))
        self.assertEqual(calls[-1][0], "/bf1/stats/")
        self.assertEqual(calls[-1][1]["name"], NAME)
        service.platform = "pc"
        self.assertIs(pc.stats, await service.query_for(None, "stats", NAME, reuse_aggregate=True))
        self.assertEqual(len(calls), 2)

    async def test_source_switch_keeps_aliases_snapshots_and_v2_anchors_scoped(self):
        bindings = AsyncMock()
        bindings.lookup.return_value = (NAME, PERSONA + 1)

        def respond(request):
            self.assertEqual(request.url.params["name"], NAME)
            return httpx.Response(200, json=profile())

        service = self.service(respond, bindings=bindings)
        original = await service.get_stats(NAME)
        fixture = FixtureProvider()
        with patch.object(service, "_player_provider", fixture):
            alternate = await service.stats_for(USER)
            scope = PlayerScope("bf1", "pc", "fixture")
            fixture.fetch_player.assert_awaited_once_with(scope, NAME, "stats", "zh-tw")
            bindings.remember.assert_not_awaited()
            self.assertEqual((alternate.persona_id, alternate.kills), (PERSONA, 8))
            self.assertIs(alternate, await service.get_stats(PERSONA))
        self.assertIs(original, await service.get_stats(NAME))
        self.assertIs(original, await service.get_stats(PERSONA))

    async def test_provider_scope_mismatch_does_not_cache_or_remember(self):
        bindings = AsyncMock()
        bindings.lookup.return_value = (NAME, None)
        provider = FixtureProvider()
        provider.source = "gametools"

        async def wrong_scope(scope, player, kind, language):
            snapshot = await provider._snapshot(scope, player, kind, language)
            return replace(
                snapshot, identity=replace(snapshot.identity, scope=replace(scope, game="bfv"))
            )

        provider.fetch_player.side_effect = wrong_scope
        service = self.service(
            lambda _: self.fail("unexpected HTTP"), bindings=bindings, player_provider=provider
        )
        with self.assertRaises(GameToolsError) as caught:
            await service.stats_for(USER)
        self.assertIs(caught.exception.reason, Failure.IDENTITY_MISMATCH)
        self.assertFalse(service._names)
        self.assertFalse(service._cache)
        bindings.remember.assert_not_awaited()

    async def test_conflicting_concurrent_resolutions_do_not_replace_alias(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def respond(request):
            if request.url.path.endswith("/stats/"):
                started.set()
                await release.wait()
                return httpx.Response(200, json=profile(id=PERSONA + 1))
            return httpx.Response(200, json=profile(weapons=[]))

        service = self.service(respond)
        pending = asyncio.create_task(service.get_stats(NAME))
        await asyncio.wait_for(started.wait(), 2)
        accepted = await service.query_for(None, "weapons", NAME)
        release.set()
        with self.assertRaises(GameToolsError) as caught:
            await pending
        self.assertIs(caught.exception.reason, Failure.IDENTITY_MISMATCH)
        self.assertEqual(len(service._cache), 1)
        self.assertIs(accepted, await service.query_for(None, "weapons", NAME))

    async def test_alias_checks_account_against_explicit_persona_in_flight(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def respond(request):
            if request.url.path.endswith("/stats/"):
                return httpx.Response(200, json=profile())
            started.set()
            await release.wait()
            return httpx.Response(200, json=profile(userId=ACCOUNT + 1, weapons=[]))

        service = self.service(respond)
        await service.get_stats(NAME)
        direct = asyncio.create_task(service.query_for(None, "weapons", PERSONA))
        await asyncio.wait_for(started.wait(), 2)
        alias = asyncio.create_task(service.query_for(None, "weapons", NAME))
        await asyncio.sleep(0)
        release.set()
        self.assertEqual((await direct).user_id, ACCOUNT + 1)
        with self.assertRaises(GameToolsError) as caught:
            await alias
        self.assertIs(caught.exception.reason, Failure.IDENTITY_MISMATCH)
        with self.assertRaises(GameToolsError) as caught:
            await service.query_for(None, "weapons", NAME)
        self.assertIs(caught.exception.reason, Failure.IDENTITY_MISMATCH)

    async def test_resolver_and_stats_share_eight_slots_and_survive_waiter_cancellation(self):
        release = asyncio.Event()
        occupied = asyncio.Event()
        paths = []
        waiting = 0

        async def respond(request):
            nonlocal waiting
            path = request.url.path
            params = request.url.params
            paths.append(path)
            if "name" in params and path == "/bf1/weapons/":
                return httpx.Response(404)
            if path == "/bf1/player/" or path == "/bf1/stats/":
                waiting += 1
                if waiting == MAX_IN_FLIGHT:
                    occupied.set()
                await release.wait()
            if "playerid" in params:
                return httpx.Response(200, json=profile(id=int(params["playerid"]), weapons=[]))
            return httpx.Response(200, json=profile())

        service = self.service(respond)
        original = asyncio.create_task(service.query_for(None, "weapons", NAME))
        callers = [
            asyncio.create_task(service.get_stats(PERSONA + i)) for i in range(1, MAX_IN_FLIGHT)
        ]
        await asyncio.wait_for(occupied.wait(), 2)
        duplicate = asyncio.create_task(service.query_for(None, "weapons", NAME))
        await asyncio.sleep(0)
        try:
            with self.assertRaises(GameToolsError) as caught:
                await service.get_stats(PERSONA + MAX_IN_FLIGHT)
            self.assertIs(caught.exception.reason, Failure.BUSY)
            original.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await original
        finally:
            release.set()
        self.assertEqual((await duplicate).persona_id, PERSONA)
        await asyncio.gather(*callers)
        self.assertEqual(paths.count("/bf1/player/"), 1)
        self.assertEqual(paths.count("/bf1/weapons/"), 2)
