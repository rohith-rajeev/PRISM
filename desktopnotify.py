"""Desktop notifications: tell the person when a job is waiting for them (v9.1).

A pull request that needs a person's approval to be merged (a protected branch, a high
impact score, a merge without review) or an answer (a merge conflict, a question from
the reviewer) holds until someone answers in PRISM. With PRISM in the background that
was easy to miss, so the operating system's own notification says so, and repeats
while nobody has answered (see app.py).

Uses what each system already has - nothing to install:

* Linux: `notify-send` (libnotify), else the freedesktop Notifications D-Bus service
  through `gdbus`.
* macOS: `osascript` ("display notification").
* Windows: a toast through PowerShell's Windows.UI.Notifications.

The title and text are handed over as arguments or environment variables, never
pasted into a script, so a branch or repository name cannot inject a command. Best
effort: it never raises and never waits for the notification to be dismissed.

Stdlib only, Tk-free.
"""
import os
import shutil
import subprocess
import sys
import threading

APP_NAME = "PRISM"
MAX_TITLE = 120
MAX_BODY = 400
# Off with PRISM_DESKTOP_NOTIFY=0 (tests, or someone who does not want them).
ENV_SWITCH = "PRISM_DESKTOP_NOTIFY"

_PS_TOAST = r"""
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$t = $xml.GetElementsByTagName('text')
[void]$t.Item(0).AppendChild($xml.CreateTextNode($env:PRISM_TOAST_TITLE))
[void]$t.Item(1).AppendChild($xml.CreateTextNode($env:PRISM_TOAST_BODY))
if ($env:PRISM_TOAST_SILENT -eq '1') {
  $audio = $xml.CreateElement('audio')
  $audio.SetAttribute('silent', 'true')
  [void]$xml.DocumentElement.AppendChild($audio)
}
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
"""


# The two events with a tone of their own (Settings → Notifications, config.get_notifications).
EVENT_PICKED_UP = "picked_up"
EVENT_NEEDS_INPUT = "needs_input"
EVENT_JOB_RECEIVED = "job_received"      # details of a requested job arrived


