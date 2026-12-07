#!/bin/bash
# say — Bluetooth speaker TTS example (reference copy from the snarling project)
#
# This is a working example of the say script used by snarling to speak
# replies through a Bluetooth speaker (e.g. Bose Revolve+). Deployed at
# /home/<user>/bin/say on the device running snarling.py; wired in via
# the TTS_COMMAND env var in /etc/snarling.env.
#
# Highlights for other users:
#   - piper (local) primary voice + optional edge-tts neural voice
#   - Bluetooth preflight: connect-if-needed, profile re-select, NO bounce
#     (disconnect never required — profile re-select repairs the audio path)
#   - sink-state aware: wakes a suspended PipeWire node before rendering
#   - explicit Bose node targeting (bypasses default-sink routing drift)
#
# Note: the speaker MAC below is a placeholder — set SPEAKER_MAC to your
# own speaker (bluetoothctl devices shows it).
#
# say — speak text through the Bose Revolve+ via edge-tts (neural, far better
# pronunciation), with Piper as automatic offline fallback.
# Switch back to Piper permanently with TTS_ENGINE=piper.
# Usage:
#   say "text to speak"                 # edge-tts (default: Guy neural voice)
#   say -v aria "text"                 # pick an edge voice (see resolve_edge_voice)
#   say -s "text"                       # slow mode
#   say -f file.txt                     # speak contents of a text file
#   echo "text" | say                   # read from stdin
# Text is cleaned (emoji/markdown stripped, speech forms normalized,
# sentence-aware cap ~240 chars) unless --raw is given.
# Set NO_PLAY=1 to only render the audio and print its path (no playback).

VOICE_DIR="$HOME/.piper-voices"
VOICE="${PIPER_VOICE:-}"
RAW=0
OUTDIR="${TMPDIR:-/tmp}"
# TTS engine: "edge" (default, neural, needs internet) or "piper" (local).
ENGINE="${TTS_ENGINE:-piper}"  # TEMP 2026-12-06: piper primary while edge-tts/Andrew is 1006-down at MS; flip back with TTS_ENGINE=edge
# Edge default voice (male, warm). Override via EDGE_VOICE.
EDGE_VOICE="${EDGE_VOICE:-en-US-GuyNeural}"  # TEMP 2026-12-06: Andrew (Multilingual) 1006-down at MS; Guy verified working. Revert when Andrew recovers.
# Speech speed: slow mode => edge --rate=-15% / piper length-scale=1.15.
RATE="${EDGE_RATE:--10%}"   # default slightly slower (-10%) for natural pacing
LENGTH_SCALE="${PIPER_LENGTH_SCALE:-1.0}"
# Bose Revolve+ (paired/trusted). Override via SPEAKER_MAC if hardware changes.
SPEAKER_MAC="${SPEAKER_MAC:-00:00:00:00:00:00}"  # set to YOUR speaker MAC
SPEAKER_NODE="bluez_output.2C_41_A1_D3_2E_8B"  # PipeWire node name for the sink

while getopts "lf:v:rs" opt; do
  case "$opt" in
    l) VOICE="low" ;;
    f) TEXT_FILE="$OPTARG" ;;
    v) VOICE="$OPTARG" ;;
    r) RAW=1 ;;
    s) SLOW=1 ;;
    *) echo "usage: say [-l] [-f file] [-v voice] [-r] [-s] \"text\""; exit 2 ;;
  esac
done
shift $((OPTIND - 1))

# Engine-specific defaults + slow mode
if [ -z "$VOICE" ]; then
  if [ "$ENGINE" = "piper" ]; then VOICE="norman-medium"; else VOICE="$EDGE_VOICE"; fi
fi
if [ "${SLOW:-0}" = "1" ]; then
  RATE="-15%"
  LENGTH_SCALE="1.15"
fi

if [ -n "$TEXT_FILE" ]; then
  TEXT="$(cat "$TEXT_FILE")"
