"""One drawing, two outputs: an accessible SVG, and a WebP at twice its display size.

visuals.py draws on a Canvas with the same calls Pillow's ImageDraw has. The Canvas only records
them, so the SVG and the WebP always show the same thing and no SVG converter is needed.
"""

from __future__ import annotations

import functools
import hashlib
import io
import math
from html import escape
from typing import Any

SCALE = 2          # the WebP is this many times the display size, sharp on phone screens
# Lossless: flat colours and text come out smaller and sharper than lossy WebP (33 KB against 56).
FAMILY = "Arial, 'DejaVu Sans', Helvetica, sans-serif"


@functools.lru_cache(maxsize=128)
def font(size: int, bold: bool = False) -> Any:
    from PIL import ImageFont

    for name in (("arialbd.ttf", "DejaVuSans-Bold.ttf") if bold else ("arial.ttf", "DejaVuSans.ttf")):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


class Font:
    """A size and weight; the real font is loaded at the scale it is drawn at."""

    def __init__(self, size: int, bold: bool = False):
        self.size, self.bold = int(size), bold


def _rgb(c: Any) -> str:
    return "none" if c is None else "#{:02x}{:02x}{:02x}".format(*c)


def _n(v: float) -> str:
    return f"{v:.1f}".rstrip("0").rstrip(".")


