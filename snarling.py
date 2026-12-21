
#!/usr/bin/env python3
"""
snarling-style Creature for DisplayHAT Mini
Screen: 320x240, rotated 180 degrees
"""

from displayhatmini import DisplayHATMini
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
import time
import math
import random
import signal
import sys
import os
import json
import threading
import queue
import tempfile
import shutil
import time

# Fix output buffering so print statements show up immediately in logs
sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

# Debug log file for tracking issues
def append_log(msg):
    try:
        with open("/tmp/snarling-debug.log", "a") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except:
        pass

# Import OpenClaw integration
# OpenClaw polling client removed — state is now set via direct /state API from the plugin
OPENCLAW_AVAILABLE = False

# Environmental event posting to OpenClaw plugin
ENVIRONMENTAL_EVENTS_ENABLED = True  # Set to False to disable posting events to OpenClaw

# ── OpenClaw gateway connection ─────────────────────────────────────────────
# Snarling talks to the OpenClaw gateway (HTTP + WebSocket) to deliver approval
# responses, notification feedback, environmental events, and voice input.
#
# Configure with environment variables (recommended: set them in the systemd
# service or snarling.env — see README "Configure the gateway token"):
#   OPENCLAW_GATEWAY_TOKEN   auth token for the gateway (required for callbacks)
#   OPENCLAW_GATEWAY_URL     base URL (default: http://localhost:18789)
GATEWAY_URL = os.environ.get("OPENCLAW_GATEWAY_URL", "http://localhost:18789").rstrip("/")
GATEWAY_TOKEN = os.environ.get("OPENCLAW_GATEWAY_TOKEN", "")

def _gateway_ws_url():
    """WebSocket URL derived from GATEWAY_URL."""
    ws_base = GATEWAY_URL.replace("http://", "ws://").replace("https://", "wss://")
    return f"{ws_base}/ws"

if not GATEWAY_TOKEN:
    raise RuntimeError(
        "OPENCLAW_GATEWAY_TOKEN is not set. "
        "For systemd installs, configure /etc/snarling.env "
        '(see README "Configure the gateway token"). '
        "For manual runs: OPENCLAW_GATEWAY_TOKEN=*** python snarling.py"
    )

# Screen dimensions
WIDTH = DisplayHATMini.WIDTH
HEIGHT = DisplayHATMini.HEIGHT

# States
STATE_SLEEPING = "sleeping"
STATE_PROCESSING = "processing"
STATE_COMMUNICATING = "communicating"
STATE_ERROR = "error"
STATE_AWAITING_APPROVAL = "awaiting_approval"
STATE_NOTIFYING = "notifying"
STATE_LISTENING = "listening"

# Color constants
COLOR_BG = (26, 26, 46)       # Deep charcoal #1A1A2E
COLOR_TEXT = (255, 255, 255)
COLOR_SLEEP = (100, 150, 255)
COLOR_PROCESS = (255, 168, 148)  # Light melon
COLOR_COMM = (0, 255, 220)
COLOR_ERROR = (255, 80, 80)
COLOR_LISTEN = (0, 200, 180)  # Teal for listening state

# New design system colors
COLOR_BG_NEW = (26, 26, 46)        # Deep charcoal #1A1A2E
COLOR_INNER_FRAME = (255, 255, 255) # White inner frame
COLOR_BUTTON_INDICATOR = (80, 80, 100)  # Soft grey for button hints
COLOR_STATUS_BOX = (255, 255, 255)  # White status boxes
COLOR_STATUS_DIM = (60, 60, 80)    # Dim/off status boxes
COLOR_BANNER_BG = (242, 236, 225)   # Cream banner panel #F2ECE1
COLOR_BANNER_INK = (55, 48, 42)     # Warm near-black text on the cream panel
COLOR_BANNER_ACCENT = (150, 60, 55) # Warm red for banner headers on cream
COLOR_SEPARATOR = (255, 255, 255)  # White separator line

