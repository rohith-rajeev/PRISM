"""PRISM's notification tones: short, glassy chimes, synthesised here.

Light through a prism splits into a spectrum, so every tone is built from bright,
crystalline partials - a glass bell rather than a beep - and lasts well under a
second. They are written as small WAV files the first time they are needed (no audio
files ship with PRISM, so nothing can go missing from a build) and played with what
each system already has:

* Windows: `winsound` (standard library), asynchronously.
* macOS: `afplay`.
* Linux: `paplay` (PulseAudio / PipeWire), else `pw-play`, else `aplay`.

Two events have a tone of their own (see config.get_notifications): a review request
picked up (from the queue or a command-line job) and a job that needs the person's
input. Best effort throughout: a tone that cannot be played is silence, never an error,
and playing one never waits for it to finish.

Stdlib only, Tk-free.
"""
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

SAMPLE_RATE = 44100
PEAK = 0.45                 # about -7 dBFS: noticeable, never harsh
FADE_S = 0.06               # every tone ends in a short fade, never a click
MAX_S = 0.9                 # no tone is longer than this
# Bump when a tone's sound changes, so cached files are written again.
TONE_VERSION = 1
NONE = "none"

# A glass-like partial set: (frequency ratio, relative level, how much faster it decays).
# The slightly inharmonic upper partials are what make it sound crystalline.
GLASS = ((1.0, 1.0, 1.0), (2.0, 0.32, 1.7), (3.01, 0.12, 2.6), (4.23, 0.06, 3.4))
BELL = ((1.0, 1.0, 1.0), (2.76, 0.28, 1.9), (5.40, 0.10, 3.0), (8.93, 0.04, 4.2))
SOFT = ((1.0, 1.0, 1.0), (2.0, 0.18, 1.6), (3.0, 0.05, 2.2))

B5, C6, D6, E6, G6, A5, E5 = 987.77, 1046.50, 1174.66, 1318.51, 1567.98, 880.00, 659.26
GS6, A6, B6, D7 = 1661.22, 1760.00, 1975.53, 2349.32

# key: (label, one-line description, [(start s, frequency Hz, level, decay s, partials)])
TONES = {
    "prism": ("Prism", "a rising three-note glass chime - PRISM's signature",
              [(0.00, B5, 0.85, 0.20, GLASS), (0.09, E6, 0.80, 0.22, GLASS),
               (0.18, GS6, 0.75, 0.24, GLASS)]),
    "refract": ("Refract", "two bright notes a fifth apart",
                [(0.00, A5, 0.85, 0.20, GLASS), (0.11, E6, 0.80, 0.30, GLASS)]),
    "spectrum": ("Spectrum", "a quick four-note shimmer upwards",
                 [(0.00, C6, 0.70, 0.14, GLASS), (0.06, D6, 0.70, 0.14, GLASS),
                  (0.12, E6, 0.70, 0.16, GLASS), (0.18, G6, 0.75, 0.28, GLASS)]),
    "facet": ("Facet", "a single crystal ping",
              [(0.00, A6, 0.90, 0.30, BELL)]),
    "beacon": ("Beacon", "two even pings that ask for attention",
               [(0.00, E6, 0.85, 0.12, BELL), (0.17, E6, 0.85, 0.22, BELL)]),
    "lumen": ("Lumen", "a soft rise and fall, then rise",
              [(0.00, G6, 0.75, 0.13, SOFT), (0.10, D6, 0.70, 0.13, SOFT),
               (0.20, G6, 0.80, 0.26, SOFT)]),
    "halo": ("Halo", "a gentle glass chord",
             [(0.00, E5, 0.55, 0.26, GLASS), (0.02, B5, 0.50, 0.25, GLASS),
              (0.04, GS6, 0.45, 0.22, GLASS)]),
    "apex": ("Apex", "three quick high notes, crisp and short",
             [(0.00, B6, 0.70, 0.08, BELL), (0.07, D7, 0.70, 0.08, BELL),
              (0.14, B6, 0.75, 0.16, BELL)]),
}
ORDER = ("prism", "refract", "spectrum", "facet", "beacon", "lumen", "halo", "apex")
CHOICES = ORDER + (NONE,)
LABELS = dict({k: TONES[k][0] for k in ORDER}, **{NONE: "None (silent)"})
DEFAULT_PICKED_UP = "prism"
DEFAULT_NEEDS_INPUT = "beacon"
DEFAULT_RECEIVED = "lumen"
MIN_GAP_S = 1.2             # tones closer than this are skipped: a burst stays one chime


def normalise(key, default):
    """A known tone key (or "none"); anything else is `default`."""
    key = str(key or "").strip().lower()
    return key if key in CHOICES else default


