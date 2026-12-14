"""Xcod: слухає питання і одразу показує відповідь, яку можна прочитати вголос."""

import sys

import config

config.fix_path()
import os  # noqa: E402
os.environ.setdefault("QT_LOGGING_RULES", "qt.gui.imageio.warning=false")  # libpng iCCP засмічує лог
config.load_dotenv()

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QIcon  # noqa: E402
from PyQt6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402


def _macos_name():
    """Щоб у меню macOS було "Xcod", а не "Python" (процес це python з venv)."""
    try:
        from Foundation import NSBundle
        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = "Xcod"
    except Exception:  # noqa: BLE001
        pass

SERVER = "xcod-app"


def main():
    _macos_name()
    app = QApplication(sys.argv)
    app.setApplicationName("Xcod")
    # курсор завжди звичайна стрілка: над полями, кнопками, списками й роздільником (ідея Антона)
    app.setOverrideCursor(Qt.CursorShape.ArrowCursor)
    icon = config.ROOT / "macos" / "icon.png"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))

    # одна копія: якщо вже відкрита, просто показати її
    sock = QLocalSocket()
    sock.connectToServer(SERVER)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.waitForBytesWritten(300)
        return 0
    QLocalServer.removeServer(SERVER)
    server = QLocalServer()
    server.listen(SERVER)

    from ui import Window
    w = Window()

    def raise_window():
        c = server.nextPendingConnection()
        if c:
            c.close()
        if w.isMinimized():  # showNormal() викинув би вікно з повного екрана
            w.showNormal()
        w.raise_(); w.activateWindow()

    server.newConnection.connect(raise_window)
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
