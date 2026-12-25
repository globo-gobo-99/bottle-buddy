#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=10.0"]
# ///
"""Slice a 2x2, 3x2, or 3x3 character expression sheet PNG into a ready-to-use Bottle-Buddy pack.

Supports transparent PNG sheets or solid chroma-key backgrounds (auto-detected from corner pixels),
normalizes every frame onto an identical uniform RGBA canvas (zero mood-switch jitter!), extracts
a vivid phosphor chroma color, and writes `~/.config/bottle/packs/<id>/pack.json`.

Usage:
  uv run cli/bottle-slice.py sheet.png --id volt --name "Volt" --grid 3x2
"""

from __future__ import annotations

import argparse
import json
import math
from collections import deque
from pathlib import Path
from typing import Any

from PIL import Image

DEFAULT_SLOTS_6 = ("idle", "blink", "thinking", "tools", "working", "failed")
DEFAULT_SLOTS_4 = ("idle", "thinking", "tools", "failed")
DEFAULT_SLOTS_9 = ("idle", "blink", "talk", "thinking", "tools", "working", "compacting", "failed", "stopped")


def remove_corner_bg(im: Image.Image, tolerance: int = 58) -> Image.Image:
    """Flood-fill remove a solid background color starting from all 4 corners if image isn't already transparent."""
    rgba = im.convert("RGBA")
    w, h = rgba.size
    pix = rgba.load()
    corners = [pix[0, 0], pix[w - 1, 0], pix[0, h - 1], pix[w - 1, h - 1]]
    if any(c[3] < 40 for c in corners):
        return rgba

    # Pick median corner RGB as background key
    bg_r = sorted(c[0] for c in corners)[1]
    bg_g = sorted(c[1] for c in corners)[1]
    bg_b = sorted(c[2] for c in corners)[1]

    def is_bg(r: int, g: int, b: int) -> bool:
        return math.sqrt((r - bg_r) ** 2 + (g - bg_g) ** 2 + (b - bg_b) ** 2) <= tolerance

    visited = bytearray(w * h)
    q: deque[tuple[int, int]] = deque()
    for x in range(w):
        for y in (0, h - 1):
            r, g, b, a = pix[x, y]
            if a > 0 and is_bg(r, g, b):
                idx = y * w + x
                if not visited[idx]:
                    visited[idx] = 1
                    q.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            r, g, b, a = pix[x, y]
            if a > 0 and is_bg(r, g, b):
                idx = y * w + x
                if not visited[idx]:
                    visited[idx] = 1
                    q.append((x, y))

    while q:
        cx, cy = q.popleft()
        pix[cx, cy] = (0, 0, 0, 0)
        for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
            if 0 <= nx < w and 0 <= ny < h:
                idx = ny * w + nx
                if not visited[idx]:
                    r, g, b, a = pix[nx, ny]
                    if a > 0 and is_bg(r, g, b):
                        visited[idx] = 1
                        q.append((nx, ny))

    # Feather 1px semi-transparent fringe near background color
    for y in range(h):
        for x in range(w):
            r, g, b, a = pix[x, y]
            if a > 0:
                dist = math.sqrt((r - bg_r) ** 2 + (g - bg_g) ** 2 + (b - bg_b) ** 2)
                if dist < tolerance * 1.35:
                    alpha_scale = max(0.0, min(1.0, (dist - tolerance * 0.85) / (tolerance * 0.5)))
                    pix[x, y] = (r, g, b, int(a * alpha_scale))
    return rgba


