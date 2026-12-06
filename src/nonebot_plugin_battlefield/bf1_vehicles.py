"""Project the audited PC GameTools model roster into disjoint vehicle categories."""

from dataclasses import replace
from urllib.parse import urlsplit

from .bf1_details import DetailStats, VehicleStats
from .bf1_values import quotient, stat_count
from .names import name_key

# GameTools model rows have no IDs. The asset filenames are unique within the
# audited vehicle roster and stable across the English and Traditional Chinese
# responses. Require the complete roster before reporting category totals.
MODEL_ROSTER = {
    "重型坦克": ("gera7v-bfc09237.png",),
    "巡航坦克": ("gbrmarkv-bf3b1d1a.png",),
    "轻型坦克": ("frarenaultft-17-aea9e5e7.png",),
    "装甲火炮车": ("gbrpiercearrowaalorry-6e6d8d9f.png",),
    "突击坦克": ("frastchamond-3123e0cd.png",),
    "突击装甲车": ("putilovgarford-20a4fd91.png",),
    "攻击机": (
        "gerhalberstadtclii-c1cb8257.png",
        "gbrbristolf2b-141b8daa.png",
        "fra_salmson_2-05f47b5c.png",
        "ahu_rumpler_ci-eb45a6be.png",
    ),
    "轰炸机": (
        "gergothagiv-54bfb0bf.png",
        "itacapronica5-31fc77c8.png",
        "gbr_airco_dh10-05e772e8.png",
        "ahu_hansa_brandenburg_gi-042fc3dc.png",
    ),
    "战斗机": (
        "fra_spad_x_xiii-8f60a194.png",
        "gbrsopwithcamel-39d664a3.png",
        "gerfokkerdr1-14f95745.png",
        "ger_albatros_diii-5ca9e1d3.png",
    ),
    "重型轰炸机": ("ilyamurometsheavybomber-74779164.png",),
    "飞艇": ("astratorresairship-e2148807.png",),
    "陆地载具": (
        "usadodgescoutcar-843c9c16.png",
        "ahu_mercedes_37_95-69b407d2.png",
        "ger_benz_mgcarrier-474daf7b.png",
        "usaharleydavidsson18j-27b0d7ef.png",
        "ger_nsu_1914-e1a63515.png",
        "gbrrollsroycearmoredcar-4c6ccdf0.png",
        "ger_romfell-79d5be52.png",
        "ger_ehrhardt_ev4-1e718572.png",
        "ita_fiat_terni-3d8076d6.png",
    ),
    "船只": (
        "itamas-51e28b0e.png",
        "gbr_y_lighter-468f2eaa.png",
    ),
    "驱逐舰": ("hmslancerdestroyer-65317e44.png",),
    "固定武器": (
        "gerfk96na-760d0461.png",
        "frafortressturret-9fb165ad.png",
        "gbrqf1-63882f78.png",
        "gbrvickers-ea4826ae.png",
        "ger_beckerm_stationary-c741a373.png",
        "gbrbl9-0a10176d.png",
        "dagocoastalartillerygun-b4b737b1.png",
    ),
    "机械巨兽": (
        "gerzeppelinl30-62618731.png",
        "rusarmoredtrain-564a4e48.png",
        "gbrhmsironduke-3b82016f.png",
        "frachar2c-b8f3c0e2.png",
    ),
    "战马": ("horse-c07830d0.png",),
}
MODEL_KEYS = frozenset(key for members in MODEL_ROSTER.values() for key in members)


def _total(values: list[int | None]) -> int | None:
    if any(value is None for value in values):
        return None
    return stat_count(sum(value for value in values if value is not None))


def summarize_vehicles(result: object) -> DetailStats | None:
    if (
        not isinstance(result, DetailStats)
        or result.kind != "vehicles"
        or result.platform != "pc"
        or result.skipped_rows
        or len(result.entries) != len(MODEL_KEYS)
    ):
        return None

    models = {}
    names, identifiers = set(), set()
    for row in result.entries:
        if not isinstance(row, VehicleStats) or not row.image_url:
            return None
        key = urlsplit(row.image_url).path.rsplit("/", 1)[-1].casefold()
        name = name_key(row.name)
        if key not in MODEL_KEYS or key in models or name in names:
            return None
        if row.source_id is not None:
            identifier = row.source_id.casefold()
            if identifier in identifiers:
                return None
            identifiers.add(identifier)
        models[key] = row
        names.add(name)

    categories = []
    for name, members in MODEL_ROSTER.items():
        rows = [models[key] for key in members]
        kills = _total([row.kills for row in rows])
        destroyed = _total([row.destroyed for row in rows])
        seconds = _total([row.seconds_played for row in rows])
        categories.append(
            VehicleStats(
                f"{name}（类别）",
                None,
                kills,
                destroyed,
                seconds,
                quotient(kills, seconds, 60),
                is_category=True,
            )
        )
    return replace(result, entries=tuple(categories))
