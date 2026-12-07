import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from nonebot_plugin_battlefield import names
from nonebot_plugin_battlefield.bf1_details import parse_details
from nonebot_plugin_battlefield.bf1_vehicles import MODEL_ROSTER, summarize_vehicles
from nonebot_plugin_battlefield.commands import InvalidQuery, parse_command
from nonebot_plugin_battlefield.formatting import format_details
from nonebot_plugin_battlefield.rendering.models import player_card
from scripts.prepare_bf1_catalog import build_catalog, reviewed_names


def vehicles():
    return [
        {
            "vehicleName": f"Model {index}",
            "type": category,
            "image": f"https://eaassets-a.akamaihd.net/example/{key}",
            "kills": index * 15,
            "destroyed": index,
            "timeIn": 600,
            "killsPerMinute": 99,
        }
        for category, members in MODEL_ROSTER.items()
        for index, key in enumerate(members, start=1)
    ]


class VehicleCategoryTests(unittest.TestCase):
    def test_summary_keeps_models_and_calculates_counts_rate_and_stars(self):
        rows = vehicles()
        for index, row in enumerate(rows):
            row["vehicleName"] += f" [{index}]"
        models = parse_details("vehicles", {"vehicles": rows, "id": 123}, platform="pc")
        result = summarize_vehicles(models)
        self.assertIsNotNone(result)
        self.assertEqual(len(models.entries), 44)
        self.assertEqual(len(result.entries), 17)
        self.assertEqual(result.persona_id, 123)
        attack_plane = next(row for row in result.entries if row.name == "攻击机（类别）")
        self.assertEqual((attack_plane.kills, attack_plane.destroyed), (150, 10))
        self.assertEqual((attack_plane.seconds_played, attack_plane.kpm), (2400, 3.75))
        attack_result = replace(result, entries=(attack_plane,))
        text = format_details(attack_result, "pc", limit=5)
        self.assertIn("★ 1", text)
        self.assertEqual(player_card(attack_result).body.entries, (attack_plane,))
        selected_model = models.entries[0]
        self.assertIn(
            selected_model.name,
            format_details(models, "pc", limit=5, equipment_name=selected_model.name),
        )

    def test_rejects_unverified_roster_and_does_not_treat_null_as_zero(self):
        rows = vehicles()
        for index, row in enumerate(rows):
            row["vehicleName"] += f" [{index}]"
        rows[0]["destroyed"] = None
        models = parse_details("vehicles", {"vehicles": rows}, platform="pc")
        self.assertIsNone(summarize_vehicles(models).entries[0].destroyed)
        for changed in (
            replace(models, entries=models.entries[1:]),
            replace(models, entries=(*models.entries[1:], models.entries[1])),
            replace(models, platform="ps4"),
            replace(models, skipped_rows=1),
        ):
            with self.subTest(platform=changed.platform, count=len(changed.entries)):
                self.assertIsNone(summarize_vehicles(changed))

    def test_commands_keep_model_lookup_and_support_text_and_count(self):
        self.assertFalse(parse_command('vehicles --name "Model A"').by_category)
        self.assertTrue(parse_command("vehicles --by-category --text").by_category)
        self.assertEqual(parse_command("vehicles --by-category --limit 2").limit, 2)
        for command in (
            "weapons --by-category",
            "vehicles --by-category --by-category",
            "vehicles --by-category --name Model",
            "vehicles --by-category --rows 2",
        ):
            with self.subTest(command=command), self.assertRaises(InvalidQuery):
                parse_command(command)


class CatalogCoverageTests(unittest.TestCase):
    def test_independent_snapshots_resolve_variants_without_pairing_shared_images(self):
        identity = {"id": 123, "userId": 456}

        def snapshot(rows):
            return identity | {
                "weapons": [
                    {"weaponName": name, "kills": kills, "image": "shared", "type": category}
                    for name, kills, category in rows
                ]
            }

        en = snapshot([("Model A", 0, "Gadget"), ("Model B", 0, "Gadget")])
        tw = snapshot([("測試乙", 0, "配備"), ("測試甲", 0, "配備")])
        second_en = snapshot([("Model A", 1, "Gadget"), ("Model B", 2, "Gadget")])
        second_tw = snapshot([("測試乙", 2, "配備"), ("測試甲", 1, "配備")])
        tested_conversion = {"測試甲": "测试甲", "測試乙": "测试乙", "配備": "配备", "範例": "范例"}
        path = "https://eaassets-a.akamaihd.net/battlelog/battlebinary/gamedata/Tunguska/1/2/"
        en_maps = {
            "servers": [
                {"currentMap": "Example", "url": path + "MP_Map_LandscapeLarge-1234.jpg"},
                {"currentMap": "Unmatched", "url": "https://example.invalid/map.jpg"},
            ]
        }
        tw_maps = {
            "servers": [{"currentMap": "範例", "url": path + "MP_Map_LandscapeLarge-1234.jpg"}]
        }
        with patch("scripts.prepare_bf1_catalog.convert", return_value=tested_conversion):
            catalog, coverage = build_catalog(
                [(en, tw), (second_en, second_tw)],
                [(en_maps, tw_maps)],
                (),
                "Fixture",
                None,
                "opencc",
            )
        self.assertEqual(coverage["equipment_types"]["weapons/Gadget"]["matched"], 2)
        self.assertEqual(coverage["groups"]["maps"]["unmatched"], {"Unmatched": "no_pair"})
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(names, "_NAMES", names._NAMES),
        ):
            source = Path(directory) / "catalog.json"
            source.write_text(json.dumps(catalog), encoding="utf-8")
            self.assertEqual(names.load_local_catalog(source), 4)
            self.assertEqual(names.display_name("weapons", "Model A"), "测试甲")
            self.assertTrue(names.matches_name("weapons", "Model A", "測試甲"))
            self.assertTrue(names.matches_name("weapons", "测试乙", "Model B"))
            self.assertFalse(names.matches_name("weapons", "Model A", "測試乙"))
            self.assertEqual(names.display_name("maps", "Example"), "范例")

    def test_reviewed_inventory_requires_unique_stable_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "catalog.tsv"
            header = "group\tid\ten\tzh_tw\n"
            source.write_text(header + "weapons\tmodel-a\tVariant A\t配備\n", encoding="utf-8")
            self.assertEqual(list(reviewed_names(source)), [("weapons", "Variant A", "配備")])
            with source.open("a", encoding="utf-8") as out:
                out.write("weapons\tmodel-a\tVariant B\t範例\n")
            with self.assertRaises(ValueError):
                list(reviewed_names(source))
