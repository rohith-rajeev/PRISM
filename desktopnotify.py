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
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
"""


def enabled():
    return os.environ.get(ENV_SWITCH, "1").strip().lower() not in ("0", "false", "no", "off")


def _clean(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def command(title, body, platform=None, which=shutil.which):
    """(argv, extra environment) that shows the notification here, or None if this
    system has no way to. Split out so tests can check it without showing anything."""
    platform = platform or sys.platform
    title, body = _clean(title, MAX_TITLE), _clean(body, MAX_BODY)
    if platform.startswith("win"):
        ps = which("powershell") or which("powershell.exe")
        if not ps:
            return None
        return ([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-Command", _PS_TOAST],
                {"PRISM_TOAST_TITLE": title, "PRISM_TOAST_BODY": body})
    if platform == "darwin":
        osa = which("osascript")
        if not osa:
            return None
        return ([osa, "-e", "on run argv", "-e",
                 "display notification (item 2 of argv) with title (item 1 of argv) "
                 "sound name \"Glass\"", "-e", "end run", title, body], {})
    send = which("notify-send")
    if send:
        return ([send, "--app-name", APP_NAME, "--urgency", "critical",
                 "--icon", "dialog-question", "--", title, body], {})
    gdbus = which("gdbus")
    if gdbus:
        return ([gdbus, "call", "--session", "--dest", "org.freedesktop.Notifications",
                 "--object-path", "/org/freedesktop/Notifications", "--method",
                 "org.freedesktop.Notifications.Notify", APP_NAME, "0", "dialog-question",
                 title, body, "[]", "{'urgency': <byte 2>}", "0"], {})
    return None


def notify(title, body, runner=None):
    """Show a desktop notification. True when one was handed to the system."""
    if not enabled():
        return False
    try:
        cmd = command(title, body)
        if cmd is None:
            return False
        argv, extra = cmd
        env = dict(os.environ, **extra) if extra else None
        (runner or _start)(argv, env)
        return True
    except Exception:  # noqa: BLE001 - a notification must never break a review
        return False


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
