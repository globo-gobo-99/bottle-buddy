#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=10.0"]
# ///
"""Standalone, character-agnostic TTY Bottle-Buddy subscriber for Pi Roam's `desk.goblin` plugin.

Supports three live renderers — HD Kitty Graphics Protocol (`kitty`), Bayer-dithered truecolor
2x4 Unicode Braille (`braille`), and animated Unicode ASCII (`ascii`) — loading optional local
sprite packs from `~/.config/goblin-packs/<pack>/pack.json` with zero personal assets baked in.

Usage:
  uv run cli/bottle-buddy.py [--render auto|kitty|braille|ascii] [--pack <id>] [--url ...] [--once]
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import select
import shutil
import signal
import sys
import termios
import time
import tty
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageFilter, ImageOps

MOODS = ("idle", "thinking", "tools", "compacting", "working", "failed", "stopped")
RENDERERS = ("kitty", "braille", "ascii")

THEME: dict[str, tuple[tuple[int, int, int], str, tuple[int, int, int]]] = {
    "idle": ((94, 234, 212), "IDLE", (10, 18, 24)),
    "thinking": ((56, 189, 248), "THINKING", (9, 17, 28)),
    "tools": ((251, 191, 36), "TOOLS", (22, 17, 9)),
    "compacting": ((192, 132, 252), "COMPACTING", (20, 13, 28)),
    "working": ((52, 211, 153), "WORKING", (9, 22, 18)),
    "failed": ((251, 113, 133), "FAILED", (26, 11, 16)),
    "stopped": ((148, 163, 184), "STOPPED", (14, 17, 23)),
}

RST = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
GREEN = "\x1b[38;2;120;194;87m"
DARK = "\x1b[38;2;100;116;139m"
KITTY_CLEAR = "\x1b_Ga=d,d=A,q=2\x1b\\"
SYNC_START = "\x1b[?2026h"
SYNC_END = "\x1b[?2026l"

# Unicode Braille dot bit positions for (dx, dy) in 2x4 cell
BRAILLE_BITS = (
    (0x01, 0x08),
    (0x02, 0x10),
    (0x04, 0x20),
    (0x40, 0x80),
)

# 2x4 Bayer ordered dithering thresholds (0..255) for crisp manga/line-art Braille shading
BAYER_2X4 = (
    (28, 164),
    (204, 84),
    (116, 236),
    (184, 56),
)


def clamp_u8(val: float) -> int:
    return 0 if val < 0 else 255 if val > 255 else int(val)


def fg_rgb(rgb: tuple[int, int, int]) -> str:
    return f"\x1b[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


def bg_rgb_seq(rgb: tuple[int, int, int]) -> str:
    return f"\x1b[48;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


def boost_vivid(r: int, g: int, b: int, gain: float = 1.24, floor: int = 60) -> tuple[int, int, int]:
    avg = (r + g + b) / 3.0
    nr = avg + (r - avg) * gain
    ng = avg + (g - avg) * gain
    nb = avg + (b - avg) * gain
    peak = max(nr, ng, nb, 1.0)
    if peak < floor:
        s = floor / peak
        nr, ng, nb = nr * s, ng * s, nb * s
    return (clamp_u8(nr), clamp_u8(ng), clamp_u8(nb))


def supports_kitty() -> bool:
    if os.environ.get("PI_IMAGE_PROTOCOL", "").lower() == "kitty":
        return True
    term = os.environ.get("TERM", "").lower()
    prog = os.environ.get("TERM_PROGRAM", "").lower()
    if any(k in term for k in ("kitty", "ghostty")):
        return True
    if any(k in prog for k in ("ghostty", "kitty", "wezterm", "rex")):
        return True
    if os.environ.get("KITTY_WINDOW_ID") or os.environ.get("GHOSTTY_RESOURCES_DIR") or os.environ.get("REX_SESSION"):
        return True
    return False


def packs_root() -> Path:
    raw = os.environ.get("BOTTLE_PACKS_DIR")
    return Path(raw).expanduser() if raw else Path.home() / ".config" / "goblin-packs"


def discover_packs() -> list[dict[str, Any]]:
    root = packs_root()
    if not root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        manifest_path = entry / "pack.json"
        if not manifest_path.is_file():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            sprites = data.get("sprites")
            if not isinstance(sprites, dict) or not sprites:
                continue
            found.append(
                {
                    "id": entry.name,
                    "name": str(data.get("name") or entry.name).strip(),
                    "dir": entry,
                    "sprites": sprites,
                    "props": data.get("props") if isinstance(data.get("props"), dict) else {},
                }
            )
        except Exception:
            continue
    return found


def resolve_sprite_path(pack: dict[str, Any] | None, mood: str) -> Path | None:
    if not pack:
        return None
    sprites = pack["sprites"]
    target = sprites.get(mood) or sprites.get("idle")
    if not isinstance(target, str):
        return None
    p = (pack["dir"] / target).resolve()
    return p if p.is_file() else None


def resolve_prop_path(pack: dict[str, Any] | None, prop: str | None) -> Path | None:
    if not pack or not prop:
        return None
    target = pack.get("props", {}).get(prop)
    if not isinstance(target, str):
        return None
    p = (pack["dir"] / target).resolve()
    return p if p.is_file() else None


def load_cropped_rgba(path: Path, max_w: int, max_h: int, cam: str = "bust") -> Image.Image:
    with Image.open(path) as im:
        rgba = ImageOps.exif_transpose(im).convert("RGBA")
    # Trim transparent margins so the character fills the CRT nicely
    bbox = rgba.getbbox()
    if bbox:
        rgba = rgba.crop(bbox)
    # CAM:BUST — crop top ~52% of tall full-body sprites so head, hair, and face get 2x dot resolution
    if cam == "bust" and rgba.height > int(rgba.width * 1.15):
        rgba = rgba.crop((0, 0, rgba.width, max(16, int(rgba.height * 0.52))))
    rgba.thumbnail((max(8, max_w), max(8, max_h)), Image.Resampling.LANCZOS)
    return rgba


def render_braille(
    path: Path,
    cols: int,
    rows: int,
    bg_rgb: tuple[int, int, int],
    chroma: tuple[int, int, int],
    cam: str = "bust",
) -> list[str]:
    px_w = max(4, cols * 2)
    px_h = max(8, rows * 4)
    rgba = load_cropped_rgba(path, px_w, px_h, cam=cam)
    w, h = rgba.size
    pix = rgba.load()

    # High-pass unsharp luminance pre-pass (ported from term_gremlin.py) so eyes, brows, and lineart pop in Braille
    gray = rgba.convert("L")
    blurred = gray.filter(ImageFilter.GaussianBlur(radius=1.2))
    g_pix = gray.load()
    b_pix = blurred.load()

    cell_cols = max(1, (w + 1) // 2)
    cell_rows = max(1, (h + 3) // 4)
    ox = max(0, (cols - cell_cols) // 2)
    oy = max(0, (rows - cell_rows) // 2)

    # Precompute alpha/rim map for crisp silhouette outlines
    def is_opaque(x: int, y: int) -> bool:
        if x < 0 or y < 0 or x >= w or y >= h:
            return False
        return pix[x, y][3] >= 56

    lines: list[str] = []
    for vy in range(rows):
        cy = vy - oy
        scan = 1.0 if (vy % 2 == 0) else 0.91
        row_buf: list[str] = []
        last_fg: tuple[int, int, int] | None = None
        last_bg: tuple[int, int, int] | None = None

        for vx in range(cols):
            cx = vx - ox
            cell_bg = bg_rgb
            ch = " "
            fg: tuple[int, int, int] | None = None

            if 0 <= cx < cell_cols and 0 <= cy < cell_rows:
                mask = 0
                r_sum = g_sum = b_sum = lit = 0
                op_r = op_g = op_b = opaque = 0
                for dy in range(4):
                    py = cy * 4 + dy
                    if py >= h:
                        continue
                    bayer_row = BAYER_2X4[dy]
                    bits_row = BRAILLE_BITS[dy]
                    for dx in range(2):
                        px = cx * 2 + dx
                        if px >= w:
                            continue
                        r, g, b, a = pix[px, py]
                        if a < 56:
                            continue
                        opaque += 1
                        op_r += r
                        op_g += g
                        op_b += b
                        g_val = g_pix[px, py]
                        lum = clamp_u8(g_val + (g_val - b_pix[px, py]) * 1.4)
                        rim = (
                            not is_opaque(px - 1, py)
                            or not is_opaque(px + 1, py)
                            or not is_opaque(px, py - 1)
                            or not is_opaque(px, py + 1)
                        )
                        if rim or lum >= bayer_row[dx]:
                            mask |= bits_row[dx]
                            r_sum += r
                            g_sum += g
                            b_sum += b
                            lit += 1

                if mask != 0:
                    ch = chr(0x2800 + mask)
                    mr, mg, mb = r_sum // max(1, lit), g_sum // max(1, lit), b_sum // max(1, lit)
                    vr, vg, vb = boost_vivid(mr, mg, mb, gain=1.24, floor=64)
                    fg = (
                        clamp_u8((vr * 0.78 + chroma[0] * 0.22) * scan),
                        clamp_u8((vg * 0.78 + chroma[1] * 0.22) * scan),
                        clamp_u8((vb * 0.78 + chroma[2] * 0.22) * scan),
                    )
                    if opaque > lit:
                        ar, ag, ab = op_r // opaque, op_g // opaque, op_b // opaque
                        cell_bg = (
                            clamp_u8(bg_rgb[0] * 0.65 + ar * 0.22),
                            clamp_u8(bg_rgb[1] * 0.65 + ag * 0.22),
                            clamp_u8(bg_rgb[2] * 0.65 + ab * 0.22),
                        )
                elif opaque > 0:
                    ar, ag, ab = op_r // opaque, op_g // opaque, op_b // opaque
                    cell_bg = (
                        clamp_u8(bg_rgb[0] * 0.55 + ar * 0.28),
                        clamp_u8(bg_rgb[1] * 0.55 + ag * 0.28),
                        clamp_u8(bg_rgb[2] * 0.55 + ab * 0.28),
                    )

            if cell_bg != last_bg:
                row_buf.append(bg_rgb_seq(cell_bg))
                last_bg = cell_bg
            if ch != " " and fg is not None and fg != last_fg:
                row_buf.append(fg_rgb(fg))
                last_fg = fg
            row_buf.append(ch)

        row_buf.append(RST)
        lines.append("".join(row_buf))
    return lines


def encode_kitty_png(
    path: Path,
    cols: int,
    rows: int,
    bg_rgb: tuple[int, int, int],
    cam: str = "bust",
) -> tuple[str, int, int]:
    # Fit sprite inside viewport with proper ~1:2 cell aspect ratio (12x24 px/cell)
    target_w = max(64, cols * 12)
    target_h = max(64, rows * 24)
    rgba = load_cropped_rgba(path, target_w, target_h, cam=cam)
    canvas = Image.new("RGBA", (target_w, target_h), (*bg_rgb, 255))
    ox = (target_w - rgba.width) // 2
    oy = (target_h - rgba.height) // 2
    canvas.alpha_composite(rgba, (ox, oy))
    buf = io.BytesIO()
    canvas.convert("RGB").save(buf, format="PNG", optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    chunks: list[str] = []
    step = 4096
    for i in range(0, len(b64), step):
        part = b64[i : i + step]
        more = 1 if (i + step) < len(b64) else 0
        if i == 0:
            chunks.append(f"\x1b_Ga=T,f=100,q=2,i=1,p=1,C=1,c={cols},r={rows},m={more};{part}\x1b\\")
        else:
            chunks.append(f"\x1b_Gm={more};{part}\x1b\\")
    return "".join(chunks), cols, rows


def ascii_goblin(mood: str, tick: int) -> list[str]:
    blink = (tick % 14 == 0) and mood != "failed"
    bounce = mood in ("tools", "compacting") and (tick % 2 == 1)
    spin = ("◐", "◓", "◑", "◒")[tick % 4]
    zzz = "z Z" if (tick % 4) < 2 else " Zz"
    sparks = "✦   ✧" if (tick % 2 == 0) else "✧   ✦"
    smoke = "∿ ∿" if (tick % 2 == 0) else " ∿ "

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


def clip(text: str, width: int) -> str:
    if width <= 1:
        return ""
    return text if len(text) <= width else f"{text[: width - 1]}…"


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
    with urllib.request.urlopen(req, timeout=2.5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def render_frame(
    state: dict[str, Any],
    renderer: str,
    pack: dict[str, Any] | None,
    cam: str,
    once: bool,
    cache: dict[str, Any],
) -> tuple[str, str | None, str | None, tuple[int, int] | None, tuple[int, int]]:
    size = shutil.get_terminal_size((52, 28))
    cols = max(30, size.columns)
    rows = max(16, size.lines)
    inner = min(cols - 2, 64)
    content_w = inner - 2

    mood = state["mood"] if state["mood"] in THEME else "idle"
    accent_rgb, label, bg_rgb = THEME[mood]
    accent = fg_rgb(accent_rgb)

    sprite_path = resolve_sprite_path(pack, mood)
    eff_renderer = renderer if (sprite_path is not None or renderer == "ascii") else "ascii"

    bar = "─" * inner

    def pad(text: str) -> str:
        c = clip(text, content_w)
        return c + (" " * max(0, content_w - len(c)))

    out: list[str] = []
    speaker = (state.get("speaker") or "").strip()
    pack_tag = pack["name"] if (pack and eff_renderer != "ascii") else "builtin"
    cam_tag = f" · CAM:{cam.upper()}" if eff_renderer != "ascii" else ""
    spk_tag = f" · 🗣️ {speaker}" if speaker else ""
    header = f"● {label} · {eff_renderer} · {pack_tag}{spk_tag}{cam_tag}" + (" [PREVIEW]" if state["preview"] else "")
    out.append(f"{accent}╭{bar}╮{RST}")
    out.append(f"{accent}│{RST} {accent}{BOLD}{pad(header)}{RST} {accent}│{RST}")
    out.append(f"{accent}├{bar}┤{RST}")

    pip_name = (state.get("pip") or "").strip() or None
    pip_path = resolve_prop_path(pack, pip_name)
    pip_rows = 0
    if pip_path is not None and rows >= 22:
        pip_inner = max(12, content_w - 6)
        pip_img_h = max(4, min(7, rows // 4))
        pip_key = f"pip:{pip_path}:{pip_inner}:{pip_img_h}:{bg_rgb}:{accent_rgb}"
        if cache.get("pip_key") != pip_key:
            cache["pip_key"] = pip_key
            cache["pip_lines"] = render_braille(pip_path, pip_inner, pip_img_h, bg_rgb, accent_rgb, cam="full")
        p_bar = "─" * (pip_inner + 2)
        p_lbl = clip(f"▣ {pip_name}", pip_inner)
        p_lbl_pad = " " * max(0, (pip_inner - len(p_lbl)) // 2) + p_lbl
        p_lbl_pad += " " * max(0, pip_inner - len(p_lbl_pad))
        pad_side = " " * max(0, (content_w - (pip_inner + 4)) // 2)
        pad_side_r = " " * max(0, content_w - (pip_inner + 4) - len(pad_side))
        out.append(f"{accent}│{RST} {pad_side}{DARK}┌{p_bar}┐{RST}{pad_side_r} {accent}│{RST}")
        for pline in cache["pip_lines"]:
            out.append(f"{accent}│{RST} {pad_side}{DARK}│{RST} {pline} {DARK}│{RST}{pad_side_r} {accent}│{RST}")
        out.append(f"{accent}│{RST} {pad_side}{DARK}│{RST} {DIM}{p_lbl_pad}{RST} {DARK}│{RST}{pad_side_r} {accent}│{RST}")
        out.append(f"{accent}│{RST} {pad_side}{DARK}└{p_bar}┘{RST}{pad_side_r} {accent}│{RST}")
        pip_rows = pip_img_h + 3

    bubble = (state.get("bubble") or "").strip()
    bubble_rows = 3 if bubble else 0
    if bubble:
        b_inner = max(10, content_w - 4)
        b_line = clip(bubble, b_inner)
        b_pad = b_line + (" " * max(0, b_inner - len(b_line)))
        b_bar = "─" * (b_inner + 2)
        out.append(f"{accent}│{RST} {accent}╭{b_bar}╮{RST} {accent}│{RST}")
        out.append(f"{accent}│{RST} {accent}│{RST} {BOLD}{b_pad}{RST} {accent}│{RST} {accent}│{RST}")
        out.append(f"{accent}│{RST} {accent}╰{b_bar}╯{RST} {accent}│{RST}")

    footer_lines = (
        4
        + pip_rows
        + bubble_rows
        + (1 if state.get("tools") else 0)
        + (1 if state.get("reason") else 0)
        + (1 if state.get("error") else 0)
        + (0 if once else 1)
    )
    vp_rows = max(6, rows - footer_lines - 4)

    kitty_seq: str | None = None
    kitty_key: str | None = None
    kitty_pos: tuple[int, int] | None = None

    if eff_renderer == "kitty" and sprite_path is not None:
        kitty_key = f"kitty:{sprite_path}:{content_w}:{vp_rows}:{bg_rgb}:{cam}"
        if cache.get("kitty_key") != kitty_key:
            cache["kitty_key"] = kitty_key
            seq, _, _ = encode_kitty_png(sprite_path, content_w, vp_rows, bg_rgb, cam=cam)
            cache["kitty_seq"] = seq
        kitty_seq = cache["kitty_seq"]
        kitty_pos = (4 + pip_rows + bubble_rows, 3)
        for _ in range(vp_rows):
            out.append(f"{accent}│{RST} {' ' * content_w} {accent}│{RST}")
    elif eff_renderer == "braille" and sprite_path is not None:
        b_key = f"braille:{sprite_path}:{content_w}:{vp_rows}:{bg_rgb}:{accent_rgb}:{cam}"
        if cache.get("braille_key") != b_key:
            cache["braille_key"] = b_key
            cache["braille_lines"] = render_braille(sprite_path, content_w, vp_rows, bg_rgb, accent_rgb, cam=cam)
        for line in cache["braille_lines"]:
            out.append(f"{accent}│{RST} {line} {accent}│{RST}")
    else:
        art = ascii_goblin(mood, state["tick"])
        top_pad = max(0, (vp_rows - len(art)) // 2)
        bot_pad = max(0, vp_rows - len(art) - top_pad)
        for _ in range(top_pad):
            out.append(f"{accent}│{RST} {' ' * content_w} {accent}│{RST}")
        for line in art:
            centered = " " * max(0, (content_w - len(line)) // 2) + line
            out.append(f"{accent}│{RST} {GREEN}{pad(centered)}{RST} {accent}│{RST}")
        for _ in range(bot_pad):
            out.append(f"{accent}│{RST} {' ' * content_w} {accent}│{RST}")

    out.append(f"{accent}├{bar}┤{RST}")
    out.append(f"{accent}│{RST} {BOLD}{pad(state['caption'])}{RST} {accent}│{RST}")
    if state.get("tools"):
        out.append(f"{accent}│{RST} {accent}{pad('tools: ' + ', '.join(state['tools']))}{RST} {accent}│{RST}")
    if state.get("reason"):
        out.append(f"{accent}│{RST} {DIM}{pad(state['reason'])}{RST} {accent}│{RST}")

    meta = [
        f"sess:{state['session_name']}" if state.get("session_name") else None,
        state.get("model_label"),
        f"r:{state['rounds']}" if state.get("rounds") else None,
        f"here:{state.get('viewers', 0)}",
    ]
    out.append(f"{accent}│{RST} {DARK}{pad(' · '.join(m for m in meta if m))}{RST} {accent}│{RST}")
    if state.get("error"):
        out.append(f"{accent}│{RST} {fg_rgb((251, 113, 133))}{pad('feed: ' + state['error'])}{RST} {accent}│{RST}")
    out.append(f"{accent}╰{bar}╯{RST}")
    if not once:
        out.append(f"{DARK} [r] render  [c] cam  [k] pack  [p] preview  [s] sess  [q] quit{RST}")

    return "\x1b[K\n".join(out) + "\x1b[K", kitty_seq, kitty_key, kitty_pos, (cols, rows)


def main() -> int:
    ap = argparse.ArgumentParser(description="Subscribed TTY Bottle-Buddy for Pi Roam (Kitty + Braille + ASCII)")
    ap.add_argument("--url", default=os.environ.get("BOTTLE_STATE_URL", "http://127.0.0.1:8799/bottle/state"))
    ap.add_argument("--session", default=os.environ.get("BOTTLE_SESSION", ""))
    ap.add_argument("--token", default=os.environ.get("BOTTLE_STREAM_TOKEN", ""))
    ap.add_argument("--pack", default=os.environ.get("BOTTLE_PACK", ""), help="Pack id in ~/.config/goblin-packs/")
    ap.add_argument("--render", choices=("auto", "kitty", "braille", "ascii"), default="auto")
    ap.add_argument("--cam", choices=("bust", "full"), default="bust", help="Camera framing (bust zooms head/shoulders)")
    ap.add_argument("--interval", type=float, default=0.45, help="Poll interval in seconds")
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
        if pack_idx >= 0:
            renderer = "kitty" if supports_kitty() else "braille"
        else:
            renderer = "ascii"
    else:
        renderer = args.render

    cam = args.cam
    pinned_session: str | None = args.session or None
    preview_idx = -1
    tick = 0
    last_data: dict[str, Any] | None = None
    last_err: str | None = None
    cache: dict[str, Any] = {}
    last_frame_text = ""
    last_kitty_key: str | None = None
    last_term_size: tuple[int, int] | None = None

    def poll() -> None:
        nonlocal last_data, last_err
        try:
            last_data = fetch_feed(args.url, pinned_session, args.token or None)
            last_err = None
        except Exception as exc:
            last_err = str(exc)

    def build_state() -> dict[str, Any]:
        if preview_idx >= 0:
            m = MOODS[preview_idx]
            return {
                "mood": m,
                "preview": True,
                "tick": tick,
                "caption": f"Previewing {m} state",
                "tools": ["bash", "read"] if m == "tools" else [],
                "rounds": 0 if m == "idle" else 3,
                "model_label": "preview",
                "session_name": "demo",
                "viewers": 1,
                "bubble": f"Preview bubble ({m})!" if m != "idle" else None,
                "pip": "windup" if m == "tools" else None,
                "reason": "Simulated fault injection" if m == "failed" else None,
                "error": None,
            }
        active = (last_data or {}).get("active")
        return {
            "mood": (active or {}).get("mood", "idle"),
            "preview": False,
            "tick": tick,
            "caption": (active or {}).get("caption") or ("Waiting for Pi Roam…" if last_err else "No active sessions"),
            "tools": (active or {}).get("tools") or [],
            "rounds": (active or {}).get("rounds") or 0,
            "model_label": (active or {}).get("modelLabel"),
            "session_name": (active or {}).get("name"),
            "viewers": (active or {}).get("viewers", 0),
            "bubble": (active or {}).get("bubble"),
            "pip": (active or {}).get("pip"),
            "speaker": (active or {}).get("speaker"),
            "pack": (active or {}).get("pack"),
            "reason": (active or {}).get("reason"),
            "error": last_err,
        }

    def resolve_active_pack(st: dict[str, Any]) -> dict[str, Any] | None:
        hint = (st.get("pack") or "").strip()
        if hint and not st.get("preview"):
            for p in packs:
                if p["id"] == hint or p["name"].lower() == hint.lower():
                    return p
        return packs[pack_idx] if pack_idx >= 0 else None

    poll()
    initial_state = build_state()
    current_pack = resolve_active_pack(initial_state)

    if args.once:
        frame, kitty_seq, _, kitty_pos, _ = render_frame(initial_state, renderer, current_pack, cam, True, cache)
        sys.stdout.write(frame + "\n")
        if kitty_seq and kitty_pos:
            sys.stdout.write(kitty_seq)
        sys.stdout.flush()
        return 0

    is_tty = sys.stdout.isatty()
    stdin_fd = sys.stdin.fileno() if sys.stdin.isatty() else None
    old_tty = termios.tcgetattr(stdin_fd) if stdin_fd is not None else None
    running = True

    def stop_handler(*_: Any) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, stop_handler)
    signal.signal(signal.SIGTERM, stop_handler)

    try:
        if is_tty:
            sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")
            sys.stdout.flush()
        if stdin_fd is not None:
            tty.setcbreak(stdin_fd)

        last_poll = time.monotonic()
        while running:
            now = time.monotonic()
            if now - last_poll >= max(0.15, args.interval):
                poll()
                last_poll = now

            tick += 1
            st = build_state()
            current_pack = resolve_active_pack(st)
            frame, kitty_seq, kitty_key, kitty_pos, term_size = render_frame(
                st, renderer, current_pack, cam, False, cache
            )

            resized = term_size != last_term_size
            kitty_changed = kitty_key != last_kitty_key
            text_changed = frame != last_frame_text

            if resized or text_changed or kitty_changed:
                buf = [SYNC_START]
                if resized:
                    buf.append("\x1b[2J")
                    if last_kitty_key is not None:
                        buf.append(KITTY_CLEAR)
                        last_kitty_key = None
                if last_kitty_key is not None and kitty_key is None:
                    buf.append(KITTY_CLEAR)
                    last_kitty_key = None
                if resized or text_changed:
                    buf.append("\x1b[H")
                    buf.append(frame)
                    buf.append("\x1b[J")
                    last_frame_text = frame
                if kitty_seq and kitty_pos and (resized or kitty_changed):
                    buf.append(f"\x1b[{kitty_pos[0]};{kitty_pos[1]}H{kitty_seq}")
                    last_kitty_key = kitty_key
                buf.append(SYNC_END)
                sys.stdout.write("".join(buf))
                sys.stdout.flush()
                last_term_size = term_size

            if stdin_fd is not None:
                rlist, _, _ = select.select([stdin_fd], [], [], 0.25)
                if rlist:
                    ch = os.read(stdin_fd, 1).decode("utf-8", errors="ignore")
                    if ch in ("q", "\x03"):
                        break
                    if ch == "r":
                        renderer = RENDERERS[(RENDERERS.index(renderer) + 1) % len(RENDERERS)]
                        cache.clear()
                        last_frame_text = ""
                    elif ch == "c":
                        cam = "full" if cam == "bust" else "bust"
                        cache.clear()
                        last_frame_text = ""
                    elif ch == "k":
                        if packs:
                            pack_idx = -1 if pack_idx >= len(packs) - 1 else pack_idx + 1
                            cache.clear()
                            last_frame_text = ""
                    elif ch == "p":
                        preview_idx = -1 if preview_idx >= len(MOODS) - 1 else preview_idx + 1
                    elif ch == "a":
                        pinned_session = None
                        preview_idx = -1
                        poll()
                    elif ch == "s":
                        sess_list = (last_data or {}).get("sessions") or []
                        if sess_list:
                            ids = [s["session"] for s in sess_list]
                            idx = ids.index(pinned_session) if pinned_session in ids else -1
                            pinned_session = ids[(idx + 1) % len(ids)]
                            preview_idx = -1
                            poll()
            else:
                time.sleep(0.25)
    finally:
        if last_kitty_key is not None:
            sys.stdout.write(KITTY_CLEAR)
        if is_tty:
            sys.stdout.write("\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()
        if stdin_fd is not None and old_tty is not None:
            termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_tty)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
