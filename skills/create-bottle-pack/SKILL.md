---
name: create-bottle-pack
description: Generate and install a custom Bottle-Buddy character sprite pack (with optional outfits and animated bits) from any image generation API or user artwork using cli/bottle-slice.py.
---

# Create a Bottle-Buddy Pack (`create-bottle-pack`)

Turn any character idea (or SillyTavern / PNGTuber art folder) into a live **Bottle-Buddy** pack in `~/.config/bottle/packs/<id>/` that renders crisply in 2×4 Braille phosphor, Halfblock, ASCII, and Retina Kitty graphics.

---

## Step 1: Design for Terminal Readability
Before generating, lock 3 tiny details with the user:
1. **Character concept & silhouette:** Bold silhouettes (big ears, headphones, antenna, hat, glasses) read 3× better in Braille than tiny realistic details.
2. **High-contrast palette:** Distinct hair/fur/chassis color + dark eyes so Braille dithering keeps eyes crisp and unlit while highlights glow.
3. **Pack ID & Name:** e.g. `volt` ("Volt"), `mochi` ("Mochi"), `pip` ("Pip").

---

## Step 2: Generate a Uniform 3×2 Expression Sheet
Use whichever image tool/API the user has configured (`OPENAI_API_KEY` `gpt-image-1`, Gemini Nano Banana, fal.ai, or local SD/Flux):

> **Prompt template (3×2 grid, 6 expressions):**
> *"A 3 columns by 2 rows character expression sprite sheet of [CHARACTER DESCRIPTION], cel-shaded with bold clean outlines and high-contrast colors, uniform bust framing in every cell, placed on a solid flat pure-magenta #FF00FF chroma-key background with NO text labels, NO grid lines, NO borders. Top row: (1) idle relaxed smile, (2) blinking peaceful eyes closed, (3) thinking pose with small floating spark/question motif. Bottom row: (4) working with tools/keyboard/wrench, (5) happy energetic grin, (6) comical failed/frazzled expression with X-eyes."*

---

## Step 3: Slice & Install with `bottle-slice.py`

```bash
uv run cli/bottle-slice.py sheet.png --id <pack-id> --name "<Display Name>" --grid 3x2
```

This automatically:
- Flood-fills out the solid chroma-key background (or preserves existing alpha if already transparent).
- Normalizes all 6 frames onto an identical `512×512` RGBA canvas (zero mood-switch jitter!).
- Extracts a vivid phosphor `chroma` color and writes `~/.config/bottle/packs/<pack-id>/pack.json`.

---

## Step 4 (Optional): Outfits, Bits & Auto-Triggers
- **Outfits:** Drop additional expression PNGs into `~/.config/bottle/packs/<id>/outfits/<outfit-name>/` (`idle.png`, `blink.png`, `talk.png`, `thinking.png`, `tools.png`, `failed.png`) — press `[o]` in `bottle-buddy.py` to cycle!
- **Animated Bits & Auto-Triggers:** Add optional `"bits"` (multi-frame sequences with `frames`, `fps`, `badge`) and `"triggers"` (`"tool:read"`, `"tool:bash"`, `"subagent:heavy"`, `"subagent:fast"`, `"mood:compacting"`) right into `pack.json`.
- **Preview immediately:** `uv run cli/bottle-buddy.py --pack <pack-id> --once`