elif [ $# -gt 0 ]; then
  TEXT="$*"
else
  TEXT="$(cat)"
fi

[ -z "$TEXT" ] && { echo "say: no text given" >&2; exit 1; }

# ── Speaker preflight ────────────────────────────────────────────────
# Ensure the Bose is connected and visible to PipeWire BEFORE any TTS work.
# - If it dropped (idle dropout), reconnect once.
# - If it's not present/accessible after that, quietly exit 0 — nothing to play to.
# No fallback to other sinks: this script exists to drive the Bose.
preflight_sink() {
  local connected="no"
  if command -v bluetoothctl >/dev/null 2>&1; then
    if bluetoothctl info "$SPEAKER_MAC" >/dev/null 2>&1; then
      connected="$(bluetoothctl info "$SPEAKER_MAC" 2>/dev/null | awk -F': ' '/Connected/{print $2; exit}')"
      if [ "$connected" != "yes" ]; then
        bluetoothctl connect "$SPEAKER_MAC" >/dev/null 2>&1
        sleep 2
        connected="$(bluetoothctl info "$SPEAKER_MAC" 2>/dev/null | awk -F': ' '/Connected/{print $2; exit}')"
      fi
    fi
  fi
  [ "$connected" != "yes" ] && return 1

  # Connected on BT: verify PipeWire has the sink node AND that it is not
  # SUSPENDED (2026-12-06 19:44 owner-approved fix): a suspended node passes an
  # existence-only grep but carries no audio — speech renders silently and is
  # lost. Check state (running/idle = usable; suspended = wake it first).
  local sink_state="$(pw-dump 2>/dev/null | python3 -c "
import json,sys
d=json.load(sys.stdin)
for o in d:
    if o.get('type')=='PipeWire:Interface:Node':
        p=o.get('info',{}).get('props',{}) or {}
        if 'bluez_output.2C_41_A1_D3_2E_8B' in p.get('node.name',''):
            print(o.get('info',{}).get('state','unknown')); break" 2>/dev/null)"
  if [ "$sink_state" = "suspended" ]; then
    # WAKE ON SUSPEND: a stream start makes PipeWire attach the A2DP transport.
    sleep 3
    WAKE_TARGET="$(pw-dump 2>/dev/null | python3 -c "
import json,sys
d=json.load(sys.stdin)
for o in d:
    if o.get('type')=='PipeWire:Interface:Node':
        p=o.get('info',{}).get('props',{}) or {}
        if 'bluez_output.2C_41_A1_D3_2E_8B' in p.get('node.name',''):
            print(o['id']); break" 2>/dev/null)"
    WAKE_SRC="$(ffmpeg -loglevel error -f lavfi -i "sine=frequency=440:duration=0.3" -sample_fmt s16 "$OUTDIR/say-wake-$$.wav" -y 2>/dev/null && echo "$OUTDIR/say-wake-$$.wav")"
    [ -n "$WAKE_SRC" ] && [ -n "$WAKE_TARGET" ] && timeout 6 pw-cat --playback --target "$WAKE_TARGET" "$WAKE_SRC" >/dev/null 2>&1
    rm -f "$OUTDIR/say-wake-$$.wav"
    sink_state="$(pw-dump 2>/dev/null | python3 -c "
import json,sys
d=json.load(sys.stdin)
for o in d:
    if o.get('type')=='PipeWire:Interface:Node':
        p=o.get('info',{}).get('props',{}) or {}
        if 'bluez_output.2C_41_A1_D3_2E_8B' in p.get('node.name',''):
            print(o.get('info',{}).get('state','unknown')); break" 2>/dev/null)"
    echo "$(date +%F\ %T) say: sink was suspended — wake attempt, now: $sink_state" >> "$HOME/.say-errors.log"
  fi
  if [ "$sink_state" = "running" ] || [ "$sink_state" = "idle" ]; then
    return 0
  fi
  # Node absent or still suspended after wake — fall through to profile re-select + poll.
  local tries=0
  while [ $tries -lt 5 ]; do
    if command -v pw-dump >/dev/null 2>&1; then
      pw-dump 2>/dev/null | python3 -c "
import json,sys
d=json.load(sys.stdin)
for o in d:
    if o.get('type')=='PipeWire:Interface:Node':
        p=o.get('info',{}).get('props',{}) or {}
        if 'bluez_output.2C_41_A1_D3_2E_8B' in p.get('node.name',''):
            st=o.get('info',{}).get('state','unknown')
            if st in ('running','idle'): print('OK')
            break" 2>/dev/null | grep -q OK && return 0
    elif command -v wpctl >/dev/null 2>&1; then
      wpctl status 2>/dev/null | grep -q "bluez_output.2C_41_A1_D3_2E_8B" && return 0
    fi
    sleep 1
    tries=$((tries + 1))
  done

  # NO-BOUNCE POLICY (2026-12-06 18:03, project directive): the original say
  # NEVER disconnected the speaker — it went straight to connect + output. The
  # bounce was found today to KILL healthy links (sink 96 alive at 18:02 after
  # the 18:01 bounce skipped the audio). Policy now: if sink missing while
  # connected, re-select the profile directly (no disconnect), poll, and only
  # skip if genuinely still absent.

  # PROFILE RE-SELECT (no bounce): fix a profile-less card without touching the
  # link itself:
  if command -v wpctl >/dev/null 2>&1; then
    CARD_ID="$(wpctl status 2>/dev/null | sed -n '/Devices:/,/Audio:/p' | grep -B1 "Bose Revolve" | grep -oE "[0-9]+\." | head -1 | tr -d '.')"
    if [ -n "$CARD_ID" ]; then
      wpctl set-profile "$CARD_ID" a2dp-sink >/dev/null 2>&1
      sleep 2
    fi
  fi
  # Poll up to 70s for sink to appear (profile re-select usually <5s).
  tries=0
  while [ $tries -lt 70 ]; do
    if command -v pw-dump >/dev/null 2>&1; then
      pw-dump 2>/dev/null | grep -q '"node.name": "bluez_output.2C_41_A1_D3_2E_8B' && return 0
    elif command -v wpctl >/dev/null 2>&1; then
      wpctl status 2>/dev/null | grep -q "bluez_output.2C_41_A1_D3_2E_8B" && return 0
    fi
    sleep 1
    tries=$((tries + 1))
  done
  return 1
}

if [ "${NO_PLAY:-0}" = "0" ] && ! preflight_sink; then
  # Speaker not present or accessible — log quietly and exit silently.
  echo "$(date +%F\ %T) say: skipped — Bose ($SPEAKER_MAC) not connected/accessible" >> "$HOME/.say-errors.log"
  exit 0
fi

if [ "$RAW" -eq 0 ]; then
  # Full cleanup pass: strip emoji/symbols, normalize speech forms,
  # expand abbreviations, collapse whitespace, sentence-aware cap at ~240 chars.
  TEXT="$(printf '%s' "$TEXT" | python3 -c '
import sys, re

t = sys.stdin.read()

# Strip high Unicode emoji/symbols but keep useful punctuation
t = "".join(ch for ch in t if ord(ch) < 0x1F000 or ch in ".,!? °:$%/-")

# Temperatures
t = re.sub(r"\b(-?\d+(?:\.\d+)?)\s*°?\s*[Ff]\b", r"\1 degrees Fahrenheit", t)
t = re.sub(r"\b(-?\d+(?:\.\d+)?)\s*°?\s*[Cc]\b", r"\1 degrees Celsius", t)

# Compact times: 820pm -> 8:20 P M
def compact_time(m):
    digits = m.group(1)
    period = "A M" if m.group(2).lower() == "am" else "P M"
    if len(digits) == 3:
        hour = int(digits[0])
        minute = digits[1:]
    else:
        hour = int(digits[:2])
        minute = digits[2:]
    if not (1 <= hour <= 12 and 0 <= int(minute) <= 59):
        return m.group(0)
    return f"{hour}:{minute} {period}"

t = re.sub(r"\b(\d{3,4})\s*(am|pm)\b", compact_time, t, flags=re.I)

# Normal times: 8:20pm -> 8:20 P M
t = re.sub(
    r"\b(\d{1,2}:\d{2})\s*(am|pm)\b",
    lambda m: m.group(1) + " " +
              ("A M" if m.group(2).lower() == "am" else "P M"),
    t,
    flags=re.I
)

# Percent
t = re.sub(r"(\d+(?:\.\d+)?)%", r"\1 percent", t)

# Basic dollars
t = re.sub(r"\$(\d+(?:\.\d+)?)", r"\1 dollars", t)

# Common abbreviations that TTS engines mispronounce
ABBREVS = {
    r"\bLA\b": "Los Angeles",
    r"\bNYC\b": "New York City",
    r"\bSF\b": "San Francisco",
    r"\bUK\b": "United Kingdom",
    r"\bUS\b": "United States",
    r"\bUSA\b": "U S A",
    r"\bDC\b": "D C",
    r"\bGPS\b": "G P S",
    r"\bAI\b": "A I",
    r"\bAPI\b": "A P I",
    r"\bURL\b": "U R L",
    r"\bSMS\b": "S M S",
    r"\bHTML\b": "H T M L",
    r"\bHTTP\b": "H T T P",
    r"\bHTTPS\b": "H T T P S",
    r"\bVPN\b": "V P N",
    r"\bWiFi\b": "Wi Fi",
    r"\bCPU\b": "C P U",
    r"\bGPU\b": "G P U",
    r"\bRAM\b": "R A M",
    r"\bSSD\b": "S S D",
    r"\bUSB\b": "U S B",
    r"\bBT\b": "Bluetooth",
    r"\bLED\b": "L E D",
    r"\bLCD\b": "L C D",
    r"\bPDF\b": "P D F",
    r"\bFAQ\b": "F A Q",
    r"\bPIN\b": "P I N",
    r"\bATM\b": "A T M",
    r"\bTV\b": "T V",
    r"\bDVD\b": "D V D",
    r"\bCD\b": "C D",
    r"\bOK\b": "O K",
    r"\bID\b": "I D",
    r"\bVIP\b": "V I P",
    r"\bCEO\b": "C E O",
    r"\bCTO\b": "C T O",
    r"\bCFO\b": "C F O",
    r"\bCOO\b": "C O O",
    r"\bHR\b": "H R",
    r"\bPR\b": "P R",
    r"\bSEO\b": "S E O",
    r"\bTTS\b": "text to speech",
    r"\bSTT\b": "speech to text",
    r"\bLLM\b": "L L M",
    r"\bML\b": "machine learning",
}
for pattern, replacement in ABBREVS.items():
    t = re.sub(pattern, replacement, t, flags=re.I)

# Day/month abbreviations — case-sensitive so prose words ("the cat sat",
# "the sun") are untouched; date stamps ("Tue Oct 20") expand cleanly.
DATE_WORDS = {
    r"\bMon\b": "Monday",
    r"\bTues\b": "Tuesday",
    r"\bTue\b": "Tuesday",
    r"\bWeds\b": "Wednesday",
    r"\bWed\b": "Wednesday",
    r"\bThurs\b": "Thursday",
    r"\bThur\b": "Thursday",
    r"\bThu\b": "Thursday",
    r"\bFri\b": "Friday",
    r"\bSat\b": "Saturday",
    r"\bSun\b": "Sunday",
    r"\bJan\b": "January",
    r"\bFeb\b": "February",
    r"\bMar\b": "March",
    r"\bApr\b": "April",
    r"\bJun\b": "June",
    r"\bJul\b": "July",
    r"\bAug\b": "August",
    r"\bSept\b": "September",
    r"\bSep\b": "September",
    r"\bOct\b": "October",
    r"\bNov\b": "November",
    r"\bDec\b": "December",
}
for pattern, replacement in DATE_WORDS.items():
    t = re.sub(pattern, replacement, t)  # no re.I — capitalized date stamps only

# Collapse whitespace
t = re.sub(r"\s+", " ", t).strip()

# Sentence-aware cap
if len(t) > 240:
    cut = max(
        t.rfind(".", 0, 240),
        t.rfind("!", 0, 240),
        t.rfind("?", 0, 240)
    )
    t = t[:cut + 1] if cut > 80 else t[:240]

print(t)
')"
fi

# ── TTS generation ─────────────────────────────────────────────────
# Edge voices: full name (en-US-...) or friendly shorthand (Guy, Aria...).
resolve_edge_voice() {
  case "$1" in
    guy|guy-neural) echo "en-US-GuyNeural" ;;
    aria|aria-neural) echo "en-US-AriaNeural" ;;
    jenny|jenny-neural) echo "en-US-JennyNeural" ;;
    emma|emma-neural) echo "en-US-EmmaNeural" ;;
    brian|brian-neural) echo "en-US-BrianNeural" ;;
    michelle|michelle-neural) echo "en-US-MichelleNeural" ;;
    christopher|christopher-neural) echo "en-US-ChristopherNeural" ;;
    eric|eric-neural) echo "en-US-EricNeural" ;;
    ana|ana-neural) echo "en-US-AnaNeural" ;;
    ava|ava-neural) echo "en-US-AvaNeural" ;;
    andrew|andrew-neural) echo "en-US-AndrewNeural" ;;
    low) echo "en-US-AriaNeural" ;;          # -l → female voice on edge
    *) echo "$1" ;;                          # full-name passthrough
  esac
}