def enabled():
    """Off when the environment says so (tests) or the person turned PRISM's desktop
    notifications off in Settings → Notifications."""
    if os.environ.get(ENV_SWITCH, "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    try:
        import config
        return config.get_notifications()["enabled"]
    except Exception:  # noqa: BLE001 - an unreadable setting never silences a question
        return True


def tone_for(event):
    """The tone key the person chose for `event` ("none" for silence)."""
    try:
        import config
        n = config.get_notifications()
    except Exception:  # noqa: BLE001
        n = {}
    import tones
    if event == EVENT_PICKED_UP:
        return tones.normalise(n.get("picked_up_tone"), tones.DEFAULT_PICKED_UP)
    if event == EVENT_JOB_RECEIVED:
        return tones.normalise(n.get("received_tone"), tones.DEFAULT_RECEIVED)
    return tones.normalise(n.get("input_tone"), tones.DEFAULT_NEEDS_INPUT)


def _clean(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def command(title, body, platform=None, which=shutil.which, urgent=True, silent=False):
    """(argv, extra environment) that shows the notification here, or None if this
    system has no way to. Split out so tests can check it without showing anything.

    `urgent` keeps a Linux notification up until it is dismissed (a question waiting for
    an answer); `silent` asks the system not to add its own sound, because PRISM plays
    its tone itself."""
    platform = platform or sys.platform
    title, body = _clean(title, MAX_TITLE), _clean(body, MAX_BODY)
    if platform.startswith("win"):
        ps = which("powershell") or which("powershell.exe")
        if not ps:
            return None
        return ([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-Command", _PS_TOAST],
                {"PRISM_TOAST_TITLE": title, "PRISM_TOAST_BODY": body,
                 "PRISM_TOAST_SILENT": "1" if silent else "0"})
    if platform == "darwin":
        osa = which("osascript")
        if not osa:
            return None
        script = ("display notification (item 2 of argv) with title (item 1 of argv)"
                  + ("" if silent else " sound name \"Glass\""))
        return ([osa, "-e", "on run argv", "-e", script, "-e", "end run", title, body], {})
    icon = "dialog-question" if urgent else "dialog-information"
    send = which("notify-send")
    if send:
        argv = [send, "--app-name", APP_NAME, "--urgency", "critical" if urgent else "normal",
                "--icon", icon]
        if silent:
            argv.append("--hint=boolean:suppress-sound:true")
        return (argv + ["--", title, body], {})
    gdbus = which("gdbus")
    if gdbus:
        hints = "{'urgency': <byte %d>%s}" % (2 if urgent else 1,
                                               ", 'suppress-sound': <true>" if silent else "")
        return ([gdbus, "call", "--session", "--dest", "org.freedesktop.Notifications",
                 "--object-path", "/org/freedesktop/Notifications", "--method",
                 "org.freedesktop.Notifications.Notify", APP_NAME, "0", icon,
                 title, body, "[]", hints, "0"], {})
    return None


def notify(title, body, runner=None, urgent=True, silent=False):
    """Show a desktop notification. True when one was handed to the system."""
    if not enabled():
        return False
    try:
        cmd = command(title, body, urgent=urgent, silent=silent)
        if cmd is None:
            return False
        argv, extra = cmd
        env = dict(os.environ, **extra) if extra else None
        (runner or _start)(argv, env)
        return True
    except Exception:  # noqa: BLE001 - a notification must never break a review
        return False


def alert(event, title, body, runner=None, play=None):
    """Tell the person about `event` (EVENT_PICKED_UP or EVENT_NEEDS_INPUT): the tone they
    chose for it, then the notification itself, which then adds no sound of its own.
    Nothing at all when notifications are off. True when the notification was shown.

    The tone is played on a short-lived thread: writing it the first time takes a few
    hundredths of a second, which the caller (often the UI thread) never waits for."""
    if not enabled():
        return False
    tone = tone_for(event)
    has_tone = tone != "none"
    if has_tone:
        try:
            if play is not None:
                play(tone)
            else:
                import tones
                threading.Thread(target=tones.play, args=(tone,), daemon=True,
                                 name="prism-tone").start()
        except Exception:  # noqa: BLE001
            has_tone = False
    return notify(title, body, runner=runner, urgent=event == EVENT_NEEDS_INPUT,
                  silent=has_tone)


def picked_up_message(source, labels, requester=""):
    """(title, body) for review requests picked up: `source` "queue" or "cli", `labels`
    what each one reviews."""
    labels = [str(x) for x in labels if str(x).strip()] or ["a review"]
    if source == "queue":
        title = ("Review request picked up" if len(labels) == 1
                 else f"{len(labels)} review requests picked up")
        body = ", ".join(labels) + (f" - requested by {requester}" if requester else "")
    else:
        title = ("New command-line job" if len(labels) == 1
                 else f"{len(labels)} new command-line jobs")
        body = ", ".join(labels)
    return title, body + " - reviewing now."


def _start(argv, env):
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "env": env, "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000          # CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(argv, **kwargs)  # noqa: S603 - fixed program, text as arguments


# ---- what to say ------------------------------------------------------------------------
def _is_approval(payload):
    choices = payload.get("choices") if isinstance(payload, dict) else None
    return any(isinstance(c, (list, tuple)) and c and c[0] == "proceed"
               for c in choices or ())


def waiting_message(label, payload, kind="pr", reminder=0):
    """(title, body) for a job `label` waiting on `payload` (a question, as AskBridge
    sends it). `reminder` counts the repeats: 0 is the first notice."""
    text = payload.get("text", "") if isinstance(payload, dict) else str(payload or "")
    what = "PR" if kind == "pr" else "Review"
    if _is_approval(payload):
        title = f"{what} {label} needs your approval"
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        body = next((ln for ln in lines if ln.startswith("PR #") or "PROTECTED" in ln
                     or "NOT been reviewed" in ln), lines[0] if lines else "")
        body = (body + " - open PRISM to approve or abort the merge.").strip(" -")
    else:
        title = f"{what} {label} needs your input"
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        body = (first + " - open PRISM to answer.").strip(" -")
    if reminder:
        title = "Still waiting: " + title
    return title, body
