#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=10.0"]
# ///
"""Standalone, character-agnostic TTY Bottle-Buddy subscriber for Pi Roam's `bottle.buddy` plugin.

Supports four live 24-bit / GPU renderers:
  1. kitty     : Native Retina-resolution Kitty Graphics Protocol PNG canvas (`z=2`, 0 B/s idle cache)
  2. braille   : High-pass unsharp 2x4 Bayer-dithered truecolor Unicode Braille phosphor (`U+2800..U+28FF`)
  3. halfblock : Truecolor 24-bit sub-cell Unicode half-block (`▀`/`▄`) pixel art over glass shading
  4. ascii     : Contrast-enhanced 24-bit `aalib` luminance ramp (with built-in animated mascot fallback)

Loads optional local sprite packs from `BOTTLE_PACKS_DIR`, `~/.config/bottle-packs/<pack>/pack.json`,
or `~/.config/goblin-packs/<pack>/pack.json` with zero personal assets or character lore baked in.

Usage:
  uv run cli/bottle-buddy.py [--render auto|kitty|braille|halfblock|ascii] [--cam auto|bust|tight|full]
                             [--pack <id>] [--url ...] [--once] [--cols N] [--rows N]
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import io
import json
import math
import os
import select
import shutil
import signal
import struct
import sys
import termios
import threading
import time
import tty
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

MOODS: tuple[str, ...] = ("idle", "thinking", "tools", "compacting", "working", "failed", "stopped")
RENDERERS: tuple[str, ...] = ("kitty", "braille", "halfblock", "ascii")
CAM_MODES: tuple[str, ...] = ("auto", "bust", "tight", "full")

THEME: dict[str, tuple[tuple[int, int, int], str]] = {
    "idle": ((94, 234, 212), "IDLE"),
    "thinking": ((56, 189, 248), "THINKING"),
    "tools": ((251, 191, 36), "TOOLS"),
    "compacting": ((192, 132, 252), "COMPACTING"),
    "working": ((52, 211, 153), "WORKING"),
    "failed": ((251, 113, 133), "FAILED"),
    "stopped": ((148, 163, 184), "STOPPED"),
}

RST = "\x1b[0m"
KITTY_CLEAR = "\x1b_Ga=d,d=A,q=2\x1b\\"
SYNC_START = "\x1b[?2026h"
SYNC_END = "\x1b[?2026l"

ALPHA_BBOX_THRESHOLD = 48
ALPHA_OPAQUE_THRESHOLD = 56

# Unicode Braille dot bit positions for (dx, dy) in 2x4 subpixel cell
BRAILLE_BITS: tuple[tuple[int, int], ...] = (
    (0x01, 0x08),
    (0x02, 0x10),
    (0x04, 0x20),
    (0x40, 0x80),
)

# Ordered 2x4 Bayer dither thresholds [0..1] tuned for cel-shaded lineart + midtones
BAYER_2X4: tuple[tuple[float, float], ...] = (
    (0.11, 0.51),
    (0.63, 0.24),
    (0.32, 0.72),
    (0.81, 0.41),
)

ASCII_RAMP = " .,:;+i1tfLCG08@#"

HELP_OVERLAY_LINES: tuple[str, ...] = (
    "┌──── BOTTLE-BUDDY CONTROLS ────┐",
    "│ [r / m] Cycle Render Mode     │",
    "│ [1-4]   Braille/HB/ASCII/Kitty│",
    "│ [c / z] Camera (Auto/Bust/..) │",
    "│ [k]     Cycle Sprite Pack     │",
    "│ [p]     Preview Agent Moods   │",
    "│ [s / a] Pin / Auto Session    │",
    "│ [h]     Toggle Bottom HUD     │",
    "│ [?]     Toggle Help  [q] Quit │",
    "└───────────────────────────────┘",
)

_FONT_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/SFNSMono.ttf",
)
_KITTY_FONT_CACHE: dict[int, Any] = {}


# ---------------------------------------------------------------------------
# Color, Display-Width & Terminal Geometry Helpers
# ---------------------------------------------------------------------------


def clamp_u8(val: float | int) -> int:
    if val <= 0:
        return 0
    if val >= 255:
        return 255
    return int(val)


def lerp_rgb(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    u = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (
        clamp_u8(c1[0] + (c2[0] - c1[0]) * u),
        clamp_u8(c1[1] + (c2[1] - c1[1]) * u),
        clamp_u8(c1[2] + (c2[2] - c1[2]) * u),
    )


def boost_vivid(r: int, g: int, b: int, gain: float = 1.24, floor: int = 64) -> tuple[int, int, int]:
    """Boost chroma saturation (1.28x) AND apply phosphor luminance gain (`* gain`)."""
    avg = (r + g + b) / 3.0
    nr = avg + (r - avg) * 1.28
    ng = avg + (g - avg) * 1.28
    nb = avg + (b - avg) * 1.28
    peak = max(nr, ng, nb, 1.0)
    if peak < floor:
        scale = floor / peak
        nr, ng, nb = nr * scale, ng * scale, nb * scale
    return (clamp_u8(nr * gain), clamp_u8(ng * gain), clamp_u8(nb * gain))


def char_display_width(ch: str) -> int:
    cp = ord(ch)
    if cp < 32 or cp == 0xFE0F or cp == 0x200D:
        return 0
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Me", "Cf", "Cs", "Cc"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def display_width(text: str) -> int:
    return sum(char_display_width(ch) for ch in text)


def strip_vs16(text: str) -> str:
    return text.replace("\ufe0f", "")


def trim_to_display_width(text: str, max_cols: int) -> str:
    if max_cols <= 0:
        return ""
    out: list[str] = []
    used = 0
    for ch in text:
        if ch == "\ufe0f":
            continue
        w = char_display_width(ch)
        if used + w > max_cols:
            break
        out.append(ch)
        used += w
    return "".join(out)


def cell_safe_text(text: str) -> str:
    """Strictly single-column text for cell-grid overlays (avoids 2-column emoji drift inside boxes)."""
    if not text:
        return ""
    out: list[str] = []
    for ch in text:
        cp = ord(ch)
        if cp < 32 or cp >= 0x1F000:
            continue
        cat = unicodedata.category(ch)
        if cat in ("Mn", "Me", "Cf", "Cs", "Cc"):
            continue
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            continue
        out.append(ch)
    return " ".join("".join(out).split())


def wrap_cell_safe_lines(text: str, max_width: int, max_lines: int) -> list[str]:
    clean = cell_safe_text(text)
    if not clean or max_width <= 0 or max_lines <= 0:
        return []
    words = clean.split()
    lines: list[str] = []
    cur = ""
    truncated = False
    for idx, word in enumerate(words):
        if display_width(word) > max_width:
            if cur:
                lines.append(cur)
                cur = ""
                if len(lines) >= max_lines:
                    truncated = True
                    break
            rem = word
            while rem:
                chunk = trim_to_display_width(rem, max_width)
                if not chunk:
                    break
                lines.append(chunk)
                rem = rem[len(chunk) :]
                if len(lines) >= max_lines:
                    if rem or idx + 1 < len(words):
                        truncated = True
                    break
            if len(lines) >= max_lines:
                break
            continue
        cand = f"{cur} {word}" if cur else word
        if display_width(cand) <= max_width:
            cur = cand
        else:
            lines.append(cur)
            cur = word
            if len(lines) >= max_lines:
                truncated = True
                break
    if not truncated and cur and len(lines) < max_lines:
        lines.append(cur)
    elif cur and len(lines) >= max_lines:
        truncated = True
    if truncated and lines:
        last = lines[-1]
        if max_width >= 4:
            if display_width(last) + 3 <= max_width:
                lines[-1] = f"{last}..."
            else:
                lines[-1] = f"{trim_to_display_width(last, max_width - 3).rstrip()}..."
        else:
            lines[-1] = trim_to_display_width(last, max_width)
    return lines[:max_lines]


def fit_ansi_status_line(
    left: str,
    center: str,
    right: str,
    cols: int,
    bg: tuple[int, int, int],
    fg_left: tuple[int, int, int],
    fg_center: tuple[int, int, int],
    fg_right: tuple[int, int, int],
) -> str:
    """Compose an exact `cols`-display-column status bar that never wraps or triggers pending-wrap bugs."""
    left = strip_vs16(left)
    center = strip_vs16(center)
    right = strip_vs16(right)

    if cols <= 10:
        s = trim_to_display_width(left, cols)
        pad = max(0, cols - display_width(s))
        return f"\x1b[48;2;{bg[0]};{bg[1]};{bg[2]}m\x1b[38;2;220;235;250m{s}{' ' * pad}{RST}"

    w_right = display_width(right)
    if w_right > cols - 4:
        right = trim_to_display_width(right, max(0, cols - 4))
        w_right = display_width(right)

    if display_width(left) + w_right + 2 > cols:
        center = ""
        avail_l = max(4, cols - w_right - 1)
        if display_width(left) > avail_l:
            left = trim_to_display_width(left, max(1, avail_l - 1)) + "…" if avail_l >= 5 else trim_to_display_width(left, avail_l)
    w_left = display_width(left)
    w_center = display_width(center)
    if center and (w_left + w_center + w_right + 4 > cols):
        avail_c = max(0, cols - w_left - w_right - 4)
        if avail_c >= 10:
            center = trim_to_display_width(center, avail_c - 1) + "…"
        else:
            center = ""
        w_center = display_width(center)

    bg_code = f"\x1b[48;2;{bg[0]};{bg[1]};{bg[2]}m"
    if center:
        total_pad = max(2, cols - w_left - w_center - w_right)
        pad_l = total_pad // 2
        pad_r = max(0, cols - w_left - pad_l - w_center - w_right)
        return (
            f"{bg_code}"
            f"\x1b[38;2;{fg_left[0]};{fg_left[1]};{fg_left[2]}m{left}"
            f"{' ' * pad_l}"
            f"\x1b[38;2;{fg_center[0]};{fg_center[1]};{fg_center[2]}m{center}"
            f"{' ' * pad_r}"
            f"\x1b[38;2;{fg_right[0]};{fg_right[1]};{fg_right[2]}m{right}"
            f"{RST}"
        )

    if w_left + w_right > cols:
        right = trim_to_display_width(right, max(0, cols - w_left))
        w_right = display_width(right)
    pad = max(0, cols - w_left - w_right)
    return (
        f"{bg_code}"
        f"\x1b[38;2;{fg_left[0]};{fg_left[1]};{fg_left[2]}m{left}"
        f"{' ' * pad}"
        f"\x1b[38;2;{fg_right[0]};{fg_right[1]};{fg_right[2]}m{right}"
        f"{RST}"
    )


@dataclass(frozen=True)
class TermGeometry:
    cols: int
    rows: int
    cell_px_w: float
    cell_px_h: float

    @property
    def cell_aspect(self) -> float:
        return self.cell_px_h / max(1.0, self.cell_px_w)

    @property
    def subpixel_aspect(self) -> float:
        """Ratio of vertical subpixel pitch to horizontal subpixel pitch for 2x4 Braille and 1x2 Halfblock."""
        raw = self.cell_aspect / 2.0
        return max(0.75, min(1.40, raw))


def get_live_terminal_geometry(
    override_cols: int | None = None,
    override_rows: int | None = None,
    fallback: tuple[int, int] = (52, 26),
) -> TermGeometry:
    """Query live kernel PTY size + pixel dimensions via TIOCGWINSZ so COLUMNS/LINES never mask SIGWINCH."""
    cols = rows = 0
    xpx = ypx = 0
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            fd = stream.fileno()
            packed = fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\x00" * 8)
            r, c, xp, yp = struct.unpack("HHHH", packed)
            if c > 0 and r > 0:
                cols, rows, xpx, ypx = c, r, xp, yp
                break
        except (OSError, ValueError, AttributeError, struct.error):
            continue

    if cols <= 0 or rows <= 0:
        sz = shutil.get_terminal_size(fallback=fallback)
        cols, rows = sz.columns, sz.lines

    if xpx >= cols * 4 and ypx >= rows * 6:
        cw = xpx / float(cols)
        ch = ypx / float(rows)
        # Guard against implausible terminal pixel reports
        if not (1.45 <= (ch / max(1.0, cw)) <= 2.85):
            cw, ch = 16.0, 32.0
    else:
        cw, ch = 16.0, 32.0

    final_cols = max(24, override_cols if override_cols is not None else cols)
    final_rows = max(10, override_rows if override_rows is not None else rows)
    return TermGeometry(cols=final_cols, rows=final_rows, cell_px_w=cw, cell_px_h=ch)


def supports_kitty() -> bool:
    if os.environ.get("PI_IMAGE_PROTOCOL", "").lower() == "kitty":
        return True
    term = os.environ.get("TERM", "").lower()
    prog = os.environ.get("TERM_PROGRAM", "").lower()
    if any(k in term for k in ("kitty", "ghostty", "xterm-rex")):
        return True
    if any(k in prog for k in ("ghostty", "kitty", "wezterm", "rex")):
        return True
    if (
        os.environ.get("KITTY_WINDOW_ID")
        or os.environ.get("GHOSTTY_RESOURCES_DIR")
        or os.environ.get("REX_SESSION")
        or os.environ.get("REX_BLOCK")
    ):
        return True
    return False


def get_kitty_font(px: int) -> Any:
    hit = _KITTY_FONT_CACHE.get(px)
    if hit is not None:
        return hit
    fnt: Any = None
    for candidate in _FONT_CANDIDATES:
        if os.path.isfile(candidate):
            try:
                fnt = ImageFont.truetype(candidate, px)
                break
            except Exception:
                continue
    if fnt is None:
        fnt = ImageFont.load_default()
    _KITTY_FONT_CACHE[px] = fnt
    return fnt


# ---------------------------------------------------------------------------
# Sprite Packs & Premultiplied-Alpha Raster Bank
# ---------------------------------------------------------------------------


def pack_roots() -> list[Path]:
    raw = os.environ.get("BOTTLE_PACKS_DIR", "").strip()
    if raw:
        return [Path(raw).expanduser()]
    home = Path.home()
    return [home / ".config" / "bottle" / "packs", home / ".config" / "bottle-packs", home / ".config" / "goblin-packs"]


def _parse_optional_rgb(val: Any) -> tuple[int, int, int] | None:
    if isinstance(val, list) and len(val) == 3 and all(isinstance(x, (int, float)) for x in val):
        return (clamp_u8(val[0]), clamp_u8(val[1]), clamp_u8(val[2]))
    return None


def discover_packs() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for root in pack_roots():
        if not root.is_dir():
            continue
        for entry in sorted(root.iterdir()):
            if not entry.is_dir() or entry.name in seen_ids:
                continue
            manifest_path = entry / "pack.json"
            if not manifest_path.is_file():
                continue
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                sprites = data.get("sprites")
                if not isinstance(sprites, dict) or not sprites:
                    continue
                raw_outfits = data.get("outfits") if isinstance(data.get("outfits"), dict) else {}
                outfits: dict[str, dict[str, Any]] = {}
                for okey, oval in raw_outfits.items():
                    if isinstance(oval, dict):
                        osprites = {k: v for k, v in (oval.get("sprites") if isinstance(oval.get("sprites"), dict) else oval).items() if isinstance(v, str)}
                        if osprites:
                            outfits[str(okey)] = {
                                "name": str(oval.get("name") or okey),
                                "sprites": osprites,
                                "chroma": _parse_optional_rgb(oval.get("chroma")),
                            }
                # Also auto-discover SillyTavern/PNGTuber-style outfits/<name>/ subfolders
                outfits_dir = entry / "outfits"
                if outfits_dir.is_dir():
                    for odir in sorted(outfits_dir.iterdir()):
                        if not odir.is_dir() or odir.name in outfits:
                            continue
                        osprites = {
                            f.stem.lower(): str(f.relative_to(entry))
                            for f in sorted(odir.iterdir())
                            if f.is_file() and f.suffix.lower() in (".png", ".webp", ".jpg", ".jpeg")
                        }
                        if osprites:
                            outfits[odir.name] = {"name": odir.name, "sprites": osprites, "chroma": None}

                raw_bits = data.get("bits") if isinstance(data.get("bits"), dict) else {}
                bits: dict[str, dict[str, Any]] = {}
                for bkey, bval in raw_bits.items():
                    if isinstance(bval, dict) and isinstance(bval.get("frames"), list):
                        frames = [f for f in bval["frames"] if isinstance(f, str)]
                        if frames:
                            bits[str(bkey)] = {
                                "frames": frames,
                                "fps": float(bval.get("fps") or 2.5),
                                "badge": str(bval.get("badge") or bkey.replace("_", " ").upper()),
                            }

                raw_triggers = data.get("triggers") if isinstance(data.get("triggers"), dict) else {}
                triggers = {str(k).lower(): str(v) for k, v in raw_triggers.items() if isinstance(v, str)}

                seen_ids.add(entry.name)
                found.append(
                    {
                        "id": entry.name,
                        "name": str(data.get("name") or entry.name).strip(),
                        "dir": entry,
                        "sprites": {k: v for k, v in sprites.items() if isinstance(v, str)},
                        "props": {
                            k: v
                            for k, v in (data.get("props") if isinstance(data.get("props"), dict) else {}).items()
                            if isinstance(v, str)
                        },
                        "outfits": outfits,
                        "bits": bits,
                        "triggers": triggers,
                        "chroma": _parse_optional_rgb(data.get("chroma")),
                    }
                )
            except Exception:
                continue
    return found


def resolve_sprite_path(
    pack: dict[str, Any] | None,
    mood: str,
    *,
    blinking: bool = False,
    outfit: str | None = None,
    bit: str | None = None,
    now_s: float = 0.0,
) -> tuple[Path | None, str | None, tuple[int, int, int] | None]:
    """Resolve active sprite path plus optional bit badge & per-outfit chroma override."""
    if not pack:
        return None, None, None
    if bit:
        binfo = (pack.get("bits") or {}).get(bit)
        if isinstance(binfo, dict) and binfo.get("frames"):
            frames = binfo["frames"]
            fps = max(0.2, float(binfo.get("fps") or 2.5))
            idx = int(now_s * fps) % len(frames)
            bp = (pack["dir"] / frames[idx]).resolve()
            if bp.is_file():
                return bp, str(binfo.get("badge") or bit.upper()), None

    if outfit:
        oinfo = (pack.get("outfits") or {}).get(outfit)
        if isinstance(oinfo, dict) and oinfo.get("sprites"):
            ospr = oinfo["sprites"]
            ochroma = oinfo.get("chroma")
            if blinking and mood == "idle" and "blink" in ospr:
                bp = (pack["dir"] / ospr["blink"]).resolve()
                if bp.is_file():
                    return bp, None, ochroma
            target = ospr.get(mood) or ospr.get("idle")
            if target:
                p = (pack["dir"] / target).resolve()
                if p.is_file():
                    return p, None, ochroma

    sprites: dict[str, str] = pack["sprites"]
    if blinking and mood == "idle" and "blink" in sprites:
        bp = (pack["dir"] / sprites["blink"]).resolve()
        if bp.is_file():
            return bp, None, None
    target = sprites.get(mood) or sprites.get("idle")
    if not target:
        return None, None, None
    p = (pack["dir"] / target).resolve()
    return (p if p.is_file() else None), None, None


def resolve_prop_path(pack: dict[str, Any] | None, prop: str | None) -> Path | None:
    if not pack or not prop:
        return None
    target = pack.get("props", {}).get(prop)
    if not isinstance(target, str):
        return None
    p = (pack["dir"] / target).resolve()
    return p if p.is_file() else None


@dataclass
class RasterGrid:
    width: int
    height: int
    rgba: list[tuple[int, int, int, int]]
    contrast_luma: list[float]
    is_rim: list[bool]
    vivid_chroma: tuple[int, int, int]


@dataclass
class RasterBlit:
    raster: RasterGrid
    sx0: int
    sy0: int
    clip_x0: int | None = None
    clip_x1: int | None = None
    clip_y0: int | None = None
    clip_y1: int | None = None


def _flatten_pixels(im: Image.Image) -> list[Any]:
    if hasattr(im, "get_flattened_data"):
        return list(im.get_flattened_data())
    return list(im.getdata())


def _extract_vivid_chroma(im: Image.Image) -> tuple[int, int, int]:
    """Derive a character-agnostic CRT phosphor accent from the sprite's vivid opaque pixels."""
    thumb = im.resize((48, 48), Image.Resampling.BILINEAR)
    px = _flatten_pixels(thumb)
    w_sum = 0.0
    r_acc = g_acc = b_acc = 0.0
    for r, g, b, a in px:
        if a < 96:
            continue
        mx = max(r, g, b)
        mn = min(r, g, b)
        if mx < 45:
            continue
        sat = (mx - mn) / float(mx)
        val = mx / 255.0
        w = (sat * sat + 0.08) * val
        w_sum += w
        r_acc += r * w
        g_acc += g * w
        b_acc += b * w
    if w_sum <= 1e-3:
        return (94, 234, 212)
    mr = int(r_acc / w_sum)
    mg = int(g_acc / w_sum)
    mb = int(b_acc / w_sum)
    return boost_vivid(mr, mg, mb, gain=1.22, floor=135)


