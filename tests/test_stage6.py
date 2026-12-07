import unittest

import httpx

from nonebot_plugin_battlefield.bf1 import BF1Service
from nonebot_plugin_battlefield.bf1_details import equipment_matches, parse_details
from nonebot_plugin_battlefield.config import Config
from nonebot_plugin_battlefield.formatting import format_details
from nonebot_plugin_battlefield.gametools import Failure, GameToolsClient, GameToolsError
from nonebot_plugin_battlefield.names import display_name
from nonebot_plugin_battlefield.rendering.models import class_list, equipment_image

ASSET = "https://eaassets-a.akamaihd.net/bf1/variant.png"
HOWELL = "https://eaassets-a.akamaihd.net/bf1/BSA_Howell-c3f2e18b.png"


class LocalizationTests(unittest.TestCase):
    def test_display_and_search_preserve_separate_rows_and_howell_assets(self):
        raw = [
            {"weaponName": "Howell 自動步槍（狙擊手）", "image": HOWELL, "kills": 23},
            {"weaponName": "Howell 自動步槍（原廠）", "image": HOWELL, "kills": 30},
            {"weaponName": "測試機槍", "kills": 1},
            {"weaponName": "测试机枪", "kills": 2},
        ]
        stats = parse_details("weapons", {"weapons": raw})
        sniper, factory, *_ = stats.entries
        self.assertEqual(len(stats.entries), len(raw))
        self.assertEqual(sniper.name, raw[0]["weaponName"])
        self.assertEqual(equipment_matches(stats.entries, "Howell Automatic Sniper"), (sniper,))
        self.assertEqual(equipment_matches(stats.entries, "Howell 自动步枪（原厂）"), (factory,))
        self.assertEqual(len(equipment_matches(stats.entries, "測試機槍")), 2)
        self.assertIsNone(equipment_image(sniper))
        self.assertEqual(equipment_image(factory), HOWELL)
        label = display_name("weapons", sniper.name)
        self.assertIn(label, format_details(stats, "pc", limit=5, equipment_name=sniper.name))

    def test_localized_class_rows_have_identical_chart_projection(self):
        def project(names):
            return class_list(
                parse_details(
                    "classes",
                    {
                        "classes": [
                            {"className": name, "secondsPlayed": index + 1}
                            for index, name in enumerate(names)
                        ]
                    },
                )
            )

        english = project(("Assault", "Medic", "Support", "Scout", "Pilot", "Tanker", "Cavalry"))
        localized = project(("突擊兵", "醫護兵", "支援兵", "偵察兵", "駕駛員", "坦克", "騎兵"))
        self.assertEqual(english, localized)


class LanguageLookupTests(unittest.IsolatedAsyncioTestCase):
    def service(self, tw, en, *, english_user=456):
        config = Config()
        calls = []

        def respond(request):
            lang = request.url.params["lang"]
            calls.append((request.url.path, lang, request.url.params["playerid"]))
            return httpx.Response(
                200,
                json={
                    "id": 123,
                    "userId": 456 if lang == "zh-tw" else english_user,
                    "userName": "AuditPlayer",
                    "platform": "pc",
                    "weapons": tw if lang == "zh-tw" else en,
                },
            )

        service = BF1Service(
            GameToolsClient(config, transport=httpx.MockTransport(respond)), None, config
        )
        self.addAsyncCleanup(service.aclose)
        return service, calls

    async def test_english_exact_lookup_reuses_only_verified_localized_stats(self):
        service, calls = self.service(
            [{"weaponName": "測試槍", "guid": "item-a", "kills": 17}],
            [{"weaponName": "Test Rifle", "guid": "item-a", "kills": 20}],
        )
        localized = await service.query_for(None, "weapons", 123)
        matched, name = await service.equipment_by_name(localized, "测试枪")
        self.assertEqual((matched, name), (localized, "测试枪"))
        self.assertEqual(len(calls), 1)
        matched, name = await service.equipment_by_name(localized, "Test Rifle")
        self.assertEqual(name, "測試槍")
        self.assertEqual(matched.entries[0].kills, 17)
        self.assertEqual(calls, [("/bf1/weapons/", lang, "123") for lang in ("zh-tw", "en-us")])

    async def test_shared_art_keeps_independent_english_result(self):
        service, _ = self.service(
            [
                {"weaponName": "甲型", "image": ASSET, "kills": 17},
                {"weaponName": "乙型", "guid": "b", "image": ASSET, "kills": 101},
            ],
            [
                {"weaponName": "Model A", "image": ASSET, "kills": 19},
                {"weaponName": "Model B", "guid": "b", "image": ASSET, "kills": 103},
            ],
        )
        localized = await service.query_for(None, "weapons", 123)
        matched, name = await service.equipment_by_name(localized, "Model A")
        self.assertEqual(name, "Model A")
        self.assertEqual(equipment_matches(matched.entries, name)[0].kills, 19)
        self.assertEqual(len(matched.entries), 2)

    async def test_different_user_id_cannot_supply_a_name(self):
        service, _ = self.service(
            [{"weaponName": "測試槍", "kills": 17}],
            [{"weaponName": "Test Rifle", "kills": 20}],
            english_user=789,
        )
        localized = await service.query_for(None, "weapons", 123)
        with self.assertRaises(GameToolsError) as error:
            await service.equipment_by_name(localized, "Test Rifle")
        self.assertIs(error.exception.reason, Failure.IDENTITY_MISMATCH)
