"""Офлайн-сценарії: стан вікон і очищення даних. Без claude, мікрофона, whisper і справжніх налаштувань.

Запуск: .venv/bin/python -m unittest discover tests  (XCOD_GUI_TESTS=1 додає перевірки справжнього NSWindow)."""

import json
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path

GUI = os.environ.get("XCOD_GUI_TESTS") == "1"
if not GUI:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PyQt6.QtCore import QEventLoop, QRect, QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import config  # noqa: E402

TMP = Path(tempfile.mkdtemp())
config.ROOT, config.LOG_DIR, config.SETTINGS_FILE = TMP, TMP / "logs", TMP / "settings.json"
config.CONTEXT_DIR = TMP / "context"

import context  # noqa: E402
import screen  # noqa: E402
import ui  # noqa: E402
import window_state  # noqa: E402

context.CONTEXT_DIR = config.CONTEXT_DIR
(config.CONTEXT_DIR / "secret").mkdir(parents=True)
(config.CONTEXT_DIR / "secret" / "cv.md").write_text("PRIVATE-MARKER")


class FakeRouter:
    def __init__(self, ev):
        self.ev, self.system, self.closed, self.asked = ev, "", False, []

    def configure(self, model=None, effort=None, system=None):
        self.system = system or self.system

    def ask(self, latest, **kw):
        self.asked.append(latest)
        return True

    def restart(self):
        pass

    def close(self):
        self.closed = True


class FakeMic:
    def __init__(self, seg):
        self.on = False

    def start(self, device):
        self.on = True

    def stop(self):
        self.on = False


ui.Router, ui.MicSource = FakeRouter, FakeMic
ui.input_devices = lambda: []
ui.Whisper.warmup = lambda self: None
app = QApplication.instance() or QApplication(sys.argv)


def spin(ms=100):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def make_window():
    config.SETTINGS_FILE.write_text(json.dumps({"contexts": ["secret"], "on_top": True}))
    return ui.Window()


class Geometry(unittest.TestCase):
    main, left = QRect(0, 0, 1512, 982), QRect(-1920, 0, 1920, 1080)

    def test_visible_on_second_monitor_is_kept(self):
        r = QRect(-1500, 100, 640, 760)
        self.assertEqual(window_state.fit_to_screens(r, [self.main, self.left]), r)

    def test_lost_monitor_brings_window_back(self):
        out = window_state.fit_to_screens(QRect(-1500, 100, 640, 760), [self.main])
        self.assertTrue(self.main.contains(out))

    def test_oversized_is_clamped(self):
        out = window_state.fit_to_screens(QRect(5000, 0, 3000, 2000), [self.main])
        self.assertEqual(out, self.main)


class Wipe(unittest.TestCase):
    def setUp(self):
        self.w = make_window()

    def tearDown(self):
        self.w.shutdown()
        self.w.deleteLater()

    def test_wipe_is_independent_and_keeps_listening(self):
        w = self.w
        (config.LOG_DIR / "last_shot").mkdir(parents=True, exist_ok=True)
        log, frame = config.LOG_DIR / "2026-01-01.md", config.LOG_DIR / "last_shot" / "frame_1.png"
        log.write_text("x"), frame.write_text("x")
        w._toggle()
        w.lines.append("щось")
        old = w.epoch
        w.wipe_data()
        self.assertEqual((frame.exists(), log.exists(), w.lines, w.mic.on), (False, True, [], True))
        self.assertIn("PRIVATE-MARKER", w.answerer.system)
        w.bus.shot.emit(old, screen.Shot("запізнілий", [], 1))  # знімок, початий до очищення
        self.assertEqual((w.shot, w.answerer.asked), (None, []))
        w.wipe_data(daily_logs=True)
        self.assertFalse(log.exists())


class Quit(unittest.TestCase):
    def test_sigterm_quits_the_loop(self):
        old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
        timer = window_state.install_quit_handlers(app)
        QTimer.singleShot(100, lambda: os.kill(os.getpid(), signal.SIGTERM))
        guard = QTimer()
        guard.setSingleShot(True)
        guard.timeout.connect(lambda: app.exit(7))
        guard.start(3000)
        self.assertEqual(app.exec(), 0)
        guard.stop(), timer.stop()
        for s, h in old.items():
            signal.signal(s, h)


@unittest.skipUnless(GUI, "потрібен справжній WindowServer")
class Native(unittest.TestCase):
    def ns(self, widget):
        import objc
        return objc.objc_object(c_void_p=int(widget.winId())).window()

    def test_overlay_dialog_and_picker(self):
        w = make_window()
        w.show(); spin(600)
        self.assertEqual(self.ns(w).level(), 3)
        self.assertTrue(self.ns(w).collectionBehavior() & 1)
        box = QMessageBox(w)
        box.open(); spin(500)
        self.assertTrue(self.ns(box).collectionBehavior() & 1, "діалог на всіх робочих столах")
        box.close()
        p = screen.AreaPicker()
        p.show_over_everything(); spin(300)
        self.assertFalse(self.ns(p).hidesOnDeactivate())
        p.close()
        w.move(-5000, 100); spin(200)
        w.windows.ensure_visible(); spin(200)
        self.assertGreaterEqual(w.x(), 0)
        w.top.setChecked(False); spin(500)
        self.assertEqual(self.ns(w).level(), 0)
        w.close(); spin(200)


if __name__ == "__main__":
    unittest.main()