class SpriteBank:
    """Caches pack-registered union alpha-bboxes (`a >= 48`) and premultiplied-alpha rasters."""

    def __init__(self) -> None:
        self._raw_img_cache: dict[tuple[str, int], Image.Image] = {}
        self._chroma_cache: dict[tuple[str, int], tuple[int, int, int]] = {}
        self._cropped_cache: dict[tuple[str, int, str, str], Image.Image] = {}
        self._union_bbox_cache: dict[tuple[str, tuple[int, int]], tuple[int, int, int, int]] = {}
        self._raster_cache: dict[tuple[str, int, str, str, int, int, bool], RasterGrid] = {}

    @staticmethod
    def _alpha_bbox(im: Image.Image, threshold: int = ALPHA_BBOX_THRESHOLD) -> tuple[int, int, int, int] | None:
        alpha = im.getchannel("A")
        mask = alpha.point(lambda a: 255 if a >= threshold else 0)
        return mask.getbbox()

    def load_rgba(self, path: Path) -> tuple[Image.Image, int]:
        mt = path.stat().st_mtime_ns
        key = (str(path), mt)
        hit = self._raw_img_cache.get(key)
        if hit is not None:
            return hit, mt
        with Image.open(path) as raw:
            im = ImageOps.exif_transpose(raw).convert("RGBA")
        if len(self._raw_img_cache) > 48:
            self._raw_img_cache.clear()
        self._raw_img_cache[key] = im
        return im, mt

    def get_sprite_chroma(self, path: Path, pack: dict[str, Any] | None = None) -> tuple[int, int, int]:
        if pack and pack.get("chroma") is not None:
            return pack["chroma"]
        im, mt = self.load_rgba(path)
        key = (str(path), mt)
        hit = self._chroma_cache.get(key)
        if hit is not None:
            return hit
        chroma = _extract_vivid_chroma(im)
        self._chroma_cache[key] = chroma
        return chroma

    def get_pack_union_bbox(
        self,
        path: Path,
        img_size: tuple[int, int],
        pack: dict[str, Any] | None,
    ) -> tuple[int, int, int, int]:
        """Union alpha-bbox (`a >= 48`) across all sprites in `pack` sharing `img_size` (0 mood-switch jitter!)."""
        pack_key = str(pack["dir"]) if pack else f"single:{path}"
        ck = (pack_key, img_size)
        hit = self._union_bbox_cache.get(ck)
        if hit is not None:
            return hit

        candidates: list[Path] = [path]
        if pack:
            for rel in pack.get("sprites", {}).values():
                p = (pack["dir"] / rel).resolve()
                if p.is_file() and p not in candidates:
                    candidates.append(p)

        ux0: int | None = None
        uy0: int | None = None
        ux1: int | None = None
        uy1: int | None = None
        for cand in candidates:
            try:
                im, _ = self.load_rgba(cand)
            except Exception:
                continue
            if im.size != img_size:
                continue
            bb = self._alpha_bbox(im)
            if bb is not None:
                x0, y0, x1, y1 = bb
                ux0 = x0 if ux0 is None else min(ux0, x0)
                uy0 = y0 if uy0 is None else min(uy0, y0)
                ux1 = x1 if ux1 is None else max(ux1, x1)
                uy1 = y1 if uy1 is None else max(uy1, y1)

        w, h = img_size
        result = (0, 0, w, h) if (ux0 is None or uy0 is None or ux1 is None or uy1 is None) else (ux0, uy0, ux1, uy1)
        self._union_bbox_cache[ck] = result
        return result

    def get_crop_box(
        self,
        path: Path,
        crop_mode: str,
        img_size: tuple[int, int],
        pack: dict[str, Any] | None,
        *,
        is_prop: bool = False,
    ) -> tuple[int, int, int, int]:
        w, h = img_size
        if is_prop:
            im, _ = self.load_rgba(path)
            bb = self._alpha_bbox(im, threshold=24)
            return bb if bb is not None else (0, 0, w, h)

        ux0, uy0, ux1, uy1 = self.get_pack_union_bbox(path, img_size, pack)
        uw = max(1, ux1 - ux0)
        uh = max(1, uy1 - uy0)
        mx = int(round(uw * 0.02))
        my = int(round(uh * 0.02))

        full_box = (
            max(0, ux0 - mx),
            max(0, uy0 - my),
            min(w, ux1 + mx),
            min(h, uy1 + my),
        )
        # Portrait sprites (`uh > uw * 1.12`) support close-up `bust` (full width x top 60%) and `tight` (72% x 42%)
        if uh <= int(uw * 1.12):
            return full_box

        if crop_mode == "bust":
            return (
                max(0, ux0 - mx),
                max(0, uy0 - my),
                min(w, ux1 + mx),
                min(h, max(uy0 + 1, uy0 + int(round(uh * 0.60)))),
            )
        if crop_mode == "tight":
            cx = (ux0 + ux1) * 0.5
            tw = max(4, int(round(uw * 0.72)))
            tx0 = max(0, int(round(cx - tw * 0.5)))
            tx1 = min(w, int(round(cx + tw * 0.5)))
            ty0 = max(0, uy0 - my)
            ty1 = min(h, max(uy0 + 1, uy0 + int(round(uh * 0.42))))
            return (tx0, ty0, max(tx0 + 1, tx1), max(ty0 + 1, ty1))
        return full_box

    def load_cropped(
        self,
        path: Path,
        crop_mode: str,
        pack: dict[str, Any] | None,
        *,
        is_prop: bool = False,
    ) -> tuple[Image.Image, int]:
        im, mt = self.load_rgba(path)
        pack_id = str(pack["dir"]) if (pack and not is_prop) else ("prop" if is_prop else "single")
        ck = (str(path), mt, pack_id, crop_mode)
        hit = self._cropped_cache.get(ck)
        if hit is not None:
            return hit, mt
        box = self.get_crop_box(path, crop_mode, im.size, pack, is_prop=is_prop)
        cropped = im.crop(box)
        if len(self._cropped_cache) > 64:
            self._cropped_cache.clear()
        self._cropped_cache[ck] = cropped
        return cropped, mt

    def get_raster(
        self,
        path: Path,
        crop_mode: str,
        max_w: int,
        max_h: int,
        sub_aspect: float,
        pack: dict[str, Any] | None,
        *,
        is_prop: bool = False,
    ) -> RasterGrid:
        max_w = max(8, max_w)
        max_h = max(8, max_h)
        src, mt = self.load_cropped(path, crop_mode, pack, is_prop=is_prop)
        sw, sh = src.size
        # Compensate horizontal subpixel count by `sub_aspect = (cell_h / cell_w) / 2.0` for true 1:1 proportions
        eff_sw = sw * sub_aspect
        eff_sh = float(sh)
        scale = min(max_w / max(1.0, eff_sw), max_h / max(1.0, eff_sh))
        tw = max(4, int(round(eff_sw * scale)))
        th = max(4, int(round(eff_sh * scale)))

        pack_id = str(pack["dir"]) if (pack and not is_prop) else ("prop" if is_prop else "single")
        ck = (str(path), mt, pack_id, crop_mode, tw, th, is_prop)
        hit = self._raster_cache.get(ck)
        if hit is not None:
            return hit

        # Premultiplied RGBa Lanczos downscale eliminates white/dark PNG alpha-matte halos!
        scaled = src.convert("RGBa").resize((tw, th), Image.Resampling.LANCZOS).convert("RGBA")
        rgb_vivid = ImageEnhance.Color(scaled.convert("RGB")).enhance(1.08 if is_prop else 1.12)
        rgb_sharp = ImageEnhance.Sharpness(rgb_vivid).enhance(1.25 if is_prop else 1.30)
        alpha_ch = scaled.getchannel("A")

        # High-pass local unsharp luminance map (`0.72` gain for character sprites) carves crisp eyes & lineart
        gray = rgb_sharp.convert("L")
        blurred = gray.filter(ImageFilter.GaussianBlur(radius=1.15))

        rgb_data = _flatten_pixels(rgb_sharp)
        a_data = _flatten_pixels(alpha_ch)
        g_data = _flatten_pixels(gray)
        b_data = _flatten_pixels(blurred)

        n = tw * th
        rgba: list[tuple[int, int, int, int]] = [(0, 0, 0, 0)] * n
        cluma: list[float] = [0.0] * n
        opaque_mask: list[bool] = [False] * n
        unsharp_gain = 1.15 if is_prop else 0.72
        alpha_cut = 40 if is_prop else ALPHA_OPAQUE_THRESHOLD

        for idx in range(n):
            a = a_data[idx]
            r, g, b = rgb_data[idx]
            rgba[idx] = (r, g, b, a)
            if a >= alpha_cut:
                opaque_mask[idx] = True
                lum = g_data[idx] / 255.0
                diff = (g_data[idx] - b_data[idx]) / 255.0
                adj = lum + diff * unsharp_gain
                cluma[idx] = 0.0 if adj < 0.0 else (1.0 if adj > 1.0 else adj)

        is_rim: list[bool] = [False] * n
        if not is_prop:
            for y in range(th):
                row_off = y * tw
                for x in range(tw):
                    idx = row_off + x
                    if not opaque_mask[idx]:
                        continue
                    if (
                        x == 0
                        or x == tw - 1
                        or y == 0
                        or y == th - 1
                        or not opaque_mask[idx - 1]
                        or not opaque_mask[idx + 1]
                        or not opaque_mask[idx - tw]
                        or not opaque_mask[idx + tw]
                    ):
                        is_rim[idx] = True

        chroma = self.get_sprite_chroma(path, pack)
        grid = RasterGrid(
            width=tw,
            height=th,
            rgba=rgba,
            contrast_luma=cluma,
            is_rim=is_rim,
            vivid_chroma=chroma,
        )
        if len(self._raster_cache) > 96:
            self._raster_cache.clear()
        self._raster_cache[ck] = grid
        return grid


