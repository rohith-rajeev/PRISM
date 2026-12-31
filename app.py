#!/usr/bin/env python3
"""PRISM - desktop UI (stdlib only).

Reviews AWS CodeCommit pull requests with a bundled reviewer agent, updates
the PR description, and auto-merges on approval; and reviews requirement and
spec documents, writing the review into the document and pushing it.
Project-agnostic: works with any repository + local clone.

Run:  python3 app.py   (or ./run.sh, or the packaged desktop build)
"""
# First, before Tk or anything else reads from the packaged build's unpack folder: a
# build whose files are already gone (started by a process that has since exited,
# e.g. the restart after an update by an older version) restarts itself once, clean.
# A no-op everywhere but a packaged build in that state. See bundle.py.
import bundle
bundle.restart_if_bundle_gone()

import collections
import json
import math
import os
import queue
import re
import socket
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent))
from orchestrator import (  # noqa: E402
    list_available_models, detect_local_repos, normalise_verdict, REGION_DEFAULT,
    STAGE_REVIEW, STAGE_DESCRIBE, STAGE_MERGE_CHECK, STAGE_SYNC, STAGE_MERGE,
)
import config as CFG  # noqa: E402
import materialicons as MI  # noqa: E402
import gdocs as GDOCS  # noqa: E402
import desktopnotify as DN  # noqa: E402
import tones as TN  # noqa: E402
import jiraread as JIRA  # noqa: E402
import jobstore as JS  # noqa: E402
import codegen_bridge as IB  # noqa: E402
import reviewqueue as RQ  # noqa: E402
import jobmailbox as JM  # noqa: E402
import chat as CHAT  # noqa: E402
import cli_jobs as CJ  # noqa: E402
import diagnostics as DG  # noqa: E402
import folderpicker  # noqa: E402
import prism_cli as PC  # noqa: E402
import jobs as J  # noqa: E402
import docreview as DR  # noqa: E402
import projects as PJ  # noqa: E402
import glance as GL_  # noqa: E402
import jobid as JID  # noqa: E402
import gitlab as GL  # noqa: E402
import updater as U  # noqa: E402
from pathutil import native_path  # noqa: E402
from orchestrator import TOOL_DIR  # noqa: E402
from version import __version__ as APP_VERSION  # noqa: E402

# The manual doubles as the in-app help, so it ships inside the build and is
# found the same way the agent bundle is.
MANUAL_PATH = TOOL_DIR / "docs" / "MANUAL.md"

# Pre-selected so a first-time user gets a working run without having to
# know which of the listed models to pick. Still just a starting point -
# set_custom() lets the picker show it before the real list has even loaded,
# and any model in that list remains one click away. (Kept in config.py, which the
# queue and the job manager read it from too.)
DEFAULT_MODEL = CFG.DEFAULT_MODEL


def load_manual():
    """The user manual, or a pointer to it if this build somehow lacks it."""
    for candidate in (MANUAL_PATH, Path(__file__).parent / "docs" / "MANUAL.md"):
        try:
            return candidate.read_text(encoding="utf-8")
        except OSError:
            continue
    return ("# Manual unavailable\n\nThis build does not contain the manual. "
            "Read it online at the project's repository.\n")

# ---------- palette (dark only) ----------
PAL = {
    "page": "#1B1D22", "card": "#23262C", "border": "#373B43",
    "text": "#F0F1F3", "muted": "#9BA0A8",
    "field": "#1C1F24", "accent": "#5B9CFF",
    "accent_tint": "#1E3A5F", "accent_text": "#7FB0FF",
    "run_bg": "#F4F4F5", "run_fg": "#141414",
    "disabled_bg": "#3A3D44", "disabled_fg": "#9BA0A8",
    "log_bg": "#0F1214", "log_fg": "#C7D0D9", "log_ph": "#6E8B74",
    "good": "#34C98E", "warn": "#E5A13D", "bad": "#E5606E",
    "good_bg": "#123B2F", "bad_bg": "#3B1218",
    "badge_bg": "#1E3A5F", "badge_fg": "#7FB0FF",
}


# A few repaint workarounds are for macOS's Tk alone (see PrismApp._settle_jobs_list).
IS_MAC = sys.platform == "darwin"
WHEEL_SEQS = ("<MouseWheel>", "<Button-4>", "<Button-5>")


def wheel_step(event):
    """-1 (up) or 1 (down) for a wheel event from any platform: <MouseWheel> carries a
    delta (+-120 per notch on Windows and X11 in Tk 9, small numbers on macOS), X11 in
    Tk 8.6 sends Button-4 (up) and Button-5 (down)."""
    if getattr(event, "num", None) == 4:
        return -1
    if getattr(event, "num", None) == 5:
        return 1
    return -1 if (getattr(event, "delta", 0) or 0) > 0 else 1


def _pt(n):
    """Point size for the current platform.

    Tk on macOS renders noticeably smaller than the same point size on
    Windows/Linux (no DPI-aware default the way those two have), so every
    font in the app is comfortably too small there at parity sizing. Every
    literal point size in this module routes through this one function
    rather than special-casing individual labels.
    """
    return n + 2 if sys.platform == "darwin" else n


def _mono():
    fams = set(tkfont.families())
    for name in ("Consolas", "Menlo", "DejaVu Sans Mono"):
        if name in fams:
            return (name, _pt(10))
    return ("TkFixedFont", _pt(10))


def _ui_family(available=None):
    """The UI font family for this platform.

    Every font in the app used to be hardcoded to "Segoe UI", which ships only
    with Windows. On macOS and Linux Tk silently substituted something else,
    with different metrics - which is why spacing and alignment looked subtly
    wrong off Windows. Resolved by platform, then checked against the families
    Tk actually reports once a root exists.
    """
    if sys.platform == "darwin":
        prefer = ("SF Pro Text", ".AppleSystemUIFont", "Helvetica Neue", "Lucida Grande")
    elif sys.platform == "win32":
        prefer = ("Segoe UI", "Tahoma", "Arial")
    else:
        prefer = ("Ubuntu", "Cantarell", "DejaVu Sans", "Liberation Sans", "Arial")
    if available:
        for name in prefer:
            if name in available:
                return name
        return None          # caller falls back to Tk's own default
    return prefer[0]


_FAMILY = _ui_family()
FONT = (_FAMILY, _pt(10))
FONT_B = (_FAMILY, _pt(10), "bold")
FONT_S = (_FAMILY, _pt(9))
FONT_XS = (_FAMILY, _pt(8))
TITLE_F = (_FAMILY, _pt(16), "bold")


def _quiet_input_method(root, environ=None):
    """Stop Tk talking to the X input method (XIM) for every widget it creates.

    On X11 Tk opens an input context per window and waits on the input-method server
    (ibus, fcitx) each time. Under Wayland's Xwayland that wait was measured at
    100-250 ms per widget: a few hundred widgets, and PRISM took a minute or two to
    show its jobs. Without XIM the same start takes under a second. Plain typing,
    shortcuts and pasting are unaffected; composing text through an input method
    (CJK, some Indic layouts) is not available in PRISM's fields unless the
    PRISM_INPUT_METHOD=1 environment variable is set. A no-op off X11.
    """
    env = os.environ if environ is None else environ
    if env.get("PRISM_INPUT_METHOD", "").strip().lower() in ("1", "true", "yes", "on"):
        return False
    try:
        if root.tk.call("tk", "windowingsystem") != "x11":
            return False
        root.tk.call("tk", "useinputmethods", 0)
        return True
    except tk.TclError:
        return False


def _resolve_fonts():
    """Re-pick the family now that Tk can tell us what is installed.

    Called once, from App.__init__. Falls back to whatever Tk uses for its own
    default widgets, which is always correct for the platform.
    """
    global _FAMILY, FONT, FONT_B, FONT_S, FONT_XS, TITLE_F
    try:
        available = set(tkfont.families())
    except Exception:  # noqa: BLE001
        return
    family = _ui_family(available)
    if family is None:
        try:
            family = tkfont.nametofont("TkDefaultFont").actual("family")
        except Exception:  # noqa: BLE001
            return
    _FAMILY = family
    FONT = (family, _pt(10))
    FONT_B = (family, _pt(10), "bold")
    FONT_S = (family, _pt(9))
    FONT_XS = (family, _pt(8))
    TITLE_F = (family, _pt(16), "bold")

STAGE_DEFS = [
    (STAGE_REVIEW, "Review"),
    (STAGE_DESCRIBE, "Describe"),
    (STAGE_MERGE_CHECK, "Merge check"),
    (STAGE_MERGE, "Merge"),
]
STAGE_LABEL = dict(STAGE_DEFS)

# The stages of a documentation review, kept apart from the pull-request set so
# the latter (and the placeholder bar shown before any job exists) never changes.
DOC_STAGE_DEFS = [
    (DR.STAGE_DOC_REVIEW, "Review"),
    (DR.STAGE_DOC_WRITE, "Write"),
    (DR.STAGE_DOC_COMMIT, "Commit"),
    (DR.STAGE_DOC_PUSH, "Push"),
]
ALL_STAGE_DEFS = STAGE_DEFS + DOC_STAGE_DEFS


def _relevant_stages(spec):
    """Which of STAGE_DEFS this job's own configuration could ever touch -
    a job that skips review has nothing to show for Review or Describe
    (which depends on it), and one that skips merge has nothing for Merge
    check or Merge. Shown for a specific job, not the fixed set every run
    used to render regardless of what it was actually going to do."""
    if getattr(spec, "kind", "pr") == "docs":
        return DR.relevant_stages(spec)
    stages = []
    if spec.do_review:
        stages.append(STAGE_REVIEW)
        if spec.do_update_desc:
            stages.append(STAGE_DESCRIBE)
    if spec.do_merge:
        stages.append(STAGE_MERGE_CHECK)
        stages.append(STAGE_MERGE)
    return stages


def _rr(canvas, x1, y1, x2, y2, r, fill, outline, tags="rr", width=1):
    """Rounded rectangle as a *single* smoothed polygon.

    This used to be composited from four pie-slice arcs plus two overlapping
    rectangles. On X11 those pieces happened to land on the same pixels; on
    macOS's antialiasing renderer they do not, and every seam showed as a faint
    horizontal or vertical hairline across buttons, pills and cards.

    One polygon has no seams to show on any platform, antialiases properly on
    Aqua, and replaces six to fourteen canvas items with one - which also makes
    the spinner and resize redraws noticeably cheaper.

    Coordinates are snapped to integers: fractional ones put edges between
    device pixels, which is the other half of the blurry-line problem.
    """
    x1, y1, x2, y2 = int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2))
    r = max(0, min(int(r), (x2 - x1) // 2, (y2 - y1) // 2))
    if x2 <= x1 or y2 <= y1:
        return None
    if r <= 0:
        pts = [x1, y1, x2, y1, x2, y2, x1, y2]
    else:
        # Walk the four corners, emitting a short arc of points for each. Eight
        # steps per corner is indistinguishable from a true arc at these radii
        # and keeps the item small.
        steps = 8
        pts = []
        for cx, cy, start_ang in ((x2 - r, y1 + r, 0.0),        # top-right
                                  (x2 - r, y2 - r, 90.0),       # bottom-right
                                  (x1 + r, y2 - r, 180.0),      # bottom-left
                                  (x1 + r, y1 + r, 270.0)):     # top-left
            for i in range(steps + 1):
                a = math.radians(start_ang + 90.0 * i / steps)
                pts.extend((cx + r * math.sin(a), cy - r * math.cos(a)))
    return canvas.create_polygon(
        pts, fill=fill or "", outline=(outline or fill or ""),
        width=width if outline else 1, joinstyle="round", tags=tags)


def _spinner(canvas, cx, cy, r, frame, colour):
    """Draw one frame of a rotating arc.

    Work happens in a subprocess for minutes at a time with nothing to show
    for it, so a static dot reads as "stuck". Frames are advanced by the
    existing queue pump rather than a timer of their own - the app has
    exactly one `after` loop and keeping it that way is deliberate.
    """
    canvas.create_oval(cx - r, cy - r, cx + r, cy + r,
                       outline=PAL["border"], width=2)
    canvas.create_arc(cx - r, cy - r, cx + r, cy + r,
                      start=(90 - frame * 30) % 360, extent=100,
                      style=tk.ARC, outline=colour, width=2)


def _wrap_to_width(label, margin=4):
    """Make a Label wrap its text to whatever width it is given, so long text
    grows the label taller instead of pushing its neighbours out of the way."""
    label.bind("<Configure>",
               lambda e, w=label: w.config(wraplength=max(80, e.width - margin)),
               add="+")


class RoundedCard(tk.Frame):
    """Card with rounded fill + outline. Set stretch=True when the inner
    content must expand to fill leftover space (log console)."""

    def __init__(self, parent, radius=10, fill_key="card", outline_key="border",
                 stretch=False, **kw):
        super().__init__(parent, bg=PAL["page"], **kw)
        self._r = radius
        self._fill_key = fill_key
        self._outline_key = outline_key
        self._stretch = stretch
        self.canvas = tk.Canvas(self, bg=PAL["page"], highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=PAL[fill_key])
        self._win = self.canvas.create_window(radius, radius, window=self.inner, anchor="nw")
        self.canvas.bind("<Configure>", self._cv_cfg)
        self.inner.bind("<Configure>", self._in_cfg)

    def refresh_theme(self):
        self.config(bg=PAL["page"])
        self.canvas.config(bg=PAL["page"])
        self.inner.config(bg=PAL[self._fill_key])
        self._draw()

    def _in_cfg(self, _e):
        want_w = self.inner.winfo_reqwidth() + 2 * self._r
        want_h = self.inner.winfo_reqheight() + 2 * self._r
        # Reconfiguring to the size it already has still emits a Configure,
        # which comes straight back here - a feedback loop that shows up as
        # jitter while anything is animating.
        if (want_w, want_h) != getattr(self, "_last_req", None):
            self._last_req = (want_w, want_h)
            self.canvas.config(width=want_w, height=want_h,
                               scrollregion=(0, 0, want_w, want_h))
        self._draw()

    def _cv_cfg(self, e):
        try:
            cur_w = int(float(self.canvas.itemcget(self._win, "width") or 0))
        except (TypeError, ValueError):
            cur_w = 0
        want_w = max(int(e.width) - 2 * self._r, 1)
        if abs(cur_w - want_w) > 2:
            self.canvas.itemconfig(self._win, width=want_w)
        if self._stretch:
            try:
                cur_h = int(float(self.canvas.itemcget(self._win, "height") or 0))
            except (TypeError, ValueError):
                cur_h = 0
            want_h = max(int(e.height) - 2 * self._r, 1)
            if abs(cur_h - want_h) > 2:
                self.canvas.itemconfig(self._win, height=want_h)
        self._draw()

    def resize_content(self):
        """Re-apply the inner frame's width/height inside the canvas.

        _draw() paints only the card's own outline. The content is a Frame
        placed in the canvas with create_window, and its size is applied from
        the canvas's <Configure>. After a re-map macOS delivers a small
        Configure and defers the real one, which left the card drawing its
        outline at full size while the content stayed clipped to a sliver -
        a correctly shaped but completely empty card.
        """
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w > 4:
            self.canvas.itemconfig(self._win, width=max(w - 2 * self._r, 1))
        if self._stretch and h > 4:
            self.canvas.itemconfig(self._win, height=max(h - 2 * self._r, 1))

    def remap(self):
        """Force the embedded content frame to be re-mapped and repainted.

        On macOS a card can end up showing its outline and an empty fill: the
        frame inside the canvas has the right size but its children were never
        painted (after a repack, or after the window was in the background).
        Resizing or scrolling cured it because that makes Tk re-map the window.
        Hiding and showing the canvas window does the same, on purpose.
        """
        try:
            self.resize_content()
            self.canvas.itemconfigure(self._win, state="hidden")
            self.canvas.itemconfigure(self._win, state="normal")
            self.inner.update_idletasks()
            self._draw()
        except Exception:  # noqa: BLE001 - cosmetic only
            pass

    def _draw(self):
        self.canvas.delete("rr")
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w <= 4 or h <= 4:
            return
        _rr(self.canvas, 1, 1, w - 1, h - 1, self._r,
            PAL[self._fill_key], PAL[self._outline_key])


def gui_default_model():
    """The model the New-job forms start on: `gui.model` in ~/.prism/config.json, else
    PRISM's built-in default. (Queue jobs use `queue.model`, the CLI `cli.model`.)"""
    return CFG.default_model()


def default_model_label():
    """What a model picker shows with no model picked: the default, by name - "Default
    model" alone left people guessing which model a job would run on."""
    return f"Default model ({gui_default_model()})"


def saved_persona():
    """The reviewer roles a new document review starts with: the `persona` setting in
    ~/.prism/config.json (e.g. "ba+architect"), else all three."""
    try:
        return DR.normalise_persona(CFG.get_cli().get("persona"))
    except (ValueError, OSError):
        return DR.DEFAULT_PERSONA


def saved_scrutiny():
    """The scrutiny a new document review starts with: the `scrutiny` setting in
    ~/.prism/config.json (e.g. "ba=deep,qa=shallow"), else Medium for every role."""
    try:
        return DR.normalise_scrutiny(CFG.get_cli().get("scrutiny"))
    except (ValueError, OSError):
        return ""


class RoundedButton(tk.Canvas):
    """Rounded clickable button. Styles: primary | outline | ghost | field."""

    def __init__(self, parent, text="", command=None, style="outline", height=36,
                 radius=10, font=None, anchor="center", width=160):
        super().__init__(parent, height=height, width=width,
                         highlightthickness=0, bd=0)
        self._text = text
        self._command = command
        self._style = style
        self._radius = radius
        self._font = font or FONT_B
        self._anchor = anchor
        self._hover = False
        self._enabled = True
        self._selected = False
        self._fontobj = None
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Enter>", lambda _e: (setattr(self, "_hover", True), self._draw()))
        self.bind("<Leave>", lambda _e: (setattr(self, "_hover", False), self._draw()))
        self.bind("<Button-1>", self._click)

    def set_text(self, text):
        if text == self._text:
            return
        self._text = text
        self._draw()

    def set_command(self, command):
        """Repoint the click handler - used where one button slot changes
        meaning with job state (Stop while running, Retry once finished)
        rather than adding a second button next to it."""
        self._command = command

    def _fit(self, text, max_px):
        """Trim `text` with an ellipsis so it cannot run past the button edge.

        Canvas text is not clipped to the widget, so an over-long clone or
        model name would otherwise be drawn straight over the rounded border.
        """
        # Ellipsising something this short only loses information - an icon
        # glyph is better clipped than replaced by "…".
        if max_px <= 0 or len(text) <= 2:
            return text
        try:
            if self._fontobj is None:
                self._fontobj = tkfont.Font(font=self._font)
            font = self._fontobj
            if font.measure(text) <= max_px:
                return text
            lo, hi = 0, len(text)
            while lo < hi:                      # longest prefix that still fits
                mid = (lo + hi + 1) // 2
                if font.measure(text[:mid] + "…") <= max_px:
                    lo = mid
                else:
                    hi = mid - 1
            return text[:lo].rstrip() + "…"
        except Exception:  # noqa: BLE001 - never fail a redraw over text metrics
            return text

    def set_enabled(self, enabled):
        if enabled == self._enabled:
            return
        self._enabled = enabled
        self._draw()

    def set_selected(self, selected):
        """Toggle state for buttons used as a segmented choice (BE / FE)."""
        self._selected = bool(selected)
        self._draw()

    def refresh_theme(self):
        self.config(bg=self.master.cget("bg") if self._style == "field" else PAL["page"])
        self._draw()

    def _click(self, _e):
        if self._enabled and self._command:
            self._command()

    def _colors(self):
        s = self._style
        if not self._enabled:
            return PAL["disabled_bg"], "", PAL["disabled_fg"]
        if self._selected:
            return PAL["accent"], PAL["accent"], "white"
        if s == "primary":
            fill = PAL["run_bg"]
            if self._hover:
                fill = PAL["accent"] if PAL["run_bg"].lower().startswith("#f") else "#2E2E2E"
            return fill, "", PAL["run_fg"]
        if s == "ghost":
            return PAL["card"], "", (PAL["accent"] if self._hover else PAL["muted"])
        if s == "field":
            return PAL["field"], PAL["border"], PAL["text"]
        # outline
        if self._hover:
            return PAL["accent_tint"], PAL["accent"], PAL["text"]
        return PAL["card"], PAL["border"], PAL["text"]

    def _draw(self):
        self.delete("all")
        w = self.winfo_width()
        h = self.winfo_height()
        if w <= 4 or h <= 4:
            return
        fill, outline, fg = self._colors()
        page = self.master.cget("bg")
        self.config(bg=page)
        _rr(self, 1, 1, w - 1, h - 1, min(self._radius, h // 2 - 1), fill, outline or None)
        left_pad = 14
        x = left_pad if self._anchor == "w" else w // 2
        # Available text width differs by alignment: left-aligned text starts
        # at left_pad and needs a small right margin, centred text just needs a
        # margin either side. Using the left-aligned budget for both starved
        # narrow icon buttons (the 36px "↻") into rendering as a bare ellipsis.
        avail = (w - left_pad - 10) if self._anchor == "w" else (w - 20)
        label = self._fit(self._text, avail)
        self.create_text(x, h // 2, text=label, fill=fg, font=self._font,
                         anchor="w" if self._anchor == "w" else "center")


class ProgressBar(tk.Canvas):
    """Pipeline progress: one continuous track plus stage captions.

    Deliberately not a segmented control. The previous version drew four
    bordered cells with dividers, which reads as a row of clickable tabs -
    people tried to click it. Here there are no cell borders and no dividers;
    a single fill grows left to right, which is the one shape everybody
    already understands as progress.
    """

    TRACK_TOP, TRACK_H = 6, 7

    def __init__(self, parent, height=44):
        super().__init__(parent, height=height, highlightthickness=0, bd=0)
        self.reset()
        self.bind("<Configure>", lambda _e: self._draw())

    def reset(self, stages=None):
        """`stages` restricts the bar to just those stage ids, in STAGE_DEFS
        order - a job configured to skip review, say, has nothing meaningful
        to show for Review (or Describe, which depends on it), and one job's
        dots should not include a step it was never going to run. None (or
        an empty result) falls back to the full set, so the placeholder
        shown before any job exists still reads as a normal-looking bar.
        """
        self._defs = [d for d in ALL_STAGE_DEFS if d[0] in stages] if stages else list(STAGE_DEFS)
        self.states = {sid: "pending" for sid, _ in self._defs}
        self.notes = {}
        self._draw()

    def set_stage(self, sid, state, text=None):
        if sid not in self.states:
            return
        self.states[sid] = state
        if text is not None:
            self.notes[sid] = text
        elif state != "active":
            self.notes.pop(sid, None)
        self._draw()

    def refresh_theme(self):
        self.config(bg=PAL["page"])
        self._draw()

    def _fraction(self):
        """How full the track is: resolved stages, plus half for one in flight."""
        n = len(self._defs)
        if n == 0:
            return 0.0
        states = [self.states.get(sid, "pending") for sid, _ in self._defs]
        if all(s in ("done", "skipped") for s in states):
            return 1.0
        for i, s in enumerate(states):
            if s in ("active", "error"):
                return (i + 0.5) / n        # stop on the current stage's dot
        done = sum(1 for s in states if s in ("done", "skipped"))
        return done / n

    def _fill_colour(self):
        if any(s == "error" for s in self.states.values()):
            return PAL["bad"]
        if self._defs and all(self.states.get(sid) in ("done", "skipped")
                              for sid, _ in self._defs):
            return PAL["good"]
        return PAL["accent"]

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w <= 10 or h <= 10:
            return
        self.config(bg=PAL["page"])
        n = len(self._defs)
        if n == 0:
            return
        y0, y1 = self.TRACK_TOP, self.TRACK_TOP + self.TRACK_H
        r = self.TRACK_H / 2

        _rr(self, 0, y0, w, y1, r, PAL["field"], None)          # track
        frac = self._fraction()
        if frac > 0:
            _rr(self, 0, y0, max(self.TRACK_H, w * frac), y1, r, self._fill_colour(), None)

        for i, (sid, label) in enumerate(self._defs):
            state = self.states.get(sid, "pending")
            cx = w * (i + 0.5) / n
            mx = min(max(cx, r + 1), w - r - 1)   # clamped so end dots stay on the track
            if state == "done":
                dot, fg, font = PAL["good"], PAL["good"], FONT_XS
            elif state == "active":
                dot, fg, font = PAL["accent_text"], PAL["accent_text"], (_FAMILY, _pt(8), "bold")
            elif state == "error":
                dot, fg, font = PAL["bad"], PAL["bad"], (_FAMILY, _pt(8), "bold")
            elif state == "skipped":
                dot, fg, font = PAL["border"], PAL["muted"], FONT_XS
            else:
                dot, fg, font = PAL["border"], PAL["muted"], FONT_XS
            self.create_oval(mx - 3, (y0 + y1) / 2 - 3, mx + 3, (y0 + y1) / 2 + 3,
                             fill=dot, outline=PAL["page"], width=2)
            mark = {"done": "✓ ", "error": "✕ ", "skipped": "– "}.get(state, "")
            caption = self.notes.get(sid) or label
            self.create_text(cx, y1 + 13, text=f"{mark}{caption}", fill=fg,
                             font=font, anchor="n")


class StatusPill(tk.Canvas):
    """Outlined status pill (Idle / Running / Merged / …).

    Width tracks its own text instead of a fixed box, so "Idle" reads as a
    snug little pill rather than a mostly-empty one sized for the longest
    message ("N running · N queued") it might ever show.
    """

    _MIN_WIDTH = 90
    _LEFT_INSET = 30    # dot/spinner plus the gap before the text starts
    _RIGHT_PAD = 14

    def __init__(self, parent, height=28):
        super().__init__(parent, width=self._MIN_WIDTH, height=height,
                         highlightthickness=0, bd=0)
        self._text = "Idle"
        self._color = PAL["muted"]
        self.bind("<Configure>", lambda _e: self._draw())

    def set(self, text, color_key="muted", spin=False):
        # Called on every job event: redrawing (and re-measuring) an unchanged pill
        # is visible as flicker in the header on Linux.
        if (text, color_key, spin, PAL[color_key]) == (
                self._text, getattr(self, "_color_key", None),
                getattr(self, "_spin", False), self._color):
            return
        self._text = text
        self._color_key = color_key
        self._color = PAL[color_key]
        self._spin = spin
        needed = self._LEFT_INSET + tkfont.Font(font=FONT_S).measure(text) + self._RIGHT_PAD
        self.config(width=max(self._MIN_WIDTH, needed))
        self._draw()

    def tick(self, frame):
        """Advance the animation. No-op unless this pill is spinning."""
        if getattr(self, "_spin", False):
            self._frame = frame
            self._draw()

    def refresh_theme(self):
        self.config(bg=PAL["page"])
        self._color = PAL.get(getattr(self, "_color_key", "muted"), PAL["muted"])
        self._draw()

    def _draw(self):
        self.delete("all")
        w = self.winfo_width() or self._MIN_WIDTH
        h = self.winfo_height() or 28
        self.config(bg=PAL["page"])
        _rr(self, 1, 1, w - 1, h - 1, (h - 2) // 2, PAL["card"], PAL["border"])
        if getattr(self, "_spin", False):
            _spinner(self, 18, h / 2, 5, getattr(self, "_frame", 0), self._color)
        else:
            self.create_oval(14, h / 2 - 4, 22, h / 2 + 4, fill=self._color, outline="")
        self.create_text(30, h / 2, text=self._text, fill=PAL["text"], font=FONT_S, anchor="w")


class CheckRow(tk.Frame):
    """Rounded-square custom checkbox + label."""

    def __init__(self, parent, text, var, muted=False, on_change=None):
        super().__init__(parent, bg=PAL["card"])
        self.var = var
        self._muted = muted
        self._enabled = True
        self._on_change = on_change
        self.box = tk.Canvas(self, width=20, height=20, highlightthickness=0, bd=0)
        self.box.pack(side="left")
        self.label = tk.Label(self, text=text, font=FONT_S,
                              bg=PAL["card"], fg=PAL["muted"] if muted else PAL["text"])
        self.label.pack(side="left", padx=(8, 0))
        self.box.bind("<Button-1>", lambda _e: self.toggle())
        self.label.bind("<Button-1>", lambda _e: self.toggle())
        self.refresh_theme()

    def toggle(self):
        if not self._enabled:
            return
        self.var.set(not self.var.get())
        self._draw()
        if self._on_change:
            self._on_change()

    def set_enabled(self, enabled):
        """Grey out and stop responding to clicks - for a checkbox whose
        setting has no effect while another one is off (e.g. there is
        nothing to describe without a review having run)."""
        self._enabled = enabled
        cursor = "hand2" if enabled else "arrow"
        self.box.config(cursor=cursor)
        self.label.config(cursor=cursor)
        self._draw()

    def refresh_theme(self):
        self.config(bg=PAL["card"])
        self.label.config(bg=PAL["card"])
        self.box.config(bg=PAL["card"])
        self._draw()

    def _draw(self):
        self.box.delete("all")
        on = bool(self.var.get())
        if not self._enabled:
            fill = PAL["disabled_bg"] if on else PAL["card"]
            outline = PAL["disabled_bg"] if not on else PAL["disabled_bg"]
            self.label.config(fg=PAL["disabled_fg"])
        else:
            fill = PAL["accent"] if on else PAL["card"]
            outline = PAL["accent"] if on else PAL["muted"]
            self.label.config(fg=PAL["muted"] if self._muted else PAL["text"])
        _rr(self.box, 2, 2, 18, 18, 5, fill, outline)
        if on:
            self.box.create_text(10, 10, text="✓", fill="white" if self._enabled
                                 else PAL["disabled_fg"], font=(_FAMILY, _pt(9), "bold"))


class AgentPanel(RoundedCard):
    """Conditional conversation panel - hidden until the reviewer asks.

    The agent stops and asks when an input is missing or a branch is
    ambiguous; without this the run simply dead-ended on "could not parse a
    verdict". Height is deliberately fixed: the panel appears mid-run, above
    the log, and a panel that grew with the question pushed its own Send
    button off-screen. The question scrolls instead. Plain Tk - no new
    dependencies, nothing added to the packaged size.
    """

    def __init__(self, parent, on_send, on_skip):
        super().__init__(parent, fill_key="card", outline_key="accent")
        self._on_send, self._on_skip = on_send, on_skip
        inner = self.inner
        inner.config(padx=12, pady=7)

        # Actions live on the header row rather than a row of their own: it
        # keeps them at a fixed, always-visible position and saves the height.
        head = tk.Frame(inner, bg=PAL["card"])
        head.pack(fill="x")
        lb = tk.Label(head, text="💬  Reviewer needs your input", font=FONT_B,
                      bg=PAL["card"], fg=PAL["accent_text"])
        lb.pack(side="left")
        self.send_btn = RoundedButton(head, text="Send  ▸", command=self._send,
                                      style="primary", height=26, width=104,
                                      font=FONT_S)
        self.send_btn.pack(side="right")
        self.skip_btn = RoundedButton(head, text="Skip", command=self._skip,
                                      style="outline", height=26, width=74,
                                      font=FONT_S)
        self.skip_btn.pack(side="right", padx=(0, 6))

        self.question = tk.Text(inner, height=8, font=_mono(), bg=PAL["card"],
                                fg=PAL["text"], relief="flat", wrap="word",
                                highlightthickness=0, cursor="arrow")
        self.question.pack(fill="x", pady=(5, 5))
        self.question.config(state="disabled")

        self.entry = tk.Text(inner, height=2, font=FONT, bg=PAL["field"],
                             fg=PAL["text"], insertbackground=PAL["text"],
                             relief="flat", wrap="word", highlightthickness=1,
                             highlightbackground=PAL["border"],
                             highlightcolor=PAL["accent"])
        self.entry.pack(fill="x")
        self.entry.bind("<Return>", self._enter)
        self.entry.bind("<Shift-Return>", lambda _e: None)
        self.hint = tk.Label(inner, text="Enter to send · Shift+Enter for a new line",
                             font=FONT_XS, bg=PAL["card"], fg=PAL["muted"], anchor="w")
        self.hint.pack(fill="x", pady=(3, 0))
        # Populated by present_choice(); stays unpacked for ordinary questions.
        self.choice_row = tk.Frame(inner, bg=PAL["card"])

    def present_choice(self, question, choices):
        """Show a question answerable only by one of `choices`.

        Each choice is a (token, label) pair; clicking resolves the same
        AskBridge a typed answer would, so cancellation, the "needs input"
        badge and the job routing all behave identically.
        """
        self.present(question)
        self.entry.pack_forget()
        self.hint.pack_forget()
        # Send and Skip would resolve to nothing meaningful here - the answer
        # has to be one of the choices, and Abort is among them.
        self.send_btn.pack_forget()
        self.skip_btn.pack_forget()
        for w in self.choice_row.winfo_children():
            w.destroy()
        for token, label in choices:
            RoundedButton(self.choice_row, text=label, height=30,
                          width=max(110, 9 * len(label)), font=FONT_S,
                          style="primary" if token == choices[0][0] else "outline",
                          command=lambda tk_=token: self._on_send(tk_)
                          ).pack(side="left", padx=(0, 8))
        if not self.choice_row.winfo_manager():
            self.choice_row.pack(fill="x", pady=(6, 0))

    def present(self, question):
        # Back to the free-text form unless a caller asks for choices.
        if self.choice_row.winfo_manager():
            self.choice_row.pack_forget()
        if not self.entry.winfo_manager():
            self.entry.pack(fill="x")
            self.hint.pack(fill="x", pady=(3, 0))
        if not self.send_btn.winfo_manager():
            self.skip_btn.pack(side="right", padx=(0, 6))
            self.send_btn.pack(side="right")
        self.question.config(state="normal")
        self.question.delete("1.0", "end")
        self.question.insert("1.0", question)
        self.question.config(state="disabled")
        self.question.see("1.0")
        self.entry.delete("1.0", "end")
        self.entry.focus_set()

    def _text(self):
        return self.entry.get("1.0", "end").strip()

    def _enter(self, _e):
        self._send()
        return "break"          # keep Tk from also inserting the newline

    def _send(self):
        msg = self._text()
        if msg:
            self._on_send(msg)

    def _skip(self):
        self._on_skip()


class ChatPane(tk.Frame):
    """The live chat about the open job (FR-CHAT): its own transcript, an input and an
    Ask button, titled CHAT. It never shows the reviewer's log - that is OUTPUT - and
    the person's questions and the chat's answers are told apart line by line. It sits
    on the card colour, not the log's near-black, so it reads as its own section."""

    HINT = "Ask about this job - its status, verdict or findings…"
    BG = "card"

    def __init__(self, parent, on_send):
        bg = PAL[self.BG]
        super().__init__(parent, bg=bg, padx=10, pady=6)
        self._on_send = on_send
        self.title = tk.Label(self, text="CHAT", font=FONT_XS, bg=bg,
                              fg=PAL["accent_text"], anchor="w")
        self.title.pack(fill="x")
        row = tk.Frame(self, bg=bg)
        row.pack(side="bottom", fill="x", pady=(6, 0))
        self.entry = tk.Entry(row, font=FONT_S, bg=PAL["field"], fg=PAL["text"],
                              insertbackground=PAL["text"], relief="flat", width=1,
                              highlightthickness=1, highlightbackground=PAL["border"],
                              highlightcolor=PAL["accent"])
        self.entry.pack(side="left", fill="x", expand=True, ipady=3, padx=(0, 6))
        _add_placeholder(self.entry, self.HINT)
        self.entry.bind("<Return>", lambda _e: self._send())
        self.send_btn = RoundedButton(row, text="Ask", command=self._send, style="outline",
                                      height=28, width=56, font=FONT_S)
        self.send_btn.pack(side="left")
        self.text = tk.Text(self, height=3, width=1, font=FONT_S, bg=bg,
                            fg=PAL["text"], relief="flat", wrap="word",
                            highlightthickness=0, borderwidth=0, state="disabled")
        self.text.pack(fill="both", expand=True, pady=(4, 0))
        self.text.tag_config("you", foreground=PAL["accent_text"], font=FONT_B)
        self.text.tag_config("who", foreground=PAL["muted"], font=FONT_XS)
        self.text.tag_config("chat", foreground=PAL["text"])
        self.text.tag_config("ph", foreground=PAL["muted"])

    def _send(self):
        text = _entry_value(self.entry).strip()
        if not text:
            return
        if self._on_send(text):
            self.entry.delete(0, "end")
            _restore_placeholder(self.entry)

    def render(self, thread, busy=False):
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        if not thread and not busy:
            self.text.insert("end", "Ask anything about this job. Answers come from its "
                                    "details, in any state; nothing is changed.", "ph")
        for role, line in thread:
            if role == "you":
                self.text.insert("end", "You\n", "who")
                self.text.insert("end", line + "\n\n", "you")
            else:
                self.text.insert("end", "PRISM chat\n", "who")
                self.text.insert("end", line + "\n\n", "chat")
        if busy:
            self.text.insert("end", "Answering…", "ph")
        self.text.config(state="disabled")
        self.text.see("end")
        self.send_btn.set_enabled(not busy)


class OutputSplit(tk.Frame):
    """The job details' output section: OUTPUT alone while the chat is collapsed, and
    split 70/30 with CHAT when it is expanded - the same ratio at any width, never
    stacked and never hiding the output (FR-CHAT-1b). A divider and the chat's own
    background keep the two from reading as one section."""

    OUTPUT_SHARE = 0.7
    GAP = 12            # px between OUTPUT and CHAT, with the divider in the middle
    DIVIDER = 2

    def __init__(self, parent, on_send, bg_key="log_bg"):
        super().__init__(parent, bg=PAL[bg_key], height=60)
        self.out = tk.Frame(self, bg=PAL[bg_key])
        self.divider = tk.Frame(self, bg=PAL["border"], width=self.DIVIDER)
        self.chat = ChatPane(self, on_send)
        self.is_open = None
        self.set_open(False)

    def set_open(self, is_open):
        is_open = bool(is_open)
        if is_open == self.is_open:
            return
        self.is_open = is_open
        if is_open:
            half = self.GAP // 2
            self.out.place(relx=0, rely=0, relwidth=self.OUTPUT_SHARE, relheight=1,
                           width=-half)
            self.divider.place(relx=self.OUTPUT_SHARE, rely=0, relheight=1,
                               x=-self.DIVIDER // 2, width=self.DIVIDER)
            self.chat.place(relx=self.OUTPUT_SHARE, rely=0,
                            relwidth=1 - self.OUTPUT_SHARE, relheight=1,
                            x=half, width=-half)
        else:
            self.chat.place_forget()
            self.divider.place_forget()
            # width=0 explicitly: place() keeps options from the previous call, and the
            # gap left for the chat must not survive its closing.
            self.out.place(relx=0, rely=0, relwidth=1, relheight=1, width=0)


class FindingsGlance(tk.Frame):
    """The findings at a glance: a narrow panel on the left of OUTPUT, inside it.

    A finished review's findings grouped by severity (Blocker, Major... or Critical,
    High...), each one a line with a coloured status icon - open, partly resolved,
    resolved, withdrawn - then its ID and kind, "[P-AC2DF] Scalability". Hover a line for
    the finding itself;
    click it to find it in the output. A document review gets a selector on top for
    the reviewer role whose findings are shown. Hidden while there is nothing to show,
    so OUTPUT keeps its whole width for a running or a clean job.
    """

    SHARE = 0.12            # of the output section's width
    MIN_W, MAX_W = 150, 240
    # One dot, coloured by status: the glyphs every platform font has (a tick or a
    # half-filled circle is a box on some Linux fonts).
    ICONS = {GL_.OPEN: ("●", "bad"), GL_.PARTIAL: ("●", "warn"),
             GL_.RESOLVED: ("●", "good"), GL_.WITHDRAWN: ("○", "muted")}
    STATUS_WORDS = {GL_.OPEN: "Open", GL_.PARTIAL: "Partly resolved",
                    GL_.RESOLVED: "Resolved", GL_.WITHDRAWN: "Withdrawn"}
    SHORT = {"ba": "BA", "architect": "Arch", "qa": "QA"}

    def __init__(self, parent, on_pick=None, bg_key="log_bg"):
        super().__init__(parent, bg=PAL[bg_key], width=self.MIN_W)
        self.pack_propagate(False)
        self._bg = PAL[bg_key]
        self._on_pick = on_pick
        self._data, self._persona, self._tip, self._lines = {}, None, None, {}
        head = tk.Frame(self, bg=self._bg)
        head.pack(fill="x")
        tk.Label(head, text="FINDINGS", font=FONT_XS, bg=self._bg,
                 fg=PAL["muted"]).pack(side="left")
        self.count = tk.Label(self, text="", font=FONT_XS, bg=self._bg, fg=PAL["muted"],
                              anchor="w")
        self.count.pack(fill="x")
        self.roles = tk.Frame(self, bg=self._bg)
        # One line per finding: a glance, not a report (hover shows the whole finding).
        self.text = tk.Text(self, width=1, font=FONT_XS, bg=self._bg, fg=PAL["log_fg"],
                            relief="flat", wrap="none", cursor="arrow", padx=0, pady=2,
                            highlightthickness=0, borderwidth=0, spacing1=1, spacing3=1)
        self.text.pack(side="left", fill="both", expand=True, pady=(4, 0))
        # A thin scrollbar that appears only when the list is longer than the pane.
        self.bar = ThinScrollbar(self, command=self.text.yview, width=8, bg_key=bg_key)
        self.text.configure(yscrollcommand=self._on_scroll)
        self.text.bind("<MouseWheel>", self._wheel)
        self.text.bind("<Button-4>", self._wheel)
        self.text.bind("<Button-5>", self._wheel)
        self.text.tag_config("head", foreground=PAL["muted"], spacing1=6)
        self.text.tag_config("id", foreground=PAL["log_fg"])
        self.text.tag_config("kind", foreground=PAL["muted"])
        for status, (_glyph, color) in self.ICONS.items():
            self.text.tag_config("st-" + status, foreground=PAL[color])
        self.text.tag_config("done", foreground=PAL["muted"], overstrike=False)
        self.text.config(state="disabled")
        self.text.bind("<Motion>", self._hover)
        self.text.bind("<Leave>", lambda _e: self._hide_tip())
        self.text.bind("<Button-1>", self._click)

    def _on_scroll(self, first, last):
        self.bar.set(first, last)
        over = float(first) > 0.0 or float(last) < 1.0
        if over and not self.bar.winfo_manager():
            self.bar.pack(side="right", fill="y", padx=(2, 0), pady=(4, 0))
        elif not over and self.bar.winfo_manager():
            self.bar.pack_forget()

    def _wheel(self, e):
        if self.text.yview() == (0.0, 1.0):
            return "break"
        self.text.yview_scroll(wheel_step(e) * 3, "units")
        return "break"

    # ----- data -----
    def show(self, data):
        """Draw the panel for a job's data; returns whether there is anything to show."""
        self._hide_tip()
        self._data = data if isinstance(data, dict) else {}
        roles = GL_.personas(self._data)
        if self._persona not in roles:
            self._persona = roles[0] if roles else None
        self._paint_roles(roles)
        self._paint()
        return bool(GL_.items(self._data))

    def _paint_roles(self, roles):
        for w in self.roles.winfo_children():
            w.destroy()
        if not roles:
            self.roles.pack_forget()
            return
        self.roles.pack(fill="x", pady=(4, 0), before=self.text)
        for role in roles:
            on = role == self._persona
            lab = tk.Label(self.roles, text=self.SHORT.get(role, str(role)[:5].title()),
                           font=FONT_XS, bg=PAL["accent_tint"] if on else self._bg,
                           fg=PAL["accent_text"] if on else PAL["muted"], padx=5, pady=1,
                           cursor="hand2")
            lab.pack(side="left", padx=(0, 2))
            lab.bind("<Button-1>", lambda _e, r=role: self._pick_role(r))
            Tooltip(lab, lambda r=role: DR.persona_label(r) + " findings")

    def _pick_role(self, role):
        if role != self._persona:
            self._persona = role
            self._paint_roles(GL_.personas(self._data))
            self._paint()

    def _paint(self):
        t = self.text
        t.config(state="normal")
        t.delete("1.0", "end")
        self._lines = {}
        open_n, done_n = GL_.counts(self._data, self._persona)
        self.count.config(text=f"{open_n} open" + (f" · {done_n} done" if done_n else ""))
        first = True
        for category, its in GL_.groups(self._data, self._persona):
            title = GL_.TITLES.get(category, category.title() or "Other")
            t.insert("end", ("" if first else "\n") + f"{title.upper()} · {len(its)}\n",
                     "head")
            first = False
            for it in its:
                glyph, _c = self.ICONS[it["status"]]
                line = int(t.index("end-1c").split(".")[0])
                self._lines[line] = it
                t.insert("end", glyph + " ", "st-" + it["status"])
                done = it["status"] in (GL_.RESOLVED, GL_.WITHDRAWN)
                # "[P-AC2DF] Scalability": the finding's own ID, then what kind it is.
                tag, _sp, kind = GL_.label(it).partition(" ")
                t.insert("end", tag, "done" if done else "id")
                if kind:
                    t.insert("end", " " + kind, "kind")
                t.insert("end", "\n")
        if first:
            t.insert("end", "No findings.", "kind")
        t.config(state="disabled")

    # ----- hover and click -----
    def _item_at(self, event):
        line = int(self.text.index(f"@{event.x},{event.y}").split(".")[0])
        return self._lines.get(line)

    def _hover(self, event):
        it = self._item_at(event)
        if it is None:
            self._hide_tip()
            self.text.config(cursor="arrow")
            return
        self.text.config(cursor="hand2")
        if self._tip is not None and self._tip[0] is it:
            return
        self._hide_tip()
        words = (f"{it.get('uid') or it['id']} · "
                 f"{GL_.TITLES.get(it['category'], it['category'].title())}"
                 f" · {self.STATUS_WORDS[it['status']]}"
                 + (f"  ({it['id']})" if it.get("uid") and it["id"] else ""))
        body = it["description"] or ""
        if len(body) > 360:
            body = body[:357].rstrip() + "…"
        text = words + ("\n" + it["where"] if it["where"] else "") + (
            "\n\n" + body if body else "")
        tip = tk.Toplevel(self)
        tip.wm_overrideredirect(True)
        tip.configure(bg=PAL["border"])
        tk.Label(tip, text=text, font=FONT_S, justify="left", bg=PAL["card"],
                 fg=PAL["text"], padx=10, pady=6, wraplength=380).pack(padx=1, pady=1)
        tip.wm_geometry(f"+{event.x_root + 16}+{event.y_root + 10}")
        self._tip = (it, tip)

    def _hide_tip(self):
        if self._tip is not None:
            try:
                self._tip[1].destroy()
            except Exception:  # noqa: BLE001
                pass
            self._tip = None

    def _click(self, event):
        it = self._item_at(event)
        if it is not None and self._on_pick:
            self._hide_tip()
            self._on_pick(it)

    def fit(self, total_width):
        """Size the panel to its share of the output section's width."""
        w = max(self.MIN_W, min(self.MAX_W, int(total_width * self.SHARE)))
        if int(self.cget("width")) != w:
            self.config(width=w)


class Dialog(tk.Toplevel):
    """Modal in PRISM's own palette.

    Tk's messagebox draws a light system panel, which is jarring against a
    dark app and - for the quit prompt especially - makes the one dialog that
    destroys work look like it belongs to something else. This is the same
    rounded card, button and colour language as the rest of the UI.
    """

    def __init__(self, parent, title, message, confirm=None, cancel="OK",
                 tone="warn"):
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        self.configure(bg=PAL["page"])
        self.resizable(False, False)
        self.transient(parent)
        self.result = False

        card = RoundedCard(self, outline_key=tone)
        card.pack(fill="both", expand=True, padx=10, pady=10)
        inner = card.inner
        inner.config(padx=16, pady=12)

        head = tk.Frame(inner, bg=PAL["card"])
        head.pack(fill="x", pady=(0, 8))
        glyph = {"bad": "⛔", "warn": "⚠", "accent": "💬"}.get(tone, "⚠")
        tk.Label(head, text=glyph, font=(_FAMILY, _pt(14)), bg=PAL["card"],
                 fg=PAL[tone]).pack(side="left", padx=(0, 10))
        tk.Label(head, text=title, font=(_FAMILY, _pt(12), "bold"), bg=PAL["card"],
                 fg=PAL["text"], anchor="w").pack(side="left")

        tk.Label(inner, text=message, font=FONT_S, bg=PAL["card"], fg=PAL["text"],
                 justify="left", anchor="w", wraplength=430).pack(fill="x")

        row = tk.Frame(inner, bg=PAL["card"])
        row.pack(fill="x", pady=(14, 0))
        # Cancel sits on the right and takes focus: the destructive choice
        # should never be the one a stray Enter or Space triggers.
        cancel_btn = RoundedButton(row, text=cancel, height=32, width=120,
                                   font=FONT_B, command=self._cancel)
        cancel_btn.pack(side="right")
        if confirm:
            RoundedButton(row, text=confirm, height=32, width=140, font=FONT_B,
                          style="primary",
                          command=self._confirm).pack(side="right", padx=(0, 8))

        self.bind("<Escape>", lambda _e: self._cancel())
        self.bind("<Return>", lambda _e: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.update_idletasks()
        self._centre(parent)
        self.deiconify()
        cancel_btn.focus_set()
        self.grab_set()
        self.wait_window(self)

    def _centre(self, parent):
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        try:
            x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - h) // 3
        except Exception:  # noqa: BLE001
            x = y = 200
        self.geometry(f"+{max(0, x)}+{max(0, y)}")

    def _confirm(self):
        self.result = True
        self.destroy()

    def _cancel(self):
        self.result = False
        self.destroy()


class RetryDialog(tk.Toplevel):
    """Retry → how to run it again: the model, the custom instructions, the steps and (a
    document review) the reviewer roles, set up from the job, changed here, then Retry.

    The steps are the New-job form's own checkboxes, with its rules: no PR description
    without a review, no push without a commit. E.g. a review whose findings a person
    accepts, run again with the review and the description update off: PRISM then only
    syncs and merges, as if approved (protected branches still ask a person first).

    `result` is {"model", "persona", "options", "instructions"} on Retry, None when cancelled.
    """

    PR_STEPS = (("do_review", "Agentic PR review"),
                ("do_update_desc", "Update PR description after review"),
                ("do_sync", "Sync with base branch when diverged"),
                ("do_merge", "Merge PR"),
                ("dry_run", "Dry run - skip writes and merges"))
    DOC_STEPS = (("do_commit", "Commit the review comments"),
                 ("do_push", "Push the commit to the remote"),
                 ("dry_run", "Dry run - write nothing"))

    def __init__(self, parent, job, models, model="", persona=None, wait=True):
        super().__init__(parent)
        self.withdraw()
        self.title("Retry")
        self.configure(bg=PAL["page"])
        self.resizable(False, False)
        self.transient(parent)
        self.result = None
        spec = job.spec
        self.is_docs = getattr(spec, "kind", "pr") == "docs"
        card = RoundedCard(self, outline_key="accent")
        card.pack(fill="both", expand=True, padx=10, pady=10)
        inner = card.inner
        inner.config(padx=18, pady=14)

        def caption(text, top=12):
            tk.Label(inner, text=text, font=FONT_XS, bg=PAL["card"], fg=PAL["muted"],
                     anchor="w").pack(fill="x", pady=(top, 4))

        tk.Label(inner, text=f"Retry {job.label}", font=(_FAMILY, _pt(12), "bold"),
                 bg=PAL["card"], fg=PAL["text"], anchor="w", justify="left",
                 wraplength=460).pack(fill="x")
        tk.Label(inner, text="Runs this job again, in place, with what you choose here. "
                             "The choices stay with the job for later runs.",
                 font=FONT_S, bg=PAL["card"], fg=PAL["muted"], anchor="w",
                 justify="left", wraplength=460).pack(fill="x", pady=(2, 0))

        caption("MODEL")
        self.model_picker = Picker(inner, title="SELECT MODEL", empty_label=default_model_label,
                                   group_key=None, empty_hint="Loading models…",
                                   field_height=28, field_chars=40)
        self.model_picker.set_models(models)
        self.model_picker.set_custom(model or "")
        self.model_picker.pack(anchor="w")

        self.persona = None
        self.role_btns = {}
        if self.is_docs:
            caption("REVIEWER ROLES")
            rrow = tk.Frame(inner, bg=PAL["card"])
            rrow.pack(anchor="w")
            for key, width in (("ba", 132), ("architect", 100), ("qa", 60)):
                btn = RoundedButton(rrow, text=DR.PERSONAS[key]["label"], height=26,
                                    width=width, font=FONT_XS,
                                    command=lambda k=key: self._toggle_role(k))
                btn.pack(side="left", padx=(0, 6))
                self.role_btns[key] = btn
            try:
                start = DR.normalise_persona(persona or spec.persona)
            except ValueError:
                start = DR.DEFAULT_PERSONA
            self._set_persona(start)

        caption("CUSTOM INSTRUCTIONS (OPTIONAL)")
        ibox = tk.Frame(inner, bg=PAL["border"], padx=1, pady=1)
        ibox.pack(fill="x")
        self.instr = tk.Text(ibox, height=4, width=56, font=FONT_S, wrap="word",
                             bg=PAL["log_bg"], fg=PAL["log_fg"], relief="flat",
                             insertbackground=PAL["log_fg"], highlightthickness=0,
                             borderwidth=0, padx=6, pady=4, undo=True)
        self.instr.pack(fill="x")
        self.instr.insert("1.0", getattr(spec, "custom_instructions", "") or "")
        tk.Label(inner, text="Guides the next run of this review; leave it empty for none.",
                 font=FONT_XS, bg=PAL["card"], fg=PAL["muted"], anchor="w").pack(
                     fill="x", pady=(3, 0))

        caption("STEPS")
        self.vars, self.rows = {}, {}
        for key, text in (self.DOC_STEPS if self.is_docs else self.PR_STEPS):
            var = tk.BooleanVar(value=bool(getattr(spec, key)))
            row = CheckRow(inner, text, var, muted=key == "dry_run",
                           on_change=self._sync)
            row.pack(anchor="w")
            self.vars[key], self.rows[key] = var, row
        self.note = tk.Label(inner, text="", font=FONT_XS, bg=PAL["card"], fg=PAL["muted"],
                             anchor="w", justify="left", wraplength=460)
        self.note.pack(fill="x", pady=(8, 0))
        self._sync()

        row = tk.Frame(inner, bg=PAL["card"])
        row.pack(fill="x", pady=(14, 0))
        RoundedButton(row, text="Cancel", height=32, width=110, font=FONT_B,
                      command=self._cancel).pack(side="right")
        RoundedButton(row, text="↻  Retry", height=32, width=130, font=FONT_B,
                      style="primary", command=self._ok).pack(side="right", padx=(0, 8))
        self.bind("<Escape>", lambda _e: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.update_idletasks()
        try:
            x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 3
        except Exception:  # noqa: BLE001
            x = y = 200
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.deiconify()
        if wait:
            self.grab_set()
            self.wait_window(self)

    # ----- reviewer roles (a document review) -----
    def _toggle_role(self, key):
        picked = set(DR.lenses_of(self.persona)) ^ {key}
        if picked:                       # the last role left on stays on
            self._set_persona(DR.persona_of(picked))

    def _set_persona(self, persona):
        self.persona = persona
        lenses = DR.lenses_of(persona)
        for k, btn in self.role_btns.items():
            btn.set_selected(k in lenses)

    # ----- steps -----
    def _sync(self):
        """The form's rules, and a line on what the run will do."""
        v = {k: var.get() for k, var in self.vars.items()}
        if self.is_docs:
            self.rows["do_push"].set_enabled(v["do_commit"])
            if v["dry_run"]:
                text = "Dry run: reviews and shows the comments, writes nothing."
            elif not v["do_commit"]:
                text = "Reviews and writes the comments into your clone; nothing is committed."
            elif not v["do_push"]:
                text = "Commits the review comments in your clone; nothing is pushed."
            else:
                text = "Reviews, commits the comments and pushes them."
        else:
            self.rows["do_update_desc"].set_enabled(v["do_review"])
            if v["dry_run"]:
                text = "Dry run: nothing is written to the pull request and nothing is merged."
            elif not v["do_review"] and v["do_merge"]:
                text = ("No review: PRISM syncs if needed and merges, as if approved. "
                        "A protected branch or a large change still asks a person first.")
            elif not v["do_review"]:
                text = "No review and no merge: only syncs the branch if it has diverged."
            elif v["do_merge"]:
                text = "Reviews again and merges only if the new verdict allows it."
            else:
                text = "Reviews again; does not merge."
        self.note.config(text=text)

    def choices(self):
        v = {k: var.get() for k, var in self.vars.items()}
        if self.is_docs:
            v["do_push"] = v["do_push"] and v["do_commit"]
        else:
            v["do_update_desc"] = v["do_update_desc"] and v["do_review"]
        return {"model": self.model_picker.get(), "persona": self.persona, "options": v,
                "instructions": self.instr.get("1.0", "end").strip()}

    def _ok(self):
        self.result = self.choices()
        self._close()

    def _cancel(self):
        self.result = None
        self._close()

    def _close(self):
        """Destroy the window and let go of its Tk variables now, on the UI thread.

        The checkboxes and the window refer to each other, so left alone they wait for
        Python's cycle collector, which may run on any thread: a Tk variable freed off
        the UI thread aborts Tcl on Windows ("async handler deleted by the wrong
        thread"). Freed here, they go at once and in the right place.
        """
        self.model_picker.close()
        for row in self.rows.values():
            row._on_change = None
        self.rows, self.vars, self.role_btns = {}, {}, {}
        if self.winfo_exists():
            self.destroy()


class NamePrompt(tk.Toplevel):
    """The one-time "what is your name" box, in PRISM's own palette.

    `result` is the cleaned name, or "" when the box was closed without one.
    """

    def __init__(self, parent, suggestion=""):
        super().__init__(parent)
        self.withdraw()
        self.title("Welcome to PRISM")
        self.configure(bg=PAL["page"])
        self.resizable(False, False)
        self.transient(parent)
        self.result = ""

        card = RoundedCard(self, outline_key="accent")
        card.pack(fill="both", expand=True, padx=10, pady=10)
        inner = card.inner
        inner.config(padx=16, pady=12)
        tk.Label(inner, text="What is your name?", font=(_FAMILY, _pt(12), "bold"),
                 bg=PAL["card"], fg=PAL["text"], anchor="w").pack(fill="x", pady=(0, 8))
        tk.Label(inner, text="PRISM names this window after you and signs every review you "
                             "run with it - on the PR description, the Google Chat cards and "
                             "the document review comments - so a review can be traced to "
                             "who ran it.\n\nEnter your name or username. You are asked "
                             "once; change it any time under Settings.",
                 font=FONT_S, bg=PAL["card"], fg=PAL["text"], justify="left", anchor="w",
                 wraplength=430).pack(fill="x")
        self.var = tk.StringVar(value=suggestion)
        self.entry = tk.Entry(inner, textvariable=self.var, font=FONT, bg=PAL["field"],
                              fg=PAL["text"], insertbackground=PAL["text"], relief="flat",
                              highlightthickness=1, highlightbackground=PAL["border"],
                              highlightcolor=PAL["accent"])
        self.entry.pack(fill="x", pady=(12, 0), ipady=4)
        self.note = tk.Label(inner, text="", font=FONT_XS, bg=PAL["card"], fg=PAL["warn"],
                             anchor="w")
        self.note.pack(fill="x", pady=(4, 0))
        row = tk.Frame(inner, bg=PAL["card"])
        row.pack(fill="x", pady=(10, 0))
        RoundedButton(row, text="Later", height=32, width=100, font=FONT_B,
                      command=self._later).pack(side="right")
        RoundedButton(row, text="Continue", height=32, width=130, font=FONT_B,
                      style="primary", command=self._ok).pack(side="right", padx=(0, 8))
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self._later())
        self.protocol("WM_DELETE_WINDOW", self._later)
        self.update_idletasks()
        try:
            x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 3
        except Exception:  # noqa: BLE001
            x = y = 200
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.deiconify()
        self.entry.focus_set()
        self.entry.select_range(0, "end")
        self.grab_set()
        self.wait_window(self)

    def _ok(self):
        name = CFG.clean_username(self.var.get())
        if not name:
            self.note.config(text="Please enter a name.")
            return
        self.result = name
        self.destroy()

    def _later(self):
        self.result = ""
        self.destroy()


NO_CLONE = "(none)"


def _same_path_key(path):
    """One spelling per folder: resolved (Windows 8.3 short names expanded) and
    case-folded where the file system ignores case."""
    try:
        resolved = Path(native_path(path)).resolve()
    except OSError:
        resolved = Path(native_path(path))
    return os.path.normcase(str(resolved))


def queue_clone_plan(folder):
    """What a working folder offers the queue: ([(name, path)], {"BE": name, "FE": name},
    hint, tone). The same scan and folder-name conventions as the New job forms: the
    folder itself when it is a clone, else the clones directly inside it."""
    raw = (folder or "").strip()
    if not raw:
        return [], {}, "Choose the folder that holds your clones.", "muted"
    base = Path(native_path(raw))
    if not base.is_dir():
        return [], {}, "That folder does not exist.", "bad"
    found = detect_local_repos(str(base))
    if (base / ".git").exists():
        detected = found
    else:
        resolved = base.resolve()
        detected = [(n, p) for n, p in found if Path(p).resolve() != resolved]
    if not detected:
        return [], {}, "No git clones found in this folder.", "warn"
    names = [n for n, _ in detected]
    be = next((n for n in names if _guess_role(n) == "BE"), "")
    fe = next((n for n in names if _guess_role(n) == "FE"), "")
    if len(names) == 2 and bool(be) != bool(fe):
        other = next(n for n in names if n not in (be, fe))
        be, fe = (be, other) if be else (other, fe)
    if len(names) == 1 and not (be or fe):
        be = names[0]                       # one repository: Backend unless named otherwise
    found_text = (f"Found {len(names)} clone{'' if len(names) == 1 else 's'}. Check which is "
                  f"Backend and which is Frontend.")
    return detected, {"BE": be, "FE": fe}, found_text, "muted"


def queue_clones(detected, be_name, fe_name):
    """({"BE": path, "FE": path}, error) from the names chosen in the two pickers.
    Either side may be left empty; a request for it is then left for another PRISM."""
    by_name = dict(detected)
    clones = {role: by_name[name] for role, name in (("BE", be_name), ("FE", fe_name))
              if name and name != NO_CLONE and name in by_name}
    if not clones:
        return {}, "Choose a Backend clone, a Frontend clone, or both."
    if len(set(clones.values())) < len(clones):
        return {}, "Backend and Frontend point to the same clone."
    return clones, ""


class QueueSetupDialog(tk.Toplevel):
    """Settings → Reviews from the queue → Set up…: the queue, the signing key and the
    repositories requests run in. Each part saves on its own; closing keeps them."""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.withdraw()
        self.app = app
        self.title("Reviews from the queue")
        self.configure(bg=PAL["page"])
        self.resizable(False, False)
        self.transient(parent)
        self._check = ""
        self._scan_job = None
        self._browsing = False
        self.detected = []
        settings = CFG.get_queue()

        card = RoundedCard(self, outline_key="accent")
        card.pack(fill="both", expand=True, padx=10, pady=10)
        inner = card.inner
        inner.config(padx=18, pady=14)
        tk.Label(inner, text="Reviews from the queue", font=(_FAMILY, _pt(12), "bold"),
                 bg=PAL["card"], fg=PAL["text"], anchor="w").pack(fill="x", pady=(0, 4))
        tk.Label(inner, text="Your team lead gives you the queue ARN and the signing key "
                             "(offline). Requests from the queue run in the repositories you "
                             "choose below.",
                 font=FONT_S, bg=PAL["card"], fg=PAL["muted"], justify="left", anchor="w",
                 wraplength=560).pack(fill="x")

        # ---- the queue: ARN and key, each with its status on a line of its own ----
        self._section(inner, "Queue")
        grid = tk.Frame(inner, bg=PAL["card"])
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        self.arn_var = tk.StringVar(value=settings["queue_arn"])
        self.doc_arn_var = tk.StringVar(value=settings["doc_queue_arn"])
        # A secret, like the GitLab token: the field starts empty and never shows a saved
        # key; the status under it says whether one is set, by its public fingerprint.
        self.key_var = tk.StringVar(value="")
        self.status = {}
        for r, (label, var, save, show) in enumerate((
                ("Queue ARN", self.arn_var, self._save_arn, ""),
                ("Document queue", self.doc_arn_var, self._save_doc_arn, ""),
                ("Signing key", self.key_var, self._save_key, "•"))):
            tk.Label(grid, text=label, font=FONT_S, bg=PAL["card"], fg=PAL["text"],
                     width=14, anchor="w").grid(row=2 * r, column=0, sticky="w")
            tk.Entry(grid, textvariable=var, font=FONT, bg=PAL["field"], fg=PAL["text"],
                     insertbackground=PAL["text"], relief="flat", show=show, width=40,
                     highlightthickness=1, highlightbackground=PAL["border"],
                     highlightcolor=PAL["accent"]).grid(row=2 * r, column=1, sticky="ew",
                                                        ipady=4)
            RoundedButton(grid, text="Save", command=save, style="outline", height=30,
                          width=100, font=FONT_S).grid(row=2 * r, column=2, sticky="e",
                                                       padx=(10, 0))
            self.status[label] = tk.Label(grid, text="", font=FONT_XS, bg=PAL["card"],
                                          anchor="w")
            if label == "Document queue":
                continue     # its state is told on the Queue ARN line: no line of its own
            self.status[label].grid(row=2 * r + 1, column=1, sticky="w", pady=(1, 5))
        # Which kinds of request this PRISM takes (at least one), and how colleagues
        # reach whoever picked a request up - shown in the chat thread.
        row = 5
        tk.Label(grid, text="Your contact", font=FONT_S, bg=PAL["card"], fg=PAL["text"],
                 width=14, anchor="w").grid(row=row + 1, column=0, sticky="w")
        self.contact_var = tk.StringVar(value=settings["contact"])
        self.contact_entry = tk.Entry(
            grid, textvariable=self.contact_var, font=FONT, bg=PAL["field"], fg=PAL["text"],
            insertbackground=PAL["text"], relief="flat", width=40, highlightthickness=1,
            highlightbackground=PAL["border"], highlightcolor=PAL["accent"])
        self.contact_entry.grid(row=row + 1, column=1, sticky="ew", ipady=4)
        RoundedButton(grid, text="Save", command=self._save_contact, style="outline",
                      height=30, width=100, font=FONT_S).grid(row=row + 1, column=2,
                                                              sticky="e", padx=(10, 0))
        # What the chat will say is in a tooltip, not a line of its own: the dialog must
        # still fit a small screen.
        self.contact_status = tk.Label(grid, text="", font=FONT_XS, bg=PAL["card"])
        Tooltip(self.contact_entry, lambda: self.contact_status.cget("text"))

        # ---- the repositories: a working folder, then which clone is which ----
        self._section(inner, "Repositories")
        rgrid = tk.Frame(inner, bg=PAL["card"])
        rgrid.pack(fill="x")
        rgrid.columnconfigure(1, weight=1)
        tk.Label(rgrid, text="Working folder", font=FONT_S, bg=PAL["card"], fg=PAL["text"],
                 width=14, anchor="w").grid(row=0, column=0, sticky="w")
        start = settings["project_dir"] or getattr(getattr(app, "proj_var", None), "get",
                                                   lambda: "")()
        self.folder_var = tk.StringVar(value=start)
        tk.Entry(rgrid, textvariable=self.folder_var, font=_mono(), bg=PAL["field"],
                 fg=PAL["text"], insertbackground=PAL["text"], relief="flat", width=40,
                 highlightthickness=1, highlightbackground=PAL["border"],
                 highlightcolor=PAL["accent"]).grid(row=0, column=1, sticky="ew", ipady=4)
        RoundedButton(rgrid, text="Browse", command=self._browse, style="outline", height=30,
                      width=100, font=FONT_S).grid(row=0, column=2, sticky="e", padx=(10, 0))
        self.scan_lab = tk.Label(rgrid, text="", font=FONT_XS, bg=PAL["card"], anchor="w",
                                 justify="left", wraplength=400)
        self.scan_lab.grid(row=1, column=1, columnspan=2, sticky="w", pady=(1, 5))
        self.pickers = {}
        pick_row = tk.Frame(rgrid, bg=PAL["card"])
        pick_row.grid(row=2, column=1, columnspan=2, sticky="ew")
        pick_row.columnconfigure(0, weight=1, uniform="clone")
        pick_row.columnconfigure(1, weight=1, uniform="clone")
        tk.Label(rgrid, text="Clones", font=FONT_S, bg=PAL["card"], fg=PAL["text"],
                 width=14, anchor="w").grid(row=2, column=0, sticky="nw", pady=(2, 0))
        for col, (role, label) in enumerate((("BE", "Backend"), ("FE", "Frontend"))):
            box = tk.Frame(pick_row, bg=PAL["card"])
            box.grid(row=0, column=col, sticky="ew", padx=(0, 6) if col == 0 else (6, 0))
            tk.Label(box, text=label, font=FONT_XS, bg=PAL["card"], fg=PAL["muted"],
                     anchor="w").pack(anchor="w", pady=(0, 2))
            picker = Picker(box, title=f"SELECT {label.upper()} CLONE",
                            empty_label=f"Select {label.lower()} clone…",
                            group_key=lambda m: "", empty_hint="No clones found",
                            field_width=200)
            picker.pack(fill="x")
            self.pickers[role] = picker
        rrow = tk.Frame(rgrid, bg=PAL["card"])
        rrow.grid(row=3, column=1, columnspan=2, sticky="ew", pady=(8, 0))
        RoundedButton(rrow, text="Save repositories", command=self._save_repos,
                      style="outline", height=30, width=150, font=FONT_S).pack(side="right")
        self.repo_status = tk.Label(rrow, text="", font=FONT_XS, bg=PAL["card"], anchor="w",
                                    justify="left", wraplength=320)
        self.repo_status.pack(side="left", fill="x")

        # One line: which kinds of request to take (at least one), and whether to merge.
        opts = tk.Frame(inner, bg=PAL["card"])
        opts.pack(fill="x", pady=(10, 0))
        tk.Label(opts, text="Take", font=FONT_S, bg=PAL["card"], fg=PAL["text"],
                 anchor="w").pack(side="left", padx=(0, 10))
        self.accept_pr_var = tk.BooleanVar(value=settings["accept_pr"])
        self.accept_doc_var = tk.BooleanVar(value=settings["accept_doc"])
        take = (CheckRow(opts, "Pull requests", self.accept_pr_var,
                         on_change=lambda: self._toggle_accept("accept_pr")),
                CheckRow(opts, "Documents", self.accept_doc_var,
                         on_change=lambda: self._toggle_accept("accept_doc")))
        take[0].pack(side="left")
        take[1].pack(side="left", padx=(14, 0))
        for w in take:
            Tooltip(w, lambda: "Untick a kind and its requests are left for colleagues who "
                               "take it. A Document queue keeps the kinds apart, so you "
                               "never even receive the other one.")
        self.merge_var = tk.BooleanVar(value=settings["auto_merge"])
        merge_row = CheckRow(opts, "Merge approved PRs", self.merge_var,
                             on_change=self._toggle_merge)
        merge_row.pack(side="right")
        Tooltip(merge_row, lambda: "Merge approved pull requests from the queue (off: review "
                                   "only). A merge into main, master or another protected "
                                   "branch (Settings → Protected branches) always waits for you "
                                   "to approve it.")
        self.note = tk.Label(inner, text="", font=FONT_XS, bg=PAL["card"], fg=PAL["muted"],
                             anchor="w", justify="left", wraplength=560)
        self.note.pack(fill="x", pady=(6, 0))
        row = tk.Frame(inner, bg=PAL["card"])
        row.pack(fill="x", pady=(6, 0))
        RoundedButton(row, text="Close", height=32, width=100, font=FONT_B,
                      style="primary", command=self.destroy).pack(side="right")
        RoundedButton(row, text="Check access", height=32, width=130, font=FONT_B,
                      command=self._check_access).pack(side="right", padx=(0, 8))
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._scan(keep_saved=True)
        self.folder_var.trace_add("write", lambda *_a: self._scan_soon())
        self.refresh()
        self.update_idletasks()
        try:
            x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 3
        except Exception:  # noqa: BLE001
            x = y = 200
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.deiconify()

    @staticmethod
    def _section(parent, title):
        tk.Label(parent, text=title, font=FONT_B, bg=PAL["card"], fg=PAL["text"],
                 anchor="w").pack(fill="x", pady=(10, 4))

    def _on_destroy(self, event):
        if event.widget is self and self._scan_job is not None:
            try:
                self.after_cancel(self._scan_job)
            except Exception:  # noqa: BLE001
                pass
            self._scan_job = None

    def _say(self, text, tone="muted"):
        self.note.config(text=text, fg=PAL[tone])

    def _save_arn(self):
        arn = self.arn_var.get().strip()
        if arn:
            try:
                RQ.queue_url(arn)
            except ValueError as e:
                self._say(f"⚠ {e}", "bad")
                return
        CFG.set_queue(queue_arn=arn)
        self._check = ""
        self._say("")
        self.app._apply_queue_settings()

    def _save_doc_arn(self):
        arn = self.doc_arn_var.get().strip()
        if arn:
            try:
                RQ.queue_url(arn)
            except ValueError as e:
                self._say(f"⚠ Document queue: {e}", "bad")
                return
        CFG.set_queue(doc_queue_arn=arn)
        self._say("")
        self.app._apply_queue_settings()

    def _toggle_accept(self, key):
        """Read when a request is received: one already taken runs to the end."""
        var = self.accept_pr_var if key == "accept_pr" else self.accept_doc_var
        other = self.accept_doc_var if key == "accept_pr" else self.accept_pr_var
        if not var.get() and not other.get():
            var.set(True)          # at least one kind; to take none, untick the queue itself
            self._say("⚠ Keep at least one kind ticked. To take nothing, untick Take reviews "
                      "from the queue in Settings.", "bad")
            return
        CFG.set_queue(**{key: bool(var.get())})
        self._say("")
        self.app._apply_queue_settings()

    def _save_contact(self):
        CFG.set_queue(contact=CFG.clean_username(self.contact_var.get()))
        self.contact_var.set(CFG.get_queue()["contact"])
        self.app._apply_queue_settings()
        self.refresh()
        self._say("✓ Saved. " + self.contact_status.cget("text"), "good")
        return
        self.app._apply_queue_settings()
        self.refresh()

    def _save_key(self):
        try:
            RQ.set_key(self.key_var.get())
        except ValueError as e:
            self._say(f"⚠ {e}", "bad")
            return
        self.key_var.set("")
        self._say("")
        self.app._apply_queue_settings()

    # ----- repositories -----
    def _browse(self):
        """The platform's own folder chooser (Tk's as the fallback), off the UI thread."""
        if self._browsing:
            return
        start = self.folder_var.get().strip()

        def finish(path):
            self._browsing = False
            if path is None:
                path = filedialog.askdirectory(parent=self, title="Select the working folder",
                                               initialdir=start or None)
            if path and self.winfo_exists():
                self.folder_var.set(path)
        if not folderpicker.native_available():
            return finish(None)
        self._browsing = True
        box = {}
        worker = threading.Thread(
            target=lambda: box.update(path=folderpicker.pick_folder(
                "Select the working folder", start)), daemon=True)
        worker.start()

        def poll():
            if not self.winfo_exists():
                return
            if worker.is_alive():
                self.after(100, poll)
            else:
                finish(box.get("path"))
        self.after(100, poll)

    def _scan_soon(self):
        if self._scan_job is not None:
            self.after_cancel(self._scan_job)
        self._scan_job = self.after(400, self._scan)

    def _scan(self, keep_saved=False):
        """List the clones in the working folder in both pickers and suggest which is
        which. On opening, the saved choice wins when it is still there."""
        self._scan_job = None
        try:
            detected, suggested, hint, tone = queue_clone_plan(self.folder_var.get())
        except Exception as e:  # noqa: BLE001
            detected, suggested, hint, tone = [], {}, f"Could not scan the folder: {e}", "bad"
        self.detected = detected
        names = [n for n, _ in detected]
        chosen = dict(suggested)
        settings = CFG.get_queue()
        if keep_saved and settings["clones"]:
            by_path = {_same_path_key(p): n for n, p in detected}
            saved = {r: by_path.get(_same_path_key(p), "") for r, p in settings["clones"].items()}
            if any(saved.values()):
                chosen = {"BE": saved.get("BE", ""), "FE": saved.get("FE", "")}
        for role, picker in self.pickers.items():
            picker.set_models(([NO_CLONE] if names else []) + names)
            picker.set_custom(chosen.get(role) or (NO_CLONE if names else ""))
        self.scan_lab.config(text=hint, fg=PAL[tone])

    def _save_repos(self):
        folder = self.folder_var.get().strip()
        if not folder or not Path(native_path(folder)).is_dir():
            self._say("⚠ Choose the working folder first.", "bad")
            return
        clones, error = queue_clones(self.detected, self.pickers["BE"].get(),
                                     self.pickers["FE"].get())
        if error:
            self._say(f"⚠ {error}", "bad")
            return
        CFG.set_queue(project_dir=folder, clones=clones)
        self.app._apply_queue_settings()
        self._say("✓ Repositories saved. New requests from the queue run in them.", "good")
        self.refresh()

    def _toggle_merge(self):
        # Read when a request is taken: requests already running keep what they had.
        CFG.set_queue(auto_merge=bool(self.merge_var.get()))
        self.app._apply_queue_settings()

    def _check_access(self):
        """Prove this machine's AWS sign-in may read the queue. Off the UI thread."""
        try:
            url, region = RQ.queue_url(CFG.get_queue()["queue_arn"])
        except ValueError as e:
            self._say(f"⚠ {e}", "bad")
            return
        self._say("Checking access…")

        def work():
            try:
                n = RQ.SqsCli().check(url, region)
                self._check = f"✓ Access OK - {n} request{'' if n == 1 else 's'} waiting."
            except Exception as e:  # noqa: BLE001
                self._check = f"⚠ No access: {str(e)[:200]}"
        threading.Thread(target=work, daemon=True).start()

    def refresh(self):
        """Statuses from the saved settings. Also called by the app's pump (UI thread),
        so it never touches what is being typed or picked."""
        settings, key = CFG.get_queue(), RQ.get_key()
        arn_ok = bool(settings["queue_arn"])
        self.status["Queue ARN"].config(
            text=("✓ Saved · " + ("pull requests; documents use the Document queue"
                                  if settings["doc_queue_arn"] else
                                  "pull requests and documents (Document queue: optional)"))
            if arn_ok else "Not set",
            fg=PAL["good"] if arn_ok else PAL["muted"])
        self.contact_status.config(
            text=("Chat shows: picked up by "
                  + RQ.reviewer_label(RQ.reviewer_identity(settings)))[:90])
        bad = RQ.key_problem(key)
        self.status["Signing key"].config(
            text=("Not set" if not key else "Too short" if bad
                  else f"✓ Saved · key id {RQ.key_id(key)}"),
            fg=PAL["muted"] if not key else PAL["bad"] if bad else PAL["good"])
        clones = settings["clones"]
        self.repo_status.config(
            text=("✓ Saved · " + "  ·  ".join(f"{RQ.TARGET_LABELS[t]}: {Path(clones[t]).name}"
                                               for t in RQ.TARGETS if t in clones))
            if clones and settings["project_dir"] else "Not saved yet",
            fg=PAL["good"] if clones else PAL["muted"])
        if self._check:
            self._say(self._check, "good" if self._check.startswith("✓") else "bad")
            self._check = ""


class NotificationsPanel(tk.Frame):
    """Settings → Notifications, a card on the page (it used to be a dialog of its own):
    PRISM's desktop notifications on or off, and the tone for each event that makes one
    (tones.py). Every change is saved at once."""

    EVENTS = (("picked_up_tone", "Request picked up",
               "A review request taken from the review queue, or a job started from the "
               "command line."),
              ("input_tone", "Job needs your input",
               "An approval to merge, a merge conflict or a question from the reviewer."),
              ("received_tone", "Requested job arrived",
               "The details of a job you asked a teammate for."))

    def __init__(self, parent):
        super().__init__(parent, bg=PAL["card"])
        settings = CFG.get_notifications()
        inner = self
        tk.Label(inner, text="Notifications", font=FONT_B, bg=PAL["card"], fg=PAL["text"],
                 anchor="w").pack(fill="x")
        tk.Label(inner, text="PRISM tells you on the desktop when a review request is picked "
                             "up, when a job needs your input and when a job you requested "
                             "arrives, each with a short tone of its own. Turned off, PRISM shows no notification and plays no "
                             "tone; jobs still wait in PRISM for your answer.",
                 font=FONT_XS, bg=PAL["card"], fg=PAL["muted"], justify="left", anchor="w",
                 wraplength=800).pack(fill="x", pady=(0, 6))
        top = tk.Frame(inner, bg=PAL["card"])
        top.pack(fill="x")
        self.enabled_var = tk.BooleanVar(value=settings["enabled"])
        CheckRow(top, "Show desktop notifications from PRISM", self.enabled_var,
                 on_change=self._toggle).pack(side="left")
        self.test_btn = RoundedButton(top, text="Send a test", height=26, width=110,
                                      font=FONT_S, style="outline", command=self._test)
        self.test_btn.pack(side="right")
        grid = tk.Frame(inner, bg=PAL["card"])
        grid.pack(fill="x", pady=(4, 0))
        grid.columnconfigure(3, weight=1)
        choices = [(k, TN.LABELS[k]) for k in TN.CHOICES]
        self.pickers = {}
        for r, (key, label, what) in enumerate(self.EVENTS):
            tk.Label(grid, text=label, font=FONT_S, bg=PAL["card"], fg=PAL["text"],
                     width=18, anchor="w").grid(row=r, column=0, sticky="w", pady=(4, 0))
            picker = ChoicePicker(grid, choices, title=label.upper() + " - TONE",
                                  field_width=170,
                                  on_change=lambda k, key=key: self._save_tone(key, k))
            picker.set(settings[key])
            picker.grid(row=r, column=1, sticky="w", pady=(4, 0))
            play = tk.Label(grid, text="▶  Play", font=FONT_S, bg=PAL["card"],
                            fg=PAL["accent_text"], cursor="hand2", padx=10)
            play.grid(row=r, column=2, sticky="w", pady=(4, 0))
            play.bind("<Button-1>", lambda _e, p=picker: self._play(p.get()))
            tk.Label(grid, text=what, font=FONT_XS, bg=PAL["card"], fg=PAL["muted"],
                     anchor="w", justify="left").grid(row=r, column=3, sticky="w",
                                                      pady=(4, 0))
            self.pickers[key] = picker
        self.note = tk.Label(inner, text="", font=FONT_XS, bg=PAL["card"], fg=PAL["muted"],
                             anchor="w", justify="left", wraplength=860)
        self.note.pack(fill="x", pady=(6, 0))
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._refresh()

    def close_pickers(self):
        for picker in self.pickers.values():
            picker.close()

    def _on_destroy(self, event):
        if event.widget is self:
            for picker in self.pickers.values():
                picker.close()

    def _say(self, text, tone="muted"):
        self.note.config(text=text, fg=PAL[tone])

    def _refresh(self):
        on = bool(self.enabled_var.get())
        for picker in self.pickers.values():
            picker.field.set_enabled(on)
        self.test_btn.set_enabled(on)

    def _toggle(self):
        CFG.set_notifications(enabled=bool(self.enabled_var.get()))
        self._refresh()
        self._say("✓ Saved. " + ("PRISM's desktop notifications are on."
                                 if self.enabled_var.get() else
                                 "PRISM is silent on the desktop."), "good")

    def _save_tone(self, key, tone):
        tone = TN.normalise(tone, CFG.NOTIFY_DEFAULTS[key])
        CFG.set_notifications(**{key: tone})
        self._say(f"✓ Saved: {TN.LABELS[tone]}.", "good")
        self._play(tone)

    def _play(self, tone):
        """Play a tone off the UI thread (its first play writes the file)."""
        if tone and tone != TN.NONE:
            threading.Thread(target=TN.preview, args=(tone,), daemon=True,
                             name="prism-tone-preview").start()

    def _test(self):
        """Show a notification the way a picked-up request does, tone included."""
        if not DN.enabled():
            self._say("Notifications are off.", "muted")
            return
        TN._last_played[0] = 0.0          # a test always sounds, even right after ▶ Play
        shown = DN.alert(DN.EVENT_PICKED_UP, "PRISM test notification",
                         "This is how PRISM tells you a review request was picked up.")
        self._say("✓ Sent. If nothing appeared, check that this system allows "
                  "notifications from PRISM." if shown else
                  "⚠ This system offers no way to show a notification.",
                  "good" if shown else "warn")


class JiraDialog(tk.Toplevel):
    """Settings → Jira → Set up…: where Jira is and the token PRISM reads it with.

    PRISM only ever reads from Jira (jiraread.py issues GET requests and nothing else);
    a token of an account that can only browse the project is all it needs.
    """

    def __init__(self, parent, on_saved=None):
        super().__init__(parent)
        self.withdraw()
        self.title("Jira")
        self.configure(bg=PAL["page"])
        self.resizable(False, False)
        self.transient(parent)
        self._on_saved = on_saved or (lambda: None)
        self._result = None
        s = JIRA.get_settings()
        card = RoundedCard(self, outline_key="accent")
        card.pack(fill="both", expand=True, padx=10, pady=10)
        inner = card.inner
        inner.config(padx=18, pady=14)
        tk.Label(inner, text="Jira (read-only)", font=(_FAMILY, _pt(12), "bold"),
                 bg=PAL["card"], fg=PAL["text"], anchor="w").pack(fill="x", pady=(0, 4))
        tk.Label(inner, text="A document review can be checked against Jira tickets: give "
                             "their IDs next to Requirements. PRISM reads each ticket before "
                             "the review and never writes to Jira. Jira Cloud: your email and "
                             "an API token. Server / Data Center: leave the email empty and "
                             "use a personal access token.",
                 font=FONT_S, bg=PAL["card"], fg=PAL["muted"], justify="left", anchor="w",
                 wraplength=520).pack(fill="x")
        grid = tk.Frame(inner, bg=PAL["card"])
        grid.pack(fill="x", pady=(12, 0))
        grid.columnconfigure(1, weight=1)
        self.url_var = tk.StringVar(value=s["url"])
        self.email_var = tk.StringVar(value=s["email"])
        self.token_var = tk.StringVar(value="")     # a secret: never shown once saved
        for r, (label, var, show) in enumerate((("Address", self.url_var, ""),
                                                ("Email (Cloud)", self.email_var, ""),
                                                ("Token", self.token_var, "•"))):
            tk.Label(grid, text=label, font=FONT_S, bg=PAL["card"], fg=PAL["text"],
                     width=14, anchor="w").grid(row=r, column=0, sticky="w", pady=3)
            tk.Entry(grid, textvariable=var, font=FONT, bg=PAL["field"], fg=PAL["text"],
                     insertbackground=PAL["text"], relief="flat", show=show, width=42,
                     highlightthickness=1, highlightbackground=PAL["border"],
                     highlightcolor=PAL["accent"]).grid(row=r, column=1, sticky="ew",
                                                        ipady=4, pady=3)
        self.token_status = tk.Label(grid, text="", font=FONT_XS, bg=PAL["card"], anchor="w")
        self.token_status.grid(row=3, column=1, sticky="w")
        self.note = tk.Label(inner, text="", font=FONT_XS, bg=PAL["card"], fg=PAL["muted"],
                             anchor="w", justify="left", wraplength=520)
        self.note.pack(fill="x", pady=(8, 0))
        row = tk.Frame(inner, bg=PAL["card"])
        row.pack(fill="x", pady=(8, 0))
        RoundedButton(row, text="Close", height=32, width=100, font=FONT_B,
                      style="primary", command=self.destroy).pack(side="right")
        RoundedButton(row, text="Check access", height=32, width=130, font=FONT_B,
                      command=self._check).pack(side="right", padx=(0, 8))
        RoundedButton(row, text="Save", height=32, width=100, font=FONT_B,
                      command=self._save).pack(side="right", padx=(0, 8))
        self.bind("<Escape>", lambda _e: self.destroy())
        self._refresh()
        self.update_idletasks()
        try:
            x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 3
        except Exception:  # noqa: BLE001
            x = y = 200
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.deiconify()

    def _say(self, text, tone="muted"):
        self.note.config(text=text, fg=PAL[tone])

    def _refresh(self):
        token = JIRA.get_token()
        self.token_status.config(text=f"✓ Saved ({GL.mask(token)})" if token else "Not set",
                                 fg=PAL["good"] if token else PAL["muted"])

    def _save(self):
        try:
            JIRA.set_settings(url=self.url_var.get(), email=self.email_var.get())
        except ValueError as e:
            self._say(f"⚠ {e}", "bad")
            return
        if self.token_var.get().strip():
            JIRA.set_token(self.token_var.get())
            self.token_var.set("")
        self.url_var.set(JIRA.get_settings()["url"])
        self._refresh()
        self._on_saved()
        self._say("✓ Saved.", "good")

    def _check(self):
        """Sign in and read who the token is - off the UI thread."""
        try:
            client = JIRA.JiraClient.from_settings()
        except JIRA.JiraError as e:
            self._say(f"⚠ {e}", "bad")
            return
        self._say("Checking…")
        box = {}

        def work():
            try:
                box["ok"] = f"✓ Signed in as {client.myself()}. PRISM can read tickets."
            except Exception as e:  # noqa: BLE001
                box["bad"] = f"⚠ {e}"
        worker = threading.Thread(target=work, daemon=True)
        worker.start()

        def poll():
            if not self.winfo_exists():
                return
            if worker.is_alive():
                self.after(150, poll)
            elif "ok" in box:
                self._say(box["ok"], "good")
            else:
                self._say(box.get("bad", "⚠ No answer."), "bad")
        self.after(150, poll)


class GDocsDialog(tk.Toplevel):
    """Settings → Google Docs…: the sign-in app and the Google account PRISM reads with.

    Read-only: PRISM asks Google for documents.readonly and nothing that can write, and
    refuses a sign-in that comes back with more (gdocs.py). The sign-in itself happens
    in the browser; this window waits for it off the UI thread.
    """

    def __init__(self, parent, on_saved=None):
        super().__init__(parent)
        self.withdraw()
        self.title("Google Docs")
        self.configure(bg=PAL["page"])
        self.resizable(False, False)
        self.transient(parent)
        self._on_saved = on_saved or (lambda: None)
        self._flow = None
        s = GDOCS.get_settings()
        card = RoundedCard(self, outline_key="accent")
        card.pack(fill="both", expand=True, padx=10, pady=10)
        inner = card.inner
        inner.config(padx=18, pady=14)
        tk.Label(inner, text="Google Docs (read-only)", font=(_FAMILY, _pt(12), "bold"),
                 bg=PAL["card"], fg=PAL["text"], anchor="w").pack(fill="x", pady=(0, 4))
        tk.Label(inner, text="A document review can be checked against requirements in "
                             "Google Docs: give their links next to Requirements, or a "
                             "\"Google Docs:\" line in a queued request. PRISM signs in as "
                             "you, can only read the documents you can open, and never "
                             "writes to Google Docs or Drive.\n\n"
                             "1. Load the sign-in app's client file (a Desktop app OAuth "
                             "client from your team's Google Cloud project, with the Google "
                             "Docs API turned on - no billing needed).\n"
                             "2. Enter your Google email and sign in in the browser. The "
                             "account you sign in with must be that email.",
                 font=FONT_S, bg=PAL["card"], fg=PAL["muted"], justify="left", anchor="w",
                 wraplength=520).pack(fill="x")
        grid = tk.Frame(inner, bg=PAL["card"])
        grid.pack(fill="x", pady=(12, 0))
        grid.columnconfigure(1, weight=1)
        tk.Label(grid, text="Sign-in app", font=FONT_S, bg=PAL["card"], fg=PAL["text"],
                 width=14, anchor="w").grid(row=0, column=0, sticky="w", pady=3)
        self.client_status = tk.Label(grid, text="", font=FONT_XS, bg=PAL["card"], anchor="w")
        self.client_status.grid(row=0, column=1, sticky="w", pady=3)
        RoundedButton(grid, text="Load client file…", height=28, width=140, font=FONT_S,
                      command=self._load_client).grid(row=0, column=2, padx=(8, 0), pady=3)
        tk.Label(grid, text="Google email", font=FONT_S, bg=PAL["card"], fg=PAL["text"],
                 width=14, anchor="w").grid(row=1, column=0, sticky="w", pady=3)
        self.email_var = tk.StringVar(value=s["email"] or s["signed_in_as"])
        email = tk.Entry(grid, textvariable=self.email_var, font=FONT, bg=PAL["field"],
                         fg=PAL["text"], insertbackground=PAL["text"], relief="flat",
                         width=42, highlightthickness=1, highlightbackground=PAL["border"],
                         highlightcolor=PAL["accent"])
        email.grid(row=1, column=1, columnspan=2, sticky="ew", ipady=4, pady=3)
        email.bind("<Return>", lambda _e: self._sign_in())
        self.sign_status = tk.Label(grid, text="", font=FONT_XS, bg=PAL["card"], anchor="w")
        self.sign_status.grid(row=2, column=1, columnspan=2, sticky="w")
        self.note = tk.Label(inner, text="", font=FONT_XS, bg=PAL["card"], fg=PAL["muted"],
                             anchor="w", justify="left", wraplength=520)
        self.note.pack(fill="x", pady=(8, 0))
        row = tk.Frame(inner, bg=PAL["card"])
        row.pack(fill="x", pady=(8, 0))
        RoundedButton(row, text="Close", height=32, width=100, font=FONT_B,
                      style="primary", command=self._close).pack(side="right")
        RoundedButton(row, text="Check access", height=32, width=130, font=FONT_B,
                      command=self._check).pack(side="right", padx=(0, 8))
        self.sign_btn = RoundedButton(row, text="Sign in", height=32, width=110, font=FONT_B,
                                      command=self._sign_in)
        self.sign_btn.pack(side="right", padx=(0, 8))
        RoundedButton(row, text="Sign out", height=32, width=100, font=FONT_B,
                      command=self._sign_out).pack(side="left")
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda _e: self._close())
        self._refresh()
        self.update_idletasks()
        try:
            x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 3
        except Exception:  # noqa: BLE001
            x = y = 200
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.deiconify()

    def _say(self, text, tone="muted"):
        self.note.config(text=text, fg=PAL[tone])

    def _refresh(self):
        s = GDOCS.get_settings()
        self.client_status.config(
            text=f"✓ Loaded ({s['client_id'][:12]}…)" if s["client_id"] else "Not loaded",
            fg=PAL["good"] if s["client_id"] else PAL["muted"])
        why = GDOCS.problem(s)
        self.sign_status.config(
            text=(f"✓ Signed in as {s['signed_in_as']} (read-only)" if not why
                  else ("Not signed in" if s["client_id"] and not s["signed_in_as"]
                        else (why if s["signed_in_as"] else ""))),
            fg=PAL["good"] if not why else PAL["muted"])
        self._on_saved()

    def _load_client(self):
        path = filedialog.askopenfilename(
            parent=self, title="The sign-in app's client file (client_secret_….json)",
            filetypes=(("Google OAuth client", "*.json"), ("All files", "*")))
        if not path:
            return
        try:
            GDOCS.set_client(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            self._say(f"⚠ {e}", "bad")
            return
        self._refresh()
        self._say("✓ Sign-in app loaded. Now enter your Google email and sign in.", "good")

    def _sign_in(self):
        if self._flow:
            self._flow.cancel()
            return
        try:
            GDOCS.set_email(self.email_var.get())
            flow = GDOCS.SignIn(self.email_var.get())
        except (ValueError, GDOCS.GDocsError) as e:
            self._say(f"⚠ {e}", "bad")
            return
        self._flow = flow
        self.sign_btn.set_text("Cancel")
        self._say("Waiting for you to sign in in the browser…")
        box = {}

        def work():
            try:
                box["ok"] = flow.run()
            except Exception as e:  # noqa: BLE001
                box["bad"] = str(e)
        worker = threading.Thread(target=work, daemon=True)
        worker.start()

        def poll():
            if not self.winfo_exists():
                return
            if worker.is_alive():
                if flow.url and not box.get("shown"):
                    box["shown"] = True
                    self._say("Waiting for you to sign in in the browser… If it did not "
                              "open, copy this address into it:\n" + flow.url)
                self.after(200, poll)
                return
            self._flow = None
            self.sign_btn.set_text("Sign in")
            self._refresh()
            if "ok" in box:
                self.email_var.set(box["ok"])
                self._say(f"✓ Signed in as {box['ok']}. PRISM can read your Google Docs "
                          f"(read-only).", "good")
            else:
                self._say(f"⚠ {box.get('bad', 'Not signed in.')}", "bad")
        self.after(200, poll)

    def _check(self):
        why = GDOCS.problem()
        if why:
            self._say(f"⚠ {why}", "bad")
            return
        self._say("Checking…")
        box = {}

        def work():
            try:
                box["ok"] = f"✓ Signed in as {GDOCS.check()}. PRISM can read Google Docs."
            except Exception as e:  # noqa: BLE001
                box["bad"] = f"⚠ {e}"
        worker = threading.Thread(target=work, daemon=True)
        worker.start()

        def poll():
            if not self.winfo_exists():
                return
            if worker.is_alive():
                self.after(150, poll)
            elif "ok" in box:
                self._say(box["ok"], "good")
            else:
                self._say(box.get("bad", "⚠ No answer."), "bad")
        self.after(150, poll)

    def _sign_out(self):
        if self._flow:
            self._flow.cancel()
        GDOCS.sign_out(background=True)     # forgotten now; withdrawn at Google meanwhile
        self._refresh()
        self._say("Signed out: PRISM's Google access is withdrawn.", "good")

    def _close(self):
        if self._flow:
            self._flow.cancel()
        self.destroy()


def ask_confirm(parent, title, message, confirm="Continue", cancel="Cancel",
                tone="warn"):
    """Themed yes/no. Returns True only on the explicit confirm button."""
    return Dialog(parent, title, message, confirm=confirm, cancel=cancel,
                  tone=tone).result


def show_warning(parent, title, message):
    """Themed acknowledgement, replacing messagebox.showwarning."""
    Dialog(parent, title, message, confirm=None, cancel="OK", tone="warn")


def show_info(parent, title, message):
    """Themed note: something done, nothing wrong."""
    Dialog(parent, title, message, confirm=None, cancel="OK", tone="accent")


class ThinScrollbar(tk.Canvas):
    """Slim scrollbar drawn in the app's palette.

    Tk's own scrollbar is rendered natively on macOS and ignores colour
    options, so it appeared as a bright strip down the side of the dark
    console. Everything else in this UI is hand-drawn already; this keeps the
    one remaining native control from standing out.

    Implements the standard scrollbar protocol - set(first, last) as the
    widget's yscrollcommand, and calls command("moveto", f) on drag - so it is
    a drop-in for tk.Scrollbar.
    """

    def __init__(self, parent, command, width=10, bg_key="log_bg"):
        super().__init__(parent, width=width, highlightthickness=0, bd=0,
                         bg=PAL[bg_key])
        self._command = command
        self._bg_key = bg_key
        self._first, self._last = 0.0, 1.0
        self._grab = None
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_grab", None))
        self.bind("<Enter>", lambda _e: self._draw(hover=True))
        self.bind("<Leave>", lambda _e: self._draw())

    def set(self, first, last):
        self._first, self._last = float(first), float(last)
        self._draw()

    def get(self):
        return self._first, self._last

    def _span(self):
        h = self.winfo_height()
        top = self._first * h
        bottom = self._last * h
        if bottom - top < 24:               # keep a grabbable thumb
            mid = (top + bottom) / 2
            top, bottom = mid - 12, mid + 12
        return max(0, top), min(h, bottom)

    def _draw(self, hover=False):
        self.delete("all")
        self.config(bg=PAL[self._bg_key])
        h = self.winfo_height()
        w = self.winfo_width()
        if h <= 4 or w <= 2:
            return
        if self._first <= 0.0 and self._last >= 1.0:
            return                          # nothing to scroll: draw nothing
        top, bottom = self._span()
        _rr(self, 2, top, w - 2, bottom, (w - 4) // 2,
            PAL["accent"] if hover else PAL["border"], None)

    def _press(self, e):
        top, bottom = self._span()
        if top <= e.y <= bottom:
            self._grab = e.y - top          # drag from where it was grabbed
        else:
            self._grab = (bottom - top) / 2
            self._move(e.y)

    def _drag(self, e):
        if self._grab is not None:
            self._move(e.y)

    def _move(self, y):
        h = max(1, self.winfo_height())
        span = self._last - self._first
        frac = (y - (self._grab or 0)) / h
        frac = max(0.0, min(1.0 - span, frac))
        try:
            self._command("moveto", frac)
        except Exception:  # noqa: BLE001
            pass


class ScrollFrame(tk.Frame):
    """Scrollable container in pure Tk (canvas + inner frame + scrollbar).

    Extracted from Picker.open(), which has used this shape for its popup all
    along. The wheel reaches it through PrismApp._route_wheel, wherever the pointer is
    inside it: on Linux a wheel event goes to the widget under the pointer - a row's
    label or button, not the canvas - so a binding on the canvas alone scrolled only
    over the gaps between rows and the list seemed to freeze.
    """

    def __init__(self, parent, bg_key="page"):
        super().__init__(parent, bg=PAL[bg_key])
        self._bg = bg_key
        # A fixed step in pixels: the default (a tenth of the visible height) makes the
        # wheel jump a different distance on every window size.
        self.canvas = tk.Canvas(self, bg=PAL[bg_key], highlightthickness=0, bd=0,
                                yscrollincrement=20)
        self.scroll = ThinScrollbar(self, command=self.canvas.yview, bg_key=bg_key)
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=PAL[bg_key])
        # Hidden until the canvas is first on screen: Tk maps a canvas's embedded
        # window - and every widget in it - even while the canvas itself is hidden, so
        # a form on a screen not yet shown cost a window-system map per widget at start.
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw",
                                              state="hidden")
        self.canvas.bind("<Configure>",
                         lambda e: self.canvas.itemconfig(self._win, width=e.width))
        self.canvas.bind("<Map>", self._shown, add="+")
        self.inner.bind("<Configure>", self._resized)
        self._wheel_target = self._wheel

    def _shown(self, _e=None):
        if self.canvas.itemcget(self._win, "state") == "hidden":
            self.canvas.itemconfig(self._win, state="normal")
            self.after_idle(self.resize_content)

    def resize_content(self):
        """Apply the inner frame's width and refresh the scroll region.

        Same deferred-<Configure> problem as RoundedCard: without this the
        content is one pixel wide after a re-map, which is why the empty-state
        text appeared only once some later event forced a repaint.
        """
        w = self.canvas.winfo_width()
        if w > 4:
            self.canvas.itemconfig(self._win, width=w)
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _resized(self, _e):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        # Only show the scrollbar when there is something to scroll.
        need = self.inner.winfo_reqheight() > self.canvas.winfo_height()
        if need and not self.scroll.winfo_manager():
            self.scroll.pack(side="right", fill="y")
        elif not need and self.scroll.winfo_manager():
            self.scroll.pack_forget()

    def _wheel(self, e):
        # Nothing to scroll (the content fits): leave the view where it is, or the
        # content would drift up by a step and back.
        if self.canvas.yview() == (0.0, 1.0):
            return
        self.canvas.yview_scroll(wheel_step(e) * 3, "units")


class ProjectRow(RoundedCard):
    """One project in the projects list: its name, layout and repositories, its
    instruction files and how many jobs it has. A click opens its jobs."""

    def __init__(self, parent, project, total, active, on_open, on_edit, current=False):
        super().__init__(parent)
        inner = self.inner
        inner.config(padx=12, pady=8)
        inner.columnconfigure(1, weight=1)
        dot = tk.Canvas(inner, width=14, height=14, highlightthickness=0, bd=0,
                        bg=PAL["card"])
        dot.create_oval(2, 2, 12, 12, fill=PAL["accent" if current else "border"],
                        outline="")
        dot.grid(row=0, column=0, rowspan=2, padx=(0, 10))
        title = tk.Label(inner, text=project["name"], font=FONT_B, bg=PAL["card"],
                         fg=PAL["text"], anchor="w", cursor="hand2")
        title.grid(row=0, column=1, sticky="w")
        files = project["instruction_files"]
        shown = ", ".join(files[:4]) + (f" +{len(files) - 4}" if len(files) > 4 else "")
        sub = tk.Label(inner, text=f"{PJ.summary(project)}  ·  instruction files: "
                                   f"{shown or 'none'}",
                       font=FONT_XS, bg=PAL["card"], fg=PAL["muted"], anchor="w",
                       cursor="hand2")
        sub.grid(row=1, column=1, sticky="w")
        jobs = _plural(total, "job") + (f" · {active} running" if active else "")
        tk.Label(inner, text=jobs, font=FONT_S, bg=PAL["card"], fg=PAL["muted"],
                 anchor="e").grid(row=0, column=2, rowspan=2, padx=(10, 10))
        RoundedButton(inner, text="Edit", style="outline", height=26, width=70,
                      font=FONT_XS, command=lambda: on_edit(project)).grid(
            row=0, column=3, rowspan=2)
        for w in (inner, title, sub, dot):
            w.bind("<Button-1>", lambda _e: on_open(project["id"]))


class JobRow(RoundedCard):
    """One line in the jobs list: status, target, verdict, impact, actions."""

    def __init__(self, parent, job, on_open, on_stop, on_remove, on_retry):
        super().__init__(parent)
        self.job = job
        self._on_stop = on_stop
        self._on_retry = on_retry
        inner = self.inner
        inner.config(padx=12, pady=7)
        inner.columnconfigure(1, weight=1)

        self.dot = tk.Canvas(inner, width=14, height=14, highlightthickness=0,
                             bd=0, bg=PAL["card"])
        self.dot.grid(row=0, column=0, rowspan=2, padx=(0, 10))

        self.title = tk.Label(inner, text=job.label, font=FONT_B, bg=PAL["card"],
                              fg=PAL["text"], anchor="w", cursor="hand2")
        self.title.grid(row=0, column=1, sticky="w")
        self.sub = tk.Label(inner, text="", font=FONT_XS, bg=PAL["card"],
                            fg=PAL["muted"], anchor="w", cursor="hand2")
        self.sub.grid(row=1, column=1, sticky="w")

        self.verdict = tk.Label(inner, text="-", font=FONT_S, bg=PAL["card"],
                                fg=PAL["muted"], anchor="w", width=24)
        self.verdict.grid(row=0, column=2, rowspan=2, sticky="w", padx=(10, 6))
        self.impact = tk.Label(inner, text="", font=FONT_S, bg=PAL["card"],
                               fg=PAL["muted"], anchor="w", width=9)
        self.impact.grid(row=0, column=3, rowspan=2, sticky="w", padx=(0, 8))
        self.tokens_lbl = tk.Label(inner, text="", font=FONT_S, bg=PAL["card"],
                                   fg=PAL["muted"], anchor="w", width=9)
        self.tokens_lbl.grid(row=0, column=4, rowspan=2, sticky="w", padx=(0, 8))

        # One button slot, two meanings: "Stop" while the job is active,
        # "↻ Retry" once it's finished - set per-refresh() below rather than
        # adding a second button that would crowd an already-compact row.
        self.stop_btn = RoundedButton(inner, text="Stop", style="outline",
                                      height=26, width=76, font=FONT_XS,
                                      command=lambda: self._on_stop(job.id))
        self.stop_btn.grid(row=0, column=5, rowspan=2, padx=(0, 6))
        self.del_btn = RoundedButton(inner, text="✕", style="ghost", height=26,
                                     width=30, font=FONT_XS,
                                     command=lambda: on_remove(job.id))
        self.del_btn.grid(row=0, column=6, rowspan=2)

        for w in (inner, self.title, self.sub):
            w.bind("<Button-1>", lambda _e: on_open(job.id))
        self.refresh()

    def tick(self, frame):
        """Animate the dot only.

        This used to call refresh(), reconfiguring every label in the row 12
        times a second for a change confined to one 14px canvas - visible as
        flicker on platforms that repaint eagerly.
        """
        if not getattr(self, "_spin", False):
            return
        self._frame = frame
        self.dot.delete("all")
        _spinner(self.dot, 7, 7, 5, frame, PAL[self._dot_colour])

    def refresh(self):
        """Bring the row up to date with its job - and touch nothing when nothing on it
        changed. This runs on every job event (a token count included, several a
        second while a review runs) and on a timer; reconfiguring every label and
        redrawing the dot and buttons each time is what made the list flash on Linux."""
        job = self.job
        colour = {J.RUNNING: "accent", J.NEEDS_INPUT: "warn", J.QUEUED: "muted",
                  J.STOPPING: "warn", J.STOPPED: "muted", J.ERROR: "bad",
                  J.DONE: "good"}.get(job.status, "muted")
        label = {J.NEEDS_INPUT: "Needs input", J.QUEUED: "Queued",
                 J.RUNNING: "Running…", J.STOPPING: "Stopping…",
                 J.STOPPED: "Stopped", J.ERROR: "Error",
                 J.DONE: "Finished"}.get(job.status, job.status)
        if job.status == J.DONE and (job.result or {}).get("merged") is True:
            label = "Merged ✓"
        elif job.status == J.DONE and (job.result or {}).get("pushed") is True:
            label = "Pushed ✓"
        elif job.status == J.DONE and (job.result or {}).get("committed") is True:
            label = "Committed ✓"
        sub = "  ·  ".join(filter(None, [
            label, f"job ID {job.job_id}", job.branches,
            f"by {job.author}" if job.author else "", job.spec.summary_bits(),
            job.executed_ago()]))
        total = (job.tokens or {}).get("total")
        spin = job.status in (J.RUNNING, J.STOPPING)
        state = (job.status, colour, PAL["card"], PAL[colour], job.label, sub,
                 job.verdict_raw, job.verdict_key, job.impact, total,
                 job.is_terminal, job.is_active)
        if state == getattr(self, "_state", None):
            return
        old = getattr(self, "_state", None) or (None,) * len(state)
        self._state = state
        # Spin only while genuinely working - a job waiting on the user is not
        # making progress and should not pretend to be.
        self._spin = spin
        self._dot_colour = colour
        if old[:4] != state[:4]:
            self.dot.delete("all")
            self.dot.config(bg=PAL["card"])
            if spin:
                _spinner(self.dot, 7, 7, 5, getattr(self, "_frame", 0), PAL[colour])
            else:
                self.dot.create_oval(3, 3, 12, 12, fill=PAL[colour], outline="")
        # The label can change on a retry (another reviewer role names a new one).
        if old[4] != job.label:
            self.title.config(text=job.label)
        if old[5] != sub:
            self.sub.config(text=sub)
        if job.verdict_raw and old[6:8] != state[6:8]:
            self.verdict.config(text=job.verdict_raw[:26],
                                fg=PAL[_verdict_colour(job.verdict_key)])
        # Same treatment as the detail card: score plus a severity icon. The
        # agent's reason is a free-text clause and would be truncated to noise.
        if old[8] != job.impact or old[2] != state[2]:
            m = _IMPACT_RE.search(job.impact or "")
            if m:
                icon, icolour = _impact_style(m.group(1), m.group(2))
                self.impact.config(text=f"{icon} {m.group(1)}/{m.group(2)}".strip(),
                                   fg=PAL[icolour])
            else:
                self.impact.config(text="", fg=PAL["muted"])
        if old[9] != total:
            self.tokens_lbl.config(text=f"⛃ {_format_tokens(total)}" if total else "")
        if old[10:12] != state[10:12] or old[2] != state[2]:
            if job.is_terminal:
                self.stop_btn.set_text("↻ Retry")
                self.stop_btn.set_command(lambda: self._on_retry(job.id))
                self.stop_btn.set_enabled(True)
            else:
                self.stop_btn.set_text("Stop")
                self.stop_btn.set_command(lambda: self._on_stop(job.id))
                self.stop_btn.set_enabled(job.is_active)
            self.del_btn.set_enabled(True)


class IconCanvas(tk.Canvas):
    """A Material icon (materialicons.py) drawn at `size` pixels in a theme colour.

    Repainted from `_draw`, which `_repaint` calls on every screen change, so it follows
    the theme like the cards around it."""

    def __init__(self, parent, name, size=16, fg_key="muted", bg_key="card"):
        super().__init__(parent, width=size, height=size, bd=0, highlightthickness=0,
                         bg=PAL[bg_key])
        self.name, self.size, self._fg_key, self._bg_key = name, size, fg_key, bg_key
        self._draw()

    def _draw(self):
        self.delete("all")
        self.config(bg=PAL[self._bg_key])
        colour, k = PAL[self._fg_key], self.size / MI.GRID
        width = max(1.3, 1.6 * k)
        for kind, pts, filled in MI.shapes(self.name):
            xy = [c * k for p in pts for c in p]
            fill = colour if filled else ""
            if kind == "line":
                self.create_line(*xy, fill=colour, width=width, capstyle="round",
                                 joinstyle="round")
            elif kind == "poly":
                self.create_polygon(*xy, fill=fill, outline=colour, width=width,
                                    joinstyle="round")
            elif kind == "oval":
                self.create_oval(*xy, fill=fill, outline=colour, width=width)
            elif kind == "arc":
                self.create_arc(*xy, start=0, extent=180, style="chord", fill=fill,
                                outline=colour, width=width)


class SectionHeader(tk.Frame):
    """The strip that opens and closes a card on the job page: a chevron, the card's
    name, and - while it is closed - a one-line summary of what is inside, so a closed
    card still says something useful. A click anywhere on it toggles the card."""

    def __init__(self, parent, title, on_toggle, is_open, bg_key="card"):
        super().__init__(parent, bg=PAL[bg_key], cursor="hand2")
        self._bg_key = bg_key
        self.chevron = tk.Label(self, text="▾" if is_open else "▸", font=FONT_S,
                                bg=PAL[bg_key], fg=PAL["accent_text"], width=2, anchor="w",
                                cursor="hand2")
        self.chevron.pack(side="left")
        self.title = tk.Label(self, text=title, font=FONT_XS, bg=PAL[bg_key],
                              fg=PAL["muted"], cursor="hand2")
        self.title.pack(side="left")
        self.summary = tk.Label(self, text="", font=FONT_XS, bg=PAL[bg_key],
                                fg=PAL["text"], anchor="w", cursor="hand2")
        self.summary.pack(side="left", padx=(10, 0), fill="x", expand=True)
        for w in (self, self.chevron, self.title, self.summary):
            w.bind("<Button-1>", lambda _e: on_toggle())

    def set_open(self, is_open, summary=""):
        self.chevron.config(text="▾" if is_open else "▸")
        # An open card shows its own content; only a closed one needs the summary.
        text = "" if is_open else summary
        if self.summary.cget("text") != text:
            self.summary.config(text=text)


class Tooltip:
    """Small hover note for a widget, shown after a short pause.

    The text is fetched when it is shown, not when the tooltip is made, so it
    always describes the moment the pointer arrived.
    """

    def __init__(self, widget, text_fn, delay=350):
        self.widget = widget
        self._text_fn = text_fn
        self._delay = delay
        self._job = None
        self._tip = None
        widget.bind("<Enter>", self._enter, add="+")
        widget.bind("<Leave>", self._leave, add="+")
        widget.bind("<Button-1>", self._leave, add="+")

    def _enter(self, _e):
        self._cancel()
        self._job = self.widget.after(self._delay, self._show)

    def _leave(self, _e=None):
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:  # noqa: BLE001
                pass
            self._tip = None

    def _cancel(self):
        if self._job is not None:
            try:
                self.widget.after_cancel(self._job)
            except Exception:  # noqa: BLE001
                pass
            self._job = None

    def _show(self):
        self._job = None
        text = self._text_fn()
        if not text or self._tip is not None:
            return
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.configure(bg=PAL["border"])
        tk.Label(tip, text=text, font=FONT_S, justify="left", bg=PAL["card"],
                 fg=PAL["text"], padx=10, pady=6).pack(padx=1, pady=1)
        tip.update_idletasks()
        x = self.widget.winfo_rootx() + self.widget.winfo_width() - tip.winfo_reqwidth()
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        tip.wm_geometry(f"+{max(0, x)}+{y}")
        self._tip = tip


class CliJobRow(RoundedCard):
    """One command-line job: status, target, stage or result, Stop / Retry.

    Click a row to open the job's live conversation (the same transcript
    `prism logs` prints); Stop / Retry work from the row or from that page.
    """

    def __init__(self, parent, on_stop, on_retry, on_remove, on_open=None):
        super().__init__(parent)
        self.record = {}
        self._cb_stop, self._cb_retry, self._cb_remove = on_stop, on_retry, on_remove
        self.starting = False
        inner = self.inner
        inner.config(padx=12, pady=7)
        inner.columnconfigure(1, weight=1)
        self.dot = tk.Canvas(inner, width=14, height=14, highlightthickness=0,
                             bd=0, bg=PAL["card"])
        self.dot.grid(row=0, column=0, rowspan=2, padx=(0, 10))
        self.title = tk.Label(inner, text="", font=FONT_B, bg=PAL["card"],
                              fg=PAL["text"], anchor="w")
        self.title.grid(row=0, column=1, sticky="w")
        self.sub = tk.Label(inner, text="", font=FONT_XS, bg=PAL["card"],
                            fg=PAL["muted"], anchor="w")
        self.sub.grid(row=1, column=1, sticky="w")
        self.verdict = tk.Label(inner, text="", font=FONT_S, bg=PAL["card"],
                                fg=PAL["muted"], anchor="w", width=24)
        self.verdict.grid(row=0, column=2, rowspan=2, sticky="w", padx=(10, 6))
        self.action_btn = RoundedButton(inner, text="Stop", style="outline", height=26,
                                        width=76, font=FONT_XS, command=lambda: None)
        self.action_btn.grid(row=0, column=3, rowspan=2, padx=(0, 6))
        self.del_btn = RoundedButton(inner, text="✕", style="ghost", height=26, width=30,
                                     font=FONT_XS, command=self._remove)
        self.del_btn.grid(row=0, column=4, rowspan=2)
        self._spin = False
        self._dot_colour = "muted"
        if on_open is not None:
            for w in (inner, self.title, self.sub, self.verdict, self.dot):
                w.bind("<Button-1>", lambda _e: on_open(self._id()))
            for w in (self.title, self.sub, self.verdict):
                w.config(cursor="hand2")

    def _id(self):
        return self.record.get("id")

    def _remove(self):
        self._cb_remove(self._id())

    def tick(self, frame):
        if not self._spin:
            return
        self._frame = frame
        self.dot.delete("all")
        _spinner(self.dot, 7, 7, 5, frame, PAL[self._dot_colour])

    def refresh(self, record, starting=False):
        self.record = record
        self.starting = starting
        status = CJ.status_of(record)
        active = status in J.ACTIVE_STATES or starting
        colour = {J.RUNNING: "accent", J.NEEDS_INPUT: "warn", J.STOPPING: "warn",
                  J.STOPPED: "muted", J.ERROR: "bad", J.DONE: "good",
                  CJ.INTERRUPTED: "bad"}.get(status, "muted")
        if starting:
            colour = "accent"
        self.dot.delete("all")
        self.dot.config(bg=PAL["card"])
        self._spin = status in (J.RUNNING, J.STOPPING) or starting
        self._dot_colour = colour
        if self._spin:
            _spinner(self.dot, 7, 7, 5, getattr(self, "_frame", 0), PAL[colour])
        else:
            self.dot.create_oval(3, 3, 12, 12, fill=PAL[colour], outline="")
        word = {J.NEEDS_INPUT: "Needs input", J.RUNNING: "Running…",
                J.STOPPING: "Stopping…", J.STOPPED: "Stopped", J.ERROR: "Error",
                J.DONE: "Finished", CJ.INTERRUPTED: "Interrupted"}.get(status, status)
        if starting and status not in J.ACTIVE_STATES:
            word = "Starting…"
        if status == J.DONE and record.get("merged") is True:
            word = "Merged ✓"
        elif status == J.DONE and record.get("pushed") is True:
            word = "Pushed ✓"
        elif status == J.DONE and record.get("committed") is True:
            word = "Committed ✓"
        where = record.get("host") if record.get("host") not in (None, socket.gethostname()) \
            else ""
        bits = [word]
        if CJ.job_id_of(record):
            bits.append(f"job ID {CJ.job_id_of(record)}")
        if status in J.ACTIVE_STATES and record.get("stage"):
            bits.append(record["stage"])
        started = record.get("started")
        if started:
            bits.append(_since(time.time() - started))
        bits += [record.get("branches") or "", where or ""]
        # When it last ran, faint at the end of the line (its end once finished).
        ran = J.time_ago(record.get("finished") if not active and record.get("finished")
                         else started)
        late = f"started {ran}" if active and ran else ran
        spec = record.get("spec") or {}
        if spec.get("kind") == "docs":
            bits.append(f"owner {spec['owner']}" if spec.get("owner") else "")
        else:
            bits.append("GitLab" if spec.get("host") == "gitlab" else (spec.get("region") or ""))
        self.title.config(text=CJ.label(record))
        self.sub.config(text="  ·  ".join(b for b in [*bits, late] if b))
        if record.get("verdict") and not active:
            shown = _record_verdict_text(record)
            key = _verdict_key_of(shown)
            self.verdict.config(text=shown[:26], fg=PAL[_verdict_colour(key)])
        elif status == J.ERROR and record.get("error"):
            self.verdict.config(text=record["error"].splitlines()[0][:26], fg=PAL["bad"])
        else:
            self.verdict.config(text="", fg=PAL["muted"])
        if active:
            self.action_btn.set_text("Stop")
            self.action_btn.set_command(lambda: self._cb_stop(self._id()))
            self.action_btn.set_enabled(status in (J.RUNNING, J.NEEDS_INPUT) and not starting)
        else:
            self.action_btn.set_text("↻ Retry")
            self.action_btn.set_command(lambda: self._cb_retry(self._id()))
            self.action_btn.set_enabled(True)
        self.del_btn.set_enabled(not active)


def _requested_label(record):
    """What a requested job is called: its own title once received, else its ID."""
    return (record.get("bundle") or {}).get("label") or f"Job {record.get('job_id')}"


class RequestedRow(RoundedCard):
    """One job asked for from the team: waiting, or its details received."""

    def __init__(self, parent, job_id, on_open, on_again, on_remove):
        super().__init__(parent)
        self.job_id = job_id
        inner = self.inner
        inner.config(padx=12, pady=7)
        inner.columnconfigure(1, weight=1)
        self.dot = tk.Canvas(inner, width=14, height=14, highlightthickness=0, bd=0,
                             bg=PAL["card"])
        self.dot.grid(row=0, column=0, rowspan=2, padx=(0, 10))
        self.title = tk.Label(inner, text="", font=FONT_B, bg=PAL["card"], fg=PAL["text"],
                              anchor="w", cursor="hand2")
        self.title.grid(row=0, column=1, sticky="w")
        self.sub = tk.Label(inner, text="", font=FONT_XS, bg=PAL["card"], fg=PAL["muted"],
                            anchor="w", cursor="hand2")
        self.sub.grid(row=1, column=1, sticky="w")
        self.verdict = tk.Label(inner, text="", font=FONT_S, bg=PAL["card"],
                                fg=PAL["muted"], anchor="e")
        self.verdict.grid(row=0, column=2, rowspan=2, sticky="e", padx=(10, 8))
        self.again_btn = RoundedButton(inner, text="Ask again", style="outline", height=26,
                                       width=90, font=FONT_XS,
                                       command=lambda: on_again(job_id))
        self.again_btn.grid(row=0, column=3, rowspan=2, padx=(0, 6))
        RoundedButton(inner, text="✕", style="ghost", height=26, width=30, font=FONT_XS,
                      command=lambda: on_remove(job_id)).grid(row=0, column=4, rowspan=2)
        for w in (inner, self.title, self.sub):
            w.bind("<Button-1>", lambda _e: on_open(job_id))
        self._state = None

    def refresh(self, record, trouble=""):
        status = record.get("status")
        bundle = record.get("bundle") or {}
        colour = {JM.WAITING: "accent", JM.RECEIVED: "good", JM.FAILED: "bad",
                  JM.EXPIRED: "muted"}.get(status, "muted")
        if status == JM.WAITING:
            line = ("Waiting for a teammate to respond - this usually takes around 30 "
                    "seconds. You can keep working.")
            if trouble:
                line = f"Cannot reach the job mailbox yet: {trouble}"
        elif status == JM.FAILED:
            line = f"Could not send the request: {record.get('problem') or 'unknown error'}"
        elif status == JM.EXPIRED:
            line = "Nobody with this job answered within 7 days."
        else:
            line = f"From {record.get('sender') or 'a teammate'}" + (
                f" · {record['machine']}" if record.get("machine") else "") + (
                f" · received {_since(time.time() - (record.get('received_at') or 0))} ago")
        if status != JM.RECEIVED and bundle:
            line += "  ·  the earlier copy can still be opened"
        title = _requested_label(record) + (
            "  ● new" if status == JM.RECEIVED and not record.get("seen") else "")
        sub = f"job ID {self.job_id}  ·  " + " ".join(line.split())[:150]
        verdict = str(bundle.get("verdict") or "")[:26]
        state = (status, title, sub, verdict)
        if state == self._state:
            return
        self._state = state
        self.dot.delete("all")
        self.dot.create_oval(3, 3, 12, 12, fill=PAL[colour], outline="")
        self.title.config(text=title)
        self.sub.config(text=sub)
        self.verdict.config(text=verdict, fg=PAL[_verdict_colour(
            bundle.get("verdict_key") or _verdict_key_of(verdict))] if verdict
            else PAL["muted"])
        self.again_btn.set_enabled(status != JM.WAITING)


def _record_verdict_text(record):
    """A CLI record's verdict as words: a document's is stored as its decision key."""
    verdict = record.get("verdict") or ""
    if (record.get("spec") or {}).get("kind") == "docs" and verdict in DR.DECISIONS:
        return DR.decision_words(verdict)
    return verdict


def _since(seconds):
    """"42s", "7m", "2h 05m" - how long a job has been going."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"


class Picker(tk.Frame):
    """Fixed-style selector: rounded field + searchable popup.

    Items can be grouped under headers via `group_key`; a falsy key renders
    a flat list. Stdlib tkinter only.
    """

    # Rebuilding every row is cheap for a handful of models but not for the
    # hundred-plus a multi-provider setup can list; capping what's actually
    # drawn keeps a keystroke fast regardless of list size, and nobody reads
    # past the first screenful of matches anyway.
    MAX_RESULTS = 60

    def __init__(self, parent, title="SELECT", empty_label="Select…",
                 field_chars=28, group_key=None, display_fn=None, empty_hint="",
                 field_height=30, field_width=None, on_change=None):
        super().__init__(parent, bg=PAL["card"])
        self._title = title
        self._empty_label = empty_label
        self._empty_hint = empty_hint
        self._display_fn = display_fn or (lambda v: v)
        self._on_change = on_change
        self._group_key = group_key or (lambda m: (m.partition("/")[0] or "other").upper())
        self._models: list = []
        self._value = ""
        self._popup = None
        self._outside_funcid = None
        self._render_job = None
        first = empty_label() if callable(empty_label) else empty_label
        self.field = RoundedButton(self, text=first + "  ▾", command=self.toggle,
                                   style="field", height=field_height,
                                   font=FONT, anchor="w",
                                   width=field_width or field_chars * 8)
        self.field.pack(fill="x", expand=True)

    def refresh_theme(self):
        self.config(bg=PAL["card"])
        self._refresh_field()

    def get(self):
        return self._value

    def set_models(self, models):
        self._models = sorted(set(models or []))
        if self._value and self._value not in self._models:
            self._value = ""
        self._refresh_field()

    def set_empty_hint(self, text):
        """What the popup says while there is nothing to list."""
        self._empty_hint = text
        if self._popup is not None:
            self._schedule_render()

    def set_custom(self, value):
        """Set a value that isn't in the list (e.g. a browsed folder path)."""
        self._value = value or ""
        self._refresh_field()

    def _refresh_field(self):
        empty = self._empty_label() if callable(self._empty_label) else self._empty_label
        label = self._display_fn(self._value) if self._value else empty
        self.field.set_text(f"{label}  ▾")

    # ----- popup -----
    def toggle(self):
        if self._popup is not None:
            self.close()
        else:
            self.open()

    def open(self):
        top = tk.Toplevel(self)
        top.overrideredirect(True)
        top.configure(bg=PAL["border"])
        x = self.field.winfo_rootx()
        y = self.field.winfo_rooty() + self.field.winfo_height() + 4
        w = max(self.field.winfo_width(), 340)
        top.geometry(f"{w}x340+{x}+{y}")
        top.attributes("-topmost", True)

        head = tk.Frame(top, bg=PAL["border"])
        head.pack(fill="x")
        tk.Label(head, text=f"  {self._title}", font=(_FAMILY, _pt(8), "bold"),
                 bg=PAL["border"], fg=PAL["muted"]).pack(side="left", pady=4)
        tk.Button(head, text="✕", command=self.close, bg=PAL["border"], fg=PAL["muted"],
                  activebackground=PAL["bad"], activeforeground="white", relief="flat",
                  font=FONT_S, cursor="hand2").pack(side="right", padx=2)

        self._search_var = tk.StringVar()
        search = tk.Entry(top, textvariable=self._search_var, font=FONT_S,
                          bg=PAL["card"], fg=PAL["text"], insertbackground=PAL["text"],
                          relief="flat", highlightthickness=0, borderwidth=0)
        search.pack(fill="x", padx=6, pady=6, ipady=5)

        body = tk.Frame(top, bg=PAL["card"])
        body.pack(fill="both", expand=True, padx=1, pady=(0, 1))
        canvas = tk.Canvas(body, bg=PAL["card"], highlightthickness=0)
        scroll = ThinScrollbar(body, command=canvas.yview, bg_key="card")
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(canvas, bg=PAL["card"])
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(win, width=e.width))
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            top.bind(seq, lambda e, s=seq: canvas.yview_scroll(
                -1 if (s == "<MouseWheel>" and e.delta > 0) or s == "<Button-4>" else 1, "units"))

        self._popup = top
        self._inner = inner
        self._search_var.trace_add("write", lambda *_a: self._schedule_render())
        top.bind("<Escape>", lambda _e: self.close())
        search.bind("<Escape>", lambda _e: self.close())
        self._render()
        search.focus_set()
        root = self.winfo_toplevel()
        self._outside_funcid = root.bind("<Button-1>", self._outside_click, add="+")

    def _schedule_render(self):
        """Debounced re-render: a burst of keystrokes rebuilds the popup
        once, not once per character, which is what made typing feel stuck
        on a long model list."""
        if self._render_job is not None:
            try:
                self.after_cancel(self._render_job)
            except Exception:  # noqa: BLE001
                pass
        self._render_job = self.after(120, self._render)

    def _render(self):
        self._render_job = None
        if self._popup is None:
            return
        for w in self._inner.winfo_children():
            w.destroy()
        if not self._models and self._empty_hint and not self._search_var.get().strip():
            tk.Label(self._inner, text=self._empty_hint, font=FONT_S,
                     bg=PAL["card"], fg=PAL["muted"]).pack(anchor="w", padx=12, pady=12)
            return
        filt = self._search_var.get().strip().lower()
        matches = []
        for m in self._models:
            if filt and filt not in m.lower():
                continue
            key = self._group_key(m) or ""
            short = m.split("/", 1)[1] if (key and "/" in m) else m
            matches.append((key, short, m))
        if not matches:
            tk.Label(self._inner, text="No matches", font=FONT_S,
                     bg=PAL["card"], fg=PAL["muted"]).pack(anchor="w", padx=12, pady=12)
            return
        matches.sort(key=lambda t: (t[0], t[1]))
        shown = matches[:self.MAX_RESULTS]
        groups: dict = {}
        for key, short, full in shown:
            groups.setdefault(key, []).append((short, full))
        for key in sorted(groups):
            if key:
                tk.Label(self._inner, text=f"  {key}", font=(_FAMILY, _pt(8), "bold"),
                         bg=PAL["card"], fg=PAL["muted"]).pack(anchor="w", padx=4, pady=(8, 0))
            for name, full in groups[key]:      # already sorted with `matches`
                sel = full == self._value
                b = tk.Label(self._inner, text=f"{'● ' if sel else '○ '}{name}",
                             font=FONT_S, bg=PAL["accent_tint"] if sel else PAL["card"],
                             fg=PAL["accent_text"] if sel else PAL["text"], anchor="w",
                             padx=18, pady=3, cursor="hand2")
                b.pack(fill="x")
                b.bind("<Button-1>", lambda _e, f=full: self.select(f))
                b.bind("<Enter>", lambda e: e.widget.config(bg=PAL["accent_tint"]))
                b.bind("<Leave>", lambda e, f=full: e.widget.config(
                    bg=PAL["accent_tint"] if f == self._value else PAL["card"]))
        if len(matches) > len(shown):
            tk.Label(self._inner, text=f"  … {len(matches) - len(shown)} more - "
                     f"keep typing to narrow it down", font=FONT_S,
                     bg=PAL["card"], fg=PAL["muted"]).pack(anchor="w", padx=12, pady=(6, 8))

    def select(self, full):
        self._value = full
        self._refresh_field()
        self.close()
        if self._on_change:
            try:
                self._on_change(full)
            except Exception:  # noqa: BLE001
                pass

    def _outside_click(self, event):
        if self._popup is None:
            return
        if event.widget is self.field:
            return  # toggle() already handled the field click (widget bindings run first)
        self.close()

    def close(self):
        if self._render_job is not None:
            try:
                self.after_cancel(self._render_job)
            except Exception:  # noqa: BLE001
                pass
            self._render_job = None
        if self._outside_funcid is not None:
            try:
                self.winfo_toplevel().unbind("<Button-1>", self._outside_funcid)
            except Exception:  # noqa: BLE001
                pass
            self._outside_funcid = None
        if self._popup is not None:
            try:
                self._popup.destroy()
            except Exception:  # noqa: BLE001
                pass
            self._popup = None


class ChoicePicker(Picker):
    """A Picker for a short, fixed list: the same field and row styling, but a compact
    popup with the choices in the given order, shown by their labels, and no search.

    `choices` is [(key, label)]; get() and on_change use the key."""

    ROW_H = 26

    def __init__(self, parent, choices, title="SELECT", field_width=150, on_change=None):
        self._choices = list(choices)
        labels = dict(self._choices)
        super().__init__(parent, title=title, field_width=field_width, field_height=26,
                         display_fn=lambda k: labels.get(k, k), on_change=on_change)
        self._models = [k for k, _l in self._choices]

    def set(self, key):
        self._value = key if key in dict(self._choices) else ""
        self._refresh_field()

    def open(self):
        top = tk.Toplevel(self)
        top.overrideredirect(True)
        top.configure(bg=PAL["border"])
        x = self.field.winfo_rootx()
        y = self.field.winfo_rooty() + self.field.winfo_height() + 4
        w = max(self.field.winfo_width(), 240)
        h = 26 + self.ROW_H * len(self._choices) + 8
        # Above the field when there is no room below it.
        if y + h > self.winfo_screenheight():
            y = max(0, self.field.winfo_rooty() - h - 4)
        top.geometry(f"{w}x{h}+{x}+{y}")
        top.attributes("-topmost", True)
        head = tk.Frame(top, bg=PAL["border"])
        head.pack(fill="x")
        tk.Label(head, text=f"  {self._title}", font=(_FAMILY, _pt(8), "bold"),
                 bg=PAL["border"], fg=PAL["muted"]).pack(side="left", pady=4)
        inner = tk.Frame(top, bg=PAL["card"])
        inner.pack(fill="both", expand=True, padx=1, pady=(0, 1))
        for key, label in self._choices:
            sel = key == self._value
            b = tk.Label(inner, text=f"{'● ' if sel else '○ '}{label}", font=FONT_S,
                         bg=PAL["accent_tint"] if sel else PAL["card"],
                         fg=PAL["accent_text"] if sel else PAL["text"], anchor="w",
                         padx=14, pady=3, cursor="hand2")
            b.pack(fill="x")
            b.bind("<Button-1>", lambda _e, k=key: self.select(k))
            b.bind("<Enter>", lambda e: e.widget.config(bg=PAL["accent_tint"]))
            b.bind("<Leave>", lambda e, k=key: e.widget.config(
                bg=PAL["accent_tint"] if k == self._value else PAL["card"]))
        self._popup = top
        top.bind("<Escape>", lambda _e: self.close())
        top.focus_set()
        root = self.winfo_toplevel()
        self._outside_funcid = root.bind("<Button-1>", self._outside_click, add="+")


# ---------------------------------------------------------------- help text
_INLINE = re.compile(r"\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\([^)]+\)"
                     r"|\*([^*\n]+)\*")


def _plain(s):
    """Inline Markdown stripped back to the text it decorates."""
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    return s.replace("**", "").replace("`", "")


def _inline(widget, s, base):
    """Bold, inline code and links, inside one line of body text."""
    pos = 0
    for m in _INLINE.finditer(s):
        if m.start() > pos:
            widget.insert("end", s[pos:m.start()], base)
        if m.group(1) is not None:
            # Bold wrapping inline code is common in the manual's numbered
            # steps; one pass cannot nest tags, so the markers just go.
            widget.insert("end", _plain(m.group(1)), (base, "b"))
        elif m.group(2) is not None:
            widget.insert("end", m.group(2), (base, "mono"))
        elif m.group(3) is not None:
            widget.insert("end", m.group(3), (base, "link"))
        else:
            widget.insert("end", _plain(m.group(4)), (base, "i"))
        pos = m.end()
    widget.insert("end", s[pos:] + "\n", base)


def _flush_table(widget, rows):
    """Lay a Markdown pipe table out as an actual grid, not padded text.

    This used to `.ljust()` plain text into monospace columns - readable in
    principle, but the padding was computed by character count, which drifts
    out of alignment wherever a cell holds a wide glyph (the verdict/impact
    emoji) or the platform substitutes a different monospace font for the
    one this was measured against. Embedding a real `grid` of Label widgets
    sizes each column from what actually rendered, so columns line up
    regardless of font, glyph width or screen.
    """
    if not rows:
        return
    cells = [[_plain(c.strip()) for c in r.strip().strip("|").split("|")]
             for r in rows]
    # The |---|---| separator carries no content.
    cells = [r for r in cells if not all(set(c) <= set("-: ") and c for c in r)]
    if not cells:
        return
    width = max(len(r) for r in cells)
    cells = [r + [""] * (width - len(r)) for r in cells]

    frame = tk.Frame(widget, bg=PAL["card"])
    grid_row = 0
    for r, row in enumerate(cells):
        is_header = r == 0
        for c, text in enumerate(row):
            lb = tk.Label(
                frame, text=text, bg=PAL["card"], justify="left", anchor="w",
                fg=PAL["text"] if is_header else PAL["log_fg"],
                font=(_FAMILY, _pt(9), "bold") if is_header else FONT_S,
                # Long explanatory cells (the troubleshooting table) wrap
                # instead of stretching the whole table off-screen; short
                # cells (everything else) size naturally.
                wraplength=260 if len(text) > 40 else 0)
            lb.grid(row=grid_row, column=c, sticky="w",
                    padx=(12 if c == 0 else 0, 18), pady=2)
        grid_row += 1
        if is_header:
            tk.Frame(frame, bg=PAL["border"], height=1).grid(
                row=grid_row, column=0, columnspan=width, sticky="we",
                padx=(12, 18), pady=(0, 4))
            grid_row += 1
    widget.window_create("end", window=frame)
    widget.insert("end", "\n\n")


def render_markdown(widget, md):
    """Paint the subset of Markdown the manual actually uses.

    Not a general parser: it handles the headings, lists, tables, fences and
    inline runs that appear in MANUAL.md, because shipping a real one would
    cost more than the feature is worth.

    Source paragraphs are re-flowed rather than copied line for line. The file
    is hard-wrapped at about 75 columns for reading as text; pasting those
    breaks into a widget four hundred pixels wider leaves a ragged column with
    a gutter of dead space beside it.
    """
    widget.config(state="normal")
    widget.delete("1.0", "end")
    fenced = False
    table = []
    pending = None          # (tag, [lines]) waiting to be re-flowed

    def flush_para():
        nonlocal pending
        if pending:
            tag, lines = pending
            _inline(widget, " ".join(lines), tag)
            pending = None

    def flush_table():
        nonlocal table
        if table:
            _flush_table(widget, table)
            table = []

    for raw in md.splitlines():
        line = raw.rstrip()
        body = line.strip()

        if body.startswith("```"):
            flush_para(); flush_table()
            fenced = not fenced
            continue
        if fenced:
            widget.insert("end", "  " + line + "\n", "code")
            continue
        if body.startswith("|"):
            flush_para()
            table.append(body)
            continue
        flush_table()

        if not body:
            flush_para()
            continue
        if body.startswith("### "):
            flush_para(); widget.insert("end", body[4:] + "\n", "h3"); continue
        if body.startswith("## "):
            flush_para(); widget.insert("end", body[3:] + "\n", "h2"); continue
        if body.startswith("# "):
            flush_para(); widget.insert("end", body[2:] + "\n", "h1"); continue
        if re.fullmatch(r"[-*_]{3,}", body):
            flush_para()               # a rule; the heading spacing says it better
            continue
        if body.startswith("> "):
            if pending and pending[0] == "quote":
                pending[1].append(body[2:])
            else:
                flush_para()
                pending = ("quote", [body[2:]])
            continue
        if body.startswith(("- ", "* ")):
            flush_para(); pending = ("li", ["• " + body[2:]]); continue
        m = re.match(r"^(\d+)\.\s+(.*)", body)
        if m:
            flush_para(); pending = ("li", [m.group(1) + ". " + m.group(2)]); continue
        # A plain line continues whatever block is open - a wrapped paragraph,
        # or the second line of a bullet - and otherwise starts a paragraph.
        if pending:
            pending[1].append(body)
        else:
            pending = ("body", [body])
    flush_para()
    flush_table()
    widget.config(state="disabled")


def style_markdown(widget):
    """Tags for `render_markdown`, in the app palette."""
    widget.tag_config("h1", font=(_FAMILY, _pt(15), "bold"), foreground=PAL["text"],
                      spacing1=4, spacing3=8)
    widget.tag_config("h2", font=(_FAMILY, _pt(12), "bold"), foreground=PAL["accent_text"],
                      spacing1=16, spacing3=6)
    widget.tag_config("h3", font=(_FAMILY, _pt(11), "bold"), foreground=PAL["text"],
                      spacing1=10, spacing3=4)
    # spacing2 keeps re-flowed lines of one paragraph tighter than the gap
    # between paragraphs, which is what makes the column readable.
    widget.tag_config("body", font=FONT_S, foreground=PAL["log_fg"],
                      spacing2=2, spacing3=9)
    widget.tag_config("li", font=FONT_S, foreground=PAL["log_fg"], spacing2=2,
                      spacing3=5, lmargin1=16, lmargin2=30)
    widget.tag_config("quote", font=FONT_S, foreground=PAL["muted"], spacing2=2,
                      spacing3=9, lmargin1=18, lmargin2=18)
    widget.tag_config("code", font=_mono(), foreground=PAL["accent_text"])
    widget.tag_config("mono", font=_mono(), foreground=PAL["accent_text"])
    widget.tag_config("b", font=(_FAMILY, _pt(10), "bold"), foreground=PAL["text"])
    widget.tag_config("i", font=(_FAMILY, _pt(10), "italic"), foreground=PAL["text"])
    widget.tag_config("link", font=FONT_S, foreground=PAL["accent"])


# ---------------------------------------------------------------- updating
class _Bar(tk.Canvas):
    """A determinate download bar; the staged ProgressBar is stage-shaped."""

    def __init__(self, parent, width=400, height=6):
        super().__init__(parent, width=width, height=height, bg=PAL["card"],
                         highlightthickness=0, bd=0)
        # Not self._w / self._h: Tkinter keeps the widget's Tcl path name in
        # self._w, and shadowing it breaks every call made on the widget.
        self._px, self._py, self._frac = width, height, 0.0

    def set(self, frac):
        self._frac = max(0.0, min(1.0, frac))
        self._draw()

    def _draw(self):
        self.delete("all")
        r = self._py // 2
        _rr(self, 0, 0, self._px, self._py, r, PAL["field"], None)
        if self._frac > 0:
            _rr(self, 0, 0, max(self._py, int(self._px * self._frac)), self._py,
                r, PAL["accent"], None)


class UpdateDialog(tk.Toplevel):
    """Check for a newer release and, if the user agrees, install it.

    All network and disk work happens on a worker thread which only ever puts
    messages on a queue; this dialog polls that queue with `after`, so every
    Tk call still happens on the Tk thread - the same rule the job pump keeps.
    """

    def __init__(self, parent, app, silent=False):
        super().__init__(parent)
        self.withdraw()
        self.app = app
        self._silent = silent
        self.title("Software update")
        self.configure(bg=PAL["page"])
        self.resizable(False, False)
        self.transient(parent)

        self._q = queue.Queue()
        self._stop = threading.Event()
        self._release = None
        self._installed_root = None
        self._frame = 0
        self._pump_job = None

        self.card = RoundedCard(self, outline_key="border")
        self.card.pack(fill="both", expand=True, padx=10, pady=10)
        self.body = self.card.inner
        self.body.config(padx=16, pady=14)

        self.bind("<Escape>", lambda _e: self._close())
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._show_checking()
        self.update_idletasks()
        self._centre(parent)
        # A silent (startup) check builds this same "checking" state but
        # stays withdrawn - it only actually appears if _pump finds a real
        # update, via _reveal() below. An unprompted "you're up to date" or
        # "couldn't check" popup on every launch would be the opposite of
        # what an alert-only-when-relevant startup check is for.
        if not self._silent:
            self.deiconify()
            self.grab_set()
        self._spawn(self._work_check)
        self._pump()

    def _reveal(self):
        self.deiconify()
        self._centre(self.master)
        self.grab_set()

    # ----- scaffolding -----
    def _centre(self, parent):
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        try:
            x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - h) // 3
        except Exception:  # noqa: BLE001
            x = y = 200
        self.geometry(f"+{max(0, x)}+{max(0, y)}")

    def _clear(self):
        for child in self.body.winfo_children():
            child.destroy()

    def _head(self, glyph, title, tone="accent"):
        row = tk.Frame(self.body, bg=PAL["card"])
        row.pack(fill="x", pady=(0, 8))
        self._glyph = tk.Label(row, text=glyph, font=(_FAMILY, _pt(14)),
                               bg=PAL["card"], fg=PAL[tone])
        self._glyph.pack(side="left", padx=(0, 10))
        tk.Label(row, text=title, font=(_FAMILY, _pt(12), "bold"), bg=PAL["card"],
                 fg=PAL["text"], anchor="w").pack(side="left")

    def _text(self, message, tone="text"):
        tk.Label(self.body, text=message, font=FONT_S, bg=PAL["card"],
                 fg=PAL[tone], justify="left", anchor="w",
                 wraplength=430).pack(fill="x")

    def _buttons(self):
        row = tk.Frame(self.body, bg=PAL["card"])
        row.pack(fill="x", pady=(14, 0))
        return row

    def _resize(self):
        self.update_idletasks()
        self.geometry("")
        self.app._repaint(self)

    # ----- states -----
    def _show_checking(self):
        self._clear()
        self._state = "checking"
        self._head("◇", "Checking for updates")
        self._text(f"You are on v{APP_VERSION}. This will only take a moment.",
                   "muted")
        RoundedButton(self._buttons(), text="Cancel", height=32, width=120,
                      font=FONT_B, command=self._close).pack(side="right")
        self._resize()

    def _show_current(self):
        self._clear()
        self._state = "current"
        self._head("✓", "You are up to date", tone="good")
        self._text(f"You are running the latest version of PRISM (v{APP_VERSION}).")
        RoundedButton(self._buttons(), text="Close", height=32, width=120,
                      font=FONT_B, command=self._close).pack(side="right")
        self._resize()

    def _show_available(self, rel):
        self._clear()
        self._state = "available"
        self._release = rel
        self._head("↑", f"PRISM v{rel.version} is available")
        self._text(f"You are running v{APP_VERSION}.", "muted")
        notes = (rel.notes or "").strip()
        if notes:
            box = tk.Frame(self.body, bg=PAL["log_bg"])
            box.pack(fill="both", expand=True, pady=(10, 0))
            txt = tk.Text(box, height=7, width=54, font=FONT_S, wrap="word",
                          bg=PAL["log_bg"], fg=PAL["log_fg"], relief="flat",
                          highlightthickness=0, borderwidth=0, padx=8, pady=6)
            bar = ThinScrollbar(box, command=txt.yview, bg_key="log_bg")
            txt.configure(yscrollcommand=bar.set)
            txt.pack(side="left", fill="both", expand=True)
            bar.pack(side="right", fill="y")
            # The notes are Markdown - GitHub generates them that way - and
            # the screen already knows how to draw Markdown.
            style_markdown(txt)
            render_markdown(txt, notes)
        row = self._buttons()
        RoundedButton(row, text="Not now", height=32, width=110, font=FONT_B,
                      command=self._close).pack(side="right")
        if rel.has_asset_for_this_platform:
            RoundedButton(row, text="Download and install", height=32, width=180,
                          font=FONT_B, style="primary",
                          command=self._start_install).pack(side="right", padx=(0, 8))
        else:
            self._text(f"\nNo build for {U.platform_key()} in this release.", "warn")
            RoundedButton(row, text="Downloads", height=32, width=130,
                          font=FONT_B, command=self._open_page).pack(side="right",
                                                                     padx=(0, 8))
        self._resize()

    def _show_downloading(self):
        self._clear()
        self._state = "downloading"
        self._head("↓", f"Downloading v{self._release.version}")
        self._note = tk.Label(self.body, text="Starting…", font=FONT_S,
                              bg=PAL["card"], fg=PAL["muted"], anchor="w")
        self._note.pack(fill="x")
        self._bar = _Bar(self.body)
        self._bar.pack(fill="x", pady=(10, 0))
        RoundedButton(self._buttons(), text="Cancel", height=32, width=120,
                      font=FONT_B, command=self._cancel).pack(side="right")
        self._resize()

    def _show_installed(self, verified):
        self._clear()
        self._state = "installed"
        self._head("✓", f"Updated to v{self._release.version}", tone="good")
        note = ("The download was verified before it was installed."
                if verified else
                "The download could not be verified, so check it behaves as "
                "you expect.")
        self._text(f"{note}\n\nPRISM has to restart to run the new version. "
                   f"It keeps nothing on disk, so anything still on screen is "
                   f"lost when it does.")
        row = self._buttons()
        RoundedButton(row, text="Later", height=32, width=110, font=FONT_B,
                      command=self._close).pack(side="right")
        RoundedButton(row, text="Restart now", height=32, width=150, font=FONT_B,
                      style="primary", command=self._restart).pack(side="right",
                                                                   padx=(0, 8))
        self._resize()

    def _show_error(self, message, tone="bad", title="Update failed"):
        self._clear()
        self._state = "error"
        self._head("⚠", title, tone=tone)
        self._text(message)
        row = self._buttons()
        RoundedButton(row, text="Close", height=32, width=110, font=FONT_B,
                      command=self._close).pack(side="right")
        RoundedButton(row, text="Downloads", height=32, width=130,
                      font=FONT_B,
                      command=self._open_page).pack(side="right", padx=(0, 8))
        self._resize()

    # ----- worker side -----
    def _spawn(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    def _work_check(self):
        try:
            rel = U.check()
            self._q.put(("release", rel))
        except U.UpdateError as exc:
            self._q.put(("check-failed", str(exc)))
        except Exception as exc:  # noqa: BLE001
            self._q.put(("check-failed", str(exc)))

    def _work_install(self):
        try:
            root, verified = U.apply_update(
                self._release,
                progress=lambda d, t: self._q.put(("progress", (d, t))),
                cancel=self._stop.is_set)
            self._q.put(("installed", (root, verified)))
        except U.Cancelled:
            self._q.put(("cancelled", None))
        except U.UpdateError as exc:
            self._q.put(("error", str(exc)))
        except Exception as exc:  # noqa: BLE001
            self._q.put(("error", f"Unexpected problem installing: {exc}"))

    def _pump(self):
        try:
            while True:
                kind, payload = self._q.get_nowait()
                if kind == "release":
                    if payload is None:
                        if self._silent:
                            self._close()      # up to date: never interrupt
                            return
                        self._show_current()
                    else:
                        self._show_available(payload)
                        if self._silent:
                            self._reveal()      # a real update: worth surfacing
                elif kind == "progress":
                    self._on_progress(*payload)
                elif kind == "installed":
                    self._installed_root, verified = payload
                    self._show_installed(verified)
                elif kind == "cancelled":
                    self._close()
                    return
                elif kind == "check-failed":
                    if self._silent:
                        self._close()          # a quiet startup check fails quietly
                        return
                    self._show_error(payload, tone="warn",
                                     title="Could not check for updates")
                elif kind == "error":
                    self._show_error(payload)
        except queue.Empty:
            pass
        if self._state == "checking":
            self._frame += 1
            self._glyph.config(text="◇◈◆◈"[self._frame % 4])
        # Only "checking"/"downloading" still expect a message; every other
        # state is resting on a button and polling forever after landing
        # there was pure waste (and, on some Tk/Cocoa builds, a source of
        # visible redraw churn on an otherwise idle dialog).
        if self._state in ("checking", "downloading"):
            try:
                self._pump_job = self.after(80, self._pump)
            except Exception:  # noqa: BLE001
                pass

    def _on_progress(self, done, total):
        if total:
            self._bar.set(done / total)
            self._note.config(text=f"{done / 1048576:.1f} MB of "
                                   f"{total / 1048576:.1f} MB")
        else:
            self._note.config(text=f"{done / 1048576:.1f} MB")

    # ----- actions -----
    def _start_install(self):
        busy = [j for j in self.app.manager.jobs.values() if j.is_active]
        if busy:
            self._show_error(
                f"{_plural(len(busy), 'job is', 'jobs are')} still running or "
                f"queued. Installing an update restarts PRISM, and it keeps "
                f"nothing on disk, so their verdicts would be lost."
                f"\n\nFinish or stop them first, then check again.",
                tone="warn", title="Not while jobs are running")
            return
        ok, reason = U.can_self_update()
        if not ok:
            self._show_error(reason, tone="warn", title="Cannot update in place")
            return
        self._show_downloading()
        self._spawn(self._work_install)
        # The poll loop stops itself once it lands on a resting state (see
        # _pump) - "available" was exactly that, so nothing was left running
        # to pick up "downloading"'s progress messages without this. Without
        # it the dialog sat on "Starting…" forever: the queue was filling up,
        # nothing was ever draining it.
        self._pump()

    def _cancel(self):
        self._stop.set()
        self._note.config(text="Cancelling…")

    def _open_page(self):
        import webbrowser
        page = self._release.page_url if self._release else U.RELEASES_URL
        try:
            webbrowser.open(page)
        except Exception:  # noqa: BLE001
            pass

    def _restart(self):
        try:
            U.relaunch(self._installed_root)
        except Exception as exc:  # noqa: BLE001
            self._show_error(f"Installed, but could not start the new copy: "
                             f"{exc}\n\nLaunch PRISM again yourself.")
            return
        self.app.destroy()

    def _close(self):
        self._stop.set()
        if self._pump_job is not None:
            try:
                self.after_cancel(self._pump_job)
            except Exception:  # noqa: BLE001
                pass
            self._pump_job = None
        try:
            self.grab_release()
        except Exception:  # noqa: BLE001
            pass
        self.destroy()


class TopScrollFrame(ScrollFrame):
    """A ScrollFrame whose content always starts at the top.

    The scroll region is never allowed to be smaller than the visible area, so
    the canvas has no spare room to place a short form anywhere but the top, and
    a form that fits is pinned to offset zero. (ScrollFrame itself is left as it
    is: the jobs list relies on it.)
    """

    def _fit_region(self):
        w = max(self.canvas.winfo_width(), self.inner.winfo_reqwidth(), 1)
        need_h = self.inner.winfo_reqheight()
        view_h = self.canvas.winfo_height()
        self.canvas.configure(scrollregion=(0, 0, w, max(need_h, view_h)))
        if need_h <= view_h:
            self.canvas.yview_moveto(0)

    def resize_content(self):
        super().resize_content()
        self._fit_region()

    def _resized(self, e):
        super()._resized(e)
        self._fit_region()


class DocReviewForm(tk.Frame):
    """The "Document review" tab of the new-job screen.

    A self-contained form: it owns its own state and widgets and never reads or
    writes the pull-request form next to it. It uses the same selectors - a
    working folder that is scanned for clones, a clone picker per repository, the
    model picker - but asks for branches and document file names instead of a PR
    id. Both repositories are optional; fill in either or both.
    """

    ROLES = ("BE", "FE")

    def __init__(self, parent, app):
        super().__init__(parent, bg=PAL["page"])
        self.app = app
        self.mode = "single"          # "single" (one repository) or "multi" (BE + FE)
        self.detected = []            # [(name, path)] found under the working folder
        self.cards = {}
        self._detect_job = None
        lab, entry = app._lab, app._entry

        # The Start button is pinned below a scrolling body, so it stays
        # reachable in a short window however tall the form is.
        arow = tk.Frame(self, bg=PAL["page"])
        arow.pack(side="bottom", fill="x", pady=(2, 0))
        self.scroll = TopScrollFrame(self)
        self.scroll.pack(fill="both", expand=True)
        self.scroll.canvas.bind("<Configure>", self._canvas_resized, add="+")
        body = self.scroll.inner

        # ---- project ----
        pc = RoundedCard(body)
        pc.pack(fill="x", pady=(0, 6))
        pi = pc.inner
        pi.config(padx=12, pady=5)
        lab(pi, "Project", font=FONT_B, fg="text").pack(anchor="w", pady=(0, 2))
        lab(pi, "Working folder").pack(anchor="w", pady=(0, 4))
        frow = tk.Frame(pi, bg=PAL["card"])
        frow.pack(fill="x")
        self.proj_var = tk.StringVar(value=_default_project_dir())
        entry(frow, self.proj_var, mono=True).pack(side="left", fill="x", expand=True,
                                                   ipady=3, padx=(0, 10))
        RoundedButton(frow, text="Browse", command=self._browse, style="outline",
                      height=32, width=110).pack(side="left")
        self.hint = self._hint_label(pi, "", pady=(4, 0))
        # Who owns the request: the person responsible for the document and for
        # answering the review - not the reviewer (that is whoever runs PRISM). Required,
        # and typed afresh for every review: a name carried over from the last one is
        # how a review ends up under the wrong owner.
        lab(pi, "Owner of this review request").pack(anchor="w", pady=(8, 2))
        self.owner_var = tk.StringVar(value="")
        entry(pi, self.owner_var).pack(fill="x", ipady=3)
        self._hint_label(pi, "The person responsible for the document and for answering "
                             "the review. Shown on the chat card and in the document.",
                         pady=(2, 0))

        # ---- the repositories whose documents are reviewed ----
        self.reporow = tk.Frame(body, bg=PAL["page"])
        self.reporow.pack(fill="x", pady=(0, 6))
        self.reporow.columnconfigure(0, weight=1, uniform="doc")
        self.reporow.columnconfigure(1, weight=1, uniform="doc")
        for col, role in enumerate(self.ROLES):
            self.cards[role] = self._build_card(role, col)

        # ---- requirements + instructions (left), model + stages (right) ----
        mid = tk.Frame(body, bg=PAL["page"])
        mid.pack(fill="x", pady=(0, 6))
        mid.columnconfigure(0, weight=1, uniform="dmid")
        mid.columnconfigure(1, weight=1, uniform="dmid")

        rc = RoundedCard(mid)
        rc.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        ri = rc.inner
        ri.config(padx=12, pady=6)
        lab(ri, "Requirements (optional)", font=FONT_B, fg="text").pack(anchor="w")
        self._hint_label(ri, "The folder holding the requirements the documents were "
                             "decomposed from.", font=FONT_S, pady=(0, 4))
        self.req_var = tk.StringVar(value="")
        rrow = tk.Frame(ri, bg=PAL["card"])
        rrow.pack(fill="x")
        entry(rrow, self.req_var, mono=True).pack(side="left", fill="x", expand=True,
                                                  ipady=3, padx=(0, 8))
        RoundedButton(rrow, text="Browse", command=self._browse_requirements,
                      style="outline", height=30, width=90, font=FONT_S).pack(side="left")
        # Or (and) Jira tickets: either is enough. PRISM reads them read-only when the
        # job starts (jiraread.py); the address and token are set in Settings → Jira.
        jrow = tk.Frame(ri, bg=PAL["card"])
        jrow.pack(fill="x", pady=(6, 0))
        lab(jrow, "Jira ID").pack(side="left", padx=(0, 8))
        self.jira_var = tk.StringVar(value="")
        entry(jrow, self.jira_var, mono=True).pack(side="left", fill="x", expand=True, ipady=3)
        # And Google Docs links, read read-only the same way (gdocs.py; Settings → Google Docs).
        grow = tk.Frame(ri, bg=PAL["card"])
        grow.pack(fill="x", pady=(6, 0))
        lab(grow, "Google Docs").pack(side="left", padx=(0, 8))
        self.gdocs_var = tk.StringVar(value="")
        entry(grow, self.gdocs_var, mono=True).pack(side="left", fill="x", expand=True,
                                                    ipady=3)
        self._hint_label(ri, "A folder, Jira IDs (ABC-123), Google Docs links, or any mix: "
                             "the review checks the documents satisfy all of them. Without, "
                             "it checks them against the codebase alone.", pady=(2, 0))
        lab(ri, "Custom instructions (optional)").pack(anchor="w", pady=(8, 2))
        self.instr_text = self._text_box(ri, 3)
        self._hint_label(ri, "e.g. \"pay extra attention to the payment retries\" or "
                             "\"ignore the glossary\"", pady=(2, 0))

        mc = RoundedCard(mid)
        mc.grid(row=0, column=1, sticky="nsew", padx=(5, 0))
        mi = mc.inner
        mi.config(padx=12, pady=6)
        mhead = tk.Frame(mi, bg=PAL["card"])
        mhead.pack(fill="x")
        lab(mhead, "Reviewer", font=FONT_B, fg="text").pack(side="left")
        # The roles are a multi-select: each button toggles its role, at least one stays
        # on. All three by default (a Comprehensive review), or what the `persona`
        # setting in ~/.prism/config.json says.
        self.persona_var = tk.StringVar(value=DR.DEFAULT_PERSONA)
        prow = tk.Frame(mi, bg=PAL["card"])
        prow.pack(fill="x", pady=(4, 0))
        self.persona_btns = {}
        for key, width in (("ba", 132), ("architect", 100), ("qa", 60)):
            btn = RoundedButton(prow, text=DR.PERSONAS[key]["label"], height=28, width=width,
                                font=FONT_S, command=lambda k=key: self._toggle_persona(k))
            btn.pack(side="left", padx=(0, 6))
            self.persona_btns[key] = btn
        self.persona_hint = self._hint_label(mi, "", pady=(4, 4))
        # How deep each role looks: click a role's button to step Shallow > Medium > Deep.
        # Only the picked roles' levels apply; security, scalability, stability and the
        # project's standards are reported at every level.
        self.scrutiny = {k: DR.scrutiny_of(saved_scrutiny(), k) for k in DR.COMPREHENSIVE_ORDER}
        srow = tk.Frame(mi, bg=PAL["card"])
        srow.pack(fill="x")
        self.scrutiny_btns = {}
        # Narrow on purpose: the form must fit the smallest window with Windows' wider fonts.
        for key, width in (("ba", 92), ("architect", 104), ("qa", 88)):
            btn = RoundedButton(srow, text="", height=26, width=width, font=FONT_XS,
                                command=lambda k=key: self._cycle_scrutiny(k))
            btn.pack(side="left", padx=(0, 6))
            self.scrutiny_btns[key] = btn
        self.scrutiny_hint = self._hint_label(mi, "", pady=(4, 6))
        self._set_persona(saved_persona())
        self.model_picker = Picker(mi, title="SELECT MODEL", empty_label=default_model_label,
                                   group_key=None, empty_hint="Loading models…")
        self.model_picker.pack(fill="x", pady=(0, 4))
        self.model_picker.set_custom(gui_default_model())
        self.commit_var = tk.BooleanVar(value=True)
        self.push_var = tk.BooleanVar(value=True)
        self.dry_var = tk.BooleanVar(value=False)
        CheckRow(mi, "Commit the review comments to the branch",
                 self.commit_var, on_change=self._sync_stages).pack(anchor="w")
        self.push_row = CheckRow(mi, "Push the commit to the remote", self.push_var)
        self.push_row.pack(anchor="w")
        self.dry_row = CheckRow(mi, "Dry run - review only, write nothing", self.dry_var,
                                muted=True, on_change=self._sync_stages)
        self.dry_row.pack(anchor="w")
        self._hint_label(mi, "The review is written into each document as a \"PRISM review "
                             "comments\" section, to aid your own review - not replace "
                             "it.", pady=(6, 0))
        self._sync_stages()

        # ---- actions ----
        self.run_btn = RoundedButton(arow, text="▶  Start Prisming", command=app._start,
                                     style="primary", height=38, radius=10,
                                     font=(_FAMILY, _pt(11), "bold"))
        self.run_btn.pack(side="left", fill="x", expand=True)
        Tooltip(self.run_btn, lambda: "Ctrl+Enter")
        RoundedButton(arow, text="Cancel", command=app._cancel_new, style="outline",
                      height=38, radius=10, font=FONT_B,
                      width=120).pack(side="left", padx=(8, 0))
        self.proj_var.trace_add("write", self._on_proj_changed)
        self.refresh_detection()

    # ----- building blocks -----
    def _hint_label(self, parent, text, font=FONT_XS, fg="muted", pady=(0, 0),
                    inline=False):
        """A note that wraps to its card, packed by this call.

        It asks for almost no width of its own (width=1) and stretches to the
        card. Left to ask for its text, a wrapping label requests its whole
        wraplength, so a card could never get narrower than it had once been
        and the row grew past the window."""
        lb = self.app._lab(parent, text, font=font, fg=fg)
        lb.config(justify="left", anchor="w", width=1, wraplength=200)
        # inline: beside a sibling (a button) instead of on its own line.
        lb.pack(fill="x", anchor="w", pady=pady,
                **({"side": "left", "expand": True} if inline else {}))
        # Wraps to the width the label actually gets, wherever it sits.
        lb.bind("<Configure>", lambda e, w=lb: w.config(wraplength=max(80, e.width - 4)))
        return lb

    def _text_box(self, parent, height):
        # width=1: a Text asks for 80 characters by default, which made each
        # card demand more than half the window and the two overlap.
        box = tk.Text(parent, height=height, width=1, font=FONT_S, bg=PAL["field"],
                      fg=PAL["text"],
                      insertbackground=PAL["text"], relief="flat", wrap="word",
                      highlightthickness=1, highlightbackground=PAL["border"],
                      highlightcolor=PAL["accent"])
        box.pack(fill="x")
        box.bind("<Control-Return>", self.app._start_hotkey)
        box.bind("<Control-KP_Enter>", self.app._start_hotkey)
        return box

    def _build_card(self, role, col):
        app = self.app
        card = RoundedCard(self.reporow)
        inner = card.inner
        inner.config(padx=12, pady=6)
        title = app._lab(inner, "", font=FONT_B, fg="text")
        title.pack(anchor="w")
        sub = self._hint_label(inner, "Optional - leave empty to skip this repository.",
                               pady=(0, 4))
        app._lab(inner, "Clone").pack(anchor="w", pady=(0, 2))
        picker = Picker(inner, title="SELECT CLONE", empty_label="Select clone…",
                        group_key=lambda m: "", empty_hint="No clones detected")
        picker.pack(fill="x")
        app._lab(inner, "Branch").pack(anchor="w", pady=(6, 2))
        branch_var = tk.StringVar()
        app._entry(inner, branch_var, mono=True).pack(fill="x", ipady=3)
        app._lab(inner, "Document file name(s)").pack(anchor="w", pady=(6, 2))
        files = self._text_box(inner, 3)
        # Under the box it belongs to - beside the label it sat right below the
        # Branch field and read as that field's button.
        brow = tk.Frame(inner, bg=PAL["card"])
        brow.pack(fill="x", pady=(4, 0))
        # Two ways in, named for where the files come from: documents on the branch,
        # picked inside the selected clone, or files from anywhere on this machine.
        browse = RoundedButton(brow, text="Browse repository…",
                               command=lambda r=role: self._browse_files(r),
                               style="outline", height=26, width=156, font=FONT_XS)
        browse.pack(side="left", padx=(0, 8))
        upload = RoundedButton(brow, text="Select Files",
                               command=lambda r=role: self._upload_files(r),
                               style="outline", height=26, width=108, font=FONT_XS)
        upload.pack(side="left", padx=(0, 8))
        self._hint_label(brow, "Browse repository picks documents in the selected clone, "
                               "or type their paths from the repository root (one per line "
                               "or comma separated). Select Files adds files from anywhere "
                               "on this machine, including ones that are not on the branch.",
                         inline=True)
        # Uploaded documents: listed by name, each removable, each with an optional
        # path to commit it to - empty until the person fills it in (FR-DOC-IN-10).
        ulist = tk.Frame(inner, bg=PAL["card"])
        ulist.pack(fill="x", pady=(4, 0))
        uhint = self._hint_label(inner, "", pady=(2, 0))
        return {"card": card, "title": title, "sub": sub, "picker": picker,
                "branch": branch_var, "files": files, "browse": browse, "upload": upload,
                "col": col, "ulist": ulist, "uhint": uhint, "uploads": []}

    PERSONA_HINTS = {
        "ba": "Functional: do the requirements and the document align, with each other and "
              "with what the code does?",
        "architect": "Technical: is the proposal valid and consistent with the codebase's "
                     "patterns, without security holes or bugs?",
        "qa": "Quality: what could this break, and can it be tested?",
    }

    def _toggle_persona(self, key):
        """Turn one role on or off; the last one left on stays on."""
        picked = set(DR.lenses_of(self.persona_var.get())) ^ {key}
        if picked:
            self._set_persona(DR.persona_of(picked))

    def _set_persona(self, persona):
        self.persona_var.set(persona)
        lenses = DR.lenses_of(persona)
        for k, btn in self.persona_btns.items():
            btn.set_selected(k in lenses)
        if len(lenses) == 1:
            what = self.PERSONA_HINTS[lenses[0]]
        else:
            what = (f"{DR.persona_label(persona)}: "
                    + ", ".join(DR.PERSONAS[k]["label"] for k in lenses)
                    + " review side by side, each written to the document as its own section.")
        self.persona_hint.config(text=what + "  Security, stability and "
                                 "scalability are always checked.")
        self._refresh_scrutiny()

    SCRUTINY_SHORT = {"ba": "BA", "architect": "Arch", "qa": "QA"}

    def _cycle_scrutiny(self, key):
        """Step one role's level: Shallow, Medium, Deep, and round again."""
        levels = DR.SCRUTINY_LEVELS
        self.scrutiny[key] = levels[(levels.index(self.scrutiny[key]) + 1) % len(levels)]
        self._refresh_scrutiny()

    def _refresh_scrutiny(self):
        lenses = DR.lenses_of(self.persona_var.get())
        for k, btn in self.scrutiny_btns.items():
            btn.set_text(f"{self.SCRUTINY_SHORT[k]} · {DR.SCRUTINY_LABELS[self.scrutiny[k]]}")
            btn.set_enabled(k in lenses)
        levels = {self.scrutiny[k] for k in lenses}
        what = (DR.SCRUTINY_HINTS[next(iter(levels))] if len(levels) == 1 else
                "Each role looks as deep as its own level says.")
        self.scrutiny_hint.config(text="Scrutiny: " + what + "  Click a role to change its "
                                  "level; security, scalability, stability and standards "
                                  "are reported at every level.")

    def _sync_stages(self):
        """Push needs a commit, and neither means anything in a dry run."""
        dry = self.dry_var.get()
        committing = self.commit_var.get() and not dry
        self.push_row.set_enabled(committing)

    def pickers(self):
        return [c["picker"] for c in self.cards.values()] + [self.model_picker]

    # ----- working folder and clones -----
    def _dialog(self, fn, done):
        """Run a blocking native dialog off the UI thread, then call done(result)
        on it. Tk must only be touched from this thread, so the answer is polled."""
        app = self.app
        if app._browsing:
            return
        app._browsing = True
        box = {}

        def work():
            box["result"] = fn()

        worker = threading.Thread(target=work, daemon=True)
        worker.start()

        def poll():
            if worker.is_alive():
                self.after(100, poll)
                return
            app._browsing = False
            done(box.get("result"))
        self.after(100, poll)

    def _browse_folder(self, title, start, apply):
        """Pick a folder with the platform's own chooser (Tk's as the fallback)."""
        def finish(path):
            if path is None:         # no native chooser, or it could not open
                path = filedialog.askdirectory(title=title, initialdir=start or None)
            if path:
                apply(path)
        if not folderpicker.native_available():
            return finish(None)
        self._dialog(lambda: folderpicker.pick_folder(title, start), finish)

    def _browse(self):
        def chosen(folder):
            self.proj_var.set(folder)
            CFG.set_last_folder(folder)
        self._browse_folder("Select project root folder", self.proj_var.get().strip(), chosen)

    def _clone_paths(self):
        """Roots a picked path may be made relative to: the chosen clones, then the
        working folder."""
        by_name = dict(self.detected)
        roots = [by_name[c["picker"].get().strip()] for c in self.cards.values()
                 if c["picker"].get().strip() in by_name]
        wd = self.proj_var.get().strip()
        return roots + ([wd] if wd else [])

    def _browse_requirements(self):
        start = self.proj_var.get().strip()
        roots = self._clone_paths()
        self._browse_folder(
            "Select the requirements folder", roots[0] if roots else start,
            lambda path: self.req_var.set(DR.relativise_folder(path, roots)))

    def _browse_files(self, role):
        """Pick several documents at once; they are added as repository-relative
        paths, next to anything already typed."""
        card = self.cards[role]
        repo = dict(self.detected).get(card["picker"].get().strip())
        if not repo:
            show_warning(self.app, "Clone",
                         "Select the clone first - file paths are taken relative to it.")
            return
        title = "Select the document(s) to review"

        def finish(paths):
            if paths is None:        # no native chooser, or it could not open
                paths = list(filedialog.askopenfilenames(title=title, initialdir=repo))
            if not paths:
                return
            rels, skipped = DR.repo_relative(paths, repo)
            have = list(DR.parse_files(card["files"].get("1.0", "end")))
            merged = have + [r for r in rels if r not in have]
            # Built before the box is touched: nothing typed is lost if it fails.
            card["files"].delete("1.0", "end")
            card["files"].insert("1.0", "\n".join(merged))
            if skipped:
                show_warning(self.app, "Outside the repository",
                             "These are not inside the selected repository, so they were "
                             "not added:\n\n" + "\n".join(skipped[:8]))
        if not folderpicker.native_available():
            return finish(None)
        self._dialog(lambda: folderpicker.pick_files(title, repo), finish)

    # ----- uploaded documents -----
    def _upload_files(self, role):
        title = "Select the document(s) to review"
        start = self.proj_var.get().strip() or str(Path.home())

        def finish(paths):
            if paths is None:        # no native chooser, or it could not open
                paths = list(filedialog.askopenfilenames(title=title, initialdir=start))
            if paths:
                self.add_uploads(role, paths)
        if not folderpicker.native_available():
            return finish(None)
        self._dialog(lambda: folderpicker.pick_files(title, start), finish)

    def add_uploads(self, role, paths):
        """Add files picked with Select Files to a card's list. One pick may hold several
        files; they join the list, never replace it (FR-DOC-IN-3). A type a review cannot
        read is named on the form and not added (FR-DOC-IN-4)."""
        card = self.cards[role]
        have = {u["path"] for u in card["uploads"]}
        refused, in_repo = [], []
        clone = dict(self.detected).get(card["picker"].get().strip())
        for raw in paths or []:
            path = native_path(str(raw))
            if not path:
                continue
            p = Path(path)
            bad = DR.upload_type_problem(p)
            if bad or not p.is_file():
                refused.append(bad or f"{p.name}: not a file.")
                continue
            path = str(p.resolve())
            if clone:
                rels, _skipped = DR.repo_relative([path], clone)
                if rels:
                    # Inside the selected repository: a document on the branch, as the
                    # command line treats it - and never a review copy in your checkout.
                    in_repo += rels
                    continue
            if path in have:
                continue
            have.add(path)
            self._add_upload_row(card, path, "")
        if in_repo:
            typed = list(DR.parse_files(card["files"].get("1.0", "end")))
            merged = typed + [r for r in in_repo if r not in typed]
            card["files"].delete("1.0", "end")
            card["files"].insert("1.0", "\n".join(merged))
        card["uhint"].config(text="Not added - " + " ".join(refused) if refused else "",
                             fg=PAL["bad"] if refused else PAL["muted"])
        self.app._repaint(card["card"])

    def _add_upload_row(self, card, path, dest):
        row = tk.Frame(card["ulist"], bg=PAL["card"])
        row.pack(fill="x", pady=1)
        name = tk.Label(row, text="⬆ " + Path(path).name, font=FONT_S, bg=PAL["card"],
                        fg=PAL["text"], anchor="w")
        name.pack(side="left")
        Tooltip(name, lambda p=path: p)
        dest_var = tk.StringVar()
        item = {"path": path, "dest": dest_var, "row": row}
        rm = tk.Label(row, text="✕", font=FONT_S, bg=PAL["card"], fg=PAL["muted"],
                      cursor="hand2", padx=6)
        rm.pack(side="right")
        rm.bind("<Button-1>", lambda _e, c=card, i=item: self._remove_upload(c, i))
        entry = self.app._entry(row, dest_var, mono=True)
        entry.pack(side="right", fill="x", expand=True, ipady=1, padx=(8, 0))
        _add_placeholder(entry, "commit to (optional): path/in/repo" + Path(path).suffix)
        if dest:
            entry.delete(0, "end")
            entry.insert(0, dest)
            entry._has_ph = False  # noqa: SLF001
            entry.config(fg=PAL["text"])
        item["entry"] = entry
        card["uploads"].append(item)

    def _remove_upload(self, card, item):
        if item in card["uploads"]:
            card["uploads"].remove(item)
        item["row"].destroy()
        self.app._repaint(card["card"])

    def _uploads_of(self, role):
        return tuple(DR.Upload(u["path"], _entry_value(u["entry"]).strip())
                     for u in self.cards[role]["uploads"])

    def _canvas_resized(self, _e):
        self.scroll._fit_region()

    def _on_proj_changed(self, *_a):
        if self._detect_job is not None:
            try:
                self.after_cancel(self._detect_job)
            except Exception:  # noqa: BLE001
                pass
        self._detect_job = self.after(400, self.refresh_detection)

    def _set_hint(self, text, colour):
        self.hint.config(text=text, fg=PAL[colour])

    def refresh_detection(self):
        """Scan the working folder, the same way the pull-request form does.

        The root is itself a repository, or holds at most one: a single
        repository, one card. Two or more clones: a Backend and a Frontend card,
        pre-filled from folder-name conventions.
        """
        self._detect_job = None
        raw = self.proj_var.get().strip()
        base = Path(native_path(raw)) if raw else None
        self.detected = []
        if base is None or not base.is_dir():
            self.mode = "single"
            self._layout()
            self._set_hint("Select your project folder to begin - PRISM scans it for git "
                           "clones." if base is None else "Select a valid root folder.",
                           "muted" if base is None else "bad")
            return
        resolved = base.resolve()
        found = detect_local_repos(str(base))
        subs = [(n, p) for n, p in found if Path(p) != resolved]
        if (base / ".git").exists() or len(subs) <= 1:
            self.mode = "single"
            self.detected = found if (base / ".git").exists() else subs
            self._layout()
            if self.detected:
                name = self.detected[0][0]
                self.cards["BE"]["picker"].set_models([n for n, _ in self.detected])
                self.cards["BE"]["picker"].set_custom(name)
                self._set_hint(f"Single repository: {name}.", "muted")
            else:
                self._set_hint("No local clones found. Upload the document(s) to review "
                               "them without a codebase, or pick a folder with a clone.",
                               "warn")
        else:
            self.mode = "multi"
            self.detected = subs
            names = [n for n, _ in subs]
            for c in self.cards.values():
                c["picker"].set_models(names)
            be = next((n for n in names if _guess_role(n) == "BE"), "")
            fe = next((n for n in names if _guess_role(n) == "FE"), "")
            if be and not fe and len(names) == 2:
                fe = next(n for n in names if n != be)
            if fe and not be and len(names) == 2:
                be = next(n for n in names if n != fe)
            # The project's own mapping wins over the guess.
            be = self._project_role("BE", names) or be
            fe = self._project_role("FE", names) or fe
            if be:
                self.cards["BE"]["picker"].set_custom(be)
            if fe:
                self.cards["FE"]["picker"].set_custom(fe)
            self._layout()
            self._set_hint(f"{len(subs)} clones detected - fill in the repository or "
                           f"repositories whose documents you want reviewed.", "muted")

    def _layout(self):
        be, fe = self.cards["BE"], self.cards["FE"]
        if self.mode == "multi":
            be["title"].config(text="Backend repository")
            # columnspan is stated every time: grid keeps the options of the last
            # call, and a leftover span of 2 from the single-repo layout left the
            # Backend card full width underneath the Frontend one.
            be["card"].grid(row=0, column=0, columnspan=1, sticky="nsew", padx=(0, 5))
            fe["title"].config(text="Frontend repository")
            fe["card"].grid(row=0, column=1, columnspan=1, sticky="nsew", padx=(5, 0))
            be["sub"].config(text="Optional - leave empty to skip this repository.")
        else:
            be["title"].config(text="Repository")
            be["sub"].config(text="The branch and documents to review.")
            be["card"].grid(row=0, column=0, columnspan=2, sticky="nsew", padx=0)
            fe["card"].grid_remove()
        self.app._repaint(self.reporow)

    # ----- reading the form -----
    def _active(self):
        return ("BE",) if self.mode == "single" else self.ROLES

    def _used(self, role):
        c = self.cards[role]
        return bool(c["branch"].get().strip() or DR.parse_files(c["files"].get("1.0", "end"))
                    or c["uploads"])

    def _no_repo(self):
        """True when this is a review of uploaded files with no repository at all
        (FR-DOC-IN-7): one card, uploads only, no clone, branch or typed path."""
        if self.mode != "single":
            return False
        c = self.cards["BE"]
        return bool(c["uploads"]) and not (
            dict(self.detected).get(c["picker"].get().strip())
            or c["branch"].get().strip() or DR.parse_files(c["files"].get("1.0", "end")))

    def problem(self):
        """(title, message) for what is wrong with the form, or None when ready."""
        if not CFG.clean_username(self.owner_var.get()):
            return "Owner", ("Enter the owner of this review request - the person responsible "
                             "for the document and for answering the review.")
        try:
            jira_ids = JIRA.parse_ids(self.jira_var.get())
        except ValueError as e:
            return "Jira ID", str(e)
        if jira_ids and JIRA.problem():
            return "Jira", JIRA.problem()
        try:
            gdoc_ids = GDOCS.parse_ids(self.gdocs_var.get())
        except ValueError as e:
            return "Google Docs", str(e)
        if gdoc_ids and GDOCS.problem():
            return "Google Docs", GDOCS.problem()
        if self._no_repo():
            for u in self._uploads_of("BE"):
                if u.dest:
                    return "Uploaded documents", (f"{u.name}: a path to commit to needs a "
                                                  f"repository and a branch.")
            return None
        if not Path(self.proj_var.get().strip()).is_dir():
            return "Project folder", "Pick a valid root folder first."
        by_name = dict(self.detected)
        if not by_name:
            return "Repository", ("No local clone was found in that folder. A document "
                                  "review reads, commits and pushes in a local clone.")
        used = [r for r in self._active() if self._used(r)]
        if not used:
            return "Documents", ("Enter a branch and the document file name(s) to review"
                                 + (" - for either or both repositories."
                                    if self.mode == "multi" else "."))
        seen = {}
        for role in used:
            c = self.cards[role]
            label = "Repository" if self.mode == "single" else (
                "Backend" if role == "BE" else "Frontend")
            name = c["picker"].get().strip()
            if name not in by_name:
                return label, f"Select the {label.lower()} clone."
            bad = DR.check_branch(c["branch"].get())
            if bad:
                return label, f"{bad[0].upper()}{bad[1:]}."
            if not DR.parse_files(c["files"].get("1.0", "end")) and not c["uploads"]:
                return label, "Enter or upload the document(s) to review."
            if by_name[name] in seen:
                return "Mapping", "Backend and Frontend point to the same clone."
            seen[by_name[name]] = role
        return None

    def build_spec(self):
        by_name = dict(self.detected)
        targets = []
        if self._no_repo():
            targets.append(DR.DocTarget(role=DR.ROLE_NONE, repo_name="", local_repo="",
                                        branch="", files=(), uploads=self._uploads_of("BE")))
        for role in (() if targets else self._active()):
            if not self._used(role):
                continue
            c = self.cards[role]
            name = c["picker"].get().strip()
            targets.append(DR.DocTarget(
                role="repo" if self.mode == "single" else role, repo_name=name,
                local_repo=by_name[name], branch=c["branch"].get().strip(),
                files=DR.parse_files(c["files"].get("1.0", "end")),
                uploads=self._uploads_of(role)))
        proj = self.proj_var.get().strip()
        CFG.set_last_folder(proj)
        return DR.DocJobSpec(
            owner=self.owner_var.get(),
            project_dir=proj if Path(proj).is_dir() else "", targets=tuple(targets),
            requirements_path=self.req_var.get().strip(), persona=self.persona_var.get(),
            scrutiny=DR.normalise_scrutiny(self.scrutiny),
            project_id=(getattr(self.app, "current_project", None) or {}).get("id", ""),
            jira_ids=JIRA.valid_ids(self.jira_var.get()),
            gdoc_ids=GDOCS.valid_ids(self.gdocs_var.get()),
            model=self.model_picker.get() or None,
            do_commit=self.commit_var.get(), do_push=self.push_var.get(),
            dry_run=self.dry_var.get(),
            # Read now, like the pull-request webhook: saving either in Settings takes
            # effect on the next job without a restart.
            webhook_url=CFG.get_docs_webhook_url() or None,
            reviewer=CFG.effective_username(),
            custom_instructions=self.instr_text.get("1.0", "end").strip())

    def reset(self):
        """Clear what a review request was given, for the next one.

        What the request is about never carries over - the owner above all, since a
        name left from the last review is how a review ends up under the wrong owner -
        nor do the documents, requirements, instructions or stages. What stays is how
        and where you work: the reviewer role, the model, and the working folder with
        the clones found in it.
        """
        self.owner_var.set("")
        self.req_var.set("")
        self.jira_var.set("")
        self.gdocs_var.set("")
        self.instr_text.delete("1.0", "end")
        self.commit_var.set(True)
        self.push_var.set(True)
        self.dry_var.set(False)
        self._sync_stages()
        for c in self.cards.values():
            c["branch"].set("")
            c["files"].delete("1.0", "end")
            for item in list(c["uploads"]):
                self._remove_upload(c, item)
            c["uhint"].config(text="", fg=PAL["muted"])

    def set_models(self, models, hint=None):
        self.model_picker.set_models(models)
        if hint is not None:
            self.model_picker.set_empty_hint(hint)

    def apply_project(self, project):
        """Start from a project's folder, repositories and document-review defaults
        (projects.py). Everything stays editable for this one review."""
        self.project = project
        d = project["defaults"]
        self.project_roles = (project["folder"], {r["role"]: r["name"]
                                                  for r in project["repos"]})
        if self.proj_var.get().strip() != project["folder"]:
            self.proj_var.set(project["folder"])
        self.refresh_detection()
        self._set_persona(d.get("doc_persona") or saved_persona())
        scrutiny = d.get("doc_scrutiny")
        self.scrutiny = {k: DR.scrutiny_of(scrutiny if scrutiny is not None else
                                           saved_scrutiny(), k)
                         for k in DR.COMPREHENSIVE_ORDER}
        self._refresh_scrutiny()
        self.model_picker.set_custom(d.get("doc_model") or gui_default_model())
        self.req_var.set(d.get("doc_requirements") or "")
        self.commit_var.set(d.get("doc_commit", True))
        self.push_var.set(d.get("doc_push", True))
        self.dry_var.set(d.get("doc_dry_run", False))
        self._sync_stages()
        self.instr_text.delete("1.0", "end")
        self.instr_text.insert("1.0", d.get("doc_custom_instructions") or "")

    def _project_role(self, role, names):
        """The clone the project says is `role`, when the folder is the project's."""
        folder, roles = getattr(self, "project_roles", ("", {}))
        name = roles.get(role, "")
        return name if folder and self.proj_var.get().strip() == folder and name in names \
            else ""


class App(tk.Tk):
    """Controller. Owns the jobs, the queue pump, and four sibling screens.

    Only one set of run-output widgets exists: the detail screen renders
    whichever job is selected rather than there being one screen per job.
    """

    def __init__(self):
        super().__init__(className="prism")
        # Before any widget: on X11 every widget otherwise waits on the input method.
        _quiet_input_method(self)
        # Built hidden, shown once complete: a window mapped while its hundreds of
        # widgets are still being added has the display (and on X11 the window manager)
        # lay out and draw every intermediate state - slow, flickering, and on some
        # Linux desktops a wait for the window manager that can stall start-up.
        self.withdraw()
        _resolve_fonts()          # before any widget is built
        self.title("PRISM")
        self.geometry("1020x900")
        self.minsize(900, 620)
        self.configure(bg=PAL["page"])
        self.log_q = queue.Queue()
        # Jobs are kept on disk (~/.prism/jobs): the recent ones come back on start, any
        # older one when its job ID is searched for (jobstore.py).
        self.job_store = JS.JobStore()
        self.manager = J.JobManager(self.log_q, on_outcome=self._on_job_outcome,
                                    store=self.job_store)
        # A job with no model of its own (from the queue, codegen, or a Retry on "Default
        # model") runs on the default model, named - not the engine's unnamed one.
        self.manager.default_model = CFG.default_model
        self._restore_jobs()
        self._flushed_at = 0.0
        self._disk_searched = ""
        self.codegen = None             # codegen bridge; only exists while enabled
        self._codegen_events = collections.deque(maxlen=20)
        # Reviews from the shared queue. Always built, but idle - no AWS call is made -
        # until it is turned on in Settings with a queue ARN, a signing key and clones.
        self.review_queue = RQ.QueueConsumer()
        # Jobs fetched from teammates by job ID (jobmailbox.py). Idle until a queue ARN
        # and signing key are saved.
        self.mailbox = JM.Mailbox()
        self.req_rows = {}           # job id -> RequestedRow
        self.requested_id = None     # requested job whose page is on screen
        self._req_chat_open, self._req_chat_busy = set(), set()
        self._queue_status_at = 0.0
        self._queue_check = ""          # result of the last "Check access"
        self.selected_job_id = None
        self._new_return = None      # job page "+ New job" was opened from
        self._models_retries = 0     # automatic re-asks for an empty model list
        self._models_retry_job = None
        self.last_spec = None        # seeds the next new-job form
        self.rows = {}               # job id -> JobRow
        self.cli_rows = {}           # CLI job id -> CliJobRow
        self.cli_detail_id = None    # CLI job whose conversation is on screen
        self._cli_log_pos = 0        # bytes of that job's log already shown
        self._cli_log_tail = ""      # an unfinished last line, held for the next read
        self._cli_log_at = 0.0
        self.cli_records = []        # latest read of the CLI job registry
        self.cli_pending = {}        # CLI job id -> when a retry was launched
        self._cli_poll_at = 0.0
        self._cli_seen = None        # CLI job ids already known (see _announce_new_cli_jobs)
        self._browsing = False
        self.screen = None
        self.stage_state = {}        # mirrors the displayed job, for the bar
        self._anim = 0               # spinner frame, advanced by the pump
        self._verdict_key = ""
        self._drain_job = None
        self._build()
        self.deiconify()
        # The screen showing is laid out once, now that it is on the screen.
        self.after_idle(lambda: self.screen is not None and self._repaint(self.screen))
        self._apply_window_title()
        self._apply_codegen_settings()
        self.review_queue.start()
        self.mailbox.start()
        self._drain_job = self.after(80, self._drain_logs)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        # If the last run of PRISM updated itself, the copy it replaced is
        # still sitting next to this one. It could not be deleted then - on
        # Windows it was the running process - but it can be now.
        U.cleanup_previous()
        # A quiet, once-per-launch check - the window paints first (hence the
        # delay), and the dialog itself only ever becomes visible if there is
        # actually something to tell the user about (see UpdateDialog's
        # silent mode). "Check for updates" in Help still works the same way
        # on demand.
        self.after(1500, lambda: UpdateDialog(self, self, silent=True))
        # The first time this version starts there is no name yet: ask for it once
        # the window has painted. Never asked again once answered, and it survives
        # upgrades (see config.set_username).
        self.after(250, self._ask_username_first_time)
        # Coming back to the window (or un-minimising it) is when macOS leaves
        # job rows half-painted; settle the list whenever that happens.
        for seq in ("<FocusIn>", "<Map>"):
            self.bind(seq, self._on_window_back, add="+")
        self.bind("<Control-f>", self._focus_search, add="+")

    def _on_window_back(self, event=None):
        if event is not None and event.widget is not self:
            return
        if getattr(self, "screen", None) is getattr(self, "jobs_screen", object()):
            self._settle_jobs_list()

    # ----- themed primitives -----
    def _lab(self, parent, text, font=None, fg="muted", bg="card"):
        lb = tk.Label(parent, text=text, font=font or FONT_XS, bg=PAL[bg], fg=PAL[fg])
        lb._roles = {"bg": bg, "fg": fg}  # noqa: SLF001
        return lb

    def _entry(self, parent, var=None, font=None, width=None, mono=False):
        e = tk.Entry(parent, textvariable=var,
                     font=_mono() if mono else (font or FONT),
                     bg=PAL["field"], fg=PAL["text"], insertbackground=PAL["text"],
                     relief="flat", highlightthickness=1,
                     highlightbackground=PAL["border"], highlightcolor=PAL["accent"])
        if width:
            e.config(width=width)
        e._roles = {"bg": "field", "fg": "text",  # noqa: SLF001
                    "insertbackground": "text",
                    "highlightbackground": "border", "highlightcolor": "accent"}
        return e

    # ----- layout -----
    def _build(self):
        root = tk.Frame(self, bg=PAL["page"])
        root.pack(fill="both", expand=True, padx=14, pady=8)

        # ---- header: identity, live job tally, and the back affordance ----
        h = tk.Frame(root, bg=PAL["page"])
        h.pack(fill="x", pady=(0, 6))
        self._badge = tk.Canvas(h, width=32, height=32, highlightthickness=0, bd=0)
        self._badge.pack(side="left")
        titles = tk.Frame(h, bg=PAL["page"])
        titles.pack(side="left", padx=(12, 0))
        self._title_lb = tk.Label(titles, text="PRISM", font=TITLE_F,
                                  bg=PAL["page"], fg=PAL["text"])
        self._title_lb.pack(anchor="w")
        self.pill = StatusPill(h)
        self.pill.pack(side="right")
        self.pill.set("Idle", "muted")
        self.help_btn = RoundedButton(h, text="?  Help", style="outline", height=30,
                                      width=92, font=FONT_S, command=self.show_help)
        self.help_btn.pack(side="right", padx=(0, 10))
        self.settings_btn = RoundedButton(h, text="Settings", style="outline", height=30,
                                          width=96, font=FONT_S, command=self.show_settings)
        self.settings_btn.pack(side="right", padx=(0, 10))
        self.cli_btn = RoundedButton(h, text="CLI jobs", style="outline", height=30,
                                     width=110, font=FONT_S, command=self.show_cli)
        self.cli_btn.pack(side="right", padx=(0, 10))
        # Projects: the level above jobs (projects.py).
        self.projects_btn = RoundedButton(h, text="Projects", style="outline", height=30,
                                          width=100, font=FONT_S,
                                          command=self.show_projects)
        self.projects_btn.pack(side="right", padx=(0, 10))
        Tooltip(self.pill, self._tally_tooltip)
        self.back_btn = RoundedButton(h, text="←  Jobs", style="outline", height=30,
                                      width=100, font=FONT_S, command=self.show_jobs)
        # packed/unpacked by the router

        # ---- footer: the version, quiet, out of the way ----
        foot = tk.Frame(root, bg=PAL["page"])
        foot.pack(side="bottom", fill="x", pady=(4, 0))
        self.version_lb = tk.Label(foot, text=f"v{APP_VERSION}", font=FONT_XS,
                                   bg=PAL["page"], fg=PAL["muted"], cursor="hand2")
        self.version_lb.pack(side="right")
        self.version_lb.bind("<Button-1>", lambda _e: self.show_help())
        self.version_lb.bind("<Enter>", lambda e: e.widget.config(fg=PAL["accent"]))
        self.version_lb.bind("<Leave>", lambda e: e.widget.config(fg=PAL["muted"]))
        # Faint and always there: the verdicts and findings above are an AI's.
        self.disclaimer_lb = tk.Label(
            foot, text="PRISM is an AI and can make mistakes. Check its findings before "
                       "you act on them.", font=FONT_XS, bg=PAL["page"], fg=PAL["muted"],
            anchor="w")
        self.disclaimer_lb.pack(side="left", fill="x", expand=True)

        # ---- one container, three sibling screens, one mapped at a time ----
        self.container = tk.Frame(root, bg=PAL["page"])
        self.container.pack(fill="both", expand=True)

        self.jobs_screen = tk.Frame(self.container, bg=PAL["page"])
        self.new_screen = tk.Frame(self.container, bg=PAL["page"])
        self.detail_screen = tk.Frame(self.container, bg=PAL["page"])
        self.help_screen = tk.Frame(self.container, bg=PAL["page"])
        self.settings_screen = tk.Frame(self.container, bg=PAL["page"])
        self.cli_screen = tk.Frame(self.container, bg=PAL["page"])
        self.cli_detail_screen = tk.Frame(self.container, bg=PAL["page"])
        self.requested_screen = tk.Frame(self.container, bg=PAL["page"])
        self._requested_built = False       # built the first time a job is opened
        self.projects_screen = tk.Frame(self.container, bg=PAL["page"])
        self.project_form_screen = tk.Frame(self.container, bg=PAL["page"])

        self._projects = []
        self.current_project = None
        self._reload_projects()
        # Every job created belongs to a project, with the project's instruction files.
        self.manager.project_for = PJ.binding
        self._build_jobs_screen(self.jobs_screen)
        self._build_projects_screen(self.projects_screen)
        # The project page is built the first time it opens: most starts never need it,
        # and every widget costs a start-up round trip to the display.
        self._project_form_built = False
        self._build_cli_detail_screen(self.cli_detail_screen)
        self._build_cli_screen(self.cli_screen)
        self._build_new_tabs(self.new_screen)
        self._build_new_screen(self.pr_form)
        self._build_detail_screen(self.detail_screen)
        self._build_help_screen(self.help_screen)
        # Settings is built the first time it opens (show_settings): its hundred-odd
        # widgets would otherwise all be created and mapped at every start, for a page
        # most starts never show. Its refreshers do nothing until then.
        self._settings_built = False
        # One wheel handler for every scrollable list, wherever the pointer is on it.
        for seq in WHEEL_SEQS:
            self.bind_all(seq, self._route_wheel, add="+")

        self._draw_badge()
        self._refresh_detection()
        self._detect_job = None
        self.proj_var.trace_add("write", self._on_proj_changed)
        self._load_models_async()
        self.show_jobs()
        # A packaged Linux build: free the unpack folders of PRISMs that were killed.
        bundle.sweep_stale_later()

    # ---------------- screen 1: the jobs list ----------------
    def _build_jobs_screen(self, parent):
        self._build_project_bar(parent)
        head = tk.Frame(parent, bg=PAL["page"])
        head.pack(fill="x", pady=(0, 8))
        tk.Label(head, text="JOBS", font=FONT_XS, bg=PAL["page"],
                 fg=PAL["muted"]).pack(side="left")
        RoundedButton(head, text="+  New job", command=self.show_new,
                      style="primary", height=32, width=130,
                      font=FONT_B).pack(side="right")
        # Clears the finished jobs of the tab showing (pull requests or documents), from
        # the list and from disk. Running jobs stay.
        RoundedButton(head, text="Clear all", command=self._clear_jobs, style="outline",
                      height=32, width=100, font=FONT_S).pack(side="right", padx=(0, 10))
        self.jobs_search = self._search_entry(head, self._refresh_jobs_list)
        self.jobs_search.pack(side="right", ipady=4, padx=(0, 10))
        # Pull-request reviews and document reviews are listed apart, one tab each.
        self.jobs_kind = "pr"
        self.jobs_tabs = self._kind_tabs(parent, self._set_jobs_kind,
                                         ("pr", "docs", "requested"))
        self.jobs_list = ScrollFrame(parent)
        self.jobs_list.pack(fill="both", expand=True)
        # Section headers for the two groups below; packed only while their
        # group has jobs (see _refresh_jobs_list).
        self.jobs_hdr_running = tk.Label(self.jobs_list.inner, text="", font=FONT_XS,
                                         bg=PAL["page"], fg=PAL["muted"], anchor="w")
        self.jobs_hdr_done = tk.Label(self.jobs_list.inner, text="", font=FONT_XS,
                                      bg=PAL["page"], fg=PAL["muted"], anchor="w")
        self.jobs_empty = tk.Label(
            self.jobs_list.inner, text=self._JOBS_EMPTY,
            font=FONT_S, bg=PAL["page"], fg=PAL["muted"], justify="center")
        # An empty tab whose jobs are elsewhere says so, and a click goes there: the other
        # tab ("kind"), or CLI jobs when only a command-line job matches a search ("cli").
        self._jobs_empty_action = None
        self.jobs_empty.bind("<Button-1>", lambda _e: self._jobs_empty_clicked())
        # Under an empty search for a full job ID: ask the team for it.
        self.request_btn = RoundedButton(
            self.jobs_list.inner, text="Request this job from the team", style="primary",
            height=32, width=270, font=FONT_B, command=self._request_searched_job)
        self.req_hdr_waiting = tk.Label(self.jobs_list.inner, text="", font=FONT_XS,
                                        bg=PAL["page"], fg=PAL["muted"], anchor="w")
        self.req_hdr_done = tk.Label(self.jobs_list.inner, text="", font=FONT_XS,
                                     bg=PAL["page"], fg=PAL["muted"], anchor="w")

    _JOBS_EMPTY = ("No jobs yet.\n\nStart one with “New job” - each pull request "
                   "runs as its own job,\nand several can run at the same time.")
    # The two kinds of job, as the list's tabs name them.
    _KIND_NAMES = {"pr": ("Pull requests", "pull-request review", "pull-request reviews"),
                   "docs": ("Document reviews", "document review", "document reviews"),
                   "requested": ("Requested jobs", "requested job", "requested jobs")}

    @staticmethod
    def _kind_of_job(job):
        return "docs" if getattr(job.spec, "kind", "pr") == "docs" else "pr"

    @staticmethod
    def _kind_of_record(record):
        return "docs" if (record.get("spec") or {}).get("kind") == "docs" else "pr"

    def _kind_tabs(self, parent, on_pick, kinds=("pr", "docs")):
        """The Pull requests | Document reviews selector above a job list."""
        bar = tk.Frame(parent, bg=PAL["page"])
        bar.pack(fill="x", pady=(0, 8))
        tabs = {}
        widths = {"pr": 160, "docs": 190, "requested": 180}
        for kind, width in ((k, widths[k]) for k in kinds):
            btn = RoundedButton(bar, text=self._KIND_NAMES[kind][0], height=30, width=width,
                                font=FONT_S, command=lambda k=kind: on_pick(k))
            btn.pack(side="left", padx=(0, 6))
            tabs[kind] = btn
        tabs["pr"].set_selected(True)
        return tabs

    def _paint_kind_tabs(self, tabs, selected, counts):
        for kind, btn in tabs.items():
            btn.set_text(f"{self._KIND_NAMES[kind][0]} · {counts.get(kind, 0)}")
            btn.set_selected(kind == selected)

    def _set_jobs_kind(self, kind):
        if kind != self.jobs_kind:
            self.jobs_kind = kind
            self.jobs_list.canvas.yview_moveto(0)
        self._refresh_jobs_list()

    def _set_cli_kind(self, kind):
        if kind != self.cli_kind:
            self.cli_kind = kind
            self.cli_list.canvas.yview_moveto(0)
        self._refresh_cli_list()

    def _jobs_empty_clicked(self):
        action = self._jobs_empty_action
        if action == "kind":
            self._set_jobs_kind("docs" if self.jobs_kind == "pr" else "pr")
        elif action == "cli":
            self._search_in_cli()
        elif action == "requested":
            self._set_jobs_kind("requested")
        elif isinstance(action, tuple) and action[0] == "project":
            self.open_project(action[1])
    _SEARCH_PLACEHOLDER = "Search by job ID"

    def _search_entry(self, parent, on_change):
        """A job-list search box: filters as you type, Escape clears it.

        The job ID on a chat card is the usual thing typed or pasted here; a pasted
        "Job ID 3f9c2a71be" or "PRISM-3f9c2a71be" works too (see jobid.normalise_query).
        """
        var = tk.StringVar()
        entry = self._entry(parent, var, width=24)
        # Held by the entry: a StringVar nobody references is deleted, and its trace
        # with it - the box would take typing and never filter.
        entry._search_var = var  # noqa: SLF001
        _add_placeholder(entry, self._SEARCH_PLACEHOLDER)
        pending = {}

        def changed(*_a):
            # Debounced: the placeholder is written into the field before it is marked
            # as one, so the text is read once that has settled - never mid-way.
            if pending.get("job") is not None:
                try:
                    self.after_cancel(pending["job"])
                except Exception:  # noqa: BLE001
                    pass
            pending["job"] = self.after(120, run)

        def run():
            pending["job"] = None
            on_change()

        def clear(_e=None):
            if _entry_value(entry):
                entry.delete(0, "end")
            return "break"
        var.trace_add("write", changed)
        entry.bind("<Escape>", clear)
        Tooltip(entry, lambda: "The job ID is on the job's chat cards and its page. "
                               "Part of it is enough.")
        return entry

    def _search_query(self, entry):
        return JID.normalise_query(_entry_value(entry))

    def _search_in_cli(self):
        """From a jobs-list search only a command-line job matched: show it there, on
        the tab of its kind."""
        text = _entry_value(self.jobs_search).strip()
        _set_entry_text(self.cli_search, text)
        query = JID.normalise_query(text)
        kinds = {self._kind_of_record(r) for r in self.cli_records if CJ.matches(r, query)}
        if kinds and self.cli_kind not in kinds:
            self.cli_kind = kinds.pop()
        self.show_cli()

    def _focus_search(self, _e=None):
        """Ctrl+F: to the search box of the job list on screen."""
        entry = {self.jobs_screen: self.jobs_search,
                 self.cli_screen: self.cli_search}.get(self.screen)
        if entry is None:
            return None
        entry.focus_set()
        entry.select_range(0, "end")
        return "break"

    # ---------------- screen 6: one command-line job, live ----------------
    def _build_cli_detail_screen(self, parent):
        card = RoundedCard(parent)
        card.pack(fill="x", pady=(0, 8))
        ci = card.inner
        ci.config(padx=12, pady=8)
        ci.columnconfigure(0, weight=1)
        # Text on top (wrapping to the card), actions on their own line below,
        # so a long title or status line never squeezes the buttons.
        self.cli_d_title = tk.Label(ci, text="", font=FONT_B, bg=PAL["card"],
                                    fg=PAL["text"], anchor="w", justify="left")
        self.cli_d_title.grid(row=0, column=0, sticky="ew")
        _wrap_to_width(self.cli_d_title)
        self.cli_d_sub = tk.Label(ci, text="", font=FONT_XS, bg=PAL["card"],
                                  fg=PAL["muted"], anchor="w", justify="left")
        self.cli_d_sub.grid(row=1, column=0, sticky="ew")
        _wrap_to_width(self.cli_d_sub)
        self.cli_d_verdict = tk.Label(ci, text="", font=FONT_S, bg=PAL["card"],
                                      fg=PAL["muted"], anchor="w", justify="left")
        self.cli_d_verdict.grid(row=2, column=0, sticky="ew", pady=(4, 0))
        _wrap_to_width(self.cli_d_verdict)
        actions = tk.Frame(ci, bg=PAL["card"])
        actions.grid(row=3, column=0, sticky="w", pady=(6, 0))
        self.cli_d_btn = RoundedButton(actions, text="Stop", style="outline", height=30,
                                       width=110, font=FONT_S, command=lambda: None)
        self.cli_d_btn.pack(side="left")
        self.cli_d_new_btn = RoundedButton(actions, text="+  New job",
                                           command=self._new_from_cli_detail,
                                           style="outline", height=30, width=110,
                                           font=FONT_S)
        self.cli_d_new_btn.pack(side="left", padx=(8, 0))

        head = tk.Frame(parent, bg=PAL["page"])
        head.pack(fill="x")
        tk.Label(head, text="OUTPUT", font=FONT_XS, bg=PAL["page"],
                 fg=PAL["muted"]).pack(side="left", padx=(4, 0))
        self.cli_chat_toggle = tk.Label(head, text="Chat ▸", font=FONT_XS, bg=PAL["page"],
                                        fg=PAL["accent_text"], cursor="hand2", padx=6)
        self.cli_chat_toggle.pack(side="right")
        self.cli_chat_toggle.bind("<Button-1>", lambda _e: self._toggle_cli_chat())
        tk.Label(head, text="Started from the command line - updates live",
                 font=FONT_XS, bg=PAL["page"], fg=PAL["muted"]).pack(side="right")
        self._link(head, "Save log…", lambda: self._save_log_bundle("cli"),
                   bg=PAL["page"]).pack(side="right", padx=(0, 12))
        # {job id: {"thread": [(role, text)], "open": bool, "busy": bool}} - in memory
        # only, like a desktop job's chat.
        self.cli_chat = {}
        self.cli_split = OutputSplit(parent, on_send=self._send_cli_chat)
        self.cli_split.pack(fill="both", expand=True, pady=(4, 0))
        body = self.cli_split.out
        self.cli_log = tk.Text(body, height=4, font=_mono(), bg=PAL["log_bg"],
                               fg=PAL["log_fg"], relief="flat", wrap="word",
                               highlightthickness=0, borderwidth=0, state="disabled")
        scroll = ThinScrollbar(body, command=self.cli_log.yview, bg_key="log_bg")
        self.cli_log.configure(yscrollcommand=scroll.set)
        self.cli_log.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y", padx=(4, 0))
        self.cli_log.tag_config("tool", foreground=PAL["muted"])
        self.cli_log.tag_config("step", foreground=PAL["accent_text"])
        self.cli_log.tag_config("ok", foreground=PAL["good"])
        self.cli_log.tag_config("warn", foreground=PAL["warn"])
        self.cli_log.tag_config("err", foreground=PAL["bad"])

    def _cli_chat_state(self, job_id):
        st = self.cli_chat.get(job_id)
        if st is None:
            # The same conversation `prism chat` keeps, so the terminal and the desktop
            # follow on from each other.
            st = self.cli_chat[job_id] = {"thread": list(CJ.read_chat(job_id)),
                                          "open": False, "busy": False}
        return st

    def _render_cli_chat(self):
        if not self.cli_detail_id:
            return
        st = self._cli_chat_state(self.cli_detail_id)
        self.cli_split.set_open(st["open"])
        self.cli_chat_toggle.config(text="◂ Hide chat" if st["open"] else "Chat ▸")
        self.cli_split.chat.render(st["thread"], busy=st["busy"])

    def _toggle_cli_chat(self):
        if not self.cli_detail_id:
            return
        st = self._cli_chat_state(self.cli_detail_id)
        st["open"] = not st["open"]
        self._render_cli_chat()

    def _send_cli_chat(self, text):
        job_id = self.cli_detail_id
        record = CJ.load(job_id) if job_id else None
        st = self._cli_chat_state(job_id) if job_id else None
        if record is None or st is None or st["busy"]:
            return False
        history = list(st["thread"])         # the conversation before this question
        st["thread"].append(("you", text))
        st["busy"] = True

        def work():
            try:
                reply, _how = PC.chat_reply(record, text, history=history)
                CJ.append_chat(job_id, ("you", text), ("chat", reply))
            except Exception as e:  # noqa: BLE001
                reply = f"I couldn't answer that just now ({str(e)[:300]})."
            self.log_q.put((None, "cli_chat", (job_id, reply)))
        threading.Thread(target=work, daemon=True).start()
        self._render_cli_chat()
        return True

    def show_cli_detail(self, job_id):
        record = next((r for r in self.cli_records if r.get("id") == job_id), None) \
            or CJ.load(job_id)
        if record is None:
            return self.show_cli()
        self._close_pickers()
        self.selected_job_id = None
        self._new_return = None
        self.cli_kind = self._kind_of_record(record)
        self._show_screen(self.cli_detail_screen)
        self.cli_detail_id = job_id
        self._cli_log_pos, self._cli_log_tail = 0, ""
        self.cli_log.config(state="normal")
        self.cli_log.delete("1.0", "end")
        self.cli_log.config(state="disabled")
        self._render_cli_detail_header()
        self._render_cli_chat()
        self._poll_cli_log(force=True)
        self._refresh_pill()

    def _render_cli_detail_header(self):
        job_id = self.cli_detail_id
        record = next((r for r in self.cli_records if r.get("id") == job_id), None)
        if record is None:
            record = CJ.load(job_id)
        if record is None:                      # removed from another window
            return self.show_cli()
        status = CJ.status_of(record)
        active = status in J.ACTIVE_STATES
        word = {J.NEEDS_INPUT: "Needs input", J.RUNNING: "Running…",
                J.STOPPING: "Stopping…", J.STOPPED: "Stopped", J.ERROR: "Error",
                J.DONE: "Finished", CJ.INTERRUPTED: "Interrupted"}.get(status, status)
        if status == J.DONE and record.get("merged") is True:
            word = "Merged ✓"
        bits = [word]
        if active and record.get("stage"):
            bits.append(record["stage"])
        if record.get("started"):
            bits.append(_since(time.time() - record["started"]))
        card_id = CJ.job_id_of(record)
        if not card_id:                          # a job from before v7.2, not yet rerun
            bits.append(f"job {job_id}")
        elif card_id == job_id:
            bits.append(f"job ID {job_id}")
        else:
            bits.append(f"job {job_id} (job ID {card_id})")
        spec = record.get("spec") or {}
        bits += [record.get("branches") or "", spec.get("region") or "",
                 f"model {spec['model']}" if spec.get("model") else "default model"]
        self.cli_d_title.config(text=CJ.label(record))
        self.cli_d_sub.config(text="  ·  ".join(b for b in bits if b))
        if record.get("verdict") and not active:
            shown = _record_verdict_text(record)
            key = _verdict_key_of(shown)
            self.cli_d_verdict.config(text=shown[:40], fg=PAL[_verdict_colour(key)])
        elif status == J.ERROR and record.get("error"):
            self.cli_d_verdict.config(text=record["error"].splitlines()[0][:60],
                                      fg=PAL["bad"])
        else:
            self.cli_d_verdict.config(text="", fg=PAL["muted"])
        if active:
            self.cli_d_btn.set_text("Stop")
            self.cli_d_btn.set_command(lambda: self._stop_cli_job(job_id))
            self.cli_d_btn.set_enabled(status in (J.RUNNING, J.NEEDS_INPUT))
        else:
            self.cli_d_btn.set_text("↻ Retry")
            self.cli_d_btn.set_command(lambda: self._retry_cli_from_detail(job_id))
            self.cli_d_btn.set_enabled(True)

    def _retry_cli_from_detail(self, job_id):
        self._retry_cli_job(job_id)
        self.show_cli()         # the new run appears in the list once it registers

    @staticmethod
    def _cli_line_tag(line):
        if line.startswith(("═══", "▸ PRISM job")):
            return "step"
        if line.startswith(("$ ", "⚙", "▸", "›")):
            return "tool"
        return _classify(line)

    def _poll_cli_log(self, force=False):
        """Append whatever the job has written since the last read.

        The job runs in another process and writes its transcript to a file,
        so tailing that file is the live view. Only new bytes are read; an
        unfinished last line is held back until its newline arrives.
        """
        job_id = self.cli_detail_id
        if job_id is None:
            return
        now = time.monotonic()
        if not force and now - self._cli_log_at < 0.7:
            return
        self._cli_log_at = now
        path = CJ.log_path(job_id)
        try:
            size = path.stat().st_size
        except OSError:
            return
        if size < self._cli_log_pos:            # the log was replaced (a retry)
            self._cli_log_pos, self._cli_log_tail = 0, ""
            self.cli_log.config(state="normal")
            self.cli_log.delete("1.0", "end")
            self.cli_log.config(state="disabled")
        if size == self._cli_log_pos:
            return
        skipped = False
        start = self._cli_log_pos
        if size - start > 400_000:              # a huge backlog: show the end of it
            start, skipped = size - 400_000, True
        try:
            with open(path, "rb") as f:
                f.seek(start)
                data = f.read(size - start)
        except OSError:
            return
        self._cli_log_pos = size
        text = self._cli_log_tail + data.decode("utf-8", errors="replace")
        lines = text.split("\n")
        self._cli_log_tail = lines.pop()        # "" when the chunk ended on a newline
        if skipped and lines:
            lines = ["… earlier output omitted …"] + lines[1:]
        if not lines:
            return
        at_end = self.cli_log.yview()[1] >= 0.98
        self.cli_log.config(state="normal")
        for line in lines:
            self.cli_log.insert("end", line + "\n", self._cli_line_tag(line) or "")
        self.cli_log.config(state="disabled")
        if at_end:
            self.cli_log.see("end")

    # ---------------- jobs requested from the team ----------------
    def _requested_rows(self, records):
        """(waiting rows, answered rows, any new) for the Requested jobs tab."""
        held = {r["job_id"] for r in self.mailbox.store.records()}
        for job_id in [i for i in self.req_rows if i not in held]:
            self.req_rows.pop(job_id).destroy()
        waiting, answered, made = [], [], False
        for record in records:
            job_id = record["job_id"]
            row = self.req_rows.get(job_id)
            if row is None:
                row = self.req_rows[job_id] = RequestedRow(
                    self.jobs_list.inner, job_id, on_open=self.show_requested,
                    on_again=self._request_job, on_remove=self._remove_requested)
                made = True
            row.refresh(record, self.mailbox.error)
            (waiting if record.get("status") == JM.WAITING else answered).append(row)
        return waiting, answered, made

    def _requested_empty_text(self, query):
        if query:
            return f"No requested job has a job ID matching “{query}”."
        if not self.mailbox.ready:
            return ("No requested jobs.\n\nTo fetch a teammate's job by its ID, save the "
                    "queue ARN and signing key in\nSettings → Reviews from the queue → "
                    "Set up…, and tick “Request and share jobs by job ID”.")
        return ("No requested jobs.\n\nSearch for a job ID that is not on this machine to "
                "request it from your team.")

    def _request_searched_job(self):
        job_id = self._search_query(self.jobs_search)
        if not JID.valid(job_id):
            return
        self.jobs_search.delete(0, "end")
        _restore_placeholder(self.jobs_search)
        self._request_job(job_id)

    def _request_job(self, job_id):
        """Ask the team for a job. Returns at once; the answer arrives on its own."""
        if self.mailbox.request(job_id) is None:
            show_warning(self, "Cannot request the job",
                         "Save the queue ARN and signing key under Settings → Reviews from "
                         "the queue → Set up…, and tick “Request and share jobs by job ID”.")
            return
        self.jobs_kind = "requested"
        if self.screen is self.requested_screen:
            self._render_requested()
        else:
            self.show_jobs()

    def _remove_requested(self, job_id):
        self.mailbox.remove(job_id)
        self._req_chat_open.discard(job_id)
        if self.screen is self.requested_screen:
            self.show_jobs()
        else:
            self._refresh_jobs_list()

    def _clear_requested(self):
        done = [r["job_id"] for r in self.mailbox.store.records()
                if r.get("status") != JM.WAITING]
        if not done or not ask_confirm(
                self, "Clear all",
                "Remove every answered request, with the details received and their chats, "
                "from this machine? Requests still waiting are kept.",
                confirm="Remove", cancel="Keep"):
            return
        for job_id in done:
            self.mailbox.remove(job_id)
        self._refresh_jobs_list()

    def _drain_mailbox(self):
        """What the mailbox thread has to say. UI thread."""
        changed = False
        while True:
            try:
                event = self.mailbox.events.get_nowait()
            except queue.Empty:
                break
            kind, job_id = event[0], event[1]
            changed = True
            if kind == "shared":
                DN.notify("Job details shared",
                          f"{event[2]} asked for job {job_id}; PRISM sent its details.",
                          urgent=False, silent=True)
                continue
            if kind == "received":
                record = self.mailbox.store.get(job_id) or {}
                DN.alert(DN.EVENT_JOB_RECEIVED, "Job details received",
                         f"{_requested_label(record)} (job ID {job_id}) from "
                         f"{record.get('sender') or 'a teammate'}.")
            if self.screen is self.requested_screen and self.requested_id == job_id:
                self._render_requested()
        # The waiting line carries any trouble reaching the mailbox.
        if self.mailbox.error != getattr(self, "_mailbox_error", ""):
            self._mailbox_error = self.mailbox.error
            changed = True
        if changed and self.screen is self.jobs_screen:
            self._refresh_jobs_list()

    def _build_requested_screen(self, parent):
        card = RoundedCard(parent)
        card.pack(fill="x", pady=(0, 8))
        ci = card.inner
        ci.config(padx=12, pady=8)
        ci.columnconfigure(0, weight=1)
        labels = []
        for row, (font, colour) in enumerate(((FONT_B, "text"), (FONT_XS, "muted"),
                                              (FONT_S, "muted"))):
            lab = tk.Label(ci, text="", font=font, bg=PAL["card"], fg=PAL[colour],
                           anchor="w", justify="left")
            lab.grid(row=row, column=0, sticky="ew")
            _wrap_to_width(lab)
            labels.append(lab)
        self.req_d_title, self.req_d_sub, self.req_d_verdict = labels
        actions = tk.Frame(ci, bg=PAL["card"])
        actions.grid(row=3, column=0, sticky="w", pady=(6, 0))
        self.req_d_again = RoundedButton(
            actions, text="↻ Ask again", style="outline", height=30, width=130,
            font=FONT_S, command=lambda: self._request_job(self.requested_id))
        self.req_d_again.pack(side="left")
        RoundedButton(actions, text="Remove", style="outline", height=30, width=100,
                      font=FONT_S,
                      command=lambda: self._remove_requested(self.requested_id)).pack(
            side="left", padx=(8, 0))
        head = tk.Frame(parent, bg=PAL["page"])
        head.pack(fill="x")
        tk.Label(head, text="JOB DETAILS", font=FONT_XS, bg=PAL["page"],
                 fg=PAL["muted"]).pack(side="left", padx=(4, 0))
        self.req_chat_toggle = tk.Label(head, text="Chat ▸", font=FONT_XS, bg=PAL["page"],
                                        fg=PAL["accent_text"], cursor="hand2", padx=6)
        self.req_chat_toggle.pack(side="right")
        self.req_chat_toggle.bind("<Button-1>", lambda _e: self._toggle_requested_chat())
        tk.Label(head, text="A read-only copy from a teammate", font=FONT_XS,
                 bg=PAL["page"], fg=PAL["muted"]).pack(side="right")
        self.req_split = OutputSplit(parent, on_send=self._send_requested_chat)
        self.req_split.pack(fill="both", expand=True, pady=(4, 0))
        body = self.req_split.out
        self.req_glance = FindingsGlance(body, on_pick=self._find_requested)
        body.bind("<Configure>", lambda e: self.req_glance.fit(e.width), add="+")
        self.req_log = tk.Text(body, height=4, font=_mono(), bg=PAL["log_bg"],
                               fg=PAL["log_fg"], relief="flat", wrap="word",
                               highlightthickness=0, borderwidth=0, state="disabled")
        scroll = ThinScrollbar(body, command=self.req_log.yview, bg_key="log_bg")
        self.req_log.configure(yscrollcommand=scroll.set)
        self.req_log.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y", padx=(4, 0))
        for tag, colour in (("tool", "muted"), ("step", "accent_text"), ("ok", "good"),
                            ("warn", "warn"), ("err", "bad")):
            self.req_log.tag_config(tag, foreground=PAL[colour])
        self._req_shown = None          # (job id, received_at) of the text on screen
        self._req_lines = {}            # finding uid -> line in req_log

    def show_requested(self, job_id):
        record = self.mailbox.store.get(job_id)
        if record is None or not record.get("bundle"):
            return                      # nothing to show until an answer arrives
        self._close_pickers()
        if not self._requested_built:
            self._requested_built = True
            self._build_requested_screen(self.requested_screen)
        self.selected_job_id = None
        self._new_return = None
        self.jobs_kind = "requested"
        self._show_screen(self.requested_screen)
        self.requested_id = job_id
        self._req_shown = None
        self._render_requested()
        self._refresh_pill()

    def _render_requested(self):
        job_id = self.requested_id
        record = self.mailbox.store.get(job_id) if job_id else None
        if record is None or not record.get("bundle"):
            return self.show_jobs()
        if not record.get("seen", True):
            record = self.mailbox.store.update(job_id, seen=True) or record
        bundle = record["bundle"]
        info = bundle.get("info") or {}
        waiting = record.get("status") == JM.WAITING
        self.req_d_title.config(text=_requested_label(record))
        bits = [f"job ID {job_id}", f"from {record.get('sender') or 'a teammate'}",
                record.get("machine") or "", str(bundle.get("status") or ""),
                str(bundle.get("branches") or ""),
                f"by {bundle['author']}" if bundle.get("author") else "",
                f"as of {_since(time.time() - (record.get('received_at') or 0))} ago"]
        if waiting:
            bits.append("waiting for a newer copy…")
        self.req_d_sub.config(text="  ·  ".join(b for b in bits if b))
        verdict = str(bundle.get("verdict") or "")[:60]
        key = bundle.get("verdict_key") or _verdict_key_of(verdict)
        self.req_d_verdict.config(
            text="  ·  ".join(b for b in (verdict, str(bundle.get("impact") or "")[:200])
                              if b),
            fg=PAL[_verdict_colour(key)] if verdict else PAL["muted"])
        self.req_d_again.set_enabled(not waiting)
        if self._req_shown != (job_id, record.get("received_at")):
            self._req_shown = (job_id, record.get("received_at"))
            self._fill_requested(bundle, info)
        self._render_requested_chat()

    def _fill_requested(self, bundle, info):
        """The job's details, findings and output, and the findings panel."""
        log = self.req_log
        log.config(state="normal")
        log.delete("1.0", "end")
        self._req_lines = {}
        try:
            summary = CHAT.snapshot(dict(info, findings=None, output=[]))
            log.insert("end", summary.split("\nOUTPUT so far")[0] + "\n")
            findings = info.get("findings") or []
            if findings:
                log.insert("end", f"\nFINDINGS ({len(findings)})\n", "step")
            for f in findings:
                if f.get("uid"):
                    self._req_lines[f["uid"]] = log.index("end-1c")
                log.insert("end", "• " + CHAT._finding_text(f) + "\n")  # noqa: SLF001
        except Exception:  # noqa: BLE001 - an odd field never hides the output
            log.insert("end", "Some details could not be shown.\n", "warn")
        log.insert("end", "\nOUTPUT\n", "step")
        for text, tag in bundle.get("log") or []:
            log.insert("end", text if text.endswith("\n") else text + "\n", tag or "")
        log.config(state="disabled")
        log.yview_moveto(0)
        try:
            shown = self.req_glance.show(bundle.get("data") or {})
        except Exception:  # noqa: BLE001
            shown = False
        if shown and not self.req_glance.winfo_manager():
            self.req_glance.pack(side="left", fill="y", before=log, padx=(0, 8))
            self.req_glance.fit(self.req_split.out.winfo_width())
        elif not shown and self.req_glance.winfo_manager():
            self.req_glance.pack_forget()

    def _find_requested(self, item):
        line = self._req_lines.get(item.get("uid"))
        if line:
            self.req_log.see("end")
            self.req_log.yview(line)

    def _render_requested_chat(self):
        record = self.mailbox.store.get(self.requested_id) if self.requested_id else None
        if record is None:
            return
        is_open = self.requested_id in self._req_chat_open
        self.req_split.set_open(is_open)
        self.req_chat_toggle.config(text="◂ Hide chat" if is_open else "Chat ▸")
        self.req_split.chat.render(record.get("chat") or [],
                                   busy=self.requested_id in self._req_chat_busy)

    def _toggle_requested_chat(self):
        if self.requested_id:
            self._req_chat_open ^= {self.requested_id}
            self._render_requested_chat()

    def _send_requested_chat(self, text):
        """Ask the chat about a teammate's job: answered here, from the copy received."""
        job_id = self.requested_id
        record = self.mailbox.store.get(job_id) if job_id else None
        if record is None or not record.get("bundle") or job_id in self._req_chat_busy:
            return False
        bundle = record["bundle"]
        history = list(record.get("chat") or [])
        self.mailbox.store.update(job_id, chat=history + [["you", text]])
        self._req_chat_busy.add(job_id)
        model = CFG.default_model()

        def work():
            try:
                workspace = str(CFG.CONFIG_DIR / "chat-workspace")
                os.makedirs(workspace, exist_ok=True)
                reply, _how = CHAT.ask(
                    text, CHAT.snapshot(bundle.get("info") or {}), _requested_label(record),
                    bundle.get("kind") or "pr", workspace, model=model, history=history,
                    sources=bundle.get("sources") or "")
            except Exception as e:  # noqa: BLE001
                reply = f"I couldn't answer that just now ({str(e)[:300]})."
            self.log_q.put((None, "requested_chat", (job_id, reply)))
        threading.Thread(target=work, daemon=True).start()
        self._render_requested_chat()
        return True

    def _requested_reply(self, job_id, reply):
        self._req_chat_busy.discard(job_id)
        record = self.mailbox.store.get(job_id)
        if record is None:
            return                      # removed while the answer was on its way
        if reply:
            self.mailbox.store.update(job_id,
                                      chat=list(record.get("chat") or []) + [["chat", reply]])
        if self.screen is self.requested_screen and self.requested_id == job_id:
            self._render_requested_chat()

    # ---------------- screen 5: jobs started from the command line ----------------
    def _build_cli_screen(self, parent):
        head = tk.Frame(parent, bg=PAL["page"])
        head.pack(fill="x", pady=(0, 8))
        tk.Label(head, text="CLI JOBS", font=FONT_XS, bg=PAL["page"],
                 fg=PAL["muted"]).pack(side="left")
        self.cli_search = self._search_entry(head, self._refresh_cli_list)
        self.cli_search.pack(side="right", ipady=4)
        self.cli_kind = "pr"
        self.cli_tabs = self._kind_tabs(parent, self._set_cli_kind)
        self.cli_list = ScrollFrame(parent)
        self.cli_list.pack(fill="both", expand=True)
        self.cli_hdr_running = tk.Label(self.cli_list.inner, text="", font=FONT_XS,
                                        bg=PAL["page"], fg=PAL["muted"], anchor="w")
        self.cli_hdr_done = tk.Label(self.cli_list.inner, text="", font=FONT_XS,
                                     bg=PAL["page"], fg=PAL["muted"], anchor="w")
        self.cli_empty = tk.Label(
            self.cli_list.inner, text=self._CLI_EMPTY,
            font=FONT_S, bg=PAL["page"], fg=PAL["muted"], justify="center")

    _CLI_EMPTY = ("No command-line jobs.\n\nRun  prism run <pr-id>  in a terminal - here or "
                  "over ssh - and it shows up here.\nThis list is for stopping and "
                  "retrying; follow a job's output with  prism logs <id> -f.")

    # ---------------- screen 4: the manual, built in ----------------
    def _build_help_screen(self, parent):
        """Help is the manual: PRISM - User Manual, with the version and the update check.
        Everything that is set up lives under Settings."""
        head = tk.Frame(parent, bg=PAL["page"])
        head.pack(fill="x", pady=(0, 8))
        tk.Label(head, text="HELP  ·  PRISM - USER MANUAL", font=FONT_XS, bg=PAL["page"],
                 fg=PAL["muted"]).pack(side="left")
        self.update_btn = RoundedButton(head, text="Check for updates",
                                        command=self._check_updates,
                                        style="outline", height=32, width=170,
                                        font=FONT_B)
        self.update_btn.pack(side="right")
        tk.Label(head, text=f"Version {APP_VERSION}", font=FONT_XS,
                 bg=PAL["page"], fg=PAL["muted"]).pack(side="right", padx=(0, 12))

        card = RoundedCard(parent, stretch=True)
        card.pack(fill="both", expand=True)
        inner = card.inner
        inner.config(padx=14, pady=10)
        body = tk.Frame(inner, bg=PAL["card"])
        body.pack(fill="both", expand=True)
        # Read-only, but still a Text: the manual is long enough to need
        # scrolling and varied enough to need tags.
        self.manual = tk.Text(body, font=FONT_S, bg=PAL["card"], fg=PAL["log_fg"],
                              relief="flat", wrap="word", highlightthickness=0,
                              borderwidth=0, padx=4, pady=2, cursor="arrow",
                              height=10)
        bar = ThinScrollbar(body, command=self.manual.yview, bg_key="card")
        self.manual.configure(yscrollcommand=bar.set)
        self.manual.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y", padx=(6, 0))
        style_markdown(self.manual)
        render_markdown(self.manual, load_manual())
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.manual.bind(seq, self._manual_wheel)


    # ---------------- screen 5: settings ----------------
    def _build_settings_screen(self, parent):
        """Every setting of this machine's PRISM, in one scrolling page: who you are and
        where cards go, Jira and Google Docs, the project instruction files reviews honour,
        the code-generation link, the review queue, and (a dialog) notifications."""
        head = tk.Frame(parent, bg=PAL["page"])
        head.pack(fill="x", pady=(0, 8))
        tk.Label(head, text="SETTINGS", font=FONT_XS, bg=PAL["page"],
                 fg=PAL["muted"]).pack(side="left")
        scroll = ScrollFrame(parent, bg_key="page")
        scroll.pack(fill="both", expand=True)
        self.settings_scroll = scroll
        body = scroll.inner

        # Who is reviewing, and where the two kinds of finished-review cards go. Machine-wide
        # settings, not per-job ones: saved once here and read fresh into every job's own
        # frozen spec when it is created. One compact card with a row each.
        notif = RoundedCard(body)
        notif.pack(fill="x", pady=(0, 6))
        ni = notif.inner
        ni.config(padx=12, pady=8)
        self._lab(ni, "Your name and Google Chat notifications", font=FONT_B,
                  fg="text").pack(anchor="w")
        self._lab(ni, "Your name signs every review you run. Each webhook gets a brief "
                      "card when a job finishes (empty: off). A merge into main, master or a "
                      "protected branch you list (staging, release/*) waits for your "
                      "approval.").pack(anchor="w", pady=(0, 6))
        grid = tk.Frame(ni, bg=PAL["card"])
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        self.username_var = tk.StringVar(value=CFG.get_username())
        self.webhook_var = tk.StringVar(value=CFG.get_webhook_url())
        self.docs_webhook_var = tk.StringVar(value=CFG.get_docs_webhook_url())
        # The token is a secret: the field starts empty and never shows a saved one;
        # the status beside it says whether one is set (masked). Empty + Save clears it.
        self.gitlab_token_var = tk.StringVar(value="")
        self.protected_var = tk.StringVar(value=", ".join(CFG.get_protected_branches()))
        rows = (("Your name", self.username_var, self._save_username, "username"),
                ("PR review webhook", self.webhook_var, self._save_webhook, "webhook"),
                ("Document review webhook", self.docs_webhook_var, self._save_docs_webhook,
                 "docs_webhook"),
                ("GitLab token", self.gitlab_token_var, self._save_gitlab_token,
                 "gitlab_token"),
                ("Protected branches", self.protected_var, self._save_protected,
                 "protected"))
        for r, (label, var, save, key) in enumerate(rows):
            self._lab(grid, label, font=FONT_S, fg="text").grid(
                row=r, column=0, sticky="w", padx=(0, 10), pady=1)
            entry = self._entry(grid, var)
            if key == "gitlab_token":
                entry.config(show="•")
            entry.grid(row=r, column=1, sticky="ew", ipady=2, pady=1)
            RoundedButton(grid, text="Save", command=save, style="outline", height=26,
                          width=70, font=FONT_S).grid(row=r, column=2, padx=(8, 8), pady=1)
            status = self._lab(grid, "", font=FONT_XS)
            status.grid(row=r, column=3, sticky="w", pady=1)
            setattr(self, f"{key}_entry", entry)
            setattr(self, f"{key}_status", status)
        # Jira and Google Docs (read-only, for document reviews checked against a ticket
        # or a requirements document): each has its own small dialog; they share one row.
        jr = len(rows)
        self._lab(grid, "Jira · Google Docs", font=FONT_S, fg="text").grid(
            row=jr, column=0, sticky="w", padx=(0, 10), pady=1)
        sources = tk.Frame(grid, bg=PAL["card"])
        sources.grid(row=jr, column=1, sticky="w", pady=1)
        self.jira_summary = self._lab(sources, "", font=FONT_XS)
        self.jira_summary.pack(side="left")
        self.gdocs_summary = self._lab(sources, "", font=FONT_XS)
        self.gdocs_summary.pack(side="left", padx=(12, 0))
        RoundedButton(grid, text="Jira…", command=self._open_jira_setup, style="outline",
                      height=26, width=70, font=FONT_S).grid(row=jr, column=2, padx=(8, 8),
                                                             pady=1)
        RoundedButton(grid, text="Google Docs…", command=self._open_gdocs_setup,
                      style="outline", height=26, width=110, font=FONT_S).grid(
            row=jr, column=3, sticky="w", pady=1)
        self._refresh_jira_status()
        self._refresh_gdocs_status()
        self.username_entry.bind("<Return>", lambda _e: self._save_username())
        self.protected_entry.bind("<Return>", lambda _e: self._save_protected())
        grid.columnconfigure(3, minsize=170)
        self._refresh_username_status()
        self._refresh_webhook_status()
        self._refresh_docs_webhook_status()
        self._refresh_gitlab_token_status()
        self._refresh_protected_status()

        # Optional link to codegen (the code-generation tool): when on, PRISM
        # listens on loopback for PRs codegen opens and reports verdicts back.
        # It shares a row with "Reviews from the queue".
        pair = tk.Frame(body, bg=PAL["page"])
        pair.pack(fill="x", pady=(0, 6))
        codegen = RoundedCard(pair)
        codegen.pack(side="left", fill="both", expand=True, padx=(0, 3))
        ii = codegen.inner
        ii.config(padx=12, pady=8)
        self._lab(ii, "Code-generation integration", font=FONT_B, fg="text").pack(anchor="w")
        desc = self._lab(ii, "Let a code-generation tool hand PRISM the pull requests it opens, "
                             "and get the verdict back. Local to this machine; off by default.")
        desc.config(wraplength=420, justify="left")
        desc.pack(anchor="w", pady=(0, 6))
        self.codegen_var = tk.BooleanVar(value=CFG.get_codegen()["enabled"])
        self.codegen_check = CheckRow(ii, "Accept reviews from a code-generation tool", self.codegen_var,
                                   on_change=self._toggle_codegen)
        self.codegen_check.pack(anchor="w")
        self.codegen_merge_var = tk.BooleanVar(value=CFG.get_codegen()["auto_merge"])
        self.codegen_merge_check = CheckRow(ii, "Merge approved pull requests from it "
                                         "automatically", self.codegen_merge_var,
                                         on_change=self._toggle_codegen_merge)
        self.codegen_merge_check.pack(anchor="w", pady=(4, 0))
        self.codegen_status = self._lab(ii, "", font=FONT_XS)
        self.codegen_status.config(wraplength=420, justify="left")
        self.codegen_status.pack(anchor="w", pady=(6, 0))
        self._refresh_codegen_status()
        self._build_queue_card(pair)

        self._build_models_card(body)
        ncard = RoundedCard(body)
        ncard.pack(fill="x", pady=(0, 6))
        ncard.inner.config(padx=12, pady=8)
        self.notifications_panel = NotificationsPanel(ncard.inner)
        self.notifications_panel.pack(fill="x")
        self._build_instructions_card(body)

    # ---------------- default models ----------------
    # (key, label, what an empty choice means, config getter, saver). The same keys as
    # config.json (cli.model, gui.model, queue.model) - editing the file still works.
    _MODEL_DEFAULTS = (
        ("gui", "Desktop jobs",
         lambda: f"Built-in default ({CFG.DEFAULT_MODEL})",
         lambda: CFG.get_gui()["model"], lambda v: CFG.set_gui(model=v)),
        ("queue", "Queue requests",
         lambda: f"Same as desktop ({CFG.default_model()})",
         lambda: CFG.get_queue()["model"], lambda v: CFG.set_queue(model=v)),
        ("cli", "Command line",
         lambda: "The engine's own default",
         lambda: CFG.get_cli()["model"],
         lambda v: CFG.set_cli(model=v) if v else CFG.unset_cli("model")),
    )

    def _build_models_card(self, parent):
        """Settings card: the model each kind of job starts with when none is picked on it -
        jobs started in this window (and from codegen, and a Retry on the default), review
        requests from the queue, and `prism` on the command line."""
        card = RoundedCard(parent)
        card.pack(fill="x", pady=(0, 6))
        ci = card.inner
        ci.config(padx=12, pady=8)
        self._lab(ci, "Default models", font=FONT_B, fg="text").pack(anchor="w")
        self._lab(ci, "The model a job runs on when none is picked for it. Picking a model "
                      "on a job still wins. Saved in ~/.prism/config.json (gui.model, "
                      "queue.model, cli.model).").pack(anchor="w", pady=(0, 6))
        grid = tk.Frame(ci, bg=PAL["card"])
        grid.pack(fill="x")
        self.default_model_pickers = {}
        for r, (key, label, empty, get, _save) in enumerate(self._MODEL_DEFAULTS):
            self._lab(grid, label, font=FONT_S, fg="text").grid(
                row=r, column=0, sticky="w", padx=(0, 10), pady=2)
            picker = Picker(grid, title="SELECT MODEL", empty_label=empty, group_key=None,
                            empty_hint="Loading models…", field_height=26, field_chars=40,
                            on_change=lambda v, k=key: self._save_default_model(k, v))
            picker.grid(row=r, column=1, sticky="w", pady=2)
            picker.set_custom(get())
            RoundedButton(grid, text="Use default", style="ghost", height=26, width=100,
                          font=FONT_XS,
                          command=lambda k=key: self._save_default_model(k, "")).grid(
                row=r, column=2, padx=(8, 0), pady=2)
            self.default_model_pickers[key] = picker

    def _save_default_model(self, key, value):
        value = (value or "").strip()
        for k, _label, _empty, _get, save in self._MODEL_DEFAULTS:
            if k == key:
                save(value)
        self._refresh_default_models()
        if key == "queue":
            self._apply_queue_settings()          # the consumer keeps a copy
        elif key == "gui":
            # The New-job form starts on the new default from now on.
            self.model_picker.set_custom(gui_default_model())

    def _refresh_default_models(self):
        """Show the saved values (set_models drops a value its list lacks; the empty
        labels name defaults that depend on each other)."""
        for key, _label, _empty, get, _save in self._MODEL_DEFAULTS:
            picker = getattr(self, "default_model_pickers", {}).get(key)
            if picker is not None:
                picker.set_custom(get())

    # ---------------- project instruction files ----------------
    def _build_instructions_card(self, parent):
        """Settings card: instruction files are a project's now (Projects → Edit). What is
        left here is where they are set, and what a job outside any project follows."""
        card = RoundedCard(parent)
        card.pack(fill="x", pady=(0, 6))
        ci = card.inner
        ci.config(padx=12, pady=8)
        self._lab(ci, "Project instruction files", font=FONT_B, fg="text").pack(anchor="w")
        fallback = ", ".join(CFG.get_instruction_files()) or "none"
        self._lab(ci, "Each project chooses the files its reviews enforce - AGENTS.md, "
                      "CLAUDE.md, coding guidelines and so on - when it is created or edited. "
                      f"A job outside any project follows: {fallback} (instruction_files in "
                      "config.json).", font=FONT_S).pack(anchor="w", fill="x")
        RoundedButton(ci, text="Open projects", command=self.show_projects,
                      style="outline", height=28, width=130, font=FONT_S).pack(
            anchor="w", pady=(6, 0))

    def _manual_wheel(self, e):
        step = -1 if (getattr(e, "delta", 0) > 0 or getattr(e, "num", 0) == 4) else 1
        self.manual.yview_scroll(step * 3, "units")
        return "break"

    def _check_updates(self):
        UpdateDialog(self, self)

    def _save_webhook(self):
        CFG.set_webhook_url(self.webhook_var.get())
        self._refresh_webhook_status()

    def _refresh_webhook_status(self):
        configured = bool(CFG.get_webhook_url())
        self.webhook_status.config(
            text="✓ Notifications on" if configured else "Off - not set",
            fg=PAL["good"] if configured else PAL["muted"])

    def _save_docs_webhook(self):
        CFG.set_docs_webhook_url(self.docs_webhook_var.get())
        self._refresh_docs_webhook_status()

    def _save_protected(self):
        """Branches merged into only with a person's approval, on top of main/master."""
        extra = CFG.set_protected_branches(self.protected_var.get())
        self.protected_var.set(", ".join(extra))
        self._refresh_protected_status()

    def _refresh_protected_status(self):
        extra = CFG.get_protected_branches()
        self.protected_status.config(
            text="✓ main, master" + (f" + {len(extra)} more" if extra else " (always)"),
            fg=PAL["good"])

    def _open_jira_setup(self):
        JiraDialog(self, on_saved=self._refresh_jira_status)

    def _refresh_jira_status(self):
        if not getattr(self, "_settings_built", True):
            return
        s = JIRA.get_settings()
        why = JIRA.problem(s)
        host = s["url"].split("://", 1)[-1]
        self.jira_summary.config(
            text=f"Jira: ✓ {host}" if not why else "Jira: not set",
            fg=PAL["good"] if not why else PAL["muted"])

    def _open_gdocs_setup(self):
        GDocsDialog(self, on_saved=self._refresh_gdocs_status)

    def _refresh_gdocs_status(self):
        if not getattr(self, "_settings_built", True):
            return
        s = GDOCS.get_settings()
        why = GDOCS.problem(s)
        self.gdocs_summary.config(
            text=f"Google Docs: ✓ {s['signed_in_as']}" if not why else "Google Docs: not set",
            fg=PAL["good"] if not why else PAL["muted"])

    def _save_gitlab_token(self):
        GL.set_token(self.gitlab_token_var.get())
        self.gitlab_token_var.set("")
        self._refresh_gitlab_token_status()

    def _refresh_gitlab_token_status(self):
        token = GL.get_token()
        self.gitlab_token_status.config(
            text=f"✓ Set ({GL.mask(token)})" if token else "Not set - needed for GitLab",
            fg=PAL["good"] if token else PAL["muted"])

    def _refresh_docs_webhook_status(self):
        configured = bool(CFG.get_docs_webhook_url())
        self.docs_webhook_status.config(
            text="✓ Alerts on" if configured else "Off - not set",
            fg=PAL["good"] if configured else PAL["muted"])

    # ---------------- who is reviewing ----------------
    def _apply_window_title(self):
        """The window is named after the person using it: "PRISM - <name>"."""
        name = CFG.get_username()
        self.title(f"PRISM - {name}" if name else "PRISM")

    def _save_username(self):
        name = CFG.clean_username(self.username_var.get())
        if not name:
            self.username_status.config(text="Enter a name", fg=PAL["warn"])
            return
        CFG.set_username(name)
        self.username_var.set(name)
        self._apply_window_title()
        self._refresh_username_status()

    def _refresh_username_status(self):
        if not getattr(self, "_settings_built", True):
            return
        name = CFG.get_username()
        self.username_status.config(
            text="✓ Saved" if name else "Not set - login used",
            fg=PAL["good"] if name else PAL["muted"])

    def _ask_username_first_time(self):
        """Ask for the name once, the first time this version runs with none saved.

        Closing the box without answering saves nothing: reviews carry the machine
        login meanwhile (config.effective_username) and it is asked again next start.
        """
        if CFG.get_username():
            return
        name = NamePrompt(self, CFG.system_username()).result
        if name:
            CFG.set_username(name)
            if self._settings_built:
                self.username_var.set(CFG.get_username())
            self._apply_window_title()
            self._refresh_username_status()

    # ---------------- codegen integration ----------------
    def _toggle_codegen(self):
        CFG.set_codegen(enabled=bool(self.codegen_var.get()))
        self._apply_codegen_settings()

    def _toggle_codegen_merge(self):
        CFG.set_codegen(auto_merge=bool(self.codegen_merge_var.get()))
        # Settings are snapshotted by the bridge; restart it to pick this up.
        # Reviews already queued keep the merge setting they were admitted with.
        if self.codegen is not None:
            self._apply_codegen_settings()

    def _apply_codegen_settings(self):
        """Start or stop the bridge to match the saved setting.

        Never raises: a busy port or a read-only home directory just leaves the
        bridge off with the reason on screen - PRISM itself carries on.
        """
        settings = CFG.get_codegen()
        if self.codegen is not None:
            self.codegen.stop()
            self.codegen = None
            self._codegen_error = ""
        if settings["enabled"]:
            bridge = IB.CodegenBridge(self.manager, settings=settings,
                                   log=self._codegen_events.append)
            try:
                bridge.start()
            except Exception as e:  # noqa: BLE001
                bridge.stop()
                self._codegen_error = str(e)[:160]
            else:
                self.codegen = bridge
                self._codegen_error = ""
        if hasattr(self, "codegen_status"):
            self._refresh_codegen_status()

    def _refresh_codegen_status(self):
        if not getattr(self, "_settings_built", True):
            return
        if self.codegen is not None:
            last = self._codegen_events[-1] if self._codegen_events else ""
            text = f"✓ Listening on 127.0.0.1:{self.codegen.port}" + (f"  ·  {last}" if last else "")
            colour = PAL["good"]
        elif getattr(self, "_codegen_error", ""):
            text, colour = f"⚠ Could not start: {self._codegen_error}", PAL["bad"]
        else:
            text, colour = "Off - PRISM is not listening for a code-generation tool", PAL["muted"]
        self.codegen_status.config(text=text, fg=colour)

    def _drain_codegen(self):
        """Admit what the bridge's HTTP threads queued. UI thread only - the
        same rule as every other mutation of a job (see JobManager)."""
        bridge = self.codegen
        if bridge is None:
            return
        admitted = False
        for _ in range(20):
            try:
                sub = bridge.inbox.get_nowait()
            except queue.Empty:
                break
            bridge.admit(sub)
            admitted = True
        if admitted:
            self._refresh_jobs_list()
            self._refresh_pill()
        if admitted or self._codegen_events:
            self._refresh_codegen_status()

    def _on_job_outcome(self, job, **outcome):
        """JobManager hook, worker thread. Only forwards; the bridge ignores
        any job that did not come from codegen."""
        bridge = self.codegen
        if bridge is not None:
            bridge.job_finished(job, **outcome)

    # ---------------- reviews from the shared queue ----------------
    def _build_queue_card(self, parent):
        """Help card: take review requests from the team's queue. Off by default.

        Compact on purpose - the on/off switch and a status line; the queue, key and
        repositories are set in QueueSetupDialog."""
        card = RoundedCard(parent)
        card.pack(side="left", fill="both", expand=True, padx=(3, 0))
        qi = card.inner
        qi.config(padx=12, pady=8)
        self._lab(qi, "Reviews from the queue", font=FONT_B, fg="text").pack(anchor="w")
        desc = self._lab(qi, "Run review requests your team sends to the shared queue. Only "
                             "signed requests run; off by default.")
        desc.config(wraplength=420, justify="left")
        desc.pack(anchor="w", pady=(0, 6))
        row = tk.Frame(qi, bg=PAL["card"])
        row.pack(fill="x")
        self.queue_var = tk.BooleanVar(value=CFG.get_queue()["enabled"])
        CheckRow(row, "Take reviews from the queue", self.queue_var,
                 on_change=self._toggle_queue).pack(side="left")
        RoundedButton(row, text="Set up…", command=self._open_queue_setup, style="outline",
                      height=26, width=90, font=FONT_XS).pack(side="right")
        self.queue_status = self._lab(qi, "", font=FONT_XS)
        self.queue_status.config(wraplength=420, justify="left")
        self.queue_status.pack(anchor="w", pady=(6, 0))
        self.mailbox_var = tk.BooleanVar(value=CFG.get_job_mailbox()["enabled"])
        CheckRow(qi, "Request and share jobs by job ID", self.mailbox_var,
                 on_change=lambda: CFG.set_job_mailbox(
                     enabled=bool(self.mailbox_var.get()))).pack(anchor="w", pady=(6, 0))
        note = self._lab(qi, "Uses the queue ARN and signing key from Set up. A teammate "
                             "who asks for a job you have gets its details automatically.")
        note.config(justify="left", anchor="w")
        note.pack(fill="x")
        _wrap_to_width(note)
        self._queue_dialog = None
        self._refresh_queue_card()

    def _open_queue_setup(self):
        if self._queue_dialog is not None and self._queue_dialog.winfo_exists():
            self._queue_dialog.lift()
            return
        self._queue_dialog = QueueSetupDialog(self, self)

    def _apply_queue_settings(self):
        self.review_queue.reconfigure(CFG.get_queue(), RQ.get_key())
        self._refresh_queue_card()

    def _toggle_queue(self):
        CFG.set_queue(enabled=bool(self.queue_var.get()))
        self._apply_queue_settings()

    def _refresh_queue_card(self):
        if not getattr(self, "_settings_built", True):
            return
        if not hasattr(self, "queue_status"):
            return
        settings, rq = CFG.get_queue(), self.review_queue
        problems = RQ.readiness(settings, RQ.get_key())
        if not settings["enabled"]:
            kept = settings["queue_arn"] or settings["clones"] or RQ.get_key()
            text = ("Off - PRISM does not read the queue." + (
                " Your setup is kept: tick the box to take requests again." if kept else ""))
            if rq.held_count:
                text += (f" {rq.held_count} request{'' if rq.held_count == 1 else 's'} "
                         f"already here finish{'es' if rq.held_count == 1 else ''} first.")
            colour = PAL["muted"]
        elif problems:
            text, colour = f"⚠ Not taking requests: {problems[0]}", PAL["warn"]
        elif rq.state == "error":
            text, colour = f"⚠ {rq.error}", PAL["bad"]
        else:
            held = rq.held_count
            last = rq.events[-1] if rq.events else ""
            kinds = RQ.accepted_types(rq.settings)
            takes = ("" if len(kinds) != 1 else " · pull requests only"
                     if kinds == (RQ.TYPE_PR,) else " · documents only")
            text = ("✓ On" + takes + (f" · running {held} request{'' if held == 1 else 's'}"
                                      if held else " · waiting for requests")
                    + (f"  ·  {last}" if last else ""))
            colour = PAL["good"]
        self.queue_status.config(text=text[:240], fg=colour)
        dialog = getattr(self, "_queue_dialog", None)
        if dialog is not None and dialog.winfo_exists():
            dialog.refresh()

    AGO_EVERY = 30          # seconds between refreshes of the "27 mins ago" texts

    def _tick_ago(self):
        """Keep the "last run" texts true while the window stays open."""
        now = time.time()
        if now - getattr(self, "_ago_at", 0.0) < self.AGO_EVERY:
            return
        self._ago_at = now
        # Only the list on screen: refresh() repaints a whole row.
        if self.screen is self.jobs_screen:
            for row in self.rows.values():
                row.refresh()
        elif self.screen is self.cli_screen:
            for row in self.cli_rows.values():
                if row.record:
                    row.refresh(row.record, row.starting)
        job = self.manager.jobs.get(self.selected_job_id)
        if job is not None and self.screen is getattr(self, "detail_screen", None):
            self.detail_ago.config(text=job.executed_ago())

    def _drain_queue(self):
        """Admit requests taken from the queue and settle finished ones. UI thread."""
        before = set(self.manager.jobs)
        if self.review_queue.pump(self.manager):
            self._refresh_jobs_list()
            self._refresh_pill()
            taken = [j for jid, j in self.manager.jobs.items()
                     if jid not in before and getattr(j.spec, "origin", "") == "queue"]
            if taken:
                DN.alert(DN.EVENT_PICKED_UP,
                         *DN.picked_up_message("queue", [j.label for j in taken]))
        now = time.time()
        # The status line is only worth updating while Settings is on screen
        # (show_settings refreshes it on the way in).
        if now - self._queue_status_at >= 1 and self.screen is self.settings_screen:
            self._queue_status_at = now
            self._refresh_queue_card()

    def show_help(self):
        self._close_pickers()
        self._show_screen(self.help_screen)

    def show_settings(self):
        self._close_pickers()
        if not self._settings_built:
            self._settings_built = True
            self._build_settings_screen(self.settings_screen)
            # What the models list already knows, for the pickers just built.
            models = list(getattr(self.model_picker, "_models", []) or [])
            if models:
                for picker in self.default_model_pickers.values():
                    picker.set_models(models)
                self._refresh_default_models()
        self._show_screen(self.settings_screen)
        self._refresh_queue_card()

    # ---------------- screen 2: set up a new job ----------------
    def _build_new_tabs(self, parent):
        """Tab selector for the new-job screen: pull-request review, or document
        review. Each tab is its own form with its own state; the pull-request one
        is the original form, built unchanged into `self.pr_form`."""
        bar = tk.Frame(parent, bg=PAL["page"])
        bar.pack(fill="x", pady=(0, 8))
        self.tab_pr_btn = RoundedButton(bar, text="PR review", height=32, width=140,
                                        font=FONT_B, command=lambda: self._show_new_tab("pr"))
        self.tab_doc_btn = RoundedButton(bar, text="Document review", height=32, width=170,
                                         font=FONT_B, command=lambda: self._show_new_tab("docs"))
        self.tab_pr_btn.pack(side="left", padx=(0, 6))
        self.tab_doc_btn.pack(side="left")
        # The project the job goes into.
        self.new_project_lb = tk.Label(bar, text="", font=FONT_S, bg=PAL["page"],
                                       fg=PAL["muted"])
        self.new_project_lb.pack(side="right")
        self.pr_form = tk.Frame(parent, bg=PAL["page"])
        self.doc_form = DocReviewForm(parent, self)
        self.new_tab = "pr"
        self._show_new_tab("pr", repaint=False)

    def _paint_new_project(self):
        p = self.current_project
        self.new_project_lb.config(
            text=f"Project: {p['name']}  ·  {_plural(len(p['instruction_files']), 'instruction file')}"
            if p else "No project - reviews follow "
            + (", ".join(CFG.get_instruction_files()) or "no instruction files"))

    def _show_new_tab(self, tab, repaint=True):
        self._close_pickers()
        self.new_tab = tab
        self.tab_pr_btn.set_selected(tab == "pr")
        self.tab_doc_btn.set_selected(tab == "docs")
        shown, hidden = ((self.pr_form, self.doc_form) if tab == "pr"
                         else (self.doc_form, self.pr_form))
        if hidden.winfo_manager():
            hidden.pack_forget()
        if not shown.winfo_manager():
            shown.pack(fill="both", expand=True)
        if repaint:
            self._repaint(shown)

    def _build_new_screen(self, parent):
        root = parent
        # ---- Project card ----
        pc = RoundedCard(root)
        pc.pack(fill="x", pady=(0, 6))
        pi = pc.inner
        pi.config(padx=12, pady=5)
        self._lab(pi, "Project", font=FONT_B, fg="text").pack(anchor="w", pady=(0, 2))
        self._lab(pi, "Working folder").pack(anchor="w", pady=(0, 4))
        frow = tk.Frame(pi, bg=PAL["card"])
        frow.pack(fill="x", pady=(0, 6))
        self.proj_var = tk.StringVar(value=_default_project_dir())
        self._entry(frow, self.proj_var, mono=True).pack(side="left", fill="x",
                                                         expand=True, ipady=3, padx=(0, 10))
        RoundedButton(frow, text="Browse", command=self._browse, style="outline",
                      height=32, width=110).pack(side="left")
        trow = tk.Frame(pi, bg=PAL["card"])
        trow.pack(fill="x")
        # Left cell is rebuilt per mode: single-repo → CodeCommit repo textbox;
        # multi-repo → Backend/Frontend target toggle. PR id + Region stay put.
        self.leftbox = tk.Frame(trow, bg=PAL["card"])
        self.leftbox.pack(side="left", fill="x", expand=True, padx=(0, 10))
        c2 = tk.Frame(trow, bg=PAL["card"])
        c2.pack(side="left", padx=(0, 10))
        self._lab(c2, "PR id").pack(anchor="w", pady=(0, 4))
        self.pr_var = tk.StringVar()
        self.pr_entry = self._entry(c2, self.pr_var, width=12)
        self.pr_entry.pack(ipady=3)
        _add_placeholder(self.pr_entry, "e.g. 214")
        c3 = tk.Frame(trow, bg=PAL["card"])
        c3.pack(side="left")
        # Asked for only when the clone's remote does not name it (no clone, a remote
        # without a region); hidden for GitLab and when the remote says - see
        # _refresh_host.
        self.region_box = c3
        self._lab(c3, "Region").pack(anchor="w", pady=(0, 4))
        self.region_var = tk.StringVar(value=REGION_DEFAULT)
        self._entry(c3, self.region_var, width=14).pack(ipady=3)
        self.clone_hint = self._lab(pi, "", font=FONT_XS, fg="muted")
        self.clone_hint.pack(anchor="w", pady=(4, 0))
        # The host and project PRISM detected from the chosen clone's remote (FR-GL-2).
        # The project can be corrected; the host cannot: it is whatever the remote is.
        self.host_row = tk.Frame(pi, bg=PAL["card"])
        self.host_row.pack(fill="x", pady=(4, 0))
        self.host_lab = self._lab(self.host_row, "", font=FONT_XS, fg="muted")
        self.host_lab.pack(side="left")
        self.gl_project_var = tk.StringVar()
        self.gl_project_entry = self._entry(self.host_row, self.gl_project_var, mono=True)
        self._host_info = GL.classify_remote("")
        self._host_clone = None
        # detection state - filled by _refresh_detection()
        self.repo_var = tk.StringVar()
        self.target_var = tk.StringVar(value="BE")
        self.mode = "single"
        self.detected = []      # [(name, path)] - subdir clones, never hardcoded
        self.single_path = None  # resolved single clone path (None → API mode)
        self.tbe_btn = None
        self.tfe_btn = None
        self._rebuild_target_row()

        # ---- middle row: mapping (left) and model/behavior (right) ----
        # Two half-width cards instead of two stacked full-width ones. The
        # mapping card only exists for multi-repo projects, so when it is
        # hidden the model card takes the whole row rather than leaving a gap.
        self.midrow = tk.Frame(root, bg=PAL["page"])
        self.midrow.pack(fill="x", pady=(0, 6))
        self.midrow.columnconfigure(0, weight=1, uniform="mid")
        self.midrow.columnconfigure(1, weight=1, uniform="mid")

        self.map_card = RoundedCard(self.midrow)
        mapi = self.map_card.inner
        mapi.config(padx=12, pady=6)
        self._lab(mapi, "Repository mapping", font=FONT_B, fg="text").pack(anchor="w")
        self._lab(mapi, "Which clone is backend / frontend.").pack(anchor="w", pady=(0, 6))

        def _clone_row(label, title, empty_label, pady):
            col = tk.Frame(mapi, bg=PAL["card"])
            col.pack(fill="x", pady=pady)
            lb = tk.Label(col, text=label, font=FONT_XS, bg=PAL["card"],
                          fg=PAL["muted"], anchor="w")
            lb.pack(anchor="w", pady=(0, 2))
            picker = Picker(col, title=title, empty_label=empty_label,
                            group_key=lambda m: "", empty_hint="No clones detected",
                            on_change=lambda _v: self._refresh_host())
            picker.pack(fill="x")
            return picker

        self.be_picker = _clone_row("Backend", "SELECT BACKEND CLONE",
                                    "Select backend clone…", (0, 0))
        self.fe_picker = _clone_row("Frontend", "SELECT FRONTEND CLONE",
                                    "Select frontend clone…", (6, 0))

        mc = RoundedCard(self.midrow)
        self.model_card = mc
        mi = mc.inner
        mi.config(padx=12, pady=6)
        mhead = tk.Frame(mi, bg=PAL["card"])
        mhead.pack(fill="x")
        self._lab(mhead, "Model and behavior", font=FONT_B, fg="text").pack(side="left")
        self.model_refresh = RoundedButton(mhead, text="↻",
                                           command=lambda: self._load_models_async(force=True),
                                           style="ghost", height=22, radius=11,
                                           font=FONT_S, width=30)
        self.model_refresh.pack(side="right")
        self.model_count = self._lab(mhead, "loading…", font=FONT_XS, fg="muted")
        self.model_count.pack(side="right", padx=(0, 8))
        self.model_picker = Picker(mi, title="SELECT MODEL", empty_label=default_model_label,
                                   group_key=None, empty_hint="Loading models…")
        self.model_picker.pack(fill="x", pady=(6, 4))
        self.model_picker.set_custom(gui_default_model())
        self.rev_var = tk.BooleanVar(value=True)
        self.upd_var = tk.BooleanVar(value=True)
        self.syn_var = tk.BooleanVar(value=True)
        self.mrg_var = tk.BooleanVar(value=True)
        self.dry_var = tk.BooleanVar(value=False)
        self.rev_row = CheckRow(mi, "Agentic PR review", self.rev_var,
                                on_change=self._sync_review_dependency)
        self.rev_row.pack(anchor="w")
        self.upd_row = CheckRow(mi, "Update PR description after review", self.upd_var)
        self.upd_row.pack(anchor="w")
        for txt, var, muted in (("Sync with base branch when diverged", self.syn_var, False),
                                ("Merge PR", self.mrg_var, False),
                                ("Dry run - skip writes and merges", self.dry_var, True)):
            CheckRow(mi, txt, var, muted=muted).pack(anchor="w")
        self._lab(mi, "Custom instructions (optional)").pack(anchor="w", pady=(6, 2))
        self.instr_text = tk.Text(mi, height=3, font=FONT_S, bg=PAL["field"],
                                  fg=PAL["text"], insertbackground=PAL["text"],
                                  relief="flat", wrap="word", highlightthickness=1,
                                  highlightbackground=PAL["border"],
                                  highlightcolor=PAL["accent"])
        self.instr_text.pack(fill="x")
        self._lab(mi, "e.g. \"focus on the auth changes\" or \"skip the generated files\"",
                  font=FONT_XS).pack(anchor="w", pady=(2, 0))
        self._sync_review_dependency()
        self._place_midrow()


        arow = tk.Frame(root, bg=PAL["page"])
        arow.pack(fill="x", pady=(2, 0))
        self.run_btn = RoundedButton(arow, text="▶  Start Prisming", command=self._start,
                                     style="primary", height=38, radius=10,
                                     font=(_FAMILY, _pt(11), "bold"))
        self.run_btn.pack(side="left", fill="x", expand=True)
        Tooltip(self.run_btn, lambda: "Ctrl+Enter")
        # bind_all so it works wherever the cursor is on this screen; the text
        # box needs its own binding, which also stops it inserting a newline.
        self.bind_all("<Control-Return>", self._start_hotkey)
        self.bind_all("<Control-KP_Enter>", self._start_hotkey)
        self.instr_text.bind("<Control-Return>", self._start_hotkey)
        self.instr_text.bind("<Control-KP_Enter>", self._start_hotkey)
        RoundedButton(arow, text="Cancel", command=self._cancel_new, style="outline",
                      height=38, radius=10, font=FONT_B,
                      width=120).pack(side="left", padx=(8, 0))

    # ---------------- screen 3: one job in detail ----------------
    # The job page's cards that can be closed, and whether each starts open: everything
    # open except the model and the steering note, which most people leave alone. What a
    # person opens or closes is remembered (config.get_sections).
    _SECTION_DEFAULTS = {"facts": True, "role": True, "verdict": True, "model": False,
                         "note": False}

    def _section(self, card, key, title, summary=None):
        """Turn `card` (a RoundedCard) into a card with a header that closes it.

        Returns the frame to build the card's content in. `summary()` is the one line
        shown in the header while it is closed. The card shrinks to its header, and the
        output below takes the room."""
        saved = CFG.get_sections()
        is_open = saved.get(key, self._SECTION_DEFAULTS[key])
        inner = card.inner
        header = SectionHeader(inner, title, lambda: self._toggle_section(key), is_open)
        body = tk.Frame(inner, bg=PAL["card"])
        sec = self._sections[key] = {"card": card, "header": header, "body": body,
                                     "open": is_open, "summary": summary}
        self._place_section(sec)
        try:
            header.set_open(is_open, summary() if summary else "")
        except Exception:  # noqa: BLE001 - the content is built after this; refreshed then
            header.set_open(is_open, "")
        return body

    @staticmethod
    def _place_section(sec):
        """Header and content share one line: the header (chevron and name) on the left,
        the content beside it - so an open card is no taller than it was before it could
        close. Closed, the header takes the whole width for its summary."""
        sec["header"].pack_forget()
        sec["body"].pack_forget()
        if sec["open"]:
            sec["header"].pack(side="left", anchor="n")
            sec["body"].pack(side="left", fill="x", expand=True, padx=(10, 0))
        else:
            sec["header"].pack(side="left", fill="x", expand=True)

    def _toggle_section(self, key, is_open=None):
        sec = self._sections.get(key)
        if sec is None:
            return
        want = (not sec["open"]) if is_open is None else bool(is_open)
        if want == sec["open"]:
            return
        sec["open"] = want
        if key == "facts":
            (self.detail_facts.grid if want else self.detail_facts.grid_remove)()
        else:
            self._place_section(sec)
        CFG.set_section(key, want)
        self._refresh_sections()
        # The card just changed height; size and paint it (and what moved) now - the same
        # deferred-event problem as a screen switch (see _repaint).
        self._repaint(sec["card"])
        self._repaint(self.detail_screen)

    def _refresh_sections(self):
        """Keep each closed card's one-line summary true."""
        for sec in getattr(self, "_sections", {}).values():
            fn = sec["summary"]
            try:
                sec["header"].set_open(sec["open"], fn() if fn else "")
            except Exception:  # noqa: BLE001 - a summary is a courtesy
                pass

    def _build_detail_screen(self, parent):
        root = parent
        self._sections = {}
        top = RoundedCard(root)
        top.pack(fill="x", pady=(0, 6))
        ti = top.inner
        ti.config(padx=12, pady=7)
        ti.columnconfigure(0, weight=1)
        # The title can be long (a document review lists its targets and file
        # count), so it gets a row of its own and wraps to the card's width;
        # the actions sit on the line below and can never be squeezed by it.
        self.detail_title = tk.Label(ti, text="", font=FONT_B, bg=PAL["card"],
                                     fg=PAL["text"], anchor="w", justify="left")
        self.detail_title.grid(row=0, column=0, sticky="ew")
        _wrap_to_width(self.detail_title)
        # When the job last ran, in faint type: "27 mins ago", "2 days ago".
        self.detail_ago = tk.Label(ti, text="", font=FONT_XS, bg=PAL["card"],
                                   fg=PAL["muted"], anchor="w")
        self.detail_ago.grid(row=3, column=0, sticky="w")
        # What the job is, one fact to a cell with its Material icon - not one long line.
        self.detail_facts = tk.Frame(ti, bg=PAL["card"])
        self.detail_facts.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self.detail_facts.columnconfigure(0, weight=1, uniform="facts")
        self.detail_facts.columnconfigure(1, weight=1, uniform="facts")
        self._facts_shown = None
        # "Details" opens and closes the facts under the title; the title and the
        # buttons stay, so the job can always be stopped or retried.
        facts_open = CFG.get_sections().get("facts", self._SECTION_DEFAULTS["facts"])
        self._facts_toggle = SectionHeader(ti, "DETAILS", lambda: self._toggle_section("facts"),
                                           facts_open)
        self._facts_toggle.grid(row=0, column=1, sticky="ne", padx=(8, 0))
        self._sections["facts"] = {"card": top, "header": self._facts_toggle, "body": None,
                                   "open": facts_open, "summary": None}
        if not facts_open:
            self.detail_facts.grid_remove()
        actions = tk.Frame(ti, bg=PAL["card"])
        actions.grid(row=2, column=0, sticky="w", pady=(6, 0))
        self.stop_btn = RoundedButton(actions, text="■  Stop", command=self._stop,
                                      style="outline", height=30, width=110,
                                      font=FONT_S)
        self.stop_btn.pack(side="left")
        self.stop_btn.set_enabled(False)
        # Starting another job should not mean backing out to the list first.
        self.new_job_btn = RoundedButton(actions, text="+  New job",
                                         command=self._new_from_detail,
                                         style="outline", height=30, width=110,
                                         font=FONT_S)
        self.new_job_btn.pack(side="left", padx=(8, 0))
        # ---- model: what this run used, and what a retry will use. Changing it
        # affects only the next run of this job, never the one in progress. ----
        mrow = RoundedCard(root)
        mrow.pack(fill="x", pady=(0, 6))
        mrow.inner.config(padx=12, pady=5)
        mi_ = self._section(mrow, "model", "MODEL",
                            lambda: self.detail_model_picker.get() or default_model_label())
        self.detail_model_picker = Picker(mi_, title="SELECT MODEL", empty_label=default_model_label,
                                          group_key=None, empty_hint="Loading models…",
                                          field_height=26, field_chars=34)
        self.detail_model_picker.pack(side="left")
        self.detail_model_hint = self._lab(mi_, "", font=FONT_XS)
        self.detail_model_hint.pack(side="left", padx=(10, 0))
        self._model_card = mrow
        # ---- reviewer role: a document review only. Like the model, what this run
        # used and what a retry will use - pick another role, then press Retry. ----
        rc_ = RoundedCard(root)
        self.detail_role_card = rc_
        rc_.inner.config(padx=12, pady=5)
        ri_ = self._section(rc_, "role", "REVIEWER ROLE",
                            lambda: DR.persona_label(self.detail_persona))
        # Two rows sharing one caption column, so the progress line starts under the
        # role buttons it reports on: what the next Retry uses, then (only while
        # several roles run, or once they have) where each role has got to.
        ri_.grid_columnconfigure(1, weight=1)
        rrow = tk.Frame(ri_, bg=PAL["card"])
        rrow.grid(row=0, column=1, sticky="w")
        self.detail_persona = DR.DEFAULT_PERSONA
        self.detail_role_btns = {}
        for key, width in (("ba", 132), ("architect", 100), ("qa", 60)):
            btn = RoundedButton(rrow, text=DR.PERSONAS[key]["label"], height=26, width=width,
                                font=FONT_XS, command=lambda k=key: self._toggle_detail_persona(k))
            btn.pack(side="left", padx=(0, 6))
            self.detail_role_btns[key] = btn
        self.detail_role_hint = self._lab(rrow, "", font=FONT_XS)
        self.detail_role_hint.pack(side="left", padx=(4, 0))
        self.detail_roles_caption = self._lab(ri_, "PROGRESS", font=FONT_XS)
        self.detail_roles_line = tk.Frame(ri_, bg=PAL["card"])
        # One item per role, created once and only re-labelled: no layout churn while
        # the job runs. A glyph in the state's colour, then the role and its state.
        self.detail_role_items = {}
        for key in DR.COMPREHENSIVE_ORDER:
            item = tk.Frame(self.detail_roles_line, bg=PAL["card"])
            mark = tk.Label(item, text="", font=FONT_S, bg=PAL["card"], width=2, anchor="w")
            mark.pack(side="left")
            words = tk.Label(item, text="", font=FONT_XS, bg=PAL["card"], fg=PAL["muted"])
            words.pack(side="left")
            self.detail_role_items[key] = (item, mark, words)
        # ---- progress: below the action, because it reports on it ----
        self.seg = ProgressBar(root)
        self.seg.pack(fill="x", pady=(2, 4))

        # ---- verdict + impact, one compact row ----
        vc = RoundedCard(root)
        vc.pack(fill="x", pady=(0, 6))
        vc.inner.config(padx=14, pady=4)
        vi = self._section(vc, "verdict", "RESULT", self._verdict_summary)
        vi.columnconfigure(0, weight=3, uniform="v")
        vi.columnconfigure(1, weight=2, uniform="v")
        vi.columnconfigure(2, weight=2, uniform="v")
        self._lab(vi, "VERDICT").grid(row=0, column=0, sticky="w")
        self._lab(vi, "IMPACT").grid(row=0, column=1, sticky="w")
        self._lab(vi, "TOKENS").grid(row=0, column=2, sticky="w")
        self.verdict_val = tk.Label(vi, text="Not run yet", font=(_FAMILY, _pt(11), "bold"),
                                    bg=PAL["card"], fg=PAL["text"], anchor="w",
                                    justify="left")
        self.verdict_val.grid(row=1, column=0, sticky="ew")
        self.impact_val = tk.Label(vi, text="-", font=(_FAMILY, _pt(11), "bold"),
                                   bg=PAL["card"], fg=PAL["text"], anchor="w",
                                   justify="left")
        self.impact_val.grid(row=1, column=1, sticky="ew")
        self.tokens_val = tk.Label(vi, text="-", font=(_FAMILY, _pt(11), "bold"),
                                   bg=PAL["card"], fg=PAL["muted"], anchor="w",
                                   justify="left")
        self.tokens_val.grid(row=1, column=2, sticky="ew")

        # ---- steering note: an instruction the reviewer picks up at its next
        # turn, without waiting for it to ask something first. Always in the
        # layout; greyed out once the job can no longer act on one. ----
        nc = RoundedCard(root)
        self._note_card = nc
        nc.pack(fill="x", pady=(0, 6))
        nc.inner.config(padx=12, pady=6)
        ni = self._section(nc, "note", "STEERING NOTE",
                           lambda: "send the reviewer an instruction mid-run")
        nrow = tk.Frame(ni, bg=PAL["card"])
        nrow.pack(fill="x")
        self.note_entry = self._entry(nrow)
        self.note_entry.pack(side="left", fill="x", expand=True, ipady=3, padx=(0, 8))
        _add_placeholder(self.note_entry, self._NOTE_PLACEHOLDER)
        self.note_entry.bind("<Return>", lambda _e: self._send_note())
        self.note_send_btn = RoundedButton(nrow, text="Send note", command=self._send_note,
                                           style="outline", height=30, width=90,
                                           font=FONT_S)
        self.note_send_btn.pack(side="left")

        # ---- agent conversation (packed only while a question is open) ----
        self.agent_panel = AgentPanel(root, on_send=self._answer_agent,
                                      on_skip=lambda: self._answer_agent(""))

        # ---- log console (expands; squeezes first on short windows) ----
        lc = RoundedCard(root, fill_key="log_bg", outline_key="border", stretch=True)
        self._log_card = lc
        lc.pack(fill="both", expand=True)
        li = lc.inner
        li.config(padx=10, pady=8)
        lhead = tk.Frame(li, bg=PAL["log_bg"])
        lhead.pack(fill="x")
        # OUTPUT is the reviewer's own transcript, whatever the chat is doing; the
        # title never changes (FR-CHAT-1a).
        lt = tk.Label(lhead, text="OUTPUT", font=FONT_XS,
                      bg=PAL["log_bg"], fg=PAL["muted"])
        lt.pack(side="left")
        self.chat_toggle = tk.Label(lhead, text="Chat ▸", font=FONT_XS, bg=PAL["log_bg"],
                                    fg=PAL["accent_text"], cursor="hand2", padx=6)
        self.chat_toggle.pack(side="right")
        self.chat_toggle.bind("<Button-1>", lambda _e: self._toggle_chat())
        # Clearing belongs to the log, not to a full-width button competing
        # with the primary action for attention.
        self.clear_btn = tk.Label(lhead, text="Clear", font=FONT_XS, bg=PAL["log_bg"],
                                  fg=PAL["muted"], cursor="hand2", padx=6)
        self.clear_btn.pack(side="right")
        self.clear_btn.bind("<Button-1>", lambda _e: self._clear_log())
        self.clear_btn.bind("<Enter>", lambda e: e.widget.config(fg=PAL["accent"]))
        self.clear_btn.bind("<Leave>", lambda e: e.widget.config(fg=PAL["muted"]))
        self._link(lhead, "Save log…", lambda: self._save_log_bundle("job"),
                   bg=PAL["log_bg"]).pack(side="right")
        # The output section, shared with the live chat when it is open.
        self.out_split = OutputSplit(li, on_send=self._send_chat)
        self.out_split.pack(fill="both", expand=True, pady=(4, 0))
        lbody = self.out_split.out
        # The findings at a glance, on the left of the output and inside it; packed
        # only once a finished review has findings (see _render_glance).
        self.glance = FindingsGlance(lbody, on_pick=self._find_in_log)
        self._found_job = None
        self._finding_lines = {}       # uid -> OUTPUT line, see _mark_findings
        self.glance_rule = tk.Frame(lbody, bg=PAL["border"], width=1)
        lbody.bind("<Configure>", lambda e: self.glance.fit(e.width), add="+")
        self.log = tk.Text(lbody, height=4, font=_mono(), bg=PAL["log_bg"],
                           fg=PAL["log_fg"], insertbackground=PAL["log_fg"],
                           relief="flat", wrap="word",
                           # Tk draws a focus ring by default. It blends into
                           # the background on X11 but renders as a hard white
                           # rectangle around the console on macOS.
                           highlightthickness=0, borderwidth=0)
        scroll = ThinScrollbar(lbody, command=self.log.yview, bg_key="log_bg")
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y", padx=(4, 0))
        # Agent prose gets the logo blue; it is neither PRISM's own output nor
        # an error, and colouring it red on a stray word like "error handling"
        # made ordinary commentary look like a failure.
        self.log.tag_config("agent", foreground=PAL["accent_text"])
        self.log.tag_config("tool", foreground=PAL["muted"])
        self.log.tag_config("ok", foreground=PAL["good"])
        self.log.tag_config("warn", foreground=PAL["warn"])
        self.log.tag_config("err", foreground=PAL["bad"])
        self.log.tag_config("ph", foreground=PAL["log_ph"])
        self._verdict_cache = ""
        self._log_placeholder = True
        self._show_placeholder()
        self._reset_progress(silent=True)

    def _place_midrow(self):
        """Grid the mapping and model cards for the current mode.

        Single-repo projects never map anything, so rather than leaving half
        the row empty the model card spans it.
        """
        show_map = self.mode == "multi"
        if show_map:
            self.map_card.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
            self.model_card.grid(row=0, column=1, columnspan=1, sticky="nsew", padx=(5, 0))
        else:
            self.map_card.grid_remove()
            self.model_card.grid(row=0, column=0, columnspan=2, sticky="nsew", padx=0)
        # The cards just changed size (or one appeared). Same deferred-event
        # problem as a screen switch, so size and paint them now.
        if getattr(self, "midrow", None) is not None:
            self._repaint(self.midrow)

    def _sync_review_dependency(self):
        """"Update PR description" has nothing to draw from without a review
        having run, so it's forced off and greyed out while "Agentic PR
        review" is off - restoring whatever it was set to once review comes
        back on, rather than losing the user's choice.
        """
        reviewing = self.rev_var.get()
        if not reviewing:
            self._upd_before_review_off = self.upd_var.get()
            self.upd_var.set(False)
        else:
            self.upd_var.set(getattr(self, "_upd_before_review_off", True))
        self.upd_row.set_enabled(reviewing)

    # ----- badge -----
    def _draw_badge(self):
        c = self._badge
        c.delete("all")
        c.config(bg=PAL["page"])
        _rr(c, 2, 2, 30, 30, 8, PAL["badge_bg"], None)
        c.create_text(16, 16, text="◇", fill=PAL["badge_fg"], font=(_FAMILY, _pt(13), "bold"))

    # ----- log -----
    def _show_placeholder(self):
        self.log.delete("1.0", "end")
        self.log.insert("end", "Waiting to start…", "ph")
        self._log_placeholder = True

    def _clear_log(self):
        self._show_placeholder()

    def _append(self, line, tag=None):
        if self._log_placeholder:
            self.log.delete("1.0", "end")
            self._log_placeholder = False
        self.log.insert("end", line + "\n", tag or ())
        self.log.see("end")

    # ----- models -----
    def _load_models_async(self, force=False, _auto=False):
        """Feed the picker from the engine's model list without freezing the UI.

        The worker thread never touches Tk (not thread-safe) - it posts the
        list to the main-thread queue consumed by _drain_logs. Cached at the
        orchestrator level after the first call, so every job created in this
        session reuses the same list instead of re-asking the engine - that
        enumeration is what made the picker feel slow to even open. Only the
        refresh button (↻) forces a fresh ask.
        """
        self.model_count.config(text="loading…")
        self.model_picker.set_empty_hint("Loading models…")
        if self._models_retry_job is not None:
            self.after_cancel(self._models_retry_job)
            self._models_retry_job = None
        if force and not _auto:
            self._models_retries = 0        # the user asked: start counting afresh
        def work():
            models = list_available_models(force=force)
            # App-level message, not a job's: the drain unpacks three
            # fields, so carry a null job id rather than a short tuple.
            self.log_q.put((None, "models", models))
        threading.Thread(target=work, daemon=True).start()

    # The engine sometimes cannot answer for a few seconds after it starts, so
    # an empty answer is retried on its own before the user is asked to.
    _MODELS_RETRY_EVERY = 8000      # ms
    _MODELS_MAX_RETRIES = 5

    def _apply_models(self, models):
        self.model_picker.set_models(models)
        picker = getattr(self, "detail_model_picker", None)
        if picker is not None:
            picker.set_models(models)
            job = self.manager.jobs.get(self.selected_job_id)
            if job is not None:      # set_models drops a value the list lacks
                picker.set_custom(self._job_model(job))
        if getattr(self, "doc_form", None) is not None:
            self.doc_form.set_models(models)
        for p in getattr(self, "default_model_pickers", {}).values():
            p.set_models(models)
        self._refresh_default_models()
        # The project page's: set_models drops a value the list lacks, so put it back.
        for p in (getattr(self, "pf_model", None), getattr(self, "pf_doc_model", None)):
            if p is not None:
                keep = p.get()
                p.set_models(models)
                p.set_custom(keep)
        n_prov = len({m.partition("/")[0] for m in models}) if models else 0
        if models:
            self._models_retries = 0
            self.model_count.config(text=f"{len(models)} models · {n_prov} providers")
            self.model_picker.set_empty_hint("Loading models…")
            return
        if self._models_retries < self._MODELS_MAX_RETRIES:
            self._models_retries += 1
            self.model_count.config(text="could not list models - retrying…")
            self.model_picker.set_empty_hint("Couldn't list models yet - retrying…")
            self._models_retry_job = self.after(
                self._MODELS_RETRY_EVERY,
                lambda: self._load_models_async(force=True, _auto=True))
        else:
            self.model_count.config(text="could not list models")
            self.model_picker.set_empty_hint(
                "Couldn't list models. Press ↻ to try again, or leave the "
                "default model selected.")

    # ----- repos: scan root, single mode or BE/FE mapping -----
    def _browse(self):
        """Pick the project folder with the platform's own chooser.

        On Linux that is the desktop's modern dialog (see folderpicker); Tk's
        old built-in one is only the fallback. The native dialog blocks, so it
        runs on a thread while the window keeps painting, and the answer is
        collected by polling - Tk must only be touched from this thread.
        """
        if self._browsing:
            return
        title = "Select project root folder"
        start = self.proj_var.get().strip()
        if not folderpicker.native_available():
            return self._apply_browsed(
                filedialog.askdirectory(title=title, initialdir=start or None))
        self._browsing = True
        box = {}

        def work():
            box["path"] = folderpicker.pick_folder(title, start)

        worker = threading.Thread(target=work, daemon=True)
        worker.start()

        def poll():
            if worker.is_alive():
                self.after(100, poll)
                return
            self._browsing = False
            path = box.get("path")
            if path is None:        # the native dialog could not open at all
                path = filedialog.askdirectory(title=title, initialdir=start or None)
            self._apply_browsed(path)
        self.after(100, poll)

    def _apply_browsed(self, d):
        if d:
            self.repo_var.set("")
            self.proj_var.set(d)  # the trace re-runs detection
            CFG.set_last_folder(d)
            self._refresh_detection()

    def _on_proj_changed(self, *_a):
        """Debounced re-scan - typing a path fires one write per keystroke."""
        # The repo name is derived from the folder, so it must not outlive it.
        self.repo_var.set("")
        if getattr(self, "_detect_job", None) is not None:
            try:
                self.after_cancel(self._detect_job)
            except Exception:  # noqa: BLE001
                pass
        self._detect_job = self.after(400, self._detect_now)

    def _detect_now(self):
        self._detect_job = None
        try:
            self._refresh_detection()
        except Exception as e:  # noqa: BLE001
            self._set_hint(f"Could not scan folder: {e}", "bad")

    def _refresh_detection(self):
        """Scan the root folder for git clones and pick single vs multi mode.

        - Root folder itself is a repo → single mode, mapping skipped.
        - 0–1 subdir clones → single mode (0 = API mode, repo name typed in).
        - 2+ subdir clones → multi mode: user confirms BE/FE mapping.
        Nothing is hardcoded - everything comes from `.git` discovery plus
        generic backend/frontend name heuristics.
        """
        raw = self.proj_var.get().strip()
        if not raw:
            # Nothing chosen yet: stay inert rather than scanning some default.
            self.mode = "single"
            self.detected = []
            self.single_path = None
            self._place_midrow()
            self._refresh_host()
            self._set_hint("Select your project folder to begin - "
                           "PRISM scans it for git clones.", "muted")
            return
        base = Path(raw)
        if not base.is_dir():
            # Reset to the safest mode so a stale multi-repo mapping from a
            # previous folder can never be used for the next run.
            self.mode = "single"
            self.detected = []
            self.single_path = None
            self._place_midrow()
            self._refresh_host()
            self._set_hint("Select a valid root folder.", "bad")
            return
        root_is_repo = (base / ".git").exists()
        subs = [(n, p) for n, p in detect_local_repos(str(base))
                if Path(p) != base]
        if root_is_repo or len(subs) <= 1:
            self.mode = "single"
            self.detected = subs
            if root_is_repo:
                self.single_path = str(base)
                if not self.repo_var.get().strip():
                    self.repo_var.set(base.name)
                self._set_hint(f"Single repository: {base.name} - mapping skipped.", "muted")
            elif len(subs) == 1:
                self.single_path = subs[0][1]
                if not self.repo_var.get().strip():
                    self.repo_var.set(subs[0][0])
                self._set_hint(f"Single repository detected: {subs[0][0]}.", "muted")
            else:
                self.single_path = None
                self._set_hint("No local clones detected - review will use the "
                               "CodeCommit API. Type the repo name manually.", "warn")
            self._place_midrow()
        else:
            self.mode = "multi"
            self.detected = subs
            names = [n for n, _ in subs]
            self.be_picker.set_models(names)
            self.fe_picker.set_models(names)
            self._auto_guess(names)
            self._place_midrow()
            self._set_hint(f"{len(subs)} clones detected - confirm backend / frontend "
                           f"mapping below.", "muted")
        self._rebuild_target_row()
        self._refresh_host()

    def _auto_guess(self, names):
        """Pre-fill BE/FE mapping: the project's own when the folder is the project's,
        else from generic folder-name conventions."""
        be_hit = next((n for n in names if _guess_role(n) == "BE"), "")
        fe_hit = next((n for n in names if _guess_role(n) == "FE"), "")
        if be_hit and not fe_hit and len(names) == 2:
            fe_hit = next(n for n in names if n != be_hit)
        if fe_hit and not be_hit and len(names) == 2:
            be_hit = next(n for n in names if n != fe_hit)
        folder, roles = getattr(self, "_project_roles", ("", {}))
        if folder and self.proj_var.get().strip() == folder:
            be_hit = roles.get("BE") if roles.get("BE") in names else be_hit
            fe_hit = roles.get("FE") if roles.get("FE") in names else fe_hit
        if be_hit:
            self.be_picker.set_custom(be_hit)
        if fe_hit:
            self.fe_picker.set_custom(fe_hit)

    def _rebuild_target_row(self):
        """Left cell of the target row: repo textbox (single) or BE/FE toggle (multi)."""
        for w in self.leftbox.winfo_children():
            w.destroy()
        self.tbe_btn = None
        self.tfe_btn = None
        if self.mode == "multi":
            self._lab(self.leftbox, "Review target").pack(anchor="w", pady=(0, 4))
            brow = tk.Frame(self.leftbox, bg=PAL["card"])
            brow.pack(anchor="w")
            self.tbe_btn = RoundedButton(brow, text="Backend", height=30, width=108,
                                         font=FONT_S,
                                         command=lambda: self._set_target("BE"))
            self.tfe_btn = RoundedButton(brow, text="Frontend", height=30, width=108,
                                         font=FONT_S,
                                         command=lambda: self._set_target("FE"))
            self.tbe_btn.pack(side="left", padx=(0, 6))
            self.tfe_btn.pack(side="left")
            self._set_target(self.target_var.get() or "BE")
        elif getattr(self, "_host_info", {}).get("host") == GL.HOST_GITLAB:
            # The project field is on the Host line; the PR id is the MR number.
            self._lab(self.leftbox, "GitLab merge request").pack(anchor="w", pady=(0, 4))
            self._lab(self.leftbox, "project is shown below; enter the MR number as the id",
                      font=FONT_XS).pack(anchor="w", ipady=6)
        else:
            self._lab(self.leftbox, "CodeCommit repo").pack(anchor="w", pady=(0, 4))
            self._entry(self.leftbox, self.repo_var).pack(fill="x", ipady=3)

    def _set_target(self, which):
        self.target_var.set(which)
        if self.tbe_btn is not None:
            self.tbe_btn.set_selected(which == "BE")
            self.tfe_btn.set_selected(which == "FE")
        if getattr(self, "host_lab", None) is not None:
            self._refresh_host()

    def _form_clone(self):
        """The clone the PR form would review now, or None (API mode)."""
        if self.mode == "multi":
            picked = self._mapping().get(self.target_var.get() or "BE")
            return picked[1] if picked else None
        return self.single_path

    def _refresh_host(self):
        """Show the host and project read from the chosen clone's origin remote."""
        clone = self._form_clone()
        info = PC.detect_host(clone) if clone else GL.classify_remote("")
        changed = clone != self._host_clone
        self._host_info, self._host_clone = info, clone
        remote_region = info.get("region") if info["host"] == GL.HOST_CODECOMMIT else ""
        if remote_region:
            self.region_var.set(remote_region)
        self._show_region(info["host"] == GL.HOST_CODECOMMIT and not remote_region)
        if info["host"] == GL.HOST_GITLAB:
            if changed or not self.gl_project_var.get().strip():
                self.gl_project_var.set(info["project"])
            self.host_lab.config(text=f"Host: GitLab ({info['base_url']})  ·  project",
                                 fg=PAL["muted"])
            if not self.gl_project_entry.winfo_manager():
                self.gl_project_entry.pack(side="left", fill="x", expand=True, ipady=2,
                                           padx=(8, 0))
        else:
            if self.gl_project_entry.winfo_manager():
                self.gl_project_entry.pack_forget()
            if info["host"] == GL.HOST_UNSUPPORTED:
                self.host_lab.config(text="Host: not supported - this clone's origin is neither "
                                          "CodeCommit nor GitLab.", fg=PAL["bad"])
            else:
                self.host_lab.config(
                    text="Host: CodeCommit" + (f"  ·  repository {info['project']}"
                                               if info.get("project") else "")
                    + (f"  ·  region {remote_region}" if remote_region else ""),
                    fg=PAL["muted"])
        if self.mode != "multi":
            self._rebuild_target_row()

    def _show_region(self, wanted):
        """The Region field, only while nothing else can tell PRISM the region."""
        box = getattr(self, "region_box", None)
        if box is None:
            return
        if wanted and not box.winfo_manager():
            box.pack(side="left")
        elif not wanted and box.winfo_manager():
            box.pack_forget()

    def _mapping(self):
        """Return {BE: (name, path), FE: (name, path)} for mapped clones."""
        by_name = dict(self.detected)
        out = {}
        for role, picker in (("BE", self.be_picker), ("FE", self.fe_picker)):
            name = picker.get().strip()
            if name and name in by_name:
                out[role] = (name, by_name[name])
        return out

    def _set_hint(self, text, color):
        self.clone_hint.config(text=text, fg=PAL[color])

    # ----- progress -----
    def _reset_progress(self, silent=False):
        self.stage_state = {sid: "pending" for sid, _ in STAGE_DEFS}
        self.stage_state[STAGE_SYNC] = "pending"  # tracked; shares the Merge caption
        self.seg.reset()
        if not silent:
            self.pill.set("Running…", "accent")
            self._paint_verdict()

    def _on_progress(self, stage, state):
        if stage not in self.stage_state:
            return
        self.stage_state[stage] = state
        if stage == STAGE_SYNC:
            # Sync has no cell of its own - it borrows the Merge cell.
            if state == "active":
                self.seg.set_stage(STAGE_MERGE, "active", "Syncing…")
            elif state == "done":
                self.seg.set_stage(STAGE_MERGE, "active")
            elif state == "error":
                self.seg.set_stage(STAGE_MERGE, "error")
            return
        if stage == STAGE_MERGE and self.stage_state.get(STAGE_SYNC) in ("active", "error"):
            # Sync owns the cell while running, and keeps it after a failure -
            # a trailing "merge skipped" must not paint over the error state.
            return
        if stage == STAGE_MERGE:
            self.seg.set_stage(stage, state)
        else:
            self.seg.set_stage(stage, state)

    def _set_status(self, txt, color):
        self.pill.set(txt, color)

    # ----- verdict / impact -----
    def _paint_impact(self, raw):
        """Show just `N/10`, prefixed by an icon scaled to the score."""
        m = _IMPACT_RE.search(raw or "")
        if not m:
            self.impact_val.config(text="-", fg=PAL["text"])
            self._refresh_sections()
            return
        score, out_of = m.group(1), m.group(2)
        icon, colour = _impact_style(score, out_of)
        label = f"{icon}  {score}/{out_of}".strip()
        self.impact_val.config(text=label, fg=PAL[colour])
        self._refresh_sections()

    def _paint_tokens(self, tokens):
        """Live running total for the whole pipeline run, updated as it goes
        rather than only once the run finishes - see TokenMeter."""
        total = (tokens or {}).get("total")
        self.tokens_val.config(text=_format_tokens(total) if total else "-")
        self._refresh_sections()

    def _verdict_summary(self):
        """The verdict card's header line while it is closed: verdict, impact, tokens."""
        bits = [self.verdict_val.cget("text"), self.impact_val.cget("text"),
                self.tokens_val.cget("text")]
        return "  ·  ".join(b.strip() for b in bits if b and b.strip() not in ("", "-"))

    def _paint_verdict(self):
        try:
            self.verdict_val.config(fg=PAL[_verdict_colour(self._verdict_key)])
        except Exception:  # noqa: BLE001
            pass
        self._refresh_sections()

    # ----- run -----
    # ---------------- navigation ----------------
    def _show_screen(self, screen):
        for s in (self.jobs_screen, self.new_screen, self.detail_screen,
                  self.help_screen, self.settings_screen, self.cli_screen,
                  self.cli_detail_screen, self.projects_screen,
                  self.project_form_screen, self.requested_screen):
            if s is not screen and s.winfo_manager():
                s.pack_forget()
        if not screen.winfo_manager():
            screen.pack(fill="both", expand=True)
        self.screen = screen
        if screen is not self.cli_detail_screen:
            self.cli_detail_id = None
        if screen is not self.requested_screen:
            self.requested_id = None
        if screen is self.jobs_screen:
            if self.back_btn.winfo_manager():
                self.back_btn.pack_forget()
        elif not self.back_btn.winfo_manager():
            self.back_btn.pack(side="right", padx=(0, 10))
        self._repaint(screen)

    # ---------------- projects: the level above jobs ----------------
    def _reload_projects(self):
        """Read projects.json again (after a save or delete): kept in memory, since the
        jobs list consults it on every repaint."""
        try:
            self._projects = PJ.load_all()
        except Exception:  # noqa: BLE001 - an unreadable file: no projects, PRISM carries on
            self._projects = []
        cur = getattr(self, "current_project", None)
        self.current_project = next(
            (p for p in self._projects if cur and p["id"] == cur["id"]), None) or (
            PJ.last_shown() if self._projects else None)
        return self._projects

    def _project_of_job(self, job):
        """The project a job is listed under (projects.owner_of), or None with none."""
        return PJ.owner_of(job.spec, self._projects) if self._projects else None

    def _in_current_project(self, job):
        cur = self.current_project
        if cur is None:
            return True
        owner = self._project_of_job(job)
        return owner is None or owner["id"] == cur["id"]

    def _build_project_bar(self, parent):
        """The jobs screen's first line: which project's jobs these are (a breadcrumb back
        to the projects list), or, with none yet, an invitation to create one."""
        bar = tk.Frame(parent, bg=PAL["page"])
        bar.pack(fill="x", pady=(0, 6))
        self.project_bar = bar
        self._paint_project_bar()

    def _paint_project_bar(self):
        bar = self.project_bar
        for w in bar.winfo_children():
            w.destroy()
        cur = self.current_project
        if cur is None:
            tk.Label(bar, text="No project yet - create one to group your jobs and set the "
                               "repositories and instruction files once for all of them.",
                     font=FONT_XS, bg=PAL["page"], fg=PAL["muted"]).pack(side="left")
            RoundedButton(bar, text="+  New project", command=self.show_new_project,
                          style="outline", height=26, width=130, font=FONT_S).pack(side="right")
            return
        crumb = tk.Label(bar, text="PROJECTS", font=FONT_XS, bg=PAL["page"],
                         fg=PAL["accent_text"], cursor="hand2")
        crumb.pack(side="left")
        crumb.bind("<Button-1>", lambda _e: self.show_projects())
        tk.Label(bar, text="  /  ", font=FONT_XS, bg=PAL["page"],
                 fg=PAL["muted"]).pack(side="left")
        tk.Label(bar, text=cur["name"], font=FONT_B, bg=PAL["page"],
                 fg=PAL["text"]).pack(side="left")
        files = cur["instruction_files"]
        tk.Label(bar, text=f"   {PJ.summary(cur)}  ·  "
                           f"{_plural(len(files), 'instruction file')}",
                 font=FONT_XS, bg=PAL["page"], fg=PAL["muted"]).pack(side="left")
        edit = tk.Label(bar, text="Edit project", font=FONT_XS, bg=PAL["page"],
                        fg=PAL["accent_text"], cursor="hand2")
        edit.pack(side="right")
        edit.bind("<Button-1>", lambda _e, p=cur: self.show_edit_project(p))

    def open_project(self, project_id):
        """Show one project's jobs."""
        self.current_project = next(
            (p for p in self._projects if p["id"] == project_id), self.current_project)
        if self.current_project is not None:
            try:
                PJ.set_last_shown(self.current_project["id"])
            except OSError:
                pass
        self._paint_project_bar()
        self.show_jobs()

    # ----- the projects list -----
    def _build_projects_screen(self, parent):
        head = tk.Frame(parent, bg=PAL["page"])
        head.pack(fill="x", pady=(0, 8))
        self.projects_hdr = tk.Label(head, text="PROJECTS", font=FONT_XS, bg=PAL["page"],
                                     fg=PAL["muted"])
        self.projects_hdr.pack(side="left")
        RoundedButton(head, text="+  New project", command=self.show_new_project,
                      style="primary", height=32, width=150,
                      font=FONT_B).pack(side="right")
        self.projects_list = ScrollFrame(parent)
        self.projects_list.pack(fill="both", expand=True)

    def show_projects(self):
        self._close_pickers()
        self.selected_job_id = None
        self._show_screen(self.projects_screen)
        self._refresh_projects_list()

    def _refresh_projects_list(self):
        inner = self.projects_list.inner
        for w in inner.winfo_children():
            w.destroy()
        every = self._projects
        self.projects_hdr.config(text=f"PROJECTS  ·  {len(every)}")
        if not every:
            tk.Label(inner, text="No projects yet.\n\nA project is the folder that holds your "
                                 "repository - one (a mono-repo) or several side by side,\n"
                                 "such as a backend and a frontend. PRISM finds the "
                                 "repositories and their instruction files,\nand every pull-"
                                 "request and document review in the project uses them.",
                     font=FONT_S, bg=PAL["page"], fg=PAL["muted"],
                     justify="center").pack(pady=40)
            return
        counts = {}
        for job in self.manager.jobs.values():
            owner = self._project_of_job(job)
            if owner is not None:
                c = counts.setdefault(owner["id"], [0, 0])
                c[0] += 1
                c[1] += 1 if job.is_active else 0
        for p in every:
            total, active = counts.get(p["id"], [0, 0])
            row = ProjectRow(inner, p, total, active, on_open=self.open_project,
                             on_edit=self.show_edit_project,
                             current=self.current_project is not None
                             and self.current_project["id"] == p["id"])
            row.pack(fill="x", pady=(0, 6))
        self._repaint(inner)

    # ----- creating and editing a project -----
    def _build_project_form_screen(self, parent):
        """One page for a new project and for editing one: the folder (PRISM finds the
        repositories in it and which is backend and frontend), the instruction files every
        review enforces, and the defaults its jobs start with."""
        lab, entry = self._lab, self._entry
        arow = tk.Frame(parent, bg=PAL["page"])
        arow.pack(side="bottom", fill="x", pady=(6, 0))
        self.pf_save_btn = RoundedButton(arow, text="Save project", command=self._save_project,
                                         style="primary", height=38, radius=10,
                                         font=(_FAMILY, _pt(11), "bold"))
        self.pf_save_btn.pack(side="left", fill="x", expand=True)
        RoundedButton(arow, text="Cancel", command=self._cancel_project_form,
                      style="outline", height=38, radius=10, font=FONT_B,
                      width=120).pack(side="left", padx=(8, 0))
        self.pf_delete_btn = RoundedButton(arow, text="Delete project",
                                           command=self._delete_project, style="ghost",
                                           height=38, radius=10, font=FONT_S, width=140)
        head = tk.Frame(parent, bg=PAL["page"])
        head.pack(fill="x", pady=(0, 8))
        self.pf_title = tk.Label(head, text="NEW PROJECT", font=FONT_XS, bg=PAL["page"],
                                 fg=PAL["muted"])
        self.pf_title.pack(side="left")
        scroll = ScrollFrame(parent)
        scroll.pack(fill="both", expand=True)
        body = scroll.inner

        # ---- the project: name and folder ----
        card = RoundedCard(body)
        card.pack(fill="x", pady=(0, 6))
        ci = card.inner
        ci.config(padx=12, pady=8)
        lab(ci, "Project", font=FONT_B, fg="text").pack(anchor="w")
        lab(ci, "The folder holding the repository - a mono-repo - or the repositories side "
                "by side, such as a backend and a frontend clone.").pack(anchor="w",
                                                                           pady=(0, 6))
        grid = tk.Frame(ci, bg=PAL["card"])
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        lab(grid, "Name", font=FONT_S, fg="text").grid(row=0, column=0, sticky="w",
                                                        padx=(0, 10), pady=2)
        self.pf_name_var = tk.StringVar()
        entry(grid, self.pf_name_var).grid(row=0, column=1, sticky="ew", ipady=3, pady=2)
        lab(grid, "Folder", font=FONT_S, fg="text").grid(row=1, column=0, sticky="w",
                                                          padx=(0, 10), pady=2)
        self.pf_folder_var = tk.StringVar()
        entry(grid, self.pf_folder_var, mono=True).grid(row=1, column=1, sticky="ew",
                                                        ipady=3, pady=2)
        RoundedButton(grid, text="Browse", command=self._browse_project_folder,
                      style="outline", height=30, width=100, font=FONT_S).grid(
            row=1, column=2, padx=(8, 0), pady=2)
        self.pf_hint = lab(ci, "", font=FONT_XS)
        self.pf_hint.pack(anchor="w", pady=(6, 0))
        # Multi-repo: which clone is the backend and which the frontend.
        self.pf_map = tk.Frame(ci, bg=PAL["card"])
        self.pf_be = Picker(self.pf_map, title="SELECT BACKEND CLONE",
                            empty_label="Backend clone…", group_key=lambda m: "",
                            empty_hint="No clones detected", field_height=26, field_chars=30)
        self.pf_fe = Picker(self.pf_map, title="SELECT FRONTEND CLONE",
                            empty_label="Frontend clone…", group_key=lambda m: "",
                            empty_hint="No clones detected", field_height=26, field_chars=30)
        lab(self.pf_map, "Backend", font=FONT_S, fg="text").pack(side="left", padx=(0, 8))
        self.pf_be.pack(side="left")
        lab(self.pf_map, "Frontend", font=FONT_S, fg="text").pack(side="left", padx=(16, 8))
        self.pf_fe.pack(side="left")

        # ---- instruction files ----
        card = RoundedCard(body)
        card.pack(fill="x", pady=(0, 6))
        ci = card.inner
        ci.config(padx=12, pady=8)
        lab(ci, "Instruction files", font=FONT_B, fg="text").pack(anchor="w")
        lab(ci, "Every review in this project reads these files - and any file they point "
                "to - and reports what does not follow them. PRISM found the ones below in "
                "the repositories; untick any that are not rules for the code.").pack(
            anchor="w", pady=(0, 6))
        self.pf_files_box = tk.Frame(ci, bg=PAL["card"])
        self.pf_files_box.pack(fill="x")
        add = tk.Frame(ci, bg=PAL["card"])
        add.pack(fill="x", pady=(6, 0))
        self.pf_add_var = tk.StringVar()
        e = entry(add, self.pf_add_var, font=FONT_S, width=40)
        e.pack(side="left", ipady=2)
        e.bind("<Return>", lambda _e: self._add_project_file())
        RoundedButton(add, text="Add", command=self._add_project_file, style="outline",
                      height=26, width=70, font=FONT_S).pack(side="left", padx=(8, 0))
        RoundedButton(add, text="Pick files…", command=self._pick_project_files,
                      style="outline", height=26, width=110, font=FONT_S).pack(
            side="left", padx=(8, 0))
        lab(add, "A path from the project folder, a file name (any folder) or a pattern "
                 "(*guidelines*.md).", font=FONT_XS).pack(side="left", padx=(10, 0))

        # ---- the defaults its jobs start with ----
        pair = tk.Frame(body, bg=PAL["page"])
        pair.pack(fill="x", pady=(0, 6))
        pair.columnconfigure(0, weight=1, uniform="pf")
        pair.columnconfigure(1, weight=1, uniform="pf")
        pr = RoundedCard(pair)
        pr.grid(row=0, column=0, sticky="nsew", padx=(0, 3))
        pi = pr.inner
        pi.config(padx=12, pady=8)
        lab(pi, "Pull-request reviews - defaults", font=FONT_B, fg="text").pack(anchor="w")
        lab(pi, "What a new pull-request job in this project starts with. Each job can "
                "still change them.").pack(anchor="w", pady=(0, 6))
        self.pf_model = Picker(pi, title="SELECT MODEL", empty_label=default_model_label,
                               group_key=None, empty_hint="Loading models…", field_height=26)
        self.pf_model.pack(fill="x")
        rrow = tk.Frame(pi, bg=PAL["card"])
        rrow.pack(fill="x", pady=(6, 2))
        lab(rrow, "Region", font=FONT_S, fg="text").pack(side="left", padx=(0, 8))
        self.pf_region_var = tk.StringVar()
        entry(rrow, self.pf_region_var, width=14).pack(side="left", ipady=2)
        lab(rrow, "when the clone's remote does not name one", font=FONT_XS).pack(
            side="left", padx=(8, 0))
        self.pf_flags = {}
        for key, text in (("do_review", "Agentic PR review"),
                          ("do_update_desc", "Update PR description after review"),
                          ("do_sync", "Sync with base branch when diverged"),
                          ("do_merge", "Merge PR"),
                          ("dry_run", "Dry run - skip writes and merges")):
            var = tk.BooleanVar(value=key != "dry_run")
            CheckRow(pi, text, var, muted=key == "dry_run").pack(anchor="w")
            self.pf_flags[key] = var
        lab(pi, "Custom instructions", font=FONT_S).pack(anchor="w", pady=(6, 2))
        self.pf_instr = self._pf_text(pi)
        dc = RoundedCard(pair)
        dc.grid(row=0, column=1, sticky="nsew", padx=(3, 0))
        di = dc.inner
        di.config(padx=12, pady=8)
        lab(di, "Document reviews - defaults", font=FONT_B, fg="text").pack(anchor="w")
        lab(di, "What a new document review in this project starts with.").pack(
            anchor="w", pady=(0, 6))
        self.pf_doc_model = Picker(di, title="SELECT MODEL", empty_label=default_model_label,
                                   group_key=None, empty_hint="Loading models…",
                                   field_height=26)
        self.pf_doc_model.pack(fill="x")
        self.pf_roles = {}
        self.pf_scrutiny = {}
        levels = [(k, DR.SCRUTINY_LABELS[k]) for k in DR.SCRUTINY_LEVELS]
        for key in DR.COMPREHENSIVE_ORDER:
            row = tk.Frame(di, bg=PAL["card"])
            row.pack(fill="x", pady=(4, 0))
            var = tk.BooleanVar(value=True)
            CheckRow(row, DR.PERSONAS[key]["label"], var).pack(side="left")
            pick = ChoicePicker(row, levels, title=DR.PERSONAS[key]["label"].upper()
                                + " - SCRUTINY", field_width=110)
            pick.set(DR.DEFAULT_SCRUTINY)
            pick.pack(side="right")
            self.pf_roles[key], self.pf_scrutiny[key] = var, pick
        qrow = tk.Frame(di, bg=PAL["card"])
        qrow.pack(fill="x", pady=(6, 2))
        lab(qrow, "Requirements", font=FONT_S, fg="text").pack(side="left", padx=(0, 8))
        self.pf_req_var = tk.StringVar()
        entry(qrow, self.pf_req_var, mono=True).pack(side="left", fill="x", expand=True,
                                                     ipady=2)
        RoundedButton(qrow, text="Browse", style="outline", height=26, width=80,
                      font=FONT_XS, command=lambda: self._pick_folder(
                          "Select the requirements folder", self.pf_req_var.get().strip()
                          or self.pf_folder_var.get().strip(),
                          self.pf_req_var.set)).pack(side="left", padx=(6, 0))
        self.pf_doc_flags = {}
        for key, text, default in (("doc_commit", "Commit the review comments", True),
                                   ("doc_push", "Push the commit", True),
                                   ("doc_dry_run", "Dry run - write nothing", False)):
            var = tk.BooleanVar(value=default)
            CheckRow(di, text, var, muted=key == "doc_dry_run").pack(anchor="w")
            self.pf_doc_flags[key] = var
        lab(di, "Custom instructions", font=FONT_S).pack(anchor="w", pady=(6, 2))
        self.pf_doc_instr = self._pf_text(di)
        self._pf_editing = None
        self._pf_detected = {}
        self._pf_file_vars = {}
        self._pf_detect_job = None
        self.pf_folder_var.trace_add("write", lambda *_a: self._schedule_project_detect())

    def _pf_text(self, parent):
        box = tk.Text(parent, height=3, width=1, font=FONT_S, bg=PAL["field"],
                      fg=PAL["text"], insertbackground=PAL["text"], relief="flat",
                      wrap="word", highlightthickness=1, highlightbackground=PAL["border"],
                      highlightcolor=PAL["accent"])
        box.pack(fill="x")
        return box

    def _pick_folder(self, title, start, apply):
        """The platform's folder chooser (Tk's as the fallback), off the UI thread."""
        if not folderpicker.native_available():
            path = filedialog.askdirectory(title=title, initialdir=start or None)
            if path:
                apply(path)
            return
        box = {}
        worker = threading.Thread(
            target=lambda: box.update(path=folderpicker.pick_folder(title, start)),
            daemon=True)
        worker.start()

        def poll():
            if worker.is_alive():
                self.after(100, poll)
                return
            path = box.get("path")
            if path is None:
                path = filedialog.askdirectory(title=title, initialdir=start or None)
            if path:
                apply(path)
        self.after(100, poll)

    def _browse_project_folder(self):
        self._pick_folder("Select the project folder", self.pf_folder_var.get().strip(),
                          self.pf_folder_var.set)

    def show_new_project(self):
        self._open_project_form(None)

    def show_edit_project(self, project):
        self._open_project_form(project)

    def _open_project_form(self, project):
        """Fill the form from `project` (None: a new one) and show it."""
        self._close_pickers()
        if not self._project_form_built:
            self._build_project_form_screen(self.project_form_screen)
            self._project_form_built = True
            models = list(getattr(self.model_picker, "_models", []) or [])
            if models:
                self.pf_model.set_models(models)
                self.pf_doc_model.set_models(models)
        self._pf_editing = project
        p = project or {}
        d = p.get("defaults") or {}
        self.pf_title.config(text="EDIT PROJECT" if project else "NEW PROJECT")
        self.pf_save_btn.set_text("Save project" if project else "Create project")
        if project:
            if not self.pf_delete_btn.winfo_manager():
                self.pf_delete_btn.pack(side="left", padx=(8, 0))
        elif self.pf_delete_btn.winfo_manager():
            self.pf_delete_btn.pack_forget()
        self._pf_chosen = list(p.get("instruction_files") or []) if project else None
        self._pf_detected = {}
        self.pf_name_var.set(p.get("name") or "")
        self.pf_folder_var.set(p.get("folder") or "")      # starts the detection
        self.pf_model.set_custom(d.get("model") or "")
        self.pf_region_var.set(d.get("region") or "")
        for key, var in self.pf_flags.items():
            var.set(d.get(key, key != "dry_run"))
        self.pf_instr.delete("1.0", "end")
        self.pf_instr.insert("1.0", d.get("custom_instructions") or "")
        self.pf_doc_model.set_custom(d.get("doc_model") or "")
        lenses = DR.lenses_of(d.get("doc_persona") or DR.DEFAULT_PERSONA)
        for key, var in self.pf_roles.items():
            var.set(key in lenses)
            self.pf_scrutiny[key].set(DR.scrutiny_of(d.get("doc_scrutiny") or "", key))
        self.pf_req_var.set(d.get("doc_requirements") or "")
        for key, var in self.pf_doc_flags.items():
            var.set(d.get(key, key != "doc_dry_run"))
        self.pf_doc_instr.delete("1.0", "end")
        self.pf_doc_instr.insert("1.0", d.get("doc_custom_instructions") or "")
        self._show_screen(self.project_form_screen)
        self._detect_project_now()

    def _schedule_project_detect(self):
        if self._pf_detect_job is not None:
            try:
                self.after_cancel(self._pf_detect_job)
            except Exception:  # noqa: BLE001
                pass
        self._pf_detect_job = self.after(500, self._detect_project_now)

    def _detect_project_now(self):
        """Find the repositories and instruction files in the folder, in the background
        (a large repository takes a moment), then show them."""
        self._pf_detect_job = None
        folder = self.pf_folder_var.get().strip()
        if not folder:
            self._show_project_detection(folder, PJ.detect(""))
            return
        self.pf_hint.config(text="Looking for repositories and instruction files…",
                            fg=PAL["muted"])
        box = {}
        worker = threading.Thread(target=lambda: box.update(found=PJ.detect(folder)),
                                  daemon=True)
        worker.start()

        def poll():
            if worker.is_alive():
                self.after(100, poll)
            elif folder == self.pf_folder_var.get().strip():
                self._show_project_detection(folder, box.get("found") or PJ.detect(""))
        self.after(100, poll)

    def _show_project_detection(self, folder, found):
        self._pf_detected = found
        repos = found["repos"]
        if found["problem"]:
            self.pf_hint.config(text=found["problem"], fg=PAL["warn" if folder else "muted"])
        elif found["layout"] == PJ.LAYOUT_MULTI:
            self.pf_hint.config(text=f"Multi-repo project: {len(repos)} clones. Confirm which "
                                     f"is the backend and which the frontend.", fg=PAL["good"])
        else:
            self.pf_hint.config(text=f"Mono-repo project: {repos[0]['name']}.", fg=PAL["good"])
        if folder and not self.pf_name_var.get().strip():
            self.pf_name_var.set(Path(folder).name)
        if found["layout"] == PJ.LAYOUT_MULTI:
            names = [r["name"] for r in repos]
            editing = self._pf_editing or {}
            saved = {r["role"]: r["name"] for r in editing.get("repos") or []
                     if editing.get("folder") == folder}
            for picker, role in ((self.pf_be, PJ.ROLE_BE), (self.pf_fe, PJ.ROLE_FE)):
                picker.set_models(names)
                guess = next((r["name"] for r in repos if r["role"] == role), "")
                picker.set_custom(saved.get(role) or guess)
            if not self.pf_map.winfo_manager():
                self.pf_map.pack(anchor="w", pady=(6, 0))
        elif self.pf_map.winfo_manager():
            self.pf_map.pack_forget()
        # Instruction files: what was found, ticked when new (or when the project had
        # it), plus what the project names that was not found (a pattern, a file in a
        # folder too deep to scan) - ticked.
        chosen = self._pf_chosen
        for w in self.pf_files_box.winfo_children():
            w.destroy()
        self._pf_file_vars = {}
        listed = list(found["instruction_files"])
        listed += [f for f in (chosen or []) if f not in listed]
        if not listed:
            self._lab(self.pf_files_box, "None found. Add the files reviews should enforce "
                                         "below.", font=FONT_S, fg="warn").pack(anchor="w")
        for n, rel in enumerate(listed):
            var = tk.BooleanVar(value=chosen is None or rel in chosen)
            row = CheckRow(self.pf_files_box, rel, var)
            row.grid(row=n // 2, column=n % 2, sticky="w", padx=(0, 24), pady=1)
            self._pf_file_vars[rel] = var
        self._repaint(self.project_form_screen)

    def _project_files(self):
        return [rel for rel, var in self._pf_file_vars.items() if var.get()]

    def _add_project_file(self):
        added = PJ.clean_files([x for x in re.split(r"[,\n]+", self.pf_add_var.get())])
        if not added:
            return
        self._pf_chosen = self._project_files() + [a for a in added
                                                   if a not in self._pf_file_vars]
        self.pf_add_var.set("")
        self._show_project_detection(self.pf_folder_var.get().strip(), self._pf_detected
                                     or PJ.detect(""))

    def _pick_project_files(self):
        folder = self.pf_folder_var.get().strip()
        if not Path(folder).is_dir():
            show_warning(self, "Folder", "Pick the project folder first.")
            return
        paths = filedialog.askopenfilenames(
            parent=self, title="Instruction files", initialdir=folder,
            filetypes=[("Markdown and text", "*.md *.mdc *.markdown *.txt"), ("All", "*")])
        rels = []
        base = Path(folder).resolve()
        for p in paths or ():
            try:
                rels.append(Path(p).resolve().relative_to(base).as_posix())
            except ValueError:
                show_warning(self, "Instruction files",
                             f"{p} is not inside the project folder.")
                return
        if rels:
            self.pf_add_var.set(", ".join(rels))
            self._add_project_file()

    def _project_from_form(self):
        """The project the form describes, or (title, problem)."""
        name = " ".join(self.pf_name_var.get().split())
        folder = self.pf_folder_var.get().strip()
        if not name:
            return "Name", "Give the project a name."
        if not Path(folder).is_dir():
            return "Folder", "Pick the folder that holds the repository or repositories."
        found = self._pf_detected or {}
        if found.get("problem") or not found.get("repos"):
            return "Folder", found.get("problem") or "No git clone in that folder."
        if self._pf_detect_job is not None:
            return "Folder", "Still looking at that folder - a moment."
        repos = [dict(r) for r in found["repos"]]
        if found["layout"] == PJ.LAYOUT_MULTI:
            be, fe = self.pf_be.get().strip(), self.pf_fe.get().strip()
            if not be and not fe:
                return "Repositories", "Pick the backend clone, the frontend clone or both."
            if be and be == fe:
                return "Repositories", "Backend and frontend point to the same clone."
            for r in repos:
                r["role"] = (PJ.ROLE_BE if r["name"] == be else
                             PJ.ROLE_FE if r["name"] == fe else PJ.ROLE_REPO)
        roles = [k for k, v in self.pf_roles.items() if v.get()]
        if not roles:
            return "Document reviews", "Keep at least one reviewer role."
        defaults = {
            "model": self.pf_model.get(), "region": self.pf_region_var.get().strip(),
            "custom_instructions": self.pf_instr.get("1.0", "end").strip(),
            "doc_model": self.pf_doc_model.get(),
            "doc_persona": DR.persona_of(roles),
            "doc_scrutiny": DR.normalise_scrutiny(
                {k: p.get() for k, p in self.pf_scrutiny.items()}),
            "doc_requirements": self.pf_req_var.get().strip(),
            "doc_custom_instructions": self.pf_doc_instr.get("1.0", "end").strip(),
        }
        defaults.update({k: v.get() for k, v in self.pf_flags.items()})
        defaults.update({k: v.get() for k, v in self.pf_doc_flags.items()})
        base = dict(self._pf_editing or {})
        base.update(name=name, folder=folder, layout=found["layout"], repos=repos,
                    instruction_files=self._project_files(), defaults=defaults)
        return base

    def _save_project(self):
        project = self._project_from_form()
        if isinstance(project, tuple):
            show_warning(self, *project)
            return
        first = not self._projects
        try:
            saved = PJ.save(project)
        except (OSError, ValueError) as e:
            show_warning(self, "Project not saved", str(e))
            return
        self._reload_projects()
        self.open_project(saved["id"])
        if first and self.manager.jobs:
            # Every job so far now belongs to it (projects.owner_of).
            show_info(self, "Project created",
                      f"{saved['name']} is your first project, so the jobs you already "
                      f"have are listed in it.")

    def _cancel_project_form(self):
        if self._projects:
            self.show_projects()
        else:
            self.show_jobs()

    def _delete_project(self):
        p = self._pf_editing
        if not p:
            return
        others = [x for x in self._projects if x["id"] != p["id"]]
        where = (f"They move to {others[0]['name']}, the first project."
                 if others else "They stay in the jobs list.")
        if not ask_confirm(self, "Delete project",
                           f"Delete the project {p['name']}? Its jobs are not deleted. "
                           f"{where}\n\nThe repositories and their files are not touched.",
                           confirm="Delete project", cancel="Keep it", tone="bad"):
            return
        PJ.delete(p["id"])
        if self.current_project and self.current_project["id"] == p["id"]:
            self.current_project = None
        self._reload_projects()
        self._paint_project_bar()
        self.show_projects() if self._projects else self.show_jobs()

    def _repaint(self, widget):
        """Settle geometry, re-apply content sizes, then redraw - in that order.

        Everything custom in this UI paints from its <Configure> handler and
        returns early until it has a real size. Showing a screen relies on Tk
        delivering those events to each descendant; X11 does on map, macOS
        defers them when the size has not changed since the widget was
        unmapped. Content sizes must be applied before drawing, or a card
        paints its outline at full width around a sliver of content.
        """
        try:
            self.update_idletasks()
        except Exception:  # noqa: BLE001
            return
        nodes, stack = [], [widget]
        while stack:
            w = stack.pop()
            nodes.append(w)
            try:
                stack.extend(w.winfo_children())
            except Exception:  # noqa: BLE001
                pass
        for w in nodes:                       # pass 1 - geometry
            fn = getattr(w, "resize_content", None)
            if callable(fn):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass
        try:
            self.update_idletasks()           # let pass 1 take effect
        except Exception:  # noqa: BLE001
            pass
        for w in nodes:                       # pass 2 - paint
            fn = getattr(w, "_draw", None)
            if callable(fn):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass

    def _route_wheel(self, event):
        """Scroll the list under the pointer (a ScrollFrame), from whichever of its
        widgets the wheel event landed on. Text widgets and lists scroll themselves (their
        own class binding has already run), and a popup with its own binding is left to
        it - so nothing scrolls twice."""
        w = event.widget
        if isinstance(w, str):
            try:
                w = self.nametowidget(w)
            except (KeyError, tk.TclError):
                return
        while w is not None:
            target = getattr(w, "_wheel_target", None)
            if target is not None:
                try:
                    target(event)
                except tk.TclError:
                    pass
                return
            if isinstance(w, (tk.Text, tk.Listbox, tk.Toplevel, tk.Tk)):
                return
            w = getattr(w, "master", None)

    def show_jobs(self):
        # Popups are position-anchored Toplevels; left open they would float
        # over a screen that no longer exists.
        self._close_pickers()
        self.selected_job_id = None
        self._new_return = None
        self._show_screen(self.jobs_screen)
        self._refresh_jobs_list()
        self._settle_jobs_list()          # macOS: repaint the rows it may have left blank
        self._refresh_pill()

    def show_cli(self):
        self._close_pickers()
        self.selected_job_id = None
        self._new_return = None
        self._show_screen(self.cli_screen)
        self._poll_cli(force=True)
        self._refresh_pill()

    def show_new(self, spec=None):
        project = self.current_project
        if spec is None and project is not None:
            # A new job in a project starts from the project's set-up, not the last job.
            self._populate_from_project(project)
            self.doc_form.reset()
            self.doc_form.apply_project(project)
            self._paint_new_project()
            self._show_new_tab("docs" if self.jobs_kind == "docs" else "pr", repaint=False)
            self._show_screen(self.new_screen)
            return
        self._paint_new_project()
        spec = spec or self.last_spec
        if spec is not None:
            if getattr(spec, "kind", "pr") == "docs":
                # A document review request always starts from an empty form: nothing
                # of an earlier request - its owner above all - is carried into a new one.
                self.doc_form.reset()
                self._show_new_tab("docs", repaint=False)
            else:
                self._populate_form(spec)
                self._show_new_tab("pr", repaint=False)
        self._show_screen(self.new_screen)

    def _new_from_detail(self):
        """New job from a job's own page: seeded from that job, and Cancel
        brings the user back to it rather than to the list."""
        job = self.manager.jobs.get(self.selected_job_id)
        self._new_return = job.id if job is not None else None
        self.show_new(job.spec if job is not None else None)

    def _new_from_cli_detail(self):
        """New job from a command-line job's page. The form is seeded from
        the previous desktop job (as "+ New job" on the list is) and Cancel
        returns here."""
        self._new_return = ("cli", self.cli_detail_id) if self.cli_detail_id else None
        self.show_new()

    def _cancel_new(self):
        back, self._new_return = self._new_return, None
        if isinstance(back, tuple):
            return self.show_cli_detail(back[1])
        if back is not None and back in self.manager.jobs:
            return self.show_detail(back)
        self.show_jobs()

    def show_detail(self, job_id):
        job = self.manager.jobs.get(job_id)
        if job is None:
            return self.show_jobs()
        self._close_pickers()
        self.selected_job_id = job_id
        self._new_return = None
        # Back on the list, this job's own tab is the one showing.
        self.jobs_kind = self._kind_of_job(job)
        self._show_screen(self.detail_screen)
        self._render_job(job)
        self.detail_model_picker.set_custom(self._job_model(job))
        self._show_role_card(job)
        self._refresh_model_hint(job)
        self._refresh_sections()
        self._refresh_pill()

    @staticmethod
    def _job_model(job):
        return job.spec.model or ""

    def _refresh_model_hint(self, job):
        if job.is_terminal:
            text = "Change it to use another model when you press Retry."
        else:
            text = "Used by this run. Change it before the next Retry."
        self.detail_model_hint.config(text=text)
        if getattr(job.spec, "kind", "pr") == "docs":
            self.detail_role_hint.config(
                text="Pick the roles to rerun the review as when you press Retry."
                if job.is_terminal else "Used by this run. Change it before the next Retry.")

    def _toggle_detail_persona(self, key):
        """Turn one role on or off for the next Retry; the last one left on stays on."""
        picked = set(DR.lenses_of(self.detail_persona)) ^ {key}
        if picked:
            self._set_detail_persona(DR.persona_of(picked))

    def _set_detail_persona(self, persona):
        """The reviewer roles the next Retry of this document review uses."""
        self.detail_persona = persona
        lenses = DR.lenses_of(persona)
        for k, btn in self.detail_role_btns.items():
            btn.set_selected(k in lenses)
        self._refresh_sections()

    # Each role's state on the job page: glyph, its colour, and the words after the role.
    _ROLE_LOOK = {DR.ROLE_WAITING: ("○", "muted", "waiting"),
                  DR.ROLE_REVIEWING: ("◐", "accent", "reviewing…"),
                  DR.ROLE_WRITING: ("◑", "accent", "writing comments…"),
                  DR.ROLE_FAILED: ("✕", "bad", "not reviewed")}
    # Empty, half, full: a done role is a full dot in its decision's colour.
    _DECISION_LOOK = {"approve": ("●", "good"), "manual-approval": ("●", "warn"),
                      "request-changes": ("●", "bad")}

    def _paint_roles(self, job):
        """The progress line of a review by several roles: one item per role, in the
        order they are written. Hidden for a single role - the stage bar says it all."""
        stages = {k[len(DR.ROLE_STAGE_PREFIX):]: v for k, v in (job.stages or {}).items()
                  if str(k).startswith(DR.ROLE_STAGE_PREFIX)}
        shown = getattr(job.spec, "kind", "pr") == "docs" and len(stages) > 1
        if not shown:
            self.detail_roles_caption.grid_remove()
            self.detail_roles_line.grid_remove()
            return
        for key, (item, mark, words) in self.detail_role_items.items():
            state = stages.get(key)
            if state is None:
                item.pack_forget()
                continue
            if state.startswith(DR.ROLE_DONE):
                decision = state[len(DR.ROLE_DONE):]
                glyph, colour = self._DECISION_LOOK.get(decision, ("●", "bad"))
                after = DR.decision_words(decision).lower()
                fg = "text"
            else:
                glyph, colour, after = self._ROLE_LOOK.get(state, ("○", "muted", state))
                fg = "text" if state in (DR.ROLE_REVIEWING, DR.ROLE_WRITING) else "muted"
            mark.config(text=glyph, fg=PAL[colour])
            words.config(text=f"{DR.PERSONAS[key]['label']} · {after}", fg=PAL[fg])
            if not item.winfo_manager():
                item.pack(side="left", padx=(0, 18))
        # Keep the order fixed whatever arrived first.
        for key in DR.COMPREHENSIVE_ORDER:
            item = self.detail_role_items[key][0]
            if item.winfo_manager():
                item.pack_forget()
                item.pack(side="left", padx=(0, 18))
        self.detail_roles_caption.grid(row=1, column=0, sticky="w", padx=(0, 10), pady=(6, 1))
        self.detail_roles_line.grid(row=1, column=1, sticky="w", pady=(6, 1))

    def _show_role_card(self, job):
        """The reviewer-role row belongs to a document review only; it starts on the
        role this job last ran as."""
        if getattr(job.spec, "kind", "pr") == "docs":
            try:
                persona = DR.normalise_persona(job.spec.persona)
            except ValueError:
                persona = DR.DEFAULT_PERSONA
            self._set_detail_persona(persona)
            self._paint_roles(job)
            if not self.detail_role_card.winfo_manager():
                self.detail_role_card.pack(fill="x", pady=(0, 6), after=self._model_card)
                self._repaint(self.detail_role_card)
        elif self.detail_role_card.winfo_manager():
            self.detail_role_card.pack_forget()

    def _close_pickers(self):
        pickers = [getattr(self, "detail_model_picker", None), getattr(self, "be_picker", None), getattr(self, "fe_picker", None),
                   getattr(self, "model_picker", None)]
        form = getattr(self, "doc_form", None)
        if form is not None:
            pickers += form.pickers()
        pickers += list(getattr(self, "default_model_pickers", {}).values())
        pickers += [getattr(self, n, None) for n in ("pf_model", "pf_doc_model", "pf_be",
                                                     "pf_fe")]
        pickers += list(getattr(self, "pf_scrutiny", {}).values())
        panel = getattr(self, "notifications_panel", None)
        if panel is not None:
            panel.close_pickers()
        for picker in pickers:
            if picker is not None:
                picker.close()

    # ---------------- jobs list ----------------
    def _refresh_jobs_list(self):
        """Running jobs (queued ones included) first, finished ones in a
        section below, newest first - so live work is never buried under
        history."""
        inner = self.jobs_list.inner
        created = False
        for job_id, row in list(self.rows.items()):
            if job_id not in self.manager.jobs:
                row.destroy()
                del self.rows[job_id]
        running, finished = [], []
        query = self._search_query(self.jobs_search)
        if query and query != self._disk_searched:
            # An older job, no longer in the list, is still on disk: a search for its
            # job ID brings it back (once per query, not on every repaint).
            self._disk_searched = query
            if not any(j.matches(query) for j in self.manager.jobs.values()):
                try:
                    self.manager.load_matching(query)
                except Exception:  # noqa: BLE001
                    pass
        requested = [r for r in self.mailbox.store.records()
                     if JID.matches(query, [r["job_id"]], _requested_label(r))]
        counts = {"pr": 0, "docs": 0, "requested": len(requested)}
        elsewhere = None          # a project of another job the search matches
        for job in self.manager.jobs.values():
            row = self.rows.get(job.id)
            if row is None:
                row = JobRow(inner, job, on_open=self.show_detail,
                             on_stop=self._stop_job, on_remove=self._remove_job,
                             on_retry=self._retry_job)
                self.rows[job.id] = row
                created = True
            row.refresh()
            if job.matches(query) and not self._in_current_project(job):
                if query and elsewhere is None:
                    elsewhere = self._project_of_job(job)
            elif job.matches(query):
                kind = self._kind_of_job(job)
                counts[kind] += 1
                if kind == self.jobs_kind:
                    (running if job.is_active else finished).append(row)
        self._paint_kind_tabs(self.jobs_tabs, self.jobs_kind, counts)
        unseen = sum(1 for r in requested
                     if r.get("status") == JM.RECEIVED and not r.get("seen"))
        if unseen:
            self.jobs_tabs["requested"].set_text(
                f"Requested jobs · {len(requested)}  ●")
        waiting, answered, made = self._requested_rows(requested)
        created = created or made
        finished.reverse()
        self.jobs_hdr_running.config(text=f"RUNNING  ·  {len(running)}")
        self.jobs_hdr_done.config(text=f"COMPLETED  ·  {len(finished)}")
        hdr_first, hdr_second = self.jobs_hdr_running, self.jobs_hdr_done
        if self.jobs_kind == "requested":
            running, finished = waiting, answered
            hdr_first, hdr_second = self.req_hdr_waiting, self.req_hdr_done
            hdr_first.config(text=f"WAITING  ·  {len(running)}")
            hdr_second.config(text=f"ANSWERED  ·  {len(finished)}")
        desired = []
        if running:
            desired += [hdr_first] + running
        if finished:
            desired += [hdr_second] + finished
        # Re-pack only when the order actually changed: this runs on every
        # job event, and needlessly re-packing every row would flicker.
        current = [w for w in inner.pack_slaves()
                   if w not in (self.jobs_empty, self.request_btn)]
        reordered = current != desired
        if reordered:
            for w in current:
                w.pack_forget()
            for w in desired:
                if w in (self.jobs_hdr_running, self.jobs_hdr_done,
                         self.req_hdr_waiting, self.req_hdr_done):
                    w.pack(fill="x", pady=(0, 4) if w is desired[0] else (10, 4))
                else:
                    w.pack(fill="x", pady=(0, 6))
        offer = False
        if running or finished:
            if self.jobs_empty.winfo_manager():
                self.jobs_empty.pack_forget()
        elif self.jobs_kind == "requested":
            self._jobs_empty_action = None
            self.jobs_empty.config(text=self._requested_empty_text(query), cursor="",
                                   fg=PAL["muted"])
            if not self.jobs_empty.winfo_manager():
                self.jobs_empty.pack(pady=40)
        else:
            self._jobs_empty_action = None
            other = "docs" if self.jobs_kind == "pr" else "pr"
            _tab, one, many = self._KIND_NAMES[self.jobs_kind]
            _o_tab, o_one, o_many = self._KIND_NAMES[other]
            if query:
                text = f"No {one} has a job ID matching “{query}”."
            elif counts[other]:
                text = f"No {many} yet."
            else:
                text = self._JOBS_EMPTY
            if counts[other]:
                self._jobs_empty_action = "kind"
                n = counts[other]
                noun = o_one if n == 1 else o_many
                verb = (" matches" if n == 1 else " match") if query else ""
                text += f"\n\n{n} {noun}{verb} - click to see {'it' if n == 1 else 'them'}."
            elif query and elsewhere is not None:
                self._jobs_empty_action = ("project", elsewhere["id"])
                text += (f"\n\nA job in the project {elsewhere['name']} does - click to "
                         f"see it there.")
            elif query and any(CJ.matches(r, query) for r in self.cli_records):
                self._jobs_empty_action = "cli"
                text += "\n\nA command-line job does - click to see it in CLI jobs."
            elif query and counts["requested"]:
                self._jobs_empty_action = "requested"
                text += "\n\nIt is in Requested jobs - click to see it."
            elif query and self.mailbox.ready:
                if JID.valid(query):
                    offer = True
                    text += "\n\nAnother PRISM on your team may have it."
                elif re.fullmatch(r"[0-9a-f]{4,9}", query):
                    text += ("\n\nType the full 10-character job ID to request it from "
                             "your team.")
            clickable = self._jobs_empty_action is not None
            self.jobs_empty.config(text=text, cursor="hand2" if clickable else "",
                                   fg=PAL["accent_text"] if clickable else PAL["muted"])
            if not self.jobs_empty.winfo_manager():
                self.jobs_empty.pack(pady=40)
        if offer and not self.request_btn.winfo_manager():
            self.request_btn.pack(after=self.jobs_empty)
            self._repaint(self.jobs_list.inner)
        elif not offer and self.request_btn.winfo_manager():
            self.request_btn.pack_forget()
        if created and self.screen is self.jobs_screen:
            # Newly built rows have never had a <Configure>; draw them now
            # rather than wait for one.
            self._repaint(self.jobs_list.inner)
        # Only when the list itself changed shape: a status or token count changing on
        # a row needs none of it, and this runs on every job event.
        if self.screen is self.jobs_screen and (created or reordered):
            self._settle_jobs_list()

    def _settle_jobs_list(self):
        """Make sure every row on the jobs list has actually painted its content.

        On macOS rows sometimes show only their outline until the window is
        resized or scrolled. Re-map each row once things have settled (twice,
        because the first pass can itself land before Tk has finished laying
        out), debounced so a burst of job events costs one pass.

        macOS only. X11 and Windows deliver <Configure> on map, so they never had the
        problem - and there hiding and showing every row, twice per job event, is what
        made the jobs list flash and the wheel stall on Linux.
        """
        if not IS_MAC:
            return
        pending = getattr(self, "_settle_jobs", None)
        if pending is not None:
            try:
                self.after_cancel(pending)
            except Exception:  # noqa: BLE001
                pass

        def _go():
            if self.screen is not self.jobs_screen:
                return
            self.jobs_list.resize_content()
            for row in list(self.rows.values()):
                try:
                    row.remap()
                except Exception:  # noqa: BLE001
                    pass
            try:
                self.jobs_list.canvas.yview_scroll(0, "units")
            except Exception:  # noqa: BLE001
                pass

        self._settle_jobs = self.after(60, _go)
        self.after(350, _go)

    def _desktop_counts(self):
        """(running, queued, needing input) over this window's own jobs."""
        jobs = self.manager.jobs.values()
        return (sum(1 for j in jobs if j.status in (J.RUNNING, J.STOPPING)),
                sum(1 for j in jobs if j.status == J.QUEUED),
                sum(1 for j in jobs if j.status == J.NEEDS_INPUT))

    def _cli_counts(self):
        """(running, needing input) over live command-line jobs."""
        running = asking = 0
        for record in self.cli_records:
            status = CJ.status_of(record)
            if status == J.NEEDS_INPUT:
                asking += 1
            elif status in J.ACTIVE_STATES:
                running += 1
        return running, asking

    def _refresh_pill(self):
        """Header tally - app-level, since no single job owns the header.

        Counts desktop and command-line jobs together: both are PRISM at work
        on this machine's behalf. The split is in the hover text.
        """
        d_run, d_queued, d_ask = self._desktop_counts()
        c_run, c_ask = self._cli_counts()
        asking, running = d_ask + c_ask, d_run + c_run
        if asking:
            self.pill.set(f"{asking} need input", "warn", spin=bool(running))
        elif running or d_queued:
            txt = f"{running} running" + (f" · {d_queued} queued" if d_queued else "")
            self.pill.set(txt, "accent", spin=bool(running))
        else:
            self.pill.set("Idle", "muted")
        live = c_run + c_ask
        self.cli_btn.set_text(f"CLI jobs · {live}" if live else "CLI jobs")

    @staticmethod
    def _tally_line(label, running, queued=0, asking=0):
        bits = []
        if running:
            bits.append(f"{running} running")
        if queued:
            bits.append(f"{queued} queued")
        if asking:
            bits.append(f"{asking} need input")
        return f"{label}  {' · '.join(bits) if bits else 'idle'}"

    def _tally_tooltip(self):
        d_run, d_queued, d_ask = self._desktop_counts()
        c_run, c_ask = self._cli_counts()
        return "\n".join([self._tally_line("Desktop", d_run, d_queued, d_ask),
                          self._tally_line("CLI      ", c_run, 0, c_ask)])

    # ---------------- command-line jobs ----------------
    def _poll_cli(self, force=False):
        """Re-read the CLI job registry (at most every couple of seconds).

        The jobs live in other processes, so the registry on disk is the only
        place to see them. A failed read keeps the last good picture rather
        than blanking the list.
        """
        now = time.time()
        if not force and now - self._cli_poll_at < 2.0:
            return
        self._cli_poll_at = now
        try:
            records = CJ.list_jobs()
        except Exception:  # noqa: BLE001
            return

        def signature(rs):
            return [(r.get("id"), CJ.status_of(r, now), r.get("stage"), r.get("verdict"),
                     r.get("merged"), r.get("error")) for r in rs]
        changed = signature(records) != signature(self.cli_records)
        self._announce_new_cli_jobs(records, now)
        self.cli_records = records
        for job_id in list(self.cli_pending):
            record = next((r for r in records if r.get("id") == job_id), None)
            started = self.cli_pending[job_id]
            if (record is not None and CJ.is_active(record, now)
                    and (record.get("started") or 0) >= started - 1) or now - started > 20:
                del self.cli_pending[job_id]
                changed = True
        if changed:
            self._refresh_pill()
        if changed or self.screen is self.cli_screen:
            if self.screen is self.cli_screen:
                self._refresh_cli_list()
        if self.screen is self.cli_detail_screen:
            self._render_cli_detail_header()

    def _announce_new_cli_jobs(self, records, now):
        """A command-line job that has just started (`prism review`, `prism docs`, run in
        a terminal or by a script) gets the "picked up" notification. The jobs already in
        the registry when PRISM opens are not announced, nor one PRISM itself started
        (a Retry from this window)."""
        ids = {r.get("id") for r in records if r.get("id")}
        if self._cli_seen is None:
            self._cli_seen = ids
            return
        new = [r for r in records if r.get("id") and r.get("id") not in self._cli_seen
               and r.get("id") not in self.cli_pending and CJ.is_active(r, now)]
        # Only ids still in the registry are remembered, so the set never grows past it.
        self._cli_seen = ids
        if new:
            DN.alert(DN.EVENT_PICKED_UP,
                     *DN.picked_up_message("cli", [CJ.label(r) for r in new]))

    def _refresh_cli_list(self):
        inner = self.cli_list.inner
        by_id = {r.get("id"): r for r in self.cli_records}
        for job_id, row in list(self.cli_rows.items()):
            if job_id not in by_id:
                row.destroy()
                del self.cli_rows[job_id]
        running, finished, created = [], [], False
        query = self._search_query(self.cli_search)
        counts = {"pr": 0, "docs": 0}
        for record in self.cli_records:           # newest first
            job_id = record.get("id")
            row = self.cli_rows.get(job_id)
            if row is None:
                row = CliJobRow(inner, on_stop=self._stop_cli_job,
                                on_retry=self._retry_cli_job,
                                on_remove=self._remove_cli_job,
                                on_open=self.show_cli_detail)
                self.cli_rows[job_id] = row
                created = True
            starting = job_id in self.cli_pending
            row.refresh(record, starting=starting)
            if CJ.matches(record, query):
                kind = self._kind_of_record(record)
                counts[kind] += 1
                if kind == self.cli_kind:
                    (running if CJ.is_active(record) or starting else finished).append(row)
        self._paint_kind_tabs(self.cli_tabs, self.cli_kind, counts)
        self.cli_hdr_running.config(text=f"RUNNING  ·  {len(running)}")
        self.cli_hdr_done.config(text=f"COMPLETED  ·  {len(finished)}")
        desired = []
        if running:
            desired += [self.cli_hdr_running] + running
        if finished:
            desired += [self.cli_hdr_done] + finished
        current = [w for w in inner.pack_slaves() if w is not self.cli_empty]
        if current != desired:
            for w in current:
                w.pack_forget()
            for w in desired:
                if w in (self.cli_hdr_running, self.cli_hdr_done):
                    w.pack(fill="x", pady=(0, 4) if w is desired[0] else (10, 4))
                else:
                    w.pack(fill="x", pady=(0, 6))
        if running or finished:
            if self.cli_empty.winfo_manager():
                self.cli_empty.pack_forget()
        else:
            other = "docs" if self.cli_kind == "pr" else "pr"
            _tab, one, many = self._KIND_NAMES[self.cli_kind]
            if query:
                text = f"No command-line {one} has a job ID matching “{query}”."
            elif counts[other]:
                text = f"No command-line {many}."
            else:
                text = self._CLI_EMPTY
            if counts[other]:
                text += (f"\n\nSee {self._KIND_NAMES[other][0]} "
                         f"({counts[other]}) above.")
            self.cli_empty.config(text=text)
            if not self.cli_empty.winfo_manager():
                self.cli_empty.pack(pady=40)
        if created:
            self._repaint(self.cli_list.inner)

    def _link(self, parent, text, command, bg):
        """A small muted text link, like the log's Clear."""
        lab = tk.Label(parent, text=text, font=FONT_XS, bg=bg, fg=PAL["muted"],
                       cursor="hand2", padx=6)
        lab.bind("<Button-1>", lambda _e: command())
        lab.bind("<Enter>", lambda e: e.widget.config(fg=PAL["accent"]))
        lab.bind("<Leave>", lambda e: e.widget.config(fg=PAL["muted"]))
        return lab

    def _save_log_bundle(self, kind):
        """Save the open job's log, settings and a setup check as one .zip.

        The file is for sending to whoever is debugging a failed run, so it is a
        plain .zip (opens anywhere) and credentials are removed before writing.
        The setup checks reach the network, so they run off the UI thread.
        """
        if kind == "cli":
            job_id = self.cli_detail_id
            record = CJ.load(job_id) if job_id else None
            log = CJ.read_log(job_id) if job_id else ""
        else:
            job = self.manager.jobs.get(self.selected_job_id)
            job_id = job.id if job else None
            record = DG.record_from_job(job) if job else None
            log = "\n".join(text for text, _tag in job.log) if job else ""
        if not job_id or record is None:
            return show_warning(self, "No job open", "Open a job first, then save its log.")
        if not log.strip():
            return show_warning(self, "Nothing to save", "This job has no log yet.")
        dest = filedialog.asksaveasfilename(
            parent=self, title="Save the job's log", defaultextension=".zip",
            initialfile=DG.default_name(job_id), filetypes=[("Zip archive", "*.zip")])
        if not dest:
            return
        spec = record.get("spec") or {}
        result = {}

        def work():
            try:
                checks = DG.run_checks(region=spec.get("region"), repo=spec.get("local_repo"),
                                       model=spec.get("model"))
                result["path"] = DG.export_bundle(dest, job_id, log, record=record, checks=checks)
            except Exception as exc:  # noqa: BLE001
                result["error"] = f"{type(exc).__name__}: {exc}"

        threading.Thread(target=work, daemon=True).start()
        self._await_log_bundle(result)

    def _await_log_bundle(self, result):
        if not result:
            self.after(200, lambda: self._await_log_bundle(result))
            return
        if "error" in result:
            return show_warning(self, "Could not save the log", result["error"])
        show_warning(self, "Log saved",
                     f"{result['path']}\n\nSend that file for debugging. Passwords, tokens and "
                     f"webhook URLs were removed, but the log can still contain pull-request "
                     f"titles, branch names and code - look through it first if that matters.")

    def _stop_cli_job(self, job_id):
        if not CJ.request_stop(job_id):
            show_warning(self, "Not running", "That job is no longer running.")
        self._poll_cli(force=True)

    def _retry_cli_job(self, job_id):
        """Run a finished CLI job again with its saved settings.

        The new run is a separate process (this window does not own it), so it
        is launched the way `prism retry` would be and then simply shows up in
        the list once it registers itself.
        """
        record = CJ.load(job_id)
        if record is None:
            return self._poll_cli(force=True)
        spec = record.get("spec") or {}
        if spec.get("kind") == "docs":
            return self._retry_cli_docs_job(job_id, record)
        dup = CJ.find_active(spec.get("repo_name"), spec.get("pr_id"),
                             spec.get("host") or "codecommit", spec.get("host_url") or "")
        if dup is not None and dup.get("id") != job_id:
            show_warning(self, "Already running",
                         f"{CJ.label(record)} is already being reviewed (job {dup['id']}).")
            return
        if self.manager.duplicate_of(J.JobSpec(
                project_dir="", repo_name=spec.get("repo_name") or "",
                pr_id=str(spec.get("pr_id") or ""), host=spec.get("host") or "codecommit",
                host_url=spec.get("host_url") or "")) is not None:
            show_warning(self, "Already running",
                         f"{CJ.label(record)} is already being reviewed in this window.")
            return
        try:
            CJ.spawn_detached(["retry", job_id, "--quiet"])
        except OSError as e:
            show_warning(self, "Could not start", f"Could not start the CLI: {e}")
            return
        self.cli_pending[job_id] = time.time()
        self._poll_cli(force=True)

    def _retry_cli_docs_job(self, job_id, record):
        """Retry of a CLI document review - the same guards and launch as a PR."""
        try:
            spec = CJ.spec_from_dict(record.get("spec"))
        except ValueError as e:
            show_warning(self, "Cannot retry", str(e))
            return
        dup = CJ.find_duplicate(spec)
        if (dup is not None and dup.get("id") != job_id) or \
                self.manager.duplicate_of(spec) is not None:
            show_warning(self, "Already running",
                         f"{CJ.label(record)} is already being reviewed.")
            return
        try:
            CJ.spawn_detached(["retry", job_id, "--quiet"])
        except OSError as e:
            show_warning(self, "Could not start", f"Could not start the CLI: {e}")
            return
        self.cli_pending[job_id] = time.time()
        self._poll_cli(force=True)

    def _remove_cli_job(self, job_id):
        CJ.remove(job_id)
        self._poll_cli(force=True)

    # ---------------- creating a job ----------------
    def _form_problem(self):
        """What is still wrong with the new-job form, or None when it is ready.

        Returns (title, message). One check behind both the Start button, which
        shows the message, and the Ctrl+Enter shortcut, which must stay quiet
        and simply not start anything while a mandatory field is missing.
        """
        pr = _entry_value(self.pr_entry).strip().lstrip("#!")
        proj = self.proj_var.get().strip()
        if not pr.isdigit():
            return "PR id", ("Enter a numeric pull request id (CodeCommit) or merge request "
                             "number (GitLab).")
        if not Path(proj).is_dir():
            return "Project folder", "Pick a valid root folder first."
        clone = self._form_clone()
        info = PC.detect_host(clone) if clone else GL.classify_remote("")
        if info["host"] == GL.HOST_UNSUPPORTED:
            return "Host", ("This clone's origin remote is neither AWS CodeCommit nor GitLab. "
                            "PRISM reviews CodeCommit pull requests and GitLab merge requests "
                            "only.")
        if info["host"] == GL.HOST_GITLAB:
            if not self.gl_project_var.get().strip():
                return "GitLab project", "Enter the GitLab project path (group/project)."
            if not GL.get_token(info["base_url"]):
                return "GitLab token", ("No GitLab token. Save one under Settings (it needs the api "
                                        "scope), or set GITLAB_TOKEN before starting PRISM.")
        elif not (info.get("region") or self.region_var.get().strip()):
            return "Region", "Enter the AWS region."
        if self.mode == "multi":
            mapping = self._mapping()
            target = self.target_var.get() or "BE"
            picked = mapping.get(target)
            if not picked:
                return ("Mapping",
                        f"Select the {'Backend' if target == 'BE' else 'Frontend'} clone "
                        f"in Repository mapping first.")
            other = mapping.get("FE" if target == "BE" else "BE")
            if other and other[1] == picked[1]:
                return "Mapping", "Backend and Frontend point to the same clone."
        elif info["host"] != GL.HOST_GITLAB and not self.repo_var.get().strip():
            return "Repository", "Enter the CodeCommit repository name."
        return None

    def _build_spec(self):
        """Validate the form and snapshot it, or return None after warning."""
        problem = self._form_problem()
        if problem is not None:
            show_warning(self, *problem)
            return None
        pr = _entry_value(self.pr_entry).strip().lstrip("#!")
        proj = self.proj_var.get().strip()
        CFG.set_last_folder(proj)
        if self.mode == "multi":
            picked = self._mapping()[self.target_var.get() or "BE"]
            repo, local_repo = Path(picked[1]).name, picked[1]
        else:
            repo = self.repo_var.get().strip()
            local_repo = self.single_path
        # The host is read from the clone itself, now - never from what the form
        # showed earlier - so a job can only ever be on the host its remote is.
        info = PC.detect_host(local_repo) if local_repo else GL.classify_remote("")
        host, host_url = info["host"], ""
        if host == GL.HOST_GITLAB:
            host_url, repo = info["base_url"], self.gl_project_var.get().strip()
        return J.JobSpec(
            host=host, host_url=host_url,
            project_dir=proj, repo_name=repo, pr_id=pr, local_repo=local_repo,
            # The clone's remote names the region when it can; the field otherwise.
            region=(info.get("region") if host == GL.HOST_CODECOMMIT else "")
            or self.region_var.get().strip() or REGION_DEFAULT,
            model=self.model_picker.get() or None,
            do_review=self.rev_var.get(),
            # There is nothing to describe without a review having run, no
            # matter what the checkbox happens to show - the UI already
            # forces and greys it out, this just holds regardless.
            do_update_desc=self.rev_var.get() and self.upd_var.get(),
            do_merge=self.mrg_var.get(),
            do_sync=self.syn_var.get(), dry_run=self.dry_var.get(),
            # Read fresh at job-creation time rather than cached at app
            # startup, so saving a webhook in Settings takes effect on the very
            # next job without needing a restart - and still gets frozen
            # into this one job's own spec once created, same as everything
            # else here.
            webhook_url=CFG.get_webhook_url() or None,
            reviewer=CFG.effective_username(),
            project_id=(self.current_project or {}).get("id", ""),
            custom_instructions=self.instr_text.get("1.0", "end").strip())

    def _populate_from_project(self, project):
        """Start the pull-request form from a project: its folder, its backend and
        frontend clones, and its defaults (projects.py). Each stays editable."""
        d = project["defaults"]
        self._project_roles = (project["folder"], {r["role"]: r["name"]
                                                   for r in project["repos"]})
        if self.proj_var.get().strip() != project["folder"]:
            self.proj_var.set(project["folder"])
        self.region_var.set(d.get("region") or REGION_DEFAULT)
        self.model_picker.set_custom(d.get("model") or gui_default_model())
        self.rev_var.set(d.get("do_review", True))
        upd = d.get("do_update_desc", True)
        self.upd_var.set(upd and self.rev_var.get())
        self._upd_before_review_off = upd
        self.upd_row.set_enabled(self.rev_var.get())
        self.syn_var.set(d.get("do_sync", True))
        self.mrg_var.set(d.get("do_merge", True))
        self.dry_var.set(d.get("dry_run", False))
        self.instr_text.delete("1.0", "end")
        self.instr_text.insert("1.0", d.get("custom_instructions") or "")
        self._refresh_detection()
        self.pr_entry.delete(0, "end")
        _restore_placeholder(self.pr_entry)

    def _populate_form(self, spec):
        """Seed the form from a previous job - usually only the PR id changes."""
        self.proj_var.set(spec.project_dir)
        self.region_var.set(spec.region)
        self.rev_var.set(spec.do_review)
        self.upd_var.set(spec.do_update_desc)
        # Not _sync_review_dependency(): its restore-the-previous-value
        # behaviour is for interactive toggling, and here would clobber the
        # value just set above with a stale cached one. Just match the spec.
        self._upd_before_review_off = spec.do_update_desc
        self.upd_row.set_enabled(spec.do_review)
        self.mrg_var.set(spec.do_merge)
        self.syn_var.set(spec.do_sync)
        self.dry_var.set(spec.dry_run)
        self.instr_text.delete("1.0", "end")
        self.instr_text.insert("1.0", spec.custom_instructions or "")
        self._refresh_detection()
        if getattr(spec, "host", "") == GL.HOST_GITLAB:
            self.gl_project_var.set(spec.repo_name)
        elif self.mode != "multi":
            self.repo_var.set(spec.repo_name)
        self.pr_entry.delete(0, "end")
        _restore_placeholder(self.pr_entry)

    def _start_hotkey(self, _event=None):
        """Ctrl+Enter: start prisming, but only from a complete new-job form.

        Silent when anything mandatory is missing (a beep, no dialog) and when
        a dialog is open or another screen is showing, so a stray keypress can
        never start - or warn about - a job nobody is looking at the form for.
        """
        if self.screen is not self.new_screen or self.grab_current() is not None:
            return None
        problem = (self.doc_form.problem() if self.new_tab == "docs"
                   else self._form_problem())
        if problem is not None:
            self.bell()
            return "break"
        self._start()
        return "break"

    def _start_docs(self):
        """Start a documentation review from its tab."""
        problem = self.doc_form.problem()
        if problem is not None:
            show_warning(self, *problem)
            return
        spec = self.doc_form.build_spec()
        elsewhere = CJ.find_duplicate(spec)
        if elsewhere is not None:
            show_warning(self, "Already running",
                         f"{spec.label} is already being reviewed from the command line "
                         f"(job {elsewhere['id']}).")
            return
        try:
            job = self.manager.create(spec)
        except J.DuplicateJob as e:
            show_warning(self, "Already running", str(e))
            return
        self.last_spec = spec
        # Started: the form is cleared, so the next request is typed afresh.
        self.doc_form.reset()
        self.manager.pump()
        self._refresh_jobs_list()
        self._refresh_pill()
        self.show_detail(job.id)

    def _start(self):
        if self.new_tab == "docs":
            return self._start_docs()
        spec = self._build_spec()
        if spec is None:
            return
        sharer = self.manager.shares_clone_with(spec)
        if sharer is not None and not ask_confirm(
                self, "Same clone",
                f"{sharer.spec.label} is already using this clone.\n\n"
                f"Both jobs can run - git operations on a shared checkout are "
                f"serialised - but one may wait for the other.",
                confirm="Start anyway", cancel="Cancel"):
            return
        elsewhere = CJ.find_duplicate(spec)
        if elsewhere is not None:
            show_warning(self, "Already running",
                         f"{spec.label} is already being reviewed from the command "
                         f"line (job {elsewhere['id']}).")
            return
        try:
            job = self.manager.create(spec)
        except J.DuplicateJob as e:
            show_warning(self, "Already running", str(e))
            return
        self.last_spec = spec
        self.manager.pump()
        self._refresh_jobs_list()
        self._refresh_pill()      # the job just went RUNNING; start the spinner
        self.show_detail(job.id)

    # ---------------- per-job control ----------------
    def _stop_job(self, job_id):
        job = self.manager.stop(job_id)
        if job is None:
            return
        if job.status == J.STOPPED:      # was queued, never started
            job.append_log("■ Removed from the queue before it started.", "warn")
        else:
            job.append_log("\n■ Stopping - terminating the current step…", "warn")
        if job_id == self.selected_job_id:
            self._render_job(job)
        self._refresh_jobs_list()
        self._refresh_pill()

    def _stop(self):
        if self.selected_job_id is not None:
            self._stop_job(self.selected_job_id)

    def _retry_job(self, job_id):
        """Resubmit a finished job's exact spec as a new one - same repo, PR
        id and flags, no form to refill. The new job's own review picks up
        automatically where PRISM's last one left off (see JobManager.retry)."""
        job = self.manager.jobs.get(job_id)
        if job is None or not job.is_terminal:
            return
        model, persona = self._job_model(job), None
        if job_id == self.selected_job_id and self.screen is self.detail_screen:
            model = self.detail_model_picker.get()      # "" = the default model
            if getattr(job.spec, "kind", "pr") == "docs":
                persona = self.detail_persona           # the role picked on this page
        # How to run it again: the model, the steps and the roles, asked in a pop-up.
        chosen = self._ask_retry(job, model, persona)
        if chosen is None:
            return
        try:
            new_job = self.manager.retry(job_id, model=chosen["model"],
                                         persona=chosen["persona"],
                                         options=chosen["options"],
                                         instructions=chosen.get("instructions"))
        except (J.DuplicateJob, ValueError) as e:
            show_warning(self, "Cannot retry" if isinstance(e, ValueError)
                         else "Already running", str(e))
            return
        if new_job is None:
            return
        self.last_spec = new_job.spec
        self.manager.pump()
        self._refresh_jobs_list()
        self._refresh_pill()
        self.show_detail(new_job.id)

    def _ask_retry(self, job, model, persona):
        """The Retry pop-up (RetryDialog): its choices, or None when cancelled."""
        self._close_pickers()
        models = list(getattr(self.model_picker, "_models", []) or [])
        return RetryDialog(self, job, models, model=model, persona=persona).result

    def _retry_current_job(self):
        if self.selected_job_id is not None:
            self._retry_job(self.selected_job_id)

    def _clear_jobs(self):
        """Clear all: every finished job of the tab showing, from the list and from disk."""
        kind = self.jobs_kind
        if kind == "requested":
            return self._clear_requested()
        _tab, _one, many = self._KIND_NAMES[kind]
        running = sum(1 for j in self.manager.jobs.values()
                      if j.is_active and self._kind_of_job(j) == kind)
        if not ask_confirm(
                self, "Clear all",
                f"Remove every finished {many[:-1]} from the list and delete it from this "
                f"machine - its output, verdict and chat - including older ones not shown? "
                f"Their job IDs can no longer be looked up here."
                + (f"\n\n{running} running or queued {_one if running == 1 else many} "
                   f"{'is' if running == 1 else 'are'} kept." if running else ""),
                confirm="Clear all", cancel="Keep them", tone="bad"):
            return
        self.manager.clear_finished(kind)
        self._disk_searched = ""
        self._refresh_jobs_list()
        self._refresh_pill()

    def _remove_job(self, job_id):
        job = self.manager.jobs.get(job_id)
        if job is not None and job.is_active and not ask_confirm(
                self, "Stop and remove",
                f"{job.label} is still running.\n\nStopping it terminates the "
                f"reviewer and git processes it started. Its log and verdict are "
                f"deleted from this machine too.",
                confirm="Stop and remove", cancel="Keep it", tone="bad"):
            return
        self.manager.remove(job_id)
        if self.selected_job_id == job_id:
            self.show_jobs()
        else:
            self._refresh_jobs_list()
        self.manager.pump()
        self._refresh_pill()

    # ---------------- the job page's heading and facts ----------------
    _WIDE_FACTS = ("Notes", "Branches")

    def _paint_detail_head(self, job):
        """The job's title, then its facts (jobs.Job.detail_facts) as a tidy grid of
        icon + caption + value. Repainted only when the facts changed: this runs again
        when the pipeline reports the branches and the author."""
        self.detail_title.config(text=job.label)
        facts = job.detail_facts()
        if facts == self._facts_shown:
            return
        self._facts_shown = facts
        box = self.detail_facts
        for w in box.winfo_children():
            w.destroy()
        cells, col, row = 0, 0, 0
        for icon, caption, value in facts:
            wide = caption in self._WIDE_FACTS or len(value) > 36
            if wide and col:
                row, col = row + 1, 0
            cell = tk.Frame(box, bg=PAL["card"])
            cell.grid(row=row, column=col, columnspan=2 if wide else 1, sticky="ew",
                      padx=(0, 14), pady=1)
            IconCanvas(cell, icon, size=16, fg_key="accent_text").pack(side="left",
                                                                      anchor="n",
                                                                      padx=(0, 6), pady=1)
            self._lab(cell, caption, font=FONT_XS).pack(side="left", anchor="n",
                                                         padx=(0, 6), pady=(2, 0))
            shown = tk.Label(cell, text=value, font=FONT_S, bg=PAL["card"], fg=PAL["text"],
                             anchor="w", justify="left")
            shown.pack(side="left", fill="x", expand=True)
            _wrap_to_width(shown, margin=140)
            if wide or col == 1:
                row, col = row + 1, 0
            else:
                col = 1
            cells += 1

    # ---------------- rendering a job onto the detail widgets ----------------
    def _render_job(self, job):
        """Full repaint of the detail screen from the model.

        Everything here reads the Job rather than replaying events, so a job
        that ran entirely while another was on screen shows up correctly.
        """
        self._paint_detail_head(job)
        self.detail_ago.config(text=job.executed_ago())
        self.stage_state = dict(job.stages)
        self.seg.reset(stages=_relevant_stages(job.spec))
        for sid, state in job.stages.items():
            if sid == STAGE_SYNC:
                continue
            self.seg.set_stage(sid, state)
        if job.stages.get(STAGE_SYNC) == "active":
            self.seg.set_stage(STAGE_MERGE, "active", "Syncing…")
        self._paint_roles(job)
        self.verdict_val.config(text=job.verdict_raw or "Not run yet")
        self._verdict_key = job.verdict_key
        self._paint_verdict()
        self._paint_impact(job.impact)
        self._paint_tokens(job.tokens)
        self.run_btn.set_text("▶  Start Prisming")
        if job.is_terminal:
            self.stop_btn.set_text("↻  Retry")
            self.stop_btn.set_command(self._retry_current_job)
            self.stop_btn.set_enabled(True)
        else:
            self.stop_btn.set_text("■  Stop")
            self.stop_btn.set_command(self._stop)
            self.stop_btn.set_enabled(job.is_active)
        self._refresh_model_hint(job)
        self._render_log(job)
        self._render_glance(job)
        self._render_chat(job)
        self._update_note_controls(job)
        if job.pending_question:
            # The ask event already fired while this job was unselected, so the
            # panel has to be driven from stored state, not from the event.
            self._present_question(job.pending_question)
            if not self.agent_panel.winfo_manager():
                self.agent_panel.pack(fill="x", pady=(0, 6), before=self._log_card)
                self._repaint(self.agent_panel)
        else:
            self._hide_agent()

    def _render_log(self, job):
        self.log.delete("1.0", "end")
        if not job.log:
            self._show_placeholder()
            return
        self._log_placeholder = False
        # Group consecutive same-tag lines so a full buffer is a few hundred
        # inserts rather than thousands.
        run, run_tag = [], object()
        for text, tag in job.log:
            if tag != run_tag and run:
                self.log.insert("end", "\n".join(run) + "\n", run_tag or ())
                run = []
            run_tag = tag
            run.append(text)
        if run:
            self.log.insert("end", "\n".join(run) + "\n", run_tag or ())
        self._mark_findings(job)
        self.log.see("end")

    def _mark_findings(self, job):
        """Show each finding's ID (P-AC2D5) on the line of OUTPUT it is reported on, and
        remember those lines for the findings panel: a click there goes straight to it.

        Only for a finished job (a running one's findings are not known yet). The IDs are
        added to the screen, not to the saved transcript."""
        self._finding_lines = {}
        if not job.is_terminal or not (job.data or {}).get("findings"):
            return
        log = self.log
        try:
            items = GL_.items(job.data)
            found = GL_.locate(log.get("1.0", "end-1c"), items)
            log.tag_config("fid", foreground=PAL["accent_text"])
            for uid, line in found.items():
                col = GL_.tag_position(log.get(f"{line}.0", f"{line}.0 lineend"))
                log.insert(f"{line}.{col}", f"[{uid}] ", "fid")
            self._finding_lines = found
        except Exception:  # noqa: BLE001 - the IDs are a help; the output must still show
            self._finding_lines = {}

    # ---------------- findings at a glance ----------------
    def _render_glance(self, job):
        """Show the findings panel for a finished review with findings, else hide it."""
        shown = False
        try:
            shown = job.is_terminal and self.glance.show(job.data or {})
        except Exception:  # noqa: BLE001 - a panel must never break the job screen
            shown = False
        if shown and not self.glance.winfo_manager():
            self.glance.pack(side="left", fill="y", before=self.log)
            self.glance_rule.pack(side="left", fill="y", padx=(6, 8), before=self.log)
            self.glance.fit(self.out_split.out.winfo_width())
            self._repaint(self._log_card)
        elif not shown and self.glance.winfo_manager():
            self.glance.pack_forget()
            self.glance_rule.pack_forget()
            self._repaint(self._log_card)

    def _find_in_log(self, item):
        """Scroll the output to a finding the panel was clicked on, and flash its line.

        The line is the one its ID was shown on (_mark_findings); failing that it is
        looked for again. Never Tk's own Text.search: on output holding emoji it
        segfaults the process (see glance.locate) - the text is matched in Python."""
        log = self.log
        try:
            line = (getattr(self, "_finding_lines", None) or {}).get(item.get("uid"))
            if line is None:
                line = GL_.find_line(log.get("1.0", "end-1c"), item)
            if self._found_job is not None:
                log.after_cancel(self._found_job)
                self._found_job = None
            log.tag_remove("found", "1.0", "end")
            if line is None:
                return
            log.tag_config("found", background=PAL["accent_tint"])
            log.tag_add("found", f"{line}.0", f"{line}.0 lineend")
            log.see(f"{line}.0")
            self._found_job = log.after(2500, self._clear_found)
        except Exception:  # noqa: BLE001 - a click on the panel must never end the app
            self._found_job = None

    def _clear_found(self):
        self._found_job = None
        try:
            self.log.tag_remove("found", "1.0", "end")
        except Exception:  # noqa: BLE001
            pass

    # ---------------- live chat ----------------
    def _render_chat(self, job):
        """Show this job's chat, open or collapsed as this job left it."""
        self.out_split.set_open(job.chat_open)
        self.chat_toggle.config(text="◂ Hide chat" if job.chat_open else "Chat ▸")
        self.out_split.chat.render(job.chat, busy=job.chat_busy)

    def _toggle_chat(self):
        job = self.manager.jobs.get(self.selected_job_id)
        if job is None:
            return
        job.chat_open = not job.chat_open
        self._render_chat(job)

    def _send_chat(self, text):
        """Ask the live chat. Any state is fine; it never steers the review."""
        job = self.manager.jobs.get(self.selected_job_id)
        if job is None or self.manager.start_chat(job.id, text) is None:
            return False
        self._render_chat(job)
        return True

    # ---------------- agent conversation ----------------
    # A job waiting for a person says so on the desktop (v9.1), and again every
    # WAIT_REMIND_MS while the same question is unanswered, up to WAIT_REMINDERS times.
    WAIT_REMIND_MS = 10 * 60 * 1000
    WAIT_REMINDERS = 6

    def _alert_waiting(self, job, payload, reminder=0):
        if job.pending_question is not payload or job.is_terminal:
            return                      # answered, stopped or finished meanwhile
        title, body = DN.waiting_message(job.label, payload,
                                         kind=getattr(job.spec, "kind", "pr"),
                                         reminder=reminder)
        # The tone chosen in Settings → Notifications, then the notification (which adds no
        # sound of its own); nothing at all when notifications are off there.
        DN.alert(DN.EVENT_NEEDS_INPUT, title, body)
        if reminder < self.WAIT_REMINDERS:
            self.after(self.WAIT_REMIND_MS,
                       lambda: self._alert_waiting(job, payload, reminder + 1))

    def _present_question(self, payload):
        """A question is either plain text or {text, choices}."""
        if isinstance(payload, dict):
            self.agent_panel.present_choice(payload.get("text", ""),
                                            payload.get("choices") or [])
        else:
            self.agent_panel.present(payload)

    def _hide_agent(self):
        if self.agent_panel.winfo_manager():
            self.agent_panel.pack_forget()

    def _answer_agent(self, message):
        job = self.manager.jobs.get(self.selected_job_id)
        if job is None or not job.pending_question:
            return
        job.pending_question = None
        if job.status == J.NEEDS_INPUT:
            job.status = J.RUNNING
        self._hide_agent()
        job.ask.resolve(message)
        self._refresh_jobs_list()
        self._refresh_pill()

    _NOTE_PLACEHOLDER = "Add an instruction - the reviewer picks it up at its next turn…"
    _ASK_PLACEHOLDER = ("Ask about this pull request - the reviewer answers from this "
                        "job's context…")
    _ASK_DOCS_PLACEHOLDER = ("Ask about this document review - the reviewer answers from "
                             "what it read…")
    _ASK_BUSY_PLACEHOLDER = "Waiting for the reviewer's answer…"

    def _update_note_controls(self, job):
        """The one box serves a running job and a finished one.

        While the job is active it queues a steering note for the reviewer's
        next turn. Once it has finished, the same box asks the reviewer a
        follow-up about this pull request (read-only - see
        JobManager.start_followup); it only goes quiet while one is answering.
        """
        if job.is_terminal:
            enabled = not job.followup_busy
            ask_text = (self._ASK_DOCS_PLACEHOLDER
                        if getattr(job.spec, "kind", "pr") == "docs"
                        else self._ASK_PLACEHOLDER)
            _set_placeholder(self.note_entry, self._ASK_BUSY_PLACEHOLDER
                             if job.followup_busy else ask_text)
            self.note_send_btn.set_text("Ask")
        else:
            enabled = job.is_active
            _set_placeholder(self.note_entry, self._NOTE_PLACEHOLDER)
            self.note_send_btn.set_text("Send note")
        self.note_entry.config(state="normal" if enabled else "disabled")
        self.note_send_btn.set_enabled(enabled)

    def _send_note(self):
        job = self.manager.jobs.get(self.selected_job_id)
        if job is None:
            return
        text = _entry_value(self.note_entry).strip()
        if not text:
            return
        if job.is_terminal:
            if self.manager.start_followup(job.id, text) is None:
                return
            job.append_log(f"\n💬 You: {text[:300]}", "warn")
            self.note_entry.delete(0, "end")
            _restore_placeholder(self.note_entry)
            self._render_log(job)
            self._update_note_controls(job)
            return
        if not job.is_active:
            return
        job.queue_note(text)
        job.append_log(f"📝 Note queued - the reviewer picks it up at its next turn: "
                       f"{text[:200]}", "warn")
        self.note_entry.delete(0, "end")
        _restore_placeholder(self.note_entry)
        self._render_log(job)

    # ---------------- the pump ----------------
    def _restore_jobs(self):
        """Tidy old job folders, then list the recent jobs again. Never fatal."""
        self._job_keep = JS.settings()
        try:
            keep = self._job_keep
            self.job_store.prune(keep["keep_days"], keep["keep_max"])
            self.manager.restore(keep["restore"])
        except Exception:  # noqa: BLE001 - an unreadable folder must not stop PRISM
            pass

    def _flush_jobs(self, force=False):
        """Save what changed (at most about once a second) and drop finished jobs'
        transcripts from memory while they are off screen."""
        now = time.time()
        if not force and now - self._flushed_at < 1.0:
            return
        self._flushed_at = now
        try:
            self.manager.flush()
            on_screen = self.selected_job_id if self.screen is self.detail_screen else None
            self.manager.unload_idle(keep=on_screen)
            # A long session does not pile finished jobs up in memory: the list keeps the
            # newest, the rest stay on disk (a job-ID search brings one back). Not while
            # a search is showing older ones.
            if not self._search_query(self.jobs_search) and \
                    self.manager.trim(self._job_keep["restore"], keep=on_screen):
                if self.screen is self.jobs_screen:
                    self._refresh_jobs_list()
        except Exception:  # noqa: BLE001
            pass

    def _drain_logs(self):
        try:
            self._drain_once()
            self._flush_jobs()
            self._drain_codegen()
            self._drain_queue()
            self._drain_mailbox()
            self._tick_ago()
            self._poll_cli()
            self._poll_cli_log()
            self._tick_animation()
        finally:
            # Always reschedule: one bad line must not kill the pump and leave
            # the UI frozen mid-run with no log and no progress.
            self._drain_job = self.after(80, self._drain_logs)

    def destroy(self):
        # However the window goes, the mailbox thread must not outlive it.
        mailbox = getattr(self, "mailbox", None)
        if mailbox is not None:
            mailbox.stop()
        super().destroy()

    def _on_close(self):
        """Stop the pump and every live job before the window goes away.

        daemon=True protects only the Python threads, not the opencode/git
        children they spawned, so without cancelling each job those processes
        would outlive the window.
        """
        if not self._confirm_quit():
            return
        if self._drain_job is not None:
            try:
                self.after_cancel(self._drain_job)
            except Exception:  # noqa: BLE001
                pass
            self._drain_job = None
        # Before the jobs are stopped: requests from the queue that are not finished go
        # back to it for another PRISM, rather than being read as stopped by a person.
        self.review_queue.stop()
        self.mailbox.stop()
        self.manager.stop_all()
        try:
            self.manager.close()      # saved as they are; running ones read "interrupted"
        except Exception:  # noqa: BLE001
            pass
        if self.codegen is not None:
            self.codegen.stop()
        self.destroy()

    def _confirm_quit(self):
        """Ask before closing only when it would stop work.

        Jobs are kept on disk (~/.prism/jobs), so a finished job's verdict, output and
        conversation come back next time: closing loses nothing of them. A running job
        is stopped, though, and its git and reviewer processes ended - that is what the
        prompt is for.
        """
        active = self.manager.active_jobs()
        if not active:
            return True            # nothing to lose; don't nag
        started = "it started" if len(active) == 1 else "they started"
        lines = [f"• {_plural(len(active), 'unfinished job')} will be stopped, and the "
                 f"reviewer and git processes {started} ended. "
                 f"{'It comes' if len(active) == 1 else 'They come'} back next time as "
                 f"stopped, ready to retry."]
        # A job past the review stage may be mid-write; worth calling out
        # separately because that is the only case with an effect outside PRISM.
        writing = [j for j in active
                   if any(j.stages.get(s) == "active"
                          for s in (STAGE_DESCRIBE, STAGE_MERGE, STAGE_SYNC))]
        if writing:
            verb = "is" if len(writing) == 1 else "are"
            lines.append(f"• {len(writing)} of them {verb} updating a PR description "
                         f"or merging. Stopping is checked between steps, so a call "
                         f"already in flight with AWS may still complete.")
        lines.append("Finished jobs are saved and come back when you open PRISM again.")
        lines.append("Do you still want to quit?")
        return ask_confirm(self, "Quit PRISM?", "\n\n".join(lines),
                           confirm="Stop and quit", cancel="Stay open", tone="bad")

    def _drain_once(self):
        touched = False
        processed = 0
        try:
            # Bounded per tick: a job flooding output must not keep the pump
            # inside one tick and freeze the UI.
            while processed < 500:
                job_id, kind, payload = self.log_q.get_nowait()
                processed += 1
                if kind == "models":
                    self._apply_models(payload)
                    continue
                if kind == "cli_chat":
                    cid, reply = payload
                    st = self._cli_chat_state(cid)
                    st["busy"] = False
                    if reply:
                        st["thread"].append(("chat", reply))
                    if self.screen is self.cli_detail_screen and self.cli_detail_id == cid:
                        self._render_cli_chat()
                    continue
                if kind == "requested_chat":
                    self._requested_reply(*payload)
                    continue
                job = self.manager.jobs.get(job_id)
                if job is None:
                    continue          # dismissed while its worker was in flight
                try:
                    if self._handle(job, kind, payload):
                        touched = True
                except Exception:  # noqa: BLE001
                    # One job's bad payload must not mask the others this tick.
                    continue
        except queue.Empty:
            pass
        if touched:
            self._refresh_pill()
            if self.screen is self.jobs_screen:
                self._refresh_jobs_list()

    def _tick_animation(self):
        """Advance spinners. Idle when nothing is working, so a settled app
        costs nothing - the pump still runs, it just has no frames to draw."""
        working = [j for j in self.manager.jobs.values()
                   if j.status in (J.RUNNING, J.STOPPING)]
        cli_working = [r for r in self.cli_records
                       if CJ.status_of(r) in (J.RUNNING, J.STOPPING)]
        if not working and not cli_working and not self.cli_pending:
            self._anim = 0
            return
        self._anim = (self._anim + 1) % 12
        self.pill.tick(self._anim)
        if self.screen is self.cli_screen:
            for row in self.cli_rows.values():
                row.tick(self._anim)
        if self.screen is self.jobs_screen:
            for job in working:
                row = self.rows.get(job.id)
                if row is not None:
                    row.tick(self._anim)

    def _handle(self, job, kind, payload):
        """Apply one message to the model, then to the screen if it is showing.

        Returns True when the jobs list / header need a repaint.
        """
        shown = job.id == self.selected_job_id and self.screen is self.detail_screen
        if kind == "log":
            line, tag = payload if isinstance(payload, tuple) else (payload, None)
            if tag == "tokens":
                # A live running total, not a transcript line - update the
                # meter and skip the log buffer entirely so it doesn't push
                # real conversation out of the ring buffer or show up as
                # unreadable JSON if the log is ever displayed.
                try:
                    job.tokens = json.loads(line)
                except (TypeError, ValueError):
                    pass
                else:
                    if shown:
                        self._paint_tokens(job.tokens)
                return True
            if tag == "session":
                # The reviewer's conversation id (see orchestrator), kept so a
                # follow-up after the job ends continues the same conversation.
                job.session_id = (line or "").strip()
                return False
            if tag == "prmeta":
                # Structured PR facts, not a transcript line (see
                # orchestrator._emit_pr_meta).
                try:
                    meta = json.loads(line)
                except (TypeError, ValueError):
                    return False
                job.source = meta.get("source") or ""
                job.dest = meta.get("dest") or ""
                job.author = meta.get("author") or ""
                if shown:
                    self._paint_detail_head(job)
                return True
            text = line.strip()
            if tag is None:
                tag = _classify(text)
            job.append_log(line, tag)
            payload = line
            if shown:
                self._append(line, tag)
            if text.startswith("◆ Verdict:"):
                m = re.match(r"◆ Verdict:\s*(.*?)\s{2,}Impact:\s*(.*)", text)
                job.verdict_raw = (m.group(1).strip() if m
                                   else text.replace("◆ ", "").strip())
                job.impact = m.group(2).strip() if m else ""
                job.verdict_key = _verdict_key_of(job.verdict_raw)
                if shown:
                    self.verdict_val.config(text=job.verdict_raw)
                    self._verdict_key = job.verdict_key
                    self._paint_verdict()
                    self._paint_impact(job.impact)
                return True
            return False
        if kind == "chat":
            job.chat_busy = False
            job.chat_control = None
            if payload:
                job.chat.append(("chat", payload))
            if shown:
                self._render_chat(job)
            return False
        if kind == "followup_done":
            job.followup_busy = False
            job.followup_control = None
            if shown:
                self._update_note_controls(job)
            return False
        if kind == "progress":
            stage, state = payload
            job.stages[stage] = state
            if shown:
                self.stage_state = job.stages
                if str(stage).startswith(DR.ROLE_STAGE_PREFIX):
                    self._paint_roles(job)
                else:
                    self._on_progress(stage, state)
            return False
        if kind == "ask":
            job.pending_question = payload
            job.status = J.NEEDS_INPUT
            if shown:
                self._present_question(payload)
                if not self.agent_panel.winfo_manager():
                    self.agent_panel.pack(fill="x", pady=(0, 6), before=self._log_card)
                    self._repaint(self.agent_panel)
            self._alert_waiting(job, payload)
            # Waiting for a person holds no slot: the next queued job starts now.
            self.manager.pump()
            return True
        if kind in ("done", "stopped", "error"):
            if kind == "done":
                job.status = J.DONE
                if isinstance(payload, dict):
                    payload = dict(payload)
                    data = payload.pop(J.RUN_DATA_KEY, None)
                    job.data = data if isinstance(data, dict) else {}
                job.result = payload
                if isinstance(payload, dict) and payload.get("tokens"):
                    job.tokens = payload["tokens"]
                shown_payload = {k: v for k, v in payload.items() if k != "tokens"} \
                    if isinstance(payload, dict) else payload
                job.append_log(f"\n-- finished: {shown_payload} --", "ok")
            elif kind == "stopped":
                job.status = J.STOPPED
                job.append_log("\n■ Run stopped.", "warn")
            else:
                job.status = J.ERROR
                job.error = payload
                job.append_log(f"\n⛔ ERROR: {payload}", "err")
            for sid in [s for s, _ in ALL_STAGE_DEFS]:
                if job.stages.get(sid) == "active":
                    job.stages[sid] = "error"
            job.pending_question = None
            if shown:
                self._render_job(job)
            self.manager.pump()     # a slot just freed
            return True
        return False


class _BadgeProxy:
    """Gives the static logo canvas a refresh_theme() hook."""

    def __init__(self, app):
        self.app = app

    def refresh_theme(self):
        try:
            self.app._draw_badge()
        except Exception:  # noqa: BLE001
            pass


def _default_project_dir():
    """Working folder to start on: the one the person last chose, else none (v10.1.5).

    A restart used to leave the form empty and the person re-picked the same folder every
    day. Now the folder they last picked or reviewed in is remembered (config.get_last_folder)
    - their own explicit choice, never a guess. With no choice yet it is still empty:

    PRISM used to guess - the parent of the checkout from source, the current
    directory when packaged. Launched from a desktop shortcut the working
    directory is $HOME, so the app scanned the user's entire home on startup
    and pre-filled the repo box from whatever clone it happened to find there
    (a dotfile checkout like ~/.nvm, say). Scanning a directory the user never
    chose, and naming a CodeCommit repo off the back of it, is not a guess the
    tool should be making. Start empty and wait for an explicit choice.
    """
    return CFG.get_last_folder()


def _add_placeholder(entry, text):
    def clear_placeholder():
        if getattr(entry, "_has_ph", False):
            entry.delete(0, "end")
            entry._has_ph = False
            entry.config(fg=PAL["text"])
    def sync_state(_e=None):
        # Self-healing backstop: if something other than on_key/clear_
        # placeholder changed the field's text (a paste that slips past the
        # printable-char check below, an IME commit, ...), the widget can end
        # up showing real content while _has_ph is still True - _entry_value()
        # would then silently read "" back even though the field looks filled
        # in. Reconcile the flag from what's actually on screen instead of
        # trusting every event to have updated it.
        if getattr(entry, "_has_ph", False) and entry.get() != entry._ph_text:
            entry._has_ph = False
            entry.config(fg=PAL["text"])
    entry._ph_text = text  # noqa: SLF001 - so it can be restored later
    entry.insert(0, text)
    entry._has_ph = True  # noqa: SLF001
    entry.config(fg=PAL["muted"])
    def on_in(_e):
        clear_placeholder()
    def on_out(_e):
        if not entry.get():
            entry.insert(0, entry._ph_text)
            entry._has_ph = True
            entry.config(fg=PAL["muted"])
    def on_key(e):
        # <FocusIn> alone isn't enough: _restore_placeholder() can leave the
        # field showing the placeholder while it still holds keyboard focus
        # from before (e.g. a custom RoundedButton click doesn't take focus
        # the way a real Tk button would, so FocusIn never re-fires) - the
        # next keystroke would otherwise land inside "e.g. 214" instead of
        # replacing it. Only real characters count; navigation/modifier keys
        # produce no e.char and must not eat the placeholder.
        if e.char and e.char.isprintable():
            clear_placeholder()
    entry.bind("<FocusIn>", on_in)
    entry.bind("<FocusOut>", on_out)
    entry.bind("<KeyPress>", on_key)
    # Pasting (Ctrl+V - common when copying a PR id straight out of the
    # CodeCommit console URL) fires <KeyPress> for the shortcut key itself
    # with a non-printable e.char, so on_key above never runs: the pasted
    # digits land in the field but _has_ph stays True, and the very next
    # click into the field (<FocusIn> -> clear_placeholder) then wipes them
    # out again because it still believes it's looking at the placeholder -
    # forcing a second, manual retype. <<Paste>> closes that specific gap;
    # <KeyRelease> -> sync_state is the general backstop for anything else
    # that changes the text without going through on_key the same way.
    entry.bind("<<Paste>>", lambda _e: clear_placeholder())
    entry.bind("<KeyRelease>", sync_state, add="+")


def _restore_placeholder(entry):
    """Put a cleared field back into its placeholder state.

    Used when the new-job form is re-seeded from the previous job: everything
    else carries over, but the PR id must always be typed fresh.
    """
    text = getattr(entry, "_ph_text", None)
    if text is None:
        return
    entry.delete(0, "end")
    entry.insert(0, text)
    entry._has_ph = True  # noqa: SLF001
    entry.config(fg=PAL["muted"])


def _set_placeholder(entry, text):
    """Change an entry's placeholder, keeping anything the person typed.

    The placeholder callbacks read `_ph_text` live, so a swap here is seen by
    every later focus-out. The entry may be disabled (writes are ignored while
    it is), so it is briefly made editable.
    """
    if getattr(entry, "_ph_text", None) == text:
        return
    state = str(entry.cget("state"))
    entry.config(state="normal")
    if getattr(entry, "_has_ph", False):
        entry.delete(0, "end")
        entry.insert(0, text)
    entry._ph_text = text  # noqa: SLF001
    entry.config(state=state)


def _entry_value(entry):
    if getattr(entry, "_has_ph", False):
        return ""
    return entry.get()


def _set_entry_text(entry, text):
    """Put `text` in a field that may have a placeholder; empty restores the placeholder."""
    if not text:
        if getattr(entry, "_ph_text", None) is not None:
            _restore_placeholder(entry)
        else:
            entry.delete(0, "end")
        return
    entry.delete(0, "end")
    entry._has_ph = False  # noqa: SLF001 - marked real before the text lands
    entry.config(fg=PAL["text"])
    entry.insert(0, text)


# Impact is a 1-10 blast-radius score. Only the score belongs on the card: the
# agent's one-line reason is often a full clause, and rendering it here stretched
# the row. The reason is still written to the log, so nothing is lost.
_IMPACT_RE = re.compile(r"(\d+)\s*/\s*(\d+)")


def _impact_style(score, out_of=10):
    """Icon + palette key for a score, by its share of the scale.

    Same glyph family as the verdict so the two cards read as one language,
    and these four are already proven to render in this Tk build.
    """
    try:
        ratio = float(score) / float(out_of or 10)
    except (TypeError, ValueError, ZeroDivisionError):
        return "", "text"
    if ratio <= 0.3:
        return "✅", "good"        # 1-3  isolated
    if ratio <= 0.6:
        return "⚠️", "warn"        # 4-6  moderate
    if ratio <= 0.8:
        return "🔴", "bad"         # 7-8  high
    return "⛔", "bad"             # 9-10 critical


def _format_tokens(n):
    """Compact token count - a reasoning-heavy step can run into the millions,
    where the raw digit count stops being readable at a glance."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "-"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _plural(n, singular, plural=None):
    """"1 job" / "3 jobs" - these strings are shown to people."""
    return f"{n} {singular if n == 1 else (plural or singular + 's')}"


def _classify(text):
    """Tag for a line PRISM emitted itself.

    Marker-driven on purpose. The previous version tagged any line containing
    "error" or "fail" as a failure, which painted ordinary agent commentary -
    "its error handling", "the failing test" - in alarming red.
    """
    if text.startswith(("◆", "✅")):
        return "ok"
    if text.startswith(("⚠", "■")):
        return "warn"
    if text.startswith("⛔") or "ERROR:" in text or "Traceback" in text:
        return "err"
    return None


def _verdict_colour(key):
    """Palette key for a verdict. Shared by the card and the jobs-list row so
    the two can never disagree about how severe a verdict looks."""
    return {"approve": "good", "approve-with-comments": "warn", "manual-approval": "warn",
            "request-changes": "bad", "block": "bad"}.get(key, "text")


def _verdict_key_of(line):
    """Verdict key for colour-coding. Shares the orchestrator's classifier so
    the card can never disagree with the merge decision."""
    if _MANUAL_RE.search(line or ""):
        # A document's "Manual approval needed" is not an approval: it waits for a person.
        return DR.DECISION_MANUAL
    key = normalise_verdict(line or "")
    return "" if key == "unknown" else key


_MANUAL_RE = re.compile(r"manual approval|🟠", re.IGNORECASE)


_BE_RE = re.compile(r"(^|[-_.])be([-_.]|$)|backend", re.IGNORECASE)
_FE_RE = re.compile(r"(^|[-_.])fe([-_.]|$)|frontend", re.IGNORECASE)


def _guess_role(folder_name):
    """Guess 'BE' / 'FE' from a clone folder name using generic conventions
    (a -be/-fe suffix or a backend/frontend word). Returns '' when unsure -
    the user then confirms manually. No project names are hardcoded."""
    be = bool(_BE_RE.search(folder_name or ""))
    fe = bool(_FE_RE.search(folder_name or ""))
    if be and not fe:
        return "BE"
    if fe and not be:
        return "FE"
    return ""


def _run_as_command():
    """True when the arguments are a PRISM command rather than "open the window".

    The same program is the desktop app and the command line, so the packaged
    build can be used over ssh too: `PRISM run 214`. With no arguments the
    window opens as it always has.
    """
    return len(sys.argv) > 1 and (sys.argv[1] in PC.COMMANDS
                                  or sys.argv[1] in ("-h", "--help", "--version"))


def _attach_console():
    """Give a command run from a terminal somewhere to print, on Windows.

    The packaged Windows build is a windowed program (no console flashing up
    for the desktop app), so a terminal does not hand it its stdout: `prism
    run 214` would print nothing, and with no stdout at all `print` can raise.
    Attach to the console of the terminal that started it, and failing that
    make the streams harmless. Elsewhere this is a no-op.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        if ctypes.windll.kernel32.AttachConsole(-1):        # ATTACH_PARENT_PROCESS
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace",
                              buffering=1)
            sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace",
                              buffering=1)
            sys.stdin = open("CONIN$", "r", encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    for name in ("stdout", "stderr"):
        if getattr(sys, name, None) is None:
            setattr(sys, name, open(os.devnull, "w"))


if __name__ == "__main__":
    if _run_as_command():
        _attach_console()
        sys.exit(PC.main(["version"] if sys.argv[1] == "--version" else sys.argv[1:]))
    App().mainloop()