# piper_speak: render with Piper (local fallback). Returns 0 on success.
piper_speak() {
  local PVOICE="$1"
  local MODEL=""
  if [ -f "$VOICE_DIR/en_US-$PVOICE.onnx" ]; then
    MODEL="$VOICE_DIR/en_US-$PVOICE.onnx"
  elif [ -f "$VOICE_DIR/en_US-amy-$PVOICE.onnx" ]; then
    MODEL="$VOICE_DIR/en_US-amy-$PVOICE.onnx"
  fi
  if [ -z "$MODEL" ]; then
    # EDGE voices don't exist for Piper — fall back to the default Piper voice.
    [ -f "$VOICE_DIR/en_US-norman-medium.onnx" ] && MODEL="$VOICE_DIR/en_US-norman-medium.onnx"
  fi
  if [ -z "$MODEL" ]; then
    echo "say: no piper voice model for '$PVOICE' in $VOICE_DIR" >&2
    return 1
  fi
  printf '%s' "$TEXT" | "$HOME/.local/bin/piper" --model "$MODEL" --length-scale "$LENGTH_SCALE" --output_file "$WAV" || {
    echo "say: piper failed" >&2
    return 1
  }
  return 0
}

GENERATED=0
if [ "$ENGINE" = "edge" ]; then
  EDGE_BIN="$HOME/.venvs/edge-tts/bin/edge-tts"
  EVOICE="$(resolve_edge_voice "$VOICE")"
  WAV="$OUTDIR/say-$$.mp3"
  if [ -x "$EDGE_BIN" ]; then
    # NB: edge-tts requires --rate=<value> (equals form); "--rate -15%" is
    # rejected because the value starts with '-'. Same for any dash-leading arg.
    if "$EDGE_BIN" --voice "$EVOICE" --rate="$RATE" --text "$TEXT" --write-media "$WAV" 2>>"$HOME/.say-errors.log"; then
      GENERATED=1
    else
      echo "$(date +%F\ %T) say: edge-tts failed for '$EVOICE' — falling back to piper" >> "$HOME/.say-errors.log"
    fi
  else
    echo "say: edge-tts binary missing at $EDGE_BIN — falling back to piper" >&2
  fi