# ---------------------------------------------------------------------------
# Glass Cylinder Shading, Viewport Compositors & Kitty HD Renderer
# ---------------------------------------------------------------------------


def glass_bg_color(
    x: int,
    y: int,
    vp_rows: int,
    jar_left: int,
    jar_right: int,
    chroma: tuple[int, int, int],
) -> tuple[int, int, int]:
    """Subtle deep CRT glass cylinder shading inside the bottle rails, dark obsidian outside."""
    if x <= jar_left or x >= jar_right:
        return (7, 9, 14)
    span = max(1, jar_right - jar_left)
    nx = abs((x - jar_left) / span - 0.5) * 2.0
    ny = y / max(1, vp_rows - 1)
    rim_glow = (1.0 - nx) * 0.04 + (nx**3) * 0.09
    floor_glow = (ny**2.4) * 0.13
    tint = rim_glow + floor_glow
    return (
        clamp_u8(11 + chroma[0] * tint),
        clamp_u8(15 + chroma[1] * tint),
        clamp_u8(23 + chroma[2] * tint),
    )


def jar_rail_cell(
    y: int,
    vp_rows: int,
    chroma: tuple[int, int, int],
    t_anim: float,
    is_left: bool,
) -> tuple[str, tuple[int, int, int]]:
    if y == 0:
        return ("╭" if is_left else "╮", lerp_rgb(chroma, (210, 235, 255), 0.35))
    if y == vp_rows - 1:
        return ("╰" if is_left else "╯", lerp_rgb(chroma, (180, 210, 240), 0.25))
    pulse = 0.62 + 0.38 * math.sin(y * 0.22 - t_anim * 2.6 + (0.0 if is_left else 1.4))
    fg = (
        clamp_u8(chroma[0] * pulse * 0.85 + 32),
        clamp_u8(chroma[1] * pulse * 0.85 + 38),
        clamp_u8(chroma[2] * pulse * 0.85 + 48),
    )
    return ("│", fg)


def sample_blits_pixel(
    blits: list[RasterBlit],
    gx: int,
    gy: int,
    alpha_min: int,
) -> tuple[int, int, int, int, float, bool] | None:
    for bl in reversed(blits):
        if bl.clip_x0 is not None and gx < bl.clip_x0:
            continue
        if bl.clip_x1 is not None and gx >= bl.clip_x1:
            continue
        if bl.clip_y0 is not None and gy < bl.clip_y0:
            continue
        if bl.clip_y1 is not None and gy >= bl.clip_y1:
            continue
        px = gx - bl.sx0
        py = gy - bl.sy0
        rg = bl.raster
        if 0 <= px < rg.width and 0 <= py < rg.height:
            idx = py * rg.width + px
            r, g, b, a = rg.rgba[idx]
            if a >= alpha_min:
                return (r, g, b, a, rg.contrast_luma[idx], rg.is_rim[idx])
    return None