class Canvas:
    def __init__(self, width: int, height: int, background: tuple = (255, 255, 255)):
        self.width, self.height, self.background = width, height, background
        self._ops: list[tuple[str, tuple, dict]] = []

    # -- the ImageDraw calls the graphics use --------------------------------
    def rounded_rectangle(self, box, radius=0, fill=None, outline=None, width=1):
        self._ops.append(("rounded_rectangle", tuple(box), {"radius": radius, "fill": fill, "outline": outline, "width": width}))

    def ellipse(self, box, fill=None, outline=None, width=1):
        self._ops.append(("ellipse", tuple(box), {"fill": fill, "outline": outline, "width": width}))

    def line(self, xy, fill=None, width=1, joint=None):
        self._ops.append(("line", tuple(xy), {"fill": fill, "width": width, "joint": joint}))

    def polygon(self, points, fill=None):
        self._ops.append(("polygon", tuple(v for p in points for v in p), {"fill": fill}))

    def pieslice(self, box, start, end, fill=None, outline=None, width=1):
        self._ops.append(("pieslice", tuple(box), {"start": start, "end": end, "fill": fill, "outline": outline, "width": width}))

    def text(self, xy, text, font=None, fill=None, anchor="la"):
        self._ops.append(("text", tuple(xy), {"text": str(text), "font": font, "fill": fill, "anchor": anchor}))

    @staticmethod
    def textlength(text, font=None) -> float:
        return globals()["font"](font.size, font.bold).getlength(text)

    def font_sizes(self) -> set[int]:
        return {o["font"].size for name, _, o in self._ops if name == "text"}

    def text_boxes(self) -> list[tuple[float, float, str]]:
        """(left, right, text) of every line, to check nothing runs off the drawing."""
        out = []
        for name, (x, *_), o in ((n, a, k) for n, a, k in self._ops if n == "text"):
            w = self.textlength(o["text"], o["font"])
            left = x - {"l": 0, "m": w / 2, "r": w}[o["anchor"][0]]
            out.append((left, left + w, o["text"]))
        return out

    # -- outputs -------------------------------------------------------------
    def image(self, scale: int = SCALE):
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (self.width * scale, self.height * scale), self.background)
        draw = ImageDraw.Draw(img)
        for name, xy, o in self._ops:
            pts = [v * scale for v in xy]
            if name == "text":
                draw.text(pts, o["text"], font=font(o["font"].size * scale, o["font"].bold), fill=o["fill"], anchor=o["anchor"])
                continue
            opts = {k: v for k, v in o.items() if v is not None or k == "fill"}
            for k in ("width", "radius"):
                if k in opts:
                    opts[k] = round(opts[k] * scale)
            if name == "pieslice":
                draw.pieslice(pts, opts.pop("start"), opts.pop("end"), **opts)
            else:
                getattr(draw, name)(pts, **opts)
        return img

    def webp(self) -> bytes:
        out = io.BytesIO()
        self.image().save(out, format="WEBP", lossless=True, quality=50, method=2)
        return out.getvalue()

    def svg(self, title: str, description: str, uid: str = "") -> str:
        """The drawing as SVG text. uid keeps the title and description ids unique on a page."""
        body = "".join(self._element(*op) for op in self._ops)
        key = uid or hashlib.sha256(f"{title}{description}{body}".encode()).hexdigest()[:10]
        t, d = f"graphic-{escape(key, quote=True)}-title", f"graphic-{escape(key, quote=True)}-desc"
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.width} {self.height}" width="{self.width}" '
                f'height="{self.height}" role="img" aria-labelledby="{t} {d}">'
                f'<title id="{t}">{escape(title)}</title><desc id="{d}">{escape(description)}</desc>'
                f'<rect width="100%" height="100%" fill="{_rgb(self.background)}"/>{body}</svg>')

    @staticmethod
    def _element(name: str, xy: tuple, o: dict) -> str:
        paint = f'fill="{_rgb(o.get("fill"))}"'
        if o.get("outline") is not None:
            paint += f' stroke="{_rgb(o["outline"])}" stroke-width="{_n(o["width"])}"'
        if name == "rounded_rectangle":
            x0, y0, x1, y1 = xy
            return f'<rect x="{_n(x0)}" y="{_n(y0)}" width="{_n(x1 - x0)}" height="{_n(y1 - y0)}" rx="{_n(o["radius"])}" {paint}/>'
        if name == "ellipse":
            x0, y0, x1, y1 = xy
            return (f'<ellipse cx="{_n((x0 + x1) / 2)}" cy="{_n((y0 + y1) / 2)}" rx="{_n((x1 - x0) / 2)}" '
                    f'ry="{_n((y1 - y0) / 2)}" {paint}/>')
        points = " ".join(f"{_n(xy[i])},{_n(xy[i + 1])}" for i in range(0, len(xy) - 1, 2)) if name in ("line", "polygon") else ""
        if name == "line":
            return (f'<polyline points="{points}" fill="none" stroke="{_rgb(o["fill"])}" stroke-width="{_n(o["width"])}" '
                    'stroke-linejoin="round"/>')
        if name == "polygon":
            return f'<polygon points="{points}" {paint}/>'
        if name == "pieslice":
            x0, y0, x1, y1 = xy
            cx, cy, r = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2
            if o["end"] - o["start"] >= 359.99:
                return f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="{_n(r)}" {paint}/>'
            a, b = math.radians(o["start"]), math.radians(o["end"])
            big = int(o["end"] - o["start"] > 180)
            return (f'<path d="M{_n(cx)} {_n(cy)}L{_n(cx + r * math.cos(a))} {_n(cy + r * math.sin(a))}A{_n(r)} {_n(r)} 0 {big} 1 '
                    f'{_n(cx + r * math.cos(b))} {_n(cy + r * math.sin(b))}Z" {paint}/>')
        f, (across, down) = o["font"], o["anchor"]
        ascent, descent = font(f.size, f.bold).getmetrics()
        y = xy[1] + (ascent if down == "a" else (ascent - descent) / 2)
        return (f'<text x="{_n(xy[0])}" y="{_n(y)}" font-family="{FAMILY}" font-size="{f.size}"'
                f'{" font-weight=" + chr(34) + "700" + chr(34) if f.bold else ""} text-anchor="{ {"l": "start", "m": "middle", "r": "end"}[across]}" '
                f'fill="{_rgb(o["fill"])}">{escape(o["text"])}</text>')
