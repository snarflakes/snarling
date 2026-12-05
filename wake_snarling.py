"""Wake-word detection thread: "snarling" custom model (openWakeWord-style).

Fully self-contained: vendor-verified featurization copied from
~/wwdata/train_snarling.py (byte-equivalent to openwakeword AudioFeatures).
Runs on the USB mic in its own thread; on a hit, calls the trigger function
provided by snarling (which arms the VAD recorder). No audio leaves the device
here — recording/transcription remain owned by the existing voice path.

Config (env):
  WAKE_WORD_ENABLED   default false — feature is opt-in
  WAKE_WORD_THRESHOLD default 0.5
  WAKE_WORD_MODEL     default <snarling_dir>/models/snarling.onnx (+ .data)
  WAKE_WORD_REFRACTORY_SEC default 2.0
"""
import os
import time
import threading
import subprocess
import logging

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
WAKE_WORD_THRESHOLD = float(os.environ.get("WAKE_WORD_THRESHOLD", "0.5"))
WAKE_WORD_MODEL = os.environ.get("WAKE_WORD_MODEL", os.path.join(_HERE, "models", "snarling.onnx"))
WAKE_WORD_REFRACTORY_SEC = float(os.environ.get("WAKE_WORD_REFRACTORY_SEC", "2.0"))
DEVICE = os.environ.get("WAKE_WORD_DEVICE", "plughw:3,0")


class WakeDetector:
    """Scores the custom 'snarling' model on a rolling mic buffer."""

    def __init__(self):
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.inter_op_num_threads = 1
        so.intra_op_num_threads = 1  # Pi: single-thread fastest + lightest
        prov = ["CPUExecutionProvider"]
        model_dir = os.path.dirname(WAKE_WORD_MODEL)
        self.melspec = ort.InferenceSession(
            os.path.join(model_dir, "melspectrogram.onnx"), sess_options=so, providers=prov)
        self.embed = ort.InferenceSession(
            os.path.join(model_dir, "embedding_model.onnx"), sess_options=so, providers=prov)
        self.wake = ort.InferenceSession(WAKE_WORD_MODEL, sess_options=so, providers=prov)
        self.wake_in = self.wake.get_inputs()[0].name
        embed_in = self.embed.get_inputs()[0].name
        # input names fixed by training graph
        self._embed_in = embed_in
        self.buffer = np.zeros((0,), dtype=np.int16)

    def _melspec_of(self, pcm_block):
        x = pcm_block[None].astype(np.float32)
        spec = np.squeeze(self.melspec.run(None, {"input": x})[0])
        return spec / 10 + 2

    def _new_embeddings(self, pcm_new):
        """Append audio; return only embedding frames that are new."""
        self.buffer = np.concatenate([self.buffer, pcm_new])
        # featurize the tail (last 3 s) — windows slide at 80 ms so overlap is safe
        tail = min(len(self.buffer), 3 * SR)
        if tail < CLIP_SAMPLES:
            if len(self.buffer) >= SR:  # need at least ~1 s to produce frames
                tail = len(self.buffer)
            else:
                return np.zeros((0, EMB_DIM), dtype=np.float32)
        block = self.buffer[-tail:]
        # consume so buffer can't grow unboundedly; keep 1 s of overlap
        if len(self.buffer) > 4 * SR:
            self.buffer = self.buffer[-SR:]
        spec = self._melspec_of(block)
        wins = [spec[i:i + 76] for i in range(0, spec.shape[0], FRAMES_STEP)
                if spec.shape[0] - i >= 76]
        if not wins:
            return np.zeros((0, EMB_DIM), dtype=np.float32)
        batch = np.expand_dims(np.array(wins, dtype=np.float32), axis=-1)
        emb = np.squeeze(self.embed.run(None, {self._embed_in: batch})[0])
        return emb.reshape(-1, EMB_DIM).astype(np.float32)

    def score_latest(self, pcm_new):
        """Feed new PCM; score the newest 16-frame window. Returns (score, frames_added)."""
        embs = self._new_embeddings(pcm_new)
        if embs.shape[0] == 0:
            return None
        # append to feature queue and keep the newest full window scored
        n = embs.shape[0]
        if n < 1:
            return None
        if not hasattr(self, "featq"):
            self.featq = embs
        else:
            self.featq = np.concatenate([self.featq, embs], axis=0)[-EMBED_FRAMES_PER_SEC * 6:]
        if self.featq.shape[0] < N_FEATURE_FRAMES:
            return None
        x = self.featq[-N_FEATURE_FRAMES:]
        s = float(self.wake.run(None, {self.wake_in: x[None].astype(np.float32)})[0].ravel()[0])
        return s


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
    try:
        while True:
            if proc is None:
                # mic handed to the VAD recorder; idle until re-arm
                time.sleep(0.1)
                continue
            buf = proc.stdout.read(CHUNK_SAMPLES * 2)
            if not buf or len(buf) < CHUNK_SAMPLES * 2:
                break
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
                    log.info("wake resume: mic reclaimed")
                except Exception:
                    log.exception("wake trigger failed")
                finally:
                    # Re-arm: fresh feature state + fresh capture stream
                    detector.buffer = np.zeros((0,), dtype=np.int16)
                    if hasattr(detector, "featq"):
                        detector.featq = np.zeros((0, EMB_DIM), dtype=np.float32)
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