# ── Voice VAD configuration ────────────────────────────────────────────────
# Silero VAD–controlled recording: X button records while you speak, stopping
# after trailing silence instead of a fixed duration. All values env-overridable.
# Fallback when VAD is disabled/unavailable: fixed-duration recording.
VAD_ENABLED = os.environ.get("VAD_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
VAD_THRESHOLD = float(os.environ.get("VAD_THRESHOLD", "0.5"))          # speech prob to START speech
VAD_THRESHOLD_STOP = VAD_THRESHOLD * 0.7                                # hysteresis: prob to stay in speech
VAD_SPEECH_START_TIMEOUT = float(os.environ.get("VAD_SPEECH_START_TIMEOUT", "5.0"))  # wait for speech to begin
VAD_SILENCE_STOP_SEC = float(os.environ.get("VAD_SILENCE_STOP_SEC", "1.5"))          # trailing silence to stop
VAD_MAX_RECORD_SEC = float(os.environ.get("VAD_MAX_RECORD_SEC", "30.0"))             # absolute cap
VAD_MIN_SPEECH_SEC = float(os.environ.get("VAD_MIN_SPEECH_SEC", "0.25"))             # reject clicks/bumps
VAD_PRE_ROLL_SEC = float(os.environ.get("VAD_PRE_ROLL_SEC", "0.4"))                 # audio kept before speech onset
VAD_TAIL_SEC = float(os.environ.get("VAD_TAIL_SEC", "0.2"))                          # audio kept after speech ends
VAD_FALLBACK_RECORD_SEC = float(os.environ.get("VAD_FALLBACK_RECORD_SEC", "20.0"))  # fixed duration fallback
VAD_SAMPLE_RATE = 16000                   # Silero-native; WAV stays OpenAI-compatible
VAD_CHUNK_SAMPLES = 512                   # 32 ms at 16 kHz — Silero's required chunk size

# ── Text-to-speech notifications (optional) ────────────────────────────────
# Engine-agnostic: TTS_COMMAND is a full command line that reads the message
# text on STDIN and blocks until playback finishes (e.g. /home/openpi/bin/say).
# If TTS_COMMAND is empty, TTS is silently inert even when enabled.
TTS_ENABLED = os.environ.get("TTS_ENABLED", "true").lower() in ("1", "true", "yes")
TTS_COMMAND = os.environ.get("TTS_COMMAND", "")   # e.g. /home/openpi/bin/say
TTS_MAX_CHARS = int(os.environ.get("TTS_MAX_CHARS", "200"))

# Design system dimensions
BORDER_MARGIN = 5             # Outer border margin from screen edges
BORDER_RADIUS = 18            # Outer border corner radius
BORDER_WIDTH = 5              # Outer border stroke width
INNER_FRAME_INSET = 10        # Inner frame inset from outer border
INNER_FRAME_WIDTH = 1         # Inner frame stroke width
BUTTON_W = 20                 # Button indicator width
BUTTON_H = 14                 # Button indicator height
BUTTON_RADIUS = 4             # Button indicator corner radius
BUTTON_MARGIN = 8             # Button indicator margin from inner frame
STATUS_BOX_SIZE = 8           # Status box size (px)
STATUS_BOX_GAP = 4            # Gap between status boxes
STATUS_BOX_Y = 0              # Will be calculated relative to top
BANNER_HEIGHT = 80            # Banner area height when visible

# ── Skin system (Evolve into…) ──────────────────────────────────────────────
# Optional static skin layers: skins/current/{background.png,border.png}.
# Directory resolved relative to snarling.py so the CWD never matters
# (skins/current may be a symlink for atomic pair publication).
SKIN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skins", "current")

# Optional mood glow for custom skin borders. The border artwork keeps its
# own colors; snarling tints feathered masks (derived from the border's own
# alpha silhouette) with the state color so the frame reacts to thinking /
# talking / approval. "tint" = state-color glow, "accent" = neutral white
# wake glow, "off" = static border (original behavior). Sleep never glows.
SKIN_BORDER_GLOW = os.environ.get("SKIN_BORDER_GLOW", "off").strip().lower()


def _build_glow_masks(border_rgba):
    """Derive skin-border glow masks from the border's own alpha silhouette.

    Outer halo: dilated + feathered copy of the silhouette — traces every
    curve and protrusion of the artwork. Inner coastline: successive erosion
    shells of the empty interior, brightest nearest the border — a distance
    ramp that hugs the frame's unique inner edge with no per-skin tuning.
    """
    alpha = border_rgba.getchannel("A")
    solid = alpha.point(lambda v: 255 if v > 128 else 0)
    outer = solid.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(3))
    empty = solid.point(lambda v: 255 - v)
    # Inner coastline: successive 1-px erosion shells of the empty interior;
    # each ring is exactly one step from the border, weighted to decay outward
    # so the glow hugs the frame's inner curve and dies by ~10px in. Open
    # interior (face zone) stays at 0 — verified 200 at ring 1, 0 at center.
    inner = Image.new("L", alpha.size, 0)
    ring = empty
    for strength in (200, 170, 140, 110, 85, 60, 40, 25, 12, 5):
        eroded = ring.filter(ImageFilter.MinFilter(3))
        shell = ImageChops.subtract(ring, eroded)
        inner = ImageChops.lighter(inner, shell.point(lambda v, s=strength: min(255, (v * s) // 255)))
        ring = eroded
        if not ring.getbbox():
            break
    return outer, inner


def _validate_skin_pair(dirpath):
    """Load and validate a skin pair as a unit.

    Returns (background, border, error):
      - both files absent          -> (None, None, None)          # original GUI
      - pair valid                 -> (RGBImage, RGBAImage, None) # apply
      - one missing / invalid      -> (None, None, reason_str)    # keep current

    background.png and border.png must both be 320x240 PNGs; the border must
    contain transparency (at least one pixel with alpha < 255).
    """
    bg_path = os.path.join(dirpath, "background.png")
    border_path = os.path.join(dirpath, "border.png")
    has_bg = os.path.isfile(bg_path)
    has_border = os.path.isfile(border_path)

    if not has_bg and not has_border:
        return None, None, None

    if has_bg != has_border:
        missing = "background.png" if not has_bg else "border.png"
        return None, None, f"incomplete pair: {missing} missing"

    try:
        bg = Image.open(bg_path)
        bg.load()
        if bg.size != (WIDTH, HEIGHT) or bg.format != "PNG":
            return None, None, f"background.png invalid: size={bg.size} format={bg.format} (need 320x240 PNG)"
        bg = bg.convert("RGB")
    except Exception as e:
        return None, None, f"background.png unreadable: {e}"

    try:
        border = Image.open(border_path)
        border.load()
        if border.size != (WIDTH, HEIGHT) or border.format != "PNG":
            return None, None, f"border.png invalid: size={border.size} format={border.format} (need 320x240 PNG)"
        border = border.convert("RGBA")
        alpha_min, _ = border.getchannel("A").getextrema()
        if alpha_min >= 255:
            return None, None, "border.png has no transparency (fully opaque)"
    except Exception as e:
        return None, None, f"border.png unreadable: {e}"

    return bg, border, None

# Notification LED colors by priority
NOTIFY_LED_COLORS = {
    'high': (0.5, 0.15, 0.0),      # Red-orange (50%)
    'normal': (0.5, 0.3, 0.0),     # Yellow-orange (50%)
    'low': (0.5, 0.5, 0.0),        # Yellow (50%)
}

# Pwnagotchi-style ASCII face expressions with animations

class SileroVAD:
    """Silero VAD via ONNX Runtime — no torch dependency.

    Uses the official silero_vad.onnx bundled with the silero-vad pip package.
    Hand-rolled session/state handling (the package's own OnnxWrapper imports torch).
    Chunked streaming API: feed 512-sample (32 ms @ 16 kHz) PCM16 chunks.

    Fails soft: __init__ records the reason in self.error; callers check .ok.
    """

    CHUNK = 512      # samples @ 16 kHz
    CONTEXT = 64     # context samples carried between chunks (per Silero spec)

    def __init__(self):
        self.error = None
        self._session = None
        self._h = None
        self._ctx = None
        try:
            import numpy as np
            import onnxruntime
            global np
            self._np = np
            opts = onnxruntime.SessionOptions()
            opts.inter_op_num_threads = 1
            opts.intra_op_num_threads = 1   # Pi: single thread is fastest + lightest
            model_path = self._locate_model()
            if not model_path:
                self.error = "silero_vad.onnx model not found (pip install silero-vad --no-deps)"
                return
            self._session = onnxruntime.InferenceSession(
                model_path, providers=['CPUExecutionProvider'], sess_options=opts)
            self.reset()
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            self._session = None

    @staticmethod
    def _locate_model():
        """Find silero_vad.onnx — bundled with silero-vad wheel, or env override."""
        candidates = []
        env_path = os.environ.get("VAD_MODEL_PATH")
        if env_path:
            candidates.append(env_path)
        # silero-vad package dir (importlib approach fails when the package's
        # __init__ imports torch — locate the wheel path directly instead)
        for site in sys.path:
            cand = os.path.join(site, 'silero_vad', 'data', 'silero_vad.onnx')
            candidates.append(cand)
        for c in candidates:
            if c and os.path.exists(c):
                return c
        return None

    @property
    def ok(self):
        return self._session is not None

    def reset(self):
        """Reset RNN state for a new recording session."""
        n = self._np
        self._h = n.zeros((2, 1, 128), dtype=n.float32)
        self._ctx = n.zeros((1, self.CONTEXT), dtype=n.float32)

    def prob(self, pcm_int16_chunk):
        """Speech probability for one 512-sample PCM16 chunk (32 ms @ 16 kHz)."""
        n = self._np
        x = n.frombuffer(pcm_int16_chunk, dtype=n.int16).astype(n.float32) / 32768.0
        x = x.reshape(1, -1)
        full = n.concatenate([self._ctx, x], axis=1)
        out, h_new = self._session.run(None, {
            'input': full,
            'state': self._h,
            'sr': n.array(16000, dtype=n.int64),
        })
        self._h = h_new
        self._ctx = full[:, -self.CONTEXT:]
        return float(out[0][0])


def _find_vad():
    """Create a SileroVAD if enabled and available; log outcome. Returns (vad, None) or (None, reason)."""
    if not VAD_ENABLED:
        return None, "VAD_ENABLED=false"
    try:
        vad = SileroVAD()
    except Exception as e:
        return None, f"VAD init exception: {e}"
    if not vad.ok:
        return None, vad.error or "unknown VAD init failure"
    return vad, None

    """Pwnagotchi-style Unicode face expressions"""

class FaceExpressions:
    """Pwnagotchi-style Unicode face expressions"""

    # Sleeping faces - calm, resting
    SLEEP = ['(⇀‿‿↼)', '(≖‿‿≖)']

    # Processing faces - focused, working
    PROCESSING = ['(◕‿‿◕)', '(•‿‿•)', '(-__-)', '(✜‿‿✜)']

    # Communicating faces - excited, talking
    COMMUNICATING = ['(ᵔ◡◡ᵔ)', '(°▃▃°)', '(⌐■_■)', '(☼‿‿☼)']

    # Error faces - distressed, broken
    ERROR = ['(╥☁╥ )', '(-_-\')', '(☓‿‿☓)', '(#__#)']

    # Awaiting approval faces - alert, watching
    AWAITING_APPROVAL = ['( ⚆_⚆)', '(☉_☉ )']

    # Listening faces - attentive, ears perked
    LISTENING = ['( ◠‿◠ )', '( ◕‿◕ )', '( ◑‿◑ )']

    # Notification faces - priority-based
    # High: urgent, demanding attention
    NOTIFY_HIGH = ['(☉_☉)', '(ಠ_ಠ)', '(⚠_⚠)']
    # Normal: informative, curious, aware
    NOTIFY_NORMAL = ['(•_•)', '(◡_◡)', '(⊙_⊙)', '(◉_◉)']
    # Low: gentle, slight perk, relaxed
    NOTIFY_LOW = ['(◠‿◠)']

    # Proximity-aware faces (used when sleeping + someone detected)
    PROXIMITY_APPROACHING = ['(⊙◡⊙)', '(☉.☉)']  # Eyes widening — awareness, slight rotation
    PROXIMITY_PRESENT = ['(◠‿◠)', '(◕‿◕)', '(◐‿◐)']  # Warm → eager → awkward — raw presence cycle
    GRATEFUL = ['(^‿‿^)']              # Joyful appreciation
    LEAVING = ['(◡‿◡)']                  # Brief "goodbye" face when someone walks away

    @classmethod
    def get_faces_for_state(cls, state, priority=None):
        """Get appropriate faces for a given state"""
        if state == STATE_SLEEPING:
            return cls.SLEEP
        elif state == STATE_PROCESSING:
            return cls.PROCESSING
        elif state == STATE_COMMUNICATING:
            return cls.COMMUNICATING
        elif state == STATE_ERROR:
            return cls.ERROR
        elif state == STATE_AWAITING_APPROVAL:
            return cls.AWAITING_APPROVAL
        elif state == STATE_LISTENING:
            return cls.LISTENING
        elif state == STATE_NOTIFYING:
            return cls.get_notify_faces(priority or 'normal')
        return cls.SLEEP

    @classmethod
    def get_notify_faces(cls, priority):
        """Get notification faces for a given priority level"""
        if priority == 'high':
            return cls.NOTIFY_HIGH
        elif priority == 'normal':
            return cls.NOTIFY_NORMAL
        elif priority == 'low':
            return cls.NOTIFY_LOW
        return cls.NOTIFY_NORMAL


# ── TTS worker ─────────────────────────────────────────────────────────────

class TTSWorker:
    """Speak notification text through a user-configured TTS_COMMAND.

    Contract: the command reads the message text on STDIN and blocks until
    playback finishes. A daemon worker thread drains a FIFO queue (dropping
    the oldest item beyond depth 3). Speech is suppressed while the mic is
    recording (recording_fn returns True) — the item is skipped and dropped.
    Every failure path is swallowed: TTS must never crash snarling.
    """

    MAX_QUEUE = 3
    RENDER_TIMEOUT_SEC = 120

    def __init__(self, recording_fn=None):
        self._q = queue.Queue()
        self._thread = None
        self._lock = threading.Lock()
        self._recording_fn = recording_fn  # returns True while mic is recording

    def enqueue(self, text):
        """Queue text for speaking. Never raises."""
        if not text or not TTS_ENABLED or not TTS_COMMAND:
            return
        try:
            with self._lock:
                if self._thread is None or not self._thread.is_alive():
                    self._thread = threading.Thread(target=self._run, daemon=True)
                    self._thread.start()
            # Drain + requeue, dropping oldest beyond MAX_QUEUE
            items = []
            while True:
                try:
                    items.append(self._q.get_nowait())
                except queue.Empty:
                    break
            items.append(text)
            if len(items) > self.MAX_QUEUE:
                items = items[-self.MAX_QUEUE:]
                print(f"[snarling] TTS queue full — dropped oldest")
            for it in items:
                self._q.put_nowait(it)
            print(f"[snarling] TTS queued ({self._q.qsize()} pending)")
        except Exception as e:
            print(f"[snarling] TTS enqueue error: {e}")

    @staticmethod
    def clean_text(text, max_chars=None):
        """Strip markdown chars + emoji/non-ASCII, collapse whitespace, cap length."""
        import re
        if max_chars is None:
            max_chars = TTS_MAX_CHARS
        text = re.sub(r"\s", " ", text)  # normalize whitespace before filtering
        for ch in "#*_`~>|":
            text = text.replace(ch, " ")
        text = "".join(c for c in text if ord(c) < 128 and c.isprintable())
        text = re.sub(r"\s+", " ", text).strip()
        return text[:max_chars]

    def _run(self):
        """Worker loop. Wrapped so TTS can never crash snarling."""
        try:
            while True:
                text = self._q.get()
                try:
                    # Mic-live handling: DEFER, don't drop. Requeue and wait for
                    # the recorder to finish so wake-word answers never vanish.
                    if self._recording_fn is not None and self._recording_fn():
                        wait_start = time.monotonic()
                        while (self._recording_fn()
                               and time.monotonic() - wait_start < 45):
                            time.sleep(0.3)
                        if self._recording_fn():
                            print("[snarling] TTS drop — mic busy >45s")
                            continue
                    self._speak(text)
                except Exception as e:
                    print(f"[snarling] TTS worker error: {e}")
                finally:
                    self._q.task_done()
        except Exception as e:
            print(f"[snarling] TTS worker fatal (worker stopped): {e}")

    def _speak(self, text):
        """Render+play one utterance via TTS_COMMAND (text on stdin)."""
        import shlex
        import subprocess
        cleaned = self.clean_text(text)
        if not cleaned:
            return
        cmd = ["nice", "-n", "19", *shlex.split(TTS_COMMAND)]
        proc = None
        try:
            print(f"[snarling] TTS speaking: '{cleaned[:50]}'")
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
            proc.stdin.write(cleaned.encode("utf-8", "replace"))
            proc.stdin.close()
            proc.wait(timeout=self.RENDER_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            print(f"[snarling] TTS command timed out after {self.RENDER_TIMEOUT_SEC}s — killing")
            if proc is not None:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass
        except Exception as e:
            print(f"[snarling] TTS speak failed: {e}")


class snarlingCreature:
    """Main creature class"""

    def __init__(self):
        self.state = STATE_SLEEPING
        self.mute = False
        self.last_update = time.time()
        # Threshold checks no longer use grace period — sources establish in ~1.5s at 2Hz, well within the 60s settle timer
        self.breath_phase = 0.0
        self.think_dots = 0
        self.talk_frame = 0
        self.running = True

        # Approval resolution counters
        self.approval_counts = {"approved": 0, "rejected": 0}

        # Approval queue — multiple agents can queue approvals; only one is shown at a time
        self._approval_queue = []  # list of {request_id, message, flow_id, callback_secret, session_key}
        self._pending_approval_id = None
        self._pending_flow_id = None
        self._pending_approval_secret = None
        self._pending_session_key = None
        self.status_message = ""
        self.status_timer = 0

        # Screen sleep mode flag
        self.screen_asleep = False

        # Face animation attributes
        self.current_face = "(◕‿‿◕)"
        self.face_index = 0
        self.face_timer = 0
        self.animation_offset_x = 0
        self.animation_offset_y = 0

        # Notification state
        self._notify_active = False
        self._notify_priority = 'normal'
        self._notify_message = ''
        self._notify_start_time = 0
        self._notify_text_revealed = False
        self._notify_reveal_time = 0  # Seconds from notification start to reveal press
        self._notify_pre_state = STATE_SLEEPING  # state to return to after notification
        self._notify_showing_notify_face = False  # True when current face is a notification face
        self._notify_id = None           # notification_id from plugin
        self._notify_callback_url = None  # where to POST feedback
        self._notify_session_key = None   # session routing
        self._notify_secret = None        # auth secret (same APPROVAL_SECRET)
        self._notify_duration = 0         # auto-dismiss timeout in seconds (0 = use priority-based default: low=28800s, others=no timeout)
        self._notify_sent_time = 0       # when the notification was sent (epoch) — for computing total time-to-reveal including queue

        # Notification stack (priority-sorted pending queue)
        self._notify_stack = []  # list of {"message": str, "priority": str, "_seq": int, "notification_id": str|None, "callback_url": str|None, "session_key": str|None, "secret": str|None, "duration": int}
        self._notify_seq = 0  # monotonically increasing insertion counter for LIFO within same priority

        # TTS for notifications (see TTSWorker); suppressed while mic records
        self._voice_recording = False
        self.tts_worker = TTSWorker(recording_fn=lambda: self._voice_recording)

        # Banner cycling (may already exist via set_notification, but init here too)
        self._notify_banners = []
        self._notify_banner_index = 0
        self._notify_banner_timer = 0
        self._notify_banner_interval = 45

        # LED brightness for breathing (0-1)
        self.led_brightness = 0.5

        # LED timer for state change indication
        self.led_timer = 0

        # ── Mic availability ────────────────────────────────────
        self._mic_available = False
        self._wake_cooldown_until = 0.0  # suppress wake re-triggers after empty capture
        try:
            import subprocess as _sp
            result = _sp.run(["arecord", "-l"], capture_output=True, text=True, timeout=3)
            self._mic_available = "card 3" in result.stdout or "plughw:3,0" in result.stdout
            print(f"[snarling] Mic check: {'found' if self._mic_available else 'not found'}")
        except Exception as e:
            print(f"[snarling] Mic check failed: {e}")

        # ── Thermal sensor integration ──────────────────────────────────
        self.thermal = None
        self._thermal_available = False

        # Environmental state (merges thermal + external data)
        self._environmental_state = {
            "present": False,
            "proximity": 0.0,
            "proximity_zone": "absent",
            "display_zone": "absent",       # fast-debounced zone for face/LED (2-frame)
            "display_proximity": 0.0,       # fast-debounced proximity for face/LED
            "gaze_centroid": None,          # (row, col) of dominant thermal blob, 32x24 grid, for face gaze (wired later)
            "gaze_ts": None,                # timestamp of last gaze_centroid update (stale >3min -> freeze gaze per SPECS)
            "source": "none",
            "last_change": None,
            "ambient_temp": None,
        }
        self._environmental_lock = threading.Lock()

        # Proximity-driven brightness transitions
        self._brightness_target = max(0.2, self._absent_brightness_floor())
        self._brightness_current = self._brightness_target
        self._brightness_ramp_start = 0
        self._brightness_ramp_duration = 0.7

        # Proximity-driven face state (only used when agent state is sleeping)
        self._proximity_face_pending = None
        self._proximity_face_time = 0
        self._proximity_face_current = "(≖◡◡≖)"

        # Block LED proximity glow briefly after presence face appears
        self._led_block_presence_glow = False

        # Walking away face
        self._leaving_face_active = False
        self._leaving_face_timer = 0.0

        # Thermal health check counter
        self._thermal_health_counter = 0

        # Timestamp when person last left (for absent_duration)
        self._last_absence_time = None
        # Settling timer — fires presence_settled after 60s stable presence
        self._settling_timer = None
        self._is_settled = False
        self._last_absence_duration_sec = None

        # Track previous presence state for leaving-face detection
        self._prev_env_present = False

        # ── Presence postprocessing state ─────────────────────────
        self._approach_start_time = None       # timestamp when zone first hit 'approaching'
        self._proximity_peak = 0.0             # highest proximity during current presence session
        self._zone_flip_count = 0              # zone transitions during current presence session
        self._presence_start_time = None       # timestamp when presence began (for dwell_sec)

        # ── Thermal V2 pipeline ───────────────────────────────────────────
        self._v2_tracker = None
        self._v2_measurement_extractor = None
        self._v2_world_state = None
        self._v2_trigger_scheduler = None
        self._v2_presence_observer = None
        self._v2_last_scheduled_check = 0.0  # epoch time of last on_scheduled() call
        self._attention_log_last_ts = 0.0  # epoch time of last periodic attention log entry
        try:
            from thermal_v2 import BlobTracker, WorldState, MeasurementExtractor, TriggerScheduler, PresenceObserver
            self._v2_tracker = BlobTracker()
            self._v2_measurement_extractor = MeasurementExtractor()
            self._v2_world_state = WorldState()
            self._v2_trigger_scheduler = TriggerScheduler()
            self._v2_presence_observer = PresenceObserver()
            print("[snarling] Thermal V2 pipeline initialized")
        except Exception as e:
            print(f"[snarling] Thermal V2 pipeline unavailable: {e}")
        # ── End thermal integration ───────────────────────────────

        # ── Thermal view mode (Y button toggle) ──────────────────────
        self._thermal_view = False  # True = show thermal camera on display
        self._thermal_frame_cache = None  # Latest rotated frame data
        self._thermal_frame_lock = threading.Lock()
        self._thermal_ambient_cache = None  # Latest ambient temp




        # Initialize display
        self.img = Image.new("RGB", (WIDTH, HEIGHT), COLOR_BG_NEW)
        self.draw = ImageDraw.Draw(self.img)
        self.display = DisplayHATMini(self.img)

        # ── Skin cache (Evolve into…) — decoded pair kept in memory ───────
        self._skin_lock = threading.Lock()
        self._skin_background = None   # PIL RGB Image or None (original GUI)
        self._skin_border = None       # PIL RGBA Image or None
        self._skin_glow_outer = None   # L masks derived from border silhouette
        self._skin_glow_inner = None
        self._skin_active = False
        self._skin_error = None
        self.reload_skin(initial=True)

        # Set initial LED
        self.update_led()

        # Initialize thermal sensor (after display is set up)
        try:
            from thermal import ThermalSensor
            self.thermal = ThermalSensor(
                on_presence_change=self._on_thermal_presence_change,
                on_proximity_change=self._on_thermal_proximity_change,
                on_display_zone_change=self._on_thermal_display_zone_change,
                on_frame_data=self._on_thermal_frame_data,
            )
            self._thermal_available = True
            print("[snarling] Thermal sensor initialized (MLX90640)")
        except ImportError:
            print("[snarling] thermal.py not found — presence detection disabled")
        except Exception as e:
            print(f"[snarling] Thermal sensor init failed: {e} — presence detection disabled")
            self.thermal = None
            self._thermal_available = False

        # Button handlers
        self.button_pressed = {
            'A': False,
            'B': False,
            'X': False,
            'Y': False
        }

        # Setup signal handlers for clean exit
        signal.signal(signal.SIGINT, self.signal_handler)
        signal.signal(signal.SIGTERM, self.signal_handler)

    def signal_handler(self, signum, frame):
        """Handle shutdown signals gracefully"""
        self.running = False

    def update_led(self):
        """Update LED based on state, breathing animation, and proximity.
        State sets the LED color/pattern. Proximity adds a warm glow on top.
        When sleeping with no active state LED, proximity drives the LED fully."""
        # Turn off LED when screen is asleep
        if self.screen_asleep:
            self.display.set_led(0, 0, 0)
            return

        # Get current environmental state (thread-safe)
        # Use confirmed presence (30-frame) for env_present (cascade stability)
        # Use display proximity (2-frame) for LED reactivity
        try:
            with self._environmental_lock:
                env_present = self._environmental_state["present"]
                env_proximity = self._environmental_state.get("display_proximity", self._environmental_state["proximity"])
        except Exception:
            env_present = False
            env_proximity = 0.0

        # Calculate proximity brightness using exponential smoothing
        frame_dt = 1.0 / 30.0  # ~30fps
        alpha = 1 - math.exp(-frame_dt / 0.23)  # ~0.7s time constant

        self._brightness_current += (self._brightness_target - self._brightness_current) * alpha
        # Clamp overshoot after settling
        if self._brightness_target <= 1.0 and self._brightness_current > 1.0:
            overshoot_alpha = 1 - math.exp(-frame_dt / 0.067)  # ~200ms settle
            self._brightness_current += (1.0 - self._brightness_current) * overshoot_alpha

        proximity_brightness = max(0.15, min(self._brightness_current, 1.0))

        # Determine base LED color from state
        if self.led_timer > 0 or self.state in (STATE_PROCESSING, STATE_COMMUNICATING, STATE_ERROR, STATE_AWAITING_APPROVAL, STATE_NOTIFYING, STATE_LISTENING):
            # Only clear presence glow block when actually leaving (proximity drops), not on state change
            # (block will clear naturally when env_present goes false in the presence callback)
            # State-driven LED colors
            if self.state == STATE_SLEEPING:
                brightness = 0.3 + 0.2 * math.sin(self.breath_phase)
                brightness *= 0.7
                base_r, base_g, base_b = 0, brightness * 0.25, brightness * 0.5
            elif self.state == STATE_PROCESSING:
                pulse = 0.3 + 0.25 * math.sin(self.breath_phase * 1.5)
                pulse *= 0.7
                base_r, base_g, base_b = pulse * 0.99, pulse * 0.54, pulse * 0.45
            elif self.state == STATE_COMMUNICATING:
                pulse = 0.5 + 0.5 * math.sin(self.breath_phase * 2)
                pulse *= 0.7
                base_r, base_g, base_b = 0, pulse, pulse
            elif self.state == STATE_ERROR:
                blink = 1.0 if int(self.breath_phase * 3) % 2 == 0 else 0.4
                blink *= 0.7
                base_r, base_g, base_b = blink, 0, 0
            elif self.state == STATE_AWAITING_APPROVAL:
                blink = 1.0 if int(self.breath_phase * 4) % 2 == 0 else 0.2
                blink *= 0.7
                base_r, base_g, base_b = blink, 0, 0
            elif self.state == STATE_LISTENING:
                # Teal pulse for listening
                pulse = 0.4 + 0.3 * math.sin(self.breath_phase * 2)
                pulse *= 0.7
                base_r, base_g, base_b = 0, pulse * 0.8, pulse * 0.7
            elif self.state == STATE_NOTIFYING:
                if self._notify_showing_notify_face:
                    led_color = NOTIFY_LED_COLORS.get(self._notify_priority, NOTIFY_LED_COLORS['normal'])
                    flash_rates = {'high': 6, 'normal': 3, 'low': 1.5}
                    rate = flash_rates.get(self._notify_priority, 3)
                    blink = 1.0 if int(self.breath_phase * rate) % 2 == 0 else 0.3
                    blink *= 0.7
                    base_r = led_color[0] * blink
                    base_g = led_color[1] * blink
                    base_b = led_color[2] * blink
                else:
                    base_r, base_g, base_b = 0, 0, 0
            else:
                base_r, base_g, base_b = 0, 0, 0

            # Composite: add a warm proximity glow on top of the state LED
            # Makes even processing/communicating feel slightly different when you're nearby
            if self._thermal_available and env_present and env_proximity > 0.1:
                warmth_mix = env_proximity * 0.3  # subtle — 30% max mix
                base_r = min(1.0, base_r + warmth_mix * 0.5)   # warm red
                base_g = min(1.0, base_g + warmth_mix * 0.15)  # tiny green

            self.display.set_led(min(1.0, max(0.0, base_r)), min(1.0, max(0.0, base_g)), min(1.0, max(0.0, base_b)))

        elif self._thermal_available and env_present and not self._led_block_presence_glow:
            # Sleeping (no state LED timer) + person present: proximity drives LED fully
            # Blocked briefly after presence face appears to prevent flickering
            pulse = 0.3 + 0.4 * math.sin(self.breath_phase * 0.8) * env_proximity
            warmth = env_proximity
            self.display.set_led(
                min(1.0, max(0.0, pulse * warmth * 0.8)),
                min(1.0, max(0.0, pulse * 0.3)),
                min(1.0, max(0.0, pulse * (1 - warmth) * 0.5))
            )
        elif self.led_timer <= 0:
            # No state LED timer and no proximity — gentle breathing or off
            if self.state == STATE_SLEEPING:
                brightness = 0.3 + 0.2 * math.sin(self.breath_phase)
                brightness *= 1.0  # increased from 0.7 for steadier LED
                self.display.set_led(0, min(1.0, max(0.0, brightness * 0.4)), min(1.0, max(0.0, brightness * 0.8)))
            else:
                self.display.set_led(0, 0, 0)

    def get_color(self):
        """Get current color based on state (and face type during notifications)"""
        if self.state == STATE_NOTIFYING:
            # When showing a notification face, use notification color;
            # when showing the normal pre-state face, use that state's color
            if self._notify_showing_notify_face:
                notify_colors = {
                    'high': (255, 140, 50),    # warm red-orange
                    'normal': (255, 200, 80),   # yellow-orange
                    'low': (200, 200, 100),      # soft yellow
                }
                return notify_colors.get(self._notify_priority, notify_colors['normal'])
            else:
                # Return the color for whatever state we were in before the notification
                pre_colors = {
                    STATE_SLEEPING: COLOR_SLEEP,
                    STATE_PROCESSING: COLOR_PROCESS,
                    STATE_COMMUNICATING: COLOR_COMM,
                    STATE_ERROR: COLOR_ERROR,
                    STATE_LISTENING: COLOR_LISTEN,
                }
                return pre_colors.get(self._notify_pre_state, COLOR_SLEEP)
        colors = {
            STATE_SLEEPING: COLOR_SLEEP,
            STATE_PROCESSING: COLOR_PROCESS,
            STATE_COMMUNICATING: COLOR_COMM,
            STATE_ERROR: COLOR_ERROR,
            STATE_AWAITING_APPROVAL: COLOR_ERROR,  # Red for approval alert
            STATE_LISTENING: COLOR_LISTEN,  # Teal for listening
        }
        return colors.get(self.state, COLOR_SLEEP)

    def get_current_face(self):
        """Get current face expression"""
        return self.current_face

    def update_face(self, dt):
        """Update face animation and expression"""
        # Update face timer for expression changes
        self.face_timer += dt

        # Update leaving face timer
        if self._leaving_face_active:
            self._leaving_face_timer -= dt
            if self._leaving_face_timer <= 0:
                self._leaving_face_active = False

        # Check for pending proximity-driven face transition (with delay)
        now = time.time()
        if self._proximity_face_pending and now >= self._proximity_face_time:
            self._proximity_face_current = self._proximity_face_pending
            self.current_face = self._proximity_face_pending  # Actually render the pending face
            self._proximity_face_pending = None
            self.face_timer = 0  # Reset timer so next cycle starts from this face
            # Turn off LED and block proximity glow briefly
            self.display.set_led(0, 0, 0)
            self._led_block_presence_glow = True

        if self.face_timer > 2.0:  # Change face every 2 seconds for more variety
            # Leaving face overrides everything (brief goodbye)
            if self._leaving_face_active:
                faces = FaceExpressions.LEAVING
            elif self._thermal_available and self.state == STATE_SLEEPING:
                # Proximity drives face when sleeping — use fast-debounced display zone
                try:
                    with self._environmental_lock:
                        zone = self._environmental_state.get("display_zone", self._environmental_state["proximity_zone"])
                except Exception:
                    zone = "absent"

                if zone == "present":
                    faces = FaceExpressions.PROXIMITY_PRESENT
                elif zone == "approaching":
                    faces = FaceExpressions.PROXIMITY_APPROACHING
                else:
                    faces = FaceExpressions.SLEEP  # Dozing
            elif self.state == STATE_NOTIFYING and self._notify_active:
                # Frequency-mixed face rotation: alternate between notification faces
                # and the previous state's normal faces based on priority
                notify_faces = FaceExpressions.get_notify_faces(self._notify_priority)
                pre_faces = FaceExpressions.get_faces_for_state(self._notify_pre_state)
                # Priority-based probability of showing notification face vs pre-state face
                notify_probs = {'high': 0.8, 'normal': 0.4, 'low': 0.2}
                prob = notify_probs.get(self._notify_priority, 0.4)
                if random.random() < prob:
                    faces = notify_faces
                    self._notify_showing_notify_face = True
                else:
                    faces = pre_faces
                    self._notify_showing_notify_face = False
            else:
                faces = FaceExpressions.get_faces_for_state(self.state, getattr(self, '_notify_priority', None))
            if faces:
                self.face_index = (self.face_index + 1) % len(faces)
                self.current_face = faces[self.face_index]
            self.face_timer = 0

        # Override current face with leaving face if active (instant, not waiting for timer)
        if self._leaving_face_active:
            self.current_face = FaceExpressions.LEAVING[0]
        # Override with pending proximity face if it's time (only when someone is present or approaching)
        elif self._proximity_face_pending is None and self._thermal_available and self.state == STATE_SLEEPING:
            try:
                with self._environmental_lock:
                    zone = self._environmental_state.get("display_zone", self._environmental_state["proximity_zone"])
            except Exception:
                zone = "absent"
            # Proximity face cycling is handled by the face list rotation above;
            # no static override needed for any zone

        # Update animation offsets based on state
        if self.state == STATE_SLEEPING:
            # Slow bobbing up and down
            self.animation_offset_y = int(8 * math.sin(self.breath_phase * 0.5))
            self.animation_offset_x = 0
        elif self.state == STATE_PROCESSING:
            # Tilting left and right
            self.animation_offset_x = int(6 * math.sin(self.breath_phase * 1.5))
            self.animation_offset_y = 0
        elif self.state == STATE_COMMUNICATING:
            # Fast up and down
            self.animation_offset_y = int(4 * math.sin(self.breath_phase * 3))
            self.animation_offset_x = 0
        elif self.state == STATE_ERROR:
            # Side to side movement
            self.animation_offset_x = int(10 * math.sin(self.breath_phase * 2))
            self.animation_offset_y = 0
        elif self.state == STATE_AWAITING_APPROVAL:
            # Alert movement - quick jitter
            self.animation_offset_x = int(4 * math.sin(self.breath_phase * 6))
            self.animation_offset_y = int(2 * math.cos(self.breath_phase * 5))
        elif self.state == STATE_LISTENING:
            # Gentle sway, attentive
            self.animation_offset_x = int(3 * math.sin(self.breath_phase * 2))
            self.animation_offset_y = int(2 * math.sin(self.breath_phase * 1.5))
        elif self.state == STATE_NOTIFYING:
            if self._notify_priority == 'high':
                # Quick jitter (like awaiting_approval)
                self.animation_offset_x = int(4 * math.sin(self.breath_phase * 6))
                self.animation_offset_y = int(2 * math.cos(self.breath_phase * 5))
            elif self._notify_priority == 'normal':
                # Slow side-to-side look
                self.animation_offset_x = int(8 * math.sin(self.breath_phase * 1.0))
                self.animation_offset_y = 0
            else:
                # low: gentle bob (like sleeping but slightly faster)
                self.animation_offset_y = int(6 * math.sin(self.breath_phase * 0.8))
                self.animation_offset_x = 0

    def _is_banner_active(self):
        """Check if a banner (notification, approval, or status message) is currently active and visible.
        For notifications, the banner only counts as active when the user has pressed A to reveal text.
        Before reveal, only a subtle hint is shown — no banner background or face shift."""
        if self.state == STATE_NOTIFYING and self._notify_active:
            return self._notify_text_revealed
        return (
            (self.state == STATE_AWAITING_APPROVAL and hasattr(self, '_approval_banners')) or
            self.status_timer > 0
        )

    # ── Skin system (Evolve into…) ────────────────────────────────────────

    def reload_skin(self, initial=False):
        """Reload the skin pair from SKIN_DIR. Never raises.

        Returns a dict for the /skin/reload endpoint / skin tool:
          {"status": "applied"|"original"|"kept", "reason": str|None,
           "active": bool}
        "applied"  — custom skin (now) displays
        "original" — no skin files; original GUI active
        "kept"     — invalid/incomplete pair; previous skin retained on error
        """
        bg, border, err = _validate_skin_pair(SKIN_DIR)
        with self._skin_lock:
            if err is None:
                # Atomic swap of the decoded cache under the lock.
                self._skin_background = bg
                self._skin_border = border
                if border is not None and SKIN_BORDER_GLOW != "off":
                    try:
                        outer, inner = _build_glow_masks(border)
                    except Exception as exc:  # glow must never break skins
                        print(f"[snarling] border glow mask build failed: {exc}")
                        outer, inner = None, None
                else:
                    outer, inner = None, None
                self._skin_glow_outer, self._skin_glow_inner = outer, inner
                self._skin_active = bg is not None
                self._skin_error = None
                status = "applied" if self._skin_active else "original"
                reason = None
                if self._skin_active:
                    print(f"[snarling] Skin applied ({SKIN_DIR})")
                else:
                    print("[snarling] No skin files — original GUI")
            else:
                # Keep the currently displayed skin; report the problem.
                status = "kept"
                reason = err
                self._skin_error = err
                print(f"[snarling] Skin reload kept previous ({err}{' — startup: original GUI' if initial else ''})")
            active = self._skin_active
            out_reason = reason if err is not None else (
                "startup: invalid pair, original GUI" if (initial and err) else None)
        return {"status": status, "reason": out_reason, "active": active}

    def skin_status(self):
        with self._skin_lock:
            glow_ready = self._skin_glow_outer is not None or SKIN_BORDER_GLOW == "off"
            return {
                "active": self._skin_active,
                "error": self._skin_error,
                "dir": SKIN_DIR,
                "border_glow": {
                    "mode": SKIN_BORDER_GLOW,
                    "ready": glow_ready,
                },
            }


    def _absent_brightness_floor(self):
        """Backlight floor when nobody is present. Dark skin artwork needs a
        higher floor than the original near-black background to stay visible."""
        return 0.55 if self._skin_border_active() else 0.2

    def draw_background(self):
        """Skin background if active, else flat fill — brighter when someone is present"""
        with self._skin_lock:
            bg = self._skin_background
        if bg is not None:
            self.img.paste(bg, (0, 0))
            return
        try:
            with self._environmental_lock:
                env_proximity = self._environmental_state["proximity"]
        except Exception:
            env_proximity = 0.0

        # Interpolate between deep dark (absent) and slightly less dark (present)
        r = int(26 + env_proximity * 10)   # 26 → 36
        g = int(26 + env_proximity * 10)    # 26 → 36
        b = int(46 + env_proximity * 8)    # 46 → 54
        self.draw.rectangle((0, 0, WIDTH, HEIGHT), fill=(r, g, b))

    def _skin_border_active(self):
        # Init-safe: early brightness calls may precede skin cache setup.
        if not hasattr(self, "_skin_lock"):
            return False
        with self._skin_lock:
            return self._skin_active

    def draw_outer_border(self):
        """Draw the mood-colored rounded rectangle outer border.
        Skipped when a skin border owns the frame."""
        if self._skin_border_active():
            return
        color = self.get_color()
        # Outer border: rounded rectangle with thick stroke
        self.draw.rounded_rectangle(
            (BORDER_MARGIN, BORDER_MARGIN, WIDTH - BORDER_MARGIN, HEIGHT - BORDER_MARGIN),
            radius=BORDER_RADIUS,
            outline=color,
            width=BORDER_WIDTH
        )

    def draw_inner_frame(self):
        """Draw thin white inner frame for double-border effect.
        Skipped when a skin border owns the frame."""
        if self._skin_border_active():
            return
        inset = BORDER_MARGIN + INNER_FRAME_INSET
        self.draw.rounded_rectangle(
            (inset, inset, WIDTH - inset, HEIGHT - inset),
            radius=BORDER_RADIUS - 2,
            outline=COLOR_INNER_FRAME,
            width=INNER_FRAME_WIDTH
        )

    def draw_button_indicators(self):
        """Draw 4 soft grey button indicators in corners: Y (top-left), B (top-right), X (bottom-left), A (bottom-right)
        Top two (Y, B) always visible.
        Bottom two (X, A) visible only when banner is hidden.
        """
        inset = BORDER_MARGIN + INNER_FRAME_INSET + 1  # Inside inner frame
        x_left = inset + BUTTON_MARGIN
        x_right = WIDTH - inset - BUTTON_MARGIN - BUTTON_W
        y_top = inset + BUTTON_MARGIN
        y_bottom = HEIGHT - inset - BUTTON_MARGIN - BUTTON_H

        # Button label font (tiny)
        try:
            btn_font = ImageFont.truetype(
                "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf", 10
            )
        except OSError:
            btn_font = ImageFont.load_default()

        # Top-left: Y (always visible)
        self.draw.rounded_rectangle(
            (x_left, y_top, x_left + BUTTON_W, y_top + BUTTON_H),
            radius=BUTTON_RADIUS,
            fill=COLOR_BUTTON_INDICATOR
        )
        # Label
        lbl_bbox = self.draw.textbbox((0, 0), "Y", font=btn_font)
        lbl_w = lbl_bbox[2] - lbl_bbox[0]
        lbl_h = lbl_bbox[3] - lbl_bbox[1]
        self.draw.text(
            (x_left + (BUTTON_W - lbl_w) // 2, y_top + (BUTTON_H - lbl_h) // 2 - 1),
            "Y", fill=(200, 200, 220), font=btn_font
        )

        # Top-right: B (always visible)
        self.draw.rounded_rectangle(
            (x_right, y_top, x_right + BUTTON_W, y_top + BUTTON_H),
            radius=BUTTON_RADIUS,
            fill=COLOR_BUTTON_INDICATOR
        )
        lbl_bbox = self.draw.textbbox((0, 0), "B", font=btn_font)
        lbl_w = lbl_bbox[2] - lbl_bbox[0]
        lbl_h = lbl_bbox[3] - lbl_bbox[1]
        self.draw.text(
            (x_right + (BUTTON_W - lbl_w) // 2, y_top + (BUTTON_H - lbl_h) // 2 - 1),
            "B", fill=(200, 200, 220), font=btn_font
        )

        # Bottom-left: X (only when no banner)
        banner_active = (
            (self.state == STATE_NOTIFYING and self._notify_active) or
            (self.state == STATE_AWAITING_APPROVAL and hasattr(self, '_approval_banners')) or
            self.status_timer > 0
        )
        if not banner_active:
            self.draw.rounded_rectangle(
                (x_left, y_bottom, x_left + BUTTON_W, y_bottom + BUTTON_H),
                radius=BUTTON_RADIUS,
                fill=COLOR_BUTTON_INDICATOR
            )
            lbl_bbox = self.draw.textbbox((0, 0), "X", font=btn_font)
            lbl_w = lbl_bbox[2] - lbl_bbox[0]
            lbl_h = lbl_bbox[3] - lbl_bbox[1]
            self.draw.text(
                (x_left + (BUTTON_W - lbl_w) // 2, y_bottom + (BUTTON_H - lbl_h) // 2 - 1),
                "X", fill=(200, 200, 220), font=btn_font
            )

            # Bottom-right: A (only when no banner)
            self.draw.rounded_rectangle(
                (x_right, y_bottom, x_right + BUTTON_W, y_bottom + BUTTON_H),
                radius=BUTTON_RADIUS,
                fill=COLOR_BUTTON_INDICATOR
            )
            lbl_bbox = self.draw.textbbox((0, 0), "A", font=btn_font)
            lbl_w = lbl_bbox[2] - lbl_bbox[0]
            lbl_h = lbl_bbox[3] - lbl_bbox[1]
            self.draw.text(
                (x_right + (BUTTON_W - lbl_w) // 2, y_bottom + (BUTTON_H - lbl_h) // 2 - 1),
                "A", fill=(200, 200, 220), font=btn_font
            )

    def draw_status_boxes(self):
        """Draw 5 status squares at top center based on state:
        - Processing: fill progressively (1/5, 2/5, etc.)
        - Idle/communicating: all 5 solid white
        - Sleeping: all dim/off
        - Approval: all 5 solid red
        - Notification: fill based on priority count
        """
        inset = BORDER_MARGIN + INNER_FRAME_INSET + 1
        total_width = 5 * STATUS_BOX_SIZE + 4 * STATUS_BOX_GAP
        start_x = (WIDTH - total_width) // 2
        y = inset + 4  # Touching the white inner frame

        # Determine fill level and color
        if self.state == STATE_SLEEPING:
            fill_count = 0
            box_color = COLOR_STATUS_DIM
        elif self.state == STATE_PROCESSING:
            # Progressive fill: cycle through 1-5 based on animation
            fill_count = (self.face_index % 5) + 1
            box_color = COLOR_STATUS_BOX
        elif self.state == STATE_AWAITING_APPROVAL:
            fill_count = 5
            box_color = COLOR_ERROR  # Red
        elif self.state == STATE_LISTENING:
            # Pulsing fill: cycle 1-5 to show listening activity
            fill_count = (self.face_index % 5) + 1
            box_color = COLOR_LISTEN  # Teal
        elif self.state == STATE_NOTIFYING and self._notify_active:
            # Fill based on priority: high=5, normal=3, low=1
            priority_fill = {'high': 5, 'normal': 3, 'low': 1}
            fill_count = priority_fill.get(self._notify_priority, 3)
            notify_box_colors = {
                'high': (255, 140, 50),    # warm red-orange
                'normal': (255, 200, 80),   # yellow-orange
                'low': (200, 200, 100),      # soft yellow
            }
            box_color = notify_box_colors.get(self._notify_priority, (255, 200, 80))
        else:
            # Idle / communicating / error: all 5 solid
            fill_count = 5
            box_color = COLOR_STATUS_BOX

        for i in range(5):
            x = start_x + i * (STATUS_BOX_SIZE + STATUS_BOX_GAP)
            color = box_color if i < fill_count else COLOR_STATUS_DIM
            self.draw.rounded_rectangle(
                (x, y, x + STATUS_BOX_SIZE, y + STATUS_BOX_SIZE),
                radius=1,
                fill=color
            )

    def draw_separator(self):
        """Draw thin white horizontal line between face area and banner area.
        Only visible when banner is active."""
        inset = BORDER_MARGIN + INNER_FRAME_INSET + 1
        sep_y = HEIGHT - inset - BANNER_HEIGHT
        self.draw.line(
            (inset + 1, sep_y, WIDTH - inset - 1, sep_y),
            fill=COLOR_SEPARATOR,
            width=1
        )

    def draw_banner_background(self):
        """Cream panel below the separator for banner text (notification
        reveal, approval, status messages). Wired in 2026-12-07 (owner go):
        text previously floated on the main background with no contrast
        panel. Corner fix (same day, owner note): the panel uses the inner
        frame's exact bbox and radius with only the bottom corners rounded,
        then the frame is repainted on top — the cream follows the white
        line's curvature with no dark wedges at the bottom sides."""
        inset = BORDER_MARGIN + INNER_FRAME_INSET
        sep_y = HEIGHT - inset - BANNER_HEIGHT
        self.draw.rounded_rectangle(
            (inset, sep_y + 1, WIDTH - inset, HEIGHT - inset),
            radius=BORDER_RADIUS - 2,
            corners=(False, False, True, True),
            fill=COLOR_BANNER_BG
        )
        # Repaint the frame stroke the panel just covered — cream now abuts
        # the white curve exactly along the bottom left and right.
        self.draw_inner_frame()

    def draw_face(self):
        """Draw the face expression in the center of the screen using DejaVuSansMono like pwnagotchi"""
        face = self.get_current_face()
        color = self.get_color()

        # Cache font lookup on first call - use DejaVuSansMono like pwnagotchi
        if not hasattr(self, '_cached_font'):
            self._cached_font_size = 62
            
            try:
                # Use DejaVuSansMono-Bold like pwnagotchi
                self._cached_font = ImageFont.truetype(
                    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf", 
                    self._cached_font_size
                )
                print("Loaded DejaVuSansMono-Bold font")
            except Exception as e:
                # Fallback
                try:
                    self._cached_font = ImageFont.truetype(
                        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 
                        self._cached_font_size
                    )
                    print(f"Loaded DejaVuSansMono font (Bold not available)")
                except:
                    self._cached_font = ImageFont.load_default()
                    print("Warning: Using default font")

        font = self._cached_font
        
        # Create a larger canvas for high-quality rendering
        render_scale = 2
        render_size = self._cached_font_size * render_scale
        
        try:
            # Reload at larger size
            large_font = ImageFont.truetype(font.path, render_size)
        except:
            large_font = font
            render_scale = 1

        # Get text bounding box for centering
        bbox = self.draw.textbbox((0, 0), face, font=large_font)
        text_width = bbox[2] - bbox[0]
        text_height = bbox[3] - bbox[1]

        # Create temporary image for high-quality rendering
        padding = 20
        temp_width = text_width + padding * 2
        temp_height = text_height + padding * 2
        
        text_img = Image.new('RGBA', (temp_width, temp_height), (0, 0, 0, 0))
        text_draw = ImageDraw.Draw(text_img)

        # Draw text with bbox offset to ensure full glyph visibility
        text_draw.text((padding - bbox[0], padding - bbox[1]), face, fill=color, font=large_font)

        # Scale down if we rendered large
        if render_scale > 1:
            final_size = (temp_width // render_scale, temp_height // render_scale)
            text_img = text_img.resize(final_size, Image.Resampling.LANCZOS)

        # Center position with animation offsets
        # Shift face up slightly to account for banner area at bottom
        face_y_offset = -20 if self._is_banner_active() else 0
        x = (WIDTH - text_img.width) // 2 + self.animation_offset_x
        y = (HEIGHT - text_img.height) // 2 + self.animation_offset_y + face_y_offset - 10

        # Soft local dimming behind the face when a skin is active so the
        # artwork never competes with it. Uses the face's actual rendered
        # box (follows banner shifts and animation offsets).
        if self._skin_border_active():
            self._apply_face_dimming(x, y, text_img.width, text_img.height)

        # Paste with alpha blending
        if text_img.mode == 'RGBA':
            mask = text_img.split()[3]  # Alpha channel
            self.img.paste(text_img, (x, y), mask)
        else:
            self.img.paste(text_img, (x, y))

    def _apply_face_dimming(self, x, y, w, h):
        """Feathered dark patch behind the face region (skin mode only).
        Disabled (owner report 2026-12-07): the blended region read as an
        opaque container around the ASCII faces. Kept as a no-op so the
        call site and tuning history remain intact; the skin itself carries
        the dark center zone behind the face."""
        return
        try:
            from PIL import ImageFilter
            pad = 28
            x0 = max(0, x - pad)
            y0 = max(0, y - pad)
            x1 = min(WIDTH, x + w + pad)
            y1 = min(HEIGHT, y + h + pad)
            if x1 <= x0 or y1 <= y0:
                return
            box = (x0, y0, x1, y1)
            region = self.img.crop(box).convert("RGBA")
            overlay = Image.new("RGBA", region.size, (0, 0, 0, 115))
            composite = Image.alpha_composite(region, overlay)
            mask = Image.new("L", region.size, 0)
            md = ImageDraw.Draw(mask)
            md.rounded_rectangle(
                (6, 6, region.size[0] - 6, region.size[1] - 6),
                radius=16, fill=255)
            mask = mask.filter(ImageFilter.GaussianBlur(9))
            blended = Image.composite(composite, region, mask).convert("RGB")
            self.img.paste(blended, box[:2])
        except Exception as e:
            append_log(f"face dimming failed (non-fatal): {e}")

    def draw_status(self):
        """Draw status banners at bottom within the banner area.
        Banner backgrounds are drawn by draw_banner_background() called from draw_frame().
        This method only draws text and other overlay content."""
        inset = BORDER_MARGIN + INNER_FRAME_INSET + 1
        banner_top = HEIGHT - inset - BANNER_HEIGHT + 4  # Small padding from separator
        banner_bottom = HEIGHT - inset - 4  # Small padding from bottom
        text_left = inset + 10
        text_right = WIDTH - inset - 30
        max_text_width = text_right - text_left

        # Mute indicator (hidden while a banner is active — it sits in the
        # banner area and would cover the cream panel and message text)
        if self.mute and not self._is_banner_active():
            # Emoji rendered with NotoSansSymbols2 (DejaVu doesn't have emoji glyphs)
            if not hasattr(self, '_emoji_font_small'):
                try:
                    self._emoji_font_small = ImageFont.truetype("/usr/share/fonts/truetype/noto/NotoSansSymbols2-Regular.ttf", 14)
                except OSError:
                    self._emoji_font_small = ImageFont.load_default()
            self.draw.text((text_left, banner_bottom - 20), "🔇", fill=(150, 150, 150), font=self._emoji_font_small)

        # State indicator (only show when no active banner)
        if not self._is_banner_active():
            try:
                state_font = ImageFont.truetype(
                    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 14
                )
            except OSError:
                state_font = ImageFont.load_default()
            state_text = f"{self.state.upper()}"
            bbox = self.draw.textbbox((0, 0), state_text, font=state_font)
            st_w = bbox[2] - bbox[0]
            # Center the state text horizontally
            st_x = (WIDTH - st_w) // 2
            self.draw.text((st_x, banner_bottom - 18), state_text, fill=(80, 80, 100), font=state_font)

        # Notification banners/hints
        if self.state == STATE_NOTIFYING and self._notify_active:
            try:
                notify_font = ImageFont.truetype(
                    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf", 19
                )
                hint_font = ImageFont.truetype(
                    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 18
                )
            except OSError:
                notify_font = ImageFont.load_default()
                hint_font = notify_font

            if self._notify_text_revealed:
                # Advance banner timer and swap (same pattern as approval banners)
                self._notify_banner_timer += 1
                if self._notify_banner_timer >= self._notify_banner_interval:
                    self._notify_banner_timer = 0
                    self._notify_banner_index = (self._notify_banner_index + 1) % len(self._notify_banners)

                try:
                    msg_font = ImageFont.truetype(
                        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf", 19
                    )
                except OSError:
                    msg_font = ImageFont.load_default()

                lines = self._notify_banners[self._notify_banner_index]

                # All notification banners: 3 lines of word-wrapped text, same format
                line_height = 22
                for i in range(min(len(lines), 3)):
                    y = banner_top + (i * line_height)
                    self.draw.text((text_left, y), lines[i], fill=COLOR_BANNER_INK, font=msg_font)
            else:
                # Show subtle hint so user knows they can interact
                hint_text = "• A: read  B: dismiss"
                # Dark stroke halo (≈1px after render) so the hint stays
                # legible over busy skin artwork
                self.draw.text((text_left, banner_top + 20), hint_text,
                               fill=(120, 120, 140), font=hint_font,
                               stroke_width=1, stroke_fill=(10, 10, 14))

        # Approval alternating banners
        elif self.state == STATE_AWAITING_APPROVAL and hasattr(self, '_approval_banners'):
            # Advance banner timer and swap
            self._approval_banner_timer += 1
            if self._approval_banner_timer >= self._approval_banner_interval:
                self._approval_banner_timer = 0
                self._approval_banner_index = (self._approval_banner_index + 1) % len(self._approval_banners)

            try:
                header_font = ImageFont.truetype(
                    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf", 24
                )
                msg_font = ImageFont.truetype(
                    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf", 19
                )
            except OSError:
                header_font = ImageFont.load_default()
                msg_font = header_font

            lines = self._approval_banners[self._approval_banner_index]
            is_banner1 = (self._approval_banner_index == 0)

            if is_banner1:
                # Banner 1: header + action (2 lines)
                self.draw.text((text_left, banner_top), lines[0], fill=COLOR_BANNER_ACCENT, font=header_font)
                if lines[1]:
                    self.draw.text((text_left, banner_top + 28), lines[1], fill=COLOR_BANNER_INK, font=msg_font)
            else:
                # Banner 2: description (3 lines)
                line_height = 22
                for i in range(min(len(lines), 3)):
                    y = banner_top + (i * line_height)
                    self.draw.text((text_left, y), lines[i], fill=COLOR_BANNER_INK, font=msg_font)

        # Status message overlay (non-approval, non-notification)
        elif self.status_timer > 0:
            # Cache status and emoji fonts
            if not hasattr(self, '_status_font'):
                try:
                    self._status_font = ImageFont.truetype(
                        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 24
                    )
                except OSError:
                    self._status_font = ImageFont.load_default()
                try:
                    self._emoji_font_status = ImageFont.truetype(
                        "/usr/share/fonts/truetype/noto/NotoSansSymbols2-Regular.ttf", 24
                    )
                except OSError:
                    self._emoji_font_status = self._status_font
            status_font = self._status_font
            emoji_font_status = self._emoji_font_status
            # Render status messages with mixed emoji + text by splitting each
            # line into segments: emoji chars get NotoSansSymbols2, text gets DejaVu
            # Word-wrap by character width using text font for measurement
            words = self.status_message.split(' ')
            lines = []
            current_line = ''
            for word in words:
                test_line = f'{current_line} {word}'.strip() if current_line else word
                # Measure width using text font (close enough for wrap)
                bbox = status_font.getbbox(test_line)
                if bbox[2] - bbox[0] > max_text_width and current_line:
                    lines.append(current_line)
                    current_line = word
                else:
                    current_line = test_line
            if current_line:
                lines.append(current_line)
            y = banner_top
            for line_text in lines:
                if y + 24 > banner_bottom:
                    break
                self._render_mixed_line(self.draw, text_left, y, line_text, status_font, emoji_font_status, COLOR_BANNER_INK)
                y += 24

    def _is_emoji_char(self, ch):
        """Check if a character should be rendered with the emoji font (SMP or special symbols)."""
        return ord(ch) > 0x2000

    def _strip_emoji(self, text):
        """Remove emoji characters that DejaVu can't render. Used for notification/approval banners."""
        return ''.join(ch for ch in text if ord(ch) <= 0x2000)

    def _render_mixed_line(self, draw, x, y, text, text_font, emoji_font, fill):
        """Render a line with emoji chars using emoji font and text using text font."""
        segments = []
        current = ''
        current_is_emoji = None
        for ch in text:
            is_em = self._is_emoji_char(ch)
            if current_is_emoji is None:
                current_is_emoji = is_em
                current = ch
            elif is_em == current_is_emoji:
                current += ch
            else:
                segments.append((current, current_is_emoji))
                current = ch
                current_is_emoji = is_em
        if current:
            segments.append((current, current_is_emoji))
        cx = x
        for seg_text, is_em in segments:
            font = emoji_font if is_em else text_font
            draw.text((cx, y), seg_text, fill=fill, font=font)
            bbox = font.getbbox(seg_text)
            cx += (bbox[2] - bbox[0])
        return cx - x

    def show_status_summary(self):
        """Show detailed status summary"""
        self.status_message = f"{self.state.upper()} | Mute: {self.mute}"
        self.status_timer = 90  # 3 seconds at 30fps

    def trigger_heartbeat(self):
        """Trigger a heartbeat check"""
        self.status_message = "❤ Heartbeat OK"
        self.status_timer = 60

    def trigger_voice_input(self):
        """Record audio locally (Silero VAD–controlled when available), then POST WAV path to plugin.
        Optional source ("button"/"wake") scopes the sub-0.5s guard + wake cooldown
        to wake-triggered captures only; button pathway is never gated (owner
        directive 2026-12-05: wake tooling must not restrict button input)."""
        import threading
        import subprocess
        # Consume-once semantics (2026-12-06 22:07, owner go): the wake path
        # sets _pending_voice_source="wake" for its capture; after reading it
        # here, clear it so later BUTTON captures don't inherit the stale
        # "wake" value (which skipped the card3 release fix). Returns the
        # correct source for every capture regardless of order.
        self._voice_source = getattr(self, "_pending_voice_source", "button")
        if hasattr(self, "_pending_voice_source"):
            del self._pending_voice_source  # consumed — next capture defaults to button

        # X-button mic arbitration (2026-12-06): a BUTTON capture must free card3
        # from the wake thread's persistent arecord before opening its own. Set
        # the shared release event; the wake loop kills its arecord and waits.
        if self._voice_source == "button":
            try:
                from wake_snarling import _mic_release_event
                _mic_release_event.set()
                time.sleep(0.6)  # wake loop reaction window (kills arecord + drains)
            except Exception:
                pass  # wake module disabled — nothing to release

        self._voice_recording = True   # suppress TTS while mic is live
        self.state = STATE_LISTENING
        self.status_message = "🎙 Listening..."
        self.status_timer = 900  # 30s cap covers max VAD recording window
        self.led_timer = 10

        def _record_and_post():
            """Record audio in background thread, then POST path to plugin.

            VAD mode (default): stream 16 kHz PCM from arecord, evaluate Silero VAD
            per 32 ms chunk, start on speech, stop after trailing silence. Falls
            back to fixed-duration recording when VAD is disabled or unavailable.
            """
            wav_path = f"/tmp/voice_recording.{int(time.time())}.wav"
            vad = None
            vad_reason = None
            proc = None
            try:
                vad, vad_reason = _find_vad()
                if vad is not None:
                    vad.reset()
                    print(f"[snarling] VAD active (threshold={VAD_THRESHOLD}, silence_stop={VAD_SILENCE_STOP_SEC}s, max={VAD_MAX_RECORD_SEC}s)")
                    try: append_log(f"VAD active: {vad_reason}")
                    except: pass
                else:
                    print(f"[snarling] VAD unavailable ({vad_reason}) — fixed {VAD_FALLBACK_RECORD_SEC:.0f}s recording")
                    try: append_log(f"VAD fallback: {vad_reason}")
                    except: pass

                device = "plughw:3,0"

                # Step 1: Start recording immediately (no gateway dependency)
                print(f"[snarling] Starting arecord: from {device} @ {VAD_SAMPLE_RATE}Hz")
                try: append_log(f"arecord start (vad={vad is not None})")
                except: pass

                proc = subprocess.Popen(
                    ["arecord", "-D", device, "-f", "S16_LE", "-c", "1",
                     "-r", str(VAD_SAMPLE_RATE), "-t", "raw", "-q"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
                )

                if vad is None:
                    # ── Fallback: fixed-duration recording (original behavior) ──
                    # VAD unavailable — run the proven pre-VAD path directly to file.
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        proc.kill()
                    proc = None
                    result = subprocess.run(
                        ["arecord", "-D", device, "-f", "S16_LE", "-c", "1",
                         "-r", str(VAD_SAMPLE_RATE), "-d", str(int(VAD_FALLBACK_RECORD_SEC)), wav_path],
                        capture_output=True, timeout=VAD_FALLBACK_RECORD_SEC + 5
                    )
                    if result.returncode != 0:
                        print(f"[snarling] arecord failed: {result.stderr.decode()[:200]}")
                        try: append_log(f"arecord failed: {result.stderr.decode()[:100]}")
                        except: pass
                        self.state = STATE_SLEEPING
                        self.led_timer = 0
                        return
                    self._post_voice_wav(wav_path)
                    return

                # ── VAD-controlled recording ──
                import time as _t
                import wave as _wave
                n = vad._np
                bytes_per_chunk = VAD_CHUNK_SAMPLES * 2   # 16-bit mono
                chunk_sec = VAD_CHUNK_SAMPLES / VAD_SAMPLE_RATE  # 0.032s

                pre_roll_chunks = max(1, int(round(VAD_PRE_ROLL_SEC / chunk_sec)))
                tail_chunks = max(1, int(round(VAD_TAIL_SEC / chunk_sec)))
                start_timeout_chunks = int(VAD_SPEECH_START_TIMEOUT / chunk_sec)
                silence_stop_chunks = int(VAD_SILENCE_STOP_SEC / chunk_sec)
                max_chunks = int(VAD_MAX_RECORD_SEC / chunk_sec)
                min_speech_chunks = max(1, int(VAD_MIN_SPEECH_SEC / chunk_sec))

                # Ring buffer for pre-roll (list of 512-sample chunks)
                pre_roll = []
                speech_chunks = 0          # total speech chunks detected
                in_speech = False
                silence_run = 0            # consecutive silence chunks after speech began
                started_at = None          # monotonic time speech began
                chunks_seen = 0
                speech_frames = []         # audio frames collected since speech onset (bytes)
                outcome = "no_speech"

                t_start = _t.monotonic()
                while True:
                    chunk = proc.stdout.read(bytes_per_chunk)
                    if not chunk or len(chunk) < bytes_per_chunk:
                        # mic stream ended prematurely
                        outcome = "mic_ended" if in_speech or speech_chunks else "no_speech"
                        break
                    chunks_seen += 1

                    p = vad.prob(chunk)
                    speech_like = p >= (VAD_THRESHOLD_STOP if in_speech else VAD_THRESHOLD)

                    if not in_speech:
                        pre_roll.append(chunk)
                        if len(pre_roll) > pre_roll_chunks:
                            pre_roll.pop(0)
                        if speech_like:
                            in_speech = True
                            started_at = _t.monotonic()
                            silence_run = 0
                            speech_frames.extend(pre_roll)
                            pre_roll = []
                            speech_chunks += 1
                            print(f"[snarling] VAD speech started (prob={p:.2f}, waited {started_at - t_start:.1f}s)")
                            try: append_log(f"VAD speech start prob={p:.2f} wait={started_at - t_start:.1f}s")
                            except: pass
                        elif chunks_seen >= start_timeout_chunks:
                            outcome = "no_speech"
                            break
                    else:
                        speech_frames.append(chunk)
                        if speech_like:
                            speech_chunks += 1
                            silence_run = 0
                        else:
                            silence_run += 1
                        if silence_run >= silence_stop_chunks:
                            outcome = "silence_stop"
                            break
                        if chunks_seen >= max_chunks:
                            outcome = "max_time"
                            break

                # Stop arecord — terminate and reap on every path
                if proc is not None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        proc.kill()
                        try:
                            proc.wait(timeout=2)
                        except Exception:
                            pass
                    proc = None

                elapsed = _t.monotonic() - t_start
                speech_sec = speech_chunks * chunk_sec
                print(f"[snarling] VAD done: outcome={outcome}, speech={speech_sec:.1f}s, total={elapsed:.1f}s")
                try: append_log(f"VAD done: {outcome} speech={speech_sec:.1f}s total={elapsed:.1f}s")
                except: pass

                if outcome == "no_speech" or speech_sec < VAD_MIN_SPEECH_SEC:
                    # Nothing worth transcribing — clean return to idle
                    self.state = STATE_SLEEPING
                    self.status_message = "🔇 No speech detected"
                    self.status_timer = 120  # ~4 seconds
                    self.led_timer = 0
                    try: append_log("VAD no speech — skipped transcription")
                    except: pass
                    return

                # Keep a little tail room after last speech (avoid clipping final word)
                # speech_frames already contains everything since onset incl. the silence
                # run that triggered the stop; trim only the excess beyond tail_chunks.
                keep_frames = speech_frames[:-max(0, silence_run - tail_chunks)] if outcome == "silence_stop" and silence_run > tail_chunks else speech_frames
                if not keep_frames:
                    keep_frames = speech_frames

                # Write WAV (16 kHz mono S16 — accepted by OpenAI transcription)
                with _wave.open(wav_path, 'wb') as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(VAD_SAMPLE_RATE)
                    wf.writeframes(b''.join(keep_frames))

                # BUGFIX (2026-12-05): len(keep_frames) counts 32ms chunks, not
                # bytes — real captures computed as ~0.0s (cosmetic since Oct)
                # and tripped the 0.5s rejection guard for ALL recordings.
                dur = sum(len(f) for f in keep_frames) / 2 / VAD_SAMPLE_RATE
                print(f"[snarling] WAV written: {wav_path} ({dur:.1f}s of {elapsed:.1f}s recorded)")
                try: append_log(f"VAD wav: {dur:.1f}s written")
                except: pass

                # Hardening (2026-12-04 owner-approved; scoped 2026-12-05): sub-0.5s
                # WAKE captures only — no transcription + wake cooldown so chatter
                # can't chain cycles. Button-triggered captures are NEVER gated.
                if dur < 0.5 and getattr(self, "_voice_source", "button") == "wake":
                    try: append_log(f"VAD wav rejected: {dur:.2f}s < 0.5s minimum — no transcription, wake cooldown 10s")
                    except: pass
                    self.state = STATE_SLEEPING
                    self.status_message = "🔇 Too brief"
                    self.status_timer = 120
                    self.led_timer = 0
                    self._wake_cooldown_until = time.monotonic() + 10.0
                    return

                # Show thinking state
                self.state = STATE_PROCESSING
                self.status_message = "⏱ Thinking..."
                self.status_timer = 360

                self._post_voice_wav(wav_path)

            except Exception as e:
                print(f"[snarling] Voice input error: {e}")
                try: append_log(f"voice error: {e}")
                except: pass
                # Reap arecord if still alive
                if proc is not None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=2)
                    except Exception:
                        try: proc.kill()
                        except Exception: pass
                self.state = STATE_PROCESSING
                self.status_message = "⚠ Voice error"
                self.status_timer = 120  # ~4 seconds
                self.led_timer = 30
                return
            finally:
                self._voice_recording = False
                if proc is not None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=2)
                    except Exception:
                        try: proc.kill()
                        except Exception: pass

        voice_thread = threading.Thread(target=_record_and_post, daemon=True)
        voice_thread.start()

    def _post_voice_wav(self, wav_path):
        """POST the recorded WAV path to the plugin's /transcribe-and-reply endpoint."""
        import requests as req_lib
        url = f"{GATEWAY_URL}/transcribe-and-reply"
        try:
            response = req_lib.post(
                url,
                json={"wav_path": wav_path},
                headers={"Authorization": f"Bearer {GATEWAY_TOKEN}"},
                timeout=30,
            )
            print(f"[snarling] Transcribe response: {response.status_code} {response.text[:200]}")
            try: append_log(f"transcribe response: {response.status_code}")
            except: pass
            if response.status_code != 200:
                print(f"[snarling] Transcribe failed: {response.status_code}")
                try: append_log(f"transcribe failed: {response.status_code}")
                except: pass
                self.state = STATE_PROCESSING
                self.status_message = "⚠ No connection"
                self.status_timer = 120  # ~4 seconds
                self.led_timer = 30
            # On success, plugin handles state transitions via /state API
        except Exception as e:
            print(f"[snarling] Transcribe POST error: {e}")
            try: append_log(f"transcribe error: {e}")
            except: pass
            self.state = STATE_PROCESSING
            self.status_message = "⚠ No internet"
            self.status_timer = 120  # ~4 seconds
            self.led_timer = 30

        # Don't clean up WAV — plugin will read it async.
        # Clean up after a delay instead.
        import threading
        def _cleanup_later(path, delay=60):
            import time
            time.sleep(delay)
            try:
                os.unlink(path)
            except:
                pass
        threading.Thread(target=_cleanup_later, args=(wav_path,), daemon=True).start()

    def toggle_sleep_mode(self):
        """Toggle sleep mode for screen (replaces cycle_state)"""
        self.screen_asleep = not self.screen_asleep
        
        if self.screen_asleep:
            # Entering sleep mode
            self.status_message = "☽ Sleep mode"
            self.status_timer = 60  # 2 seconds at 30fps
            self.led_timer = 0  # Turn off LED immediately
        else:
            # Waking up
            self.status_message = "☀ Wake up"
            self.status_timer = 45  # 1.5 seconds at 30fps
            # Restore LED for current state
            self.led_timer = 10

    def cycle_state(self):
        """Cycle through states for demo"""
        states = [STATE_SLEEPING, STATE_PROCESSING, STATE_COMMUNICATING, STATE_ERROR]
        current_idx = states.index(self.state)
        self.state = states[(current_idx + 1) % len(states)]
        self.status_message = f"State: {self.state.upper()}"
        self.status_timer = 45

        # Reset face animation when state changes

        # LED on for 10 seconds on state change
        self.led_timer = 10
        self.face_index = 0
        self.face_timer = 0
        faces = FaceExpressions.get_faces_for_state(self.state)
        self.current_face = faces[0] if faces else "(◕‿‿◕)"

    # ── Thermal view rendering ──────────────────────────────────────

    def _draw_thermal_view(self):
        """Render thermal camera heat map on the display."""
        if not self._thermal_available or self.thermal is None:
            self._thermal_view = False
            return

        frame_data = self.thermal.latest_frame
        if frame_data is None:
            # No frame yet — show "waiting" message
            self.draw.rectangle((0, 0, WIDTH, HEIGHT), fill=(0, 0, 0))
            try:
                font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf", 24)
            except OSError:
                font = ImageFont.load_default()
            self.draw.text((10, HEIGHT // 2 - 12), "Thermal...", fill=(255, 255, 255), font=font)
            return

        # Delegate to thermal_view module (optional — graceful fallback if missing)
        try:
            from thermal_view import draw_thermal_view
            if not draw_thermal_view(self.draw, WIDTH, HEIGHT, frame_data):
                # No frame data — show waiting
                pass
        except ImportError:
            # thermal_view.py not available — disable thermal view
            self._thermal_view = False
            logger.warning("thermal_view module not found, disabling thermal view")

    def toggle_mute(self):
        """Toggle mute/quiet mode.

        Restored as a proper method 2026-12-07: a botched extraction had left
        this body orphaned inside _draw_thermal_view, so every thermal frame
        flipped self.mute — leaving the 🔇 indicator permanently stuck over
        the banner panel. Currently unbound (no button maps to it)."""
        self.mute = not self.mute
        self.status_message = "Muted" if self.mute else "Unmuted"
        self.status_timer = 45

    def toggle_thermal_view(self):
        """Toggle between normal snarling view and thermal camera view."""
        self._thermal_view = not self._thermal_view
        if self._thermal_view:
            self.status_message = "Thermal View"
            self.status_timer = 30  # ~1 second
        else:
            self.status_message = "Normal View"
            self.status_timer = 30

    # ── Thermal sensor callbacks ────────────────────────────────────

    def _on_thermal_frame_data(self, blobs, best_person, ambient_temp):
        """Called by ThermalSensor every frame at 4Hz with raw blob data.
        This is the V2 pipeline entry point — no debounce, full rate.
        Runs in the thermal sensor's thread — must be thread-safe."""
        if self._v2_tracker is None:
            return
        try:
            self._v2_process_frame(blobs, ambient_temp)
        except Exception as e:
            import traceback
            append_log(f"V2 frame data error: {e}\n{traceback.format_exc()}")

    def _v2_process_frame(self, blobs, ambient_temp):
        """Feed thermal frame data into V2 pipeline: tracker → measurements → world_state.
        Also checks for scheduled observation triggers.
        Called from the thermal sensor thread — must be thread-safe.

        Args:
            blobs: list of dicts with keys: centroid, pixel_count, temp_min, temp_max, temp_mean
            ambient_temp: current ambient temperature from thermal sensor
        """
        if self._v2_tracker is None:
            return

        # Gaze feed: expose dominant blob's 2D centroid for the face renderer
        # (wire-up comes later via faces.gaze; stored raw here under env lock).
        if blobs:
            try:
                dominant = max(blobs, key=lambda b: b.get("pixel_count", 0))
                with self._environmental_lock:
                    self._environmental_state["gaze_centroid"] = dominant["centroid"]  # (row, col) on 32x24 grid
                    self._environmental_state["gaze_ts"] = time.time()
            except Exception as e:
                append_log(f"gaze centroid update error: {e}")

        # Log first 3 frames on startup, then every 1000th frame for liveness
        if not hasattr(self, '_v2_frame_count'):
            self._v2_frame_count = 0
        self._v2_frame_count += 1
        if self._v2_frame_count <= 3 or self._v2_frame_count % 1000 == 0:
            append_log(f"V2 frame #{self._v2_frame_count}: {len(blobs)} blobs, ambient={ambient_temp:.1f}")

        try:
            # 1. Track blobs
            tracked = self._v2_tracker.update(blobs)

            # 2. Extract measurements
            measurements = self._v2_measurement_extractor.extract(tracked)

            # 3. Update world state
            self._v2_world_state.update(measurements)

            # 4. Check for scheduled trigger (throttled to every 30s)
            now = time.time()
            if now - self._v2_last_scheduled_check >= 30.0:
                self._v2_last_scheduled_check = now
                snapshot = self._v2_world_state.get_snapshot()
                with self._environmental_lock:
                    presence_active = self._environmental_state.get("present", False)
                event = self._v2_trigger_scheduler.on_scheduled(snapshot, presence_active=presence_active)
                if event is not None:
                    # Agent context: distilled view without histories
                    agent_context = self._v2_world_state.get_agent_context("scheduled")
                    v2_event = {
                        "type": "observation_report",
                        "trigger_reason": "scheduled",
                        "present": event.present,
                        "absent_duration": event.absent_duration,
                        "absent_duration_sec": event.absent_duration_sec,
                        "world_state": agent_context,
                        "changes_since_last": event.changes_since_last,
                        "timestamp": event.timestamp,
                    }
                    self._post_environmental_event(v2_event)
                    n_sources = agent_context.get("summary", {}).get("source_count", "?")
                    n_attention = len(agent_context.get("attention_sources", []))
                    # Log attention threshold check for scheduled observations
                    ATTENTION_THRESHOLD = 4
                    would_reject = n_attention < ATTENTION_THRESHOLD if isinstance(n_attention, int) else False
                    append_log(f"V2 observation_report (scheduled): {n_sources} sources, {n_attention} attention, threshold_check={'REJECT' if would_reject else 'PASS'} (need>={ATTENTION_THRESHOLD})")

                    # Periodic attention log: every 5 minutes while present, log source data
                    # This gives us a time series for threshold tuning, not just event boundaries
                    if presence_active and now - self._attention_log_last_ts >= 300:
                        self._attention_log_last_ts = now
                        periodic_entry = {
                            "ts": int(now),
                            "type": "attention_periodic",
                            "source_count": len(snapshot.get("sources", {})),
                            "attention_sources": n_attention,
                        }
                        # Temperature distribution
                        sources = snapshot.get("sources", {})
                        attention_srcs = [s for s in sources.values() if s.get("observation_count", 0) >= 3 and s.get("centroid_drift", 999) < 2.0 and s.get("peak_temp", 0) > 28.5]
                        if attention_srcs:
                            temp_ranges = {"body_range": 0, "warm_range": 0, "hot_range": 0}
                            for s in attention_srcs:
                                peak = s.get("peak_temp", 0)
                                if peak >= 40:
                                    temp_ranges["hot_range"] += 1
                                elif peak >= 34:
                                    temp_ranges["warm_range"] += 1
                                else:
                                    temp_ranges["body_range"] += 1
                            periodic_entry["attention_temp_distribution"] = temp_ranges
                            avg_drift = sum(s.get("centroid_drift", 0) for s in attention_srcs) / len(attention_srcs)
                            periodic_entry["avg_drift"] = round(avg_drift, 3)
                        self._log_presence_event_raw(periodic_entry)
        except Exception:
            import traceback
            append_log(f"V2 scheduled check error: {traceback.format_exc()}")
            # V2 is additive — never let errors break V1

    def _on_thermal_presence_change(self, absent, present, ambient_temp=None):
        """Callback from thermal sensor when presence state changes.
        Runs in the thermal sensor's thread — must be thread-safe."""
        now = time.time()

        # Detect present→absent transition for leaving face
        if not present and self._prev_env_present:
            self._leaving_face_active = True
            self._leaving_face_timer = 0.5  # 500ms leaving face

        self._prev_env_present = present

        with self._environmental_lock:
            self._environmental_state["present"] = present
            self._environmental_state["last_change"] = now
            self._environmental_state["ambient_temp"] = ambient_temp
            if present:
                self._environmental_state["proximity_zone"] = "approaching"
                self._environmental_state["proximity"] = max(self._environmental_state["proximity"], 0.3)
            else:
                self._environmental_state["proximity_zone"] = "absent"
                self._environmental_state["proximity"] = 0.0
            self._environmental_state["source"] = "thermal"

        if present:
            # Person appeared — instant reaction (no perceptual delay)
            self._proximity_face_pending = "(⊙◡⊙)"  # Awareness: eyes widening
            self._proximity_face_time = now
            # Start brightness ramp toward "approaching" level
            self._brightness_target = 0.5
            self._brightness_ramp_start = now
            self._brightness_ramp_duration = 0.7
        else:
            # Person disappeared — dim down immediately (no perceptual delay on leaving)
            self._proximity_face_pending = "(≖◡◡≖)"  # Dozing
            self._proximity_face_time = now
            self._brightness_target = self._absent_brightness_floor()
            self._brightness_ramp_start = now
            self._brightness_ramp_duration = 0.9  # Slower fade-out
            # Clear the LED block so next presence starts fresh
            self._led_block_presence_glow = False

        # ── V2: notify trigger scheduler of presence change ────────
        if self._v2_trigger_scheduler is not None:
            try:
                self._v2_trigger_scheduler.on_presence_change(present)
            except Exception:
                pass  # V2 never blocks V1

        # Post presence change event to OpenClaw plugin
        if present and self._last_absence_time is not None:
            absent_duration = time.time() - self._last_absence_time
            absent_str = self._format_duration(absent_duration)
            # Only update _last_absence_duration_sec with the REAL absence (>= 60s).
            # Thermal flicker (1-5s) should NOT overwrite the meaningful absence duration
            # that the presence_settled event needs for the consent cascade.
            if absent_duration >= 60 or self._last_absence_duration_sec is None:
                self._last_absence_duration_sec = absent_duration
        else:
            absent_str = None
            absent_duration_sec = None

        # Only include absent_duration_sec on return events
        event_data = {
            "type": "presence_change",
            "present": present,
            "absent_duration": absent_str,  # None on departure, formatted string on return
            "timestamp": time.time(),
        }
        if present and self._last_absence_duration_sec is not None:
            event_data["absent_duration_sec"] = self._last_absence_duration_sec

        # Presence postprocessing: track session stats for log enrichment
        if present:
            # Arrival — start new session
            self._presence_start_time = time.time()
            self._proximity_peak = 0.0
            self._zone_flip_count = 0
            self._approach_start_time = None  # will be set on first approaching zone
        else:
            # Departure — compute dwell_sec for log
            dwell_sec = None
            if self._presence_start_time is not None:
                dwell_sec = time.time() - self._presence_start_time
            # Log departure with postprocessed data
            departure_log_entry = {
                "ts": int(time.time()),
                "type": "presence_change",
                "p": 0,
            }
            if dwell_sec is not None:
                departure_log_entry["dwell_sec"] = round(dwell_sec, 1)
            if self._proximity_peak > 0:
                departure_log_entry["prox_peak"] = round(self._proximity_peak, 2)
            if self._zone_flip_count > 0:
                departure_log_entry["zone_flips"] = self._zone_flip_count
            # Add attention source data at departure for lifecycle tracking
            if self._v2_world_state is not None:
                try:
                    snapshot = self._v2_world_state.get_snapshot()
                    sources = snapshot.get("sources", {})
                    attention_sources = [s for s in sources.values() if s.get("observation_count", 0) >= 3 and s.get("centroid_drift", 999) < 2.0 and s.get("peak_temp", 0) > 28.5]
                    departure_log_entry["source_count"] = len(sources)
                    departure_log_entry["attention_sources"] = len(attention_sources)
                except Exception:
                    pass  # V2 never blocks V1
            self._log_presence_event_raw(departure_log_entry)

        self._post_environmental_event(event_data)

        # Log arrival presence event to local file (departures logged above)
        if present:
            # Add attention source data at arrival for lifecycle tracking
            arrival_entry = {
                "ts": int(time.time()),
                "type": "presence_change",
                "p": 1,
            }
            if event_data.get("absent_duration_sec") is not None:
                arrival_entry["abs"] = event_data["absent_duration_sec"]
            if self._v2_world_state is not None:
                try:
                    snapshot = self._v2_world_state.get_snapshot()
                    sources = snapshot.get("sources", {})
                    attention_sources = [s for s in sources.values() if s.get("observation_count", 0) >= 3 and s.get("centroid_drift", 999) < 2.0 and s.get("peak_temp", 0) > 28.5]
                    arrival_entry["source_count"] = len(sources)
                    arrival_entry["attention_sources"] = len(attention_sources)
                except Exception:
                    pass
            self._log_presence_event_raw(arrival_entry)

        if present:
            # Start settling timer — fire presence_settled after 60s of stable presence
            if self._settling_timer is not None:
                self._settling_timer.cancel()
            self._settling_timer = threading.Timer(60.0, self._on_presence_settled)
            self._settling_timer.daemon = True
            self._settling_timer.start()
        else:
            # Cancel settling timer and reset state if they leave before settling
            if self._settling_timer is not None:
                self._settling_timer.cancel()
                self._settling_timer = None
            self._is_settled = False

        if not present:
            self._last_absence_time = time.time()

        print(f"[snarling] Presence change: absent={absent}, present={present}")

    def _on_thermal_proximity_change(self, old_zone, new_zone, proximity, ambient_temp=None):
        """Called by ThermalSensor when proximity zone changes.
        Runs in the thermal sensor's thread — must be thread-safe."""
        now = time.time()

        # Presence postprocessing: track zone flips, proximity peak, approach time
        if self._presence_start_time is not None:
            # Only count zone flips during an active presence session
            self._zone_flip_count += 1
            if proximity > self._proximity_peak:
                self._proximity_peak = proximity
            if new_zone == "approaching" and self._approach_start_time is None:
                self._approach_start_time = now

        with self._environmental_lock:
            self._environmental_state["proximity"] = proximity
            self._environmental_state["proximity_zone"] = new_zone
            self._environmental_state["last_change"] = now
            self._environmental_state["source"] = "thermal"
            self._environmental_state["ambient_temp"] = ambient_temp

        # Force face update after short delay when proximity changes (0.5s smooth)
        self.face_timer = 1.5  # Takes ~0.5s to reach 2.0 threshold

        # Brightness targets based on proximity zone
        if new_zone == "present":
            # Close range — full brightness with slight overshoot for "lock-on"
            self._brightness_target = 1.0  # Full brightness on close proximity
            self._proximity_face_pending = "(◠‿◠)"  # I see you
            self._proximity_face_time = now  # instant
            self._brightness_ramp_start = now
            self._brightness_ramp_duration = 0.7
        elif new_zone == "approaching":
            # Mid range — partial brightness
            self._brightness_target = 0.3 + proximity * 0.7
            self._proximity_face_pending = "(⊙◡⊙)"  # Awareness
            self._proximity_face_time = now  # instant
            self._brightness_ramp_start = now
            self._brightness_ramp_duration = 0.7
        else:
            # Absent — dim
            self._brightness_target = self._absent_brightness_floor()
            self._proximity_face_pending = "(≖◡◡≖)"  # Dozing
            self._proximity_face_time = now
            self._brightness_ramp_start = now
            self._brightness_ramp_duration = 0.9

        print(f"[snarling] Proximity change: {old_zone} -> {new_zone} ({proximity:.2f})")

    def _on_thermal_display_zone_change(self, old_zone, new_zone, proximity, ambient_temp=None):
        """Called by ThermalSensor when the fast-debounced display zone changes.
        Runs in the thermal sensor's thread — must be thread-safe.
        This is the fast path (2-frame debounce) for face and LED reactivity.
        The confirmed (30-frame) path is _on_thermal_proximity_change."""
        now = time.time()

        # Update display zone/proximity in environmental state
        with self._environmental_lock:
            self._environmental_state["display_zone"] = new_zone
            self._environmental_state["display_proximity"] = proximity

        # Face and brightness transitions (same logic as confirmed path, but faster)
        self.face_timer = 1.5  # Takes ~0.5s to reach 2.0 threshold

        if new_zone == "present":
            self._brightness_target = 1.0
            self._proximity_face_pending = "(◠‿◠)"  # I see you
            self._proximity_face_time = now  # instant
            self._brightness_ramp_start = now
            self._brightness_ramp_duration = 0.7
        elif new_zone == "approaching":
            self._brightness_target = 0.3 + proximity * 0.7
            self._proximity_face_pending = "(⊙◡⊙)"  # Awareness
            self._proximity_face_time = now  # instant
            self._brightness_ramp_start = now
            self._brightness_ramp_duration = 0.7
        else:
            self._brightness_target = self._absent_brightness_floor()
            self._proximity_face_pending = "(≖◡◡≖)"  # Dozing
            self._proximity_face_time = now
            self._brightness_ramp_start = now
            self._brightness_ramp_duration = 0.9

        # Display zone changes are frequent (2-frame debounce) — skip journal logging

    @staticmethod
    def _ease_out_cubic(t):
        """Ease-out cubic: fast start, slow settle. t in [0, 1]."""
        return 1 - (1 - t) ** 3

    @staticmethod
    def _format_duration(seconds):
        """Format seconds into a human-readable duration string like '3h20m' or '45s'."""
        if seconds < 60:
            return f"{int(seconds)}s"
        elif seconds < 3600:
            minutes = int(seconds // 60)
            secs = int(seconds % 60)
            return f"{minutes}m{secs}s" if secs else f"{minutes}m"
        else:
            hours = int(seconds // 3600)
            minutes = int((seconds % 3600) // 60)
            return f"{hours}h{minutes}m" if minutes else f"{hours}h"

    def _update_presence_db(self, present, confidence="high"):
        """Write deterministic presence fields directly to presence.db.
        Only writes: present, since, last_seen, presence_confidence, updated_at.
        Leaves environment_summary and environment_summary_updated_at untouched — the agent owns those."""
        db_path = "/home/openpi/.openclaw/workspace-environmental/memory/presence.db"
        try:
            import sqlite3 as _sql
            conn = _sql.connect(db_path, timeout=5)
            cur = conn.cursor()
            now_iso = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())

            # Read current row to preserve environment_summary + its timestamp
            cur.execute("SELECT environment_summary, environment_summary_updated_at FROM presence WHERE id = 1")
            row = cur.fetchone()
            old_summary = row[0] if row else "environment_stable"
            old_summary_ts = row[1] if row and row[1] else ""

            if present:
                # Arriving: since = arrival time (always reset on arrival)
                cur.execute("""UPDATE presence SET
                    present = ?,
                    since = ?,
                    last_seen = ?,
                    presence_confidence = ?,
                    environment_summary = ?,
                    environment_summary_updated_at = ?,
                    updated_at = ?
                WHERE id = 1""", (
                    1,
                    now_iso,  # since: arrival time
                    now_iso,  # last_seen
                    confidence,
                    old_summary,  # preserve agent's interpretive label
                    old_summary_ts,  # preserve agent's timestamp
                    now_iso,  # updated_at
                ))
            else:
                # Departing/absent: since = when absence started
                absence_since = now_iso
                if self._last_absence_time is not None:
                    absence_since = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(self._last_absence_time))
                cur.execute("""UPDATE presence SET
                    present = ?,
                    since = ?,
                    last_seen = ?,
                    presence_confidence = ?,
                    environment_summary = ?,
                    environment_summary_updated_at = ?,
                    updated_at = ?
                WHERE id = 1""", (
                    0,
                    absence_since,    # when absence started
                    now_iso,          # last_seen = now
                    confidence,
                    old_summary,  # preserve agent's interpretive label
                    old_summary_ts,  # preserve agent's timestamp
                    now_iso,  # updated_at
                ))
            conn.commit()
            conn.close()
            append_log(f"presence.db updated: present={present}")
        except Exception as e:
            append_log(f"presence.db write failed: {e}")

    def _post_environmental_event(self, event_data):
        """Post an environmental event to the OpenClaw plugin.
        Fire-and-forget — if the plugin isn't listening, that's fine.
        Only posts if ENVIRONMENTAL_EVENTS_ENABLED is True."""
        if not ENVIRONMENTAL_EVENTS_ENABLED:
            return

        # Write deterministic presence fields to presence.db directly.
        # This ensures presence.db stays current even if the agent never
        # receives push events (which it doesn't — see bug #86090).
        event_type = event_data.get("type")
        event_present = event_data.get("present")
        append_log(f"_post_env: type={event_type}, present={event_present}, settled={self._is_settled}")
        if event_present is not None:
            if event_type == "presence_settled":
                self._update_presence_db(present=True)
            elif event_type == "thermal_alert":
                # Attention threshold not met — do NOT write to presence.db
                # presence.db stays absent. thermal_alert goes to agent for classification.
                pass  # no DB write for thermal alerts
            elif event_type == "presence_change":
                if event_present:
                    self._update_presence_db(present=True)
                else:
                    self._update_presence_db(present=False)
            elif event_type == "observation_report":
                # Observation reports: update present based on settled state
                if event_present:
                    self._update_presence_db(present=True)
                else:
                    self._update_presence_db(present=False)

        # Don't send thermal_alert events to the environmental agent yet.
        # They're logged locally but not forwarded until Stage 3 is ready.
        if event_data.get("trigger_reason") == "thermal_alert":
            append_log(f"thermal_alert: logged locally, not forwarded to agent (Stage 3 pending)")
            return

        try:
            import requests as req_lib
            gateway_token = GATEWAY_TOKEN
            req_lib.post(
                f"{GATEWAY_URL}/environmental-event",
                json=event_data,
                headers={
                    "Authorization": f"Bearer {gateway_token}",
                    "Content-Type": "application/json"
                },
                timeout=2
            )
        except Exception:
            pass  # Silent fail — plugin may not be running

        # Persist observation reports to disk so the environmental agent can
        # re-read them later (events are fire-and-forget — if the agent fails
        # to process, the data is gone). Only the latest report is kept.
        if event_data.get("type") == "observation_report":
            try:
                import json as _json
                _json.dump(event_data, open("/tmp/latest-observation-report.json", "w"), indent=2)
            except Exception:
                pass

    def _log_presence_event(self, event_data):
        """Append a presence event as a single JSON line to /tmp/presence-log.jsonl.
        Compact format for low token cost when the environmental agent reads it."""
        try:
            import json as _json
            entry = {
                "ts": int(event_data.get("timestamp", time.time())),
                "type": event_data.get("type"),
            }
            if "present" in event_data:
                entry["p"] = 1 if event_data["present"] else 0
            if event_data.get("absent_duration_sec") is not None:
                entry["abs"] = event_data["absent_duration_sec"]
            with open("/tmp/presence-log.jsonl", "a") as f:
                f.write(_json.dumps(entry, separators=(',', ':')) + "\n")
        except Exception:
            pass  # Silent fail — logging is best-effort

    def _log_presence_event_raw(self, entry):
        """Append a pre-built entry dict to /tmp/presence-log.jsonl.
        Used for events with postprocessed fields like dwell_sec, prox_peak, etc."""
        try:
            import json as _json
            with open("/tmp/presence-log.jsonl", "a") as f:
                f.write(_json.dumps(entry, separators=(',', ':')) + "\n")
        except Exception:
            pass  # Silent fail — logging is best-effort

    def _on_presence_settled(self):
        """Called 60 seconds after stable presence detected.
        Fires observation_report with trigger_reason='presence_settled' if
        attention_sources >= ATTENTION_THRESHOLD, otherwise rejects settlement
        and fires thermal_alert instead of presence_settled."""
        ATTENTION_THRESHOLD = 4  # minimum attention sources for confirmed presence

        # Check attention threshold before promoting to settled
        n_attention = 0
        attention_passed = True  # default to pass if V2 unavailable
        if self._v2_world_state is not None:
            try:
                snapshot = self._v2_world_state.get_snapshot()
                sources = snapshot.get("sources", {})
                attention_sources_list = [s for s in sources.values() if s.get("observation_count", 0) >= 3 and s.get("centroid_drift", 999) < 2.0 and s.get("peak_temp", 0) > 28.5]
                n_attention = len(attention_sources_list)
                attention_passed = n_attention >= ATTENTION_THRESHOLD
            except Exception as e:
                append_log(f"presence_settled attention check error: {e}")

        if attention_passed:
            self._is_settled = True
            settled_type = "presence_settled"
        else:
            # Not enough attention sources — reject settlement, stay approaching
            append_log(f"thermal_alert: {n_attention} attention sources < {ATTENTION_THRESHOLD} threshold, not a confirmed person")
            settled_type = "thermal_alert"

        absent_sec = self._last_absence_duration_sec
        absent_str = self._format_duration(absent_sec) if absent_sec else None

        # Compute approach_sec from approach start time
        approach_sec = None
        if self._approach_start_time is not None:
            approach_sec = round(time.time() - self._approach_start_time, 1)

        # Log settled/rejected event locally (for audit trail)
        settled_log_entry = {
            "ts": int(time.time()),
            "type": settled_type,
            "abs": absent_sec if absent_sec else 0,
        }
        if approach_sec is not None:
            settled_log_entry["approach_sec"] = approach_sec
        if self._proximity_peak > 0:
            settled_log_entry["prox_peak"] = round(self._proximity_peak, 2)
        if self._zone_flip_count > 0:
            settled_log_entry["zone_flips"] = self._zone_flip_count

        # Add attention source data for threshold tuning
        if self._v2_world_state is not None:
            try:
                snapshot = self._v2_world_state.get_snapshot()
                sources = snapshot.get("sources", {})
                established = [s for s in sources.values() if s.get("observation_count", 0) >= 3]
                attention_sources = [s for s in sources.values() if s.get("observation_count", 0) >= 3 and s.get("centroid_drift", 999) < 2.0 and s.get("peak_temp", 0) > 28.5]
                settled_log_entry["source_count"] = len(sources)
                settled_log_entry["established_sources"] = len(established)
                settled_log_entry["attention_sources"] = len(attention_sources)
                # Temperature distribution: group attention sources by peak temp range
                if attention_sources:
                    temp_ranges = {"body_range": 0, "warm_range": 0, "hot_range": 0}
                    for s in attention_sources:
                        peak = s.get("peak_temp", 0)
                        if peak >= 40:
                            temp_ranges["hot_range"] += 1  # burners, oven
                        elif peak >= 34:
                            temp_ranges["warm_range"] += 1  # warm objects
                        else:
                            temp_ranges["body_range"] += 1  # body temp range
                    settled_log_entry["attention_temp_distribution"] = temp_ranges
                    # Average drift and stability of attention sources
                    avg_drift = sum(s.get("centroid_drift", 0) for s in attention_sources) / len(attention_sources)
                    settled_log_entry["avg_drift"] = round(avg_drift, 3)
                else:
                    settled_log_entry["attention_temp_distribution"] = {"body_range": 0, "warm_range": 0, "hot_range": 0}
            except Exception as e:
                append_log(f"attention_log error in settled event: {e}")

        self._log_presence_event_raw(settled_log_entry)

        # Fire V2 observation_report with appropriate trigger_reason
        # If attention_passed, trigger is 'presence_settled' (confirmed presence)
        # If rejected, trigger is 'thermal_alert' (thermal activity but not enough attention)
        v2_trigger_reason = settled_type  # 'presence_settled' or 'thermal_alert'
        if self._v2_trigger_scheduler is not None and self._v2_world_state is not None:
            try:
                snapshot = self._v2_world_state.get_snapshot()
                event = self._v2_trigger_scheduler.on_presence_settled(snapshot)
                if event is not None:
                    # Agent context: distilled view without histories
                    agent_context = self._v2_world_state.get_agent_context(v2_trigger_reason)
                    v2_event = {
                        "type": "observation_report",
                        "trigger_reason": v2_trigger_reason,
                        "present": True,
                        "absent_duration": event.absent_duration,
                        "absent_duration_sec": event.absent_duration_sec,
                        "world_state": agent_context,
                        "changes_since_last": event.changes_since_last,
                        "timestamp": event.timestamp,
                    }
                    append_log(f"{v2_trigger_reason} → _post_env: type={v2_event.get('type')}, present={v2_event.get('present')}, attention={'PASS' if attention_passed else 'REJECT'}")
                    self._post_environmental_event(v2_event)
            except Exception as e:
                append_log(f"V2 {v2_trigger_reason} error: {e}")

        print(f"[snarling] Presence {'settled' if attention_passed else 'REJECTED (not enough attention sources)'} (absent for {absent_str or 'unknown'} before return)")

        # If attention threshold was rejected, retry settling in 30 seconds
        # This handles the case where sources need more time to establish
        # (e.g., person just walked in and sources are still accumulating)
        if not attention_passed:
            if self._settling_timer is not None:
                self._settling_timer.cancel()
            self._settling_timer = threading.Timer(30.0, self._on_presence_settled)
            self._settling_timer.daemon = True
            self._settling_timer.start()
            append_log("thermal_alert: retrying settlement check in 30s")

    # ── End thermal callbacks ───────────────────────────────────────

    def approve_request(self):
        """Handle approval button press (A button in approval state)"""
        if self.state == STATE_AWAITING_APPROVAL:
            print("[snarling] Request APPROVED by user")
            self.approval_counts["approved"] += 1
            print(f"[snarling] Running total — approved: {self.approval_counts['approved']}, rejected: {self.approval_counts['rejected']}")
            self.status_message = "✓ APPROVED"
            self.status_timer = 60
            # Forward approval response
            self.forward_approval_response(approved=True)
            # Activate next queued approval or return to normal
            self._advance_after_approval()

    def reject_request(self):
        """Handle rejection button press (B button in approval state)"""
        if self.state == STATE_AWAITING_APPROVAL:
            print("[snarling] Request REJECTED by user")
            self.approval_counts["rejected"] += 1
            print(f"[snarling] Running total — approved: {self.approval_counts['approved']}, rejected: {self.approval_counts['rejected']}")
            self.status_message = "✗ REJECTED"
            self.status_timer = 60
            # Forward approval response
            self.forward_approval_response(approved=False)
            # Activate next queued approval or return to normal
            self._advance_after_approval()

    def _advance_after_approval(self):
        """After an approval is resolved (approved/rejected/timed out),
        either show the next queued approval or return to normal state."""
        # Clear current approval fields
        self._pending_approval_id = None
        self._pending_flow_id = None
        self._pending_approval_secret = None
        self._pending_session_key = None
        # Approval banner lifecycle is over — kill the 2-hour status_timer it
        # set. Without this, _is_banner_active() stays True for hours after
        # resolution: separator line + face shifted up + empty banner area
        # (the "ghost" when the status_message is empty).
        self.status_timer = 0
        self.status_message = ""

        if self._approval_queue:
            # Pop the next queued approval and display it
            next_entry = self._approval_queue.pop(0)
            print(f"[snarling] Advancing to next queued approval: {next_entry.get('request_id')}")
            self._activate_approval(next_entry)
        elif self._notify_stack:
            # No more approvals — show queued notifications
            self.state = STATE_SLEEPING
            self.led_timer = 0
            self._activate_next_notification()
        else:
            # Nothing queued — back to sleeping
            self.state = STATE_SLEEPING
            self.led_timer = 0

    def forward_approval_response(self, approved):
        request_id = getattr(self, '_pending_approval_id', 'unknown')
        session_key = getattr(self, '_pending_session_key', None) or 'agent:main:main'
        print(f"[snarling] Forwarding approval for {request_id}: {'APPROVED' if approved else 'REJECTED'} (sessionKey={session_key})")
        try:
            import requests as req_lib
            # Call OpenClaw's approval-callback webhook
            gateway_token = GATEWAY_TOKEN
            webhook_url = f"{GATEWAY_URL}/approval-callback"
            response_data = {
                "request_id": request_id,
                "approved": approved,
                "secret": getattr(self, '_pending_approval_secret', None),
                "sessionKey": session_key,
                "flow_id": getattr(self, '_pending_flow_id', None)
            }
            response = req_lib.post(
                webhook_url,
                json=response_data,
                headers={"Authorization": f"Bearer {gateway_token}"},
                timeout=5
            )
            print(f"[snarling] Webhook status: {response.status_code}")
            if response.status_code == 200:
                print(f"[snarling] OpenClaw acknowledged: {response.json().get('message', 'OK')}")

            # Wake approach: After the webhook callback, use the OpenClaw WebSocket RPC
            # API to trigger a heartbeat. This is a separate process (snarling), so it
            # bypasses the "requests-in-flight" issue that internal plugin wake calls
            # suffer from. The WebSocket protocol requires a challenge-response handshake.
            try:
                import threading
                import json as json_mod
                
                def delayed_wake():
                    import time
                    time.sleep(2)  # Wait for webhook handler + session lane to fully unwind
                    try:
                        import websocket
                        ws = websocket.create_connection(
                            _gateway_ws_url(),
                            timeout=10,
                            header=['Authorization: Bearer ' + gateway_token]
                        )
                        # Handle challenge-response handshake
                        challenge_raw = ws.recv()
                        challenge_data = json_mod.loads(challenge_raw)
                        if challenge_data.get('event') == 'connect.challenge':
                            nonce = challenge_data['payload']['nonce']
                            ws.send(json_mod.dumps({'type': 'response', 'payload': {'nonce': nonce}}))
                            print(f'[snarling] WebSocket challenge completed')
                        else:
                            print(f'[snarling] Unexpected first message: {str(challenge_raw)[:100]}')
                        
                        # Trigger immediate heartbeat via RPC
                        hb_msg = json_mod.dumps({
                            'type': 'rpc',
                            'method': 'system.runHeartbeatOnce',
                            'params': {
                                'sessionKey': session_key,
                                'reason': 'hook:approval',
                                'heartbeat': {'target': 'last'}
                            }
                        })
                        ws.send(hb_msg)
                        hb_result = ws.recv()
                        print(f'[snarling] Heartbeat trigger result: {str(hb_result)[:200]}')
                        ws.close()
                    except Exception as e:
                        print(f'[snarling] WebSocket wake failed: {e}')
                
                wake_thread = threading.Thread(target=delayed_wake, daemon=True)
                wake_thread.start()
            except Exception as wake_err:
                print(f'[snarling] Delayed wake setup failed: {wake_err}')
        except Exception as e:
            print(f"[snarling] Webhook call failed: {e}")

    def forward_notification_feedback(self, action, time_to_reveal_sec, time_in_queue_sec=0):
        """Send notification interaction feedback back to the gateway.
        action: 'accepted' (A press after reveal), 'rejected' (B press after reveal), or 'timed_out'
        time_to_reveal_sec: seconds from notification appearing to reveal press (0 if timed out)
        time_in_queue_sec: time spent queued behind other notifications"""
        notify_id = self._notify_id
        callback_url = self._notify_callback_url
        session_key = self._notify_session_key or 'agent:main:main'
        secret = self._notify_secret

        if not notify_id or not callback_url:
            print(f"[snarling] No callback for notification (id={notify_id}, url={callback_url}) — skipping feedback")
            return

        print(f"[snarling] Forwarding notification feedback for {notify_id}: action={action}, time_to_reveal={time_to_reveal_sec + time_in_queue_sec:.1f}s (display={time_to_reveal_sec:.1f}s + queue={time_in_queue_sec:.1f}s) (sessionKey={session_key})")
        try:
            import requests as req_lib
            gateway_token = GATEWAY_TOKEN

            # Add presence data from environmental state
            try:
                with self._environmental_lock:
                    present_at_feedback = self._environmental_state["present"]
                    proximity_at_feedback = round(self._environmental_state["proximity"], 2)
            except Exception:
                present_at_feedback = None
                proximity_at_feedback = None

            # If thermal is unavailable, present should be None (not False)
            if not self._thermal_available:
                present_at_feedback = None
                proximity_at_feedback = None

            response_data = {
                "notification_id": notify_id,
                "action": action,  # 'accepted', 'rejected', or 'timed_out'
                "time_to_reveal_sec": time_to_reveal_sec + time_in_queue_sec,  # total time from send to reveal
                "secret": secret,
                "sessionKey": session_key,
                "present": present_at_feedback,
                "proximity": proximity_at_feedback,
            }
            response = req_lib.post(
                callback_url,
                json=response_data,
                headers={"Authorization": f"Bearer {gateway_token}"},
                timeout=5
            )
            print(f"[snarling] Notification callback status: {response.status_code}")
            if response.status_code == 200:
                print(f"[snarling] Gateway acknowledged: {response.json().get('message', 'OK')}")

            # Wake approach: After the callback, use the OpenClaw WebSocket RPC
            # API to trigger a heartbeat — same pattern as forward_approval_response.
            try:
                import threading
                import json as json_mod

                def delayed_wake():
                    import time
                    time.sleep(2)  # Wait for callback handler + session lane to fully unwind
                    try:
                        import websocket
                        ws = websocket.create_connection(
                            _gateway_ws_url(),
                            timeout=10,
                            header=['Authorization: Bearer ' + gateway_token]
                        )
                        # Handle challenge-response handshake
                        challenge_raw = ws.recv()
                        challenge_data = json_mod.loads(challenge_raw)
                        if challenge_data.get('event') == 'connect.challenge':
                            nonce = challenge_data['payload']['nonce']
                            ws.send(json_mod.dumps({'type': 'response', 'payload': {'nonce': nonce}}))
                            print(f'[snarling] WebSocket challenge completed (notification feedback)')
                        else:
                            print(f'[snarling] Unexpected first message: {str(challenge_raw)[:100]}')

                        # Trigger immediate heartbeat via RPC
                        hb_msg = json_mod.dumps({
                            'type': 'rpc',
                            'method': 'system.runHeartbeatOnce',
                            'params': {
                                'sessionKey': session_key,
                                'reason': 'hook:notification',
                                'heartbeat': {'target': 'last'}
                            }
                        })
                        ws.send(hb_msg)
                        hb_result = ws.recv()
                        print(f'[snarling] Heartbeat trigger result (notification): {str(hb_result)[:200]}')
                        ws.close()
                    except Exception as e:
                        print(f'[snarling] WebSocket wake failed (notification): {e}')

                wake_thread = threading.Thread(target=delayed_wake, daemon=True)
                wake_thread.start()
            except Exception as wake_err:
                print(f'[snarling] Delayed wake setup failed (notification): {wake_err}')
        except Exception as e:
            print(f"[snarling] Notification callback failed: {e}")

    def _notify_sort_key(self, item):
        """Sort key for notification stack: high first, then normal, then low.
        Within same priority, higher _seq (newer) comes first (LIFO)."""
        rank = {'high': 0, 'normal': 1, 'low': 2}.get(item.get('priority', 'normal'), 1)
        return (rank, -item.get('_seq', 0))

    def _prepare_notify_banners(self, message, priority):
        """Build the alternating banners for a notification and set them on self."""
        # Strip emoji characters that DejaVu can't render
        message = self._strip_emoji(message)
        try:
            banner_msg_font = ImageFont.truetype(
                "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf", 19
            )
        except OSError:
            banner_msg_font = ImageFont.load_default()

        def word_wrap(text, font, max_width):
            """Word-wrap text to fit within max_width pixels using the given font."""
            words = text.split()
            lines = []
            current = ""
            for word in words:
                test = f"{current} {word}".strip() if current else word
                bbox = font.getbbox(test)
                text_width = bbox[2] - bbox[0]
                if text_width <= max_width:
                    current = test
                else:
                    if current:
                        lines.append(current)
                    word_bbox = font.getbbox(word)
                    word_width = word_bbox[2] - word_bbox[0]
                    if word_width > max_width:
                        current = word[:len(word)//2] + ".."
                    else:
                        current = word
            if current:
                lines.append(current)
            return lines

        # Split message into 3-line chunks for compact banners
        msg_lines = word_wrap(message, banner_msg_font, max_width=280)

        # Build banners: each banner is 3 lines of content.
        # Capacity target: ~2 full banners with slight overflow onto a 3rd page
        # (~190 chars); the banner rotation (3s/page) keeps longer messages readable.
        msg_lines = msg_lines[:9]   # 3 banners × 3 lines — soft cap, overflow trimmed

        banners = []
        for i in range(0, len(msg_lines), 3):
            chunk = msg_lines[i:i+3]
            # Pad to 3 lines
            while len(chunk) < 3:
                chunk.append("")
            banners.append(chunk)

        # Ensure at least one banner (even for empty messages)
        if not banners:
            banners = [["", "", ""]]

        self._notify_banners = banners
        self._notify_banner_index = 0
        self._notify_banner_timer = 0
        self._notify_banner_interval = 45  # ~1.5s at 30fps (Snar preference)

    def set_notification(self, message, priority='normal', notification_id=None, callback_url=None, session_key=None, secret=None, duration=None):
        """Set state to notifying with message and priority.
        If a notification is already active, queue this one in the stack.
        The stack is priority-sorted (high > normal > low, LIFO within same priority).
        If an approval is pending, just queue — don't interrupt."""
        # Add to stack with a monotonically increasing sequence number
        self._notify_seq += 1
        item = {
            "message": message, "priority": priority, "_seq": self._notify_seq,
            "notification_id": notification_id, "callback_url": callback_url,
            "session_key": session_key, "secret": secret,
            "duration": duration if duration is not None else (28800 if priority == 'low' else 0),
            "sent_time": time.time()  # epoch when notification arrived at snarling
        }
        print(f"[snarling] set_notification: priority={priority}, duration_in={duration}, item_duration={item['duration']}")
        self._notify_stack.append(item)
        # Stable sort: primary key = priority rank (high=0, normal=1, low=2),
        # secondary key = -_seq so newer items sort first within same priority
        self._notify_stack.sort(key=self._notify_sort_key)

        # Don't interrupt an active approval — notifications will show after it's resolved
        if self.state == STATE_AWAITING_APPROVAL:
            print(f"[snarling] Notification queued (approval pending): priority={priority}, stack_size={len(self._notify_stack)}")
            return

        # If already displaying a notification, check for priority bump
        if self._notify_active and self.state == STATE_NOTIFYING:
            priority_rank = {'high': 0, 'normal': 1, 'low': 2}
            current_rank = priority_rank.get(self._notify_priority, 1)
            new_rank = priority_rank.get(priority, 1)

            if not self._notify_text_revealed and new_rank < current_rank:
                # Bump current notification back to stack
                self._notify_seq += 1
                bumped = {
                    "message": self._notify_message, "priority": self._notify_priority, "_seq": self._notify_seq,
                    "notification_id": self._notify_id, "callback_url": self._notify_callback_url,
                    "session_key": self._notify_session_key, "secret": self._notify_secret,
                    "duration": self._notify_duration
                }
                self._notify_stack.append(bumped)
                self._notify_stack.sort(key=self._notify_sort_key)
                print(f"[snarling] Priority bump: '{priority}' replaces '{self._notify_priority}' on screen (text not revealed)")
                # _activate_next_notification preserves _notify_pre_state (only sets it if state != NOTIFYING)
                self._activate_next_notification()
                return
            else:
                # Just queue, don't interrupt
                print(f"[snarling] Notification queued: priority={priority}, stack_size={len(self._notify_stack)}, message='{message[:50]}'")
                return

        # No active notification — pop first from stack and display it
        self._activate_next_notification()

    def _activate_next_notification(self):
        """Pop the first item from _notify_stack and make it the currently-displaying notification."""
        if not self._notify_stack:
            return
        item = self._notify_stack.pop(0)  # remove from pending queue
        message = item['message']
        priority = item['priority']

        # Save previous state so we can return to it after all notifications
        if self.state != STATE_NOTIFYING:
            self._notify_pre_state = self.state

        self._notify_active = True
        self._notify_priority = priority
        self._notify_message = message
        self._notify_start_time = time.time()
        self._notify_text_revealed = False
        self._notify_reveal_time = 0
        # Store feedback metadata from stack item
        self._notify_id = item.get('notification_id')
        self._notify_callback_url = item.get('callback_url')
        self._notify_session_key = item.get('session_key')
        self._notify_secret = item.get('secret')
        self._notify_duration = item.get('duration', 28800) or 0  # 0 = no timeout (stays until dismissed)
        self._notify_sent_time = item.get('sent_time', 0)  # when notification arrived at snarling

        # Prepare banners
        self._prepare_notify_banners(message, priority)

        # Speak the activating notification (engine-agnostic TTS, if configured)
        self.tts_worker.enqueue(message)

        # Set state to notifying
        self.state = STATE_NOTIFYING
        # Reset face animation
        self.face_index = 0
        self.face_timer = 0
        notify_faces = FaceExpressions.get_notify_faces(priority)
        self.current_face = notify_faces[0] if notify_faces else "(•_•)"
        # LED on until dismissed
        self.led_timer = 216000  # effectively indefinite
        total = 1 + len(self._notify_stack)
        print(f"[snarling] Notification set: priority={priority}, message='{message[:50]}' ({1}/{total} in stack), notify_id={self._notify_id}")

    def _dismiss_notification(self):
        """Dismiss the current notification. If stack has items, show next; otherwise restore state."""
        if not self._notify_active:
            return

        # If there are pending notifications in the stack, show the next one
        if self._notify_stack:
            item = self._notify_stack.pop(0)
            message = item['message']
            priority = item['priority']
            # Update current notification attributes
            self._notify_priority = priority
            self._notify_message = message
            self._notify_start_time = time.time()
            self._notify_text_revealed = False
            self._notify_reveal_time = 0
            # Store feedback metadata from stack item
            self._notify_id = item.get('notification_id')
            self._notify_callback_url = item.get('callback_url')
            self._notify_session_key = item.get('session_key')
            self._notify_secret = item.get('secret')
            self._notify_duration = item.get('duration', 28800) or 0  # 0 = no timeout
            self._notify_sent_time = item.get('sent_time', 0)  # when notification arrived at snarling
            # Prepare banners for the new notification
            self._prepare_notify_banners(message, priority)
            # Speak the newly-activating notification
            self.tts_worker.enqueue(message)
            # Reset face animation for new priority
            self.face_index = 0
            self.face_timer = 0
            notify_faces = FaceExpressions.get_notify_faces(priority)
            self.current_face = notify_faces[0] if notify_faces else "(•_•)"
            total = 1 + len(self._notify_stack)
            print(f"[snarling] Next notification from stack: priority={priority}, message='{message[:50]}' ({1}/{total} in stack)")
            return

        # Stack is empty — clear all notification state and restore pre-state
        prev_state = self._notify_pre_state
        self._notify_active = False
        self._notify_priority = 'normal'
        self._notify_message = ''
        self._notify_text_revealed = False
        self._notify_reveal_time = 0
        self._notify_start_time = 0
        self._notify_pre_state = STATE_SLEEPING
        # If an approval's 2-hour status_timer leaked into this notification's
        # lifetime, kill it here too — otherwise the banner layout stays
        # active (ghost line + shifted face) after the notification leaves.
        self.status_timer = 0
        # Clean up notification feedback metadata
        self._notify_id = None
        self._notify_callback_url = None
        self._notify_session_key = None
        self._notify_secret = None
        self._notify_duration = 0
        # Clean up banner attributes
        self._notify_banners = []
        self._notify_banner_index = 0
        self._notify_banner_timer = 0
        self.state = prev_state
        # Update face immediately to match restored state
        faces = FaceExpressions.get_faces_for_state(prev_state)
        if faces:
            self.face_index = 0
            self.current_face = faces[0]
            self.face_timer = 0
        # LED off when sleeping, else brief on
        if prev_state == STATE_SLEEPING:
            self.led_timer = 0
        else:
            self.led_timer = 5
        print(f"[snarling] Notification dismissed, returning to {prev_state}")

    def set_awaiting_approval(self, request_id, message, flow_id=None, callback_secret=None, session_key=None):
        """Queue an approval request. If one is already active, queue behind it."""
        entry = {
            'request_id': request_id,
            'message': message,
            'flow_id': flow_id,
            'callback_secret': callback_secret,
            'session_key': session_key,
        }

        if self.state == STATE_AWAITING_APPROVAL:
            # An approval is already on screen — queue this one
            self._approval_queue.append(entry)
            print(f"[snarling] Approval queued behind current (queue size: {len(self._approval_queue)}): {request_id}")
            return

        # No active approval — show this one immediately
        self._activate_approval(entry)

    def _activate_approval(self, entry):
        """Display an approval from a queue entry."""
        request_id = entry['request_id']
        message = entry['message']
        flow_id = entry.get('flow_id')
        callback_secret = entry.get('callback_secret')
        session_key = entry.get('session_key')

        self.state = STATE_AWAITING_APPROVAL
        self._pending_approval_id = request_id
        self._pending_flow_id = flow_id
        self._pending_approval_secret = callback_secret
        self._pending_session_key = session_key

        # The message arrives as "action: description" from the approval server
        # Split on first ": " to separate action from description
        if ": " in message and not message.startswith(" "):
            parts = message.split(": ", 1)
            action_text = parts[0]
            desc_text = parts[1]
            print(f"[snarling] Split message - action: '{action_text}', desc: '{desc_text}'")
        else:
            action_text = "Approve?"
            desc_text = message
            print(f"[snarling] No ': ' found, full message as desc: '{message}'")

        # Strip emoji characters that DejaVu can't render
        action_text = self._strip_emoji(action_text)
        desc_text = self._strip_emoji(desc_text)

        # Calculate usable width based on display dimensions and frame insets
        inner_inset = BORDER_MARGIN + INNER_FRAME_INSET + 1
        text_left = inner_inset + 10
        text_right_calc = WIDTH - inner_inset - 30
        usable_width = text_right_calc - text_left

        def word_wrap(text, font, max_width):
            """Word-wrap text to fit within max_width pixels using the given font."""
            words = text.split()
            lines = []
            current = ""
            for word in words:
                test = f"{current} {word}".strip() if current else word
                bbox = font.getbbox(test)
                text_width = bbox[2] - bbox[0]
                if text_width <= max_width:
                    current = test
                else:
                    if current:
                        lines.append(current)
                    # If single word is too wide, truncate with ellipsis
                    word_bbox = font.getbbox(word)
                    word_width = word_bbox[2] - word_bbox[0]
                    if word_width > max_width:
                        current = word[:len(word)//2] + ".."
                    else:
                        current = word
            if current:
                lines.append(current)
            return lines

        # Load fonts for pixel-accurate word wrapping
        try:
            wrap_header_font = ImageFont.truetype(
                "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf", 24
            )
            wrap_msg_font = ImageFont.truetype(
                "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf", 19
            )
        except OSError:
            wrap_header_font = ImageFont.load_default()
            wrap_msg_font = wrap_header_font

        # Banner 1: Approve header + action name
        # Banner 2: message word-wrapped across two lines
        header = "Approve? A=Yes B=No"
        action_lines = word_wrap(action_text, wrap_header_font, max_width=300)
        while len(action_lines) < 1:
            action_lines.append("")
        banner1 = [header, action_lines[0]]

        # Banner 2: first 3 lines of description word-wrapped
        desc_lines = word_wrap(desc_text, wrap_msg_font, max_width=usable_width)
        banner2_lines = desc_lines[:3]
        if len(desc_lines) > 3:
            banner2_lines = desc_lines[:3]
            banner2_lines[2] = banner2_lines[2][:30] + "..."
        while len(banner2_lines) < 3:
            banner2_lines.append("")
        banner2 = banner2_lines

        # Banner 3: continuation — lines 4+ of description
        remaining_lines = desc_lines[3:] if len(desc_lines) > 3 else []
        if remaining_lines:
            banner3_lines = remaining_lines[:3]
            if len(remaining_lines) > 3:
                banner3_lines = remaining_lines[:3]
                banner3_lines[2] = banner3_lines[2][:30] + "..."
            while len(banner3_lines) < 3:
                banner3_lines.append("")
            banner3 = banner3_lines
        else:
            banner3 = None

        print(f"[snarling] Banner1: {banner1}")
        print(f"[snarling] Banner2: {banner2}")
        if banner3:
            print(f"[snarling] Banner3: {banner3}")

        self._approval_banners = [b for b in [banner1, banner2, banner3] if b is not None]
        self._approval_banner_index = 0
        self._approval_banner_timer = 0
        self._approval_banner_interval = 45  # frames per banner (~1.5s at 30fps)
        self.status_timer = 216000  # 2 hours at 30fps
        self.led_timer = 216000  # Keep LED on for 2 hours
        print(f"[snarling] Awaiting approval for: {request_id}")

    def check_buttons(self):
        """Check for button presses"""
        buttons = {
            'A': self.display.BUTTON_A,
            'B': self.display.BUTTON_B,
            'X': self.display.BUTTON_X,
            'Y': self.display.BUTTON_Y
        }

        for name, button in buttons.items():
            pressed = self.display.read_button(button)

            if pressed and not self.button_pressed[name]:
                print(f"[snarling] Button {name} PRESSED (state={self.state})")
                try: append_log(f"Button {name} PRESSED (state={self.state})")
                except: pass
                # Button just pressed - check approval state first
                if self.state == STATE_AWAITING_APPROVAL:
                    if name == 'Y':
                        self.toggle_thermal_view()
                    elif name == 'A':
                        self.approve_request()
                    elif name == 'B':
                        self.reject_request()
                    elif name == 'X':
                        self.status_message = "💤 Let me sleep first"
                        self.status_timer = 120
                        print(f"[snarling] X press blocked — awaiting approval")
                elif self.state == STATE_NOTIFYING and self._notify_active:
                    # Notification interaction: first press reveals, second press dismisses with sentiment
                    # A or B press when not revealed → reveal the notification text
                    # A press after reveal → accept (neutral dismiss)
                    # B press after reveal → reject (negative dismiss)
                    # Y always toggles thermal view regardless of notification state
                    if name == 'Y':
                        self.toggle_thermal_view()
                    elif name in ('A', 'B') and not self._notify_text_revealed:
                        # First press: reveal notification text (either button works)
                        self._notify_text_revealed = True
                        self._notify_reveal_time = time.time() - self._notify_start_time
                        print(f"[snarling] Notification revealed ({name} press): {self._notify_message[:50]} (took {self._notify_reveal_time:.1f}s)")
                    elif name == 'A' and self._notify_text_revealed:
                        # Second A press: accept (neutral dismiss)
                        queue_time = self._notify_start_time - self._notify_sent_time if self._notify_sent_time > 0 else 0
                        self.forward_notification_feedback(action='accepted', time_to_reveal_sec=self._notify_reveal_time, time_in_queue_sec=queue_time)
                        self._dismiss_notification()
                    elif name == 'B' and self._notify_text_revealed:
                        # Second B press: reject (negative dismiss)
                        queue_time = self._notify_start_time - self._notify_sent_time if self._notify_sent_time > 0 else 0
                        self.forward_notification_feedback(action='rejected', time_to_reveal_sec=self._notify_reveal_time, time_in_queue_sec=queue_time)
                        self._dismiss_notification()
                    elif name == 'X':
                        self.status_message = "💤 Let me sleep first"
                        self.status_timer = 120
                        print(f"[snarling] X press blocked — notification active")
                else:
                    # Normal button handling
                    if name == 'X':
                        # Allow voice input in any normal state (processing, communicating, sleeping)
                        # Wake bug means voice only works when agent is already active
                        if self.state in (STATE_AWAITING_APPROVAL, STATE_NOTIFYING, STATE_LISTENING):
                            self.status_message = "💤 Let me sleep first"
                            self.status_timer = 120  # Show for ~4 seconds
                            print(f"[snarling] X press blocked — state is {self.state}")
                        elif not self._mic_available:
                            self.status_message = "No mic found"
                            self.status_timer = 120  # Show for ~4 seconds
                            print(f"[snarling] X press blocked — no mic available")
                        else:
                            self.trigger_voice_input()
                    elif name == 'Y':
                        self.toggle_thermal_view()
                    elif name == 'B':
                        pass  # B handled by approval/notification above

            self.button_pressed[name] = pressed

    def update(self, dt):
        """Update creature state"""
        # Update breathing phase (2 second cycle)
        self.breath_phase = (self.breath_phase + dt * 3) % (2 * math.pi)

        # Update LED timer
        if self.led_timer > 0:
            self.led_timer = max(0, self.led_timer - dt)

        # Update face animation
        self.update_face(dt)

        # Thermal sensor health check (every ~5 seconds / ~150 frames)
        if self._thermal_available:
            self._thermal_health_counter += 1
            if self._thermal_health_counter >= 150:
                self._thermal_health_counter = 0
                if self.thermal is not None and not self.thermal.is_running:
                    print("[snarling] Thermal sensor thread died — marking as unavailable")
                    self._thermal_available = False
                    with self._environmental_lock:
                        self._environmental_state["present"] = False
                        self._environmental_state["proximity"] = 0.0
                        self._environmental_state["proximity_zone"] = "absent"
                        self._environmental_state["display_zone"] = "absent"
                        self._environmental_state["display_proximity"] = 0.0
                    self._brightness_target = self._absent_brightness_floor()

        # State is now set via direct /state API from the plugin (no polling)

        # Update LED
        self.update_led()

        # Check notification timeout (only low-priority notifications auto-dismiss)
        # High and normal priority stay until the user interacts
        # duration=0 means "use priority-based default" (low=28800s, others=no timeout)
        effective_duration = self._notify_duration if self._notify_duration > 0 else (28800 if self._notify_priority == 'low' else 0)
        if self._notify_active and self.state == STATE_NOTIFYING and self._notify_start_time > 0:
            if self._notify_priority == 'low' and effective_duration > 0:
                elapsed_notify = time.time() - self._notify_start_time
                if elapsed_notify >= effective_duration:
                    print(f"[snarling] Low-priority notification timed out after {effective_duration}s")
                    queue_time = self._notify_start_time - self._notify_sent_time if self._notify_sent_time > 0 else 0
                    self.forward_notification_feedback(action='timed_out', time_to_reveal_sec=0, time_in_queue_sec=queue_time)
                    self._dismiss_notification()

        # Decrement status timer every frame (even when screen is asleep)
        if self.status_timer > 0:
            self.status_timer -= 1
            # Check for approval timeout
            if self.status_timer == 0 and self.state == STATE_AWAITING_APPROVAL:
                print("[snarling] Approval request timed out")
                self.status_message = "⌛ TIMEOUT"
                self.status_timer = 60  # Show timeout message for 2 seconds
                # Forward timeout as rejection
                self.forward_approval_response(approved=False)
                # Activate next queued approval or return to normal
                self._advance_after_approval()

        # Auto-recover from error state when status timer expires
        # (processing and listening are managed by the plugin — agent_end sends sleeping)
        if self.status_timer == 0 and self.state == STATE_ERROR:
            self.state = STATE_SLEEPING
            self.led_timer = 0

    def draw_frame(self):
        """Render the frame using the new design system"""
        # Check if screen is asleep (but allow status messages to show)
        if self.screen_asleep:
            # Render black screen when asleep
            self.draw.rectangle((0, 0, WIDTH, HEIGHT), fill=(0, 0, 0))
            
            # Only show status messages even in sleep mode
            if self.status_timer > 0:
                inset = BORDER_MARGIN + INNER_FRAME_INSET + 1
                banner_top = HEIGHT - inset - BANNER_HEIGHT + 4
                banner_bottom = HEIGHT - inset - 4
                text_left = inset + 10
                text_right = WIDTH - inset - 30
                max_text_width = text_right - text_left
                # Show in the banner area — same bottom-corner curvature as
                # the awake banner panel so both views match
                self.draw.rounded_rectangle(
                    (inset, banner_top - 4, WIDTH - inset, HEIGHT - inset),
                    radius=BORDER_RADIUS - 2,
                    corners=(False, False, True, True),
                    fill=COLOR_BANNER_BG
                )
                try:
                    status_font = ImageFont.truetype(
                        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 24
                    )
                except OSError:
                    status_font = ImageFont.load_default()
                words = self.status_message.split(' ')
                lines = []
                current_line = ''
                for word in words:
                    test_line = f'{current_line} {word}'.strip() if current_line else word
                    bbox = status_font.getbbox(test_line)
                    if bbox[2] - bbox[0] > max_text_width and current_line:
                        lines.append(current_line)
                        current_line = word
                    else:
                        current_line = test_line
                if current_line:
                    lines.append(current_line)
                y = banner_top
                for line in lines:
                    if y + 24 > banner_bottom:
                        break
                    self.draw.text((text_left, y), line, fill=COLOR_BANNER_INK, font=status_font)
                    y += 24
            return
        
        # Thermal camera view mode
        if self._thermal_view:
            self._draw_thermal_view()
            return

        # Normal rendering when awake — new design system
        # 1. Background (skin-aware)
        self.draw_background()

        # Composite skin border above background, below face/UI
        with self._skin_lock:
            border = self._skin_border
        if border is not None:
            # Mood glow (SKIN_BORDER_GLOW): tint feathered masks derived from
            # the border's own silhouette with the current state color.
            # Sleep never glows; masks live only on border-active skins.
            glow_color = None
            if self.state != STATE_SLEEPING:
                glow_color = self.get_color()
            elif self._thermal_available:
                # Presence wake: the sleeping face itself renders blue while a
                # person is near (proximity faces cycle) — mirror that on the
                # frame. Keyed to the same fast-debounced 2-frame display_zone
                # the face uses, so glow and face twitch in lockstep.
                # Same sleep-glow ban as at rest applies only when actually
                # SLEEPING alone; presence wake is an awake gesture.
                with self._environmental_lock:
                    zone = self._environmental_state.get("display_zone",
                                                          self._environmental_state.get("proximity_zone", "absent"))
                if zone == "present":
                    # 25% dimmer than other-state glows (owner dial, 2026-12-21)
                    glow_color = tuple(int(c * 0.75) for c in COLOR_SLEEP)
            if glow_color is not None and SKIN_BORDER_GLOW != "off":
                with self._skin_lock:
                    outer_m = self._skin_glow_outer
                    inner_m = self._skin_glow_inner
                if outer_m is not None and inner_m is not None:
                    if SKIN_BORDER_GLOW == "accent":
                        # Accent mode: constant warm-neutral wake halo.
                        tint = (255, 190, 130)
                        pulse = 0.0
                    else:  # tint: state color with a gentle breathing pulse
                        tint = glow_color
                        pulse = 1.0 + 0.12 * math.sin(self.face_timer * 2.4)
                    self.img.paste(Image.new("RGB", outer_m.size, tint), (0, 0),
                                   outer_m.point(lambda v, k=pulse: int(v * k)))
                    self.img.paste(Image.new("RGB", inner_m.size, tint), (0, 0),
                                   inner_m.point(lambda v, k=pulse: min(255, int(v * k))))
            self.img.paste(border, (0, 0), border)
        # 2. Outer border (mood ring — no-op when skin owns the frame)
        self.draw_outer_border()
        # 3. Inner frame (no-op when skin owns the frame)
        self.draw_inner_frame()
        # 4. Button indicators
        self.draw_button_indicators()
        # 5. Status boxes
        self.draw_status_boxes()
        # 6. Face (soft dimming behind it when a skin is active)
        self.draw_face()
        # 7. Separator + banner background (conditional)
        if self._is_banner_active():
            self.draw_separator()
            self.draw_banner_background()
        # 8. Banner text
        self.draw_status()

    def render(self):
        """Render to display (with rotation)"""
        rotated = self.img.rotate(180)
        self.display.buffer = rotated
        self.display.display()

    def cleanup(self):
        """Clean up and clear screen"""
        print("\nCleaning up...")

        # Stop thermal sensor
        if self.thermal is not None:
            try:
                self.thermal.stop()
                print("[snarling] Thermal sensor stopped")
            except Exception as e:
                print(f"[snarling] Error stopping thermal sensor: {e}")

        # Turn off LED
        self.display.set_led(0, 0, 0)

        # Clear screen
        self.draw.rectangle((0, 0, WIDTH, HEIGHT), fill=(0, 0, 0))
        self.render()

        # Give display time to update
        time.sleep(0.1)

        print("Goodbye!")

    def _wake_can_trigger(self):
        """Gate for the wake-word thread — mirrors the X-button rule:
        only fire when device idle and mic is usable."""
        return (
            self._mic_available
            and time.monotonic() >= self._wake_cooldown_until
            and self.state not in (STATE_AWAITING_APPROVAL, STATE_NOTIFYING,
                                   STATE_LISTENING, STATE_PROCESSING)
        )

    def _wake_triggered(self, score):
        """Called from the wake thread on a hit — same path as the X button."""
        print(f"[snarling] Wake word hit (score={score:.3f}) — recording")
        try:
            append_log(f"wake hit score={score:.3f}")
        except Exception:
            pass
        self.status_message = "🎙 Listening..."
        self.status_timer = 900
        self.led_timer = 10
        self._pending_voice_source = "wake"
        self.trigger_voice_input()

    def run(self):
        """Main loop"""
        print("🐛 snarling Creature Started!")
        print("Controls:")
        print("  A: Show status summary")
        print("  B: Trigger heartbeat check")
        print("  X: Toggle sleep mode")
        print("  Y: Toggle thermal camera view")
        print("  Ctrl+C: Exit")
        print()

        # Start wake-word detection (opt-in, no-op unless WAKE_WORD_ENABLED)
        try:
            import wake_snarling
            if wake_snarling.start(self._wake_can_trigger, self._wake_triggered) is not None:
                self.status_message = "👂 Wake word armed"
                self.status_timer = 180
                try:
                    append_log("wake word armed")
                except Exception:
                    pass
        except Exception as e:
            print(f"[snarling] Wake word init failed: {e}")

        # Start thermal sensor (after display is initialized)
        if self._thermal_available and self.thermal is not None:
            try:
                self.thermal.start()
                if self.thermal.is_running:
                    print("[snarling] Thermal sensor started")
                else:
                    print("[snarling] Thermal sensor failed to start — sensor unavailable")
                    self._thermal_available = False
            except Exception as e:
                print(f"[snarling] Thermal sensor start failed: {e}")
                self._thermal_available = False

        target_fps = 10
        frame_time = 1.0 / target_fps

        try:
            while self.running:
                frame_start = time.time()

                # Check inputs
                self.check_buttons()

                # Update state
                self.update(frame_time)

                # Draw frame
                self.draw_frame()
                self.render()

                # Frame timing
                elapsed = time.time() - frame_start
                sleep_time = frame_time - elapsed
                if sleep_time > 0:
                    time.sleep(sleep_time)

        except KeyboardInterrupt:
            pass
        finally:
            self.cleanup()


# Flask server for receiving approval alerts (runs in background thread)
try:
    from flask import Flask, request, jsonify
    FLASK_AVAILABLE = True
except ImportError:
    FLASK_AVAILABLE = False
    print("Warning: Flask not available, approval server integration disabled")

approval_app = Flask(__name__) if FLASK_AVAILABLE else None
creature_instance = None  # Will hold reference to snarlingCreature instance

if FLASK_AVAILABLE and approval_app:
    @approval_app.route('/approval/alert', methods=['POST'])
    def approval_alert():
        """Receive approval alert or notification from approval server"""
        global creature_instance
        data = request.json
        
        if not data:
            return jsonify({"error": "No JSON data"}), 400
        
        # Check if this is a notification (vs an approval request)
        if data.get('type') == 'notification':
            message = data.get('message', '')
            priority = data.get('priority', 'normal')
            # Validate secret (same auth as approvals)
            secret = data.get('secret')
            if not secret:
                return jsonify({"error": "Missing secret"}), 401
            # Extract new feedback fields
            notification_id = data.get('notification_id')
            callback_url = data.get('callback_url')
            session_key = data.get('sessionKey')
            duration = data.get('duration', 28800)
            if creature_instance:
                creature_instance.set_notification(message, priority=priority, notification_id=notification_id, callback_url=callback_url, session_key=session_key, secret=secret, duration=duration)
                print(f"[snarling] Received notification: priority={priority}, notify_id={notification_id}")
                return jsonify({"status": "notification_displayed"})
            else:
                return jsonify({"error": "snarling not initialized"}), 503
        
        # Native plugin-approval resolution push (bridge v1.8.0):
        # the Gateway resolved the approval — clear the card, never display it.
        if data.get('type') == 'approval_resolved':
            resolved_id = data.get('request_id')
            decision = data.get('decision') or ('approved' if data.get('approved') else 'unknown')
            if resolved_id and getattr(creature_instance, '_pending_approval_id', None) == resolved_id \
                    and creature_instance.state == STATE_AWAITING_APPROVAL:
                print(f"[snarling] Approval resolved remotely: {resolved_id} ({decision}) — clearing card")
                creature_instance._advance_after_approval()
                return jsonify({"status": "approval_cleared"})
            if resolved_id:
                before = len(creature_instance._approval_queue)
                # Mutate in place: Flask runs threaded, and a full-list
                # reassignment here could clobber an append from a concurrent
                # set_awaiting_approval between the length check and write.
                removed = 0
                remaining = []
                for entry in creature_instance._approval_queue:
                    if entry.get('request_id') == resolved_id:
                        removed += 1
                    else:
                        remaining.append(entry)
                if removed:
                    creature_instance._approval_queue[:] = remaining
                    print(f"[snarling] Removed {removed} resolved approval(s) from queue: {resolved_id} ({decision})")
                    return jsonify({"status": "approval_cleared_from_queue"})
            # Id-less resolution (binding gap): safe to clear only when exactly
            # one card is pending — no queue, no ambiguity.
            if not resolved_id and creature_instance.state == STATE_AWAITING_APPROVAL \
                    and len(creature_instance._approval_queue) == 0:
                print(f"[snarling] Id-less approval resolution ({decision}) — clearing solitary card")
                creature_instance._advance_after_approval()
                return jsonify({"status": "approval_cleared_idless"})
            # Unknown/stale id — nothing on screen to clear; acknowledge only.
            print(f"[snarling] Resolution for unknown/stale approval id: {resolved_id} ({decision})")
            return jsonify({"status": "approval_unknown_id"})

        # Original approval flow
        request_id = data.get('request_id')
        message = data.get('message', 'Approval required')
        flow_id = data.get('flow_id')  # OpenClaw TaskFlow ID
        callback_secret = data.get('secret')  # Secret for webhook callback auth
        session_key = data.get('sessionKey')  # Session key for callback routing
        
        if creature_instance:
            was_queued = creature_instance.state == STATE_AWAITING_APPROVAL
            creature_instance.set_awaiting_approval(request_id, message, flow_id, callback_secret=callback_secret, session_key=session_key)
            print(f"[snarling] Received approval alert: {request_id} (sessionKey={session_key})")
            if was_queued:
                return jsonify({"status": "approval_queued", "queue_size": len(creature_instance._approval_queue)})
            else:
                return jsonify({"status": "alert_displayed"})
        else:
            return jsonify({"error": "snarling not initialized"}), 503
    
    @approval_app.route('/debug/notifications', methods=['GET'])
    def debug_notifications():
        """Debug endpoint to check current notification state"""
        global creature_instance
        if not creature_instance:
            return jsonify({"error": "snarling not initialized"}), 503

        approval_info = None
        if creature_instance.state == STATE_AWAITING_APPROVAL:
            approval_info = {
                "request_id": creature_instance._pending_approval_id,
                "session_key": creature_instance._pending_session_key,
                "queue_size": len(creature_instance._approval_queue),
                "queue": [
                    {"request_id": item.get('request_id'), "session_key": item.get('session_key')}
                    for item in creature_instance._approval_queue
                ]
            }

        return jsonify({
            "active": creature_instance._notify_active,
            "state": creature_instance.state,
            "current_priority": creature_instance._notify_priority,
            "current_message": creature_instance._notify_message[:80] if creature_instance._notify_message else "",
            "text_revealed": creature_instance._notify_text_revealed,
            "reveal_time": creature_instance._notify_reveal_time,
            "notification_id": creature_instance._notify_id,
            "callback_url": creature_instance._notify_callback_url,
            "duration": creature_instance._notify_duration,
            "start_time": creature_instance._notify_start_time,
            "sent_time": creature_instance._notify_sent_time,
            "stack_size": len(creature_instance._notify_stack),
            "stack": [
                {"priority": item["priority"], "message": item["message"][:50], "seq": item.get("_seq", 0),
                 "notification_id": item.get("notification_id"), "callback_url": item.get("callback_url")}
                for item in creature_instance._notify_stack
            ],
            "approval": approval_info
        })

    @approval_app.route('/health', methods=['GET'])
    def approval_health():
        """Health check for approval server"""
        return jsonify({"status": "healthy"})

    @approval_app.route('/counts', methods=['GET'])
    def get_counts():
        """Get approval resolution counts"""
        if creature_instance:
            return jsonify({"resolved": creature_instance.approval_counts})
        else:
            return jsonify({"error": "snarling not initialized"}), 503

    @approval_app.route('/state', methods=['POST'])
    def set_state():
        """Set creature state directly (called by OpenClaw plugin)"""
        global creature_instance
        data = request.json

        if not data:
            return jsonify({"error": "No JSON data"}), 400

        state = data.get('state', '').lower()
        valid_states = [STATE_SLEEPING, STATE_PROCESSING, STATE_COMMUNICATING, STATE_ERROR, STATE_LISTENING]

        if state not in valid_states:
            return jsonify({"error": f"Invalid state. Must be one of: {valid_states}"}), 400

        if creature_instance:
            # Mark time so the render loop knows a direct state was set recently
            creature_instance.direct_state_time = time.time()
            # Don't override awaiting_approval state unless explicitly setting it
            if creature_instance.state == STATE_AWAITING_APPROVAL and state != STATE_AWAITING_APPROVAL:
                return jsonify({"status": "ignored", "reason": "awaiting_approval"})
            # During notification, store incoming state as the pre-state so it applies after dismiss
            if creature_instance.state == STATE_NOTIFYING and creature_instance._notify_active and state != STATE_NOTIFYING:
                creature_instance._notify_pre_state = state
                print(f"[snarling] State update queued for after notification: {state}")
                return jsonify({"status": "queued", "reason": "notifying", "pending_state": state})

            if state != creature_instance.state:
                old_state = creature_instance.state
                creature_instance.state = state
                # Update face immediately on state change
                faces = FaceExpressions.get_faces_for_state(state, getattr(creature_instance, '_notify_priority', None))
                if faces:
                    creature_instance.face_index = 0
                    creature_instance.current_face = faces[0]
                    creature_instance.face_timer = 0
                # LED on for 10 seconds on state change, off when sleeping
                if state == STATE_SLEEPING:
                    creature_instance.led_timer = 0
                else:
                    creature_instance.led_timer = 10
                print(f"[snarling] State set via API: {old_state} -> {state}")

            return jsonify({"status": "ok", "state": state})
        else:
            return jsonify({"error": "snarling not initialized"}), 503

    @approval_app.route('/skin/reload', methods=['POST'])
    def reload_skin_endpoint():
        """Reload the skin pair at runtime (skin tool calls this after
        atomically publishing a new pair). Never restarts snarling."""
        global creature_instance
        if not creature_instance:
            return jsonify({"error": "snarling not initialized"}), 503
        result = creature_instance.reload_skin()
        return jsonify(result)

    @approval_app.route('/skin/status', methods=['GET'])
    def skin_status_endpoint():
        global creature_instance
        if not creature_instance:
            return jsonify({"error": "snarling not initialized"}), 503
        return jsonify(creature_instance.skin_status())

    @approval_app.route('/presence', methods=['GET'])
    def get_presence():
        """Get current presence/proximity state from thermal sensor"""
        if not creature_instance:
            return jsonify({"error": "snarling not initialized"}), 503

        with creature_instance._environmental_lock:
            env = dict(creature_instance._environmental_state)

        # Supplement with live thermal sensor values (updated every frame)
        ambient = env.get("ambient_temp")
        if creature_instance.thermal and creature_instance._thermal_available:
            sensor_info = creature_instance.thermal.get_presence_info()
            ambient = sensor_info.get("ambient_temp", ambient)

        return jsonify({
            "present": env["present"],
            "proximity": round(env["proximity"], 3),
            "proximity_zone": env["proximity_zone"],
            "display_zone": env.get("display_zone", env["proximity_zone"]),
            "display_proximity": round(env.get("display_proximity", env["proximity"]), 3),
            "source": env["source"],
            "last_change": env["last_change"],
            "ambient_temp": round(ambient, 1) if ambient is not None else None,
            "thermal_available": creature_instance._thermal_available,
        })

    @approval_app.route('/environment', methods=['POST'])
    def update_environment():
        """Update environmental state from external sources.
        Accepts: {present: bool, proximity: float (0-1), proximity_zone: str, ambient_temp: float}
        Thermal sensor data takes precedence — external data is ignored when thermal is active."""
        global creature_instance
        if not creature_instance:
            return jsonify({"error": "snarling not initialized"}), 503

        # Thermal sensor takes precedence — reject external data when thermal is active
        if creature_instance._thermal_available:
            return jsonify({
                "status": "ignored",
                "reason": "thermal_sensor_active",
                "message": "Thermal sensor data takes precedence. External data ignored."
            })

        data = request.json
        if not data:
            return jsonify({"error": "No JSON data"}), 400

        now = time.time()

        # Track presence transitions for leaving-face detection
        new_present = data.get('present', None)
        if new_present is not None:
            old_present = creature_instance._prev_env_present
            if not new_present and old_present:
                creature_instance._leaving_face_active = True
                creature_instance._leaving_face_timer = 0.5
            creature_instance._prev_env_present = new_present

        with creature_instance._environmental_lock:
            if new_present is not None:
                creature_instance._environmental_state["present"] = new_present
            if 'proximity' in data:
                creature_instance._environmental_state["proximity"] = max(0.0, min(1.0, float(data['proximity'])))
            if 'proximity_zone' in data:
                creature_instance._environmental_state["proximity_zone"] = data['proximity_zone']
            if 'ambient_temp' in data:
                creature_instance._environmental_state["ambient_temp"] = float(data['ambient_temp'])
            creature_instance._environmental_state["source"] = data.get('source', creature_instance._environmental_state.get('source', 'external'))
            creature_instance._environmental_state["last_change"] = now

        # Trigger face/brightness transitions based on external presence data
        env_present = creature_instance._environmental_state["present"]
        env_proximity = creature_instance._environmental_state["proximity"]
        env_zone = creature_instance._environmental_state["proximity_zone"]

        if env_present and env_zone == "present":
            creature_instance._brightness_target = 1.0
            creature_instance._proximity_face_pending = "(◠‿◠)"
            creature_instance._proximity_face_time = now + 0.20
            creature_instance._brightness_ramp_start = now
            creature_instance._brightness_ramp_duration = 0.7
        elif env_present:
            creature_instance._brightness_target = 0.3 + env_proximity * 0.7
            creature_instance._proximity_face_pending = "(⊙◡⊙)"
            creature_instance._proximity_face_time = now + 0.15
            creature_instance._brightness_ramp_start = now
            creature_instance._brightness_ramp_duration = 0.7
        else:
            creature_instance._brightness_target = creature_instance._absent_brightness_floor()
            creature_instance._proximity_face_pending = "(≖◡◡≖)"
            creature_instance._proximity_face_time = now
            creature_instance._brightness_ramp_start = now
            creature_instance._brightness_ramp_duration = 0.9

        print(f"[snarling] Environment update: present={creature_instance._environmental_state['present']}, "
              f"proximity={creature_instance._environmental_state['proximity']:.2f}, "
              f"zone={creature_instance._environmental_state['proximity_zone']}")

        return jsonify({"status": "ok", "environment": creature_instance._environmental_state})
    
    def run_approval_server():
        """Run Flask server in background thread"""
        if approval_app:
            print("[snarling] Starting approval alert server on port 5000")
            host = os.environ.get("SNARLING_BIND", "127.0.0.1")
            approval_app.run(host=host, port=5000, debug=False, threaded=True)


if __name__ == "__main__":
    creature = snarlingCreature()
    
    # Start approval server in background thread if Flask is available
    if FLASK_AVAILABLE:
        import threading
        creature_instance = creature
        approval_thread = threading.Thread(target=run_approval_server, daemon=True)
        approval_thread.start()
    
    creature.run()
