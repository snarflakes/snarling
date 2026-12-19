---
name: evolve
description: Snarling voice/visual skin changes: "evolve into X" generates and applies a new Snarling device skin; "return to your original form" reverts to default GUI.
---

# Evolve (Snarling Skin System)

Change Snarling's on-device visual form: user says "Evolve into X" → generate
a 320×240 background+border pair, publish it atomically, reload the renderer.
"Return to your original form" → clear the pair, reload.

## When to use
Invoke for any request to change Snarling's appearance/form ("evolve into a
jellyfish / a Bastard GAN Punk / something calm"). Invoke for reset requests
("return to your original form", "go back to normal", "revert").

## Artwork contract (generate both, always as a pair)

Call image_generate through the tool wrapper (openclaw_tool_call, id
"image_generate") with two separate calls (background, border), each 4:3,
count=1. Both run as background tasks; each completion arrives as a later
turn with the generated PNG path. Do not poll, re-call, or wait idly —
deliver/process what has already landed as turns arrive. If the wrapper
errors with "Tool tool_call not found", retry once; if a call still fails,
proceed with the assets you have and complete the missing one per the
recovery rule below.

Use the configured image generation tool (image_generate). Two assets:

- **background.png** — full-bleed landscape at **4:3**, delivered at
  **320×240**. Portrait, scene, or abstract. Color and texture must carry
  continuously through the center. Leave a soft, dark, low-contrast area of
  roughly **220×100 px behind the resting face** (center, slightly above
  vertical middle; the lower ~80 px will be covered by banner panels).
  Blend that area naturally — no visible box or cutout. Stronger shapes and
  brighter detail toward the sides/edges.
- **border.png** — matching **320×240 transparent PNG** overlay. Theme
  determines silhouette, thickness, color, texture, placement; may be
  irregular, asymmetrical, fragmented, extend inward. Transparency wherever
  the background should show through. Bold details clear of the live face
  (center ~160×80) and of the corner button labels, top status boxes, and
  bottom banner area. Border MUST contain transparency (validation rejects
  fully opaque borders).

Never draw a face, text, buttons, or status indicators — Snarling renders
those itself. If the generator returns a larger image, crop to 4:3 then
resize to 320×240 before delivery.