def build_thought_bubble_box(
    bubble: str,
    cols: int,
    vp_rows: int,
    center_x: int,
    jar_left: int,
    jar_right: int,
) -> tuple[int, int, list[str]] | None:
    if not bubble or vp_rows < 7 or cols < 18:
        return None
    inner_left = max(1, jar_left + 1)
    inner_right = min(cols - 2, jar_right - 1)
    avail_w = inner_right - inner_left + 1
    if avail_w < 12:
        inner_left = 1
        inner_right = cols - 2
        avail_w = max(12, inner_right - inner_left + 1)
    max_box_w = min(avail_w, avail_w if cols < 54 else min(42, avail_w))
    inner_w = max(8, max_box_w - 4)
    max_lines = 2 if vp_rows >= 11 else 1
    wrapped = wrap_cell_safe_lines(f".. {bubble}", inner_w, max_lines)
    if not wrapped:
        return None
    content_w = max(display_width(ln) for ln in wrapped)
    tb_w = min(max_box_w, content_w + 4)
    max_tb_x = max(inner_left, inner_right - tb_w + 1)
    tb_x = max(inner_left, min(max_tb_x, (center_x + 2) if cols >= 54 else (center_x - tb_w // 2)))
    tb_y = 1
    box_rows = ["╭" + "─" * (tb_w - 2) + "╮"]
    for ln in wrapped:
        pad = " " * max(0, (tb_w - 4) - display_width(ln))
        box_rows.append(f"│ {ln}{pad} │")
    box_rows.append("╰" + "─" * (tb_w - 2) + "╯")
    return tb_x, tb_y, box_rows


def render_viewport_braille(
    cols: int,
    vp_rows: int,
    blits: list[RasterBlit],
    jar_left: int,
    jar_right: int,
    rail_chroma: tuple[int, int, int],
    sprite_chroma: tuple[int, int, int],
    overlay_cells: dict[tuple[int, int], tuple[str, tuple[int, int, int]]],
    t_anim: float,
) -> list[str]:
    rows_out: list[str] = []
    glass_chroma = lerp_rgb(sprite_chroma, rail_chroma, 0.45)

    for cy in range(vp_rows):
        row_buf: list[str] = []
        last_fg: tuple[int, int, int] | None = None
        last_bg: tuple[int, int, int] | None = None
        scan = 1.0 if (cy % 2 == 0) else 0.91

        for cx in range(cols):
            raw_bg = glass_bg_color(cx, cy, vp_rows, jar_left, jar_right, glass_chroma)
            bg = (raw_bg[0] * 2 // 3, raw_bg[1] * 3 // 4, raw_bg[2] * 2 // 3)

            if cx == jar_left or cx == jar_right:
                ch, fg = jar_rail_cell(cy, vp_rows, rail_chroma, t_anim, cx == jar_left)
                if fg != last_fg:
                    row_buf.append(f"\x1b[38;2;{fg[0]};{fg[1]};{fg[2]}m")
                    last_fg = fg
                if bg != last_bg:
                    row_buf.append(f"\x1b[48;2;{bg[0]};{bg[1]};{bg[2]}m")
                    last_bg = bg
                row_buf.append(ch)
                continue

            ov = overlay_cells.get((cx, cy))
            if ov is not None:
                ch, fg = ov
                if fg != last_fg:
                    row_buf.append(f"\x1b[38;2;{fg[0]};{fg[1]};{fg[2]}m")
                    last_fg = fg
                if bg != last_bg:
                    row_buf.append(f"\x1b[48;2;{bg[0]};{bg[1]};{bg[2]}m")
                    last_bg = bg
                row_buf.append(ch)
                continue

            mask = 0
            r_sum = g_sum = b_sum = lit_count = 0
            opaque_count = op_r = op_g = op_b = 0
            gx0 = cx * 2
            gy0 = cy * 4

            any_overlap = False
            for bl in blits:
                if (
                    gx0 + 1 >= bl.sx0
                    and gx0 < bl.sx0 + bl.raster.width
                    and gy0 + 3 >= bl.sy0
                    and gy0 < bl.sy0 + bl.raster.height
                ):
                    any_overlap = True
                    break

            if any_overlap:
                for dy in range(4):
                    gy = gy0 + dy
                    bayer_row = BAYER_2X4[dy]
                    bits_row = BRAILLE_BITS[dy]
                    for dx in range(2):
                        gx = gx0 + dx
                        sample = sample_blits_pixel(blits, gx, gy, ALPHA_OPAQUE_THRESHOLD)
                        if sample is None:
                            continue
                        r, g, b, _a, lum, rim = sample
                        opaque_count += 1
                        op_r += r
                        op_g += g
                        op_b += b
                        if rim or lum >= bayer_row[dx]:
                            mask |= bits_row[dx]
                            r_sum += r
                            g_sum += g
                            b_sum += b
                            lit_count += 1

            if mask != 0:
                ch = chr(0x2800 + mask)
                mr = r_sum // max(1, lit_count)
                mg = g_sum // max(1, lit_count)
                mb = b_sum // max(1, lit_count)
                vr, vg, vb = boost_vivid(mr, mg, mb, gain=1.24, floor=64)
                fg = (
                    clamp_u8((vr * 0.76 + sprite_chroma[0] * 0.24) * scan),
                    clamp_u8((vg * 0.76 + sprite_chroma[1] * 0.24) * scan),
                    clamp_u8((vb * 0.76 + sprite_chroma[2] * 0.24) * scan),
                )
            elif opaque_count > 0:
                # Carve solid dark interior silhouette (eyes, dark clothes) over ambient glass glow
                ch = " "
                fg = last_fg or bg
                ar, ag, ab = op_r // opaque_count, op_g // opaque_count, op_b // opaque_count
                bg = (
                    clamp_u8(bg[0] * 0.55 + ar * 0.25),
                    clamp_u8(bg[1] * 0.55 + ag * 0.25),
                    clamp_u8(bg[2] * 0.55 + ab * 0.25),
                )
            else:
                ch = " "
                fg = last_fg or bg

            if ch != " " and fg != last_fg:
                row_buf.append(f"\x1b[38;2;{fg[0]};{fg[1]};{fg[2]}m")
                last_fg = fg
            if bg != last_bg:
                row_buf.append(f"\x1b[48;2;{bg[0]};{bg[1]};{bg[2]}m")
                last_bg = bg
            row_buf.append(ch)

        row_buf.append(RST)
        rows_out.append("".join(row_buf))
    return rows_out


def render_viewport_halfblock(
    cols: int,
    vp_rows: int,
    blits: list[RasterBlit],
    jar_left: int,
    jar_right: int,
    rail_chroma: tuple[int, int, int],
    sprite_chroma: tuple[int, int, int],
    overlay_cells: dict[tuple[int, int], tuple[str, tuple[int, int, int]]],
    t_anim: float,
) -> list[str]:
    rows_out: list[str] = []
    glass_chroma = lerp_rgb(sprite_chroma, rail_chroma, 0.45)

    for cy in range(vp_rows):
        row_buf: list[str] = []
        last_fg: tuple[int, int, int] | None = None
        last_bg: tuple[int, int, int] | None = None
        gy_top = cy * 2
        gy_bot = gy_top + 1

        for cx in range(cols):
            bg = glass_bg_color(cx, cy, vp_rows, jar_left, jar_right, glass_chroma)

            if cx == jar_left or cx == jar_right:
                ch, fg = jar_rail_cell(cy, vp_rows, rail_chroma, t_anim, cx == jar_left)
                if fg != last_fg:
                    row_buf.append(f"\x1b[38;2;{fg[0]};{fg[1]};{fg[2]}m")
                    last_fg = fg
                if bg != last_bg:
                    row_buf.append(f"\x1b[48;2;{bg[0]};{bg[1]};{bg[2]}m")
                    last_bg = bg
                row_buf.append(ch)
                continue

            ov = overlay_cells.get((cx, cy))
            if ov is not None:
                ch, fg = ov
                if fg != last_fg:
                    row_buf.append(f"\x1b[38;2;{fg[0]};{fg[1]};{fg[2]}m")
                    last_fg = fg
                if bg != last_bg:
                    row_buf.append(f"\x1b[48;2;{bg[0]};{bg[1]};{bg[2]}m")
                    last_bg = bg
                row_buf.append(ch)
                continue

            top_hit = bot_hit = False
            top_rgb = bot_rgb = bg

            s_top = sample_blits_pixel(blits, cx, gy_top, 42)
            if s_top is not None:
                r, g, b, a, _, _ = s_top
                top_hit = True
                af = a / 255.0
                top_rgb = (
                    clamp_u8(r * af + bg[0] * (1.0 - af)),
                    clamp_u8(g * af + bg[1] * (1.0 - af)),
                    clamp_u8(b * af + bg[2] * (1.0 - af)),
                )
            s_bot = sample_blits_pixel(blits, cx, gy_bot, 42)
            if s_bot is not None:
                r, g, b, a, _, _ = s_bot
                bot_hit = True
                af = a / 255.0
                bot_rgb = (
                    clamp_u8(r * af + bg[0] * (1.0 - af)),
                    clamp_u8(g * af + bg[1] * (1.0 - af)),
                    clamp_u8(b * af + bg[2] * (1.0 - af)),
                )

            if top_hit and bot_hit:
                ch, fg, cell_bg = "▀", top_rgb, bot_rgb
            elif top_hit:
                ch, fg, cell_bg = "▀", top_rgb, bg
            elif bot_hit:
                ch, fg, cell_bg = "▄", bot_rgb, bg
            else:
                ch, fg, cell_bg = " ", last_fg or bg, bg

            if ch != " " and fg != last_fg:
                row_buf.append(f"\x1b[38;2;{fg[0]};{fg[1]};{fg[2]}m")
                last_fg = fg
            if cell_bg != last_bg:
                row_buf.append(f"\x1b[48;2;{cell_bg[0]};{cell_bg[1]};{cell_bg[2]}m")
                last_bg = cell_bg
            row_buf.append(ch)

        row_buf.append(RST)
        rows_out.append("".join(row_buf))
    return rows_out


def render_viewport_ascii_pack(
    cols: int,
    vp_rows: int,
    blits: list[RasterBlit],
    jar_left: int,
    jar_right: int,
    rail_chroma: tuple[int, int, int],
    sprite_chroma: tuple[int, int, int],
    overlay_cells: dict[tuple[int, int], tuple[str, tuple[int, int, int]]],
    t_anim: float,
) -> list[str]:
    ramp_max = len(ASCII_RAMP) - 1
    rows_out: list[str] = []
    glass_chroma = lerp_rgb(sprite_chroma, rail_chroma, 0.45)

    for cy in range(vp_rows):
        row_buf: list[str] = []
        last_fg: tuple[int, int, int] | None = None
        last_bg: tuple[int, int, int] | None = None
        gy0 = cy * 2
        gy1 = gy0 + 1

        for cx in range(cols):
            bg = glass_bg_color(cx, cy, vp_rows, jar_left, jar_right, glass_chroma)

            if cx == jar_left or cx == jar_right:
                ch, fg = jar_rail_cell(cy, vp_rows, rail_chroma, t_anim, cx == jar_left)
                if fg != last_fg:
                    row_buf.append(f"\x1b[38;2;{fg[0]};{fg[1]};{fg[2]}m")
                    last_fg = fg
                if bg != last_bg:
                    row_buf.append(f"\x1b[48;2;{bg[0]};{bg[1]};{bg[2]}m")
                    last_bg = bg
                row_buf.append(ch)
                continue

            ov = overlay_cells.get((cx, cy))
            if ov is not None:
                ch, fg = ov
                if fg != last_fg:
                    row_buf.append(f"\x1b[38;2;{fg[0]};{fg[1]};{fg[2]}m")
                    last_fg = fg
                if bg != last_bg:
                    row_buf.append(f"\x1b[48;2;{bg[0]};{bg[1]};{bg[2]}m")
                    last_bg = bg
                row_buf.append(ch)
                continue

            samples = r_acc = g_acc = b_acc = 0
            lum_acc = 0.0
            rim_hit = top_on = bot_on = False

            s0 = sample_blits_pixel(blits, cx, gy0, ALPHA_OPAQUE_THRESHOLD)
            if s0 is not None:
                r, g, b, _a, lum, rim = s0
                samples += 1
                top_on = True
                r_acc += r
                g_acc += g
                b_acc += b
                lum_acc += lum
                rim_hit = rim_hit or rim
            s1 = sample_blits_pixel(blits, cx, gy1, ALPHA_OPAQUE_THRESHOLD)
            if s1 is not None:
                r, g, b, _a, lum, rim = s1
                samples += 1
                bot_on = True
                r_acc += r
                g_acc += g
                b_acc += b
                lum_acc += lum
                rim_hit = rim_hit or rim

            if samples > 0:
                mr, mg, mb = r_acc // samples, g_acc // samples, b_acc // samples
                lum = lum_acc / samples
                if top_on and not bot_on:
                    ch = "^" if lum < 0.45 else '"'
                elif bot_on and not top_on:
                    ch = "_" if lum < 0.45 else "m"
                elif rim_hit and lum < 0.22:
                    ch = ":"
                else:
                    eff_lum = max(0.13, lum)
                    ridx = min(ramp_max, max(1, int(round(eff_lum * ramp_max))))
                    ch = ASCII_RAMP[ridx]
                fg = boost_vivid(mr, mg, mb, gain=1.26, floor=78)
            else:
                ch, fg = " ", last_fg or bg

            if ch != " " and fg != last_fg:
                row_buf.append(f"\x1b[38;2;{fg[0]};{fg[1]};{fg[2]}m")
                last_fg = fg
            if bg != last_bg:
                row_buf.append(f"\x1b[48;2;{bg[0]};{bg[1]};{bg[2]}m")
                last_bg = bg
            row_buf.append(ch)

        row_buf.append(RST)
        rows_out.append("".join(row_buf))
    return rows_out


def ascii_builtin_mascot(mood: str, tick: int) -> list[str]:
    blink = (tick % 18 == 0) and mood != "failed"
    bounce = mood in ("tools", "compacting") and (tick % 4 < 2)
    spin = ("◐", "◓", "◑", "◒")[tick % 4]
    zzz = "z Z" if (tick % 8) < 4 else " Zz"
    sparks = "✦   ✧" if (tick % 4 < 2) else "✧   ✦"
    smoke = "∿ ∿" if (tick % 4 < 2) else " ∿ "

    eyes = (
        "X   X"
        if mood == "failed"
        else "-   -"
        if blink
        else "◔   ◔"
        if mood == "thinking"
        else "◉   ◉"
        if mood == "tools"
        else ">   <"
        if mood == "compacting"
        else "●   ●"
    )
    mouth = {
        "idle": "╰─╯",
        "thinking": " ◡ ",
        "tools": "▀▄▀",
        "compacting": "﹏﹏",
        "failed": "╭─╮",
        "stopped": "───",
    }.get(mood, "╰─╯")
    prop = {
        "thinking": f"  {spin}",
        "idle": zzz,
        "failed": smoke,
        "tools": sparks,
        "compacting": "[▤]",
    }.get(mood, "   ")
    ear_l = "◢" if mood in ("failed", "stopped") else "◥"
    ear_r = "◣" if mood in ("failed", "stopped") else "◤"
    lines = [
        f"       ╭─────╮   {prop}",
        f"     {ear_l}─┤ {eyes} ├─{ear_r}",
        f"       │  {mouth}  │",
        "      ╭┴─────┴╮",
        "     ╭┤ ⌨⌨⌨⌨⌨ ├╮" if mood == "tools" else "     ╭┤  ╲ ╱  ├╮",
    ]
    if bounce:
        lines.insert(0, "")
    return lines


def render_viewport_builtin_ascii(
    cols: int,
    vp_rows: int,
    mood: str,
    tick: int,
    jar_left: int,
    jar_right: int,
    rail_chroma: tuple[int, int, int],
    overlay_cells: dict[tuple[int, int], tuple[str, tuple[int, int, int]]],
    t_anim: float,
) -> list[str]:
    art = ascii_builtin_mascot(mood, tick)
    art_y0 = max(1, (vp_rows - len(art)) // 2)
    mascot_cells: dict[tuple[int, int], tuple[str, tuple[int, int, int]]] = {}
    mascot_fg = lerp_rgb((120, 215, 130), rail_chroma, 0.35)
    for dy, line in enumerate(art):
        cy = art_y0 + dy
        if cy >= vp_rows - 1:
            break
        x0 = max(jar_left + 1, (cols - display_width(line)) // 2)
        cx = x0
        for ch in line:
            w = char_display_width(ch)
            if w == 1 and ch != " " and jar_left < cx < jar_right:
                mascot_cells[(cx, cy)] = (ch, mascot_fg)
            cx += max(1, w)

    merged = dict(mascot_cells)
    merged.update(overlay_cells)
    return render_viewport_braille(
        cols=cols,
        vp_rows=vp_rows,
        blits=[],
        jar_left=jar_left,
        jar_right=jar_right,
        rail_chroma=rail_chroma,
        sprite_chroma=rail_chroma,
        overlay_cells=merged,
        t_anim=t_anim,
    )


def render_viewport_kitty(
    bank: SpriteBank,
    cache: dict[str, Any],
    *,
    geom: TermGeometry,
    vp_rows: int,
    vp_top_row: int,
    sprite_path: Path,
    pack: dict[str, Any] | None,
    crop_mode: str,
    rail_chroma: tuple[int, int, int],
    sprite_chroma: tuple[int, int, int],
    pip_path: Path | None,
    pip_name: str | None,
    bubble: str,
    ticker_left: str,
    ticker_right: str,
    hotkey_hint: str,
    show_help: bool,
    once: bool,
) -> tuple[list[str], str]:
    """Composite crisp Retina-aspect PNG and emit Kitty Graphics APC chunks only when state changes."""
    cols = geom.cols
    active_rows = max(4, vp_rows)
    sp_mtime = sprite_path.stat().st_mtime_ns
    pip_mtime = pip_path.stat().st_mtime_ns if pip_path is not None else 0

    frame_key = (
        cols,
        active_rows,
        vp_top_row,
        round(geom.cell_aspect, 3),
        str(sprite_path),
        sp_mtime,
        crop_mode,
        rail_chroma,
        sprite_chroma,
        str(pip_path) if pip_path else None,
        pip_mtime,
        pip_name,
        bubble,
        ticker_left,
        ticker_right,
        hotkey_hint,
        show_help,
    )
    if not once and cache.get("kitty_on_screen") and cache.get("kitty_key") == frame_key:
        return ["__SKIP_ROW__"] * active_rows, ""

    # Match physical terminal pixel dimensions via TIOCGWINSZ so Kitty never stretches aspect ratio!
    raw_w = cols * geom.cell_px_w
    raw_h = active_rows * geom.cell_px_h
    max_scale = min(1.0, 1280.0 / max(1.0, raw_w), 1440.0 / max(1.0, raw_h))
    min_scale = max(1.0, 260.0 / max(1.0, raw_w), 220.0 / max(1.0, raw_h))
    px_scale = max_scale if max_scale < 1.0 else min_scale
    cw = max(120, int(round(raw_w * px_scale)))
    ch = max(120, int(round(raw_h * px_scale)))

    canvas = Image.new("RGBA", (cw, ch), (8, 11, 18, 255))
    draw = ImageDraw.Draw(canvas)

    pad_x = 6 if cols <= 52 else max(14, int(cw * 0.05))
    glass_tint = lerp_rgb(sprite_chroma, rail_chroma, 0.45)
    border_rgb = (
        clamp_u8(rail_chroma[0] * 0.78 + 30),
        clamp_u8(rail_chroma[1] * 0.78 + 35),
        clamp_u8(rail_chroma[2] * 0.78 + 45),
        225,
    )
    fill_rgb = (
        clamp_u8(10 + glass_tint[0] * 0.06),
        clamp_u8(14 + glass_tint[1] * 0.06),
        clamp_u8(22 + glass_tint[2] * 0.06),
        255,
    )
    draw.rounded_rectangle([pad_x, 4, cw - pad_x - 1, ch - 5], radius=16, fill=fill_rgb, outline=border_rgb, width=2)

    inner_w = max(64, cw - pad_x * 2 - 16)
    top_inset = 10

    # Optional HD Polaroid PiP card in upper third
    if pip_path is not None and active_rows >= 12:
        pip_im, _ = bank.load_cropped(pip_path, "full", pack, is_prop=True)
        pol_h = max(64, int(ch * 0.34))
        pol_w = min(inner_w - 12, max(96, int(pol_h * 1.35)))
        px0 = (cw - pol_w) // 2
        py0 = 10
        draw.rounded_rectangle(
            [px0, py0, px0 + pol_w, py0 + pol_h],
            radius=10,
            fill=(14, 20, 30, 242),
            outline=(235, 242, 255, 235),
            width=2,
        )
        f_pol = get_kitty_font(max(11, min(15, cw // 38)))
        chin_h = max(18, int(pol_h * 0.22))
        pip_fit = ImageOps.contain(pip_im, (pol_w - 16, max(28, pol_h - chin_h - 10)), Image.Resampling.LANCZOS)
        canvas.alpha_composite(
            pip_fit,
            (px0 + (pol_w - pip_fit.width) // 2, py0 + 6 + (pol_h - chin_h - 10 - pip_fit.height) // 2),
        )
        draw = ImageDraw.Draw(canvas)
        lbl = cell_safe_text(pip_name or "prop")[:28]
        bb = draw.textbbox((0, 0), lbl, font=f_pol)
        draw.text(
            (px0 + max(8, (pol_w - (bb[2] - bb[0])) // 2), py0 + pol_h - chin_h + 2),
            lbl,
            fill=(220, 236, 255, 255),
            font=f_pol,
        )
        top_inset = py0 + pol_h + 8

    eff_crop = "bust" if (pip_path is not None and crop_mode == "full") else crop_mode
    sp_src, _ = bank.load_cropped(sprite_path, eff_crop, pack)
    avail_h = max(64, ch - top_inset - 8)
    sp_fit = ImageOps.contain(sp_src, (inner_w, avail_h), Image.Resampling.LANCZOS)
    sx = (cw - sp_fit.width) // 2
    # Bottom-anchor close-up bust/tight crops cleanly to the glass base; center full-body framing
    if eff_crop in ("bust", "tight"):
        sy = max(top_inset, ch - 7 - sp_fit.height)
    else:
        sy = top_inset + (avail_h - sp_fit.height) // 2
    canvas.alpha_composite(sp_fit, (sx, sy))
    draw = ImageDraw.Draw(canvas)

    if bubble and not show_help:
        f_th = get_kitty_font(max(11, min(16, cw // 38)))
        clean_b = cell_safe_text(bubble)
        max_px = max(90, inner_w - 28)
        th_lines: list[str] = []
        cur = ""
        trunc = False
        for tok in clean_b.split():
            cand = f"{cur} {tok}".strip() if cur else tok
            bb = draw.textbbox((0, 0), cand, font=f_th)
            if (bb[2] - bb[0]) <= max_px or not cur:
                cur = cand
            else:
                th_lines.append(cur)
                cur = tok
                if len(th_lines) >= 2:
                    trunc = True
                    break
        if not trunc and cur and len(th_lines) < 2:
            th_lines.append(cur)
        elif cur and len(th_lines) >= 2:
            trunc = True
        if trunc and th_lines:
            last = th_lines[-1]
            while len(last) > 4 and draw.textbbox((0, 0), f"{last}...", font=f_th)[2] > max_px:
                last = last[:-1].rstrip()
            th_lines[-1] = f"{last}..."
        if th_lines:
            widths = [draw.textbbox((0, 0), ln, font=f_th)[2] - draw.textbbox((0, 0), ln, font=f_th)[0] for ln in th_lines]
            tw_b = min(inner_w, max(widths) + 26)
            line_h = max(14, min(20, cw // 32))
            th_b = len(th_lines) * line_h + 16
            bx0 = max(pad_x + 8, cw - pad_x - tw_b - 10)
            by0 = max(12, top_inset + 2)
            draw.rounded_rectangle(
                [bx0, by0, bx0 + tw_b, by0 + th_b],
                radius=13,
                fill=(12, 22, 34, 238),
                outline=(rail_chroma[0], rail_chroma[1], rail_chroma[2], 255),
                width=2,
            )
            for li, ln in enumerate(th_lines):
                draw.text((bx0 + 13, by0 + 8 + li * line_h), ln, fill=(238, 248, 255, 255), font=f_th)

    # Zero-jitter translucent bottom ticker / HUD bar composited inside fixed-height Kitty canvas
    if (ticker_left or hotkey_hint) and not show_help:
        f_tk = get_kitty_font(max(11, min(15, cw // 40)))
        rows_tk: list[tuple[str, str, tuple[int, int, int, int]]] = []
        if ticker_left:
            rows_tk.append((cell_safe_text(ticker_left), cell_safe_text(ticker_right), (235, 245, 255, 255)))
        if hotkey_hint:
            rows_tk.append((cell_safe_text(hotkey_hint), "", (160, 182, 208, 255)))
        lh_tk = max(15, min(20, cw // 34))
        bh_tk = len(rows_tk) * lh_tk + 12
        by_tk = max(12, ch - bh_tk - 10)
        bx_l = pad_x + 8
        bx_r = cw - pad_x - 8
        draw.rounded_rectangle(
            [bx_l, by_tk, bx_r, by_tk + bh_tk],
            radius=9,
            fill=(10, 15, 24, 232),
            outline=border_rgb,
            width=1,
        )
        max_tw = max(40, bx_r - bx_l - 20)
        for ri, (l_txt, r_txt, col_tk) in enumerate(rows_tk):
            ry_t = by_tk + 6 + ri * lh_tk
            r_w = (draw.textbbox((0, 0), r_txt, font=f_tk)[2] + 12) if r_txt else 0
            fit_l = l_txt
            while len(fit_l) > 4 and draw.textbbox((0, 0), fit_l, font=f_tk)[2] > (max_tw - r_w):
                fit_l = fit_l[:-2].rstrip() + ".."
            draw.text((bx_l + 10, ry_t), fit_l, fill=col_tk, font=f_tk)
            if r_txt and r_w < max_tw // 2:
                rw_exact = draw.textbbox((0, 0), r_txt, font=f_tk)[2]
                draw.text((bx_r - 10 - rw_exact, ry_t), r_txt, fill=(158, 178, 204, 255), font=f_tk)

    if show_help:
        f_hlp = get_kitty_font(max(11, min(16, cw // 34)))
        line_h = max(15, min(21, (ch - 36) // max(1, len(HELP_OVERLAY_LINES) + 1)))
        max_wh = max(draw.textbbox((0, 0), ln, font=f_hlp)[2] for ln in HELP_OVERLAY_LINES)
        card_w = min(cw - 20, max_wh + 26)
        card_h = min(ch - 20, len(HELP_OVERLAY_LINES) * line_h + 18)
        hx0 = max(8, (cw - card_w) // 2)
        hy0 = max(8, (ch - card_h) // 2)
        draw.rounded_rectangle(
            [hx0, hy0, hx0 + card_w, hy0 + card_h],
            radius=12,
            fill=(10, 16, 26, 246),
            outline=(rail_chroma[0], rail_chroma[1], rail_chroma[2], 255),
            width=2,
        )
        for dy, hline in enumerate(HELP_OVERLAY_LINES):
            ly = hy0 + 9 + dy * line_h
            if ly + line_h > hy0 + card_h - 4:
                break
            col_h = (
                (rail_chroma[0], rail_chroma[1], rail_chroma[2], 255)
                if dy in (0, len(HELP_OVERLAY_LINES) - 1)
                else (232, 242, 255, 255)
            )
            draw.text((hx0 + 13, ly), hline, fill=col_h, font=f_hlp)

    buf = io.BytesIO()
    canvas.convert("RGB").save(buf, format="PNG", compress_level=2)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    chunks: list[str] = [] if once else [f"\x1b[{vp_top_row};1H"]
    c_flag = "" if once else ",C=1,z=2"
    step = 4096
    for off in range(0, len(b64), step):
        part = b64[off : off + step]
        more = 1 if (off + step < len(b64)) else 0
        if off == 0:
            chunks.append(f"\x1b_Ga=T,f=100,q=2,i=1,p=1{c_flag},c={cols},r={active_rows},m={more};{part}\x1b\\")
        else:
            chunks.append(f"\x1b_Gm={more};{part}\x1b\\")

    blank_line = "\x1b[48;2;8;11;18m" + (" " * cols) + RST
    cache["kitty_key"] = frame_key
    cache["kitty_on_screen"] = True
    return ([] if once else [blank_line] * active_rows), "".join(chunks)


# ---------------------------------------------------------------------------
# Full Frame Orchestrator
# ---------------------------------------------------------------------------


def resolve_auto_crop(
    cam: str,
    vp_rows: int,
    inner_cols: int,
    cell_aspect: float,
    cache: dict[str, Any],
) -> tuple[str, str]:
    """Resolve `cam` ('auto'|'bust'|'tight'|'full') with aspect-ratio hysteresis on resize."""
    if cam in ("bust", "tight", "full"):
        return cam, cam.upper()

    # Normalize aspect ratio to a standard 1:2 cell grid so tall vertical panes switch to FULL bottle
    norm_aspect = (vp_rows * (cell_aspect / 2.0)) / max(1, inner_cols)
    prev = cache.get("auto_crop_target")
    if prev is None:
        target = "full" if norm_aspect >= 0.88 else "bust"
    elif norm_aspect >= 0.92:
        target = "full"
    elif norm_aspect <= 0.84:
        target = "bust"
    else:
        target = prev
    cache["auto_crop_target"] = target
    return target, f"AUTO:{target.upper()}"


def render_frame(
    state: dict[str, Any],
    *,
    bank: SpriteBank,
    geom: TermGeometry,
    renderer: str,
    pack: dict[str, Any] | None,
    cam: str,
    show_hud: bool,
    show_help: bool,
    toast_text: str,
    once: bool,
    t_anim: float,
    cache: dict[str, Any],
) -> tuple[str, str]:
    cols = geom.cols
    rows = geom.rows

    mood = state["mood"] if state["mood"] in THEME else "idle"
    rail_chroma, mood_label = THEME[mood]

    blinking = bool(state.get("blinking"))
    active_outfit = (state.get("outfit") or "").strip() or None
    active_bit = (state.get("bit") or "").strip() or None
    if not active_bit and pack and not state.get("preview"):
        trig: dict[str, str] = pack.get("triggers") or {}
        sub_tier = (state.get("subagent_tier") or "").strip().lower()
        if sub_tier and f"subagent:{sub_tier}" in trig:
            active_bit = trig[f"subagent:{sub_tier}"]
        if not active_bit:
            for tname in state.get("tools") or []:
                tlow = str(tname).strip().lower()
                if f"tool:{tlow}" in trig:
                    active_bit = trig[f"tool:{tlow}"]
                    break
        if not active_bit and f"mood:{mood}" in trig:
            active_bit = trig[f"mood:{mood}"]
    sprite_path, bit_badge, outfit_chroma = resolve_sprite_path(
        pack,
        mood,
        blinking=blinking,
        outfit=active_outfit,
        bit=active_bit,
        now_s=t_anim,
    )
    has_sprite = sprite_path is not None
    eff_renderer = renderer if has_sprite else "ascii"

    # Reclaim outer dark margins in narrow side panes (cols <= 52) so the character gets full width!
    center_x = cols // 2
    top_rows = 1
    vp_rows = max(6, rows - top_rows)
    if cols <= 52:
        jar_left = 0
        jar_right = cols - 1
        inner_cols = max(10, cols - 2)
    else:
        jar_half_w = min(cols // 2 - 2, max(16, int(vp_rows * 0.68)))
        jar_left = max(1, center_x - jar_half_w)
        jar_right = min(cols - 2, center_x + jar_half_w)
        inner_cols = max(10, jar_right - jar_left - 2)

    crop_mode, cam_badge = resolve_auto_crop(cam, vp_rows, inner_cols, geom.cell_aspect, cache)
    sprite_chroma = (
        outfit_chroma
        if outfit_chroma is not None
        else (bank.get_sprite_chroma(sprite_path, pack) if sprite_path is not None else rail_chroma)
    )

    # --- Row 0: Single-row non-wrapping status pill (reclaims 8-12 rows of heavy box chrome!) ---
    pack_tag = pack["name"] if (pack and has_sprite) else "builtin"
    speaker = (state.get("speaker") or "").strip()
    spk_seg = f" · {speaker}" if speaker else ""
    outfit_seg = f" · {active_outfit}" if (active_outfit and not bit_badge) else ""
    bit_seg = f" « {bit_badge} »" if bit_badge else ""
    prev_seg = " [PREVIEW]" if state.get("preview") else ""
    left_pill = f" ● {mood_label} · {pack_tag}{outfit_seg}{spk_seg}{bit_seg}{prev_seg}"

    sess_name = (state.get("session_name") or "").strip()
    model_lbl = (state.get("model_label") or "").strip()
    mid_parts = [p for p in (f"sess:{sess_name}" if sess_name else "", model_lbl) if p]
    mid_pill = " · ".join(mid_parts)

    cam_seg = f" · {cam_badge}" if has_sprite else ""
    help_seg = " · [?]" if cols >= 44 else ""
    right_pill = f"{eff_renderer}{cam_seg}{help_seg} "

    top_pill = fit_ansi_status_line(
        left_pill,
        mid_pill,
        right_pill,
        cols,
        bg=(12, 17, 26),
        fg_left=rail_chroma,
        fg_center=(165, 184, 208),
        fg_right=lerp_rgb(sprite_chroma, (210, 230, 250), 0.35),
    )

    # --- Determine zero-jitter in-place bottom 1-2 overlay lines (never alters `vp_rows`!) ---
    tools_list = state.get("tools") or []
    reason_str = (state.get("reason") or "").strip()
    err_str = (state.get("error") or "").strip()
    caption_str = (state.get("caption") or "").strip()
    bubble_str = (state.get("bubble") or "").strip()

    show_ticker = bool(
        show_hud
        or toast_text
        or err_str
        or reason_str
        or tools_list
        or caption_str
        or state.get("preview")
        or mood != "idle"
    )

    ticker_line: str | None = None
    raw_ticker_left = ""
    raw_ticker_right = ""
    if show_ticker:
        if toast_text:
            t_left = f" {toast_text}"
            t_fg = (235, 245, 255)
            t_bg = (16, 24, 36)
        elif err_str:
            t_left = f" ! feed: {err_str}"
            t_fg = (251, 113, 133)
            t_bg = (28, 12, 18)
        elif tools_list:
            t_left = f" * tools: {', '.join(str(t) for t in tools_list)}"
            if caption_str and cols >= 58:
                t_left += f" · {caption_str}"
            t_fg = rail_chroma
            t_bg = (15, 20, 30)
        elif reason_str:
            t_left = f" {reason_str}"
            t_fg = rail_chroma
            t_bg = (15, 20, 30)
        else:
            t_left = f" {caption_str or mood_label}"
            t_fg = (215, 230, 248)
            t_bg = (14, 19, 28)

        meta_bits = [
            f"r:{state['rounds']}" if state.get("rounds") else "",
            f"here:{state.get('viewers', 0)}" if (show_hud or state.get("viewers")) else "",
        ]
        t_right = " · ".join(b for b in meta_bits if b)
        raw_ticker_left = t_left.strip()
        raw_ticker_right = t_right.strip()
        if t_right:
            t_right += " "
        ticker_line = fit_ansi_status_line(
            t_left,
            "",
            t_right,
            cols,
            bg=t_bg,
            fg_left=t_fg,
            fg_center=(160, 175, 195),
            fg_right=(148, 165, 188),
        )

    hotkey_line: str | None = None
    chosen_hk = ""
    if show_hud and not once:
        long_hk = " [r] mode  [c] cam  [k] pack  [p] preview  [s/a] sess  [h] hud  [?] help  [q] quit"
        med_hk = " [r] mode [c] cam [k] pack [p] prev [s] sess [h] hud [?] [q]"
        short_hk = " [r]mode [c]cam [k]pack [p]prev [s]sess [?] [q]"
        chosen_hk = long_hk if display_width(long_hk) <= cols else (med_hk if display_width(med_hk) <= cols else short_hk)
        hotkey_line = fit_ansi_status_line(
            chosen_hk,
            "",
            "",
            cols,
            bg=(9, 13, 20),
            fg_left=(150, 170, 196),
            fg_center=(140, 155, 175),
            fg_right=(140, 155, 175),
        )

    bottom_overlays = [ln for ln in (ticker_line, hotkey_line) if ln is not None]
    bottom_reserved = len(bottom_overlays)

    kitty_prefix = ""
    kitty_suffix = ""
    if eff_renderer != "kitty" and cache.get("kitty_on_screen"):
        kitty_prefix = KITTY_CLEAR
        cache["kitty_on_screen"] = False
        cache["kitty_key"] = None

    pip_name = (state.get("pip") or "").strip() or None
    pip_path = resolve_prop_path(pack, pip_name)

    lines: list[str] = [top_pill]

    if eff_renderer == "kitty" and sprite_path is not None:
        k_lines, k_payload = render_viewport_kitty(
            bank,
            cache,
            geom=geom,
            vp_rows=vp_rows,
            vp_top_row=top_rows + 1,
            sprite_path=sprite_path,
            pack=pack,
            crop_mode=crop_mode,
            rail_chroma=rail_chroma,
            sprite_chroma=sprite_chroma,
            pip_path=pip_path,
            pip_name=pip_name,
            bubble=bubble_str,
            ticker_left=raw_ticker_left,
            ticker_right=raw_ticker_right,
            hotkey_hint=chosen_hk.strip(),
            show_help=show_help,
            once=once,
        )
        lines.extend(k_lines)
        kitty_suffix = k_payload
    else:
        overlay_cells: dict[tuple[int, int], tuple[str, tuple[int, int, int]]] = {}

        # Optional Polaroid PiP card floating in upper third of glass
        pol_rows = max(6, min(10, int(vp_rows * 0.36))) if (pip_path is not None and vp_rows >= 14) else 0
        pol_box: tuple[int, int, int, int] | None = None
        if pol_rows > 0:
            left_lim = max(1, jar_left + 1)
            right_lim = min(cols - 2, jar_right - 1)
            avail_pw = right_lim - left_lim + 1
            if avail_pw >= 12:
                pol_w = min(avail_pw, 34)
                px_l = max(left_lim, center_x - pol_w // 2)
                px_r = min(right_lim, px_l + pol_w - 1)
                pol_box = (px_l, 0, px_r, pol_rows - 1)
                frame_col = (235, 242, 255)
                for x in range(px_l, px_r + 1):
                    overlay_cells[(x, 0)] = ("┌" if x == px_l else ("┐" if x == px_r else "─"), frame_col)
                    overlay_cells[(x, pol_rows - 1)] = ("└" if x == px_l else ("┘" if x == px_r else "─"), frame_col)
                for y in range(1, pol_rows - 1):
                    overlay_cells[(px_l, y)] = ("│", frame_col)
                    overlay_cells[(px_r, y)] = ("│", frame_col)
                inner_pw = max(1, px_r - px_l - 1)
                chin_txt = cell_safe_text(f"* {pip_name or 'prop'}")[:inner_pw].center(inner_pw)
                for dx, ch in enumerate(chin_txt):
                    overlay_cells[(px_l + 1 + dx, pol_rows - 2)] = (ch, (215, 234, 255))

        # Floating thought/speech bubble inside glass (never crushes `vp_rows`!)
        if bubble_str and pol_box is None and not show_help:
            tb = build_thought_bubble_box(bubble_str, cols, vp_rows, center_x, jar_left, jar_right)
            if tb is not None:
                tb_x, tb_y, box_rows = tb
                for dy, r_txt in enumerate(box_rows):
                    if 0 <= tb_y + dy < vp_rows:
                        is_body = 0 < dy < len(box_rows) - 1
                        for dx, ch in enumerate(r_txt):
                            if jar_left < tb_x + dx < jar_right:
                                c = (242, 250, 255) if (is_body and 1 < dx < len(r_txt) - 2) else rail_chroma
                                overlay_cells[(tb_x + dx, tb_y + dy)] = (ch, c)
                tail_y = tb_y + len(box_rows)
                if tail_y < vp_rows - 1 and jar_left < tb_x + 2 < jar_right:
                    overlay_cells[(tb_x + 2, tail_y)] = ("∘", rail_chroma)
                if tail_y + 1 < vp_rows - 1 and jar_left < tb_x + 1 < jar_right:
                    overlay_cells[(tb_x + 1, tail_y + 1)] = ("·", rail_chroma)

        # Optional [?] centered keybinding help card
        if show_help and cols >= 33 and vp_rows >= len(HELP_OVERLAY_LINES):
            hw = len(HELP_OVERLAY_LINES[0])
            hx0 = max(1, (cols - hw) // 2)
            hy0 = max(1, (vp_rows - len(HELP_OVERLAY_LINES)) // 2)
            for dy, hline in enumerate(HELP_OVERLAY_LINES):
                for dx, ch in enumerate(hline):
                    if 0 <= hx0 + dx < cols:
                        col = rail_chroma if dy in (0, len(HELP_OVERLAY_LINES) - 1) else (235, 244, 255)
                        overlay_cells[(hx0 + dx, hy0 + dy)] = (ch, col)

        if sprite_path is None:
            vp_lines = render_viewport_builtin_ascii(
                cols=cols,
                vp_rows=vp_rows,
                mood=mood,
                tick=int(state.get("tick", 0)),
                jar_left=jar_left,
                jar_right=jar_right,
                rail_chroma=rail_chroma,
                overlay_cells=overlay_cells,
                t_anim=t_anim,
            )
        else:
            sub_x = 2 if eff_renderer == "braille" else 1
            sub_y = 4 if eff_renderer == "braille" else 2
            blits: list[RasterBlit] = []

            eff_crop = "bust" if (pol_rows > 0 and crop_mode == "full") else crop_mode
            avail_rows = max(6, vp_rows - pol_rows)
            sp_raster = bank.get_raster(
                sprite_path,
                eff_crop,
                inner_cols * sub_x,
                avail_rows * sub_y,
                geom.subpixel_aspect,
                pack,
            )
            bx0 = center_x * sub_x - sp_raster.width // 2
            top_sub = pol_rows * sub_y
            slack_sub = max(0, avail_rows * sub_y - sp_raster.height)
            if pol_rows > 0:
                by0 = top_sub + int(slack_sub * 0.65)
            elif eff_crop in ("bust", "tight"):
                # Center vertically with a subtle floor bias so narrow tall panes never leave a huge black ceiling
                by0 = top_sub + int(slack_sub * 0.55)
            else:
                by0 = top_sub + slack_sub // 2

            blits.append(
                RasterBlit(
                    raster=sp_raster,
                    sx0=bx0,
                    sy0=by0,
                    clip_x0=(jar_left + 1) * sub_x,
                    clip_x1=jar_right * sub_x,
                    clip_y0=top_sub if pol_rows > 0 else None,
                )
            )

            if pol_box is not None and pip_path is not None:
                px_l, _py_t, px_r, _py_b = pol_box
                img_cw = max(4, px_r - px_l - 1)
                img_ch = max(2, pol_rows - 3)
                pol_r = bank.get_raster(
                    pip_path,
                    "full",
                    img_cw * sub_x,
                    img_ch * sub_y,
                    geom.subpixel_aspect,
                    pack,
                    is_prop=True,
                )
                pol_sx0 = (px_l + 1) * sub_x + (img_cw * sub_x - pol_r.width) // 2
                pol_sy0 = 1 * sub_y + (img_ch * sub_y - pol_r.height) // 2
                blits.append(
                    RasterBlit(
                        raster=pol_r,
                        sx0=pol_sx0,
                        sy0=pol_sy0,
                        clip_x0=(px_l + 1) * sub_x,
                        clip_x1=px_r * sub_x,
                        clip_y0=1 * sub_y,
                        clip_y1=(pol_rows - 2) * sub_y,
                    )
                )

            if eff_renderer == "braille":
                vp_lines = render_viewport_braille(
                    cols,
                    vp_rows,
                    blits,
                    jar_left,
                    jar_right,
                    rail_chroma,
                    sprite_chroma,
                    overlay_cells,
                    t_anim,
                )
            elif eff_renderer == "halfblock":
                vp_lines = render_viewport_halfblock(
                    cols,
                    vp_rows,
                    blits,
                    jar_left,
                    jar_right,
                    rail_chroma,
                    sprite_chroma,
                    overlay_cells,
                    t_anim,
                )
            else:
                vp_lines = render_viewport_ascii_pack(
                    cols,
                    vp_rows,
                    blits,
                    jar_left,
                    jar_right,
                    rail_chroma,
                    sprite_chroma,
                    overlay_cells,
                    t_anim,
                )

        lines.extend(vp_lines)
        if bottom_reserved == 2 and len(lines) >= 2:
            lines[-2] = bottom_overlays[0]
            lines[-1] = bottom_overlays[1]
        elif bottom_reserved == 1 and len(lines) >= 1:
            lines[-1] = bottom_overlays[0]

    clipped_lines = lines[:rows]
    if once:
        return "\n".join(clipped_lines), kitty_suffix

    # Explicit 1-indexed row cursor positioning avoids VT100 DECAWM pending-wrap column-erasure & bottom-row scroll!
    positioned = [f"\x1b[{r + 1};1H{ln}" for r, ln in enumerate(clipped_lines) if ln != "__SKIP_ROW__"]
    return kitty_prefix + "".join(positioned) + kitty_suffix, ""


# ---------------------------------------------------------------------------
# Background Feed Poller & Interactive Alt-Screen Loop
# ---------------------------------------------------------------------------


def fetch_feed(url: str, session: str | None, token: str | None) -> dict[str, Any]:
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    if session:
        qs["session"] = [session]
    full_url = urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(qs, doseq=True)))
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(full_url, headers=headers)
    with urllib.request.urlopen(req, timeout=2.2) as resp:
        return json.loads(resp.read().decode("utf-8"))


def read_key(fd: int) -> str:
    raw = os.read(fd, 1)
    if not raw:
        return ""
    if raw == b"\x1b":
        rlist, _, _ = select.select([fd], [], [], 0.015)
        if rlist:
            os.read(fd, 16)
            return ""
        return "\x1b"
    return raw.decode("utf-8", errors="ignore")


def main() -> int:
    ap = argparse.ArgumentParser(description="Subscribed TTY Bottle-Buddy for Pi Roam (Kitty + Braille + Halfblock + ASCII)")
    ap.add_argument("--url", default=os.environ.get("BOTTLE_STATE_URL", "http://127.0.0.1:8799/bottle/state"))
    ap.add_argument("--session", default=os.environ.get("BOTTLE_SESSION", ""))
    ap.add_argument("--token", default=os.environ.get("BOTTLE_STREAM_TOKEN", ""))
    ap.add_argument("--pack", default=os.environ.get("BOTTLE_PACK", ""), help="Pack id in ~/.config/bottle-packs/ or ~/.config/goblin-packs/")
    ap.add_argument("--render", choices=("auto", "kitty", "braille", "halfblock", "ascii"), default="auto")
    ap.add_argument("--cam", choices=("auto", "bust", "tight", "full"), default="auto", help="Camera framing (default: auto aspect-hysteresis)")
    ap.add_argument("--hud", action="store_true", help="Start with persistent bottom caption & hotkey HUD visible")
    ap.add_argument("--interval", type=float, default=0.45, help="Poll interval in seconds")
    ap.add_argument("--cols", type=int, default=None, help="Override terminal width in columns")
    ap.add_argument("--rows", type=int, default=None, help="Override terminal height in rows")
    ap.add_argument("--once", action="store_true", help="Render one frame and exit")
    args = ap.parse_args()

    packs = discover_packs()
    pack_idx = -1
    if args.pack:
        for i, p in enumerate(packs):
            if p["id"] == args.pack or p["name"].lower() == args.pack.lower():
                pack_idx = i
                break
    elif packs:
        pack_idx = 0

    if args.render == "auto":
        renderer = "braille" if pack_idx >= 0 else "ascii"
    else:
        renderer = args.render

    cam = args.cam
    show_hud = bool(args.hud)
    show_help = False
    manual_outfit: str | None = None
    manual_bit: str | None = None
    last_seen_thinking: str | None = None
    bank = SpriteBank()
    cache: dict[str, Any] = {}

    feed_lock = threading.Lock()
    pinned_session: str | None = args.session or None
    last_data: dict[str, Any] | None = None
    last_err: str | None = None
    poll_wake = threading.Event()
    stop_event = threading.Event()

    def do_poll_once() -> None:
        nonlocal last_data, last_err
        with feed_lock:
            sess = pinned_session
        try:
            data = fetch_feed(args.url, sess, args.token or None)
            with feed_lock:
                last_data = data
                last_err = None
        except Exception as exc:
            with feed_lock:
                last_err = str(exc)

    preview_idx = -1
    tick = 0
    toast_text = ""
    toast_until = 0.0
    next_blink_at = time.monotonic() + 3.2
    blink_until = 0.0

    def set_toast(msg: str, hold: float = 2.4) -> None:
        nonlocal toast_text, toast_until
        toast_text = msg
        toast_until = time.monotonic() + hold

    def build_state(now: float) -> dict[str, Any]:
        blinking = now < blink_until
        if preview_idx >= 0:
            m = MOODS[preview_idx]
            return {
                "mood": m,
                "preview": True,
                "tick": tick,
                "blinking": blinking,
                "caption": f"Previewing {m} state",
                "tools": ["bash", "read"] if m == "tools" else [],
                "rounds": 0 if m == "idle" else 3,
                "model_label": "preview",
                "session_name": "demo",
                "viewers": 1,
                "bubble": f"Preview bubble ({m})!" if m not in ("idle", "tools") else None,
                "pip": next(iter((packs[pack_idx]["props"] if (pack_idx >= 0 and packs[pack_idx]["props"]) else {"prop": ""}).keys()), None)
                if m == "tools"
                else None,
                "reason": "Simulated fault injection" if m == "failed" else None,
                "error": None,
            }
        with feed_lock:
            data = last_data
            err = last_err
        active = (data or {}).get("active")
        return {
            "mood": (active or {}).get("mood", "idle"),
            "preview": False,
            "tick": tick,
            "blinking": blinking,
            "caption": (active or {}).get("caption") or ("Waiting for Pi Roam..." if err else "No active sessions"),
            "tools": (active or {}).get("tools") or [],
            "rounds": (active or {}).get("rounds") or 0,
            "model_label": (active or {}).get("modelLabel"),
            "thinking": (active or {}).get("thinking"),
            "subagent_tier": (active or {}).get("subagentTier"),
            "session_name": (active or {}).get("name"),
            "viewers": (active or {}).get("viewers", 0),
            "bubble": (active or {}).get("bubble"),
            "pip": (active or {}).get("pip"),
            "speaker": (active or {}).get("speaker"),
            "pack": (active or {}).get("pack"),
            "outfit": (active or {}).get("outfit") or manual_outfit,
            "bit": (active or {}).get("bit") or manual_bit,
            "reason": (active or {}).get("reason"),
            "error": err,
        }

    def resolve_active_pack(st: dict[str, Any]) -> dict[str, Any] | None:
        hint = (st.get("pack") or "").strip()
        if hint and not st.get("preview"):
            for p in packs:
                if p["id"] == hint or p["name"].lower() == hint.lower():
                    return p
        return packs[pack_idx] if pack_idx >= 0 else None

    do_poll_once()

    if args.once:
        now0 = time.monotonic()
        st0 = build_state(now0)
        geom0 = get_live_terminal_geometry(args.cols, args.rows)
        frame0, kitty0 = render_frame(
            st0,
            bank=bank,
            geom=geom0,
            renderer=renderer,
            pack=resolve_active_pack(st0),
            cam=cam,
            show_hud=show_hud,
            show_help=show_help,
            toast_text="",
            once=True,
            t_anim=1.25,
            cache=cache,
        )
        try:
            sys.stdout.write(frame0 + "\n")
            if kitty0:
                sys.stdout.write(kitty0 + "\n")
            sys.stdout.flush()
        except BrokenPipeError:
            pass
        return 0

    def poll_loop() -> None:
        interval = max(0.15, args.interval)
        while not stop_event.is_set():
            poll_wake.wait(interval)
            poll_wake.clear()
            if stop_event.is_set():
                return
            do_poll_once()

    poller = threading.Thread(target=poll_loop, name="bottle-buddy-poller", daemon=True)
    poller.start()

    is_tty = sys.stdout.isatty()
    stdin_fd = sys.stdin.fileno() if sys.stdin.isatty() else None
    old_tty = termios.tcgetattr(stdin_fd) if stdin_fd is not None else None
    stop_requested = False
    winch_seq = 0
    last_winch_seq = 0

    def on_stop(*_: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    def on_winch(*_: Any) -> None:
        nonlocal winch_seq
        winch_seq += 1

    signal.signal(signal.SIGINT, on_stop)
    signal.signal(signal.SIGTERM, on_stop)
    if hasattr(signal, "SIGWINCH"):
        signal.signal(signal.SIGWINCH, on_winch)

    t_start = time.monotonic()
    last_dims: tuple[int, int, float] = (0, 0, 0.0)
    last_payload = ""

    try:
        if is_tty:
            sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")
            sys.stdout.flush()
        if stdin_fd is not None:
            tty.setcbreak(stdin_fd)

        while not stop_requested:
            now = time.monotonic()
            t_anim = now - t_start
            tick += 1

            if now >= next_blink_at:
                blink_until = now + 0.16
                next_blink_at = now + 3.1 + ((tick * 7) % 11) * 0.24

            geom = get_live_terminal_geometry(args.cols, args.rows)
            dims_key = (geom.cols, geom.rows, round(geom.cell_aspect, 3))
            cur_winch = winch_seq
            resized = (dims_key != last_dims) or (cur_winch != last_winch_seq)
            last_winch_seq = cur_winch
            last_dims = dims_key

            if resized:
                cache["kitty_key"] = None
                last_payload = ""

            st = build_state(now)
            cur_thinking = st.get("thinking")
            if cur_thinking and last_seen_thinking and cur_thinking != last_seen_thinking:
                set_toast(f"Effort -> {str(cur_thinking).upper()}")
            if cur_thinking:
                last_seen_thinking = str(cur_thinking)
            current_pack = resolve_active_pack(st)
            active_toast = toast_text if now < toast_until else ""

            frame_payload, _ = render_frame(
                st,
                bank=bank,
                geom=geom,
                renderer=renderer,
                pack=current_pack,
                cam=cam,
                show_hud=show_hud,
                show_help=show_help,
                toast_text=active_toast,
                once=False,
                t_anim=t_anim,
                cache=cache,
            )

            if resized or frame_payload != last_payload:
                buf: list[str] = [SYNC_START]
                if resized:
                    if cache.get("kitty_on_screen") and renderer != "kitty":
                        buf.append(KITTY_CLEAR)
                        cache["kitty_on_screen"] = False
                    buf.append("\x1b[2J")
                buf.append(frame_payload)
                buf.append(SYNC_END)
                sys.stdout.write("".join(buf))
                sys.stdout.flush()
                last_payload = frame_payload

            if stdin_fd is not None:
                try:
                    rlist, _, _ = select.select([stdin_fd], [], [], 0.10)
                except InterruptedError:
                    rlist = []
                if rlist:
                    ch = read_key(stdin_fd)
                    if ch in ("q", "\x03"):
                        break
                    if ch == "\x1b":
                        if show_help:
                            show_help = False
                            cache["kitty_key"] = None
                        elif preview_idx >= 0:
                            preview_idx = -1
                    elif ch == "?":
                        show_help = not show_help
                        cache["kitty_key"] = None
                    elif ch in ("h", "H"):
                        show_hud = not show_hud
                        cache["kitty_key"] = None
                    elif ch in ("r", "m"):
                        renderer = RENDERERS[(RENDERERS.index(renderer) + 1) % len(RENDERERS)]
                        cache["kitty_key"] = None
                        set_toast(f"Renderer -> {renderer}")
                    elif ch in ("1", "2", "3", "4"):
                        mode_map = {"1": "braille", "2": "halfblock", "3": "ascii", "4": "kitty"}
                        renderer = mode_map[ch]
                        cache["kitty_key"] = None
                        set_toast(f"Renderer -> {renderer}")
                    elif ch in ("c", "z"):
                        cam = CAM_MODES[(CAM_MODES.index(cam) + 1) % len(CAM_MODES)]
                        cache.pop("auto_crop_target", None)
                        cache["kitty_key"] = None
                        set_toast(f"Camera -> {cam.upper()}")
                    elif ch == "k":
                        if packs:
                            pack_idx = -1 if pack_idx >= len(packs) - 1 else pack_idx + 1
                            manual_outfit = None
                            manual_bit = None
                            cache["kitty_key"] = None
                            lbl = packs[pack_idx]["name"] if pack_idx >= 0 else "builtin"
                            set_toast(f"Pack -> {lbl}")
                    elif ch == "o":
                        cp = packs[pack_idx] if pack_idx >= 0 else None
                        okeys = sorted((cp.get("outfits") or {}).keys()) if cp else []
                        if okeys:
                            if manual_outfit is None:
                                manual_outfit = okeys[0]
                            else:
                                idx = okeys.index(manual_outfit) if manual_outfit in okeys else -1
                                manual_outfit = None if idx >= len(okeys) - 1 else okeys[idx + 1]
                            manual_bit = None
                            cache["kitty_key"] = None
                            set_toast(f"Outfit -> {manual_outfit or 'default'}")
                    elif ch == "b":
                        cp = packs[pack_idx] if pack_idx >= 0 else None
                        bkeys = sorted((cp.get("bits") or {}).keys()) if cp else []
                        if bkeys:
                            if manual_bit is None:
                                manual_bit = bkeys[0]
                            else:
                                idx = bkeys.index(manual_bit) if manual_bit in bkeys else -1
                                manual_bit = None if idx >= len(bkeys) - 1 else bkeys[idx + 1]
                            cache["kitty_key"] = None
                            set_toast(f"Bit -> {manual_bit or 'off'}")
                    elif ch == "p":
                        preview_idx = -1 if preview_idx >= len(MOODS) - 1 else preview_idx + 1
                        cache["kitty_key"] = None
                    elif ch == "a":
                        with feed_lock:
                            pinned_session = None
                        preview_idx = -1
                        poll_wake.set()
                        set_toast("Session -> auto-follow")
                    elif ch == "s":
                        with feed_lock:
                            sess_list = (last_data or {}).get("sessions") or []
                            if sess_list:
                                ids = [s["session"] for s in sess_list]
                                idx = ids.index(pinned_session) if pinned_session in ids else -1
                                pinned_session = ids[(idx + 1) % len(ids)]
                                chosen_name = sess_list[(idx + 1) % len(ids)].get("name") or pinned_session[:8]
                            else:
                                chosen_name = ""
                        if chosen_name:
                            preview_idx = -1
                            poll_wake.set()
                            set_toast(f"Pinned -> {chosen_name}")
            else:
                time.sleep(0.10)
    finally:
        stop_event.set()
        poll_wake.set()
        if cache.get("kitty_on_screen"):
            sys.stdout.write(KITTY_CLEAR)
        if is_tty:
            sys.stdout.write("\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()
        if stdin_fd is not None and old_tty is not None:
            termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_tty)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
