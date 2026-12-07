"""Theme and measured layout primitives shared by the BF1 cards."""

import re
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Literal

from PIL import ImageFont

TOKENS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./’'-]*|\s+|.")


@dataclass(frozen=True, slots=True)
class Theme:
    game: str = "BATTLEFIELD 1"
    banner: str = "banner"
    width: int = 1200
    gutter: int = 34
    background: str = "#151310"
    surface: str = "#24201B"
    alternate: str = "#211D18"
    inset: str = "#1B1814"
    border: str = "#44372A"
    gold: str = "#E1B583"
    text: str = "#FCF1E2"
    muted: str = "#C9BBAA"
    hero_stops: tuple[tuple[float, int], ...] = ((0, 90), (0.44, 125), (1, 255))


THEME = Theme()
COMMUNITY = replace(
    THEME,
    width=700,
    gutter=21,
    background="#83502c",
    surface="#704525",
    alternate="#794a29",
    inset="#704525",
    border="#663b21",
    gold="#ffdc77",
    text="#fffdf7",
    muted="#f0dec7",
)
COMMUNITY_LIST = replace(COMMUNITY, width=THEME.width, gutter=THEME.gutter)


class Fonts:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.get = lru_cache(maxsize=32)(self._load)

    def _load(self, size: int, bold: bool) -> ImageFont.FreeTypeFont:
        font = ImageFont.truetype(str(self.path), size)
        try:
            axes = font.get_variation_axes()
        except OSError:
            return font
        if len(axes) == 1 and axes[0]["name"] == b"Weight":
            axis = axes[0]
            font.set_variation_by_axes(
                [max(axis["minimum"], min(axis["maximum"], 700 if bold else 400))]
            )
        return font

    def lines(
        self, text: str, width: int, size: int, bold: bool, max_lines: int
    ) -> tuple[str, ...]:
        font = self.get(size, bold)
        tokens = TOKENS.findall(" ".join(text[:512].split()))
        available = width - 4
        lines: list[str] = []
        current = ""
        for token in tokens:
            if font.getlength(current + token) <= available:
                if current or not token.isspace():
                    current += token
                continue
            if current:
                lines.append(current.rstrip())
                current = ""
            if len(lines) == max_lines:
                return _ellipsis(lines, font, available)
            if token.isspace():
                continue
            for char in token:
                if current and font.getlength(current + char) > available:
                    lines.append(current)
                    current = ""
                if len(lines) == max_lines:
                    return _ellipsis(lines, font, available)
                current += char
        return tuple([*lines, current.rstrip()] if current else lines or [""])


def _ellipsis(lines: list[str], font: ImageFont.FreeTypeFont, available: int) -> tuple[str, ...]:
    final = lines[-1]
    while final and font.getlength(final + "…") > available:
        final = final[:-1]
    return (*lines[:-1], final.rstrip() + "…")


@dataclass(frozen=True, slots=True)
class Text:
    width: int
    lines: tuple[str, ...]
    size: int
    line_height: int
    color: str
    bold: bool = False
    align: Literal["left", "center", "right"] = "left"

    @property
    def height(self) -> int:
        return self.line_height * len(self.lines)


@dataclass(frozen=True, slots=True)
class Picture:
    width: int
    height: int
    source: str
    radius: int = 0
    fit: Literal["cover", "contain"] = "cover"


@dataclass(frozen=True, slots=True)
class Box:
    width: int
    children: tuple["Node", ...] = ()
    axis: Literal["column", "row"] = "column"
    gap: int = 0
    padding: tuple[int, int, int, int] = (0, 0, 0, 0)
    color: str | None = None
    radius: int = 0
    min_height: int = 0
    texture: str | None = None
    align_start: bool = False

    @property
    def height(self) -> int:
        heights = [child.height for child in self.children]
        content = (
            sum(heights) + max(0, len(heights) - 1) * self.gap
            if self.axis == "column"
            else max(heights, default=0)
        )
        return max(self.min_height, self.padding[0] + content + self.padding[2])


Node = Box | Text | Picture


def column_widths(width: int, columns: int, gap: int) -> list[int]:
    cell, remainder = divmod(width - gap * (columns - 1), columns)
    return [cell + (index < remainder) for index in range(columns)]
