"""Wake-word detection thread: "snarling" custom model (openWakeWord-style).

Fully self-contained: vendor-verified featurization copied from
~/wwdata/train_snarling.py (byte-equivalent to openwakeword AudioFeatures).
Runs on the USB mic in its own thread; on a hit, calls the trigger function
provided by snarling (which arms the VAD recorder). No audio leaves the device
here — recording/transcription remain owned by the existing voice path.

Config (env):
  WAKE_WORD_ENABLED   default false — feature is opt-in
  WAKE_WORD_THRESHOLD default 0.9
  WAKE_WORD_MODEL     default <snarling_dir>/models/snarling.onnx (+ .data)
  WAKE_WORD_REFRACTORY_SEC default 2.0
"""
import os
import time
import threading
import subprocess
import logging

import glob
import wave
import numpy as np

log = logging.getLogger("snarling.wake")

SR = 16000
CHUNK_SAMPLES = 1280          # 80 ms per arecord chunk
CLIP_SAMPLES = 40000          # 2.5 s training clip (matches trainer)
N_FEATURE_FRAMES = 16         # embedding frames per model input
FRAMES_STEP = 8               # feature-window stride used at training
EMB_DIM = 96
EMBED_FRAMES_PER_SEC = (SR // 160 - 3 - 76) // FRAMES_STEP + 1  # ~96 frames/s

_HERE = os.path.dirname(os.path.abspath(__file__))

WAKE_WORD_ENABLED = os.environ.get("WAKE_WORD_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
WAKE_WORD_THRESHOLD = float(os.environ.get("WAKE_WORD_THRESHOLD", "0.9"))
WAKE_WORD_MODEL = os.environ.get("WAKE_WORD_MODEL", os.path.join(_HERE, "models", "snarling.onnx"))
WAKE_WORD_REFRACTORY_SEC = float(os.environ.get("WAKE_WORD_REFRACTORY_SEC", "2.0"))
DEVICE = os.environ.get("WAKE_WORD_DEVICE", "plughw:3,0")

import threading as _threading
# Shared button-release signal (2026-12-06 X-button fix): set by trigger_voice_input
# (button source) so the wake loop kills its arecord and frees card3 for the
# button capture. Wake loop clears it after the capture ends.
_mic_release_event = _threading.Event()


class WakeDetector:
    """Wake scorer using the OFFICIAL openWakeWord pipeline (stock v0.4.0
    Model: melspec -> embed -> wakeword head, fed at 80 ms cadence).
    Replaces the custom feature/embedding pairing whose calibration starved
    stock heads (~1e-5 scores). Owner directive 2026-12-05 14:38."""

    def __init__(self):
        from openwakeword.model import Model
        _res = os.path.join(os.path.dirname(os.path.dirname(WAKE_WORD_MODEL)), "resources", "models")
        if not os.path.isdir(_res):
            # fall back to the installed package's bundled models
            import openwakeword
            _res = os.path.join(os.path.dirname(openwakeword.__file__), "resources", "models")
        self.oww = Model(
            wakeword_model_paths=[WAKE_WORD_MODEL],
            melspec_onnx_model_path=os.path.join(_res, "melspectrogram.onnx"),
            embedding_onnx_model_path=os.path.join(_res, "embedding_model.onnx"),
        )
        self._model_name = list(self.oww.models.keys())[0]
        self._last_score = 0.0

    def score_latest(self, pcm_new):
        """Feed raw PCM to the official OWW pipeline; return current score for
        our model (or None while the internal buffer warms up)."""
        d = self.oww.predict(pcm_new)
        s = float(d.get(self._model_name, 0.0))
        self._last_score = s
        return s

    def reset(self):
        self.oww.reset()

def _reap(p):
    """Reap a killed arecord off-thread so wake response never blocks."""
    try:
        p.wait(timeout=3)
    except Exception:
        pass
    try:
        p.stdout.close()
    except Exception:
        pass


def _wake_thread(detector, can_trigger, trigger):
    proc = subprocess.Popen(
        ["arecord", "-D", DEVICE, "-r", str(SR), "-c", "1", "-f", "S16_LE",
         "-t", "raw", "-q"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    log.info("wake thread listening (model=%s, threshold=%.2f)", WAKE_WORD_MODEL, WAKE_WORD_THRESHOLD)
    last_hit = 0.0
    scored = 0
    fail_streak = 0  # consecutive short/empty mic-stream reads
    try:
        while True:
            if proc is None:
                # mic handed to the VAD recorder; idle until re-arm
                if _mic_release_event.is_set():
                    _mic_release_event.clear()  # event consumed; wait for capture end
                time.sleep(0.1)
                continue
            buf = proc.stdout.read(CHUNK_SAMPLES * 2)
            if not buf or len(buf) < CHUNK_SAMPLES * 2:
                # 2026-12-07 (owner go): a short/empty read means the mic
                # stream died — the respawned arecord lost the EBUSY race
                # with the button recorder, or the USB mic hiccuped.
                # Do NOT exit the thread: kill the corpse, back off, respawn,
                # keep listening. (Overnight 12-06 the wake thread took this
                # break and stayed dead silently until manual restart.)
                if proc is not None:
                    try: proc.kill()
                    except Exception: pass
                    threading.Thread(target=_reap, args=(proc,), daemon=True).start()
                fail_streak += 1
                delay = min(0.25 * (2 ** (fail_streak - 1)), 5.0)
                log.warning("wake mic stream died (#%d) — respawn in %.2fs",
                            fail_streak, delay)
                time.sleep(delay)
                proc = None
                while proc is None:
                    try:
                        proc = subprocess.Popen(
                            ["arecord", "-D", DEVICE, "-r", str(SR), "-c", "1",
                             "-f", "S16_LE", "-t", "raw", "-q"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                    except Exception as e:
                        log.warning("wake respawn failed (%s)", e)
                        time.sleep(min(0.25 * (2 ** (fail_streak - 1)), 5.0))
                continue
            fail_streak = 0
            # X-button mic arbitration (2026-12-06 21:46, owner go): the release
            # event must be checked BEFORE the can_trigger() split — in the
            # sleeping state can_trigger() is True, so the event check inside
            # that branch was never reached and the button capture got EBUSY.
            if _mic_release_event.is_set() and proc is not None:
                _mic_release_event.clear()
                mic_to_release = proc
                proc = None
                try:
                    mic_to_release.kill()
                except Exception:
                    pass
                threading.Thread(target=_reap, args=(mic_to_release,), daemon=True).start()
                log.info("wake release: mic handed to button capture")
                # wait for the button capture to finish (mic free again):
                # until snarling drops out of LISTENING/PROCESSING state.
                release_deadline = time.monotonic() + 45
                while time.monotonic() < release_deadline:
                    if can_trigger():
                        break
                    time.sleep(0.25)
                time.sleep(1.0)
                log.info("wake re-arm after button capture")
                # 2026-12-06 22:12 (owner go): the release branch MUST respawn
                # the arecord — without it the loop falls into the proc=None
                # idle branch forever (deaf to Hey Jarvis). Mirrors the
                # hit-path's finally block.
                try: detector.reset()
                except Exception: pass
                proc = subprocess.Popen(
                    ["arecord", "-D", DEVICE, "-r", str(SR), "-c", "1",
                     "-f", "S16_LE", "-t", "raw", "-q"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            if not can_trigger():
                # still drain audio to keep stream clean, but don't score
                continue
            pcm = np.frombuffer(buf, dtype=np.int16)
            s = detector.score_latest(pcm)
            if s is None:
                continue
            scored += 1
            if scored % 600 == 0:
                log.debug("wake alive (scored=%d)", scored)
            now = time.monotonic()
            if s >= WAKE_WORD_THRESHOLD and (now - last_hit) >= WAKE_WORD_REFRACTORY_SEC:
                last_hit = now
                log.info("wake hit: score=%.3f threshold=%.2f", s, WAKE_WORD_THRESHOLD)
                # RELEASE the mic instantly (no blocking wait) so trigger fires fast:
                # the display should show Listening within ~100ms of the hit.
                mic_proc = proc
                proc = None  # mark: no active capture during recorder window
                try:
                    mic_proc.kill()  # SIGKILL: no graceful-drain delay
                except Exception:
                    pass
                threading.Thread(target=_reap, args=(mic_proc,), daemon=True).start()
                try:
                    trigger(s)
                    log.info("wake wait: recorder active, mic released")
                    deadline = time.monotonic() + 40  # VAD max window + slack
                    while time.monotonic() < deadline:
                        if can_trigger():
                            break
                        time.sleep(0.25)
                    # Post-completion hold (2026-12-05, owner-approved option C):
                    # after a cycle ends, WAIT for the model score to drop below
                    # threshold (a real silence gap) before re-arming, instead of
                    # a fixed sleep. Tail speech keeps scores high — a timer
                    # loses that race; score-drop tracks the actual end of
                    # speech. Hard cap 12s guards a pathological never-silent
                    # environment.
                    try:
                        deadline = time.monotonic() + 12.0
                        while time.monotonic() < deadline:
                            if not can_trigger():
                                break  # new cycle legitimately took over
                            s_now = detector.score_latest(np.zeros((CHUNK_SAMPLES,), dtype=np.int16))
                            if s_now is not None and s_now < WAKE_WORD_THRESHOLD:
                                break
                            time.sleep(0.25)
                        log.info("wake re-arm: silence confirmed")
                    except Exception:
                        pass
                    log.info("wake resume: mic reclaimed")
                except Exception:
                    log.exception("wake trigger failed")
                finally:
                    # Re-arm: fresh feature state + fresh capture stream
                    try: detector.reset()
                    except Exception: pass
                    proc = subprocess.Popen(
                        ["arecord", "-D", DEVICE, "-r", str(SR), "-c", "1",
                         "-f", "S16_LE", "-t", "raw", "-q"],
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                    continue  # next loop iteration reads from the fresh stream
    finally:
        try:
            proc.terminate()
        except Exception:
            pass
    log.info("wake thread exiting")


def start(can_trigger, trigger):
    """Start the wake thread if enabled and model available.
    can_trigger() -> bool: device idle (mirrors the X-button gating rule)
    trigger(score): called on hit — should arm the VAD recorder.
    Returns the Thread or None."""
    if not WAKE_WORD_ENABLED:
        log.info("wake word disabled (WAKE_WORD_ENABLED not set)")
        return None
    if not os.path.exists(WAKE_WORD_MODEL):
        log.warning("wake model missing: %s — wake word disabled", WAKE_WORD_MODEL)
        return None
    try:
        detector = WakeDetector()
    except Exception as e:
        log.warning("wake detector init failed (%s) — disabled", e)
        return None
    t = threading.Thread(
        target=_wake_thread, args=(detector, can_trigger, trigger),
        name="wake-word", daemon=True)
    t.start()
    return t
