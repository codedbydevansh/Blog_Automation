"""Compare OpenRouter image models on the same featured-image prompt.

Every model gets the prompt the pipeline would send for one article. Each image
costs real money, so pass only the models you want to test.

    python tools/compare_image_models.py --request req_16b593c10fde \
        --models bytedance-seed/seedream-5-0-flash,openai/gpt-image-2 \
        [--baseline logs/requests/assets/req_16b593c10fde.featured.jpg]

Writes logs/image_compare/<timestamp>/: one WebP per model (pipeline output,
no logo), results.json (seconds, cost, native size, errors) and sheet.jpg, a
labelled side-by-side contact sheet.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import image_generator as ig  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

NATIVE: dict[str, tuple[int, int]] = {}


class _NativeSize(logging.Handler):
    """Captures the 'Image model returned WxH' log line for the current model."""

    def __init__(self) -> None:
        super().__init__()
        self.size: tuple[int, int] | None = None

    def emit(self, record: logging.LogRecord) -> None:
        args = record.args
        if (
            record.msg == "Image model returned %dx%d"
            and isinstance(args, tuple)
            and len(args) == 2
            and isinstance(args[0], int)
            and isinstance(args[1], int)
        ):
            self.size = (args[0], args[1])


def _font(size: int):
    for name in ("arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _tile(img: Image.Image, lines: list[str], width: int = 960) -> Image.Image:
    img = img.convert("RGB")
    img = img.resize((width, round(img.height * width / img.width)), Image.Resampling.LANCZOS)
    band = 76
    tile = Image.new("RGB", (width, img.height + band), (255, 255, 255))
    tile.paste(img, (0, band))
    draw = ImageDraw.Draw(tile)
    draw.text((14, 8), lines[0], fill=(20, 20, 20), font=_font(26))
    draw.text((14, 44), lines[1], fill=(90, 90, 90), font=_font(20))
    return tile


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--request", required=True, help="request id whose title and image scene are used")
    ap.add_argument("--models", required=True, help="comma-separated OpenRouter image models")
    ap.add_argument("--baseline", help="an existing image to include, labelled as the current output")
    args = ap.parse_args()

    state = json.loads((ROOT / "logs" / "requests" / f"{args.request}.json").read_text(encoding="utf-8"))
    pkg = (state.get("content") or {}).get("package") or state.get("content") or {}
    title, scene = pkg["blog_title"], pkg.get("image_alt", "")
    out_dir = ROOT / "logs" / "image_compare" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    os.environ["LOGO_WATERMARK"] = "false"  # compare the models, not the logo

    logging.basicConfig(level=logging.WARNING)
    native = _NativeSize()
    logging.getLogger("image-generator").addHandler(native)
    logging.getLogger("image-generator").setLevel(logging.INFO)

    results = []
    tiles = []
    if args.baseline:
        base = Image.open(args.baseline)
        tiles.append(_tile(base, ["Current output (old prompt)", f"{Path(args.baseline).name}  {base.width}x{base.height}"]))
    for model in [m.strip() for m in args.models.split(",") if m.strip()]:
        os.environ["IMAGE_MODEL"] = model
        native.size = None
        started = time.monotonic()
        row = {"model": model}
        try:
            img = ig.generate_featured_image(title, pkg.get("meta_description", ""), scene=scene, timeout=240)
        except ig.ImageGenerationError as exc:
            row.update(error=str(exc)[:300], seconds=round(time.monotonic() - started, 1))
            print(f"{model}: FAILED {row['error']}")
            results.append(row)
            continue
        seconds = round(time.monotonic() - started, 1)
        file = out_dir / f"{model.replace('/', '__')}.{img.extension}"
        file.write_bytes(img.data)
        row.update(seconds=seconds, cost_usd=round(img.cost_usd, 4), served_model=img.model,
                   native=list(native.size) if native.size else None, kb=len(img.data) // 1024, file=file.name)
        results.append(row)
        print(f"{model}: {seconds}s ${img.cost_usd:.4f} native {native.size} -> {file.name}")
        size = f"{native.size[0]}x{native.size[1]}" if native.size else "?"
        tiles.append(_tile(Image.open(io.BytesIO(img.data)), [model, f"{seconds}s   ${img.cost_usd:.4f}   native {size}"]))

    (out_dir / "results.json").write_text(
        json.dumps({"request": args.request, "title": title, "scene": scene,
                    "prompt": ig.build_prompt(title, pkg.get("meta_description", ""), scene), "results": results},
                   indent=2), encoding="utf-8")
    if tiles:
        cols = 2
        rows = (len(tiles) + cols - 1) // cols
        cell_h = max(t.height for t in tiles)
        sheet = Image.new("RGB", (cols * 960 + (cols + 1) * 16, rows * cell_h + (rows + 1) * 16), (235, 235, 235))
        for i, t in enumerate(tiles):
            sheet.paste(t, (16 + (i % cols) * (960 + 16), 16 + (i // cols) * (cell_h + 16)))
        sheet.save(out_dir / "sheet.jpg", quality=88)
    print(f"Saved to {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
