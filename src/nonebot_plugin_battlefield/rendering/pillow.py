"""Render layout nodes using Pillow on the dedicated worker threads."""

from io import BytesIO
from pathlib import Path
from threading import local

from PIL import Image, ImageColor, ImageDraw, ImageOps

from .assets import RESOURCES, decode_image
from .cards import Cards
from .layout import THEME, Box, Fonts, Node, Picture, Text
from .models import Card

MAX_HEIGHT = 7000
MAX_WIDTH = 1200
MAX_PIXELS = 8_400_000
MAX_OUTPUT = 5 * 1024**2


class OutputLimit(ValueError):
    pass


class _BoundedBuffer(BytesIO):
    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > MAX_OUTPUT:
            raise OutputLimit("PNG output exceeds the limit")
        return super().write(data)


class PillowRenderer:
    def __init__(self, path: Path | None = None, timezone: str = "Asia/Shanghai") -> None:
        self.timezone = timezone
        self.path = path if path is not None else RESOURCES / "NotoSansSC.ttf"
        self._workers = local()

    def __call__(self, card: Card, images: dict[str, bytes]) -> bytes:
        if not hasattr(self._workers, "fonts"):
            self._workers.fonts = Fonts(self.path)
        fonts = self._workers.fonts
        layers = {}
        try:
            for key, data in images.items():
                try:
                    raster = decode_image(data)
                    if key not in {"classes-poster", "banner"}:
                        raster.thumbnail((640, 300), Image.Resampling.LANCZOS)
                        if key not in {"avatar"} and not key.startswith("map:"):
                            with raster.getchannel("A") as alpha:
                                boundary = alpha.getbbox()
                            if boundary is None:
                                raster.close()
                                continue
                            if boundary != (0, 0, *raster.size):
                                cropped = raster.crop(boundary)
                                raster.close()
                                raster = cropped
                    layers[key] = raster
                except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                    continue
            cards = Cards(fonts, layers, self.timezone)
            node = cards.compose(card)
            return _Canvas(fonts, layers, cards.theme).render(node)
        finally:
            for image in layers.values():
                image.close()


class _Canvas:
    def __init__(self, fonts: Fonts, images: dict[str, Image.Image], theme=THEME):
        self.fonts = fonts
        self.images = images
        self.theme = theme

    def _fit_picture(self, node: Picture) -> Image.Image:
        size = (node.width, node.height)
        source = self.images[node.source]
        if node.fit == "contain":
            raster = Image.new("RGBA", size)
            with ImageOps.contain(source, size, Image.Resampling.LANCZOS) as fitted:
                raster.alpha_composite(
                    fitted, ((size[0] - fitted.width) // 2, (size[1] - fitted.height) // 2)
                )
        else:
            raster = ImageOps.fit(source, size, Image.Resampling.LANCZOS)
        if node.radius:
            mask = Image.new("L", size)
            ImageDraw.Draw(mask).rounded_rectangle(
                (0, 0, size[0] - 1, size[1] - 1), node.radius, fill=255
            )
            alpha = Image.new("L", size)
            alpha.paste(raster.getchannel("A"), mask=mask)
            raster.putalpha(alpha)
        return raster

    def _build_hero(self, source: str, width: int, height: int) -> Image.Image:
        bg = self._fit_picture(Picture(width, height, source))
        if source == "class-chart":
            return bg
        stops = self.theme.hero_stops
        base = ImageColor.getrgb(self.theme.background)
        pixels = []
        index = 0
        for y in range(height):
            ratio = y / max(1, height - 1)
            if ratio > stops[index + 1][0] and index < len(stops) - 2:
                index += 1
            (lo, a), (hi, b) = stops[index : index + 2]
            pixels.append((*base, round(a + (b - a) * (ratio - lo) / (hi - lo))))
        with bg, Image.new("RGBA", (1, height)) as gradient:
            gradient.putdata(pixels)
            with gradient.resize((width, height)) as overlay:
                return Image.alpha_composite(bg, overlay)

    def _text(self, draw: ImageDraw.ImageDraw, node: Text, x: int, y: int) -> None:
        font = self.fonts.get(node.size, node.bold)
        for line in node.lines:
            _, top, _, bottom = draw.textbbox((0, 0), line, font=font)
            advance = font.getlength(line)
            offset = {
                "left": 0,
                "center": (node.width - advance) / 2,
                "right": node.width - advance,
            }[node.align]
            vertical = (node.line_height - (bottom - top)) / 2 - top
            draw.text((round(x + offset), round(y + vertical)), line, font=font, fill=node.color)
            y += node.line_height

    def _draw(
        self, image: Image.Image, draw: ImageDraw.ImageDraw, node: Node, x: int, y: int
    ) -> None:
        if isinstance(node, Text):
            self._text(draw, node, x, y)
            return
        if isinstance(node, Picture):
            with self._fit_picture(node) as asset:
                image.paste(asset, (x, y), asset)
            return
        height = node.height
        if not height:
            return
        if node.color:
            draw.rounded_rectangle(
                (x, y, x + node.width - 1, y + height - 1), node.radius, fill=node.color
            )
        if node.texture:
            with self._build_hero(node.texture, node.width, height) as hero:
                image.paste(hero, (x, y))
        top, _, bottom, left = node.padding
        left += x
        cursor = y + top
        if node.axis == "row":
            inner = height - top - bottom
            for child in node.children:
                offset = 0 if node.align_start else (inner - child.height) // 2
                self._draw(image, draw, child, left, cursor + offset)
                left += child.width + node.gap
        else:
            for child in node.children:
                self._draw(image, draw, child, left, cursor)
                cursor += child.height + node.gap

    def render(self, node: Box) -> bytes:
        height = node.height
        if not (
            0 < node.width <= MAX_WIDTH
            and 0 < height <= MAX_HEIGHT
            and node.width * height <= MAX_PIXELS
        ):
            raise OutputLimit("canvas exceeds the rendering limits")
        with Image.new("RGB", (node.width, height), self.theme.background) as image:
            self._draw(image, ImageDraw.Draw(image), node, 0, 0)
            with _BoundedBuffer() as buffer:
                image.save(buffer, "PNG", compress_level=5)
                return buffer.getvalue()
