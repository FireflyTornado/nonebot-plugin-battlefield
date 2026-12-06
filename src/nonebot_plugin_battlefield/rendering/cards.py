"""Compose the approved BF1 card layouts from selected presentation data."""

import math
from dataclasses import replace
from datetime import datetime

from PIL import Image, ImageDraw, ImageOps

from ..bf1_details import ClassStats, WeaponStats
from ..server_formatting import (
    MAX_VISIBLE_ROTATION,
    MAX_VISIBLE_SETTINGS,
    REGION_NAMES,
    SETTING_NAMES,
)
from .layout import THEME, Box, Fonts, Node, Picture, Text, column_widths
from .models import (
    INFANTRY,
    OTHER_CLASSES,
    PLOT_HEIGHT,
    Card,
    Career,
    ClassList,
    EquipmentList,
    Identity,
    ModeList,
    SearchCard,
    ServerCard,
    equipment_image,
    map_key,
)

CLASS_NAMES = {
    "Assault": "突击兵",
    "Medic": "医护兵",
    "Support": "支援兵",
    "Scout": "侦察兵",
    "Pilot": "飞行员",
    "Tanker": "坦克兵",
    "Cavalry": "骑兵",
}
MODE_NAMES = {
    "Operations": "行动",
    "Shock operations": "突击行动",
    "Conquest": "征服",
    "War pigeons": "战争信鸽",
    "Domination": "抢攻",
    "Team deathmatch": "团队死斗",
    "Rush": "突袭",
    "Frontlines": "前线",
}
WEAPON_NAMES = {
    "Automatico M1918 Trench": "M1918 自动冲锋枪（壕沟战）",
    "Model 10-A Hunter": "Model 10-A（猎人）",
    "M1909 Benét–Mercié Telescopic": "M1909 贝内特·梅西耶机枪（望远瞄具）",
    "M1917 MG Telescopic": "M1917 机枪（望远瞄具）",
    "AT Rocket Gun": "反坦克火箭炮",
}
VEHICLE_NAMES = {
    "St chamond": "圣沙蒙",
    "Mark v landship": "马克 V 陆行舰",
    "Horse": "马匹",
    "Fk 96 field gun": "FK 96 野战炮",
    "Airship l30": "L30 飞艇",
}
CATEGORIES = {
    "Smg": "冲锋枪",
    "Shotgun": "霰弹枪",
    "Lmg": "轻机枪",
    "Gadget": "配备",
    "Rifle": "步枪",
    "Self-loading rifle": "自动装填步枪",
    "Sidearm": "副武器",
    "Melee": "近战",
    "Grenade": "手榴弹",
    "Field kit": "精英兵装备",
    "Tanker/pilot": "坦克兵／飞行员装备",
    "Standard issue rifles": "制式步枪",
    "Assault tank": "突击坦克",
    "Landship": "陆行舰",
    "Horse": "马匹",
    "Stationary weapon": "固定武器",
    "Airship": "飞艇",
}
WEAPON_LABELS = WEAPON_NAMES | {
    "Howell Automatic Factory": "Howell 自动步枪（原厂）",
    "Howell Automatic Sniper": "Howell 自动步枪（狙击手）",
    "Mortar — HE": "迫击炮（高爆）",
    "Mortar — AIR": "迫击炮（空爆）",
    "Dynamite": "炸药",
    "Mondragón Storm": "Mondragón（冲锋）",
}
VEHICLE_LABELS = VEHICLE_NAMES | {
    "Artillery truck": "火炮装甲车",
    "Armored train": "装甲列车",
    "Bristol f2.b attack plane": "布里斯托 F.2B 攻击机",
    "Fortress gun": "要塞炮",
    "A7v heavy tank": "A7V 重型坦克",
}


def value(number, *, places=0, suffix=""):
    if number is None:
        return None
    return f"{number:,.{places}f}{suffix}" if places else f"{number:,}{suffix}"


