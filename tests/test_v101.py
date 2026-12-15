"""v10.1: a stability hotfix.

* On X11 Tk waited on the input method (XIM, e.g. ibus) for every widget it created:
  100-250 ms each under Xwayland, so PRISM took a minute or two to show its jobs. PRISM
  now turns XIM off (PRISM_INPUT_METHOD=1 keeps it).
* A one-file Linux build unpacks ~60 MB into /tmp - often RAM - and a PRISM that was
  killed left that copy behind until the next reboot. PRISM now deletes those, and only
  those: PRISM's own, old, and not in use by any running process.
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import bundle  # noqa: E402

APP = (ROOT / "app.py").read_text(encoding="utf-8")
BUILD = (ROOT / "desktop" / "build.py").read_text(encoding="utf-8")


class FakeTk:
    def __init__(self, system="x11"):
        self.system, self.calls = system, []

    def call(self, *args):
        self.calls.append(args)
        return self.system if args == ("tk", "windowingsystem") else ""


class FakeRoot:
    def __init__(self, system="x11"):
        self.tk = FakeTk(system)


class InputMethod(unittest.TestCase):
    def setUp(self):
        import importlib
        try:
            self.app = importlib.import_module("app")
        except Exception as e:  # noqa: BLE001 - no Tk on this machine
            self.skipTest(f"app not importable: {e}")

    def test_x11_turns_input_methods_off(self):
        root = FakeRoot("x11")
        self.assertTrue(self.app._quiet_input_method(root, environ={}))
        self.assertIn(("tk", "useinputmethods", 0), root.tk.calls)

    def test_other_windowing_systems_untouched(self):
        for system in ("win32", "aqua"):
            root = FakeRoot(system)
            self.assertFalse(self.app._quiet_input_method(root, environ={}))
            self.assertNotIn(("tk", "useinputmethods", 0), root.tk.calls)

    def test_environment_keeps_input_method(self):
        root = FakeRoot("x11")
        self.assertFalse(self.app._quiet_input_method(
            root, environ={"PRISM_INPUT_METHOD": "1"}))
        self.assertEqual(root.tk.calls, [])

    def test_called_first_thing_in_app(self):
        init = APP[APP.index("class App(tk.Tk)"):]
        init = init[init.index("def __init__(self):"):]
        first = init.index('super().__init__(className="prism")')
        quiet = init.index("_quiet_input_method(self)")
        widget = init.index("tk.Frame(")
        self.assertLess(first, quiet)
        self.assertLess(quiet, widget)


@unittest.skipUnless(sys.platform.startswith("linux"),
                     "Linux only: the sweep reads /proc, and PRISM runs it only on Linux")
class Sweep(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.proc = self.tmp / "proc"
        self.proc.mkdir()
        self.old = time.time() - 3600

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def unpack(self, name, prism=True, age=None):
        d = self.tmp / name
        (d / "agents").mkdir(parents=True)
        if prism:
            (d / "docs").mkdir()
            (d / "docs" / "MANUAL.md").write_text("manual")
        when = self.old if age is None else age
        os.utime(d, (when, when))
        return d

    def maps(self, pid, *dirs):
        p = self.proc / str(pid)
        p.mkdir()
        (p / "maps").write_text("".join(
            f"7f00-7f01 r-xp 00000000 00:1f 123 {d}/libpython3.12.so.1.0\n" for d in dirs))

    def sweep(self, own, removed):
        return bundle.sweep_stale(own=own, frozen=True, proc=str(self.proc),
                                  remove=removed.append)

    def test_deletes_only_abandoned_prism_copies(self):
        own = self.unpack("_MEIown")
        live = self.unpack("_MEIlive")          # another PRISM, still running
        dead = self.unpack("_MEIdead")
        young = self.unpack("_MEIyoung", age=time.time())  # may still be unpacking
        other = self.unpack("_MEIother", prism=False)       # some other program's
        plain = self.tmp / "notmei"
        (plain / "agents").mkdir(parents=True)
        self.maps(100, own)
        self.maps(200, live)
        removed = []
        self.assertEqual(self.sweep(own, removed), [str(dead)])
        self.assertEqual(removed, [str(dead)])
        for kept in (own, live, young, other, plain):
            self.assertTrue(kept.exists())

    def test_nothing_when_proc_does_not_show_this_process(self):
        own = self.unpack("_MEIown")
        self.unpack("_MEIdead")
        removed = []
        self.assertEqual(self.sweep(own, removed), [])   # hidepid or similar
        self.assertEqual(removed, [])

    def test_nothing_when_not_packaged(self):
        self.assertEqual(bundle.sweep_stale(frozen=False), [])

    def test_nothing_when_not_unpacked_by_pyinstaller(self):
        own = self.tmp / "src"
        own.mkdir()
        self.assertEqual(bundle.sweep_stale(own=own, frozen=True, proc=str(self.proc)), [])

    def test_app_sweeps_in_background(self):
        self.assertIn("bundle.sweep_stale_later()", APP)
        src = (ROOT / "bundle.py").read_text(encoding="utf-8")
        later = src[src.index("def sweep_stale_later"):]
        self.assertIn("daemon=True", later)
        self.assertIn('sys.platform.startswith("linux")', later)


class Build(unittest.TestCase):
    def test_linux_build_is_stripped(self):
        at = BUILD.index('if sys.platform.startswith("linux"):\n        # A one-file')
        self.assertIn('cmd += ["--strip"]', BUILD[at:at + 400])


if __name__ == "__main__":
    unittest.main()
