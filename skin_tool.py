#!/usr/bin/env python3
"""
Snarling skin tool — stage, validate, and atomically publish a skin pair to the
on-device Snarling renderer, then ask it to reload.

Usage:
  skin_tool.py publish   --background PATH --border PATH   # stage+validate+publish+reload
  skin_tool.py reset                                          # clear pair + reload
  skin_tool.py status                                         # current skin state

Both PNGs must be 320x240. The border must be RGBA with real transparency.
The pair is staged in skins/staging/, validated, then moved atomically so
Snarling can never observe one old PNG and one new PNG.
"""

import argparse
import json
import os
import shutil
import sys
import tempfile
import urllib.request

SNARLING_DIR = os.path.dirname(os.path.abspath(__file__))
SKINS_ROOT = os.path.join(SNARLING_DIR, "skins")
CURRENT = os.path.join(SKINS_ROOT, "current")
STAGING = os.path.join(SKINS_ROOT, "staging")
SNARLING_URL = os.environ.get("SNARLING_URL", "http://127.0.0.1:5000")
WIDTH, HEIGHT = 320, 240


def _load_image(path):
    from PIL import Image
    img = Image.open(path)
    img.load()
    return img


def validate_pair(background_path, border_path):
    """Full pre-publication validation. Returns (errors:list, warnings:list)."""
    errors, warnings = [], []
    if not os.path.isfile(background_path):
        errors.append(f"background not found: {background_path}")
        return errors, warnings
    if not os.path.isfile(border_path):
        errors.append(f"border not found: {border_path}")
        return errors, warnings
    for name, path in (("background", background_path), ("border", border_path)):
        try:
            img = _load_image(path)
        except Exception as e:
            errors.append(f"{name} unreadable: {e}")
            return errors, warnings
        if img.format != "PNG":
            errors.append(f"{name} is {img.format}, not PNG")
        if img.size != (WIDTH, HEIGHT):
            # Auto-crop to 4:3 + resize handled by caller before staging; here it's fatal
            errors.append(f"{name} is {img.size[0]}x{img.size[1]}, need {WIDTH}x{HEIGHT}")
    if errors:
        return errors, warnings
    border = _load_image(border_path).convert("RGBA")
    alpha_min, _ = border.getchannel("A").getextrema()
    if alpha_min >= 255:
        errors.append("border has no transparency")
    opacity_pct = 100.0 - (sum(border.getchannel("A").histogram()[:200]) /
                           (WIDTH * HEIGHT) * 100.0)
    if 0 < opacity_pct < 10:
        warnings.append(f"border is nearly fully transparent ({opacity_pct:.1f}% opaque)")
    if opacity_pct > 85:
        warnings.append(f"border is very heavy ({opacity_pct:.1f}% opaque) — may obscure UI")
    return errors, warnings


def publish(background_path, border_path, skip_reload=False):
    errors, warnings = validate_pair(background_path, border_path)
    if errors:
        return {"ok": False, "stage": "validate", "errors": errors, "warnings": warnings}

    os.makedirs(STAGING, exist_ok=True)
    # Clean staging so a partial previous attempt can't leak in
    for f in os.listdir(STAGING):
        os.remove(os.path.join(STAGING, f))
    shutil.copy2(background_path, os.path.join(STAGING, "background.png"))
    shutil.copy2(border_path, os.path.join(STAGING, "border.png"))

    # Re-validate the staged copies (source of truth for what gets published)
    errors, warnings2 = validate_pair(
        os.path.join(STAGING, "background.png"),
        os.path.join(STAGING, "border.png"))
    warnings = warnings + warnings2
    if errors:
        return {"ok": False, "stage": "validate-staged", "errors": errors, "warnings": warnings}

    # Atomic swap: remove old current, rename staging -> current.
    # Snarling reload is triggered after this, so it never sees a half pair.
    backup = None
    if os.path.islink(CURRENT) or os.path.isdir(CURRENT):
        backup = tempfile.mkdtemp(prefix="skin-backup-")
        shutil.move(CURRENT, os.path.join(backup, "current"))
    os.rename(STAGING, CURRENT)

    result = {"ok": True, "stage": "published", "warnings": warnings, "backup": backup}
    if skip_reload:
        result["reload"] = {"skipped": True}
        return result

    reload_result, reload_err = call_reload()
    if reload_err:
        result["reload"] = {"error": reload_err}
        result["ok"] = False  # pair published but not confirmed applied
    else:
        result["reload"] = reload_result
        result["ok"] = reload_result.get("status") in ("applied", "original")
    return result


def reset(skip_reload=False):
    removed = False
    for path, is_dir in ((CURRENT, True),):
        if os.path.islink(path):
            os.remove(path)
            removed = True
        elif os.path.isdir(path):
            backup = tempfile.mkdtemp(prefix="skin-backup-")
            shutil.move(path, os.path.join(backup, "current"))
            removed = True
    result = {"ok": True, "stage": "cleared", "removed": removed}
    if skip_reload:
        result["reload"] = {"skipped": True}
        return result
    reload_result, reload_err = call_reload()
    if reload_err:
        result["reload"] = {"error": reload_err}
        result["ok"] = False
    else:
        result["reload"] = reload_result
        result["ok"] = reload_result.get("status") == "original"
    return result


def call_reload():
    try:
        req = urllib.request.Request(
            f"{SNARLING_URL}/skin/reload", data=b"", method="POST",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode()), None
    except Exception as e:
        return None, f"reload failed: {e}"


def status():
    try:
        with urllib.request.urlopen(f"{SNARLING_URL}/skin/status", timeout=5) as resp:
            sn = json.loads(resp.read().decode())
    except Exception as e:
        sn = {"error": str(e)}
    files = {}
    if os.path.isdir(CURRENT):
        files = os.listdir(CURRENT)
    return {"snarling": sn, "current_files": files, "dir": CURRENT}


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_pub = sub.add_parser("publish")
    p_pub.add_argument("--background", required=True)
    p_pub.add_argument("--border", required=True)
    p_pub.add_argument("--skip-reload", action="store_true")
    p_reset = sub.add_parser("reset")
    p_reset.add_argument("--skip-reload", action="store_true")
    sub.add_parser("status")
    args = ap.parse_args()

    if args.cmd == "publish":
        out = publish(args.background, args.border, args.skip_reload)
    elif args.cmd == "reset":
        out = reset(args.skip_reload)
    elif args.cmd == "status":
        out = status()
        out["ok"] = not out.get("snarling", {}).get("error")
    else:
        out = status()
        out["ok"] = not out.get("snarling", {}).get("error")
    print(json.dumps(out, indent=2))
    sys.exit(0 if out.get("ok") else 1)


if __name__ == "__main__":
    main()