fi

if [ "$GENERATED" != "1" ]; then
  WAV="$OUTDIR/say-$$.wav"
  if ! piper_speak "$VOICE"; then
    exit 1
  fi
fi

if [ "${NO_PLAY:-0}" = "1" ]; then
  echo "$WAV"
else
  # Pre-roll: wake the (possibly suspended) BT sink with 0.6s silence before speech,
  # otherwise the first ~1s gets eaten by Bluetooth link renegotiation.
  # 2026-11-29: merged pre-roll + speech into ONE wav played by ONE ffplay —
  # the old two-stream version stalled on the second link setup, and ffplay's
  # small default buffer underran on CPU load (garbled speech). A raised
  # PIPEWIRE_LATENCY gives the sink a real buffer to ride out load spikes.
  PREROLL="$OUTDIR/say-preroll-$$.wav"
  ffmpeg -loglevel error -f lavfi -i anullsrc=r=22050:cl=mono -t 0.6 -sample_fmt s16 "$PREROLL" -y
  COMBINED="$OUTDIR/say-combined-$$.wav"
  ffmpeg -loglevel error -i "$PREROLL" -i "$WAV" -filter_complex "[0:a][1:a]concat=n=2:v=0:a=1[aout]" -map "[aout]" -ar 22050 -ac 1 -sample_fmt s16 "$COMBINED" -y
  # 2026-12-06 (owner-verified): ffplay routed to the PipeWire DEFAULT sink, which
  # drifts off the Bose during profile churn — audio rendered but never heard.
  # pw-cat --target <node> pins playback to the Bose directly (verified working:
  # pw-cat --target 96 /tmp/direct-test.wav played on the speaker).
  BOSE_NODE="$(pw-dump 2>/dev/null | python3 -c "
import json,sys
d=json.load(sys.stdin)
for o in d:
    if o.get('type')=='PipeWire:Interface:Node':
        p=o.get('info',{}).get('props',{}) or {}
        if 'bluez_output.2C_41_A1_D3_2E_8B' in p.get('node.name',''):
            print(o['id'])
            break
" 2>/dev/null | head -1)"
  if [ -n "$BOSE_NODE" ]; then
    pw-cat --playback --target "$BOSE_NODE" "$COMBINED" 2>>"$HOME/.say-errors.log" &
    wait
  else
    # fallback: no Bose sink node found — old ffplay default route
    PIPEWIRE_LATENCY="22050/2048" ffplay -autoexit -nodisp -loglevel error "$COMBINED" 2>>"$HOME/.say-errors.log" &
    wait
  fi
  rm -f "$WAV" "$PREROLL" "$COMBINED"
fi