def samples(key):
    """The tone as floats in [-PEAK, PEAK]; [] for "none" or an unknown key."""
    if key not in TONES:
        return []
    notes = TONES[key][2]
    # Each note rings for about three of its decay times (5% of its level); the tone
    # lasts until the last one has, never longer than MAX_S, and ends in the fade.
    length = min(MAX_S, max(start + decay * 3 for start, _f, _l, decay, _p in notes)
                 + FADE_S)
    n = int(length * SAMPLE_RATE)
    out = [0.0] * n
    attack = int(0.004 * SAMPLE_RATE)          # 4 ms: soft onset, still a clear strike
    for start, freq, level, decay, partials in notes:
        first = int(start * SAMPLE_RATE)
        span = n - first
        for ratio, rel, faster in partials:
            f = freq * ratio
            if f >= SAMPLE_RATE / 2:
                continue
            w = 2 * math.pi * f / SAMPLE_RATE
            tau = decay / faster
            amp = level * rel
            for i in range(span):
                t = i / SAMPLE_RATE
                env = math.exp(-t / tau) * (i / attack if i < attack else 1.0)
                if env < 1e-4 and i > attack:
                    break
                out[first + i] += amp * env * math.sin(w * i)
    peak = max(abs(v) for v in out) or 1.0
    scale = PEAK / peak
    fade = int(FADE_S * SAMPLE_RATE)
    for i in range(n):
        g = scale
        if i >= n - fade:
            g *= (n - i) / fade
        out[i] *= g
    return out


def duration(key):
    """The tone's length in seconds (0 for "none")."""
    return len(samples(key)) / SAMPLE_RATE


def write_wav(key, path):
    """Write the tone to `path` as 16-bit mono PCM. Atomic: a half-written file is never
    left where a player would find it."""
    data = samples(key)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    frames = b"".join(struct.pack("<h", int(max(-1.0, min(1.0, v)) * 32767)) for v in data)
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(frames)
    os.replace(tmp, path)
    return path


def _cache_dir():
    try:
        import config
        return Path(config.CONFIG_DIR) / "sounds"
    except Exception:  # noqa: BLE001
        return Path(tempfile.gettempdir()) / "prism-sounds"


_write_lock = threading.Lock()


def path_for(key, cache_dir=None):
    """The tone's WAV file, written on first use; None for "none" or when it cannot be
    written anywhere."""
    if key not in TONES:
        return None
    for folder in ((Path(cache_dir),) if cache_dir else
                   (_cache_dir(), Path(tempfile.gettempdir()) / "prism-sounds")):
        target = folder / f"{key}-v{TONE_VERSION}.wav"
        try:
            with _write_lock:
                if not target.is_file() or target.stat().st_size < 1000:
                    write_wav(key, target)
            return target
        except OSError:
            continue
    return None


def player(platform=None, which=shutil.which):
    """("winsound", None) on Windows, else the argv prefix of a command-line player, or
    None when this system has none."""
    platform = platform or sys.platform
    if platform.startswith("win"):
        return ("winsound", None)
    if platform == "darwin":
        exe = which("afplay")
        return ("cmd", [exe]) if exe else None
    for name, extra in (("paplay", []), ("pw-play", []), ("aplay", ["-q"])):
        exe = which(name)
        if exe:
            return ("cmd", [exe] + extra)
    return None


_last_played = [0.0]
_play_lock = threading.Lock()


def play(key, runner=None, clock=time.monotonic):
    """Play a tone without waiting for it. True when it was handed to a player.

    Never raises. A tone within MIN_GAP_S of the last one is skipped, so several
    requests picked up at once make one chime, not a pile-up."""
    try:
        if key not in TONES:
            return False
        with _play_lock:
            now = clock()
            if now - _last_played[0] < MIN_GAP_S:
                return False
            _last_played[0] = now
        how = player()
        if how is None:
            return False
        path = path_for(key)
        if path is None:
            return False
        if runner is not None:
            runner(how, str(path))
            return True
        if how[0] == "winsound":
            import winsound
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC
                               | winsound.SND_NODEFAULT)
            return True
        kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                  "stderr": subprocess.DEVNULL, "close_fds": True,
                  "start_new_session": True}
        subprocess.Popen(how[1] + [str(path)], **kwargs)  # noqa: S603 - fixed player, our file
        return True
    except Exception:  # noqa: BLE001 - a tone must never break anything
        return False


def preview(key):
    """Play a tone now for the Help screen's ▶ button, whatever the gap since the last."""
    _last_played[0] = 0.0
    return play(key)
