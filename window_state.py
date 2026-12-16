"""Стан вікон в одному місці: «поверх», діалоги, робочі столи й монітори, геометрія, коректний вихід.

Низький рівень (прапорці NSWindow) лишається в macos_overlay.py, тут вирішується, коли і що застосовувати."""

import logging
import os
import signal
import sys

from PyQt6.QtCore import QEvent, QObject, QRect, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QApplication, QDialog, QWidget

import macos_overlay

logger = logging.getLogger(__name__)

SPACE_CHANGED = "NSWorkspaceActiveSpaceDidChangeNotification"


def fit_to_screens(rect: QRect, screens: list[QRect]) -> QRect:
    """Вікно, якого майже не видно (монітор відключили), переносить на перший екран. Видиме не чіпає."""
    if not screens:
        return rect
    for s in screens:
        seen = s.intersected(rect)
        # досить, щоб було за що вхопитись: 120×40 точок, і заголовок не вище екрана
        if seen.width() >= min(120, rect.width()) and seen.height() >= min(40, rect.height()) and rect.top() >= s.top():
            return rect
    s = screens[0]
    w, h = min(rect.width(), s.width()), min(rect.height(), s.height())
    return QRect(s.left() + (s.width() - w) // 2, s.top() + (s.height() - h) // 2, w, h)


def _screens() -> list[QRect]:
    primary = QGuiApplication.primaryScreen()
    ordered = sorted(QGuiApplication.screens(), key=lambda s: s != primary)
    return [s.availableGeometry() for s in ordered]


class WindowController(QObject):
    # виклики з інших потоків переносяться на головний (MainActor): AppKit інакше не можна
    _hide_later = pyqtSignal()
    _show_later = pyqtSignal()

    def __init__(self, window: QWidget, on_top, hide_capture=lambda: False):
        """on_top: функція без аргументів, чи хоче користувач режим «поверх»."""
        super().__init__(window)
        self.window = window
        self.wanted = on_top
        self.hide_capture = hide_capture
        self._observer = None
        self._hidden = None  # NSWindow, прибране з екрана через hide_window
        self._hide_later.connect(self.hide_window)
        self._show_later.connect(self.show_window)
        app = QApplication.instance()
        app.installEventFilter(self)
        app.screenAdded.connect(self._screens_changed)
        app.screenRemoved.connect(self._screens_changed)
        self._watch_spaces()

    def overlay_active(self) -> bool:
        return bool(self.wanted()) and not self.window.isFullScreen()

    def apply(self):
        """«поверх» через NSWindow, а не прапорець Qt (той перестворює вікно)."""
        self.apply_capture()
        on = self.overlay_active()
        if macos_overlay.apply(self.window, on) or (sys.platform == "darwin" and macos_overlay.available()):
            return  # на macOS з pyobjc прапорець Qt не чіпаємо навіть коли NSWindow ще не готовий
        w = self.window
        if bool(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) != on:
            w.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)
            w.show()

    def apply_capture(self):
        """Усі вікна програми: головне, діалоги, випадні списки, підказки."""
        for w in QApplication.topLevelWidgets():
            if w.isVisible():
                macos_overlay.set_capture_hidden(w, bool(self.hide_capture()))

    def schedule(self):
        QTimer.singleShot(0, self.apply)

    def eventFilter(self, obj, e):
        # будь-який діалог (контексти, підтвердження) теж має бути там, де головне вікно
        # одразу на Show, без таймера: інакше вікно встигне мигнути в демонстрації
        if e.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow() and self.hide_capture():
            macos_overlay.set_capture_hidden(obj, True)
        if e.type() == QEvent.Type.Show and isinstance(obj, QDialog) and obj.isWindow():
            QTimer.singleShot(0, lambda d=obj: self._apply_dialog(d))
        return False

    def _apply_dialog(self, dialog):
        try:
            if dialog.isVisible() and self.overlay_active():
                macos_overlay.apply(dialog, True, policy=False)
        except RuntimeError:  # діалог уже знищений
            pass

    # ---------- сховати й повернути (програма працює далі, віджети не чіпаються)
    @property
    def hidden(self) -> bool:
        return self._hidden is not None and not self._hidden.isVisible()

    def hide_window(self) -> bool:
        """orderOut замість QWidget.hide(). False, якщо ховати ще нічого або це повний екран."""
        if QThread.currentThread() != self.thread():
            self._hide_later.emit()
            return False
        if self.hidden:
            return True
        w = self.window
        # на повному екрані orderOut лишив би порожній робочий стіл
        if not w.isVisible() or w.isFullScreen():
            return False
        window = macos_overlay.ns_window(w)
        if window is None:
            return False
        window.orderOut_(None)
        self._hidden = window
        return True

    def show_window(self):
        """Повертає те саме вікно; якщо NSWindow ще не отримували, звичайний показ Qt."""
        if QThread.currentThread() != self.thread():
            self._show_later.emit()
            return
        w = self.window
        window, self._hidden = self._hidden, None
        if window is not None:
            window.makeKeyAndOrderFront_(None)
        elif w.isMinimized():  # showNormal() викинув би вікно з повного екрана
            w.showNormal()
        elif not w.isVisible():
            w.show()
        w.raise_()
        w.activateWindow()
        self.schedule()

    def toggle_hidden(self):
        if self.hidden:
            self.show_window()
        else:
            self.hide_window()

    # ---------- робочі столи й монітори
    def _watch_spaces(self):
        if sys.platform != "darwin":
            return
        try:
            import AppKit as AK
            center = AK.NSWorkspace.sharedWorkspace().notificationCenter()
            self._observer = center.addObserverForName_object_queue_usingBlock_(
                SPACE_CHANGED, None, None, lambda _note: self.schedule())
        except Exception:  # noqa: BLE001
            logger.exception("spaces observer")

    def _screens_changed(self, *_):
        QTimer.singleShot(500, self.ensure_visible)  # macOS спершу сам переставляє вікна

    def ensure_visible(self):
        w = self.window
        if not (w.isFullScreen() or w.isMinimized()):
            frame = w.frameGeometry()
            fitted = fit_to_screens(frame, _screens())
            if fitted != frame:
                w.resize(fitted.size() - (frame.size() - w.size()))
                w.move(fitted.topLeft())
        self.apply()

    # ---------- геометрія між запусками
    def geometry(self) -> list[int] | None:
        w = self.window
        if w.isFullScreen() or w.isMinimized():
            return None
        return [w.pos().x(), w.pos().y(), w.width(), w.height()]

    def restore(self, saved):
        try:
            x, y, width, height = (int(v) for v in saved)
        except (TypeError, ValueError):
            return
        r = fit_to_screens(QRect(x, y, width, height), _screens())
        self.window.resize(r.size())
        self.window.move(r.topLeft())

    def close(self):
        app = QApplication.instance()
        app.removeEventFilter(self)
        if self._observer is not None:
            import AppKit as AK
            AK.NSWorkspace.sharedWorkspace().notificationCenter().removeObserver_(self._observer)
            self._observer = None


def install_quit_handlers(app) -> QTimer:
    """SIGTERM (pkill, вихід із системи) і смерть запускача Xcod.app ведуть до звичайного виходу з прибиранням."""
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: app.quit())
    parent = os.getppid() if os.environ.get("XCOD_BUNDLE") else None
    timer = QTimer(app)
    # таймер також дає інтерпретатору виконати обробник сигналу, поки крутиться цикл Qt
    timer.timeout.connect(lambda: parent is not None and os.getppid() != parent and app.quit())
    timer.start(300)
    return timer