def extract_chroma(im: Image.Image) -> list[int]:
    small = im.convert("RGBA").resize((64, 64), Image.Resampling.BILINEAR)
    best: list[tuple[float, int, int, int]] = []
    pixels = small.get_flattened_data() if hasattr(small, "get_flattened_data") else small.getdata()
    for r, g, b, a in pixels:
        if a < 128:
            continue
        hi, lo = max(r, g, b), min(r, g, b)
        sat = (hi - lo) / max(1, hi)
        if sat > 0.25 and hi > 80:
            best.append((sat * hi, r, g, b))
    if not best:
        return [94, 234, 212]
    best.sort(reverse=True)
    top = best[: max(1, len(best) // 5)]
    rr = sum(x[1] for x in top) // len(top)
    gg = sum(x[2] for x in top) // len(top)
    bb = sum(x[3] for x in top) // len(top)
    return [rr, gg, bb]


def slice_sheet(
    sheet_path: Path,
    *,
    pack_id: str,
    pack_name: str,
    cols: int,
    rows: int,
    slots: list[str],
    out_dir: Path,
    tolerance: int = 58,
    cell_size: int = 512,
) -> Path:
    im = Image.open(sheet_path).convert("RGBA")
    sw, sh = im.size
    cw, ch = sw // cols, sh // rows

    out_dir.mkdir(parents=True, exist_ok=True)
    sprites_map: dict[str, str] = {}
    chroma: list[int] | None = None

    idx = 0
    for r in range(rows):
        for c in range(cols):
            if idx >= len(slots):
                break
            slot = slots[idx]
            idx += 1
            crop = im.crop((c * cw, r * ch, (c + 1) * cw, (r + 1) * ch))
            clean = remove_corner_bg(crop, tolerance=tolerance)
            bbox = clean.getbbox()
            if bbox:
                clean = clean.crop(bbox)
            # Place on uniform square RGBA canvas (bottom-centered for zero mood jitter)
            clean.thumbnail((int(cell_size * 0.92), int(cell_size * 0.92)), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", (cell_size, cell_size), (0, 0, 0, 0))
            ox = (cell_size - clean.width) // 2
            oy = cell_size - clean.height - int(cell_size * 0.04)
            canvas.alpha_composite(clean, (ox, max(0, oy)))
            fname = f"{slot}.png"
            canvas.save(out_dir / fname, format="PNG", optimize=True)
            sprites_map[slot] = fname
            if slot == "idle" and chroma is None:
                chroma = extract_chroma(canvas)

    # Ensure standard Bottle-Buddy moods resolve cleanly
    if "working" not in sprites_map and "idle" in sprites_map:
        sprites_map["working"] = sprites_map["idle"]
    if "compacting" not in sprites_map and "thinking" in sprites_map:
        sprites_map["compacting"] = sprites_map["thinking"]
    if "stopped" not in sprites_map and "idle" in sprites_map:
        sprites_map["stopped"] = sprites_map["idle"]

    manifest: dict[str, Any] = {
        "name": pack_name,
        "chroma": chroma or [94, 234, 212],
        "sprites": sprites_map,
    }
    manifest_path = out_dir / "pack.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def main() -> int:
    ap = argparse.ArgumentParser(description="Slice a sprite sheet PNG into a Bottle-Buddy pack")
    ap.add_argument("sheet", type=Path, help="Input sprite sheet PNG")
    ap.add_argument("--id", required=True, help="Pack folder ID (e.g. volt, mochi, pip)")
    ap.add_argument("--name", default="", help="Display name (defaults to --id)")
    ap.add_argument("--grid", default="3x2", help="Grid dimensions COLSxROWS (e.g. 3x2, 2x2, 3x3)")
    ap.add_argument("--slots", default="", help="Comma-separated slot names (defaults to standard moods)")
    ap.add_argument("--out", type=Path, default=None, help="Output directory (default ~/.config/bottle/packs/<id>)")
    ap.add_argument("--tolerance", type=int, default=58, help="Chroma-key background color tolerance (0..180)")
    ap.add_argument("--size", type=int, default=512, help="Output uniform PNG canvas size in px")
    args = ap.parse_args()

    cols_s, rows_s = args.grid.lower().split("x", 1)
    cols, rows = int(cols_s), int(rows_s)
    total = cols * rows
    if args.slots:
        slots = [s.strip() for s in args.slots.split(",") if s.strip()]
    elif total == 4:
        slots = list(DEFAULT_SLOTS_4)
    elif total == 9:
        slots = list(DEFAULT_SLOTS_9)
    else:
        slots = list(DEFAULT_SLOTS_6)[:total]

    out_dir = args.out or (Path.home() / ".config" / "bottle" / "packs" / args.id)
    manifest = slice_sheet(
        args.sheet,
        pack_id=args.id,
        pack_name=args.name or args.id.title(),
        cols=cols,
        rows=rows,
        slots=slots,
        out_dir=out_dir,
        tolerance=args.tolerance,
        cell_size=args.size,
    )
    print(f"Wrote {manifest} ({len(slots)} frames)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