### Downscaling pixel-art sources: modal-cell, never LANCZOS (2026-12-07)
LANCZOS/nearest blur or alias authentic pixel art into mush on a 320×240
target (live-tested poorly). For any artwork that is already pixel art
(e.g. real NFT sprites pulled from IPFS), downscale by **modal-cell**:
each output pixel = the representative color of its source cell
(quantize //8, take modal bucket, use that bucket's true mean), then
composite sprites the same way. Result keeps hard edges and flat zones —
authentic grid-true pixels. Reserve LANCZOS for photographic/GAN-fuzzy
sources, then quiet the face zone with a feathered mask (see Brightness
section); modal-cell output only needs the brightness boosts. Generate both images in one
request/session so they coordinate.

### Recovery: wrong asset style
Generators frequently interpret "border" prompts on both calls and return
two frame-style images with no opaque full-bleed background. Do not retry
the pair blindly. Check what you actually received; if the background is
missing or border-styled, build a compliant background programmatically
(PIL): a vertical gradient from the border's palette, smooth and
low-contrast in the face zone, richer toward the edges. A programmatic
background under a strong border is a fully valid skin — publish the pair
once both meet the contract.

### Alpha transparency: generated overlays will have a fake background
The image model renders "transparent PNG" as a white/light neutral
checkerboard or flat fill — the returned file is opaque. Convert before
publishing: for each 320×240 px, make alpha=0 where the pixel is neutral
(max-min channel spread < ~14) AND light (all > ~200); keep everything
else opaque. This is key-color removal, not edge flood-fill — checkerboard
regions enclosed by the border would survive a flood-fill. Verify with
alpha-min after conversion (< 255) and check the cleared pixel share is
plausible (60-90% for an edge-hugging frame).

### Brightness for the small panel (learned from live apply tests)
Backlight dims to ~0.55 when Snar is away even with a skin active. Boost
the background (brightness ~1.5×, contrast ~1.1×) and the border
(saturation ~1.45×, contrast ~1.25×, brightness ~1.18×) before publish,
or the skin reads nearly black on the physical panel. Do not add any dark
plate behind the ASCII faces — Snarling renders them directly on the
artwork and dimming behind them reads as an opaque container.

## Run the pipeline in a subagent (never inline in main)

Main's job is coordination only: launch the two image_generate calls, collect
both asset paths from their completion turns, then spawn a disposable
subagent (sessions_spawn, mode=run) to preprocess and publish. Never
preprocess or publish inline in the main session. Asset-delivery turns in
main repeatedly arrive with a reduced tool profile that lacks exec, which
wedges the pipeline mid-work; a child turn runs with a full profile, and its
completion routes back through the normal completion path.

Spawn the child as soon as both asset paths are known, even when the arrival
turn itself has no exec: spawning needs no exec. The child brief must contain
both absolute source PNG paths, the preprocess contract from the artwork
section above (crop to 4:3, resize to 320x240, brightness/alpha rules), and
the publish command from the skin tool section. Main collects the spawned
child's receipt (exit code + reload status verbatim) and confirms to the user
only on that receipt.

If exec is missing in an asset-delivery turn, never declare stuck — hand the
paths to the spawned child and let it work.

## Publishing (skin tool)

The tool lives at `/home/openpi/.openclaw/workspace/snarling/skin_tool.py`
(it resolves the skins directory relative to itself; also usable from any
cwd via absolute path).

```bash
# Apply (stages → validates → atomic publish → POST /skin/reload):
python3 /home/openpi/.openclaw/workspace/snarling/skin_tool.py publish \
  --background /tmp/evolve-bg.png --border /tmp/evolve-border.png

# Reset (clears pair → POST /skin/reload → original GUI):
python3 /home/openpi/.openclaw/workspace/snarling/skin_tool.py reset

# Inspect:
python3 /home/openpi/.openclaw/workspace/snarling/skin_tool.py status
```

The tool exits 0 only when Snarling **confirmed** applied/original via its
/skin/reload response. Non-zero + JSON errors → report the failure to the
user; never claim success without the reload result. Any backup dir path in
the result is from an atomic swap of a previous skin (kept for safety).

## Rules

- Applying/resetting must **never** edit snarling.py, run generated code, or
  restart the Snarling service. Reload only touches skin data at runtime.
- Preprocess + publish always via subagent (see “Run the pipeline in a
  subagent”); main stays coordinator: generate → collect paths → spawn →
  relay the receipt.
- Always validate via the tool — it rejects wrong sizes, non-PNG, opaque
  borders, and incomplete pairs. Never hand-place PNGs into
  `snarling/skins/current/` directly; the atomic staging path prevents
  Snarling picking up one old PNG + one new PNG.
- Confirm to the user only on tool exit 0; report the applied status.
- If the OpenClaw instance runs on a different host than the Pi, transfer
  both staged PNGs to the Pi first (scp or the established file channel),
  then run publish there — publish+reload must happen on-device.

## Verification (before first real use)
1. No skin files → startup renders original GUI.
2. Voice: "Evolve into a jellyfish" → artwork generates, publish exits 0,
   Snarling reports applied, display updates on next redraw (~100 ms).
3. Publish an invalid pair → tool rejects; previous skin stays.
4. Voice: "Return to your original form" → reset exits 0, original GUI.
5. Restart with valid skin on disk → skin appears at startup.
6. At 320×240: approval + long notification readable on opaque cream
   panels over the custom border; ASCII faces float directly on artwork
   (no dim plate).

## Live-test lessons already encoded (do not re-derive)
- Layer order in snarling.py is background → border → face/UI; the border
  tool publishes pairs, never touches code. If a skin seems missing a
  layer on the panel, check `git log --oneline feat/skin-system` rather
  than re-publishing blindly.
