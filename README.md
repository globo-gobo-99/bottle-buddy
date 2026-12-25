# Bottle-Buddy

Live animated AI companion for **Pi Roam** — both as a browser side pane (**+ → Bottle-Buddy**) and as a subscribed **Kitty / Braille / ASCII** terminal renderer (`cli/bottle-buddy.py`) that runs inside Ghostty, `rcarmo.webterm`, tmux, or any desktop CRT/holographic display (pre-staged for desktop companion hardware like Razer AVA).

## Features

- **Live agent state without waking idle workers:** Subscribes to `AgentKind` and `SessionPresence` on the server to reflect `idle`, `thinking`, `tools` (with live tool chips), `compacting`, `working`, `failed`, and `stopped`.
- **100% character-agnostic engine + bring-your-own sprite packs:** Ships with a built-in animated SVG buddy. Drop custom PNG/WebP/GIF sprite packs and PiP props into `~/.config/bottle-packs/<pack>/pack.json` (or `BOTTLE_PACKS_DIR`) — zero personal art is ever baked into the plugin repo.
- **Agent-driven emotes, bubbles, PiP props, and multi-speaker switching:** Exposes `bottle__buddy__emote` for agents (and loopback-gated `POST /bottle/emote` + `GET /bottle/state` for voice bridges and TTY clients) with optional `mood`, `bubble`, `pip`, `speaker`, and `pack` overrides.
- **Zero-flicker TTY client (`cli/bottle-buddy.py`):**
  - **HD Kitty Graphics Protocol** (`--render kitty`, auto-detected in Ghostty & `rcarmo.webterm` via `PI_IMAGE_PROTOCOL=kitty`)
  - **High-pass unsharp Bayer-dithered truecolor 2×4 Braille** (`--render braille`, with `[c]` `CAM:BUST` / `CAM:FULL` toggle)
  - **Animated Unicode ASCII fallback** (`--render ascii` or zero-dependency `cli/bottle-buddy.mjs`)

## Install

> **Prerequisites (bare Linux VMs):** `pi-roam plugin install git:...` requires system `git` and `npm` on `PATH` (e.g. `sudo apt-get install -y git npm` on Debian/Ubuntu), since Pi Roam bundles `node` without `npm`.

```bash
pi-roam plugin install git:github.com/globo-gobo-99/bottle-buddy --yes
pi-roam plugin on bottle.buddy
```

## Run the TTY Companion (Ghostty / `rcarmo.webterm` / terminal)

```bash
uv run cli/bottle-buddy.py
```

Keys: `[r]` cycle renderer (`kitty` / `braille` / `ascii`), `[c]` toggle `CAM:BUST`/`CAM:FULL`, `[k]` cycle sprite pack, `[p]` preview moods, `[s]` cycle session, `[q]` quit.

## Custom Sprite Pack Format (`~/.config/bottle-packs/<id>/pack.json`)

```json
{
  "name": "My Companion",
  "sprites": {
    "idle": "idle.png",
    "thinking": "thinking.png",
    "tools": "tools.png",
    "working": "working.png",
    "compacting": "compacting.png",
    "failed": "failed.png",
    "stopped": "stopped.png"
  },
  "props": {
    "coffee": "props/coffee.png"
  }
}
```