def runtime(seconds):
    if seconds is None:
        return None
    if seconds < 60:
        return f"{seconds} 秒"
    hours, minutes = divmod(seconds // 60, 60)
    return f"{hours:,} 时 {minutes:02} 分" if hours else f"{minutes} 分"


class Cards:
    def __init__(self, fonts: Fonts, images: dict[str, Image.Image]) -> None:
        self.fonts = fonts
        self.images = images
        self.theme = THEME
        self.inner = THEME.width - 2 * THEME.gutter

    def fitted(self, text, width, size, *, bold=True, color=None, align="left"):
        size_limit = self.fonts.get(size, bold).getlength(text)
        actual_size = max(1, min(size, math.floor(size * (width - 5) / max(size_limit, 1))))
        return replace(
            self.text(text, width, actual_size, bold=bold, color=color, align=align),
            line_height=round(size * 1.34),
        )

    def identity(self, identity: Identity) -> Box:
        subtitle = "   ·   ".join(
            part
            for part in (
                f"等级 {identity.rank}" if identity.rank is not None else None,
                identity.platform.upper() if identity.platform else None,
                f"总游玩 {runtime(identity.seconds_played)}"
                if identity.seconds_played is not None
                else None,
            )
            if part is not None
        )
        width = self.inner - 98
        avatar = identity.avatar_url if identity.avatar_url in self.images else "avatar"
        return Box(
            self.inner,
            (
                self.image(avatar, 80, 80, radius=15),
                Box(
                    width,
                    (
                        self.text(
                            identity.player_name or "玩家名称缺失", width, 47, bold=True, lines=2
                        ),
                        self.text(subtitle, width, 25, color=self.theme.gold, lines=2),
                    ),
                    gap=2,
                ),
            ),
            axis="row",
            gap=18,
        )

    def build_card(
        self, title: str, header: Node, blocks: tuple[Node, ...], stamp: datetime | None
    ) -> Box:
        footer = ()
        if stamp is not None:
            label = f"请求时间 {stamp.isoformat(sep=' ', timespec='seconds')}"
            footer = (
                Box(
                    self.inner,
                    (
                        self.line(self.inner),
                        self.text(label, self.inner, 20, color=self.theme.gold),
                    ),
                    gap=5,
                ),
            )
        body = Box(
            self.theme.width,
            (*blocks, *footer),
            padding=(12, self.theme.gutter, 30, self.theme.gutter),
            gap=21,
        )
        return Box(
            self.theme.width,
            (self.hero(title, header, compact=True), body),
            color=self.theme.background,
        )

    def compose(self, card: Card) -> Box:
        body = card.body
        if isinstance(body, SearchCard):
            return self.server_search(body)
        if isinstance(body, ServerCard):
            return self.server_detail(body)
        if card.identity is None:
            raise ValueError("player card requires identity")
        if isinstance(body, Career):
            title, blocks = "综合战绩", (self.career_columns(body),)
        elif isinstance(body, EquipmentList):
            item = "武器" if body.kind == "weapons" else "载具"
            title = f"单件{item}" if body.detail else f"{item}战绩"
            blocks = self.equipment_grid(body)
        elif isinstance(body, ClassList):
            title, blocks = "兵种战绩", (self.class_chart(body), self.other_classes(body.entries))
        else:
            title, blocks = "游戏模式战绩", (self.modes(body),)
        return self.build_card(
            title, self.identity(card.identity), blocks, card.identity.queried_at
        )

    def text(
        self,
        value: str,
        w: int,
        size: int,
        *,
        color: str | None = None,
        bold: bool = False,
        lines: int = 1,
        align: str = "left",
    ) -> Text:
        return Text(
            w,
            self.fonts.lines(value, w, size, bold, lines),
            size,
            round(size * 1.34),
            color or self.theme.text,
            bold,
            align,
        )

    def line(self, width: int) -> Box:
        return Box(width, color=self.theme.border, min_height=1)

    def image(
        self, name: str | None, w: int, h: int, *, radius: int = 12, contain: bool = False
    ) -> Node:
        if name in self.images:
            return Picture(w, h, name, radius, "contain" if contain else "cover")
        text = self.text("暂无图", w, 17, color=self.theme.muted, align="center")
        top = (h - text.height) // 2
        return Box(
            w,
            (text,),
            padding=(top, 0, h - text.height - top, 0),
            color=self.theme.inset,
            radius=radius,
        )

    def hero(self, title: str, content: Node, compact: bool = False) -> Box:
        kicker = self.text(self.theme.game, self.inner, 22, color=self.theme.gold, bold=True)
        heading = self.text(title, self.inner, 42 if compact else 46, bold=True)
        titles = Box(self.inner, (kicker, heading), gap=5)
        return Box(
            self.theme.width,
            (titles, content),
            gap=22 if compact else 30,
            padding=(30, self.theme.gutter, 28, self.theme.gutter),
            color=self.theme.background,
            texture=self.theme.banner if self.theme.banner in self.images else None,
        )

    def caption(self, title, width):
        return Box(width, (self.text(title, width, 30, bold=True), self.line(width)), gap=7)

    def notice(self, text, width):
        return Box(
            width,
            (self.text(text, width - 36, 24, color=self.theme.muted, lines=2),),
            padding=(25, 18, 25, 18),
            color=self.theme.surface,
            radius=16,
        )

    def metrics(self, items, width, columns=2, *, large=False):
        items = [(label, reading) for label, reading in items if reading is not None]
        if not items:
            return Box(width)
        gap = 12
        widths = column_widths(width, columns, gap)
        lines = []
        for start in range(0, len(items), columns):
            cells = []
            for w, (label, reading) in zip(widths, items[start : start + columns], strict=False):
                cells.append(
                    Box(
                        w,
                        (
                            self.text(label, w, 22 if large else 19, color=self.theme.gold),
                            self.fitted(reading, w, 44 if large else 29),
                        ),
                        gap=1,
                    )
                )
            lines.append(Box(width, tuple(cells), axis="row", gap=gap, align_start=True))
        return Box(width, tuple(lines), gap=8)

    def career(self, stats, width):
        inner = width - 34
        groups = (
            self.metrics(
                (("击杀", value(stats.kills)), ("死亡", value(stats.deaths))), inner, large=True
            ),
            self.metrics(
                (
                    ("K/D", value(stats.kd, places=2)),
                    ("KPM", value(stats.kpm, places=2)),
                    ("SPM", value(stats.spm, places=2)),
                    ("胜率", value(stats.win_percent, places=2, suffix="%")),
                    ("命中率", value(stats.accuracy_percent, places=2, suffix="%")),
                    ("爆头率", value(stats.headshot_percent, places=2, suffix="%")),
                    ("最佳兵种", CLASS_NAMES.get(stats.best_class, stats.best_class)),
                    ("技巧值", value(stats.skill, places=2)),
                ),
                inner,
            ),
            self.metrics(
                (
                    ("最高连杀", value(stats.highest_kill_streak)),
                    ("最远爆头", value(stats.longest_headshot_m, places=2, suffix=" m")),
                    ("夺取狗牌", value(stats.dogtags_taken)),
                    ("救援", value(stats.revives)),
                    ("维修", value(stats.repairs)),
                ),
                inner,
            ),
        )
        shown = [group for group in groups if group.children]
        panel = []
        for group in shown:
            if panel:
                panel.append(self.line(inner))
            panel.append(group)
        content = Box(
            width,
            tuple(panel),
            padding=(15, 17, 19, 17),
            gap=14,
            color=self.theme.surface,
            radius=16,
        )
        return Box(width, (self.caption("基础战绩", width), content), gap=12)

    def equipment_art(self, entry, width, height):
        key = equipment_image(entry)
        if key in self.images:
            return Picture(width, height, key, 0, "contain")
        message = self.text("暂无同款图片", width, 19, color=self.theme.muted, align="center")
        return Box(
            width, (message,), padding=((height - message.height) // 2, 0, 0, 0), min_height=height
        )

    def equipment_metrics(self, entry, brief=False, details=False):
        items = [("KPM", value(entry.kpm, places=2))]
        if isinstance(entry, WeaponStats):
            items.append(("命中率", value(entry.accuracy_percent, places=2, suffix="%")))
            if not brief:
                items.extend(
                    (
                        ("爆头率", value(entry.headshot_percent, places=2, suffix="%")),
                        ("每击杀命中", value(entry.hits_per_kill, places=2)),
                    )
                )
            if details:
                items.extend(
                    (
                        ("击发", value(entry.shots_fired)),
                        ("命中", value(entry.shots_hit)),
                        ("爆头击杀", value(entry.headshot_kills)),
                    )
                )
        else:
            items.append(("摧毁载具", value(entry.destroyed)))
        items.append(("使用时长", runtime(entry.seconds_played)))
        return items

    def equipment_tile(self, entry, kind, width, *, brief=False, detail=False):
        inner = width - 30
        labels = WEAPON_LABELS if kind == "weapons" else VEHICLE_LABELS
        display = labels.get(entry.name, entry.name)
        artwork_width = min(inner, 600 if detail else (445 if width > 400 else inner))
        artwork_height = 252 if detail else (93 if brief else 116)
        artwork = self.equipment_art(entry, artwork_width, artwork_height)
        art_panel = Box(
            inner,
            (artwork,),
            padding=(3, 0, 3, (inner - artwork_width) // 2),
            color=self.theme.inset,
            radius=10,
        )
        font_size = 36 if detail else (25 if brief else 27)
        name = self.text(display, inner, font_size, bold=True, lines=2)
        title = Box(
            inner,
            (name,),
            min_height=name.line_height * 2 if not brief and not detail else name.height,
        )
        top = [title]
        if detail:
            caption = "  ·  ".join(
                dict.fromkeys(
                    part
                    for part in (entry.name, CATEGORIES.get(entry.category, entry.category))
                    if part and part != display
                )
            )
            if caption:
                top.append(self.text(caption, inner, 22, color=self.theme.muted, lines=2))
            if entry.kills is not None:
                top.append(self.text("★ 每 100 击杀计 1 星", inner, 20, color=self.theme.gold))
        if entry.kills is not None:
            kills = f"击杀 {entry.kills:,}"
            stars = f"★ {entry.kills // 100:,}"
            if max(len(kills), len(stars)) > 14:
                top.extend(
                    (
                        self.fitted(kills, inner, 28),
                        self.fitted(stars, inner, 24, color=self.theme.gold),
                    )
                )
            else:
                kill_width = (inner - 12) * 53 // 100
                stars_width = inner - kill_width - 12
                top.append(
                    Box(
                        inner,
                        (
                            self.fitted(kills, kill_width, 30),
                            self.fitted(
                                stars, stars_width, 28, color=self.theme.gold, align="right"
                            ),
                        ),
                        axis="row",
                        gap=12,
                    )
                )
        metrics = self.metrics(
            self.equipment_metrics(entry, brief, detail),
            inner,
            columns=3 if width > 400 or brief else 2,
        )
        return Box(
            width,
            (art_panel, *top, self.line(inner), metrics),
            padding=(12, 15, 15, 15),
            gap=6,
            color=self.theme.surface,
            radius=14,
        )

    def summary_column(self, listing, kind, width):
        item = "武器" if kind == "weapons" else "载具"
        estimate = (
            " · ★估算" if listing and any(row.kills is not None for row in listing.entries) else ""
        )
        children = [self.caption(f"{item}击杀前三{estimate}", width)]
        if listing is None:
            children.append(self.notice("数据暂不可用", width))
        elif not listing.entries:
            children.append(self.notice("暂无使用记录", width))
        else:
            children.extend(
                self.equipment_tile(row, kind, width, brief=True) for row in listing.entries
            )
            if listing.partial:
                children.append(self.notice("部分条目暂不可用", width))
        return Box(width, tuple(children), gap=12)

    def career_columns(self, body: Career) -> Box:
        gap = 18
        career_width = 326
        left, right = column_widths(self.inner - career_width - gap, 2, gap)
        return Box(
            self.inner,
            (
                self.career(body.stats, career_width),
                self.summary_column(body.weapons, "weapons", left),
                self.summary_column(body.vehicles, "vehicles", right),
            ),
            axis="row",
            gap=gap,
            align_start=True,
        )

    def equipment_grid(self, body: EquipmentList) -> tuple[Node, ...]:
        if body.detail:
            return (self.equipment_tile(body.entries[0], body.kind, self.inner, detail=True),)
        if not body.entries:
            return (self.notice("暂无使用记录", self.inner),)
        gap, cols = 15, body.grid.cols
        sizes = column_widths(self.inner, cols, gap)
        tiles = tuple(
            self.equipment_tile(entry, body.kind, sizes[index % cols])
            for index, entry in enumerate(body.entries)
        )
        rows = []
        for start in range(0, len(tiles), cols):
            group = tiles[start : start + cols]
            height = max(tile.height for tile in group)
            rows.append(
                Box(
                    self.inner,
                    tuple(replace(tile, min_height=height) for tile in group),
                    axis="row",
                    gap=gap,
                    align_start=True,
                )
            )
        hint = " · 部分条目暂不可用" if body.partial else ""
        estimate = (
            "   ·   ★ 每 100 击杀计 1 星"
            if any(row.kills is not None for row in body.entries)
            else ""
        )
        return (
            self.caption(f"击杀排行   /   {len(tiles)} 项{estimate}{hint}", self.inner),
            Box(self.inner, tuple(rows), gap=gap),
        )

    def class_label(self, name: str, entry: ClassStats | None, width: int, size: int = 27) -> Node:
        label = CLASS_NAMES[name]
        if entry is not None and entry.image_url in self.images:
            return Box(
                width,
                (
                    Picture(24, 24, entry.image_url, fit="contain"),
                    self.text(label, width - 33, size, bold=True),
                ),
                axis="row",
                gap=9,
            )
        return self.text(label, width, size, bold=True, align="center")

    def class_chart(self, body: ClassList) -> Box:
        widths = column_widths(self.inner, 4, 0)
        by_name = {entry.name: entry for entry in body.entries}
        summaries = []
        columns = []
        for name, width in zip(INFANTRY, widths, strict=True):
            entry = by_name.get(name)
            label = Box(
                width, (self.class_label(name, entry, 120),), padding=(0, 0, 0, (width - 120) // 2)
            )
            if entry is None:
                metrics = (
                    self.text("暂无数据", width, 20, color=self.theme.muted, align="center"),
                )
            else:
                readings = "   ".join(
                    f"{key} {reading}"
                    for key, reading in (
                        ("击杀", value(entry.kills)),
                        ("KPM", value(entry.kpm, places=2)),
                    )
                    if reading is not None
                )
                metrics = (
                    self.fitted(
                        runtime(entry.seconds_played) or "—",
                        width,
                        25,
                        color=self.theme.gold,
                        align="center",
                    ),
                    self.fitted(readings, width - 8, 20, color=self.theme.muted, align="center"),
                )
            summaries.append(Box(width, (label, *metrics), gap=1))
            if body.shares is not None:
                columns.append(
                    self.vertical_bar(name, body.shares[name], body.heights[name], width)
                )
        row = Box(self.inner, tuple(summaries), axis="row", align_start=True)
        blocks = (
            self.text("占比暂不可用", self.inner, 24, color=self.theme.gold, align="center"),
            row,
        )
        if columns:
            plot = Box(self.inner, tuple(columns), axis="row", align_start=True)
            baseline = Box(self.inner, min_height=2, color=self.theme.gold)
            blocks = (Box(self.inner, (plot, baseline)), row)
        chart = Box(self.inner, blocks, padding=(0, 0, 10, 0), gap=7)
        height = self.prepare_poster(chart.height)
        return Box(
            self.inner, (chart,), padding=(height - chart.height, 0, 0, 0), texture="class-chart"
        )

    def prepare_poster(self, chart_height: int) -> int:
        art = self.images.get("classes-poster")
        height = round(self.inner * art.height / art.width) if art is not None else 637
        if not chart_height <= height <= 850:
            height = 637
        if art is not None:
            poster = ImageOps.fit(art, (self.inner, height), Image.Resampling.LANCZOS)
        else:
            poster = Image.new("RGBA", (self.inner, height), self.theme.surface)
            band = Image.new("RGBA", (1, height))
            band.putdata(
                [
                    (54 + y * 42 // height, 41 + y * 21 // height, 30 + y * 8 // height, 255)
                    for y in range(height)
                ]
            )
            poster.alpha_composite(band.resize(poster.size))
        shade_height = 176
        shade = Image.new("RGBA", (self.inner, shade_height), self.theme.surface)
        gradient = Image.new("L", (1, shade_height))
        gradient.putdata(
            [round(218 * (index / (shade_height - 1)) ** 0.9) for index in range(shade_height)]
        )
        shade.putalpha(gradient.resize(shade.size))
        poster.alpha_composite(shade, (0, height - shade_height))
        self.images["class-chart"] = poster
        return height

    def vertical_bar(self, name: str, share: float, height: int, width: int) -> Box:
        bar_width = round(width * 0.54)
        label = self.fitted(f"{share:.1f}%", bar_width - 12, 38, align="center")
        badge = Box(
            bar_width, (label,), padding=(0, 6, 0, 6), color=self.theme.background, radius=8
        )
        children = (badge,)
        if height > 0:
            bar = Image.new("RGBA", (bar_width, height), "#e1b58380")
            draw = ImageDraw.Draw(bar)
            draw.rectangle((0, 0, bar_width - 1, height - 1), outline="#e1b583b0", width=2)
            draw.line((0, 0, bar_width - 1, 0), fill="#f1cd9f", width=min(3, height))
            source = f"bar:{name}"
            self.images[source] = bar
            children += (Picture(bar_width, height, source),)
        return Box(width, children, padding=(PLOT_HEIGHT - height, 0, 0, (width - bar_width) // 2))

    def other_classes(self, entries: tuple[ClassStats, ...]) -> Box:
        by_name = {entry.name: entry for entry in entries}
        widths = column_widths(self.inner, 3, 14)
        tiles = []
        for name, width in zip(OTHER_CLASSES, widths, strict=True):
            entry = by_name.get(name)
            inner = width - 28
            stats = (
                self.metrics(
                    (
                        ("游玩时长", runtime(entry.seconds_played)),
                        ("击杀", value(entry.kills)),
                        ("KPM", value(entry.kpm, places=2)),
                    ),
                    inner,
                    columns=3,
                )
                if entry
                else self.text("暂无数据", inner, 22)
            )
            tiles.append(
                Box(
                    width,
                    (self.class_label(name, entry, inner, size=23), stats),
                    padding=(12, 14, 14, 14),
                    gap=5,
                    color=self.theme.surface,
                    radius=12,
                )
            )
        return Box(
            self.inner,
            (
                self.caption("其他兵种", self.inner),
                Box(self.inner, tuple(tiles), axis="row", gap=14, align_start=True),
            ),
            gap=10,
        )

    def modes(self, body: ModeList) -> Box:
        w = self.inner
        rows = []
        for entry in body.entries:
            translated = MODE_NAMES.get(entry.name, entry.name)
            title = [self.text(translated, 220, 26, bold=True, lines=2)]
            if translated != entry.name:
                title.append(self.text(entry.name, 220, 19, color=self.theme.muted, lines=2))
            stats = self.metrics(
                (
                    ("胜场", value(entry.wins)),
                    ("败场", value(entry.losses)),
                    ("胜负合计", value(entry.decided_rounds)),
                    ("胜率", value(entry.win_percent, places=2, suffix="%")),
                    ("得分", value(entry.score)),
                ),
                w - 274,
                columns=5,
            )
            rows.append(
                Box(
                    w,
                    (Box(220, tuple(title), gap=3), stats),
                    axis="row",
                    gap=20,
                    padding=(13, 17, 13, 17),
                    color=self.theme.surface,
                    radius=14,
                )
            )
        if not rows:
            rows.append(self.notice("暂无模式记录", w))
        if body.partial:
            rows.append(self.notice("仅显示可用的前 12 项", w))
        return Box(w, tuple(rows), gap=10)

    def server_search(self, body: SearchCard) -> Box:
        request, result = body.request, body.result
        visible = result.servers[: request.limit]
        filters = "   ·   ".join(
            item
            for item in (
                result.platform.upper(),
                REGION_NAMES.get(request.region or "", request.region),
                request.mode,
                request.slots,
                f"{len(visible)} 条结果",
            )
            if item
        )
        banner = Box(
            self.inner,
            (
                self.text(f"关键词  {request.keyword}", self.inner, 32, bold=True, lines=2),
                self.text(filters, self.inner, 24, color=self.theme.gold),
            ),
            gap=5,
        )
        widths = (55, 127, 402, 279, 185)
        columns = ("序号", "缩略图", "服务器名称", "地图 / 地区 / 模式", "玩家 / 容量")
        titles = tuple(
            self.text(label, width, 21, color=self.theme.gold, bold=True)
            for label, width in zip(columns, widths, strict=True)
        )
        rows = [self.table_row(titles, self.theme.border)]
        for index, server in enumerate(visible, start=1):
            count = f"{value(server.players) or '—'}/{value(server.capacity) or '—'}"
            tag = " · ".join(
                item
                for item in (
                    REGION_NAMES.get((server.region or "").casefold(), server.region),
                    server.mode,
                )
                if item
            )
            detail = (
                self.text(server.name or "服务器", widths[2], 26, bold=True, lines=3),
                self.text(f"GameID {server.game_id}", widths[2], 19, color=self.theme.muted),
            )
            slot = (
                self.fitted(count, widths[4], 30),
                self.text(f"排队 {server.queue}", widths[4], 21, color=self.theme.gold)
                if server.queue is not None
                else Box(widths[4]),
            )
            rows.append(
                self.table_row(
                    (
                        self.text(f"{index:02}", widths[0], 24, color=self.theme.gold, bold=True),
                        self.image(map_key(server), widths[1], 68, radius=9),
                        Box(widths[2], detail, gap=3),
                        Box(
                            widths[3],
                            (
                                self.text(
                                    server.map_name or "—", widths[3], 24, bold=True, lines=2
                                ),
                                self.text(tag, widths[3], 21, color=self.theme.muted, lines=2),
                            ),
                            gap=2,
                        ),
                        Box(widths[4], slot, gap=2),
                    ),
                    self.theme.surface if index % 2 else self.theme.alternate,
                )
            )
        content = (
            Box(self.inner, tuple(rows), gap=5)
            if visible
            else self.notice("没有找到匹配的服务器。", self.inner)
        )
        return self.build_card("服务器搜索", banner, (content,), result.queried_at)

    def table_row(self, children: tuple[Node, ...], color: str) -> Box:
        return Box(
            self.inner,
            children,
            axis="row",
            padding=(10, 14, 10, 14),
            gap=14,
            radius=9,
            color=color,
        )

    def server_detail(self, body: ServerCard) -> Box:
        result, view = body.result, body.request.view
        server = result.server
        title = {"rotation": "地图轮换", "settings": "服务器设置"}.get(view, "服务器详情")
        name = Box(
            self.inner,
            (
                self.text(server.name or "服务器", self.inner, 31, bold=True, lines=3),
                self.text(
                    f"{result.platform.upper()}   ·   GameID {server.game_id}",
                    self.inner,
                    23,
                    color=self.theme.gold,
                ),
            ),
            gap=4,
        )
        if view == "rotation":
            rows = tuple((row.map_name, row.mode or "—") for row in (result.rotation or ()))
            content = self.key_value_list(
                rows,
                MAX_VISIBLE_ROTATION,
                result.rotation_truncated,
                "地图轮换" if result.rotation is None else "地图轮换为空",
            )
        elif view == "settings":
            rows = tuple(
                (f"{SETTING_NAMES[row.group]} · {row.name}", row.value)
                for row in (result.settings or ())
            )
            content = self.key_value_list(
                rows,
                MAX_VISIBLE_SETTINGS,
                result.settings_truncated,
                "服务器设置" if result.settings is None else "服务器设置为空",
            )
        else:
            measure_width = self.inner - 321
            content = (
                Box(
                    self.inner,
                    (
                        self.image(map_key(server), 280, 154, radius=12),
                        self.metrics(
                            (
                                ("地图", server.map_name),
                                ("模式", server.mode),
                                (
                                    "地区",
                                    REGION_NAMES.get(
                                        (server.region or "").casefold(), server.region
                                    ),
                                ),
                                ("在线", value(server.players)),
                                ("容量", value(server.capacity)),
                                ("排队", value(server.queue)),
                                ("收藏", value(result.favorites)),
                                (
                                    "类型",
                                    None
                                    if server.official is None
                                    else "官方"
                                    if server.official
                                    else "社区",
                                ),
                            ),
                            measure_width,
                            columns=3,
                        ),
                    ),
                    axis="row",
                    padding=(12, 12, 12, 12),
                    gap=17,
                    color=self.theme.surface,
                    radius=12,
                ),
            )
            if result.server_id:
                content += (self.text(f"ServerID {result.server_id}", self.inner, 22),)
            if result.description:
                content += (self.text(result.description, self.inner, 25, lines=5),)
        return self.build_card(title, name, content, result.queried_at)

    def key_value_list(self, rows, limit, truncated, empty):
        if not rows:
            return (
                self.notice(f"暂无{empty}" if not empty.endswith("为空") else empty, self.inner),
            )
        items = []
        for index, (name, reading) in enumerate(rows[:limit], start=1):
            items.append(
                self.table_row(
                    (
                        self.text(f"{index:02}", 62, 24, bold=True, color=self.theme.gold),
                        self.text(name, 442, 25, bold=True, lines=2),
                        self.text(reading, 534, 24, lines=2),
                    ),
                    self.theme.surface if index % 2 else self.theme.alternate,
                )
            )
        if truncated or len(rows) > limit:
            items.append(self.notice(f"仅显示前 {min(len(rows), limit)} 项", self.inner))
        return (Box(self.inner, tuple(items), gap=5),)
