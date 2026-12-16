"""Що зараз на екрані: знімок або короткий запис вікна, локальне розпізнавання тексту, глобальні клавіші.

Щоб було дешево по токенах: текст з екрана розпізнає Apple Vision (локально, безкоштовно) і він іде
моделі текстом; картинка йде лише для кадрів з графіками чи схемами, обрізана й зменшена."""

import ctypes
import os
import re
import subprocess
import tempfile
import threading
import time

import numpy as np
from PyQt6.QtCore import QBuffer, QIODevice, QObject, QRect, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QGuiApplication, QImage, QPainter, QPen
from PyQt6.QtWidgets import QWidget

IMG_EDGE = 1024          # довша сторона картинки для моделі: підписи осей ще читаються
GRAB_EDGE = 1600         # для локального розпізнавання тексту беремо чіткіше
MAX_FRAMES = 12          # кадрів у записі (текстові нічого не коштують)
MAX_IMAGES = 4           # картинок у запиті
RECORD_SEC = 20
VISUAL_WORDS = re.compile(r"графік|рисун|схем|діаграм|зображ|малюн|намальов|кольор|крив|лінія|стовпч|осі\b|"
                          r"график|рисун|диаграм|chart|plot|graph|diagram|figure|picture|image", re.I)


# ---------------------------------------------------------------- дозвіл
def has_permission() -> bool:
    try:
        import Quartz
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:
        return True


def request_permission():
    try:
        import Quartz
        Quartz.CGRequestScreenCaptureAccess()
    except Exception:
        pass


# ---------------------------------------------------------------- що знімати
def target_window() -> tuple[int, QRect] | None:
    """Вікно, з яким працює користувач: найбільше видиме вікно активної програми (не Xcod).
    Якщо активний сам Xcod, то перше чуже вікно під ним."""
    import Quartz
    me = os.getpid()
    # список вікон іде спереду назад: власник першого чужого звичайного вікна і є активна програма
    info = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID)
    cands = []
    for order, w in enumerate(info or []):
        pid = w.get("kCGWindowOwnerPID")
        b = w.get("kCGWindowBounds") or {}
        if (pid == me or w.get("kCGWindowLayer", 1) != 0 or w.get("kCGWindowAlpha", 1) == 0
                or b.get("Width", 0) < 200 or b.get("Height", 0) < 150):
            continue
        rect = QRect(int(b["X"]), int(b["Y"]), int(b["Width"]), int(b["Height"]))
        cands.append((pid, order, rect, int(w["kCGWindowNumber"])))
    if not cands:
        return None
    front_pid = cands[0][0]
    best = max((c for c in cands if c[0] == front_pid), key=lambda c: c[2].width() * c[2].height())
    return best[3], best[2]


def window_at(rect: QRect) -> tuple[int, QRect] | None:
    """Чуже вікно, що лежить під центром області (найближче до користувача)."""
    import Quartz
    me, c = os.getpid(), rect.center()
    info = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID)
    for w in info or []:
        b = w.get("kCGWindowBounds") or {}
        r = QRect(int(b.get("X", 0)), int(b.get("Y", 0)), int(b.get("Width", 0)), int(b.get("Height", 0)))
        if w.get("kCGWindowOwnerPID") != me and w.get("kCGWindowLayer", 1) == 0 and r.contains(c):
            return int(w["kCGWindowNumber"]), r
    return None


def area_target(rect: QRect):
    """Область знімаємо з вікна під нею, тож вікно Xcod поверх неї в кадр не потрапляє."""
    win = window_at(rect)
    return ("area", win[0], win[1], rect) if win else ("rect", rect)


def grab(target) -> QImage | None:
    """target: ("window", id), ("area", id, рамка вікна, область) або ("rect", QRect у точках екрана)."""
    if target[0] == "area":
        _, wid, wrect, rect = target
        img = _grab_raw(("window", wid))
        if img is None:
            return None
        k = img.width() / max(1, wrect.width())  # Retina: пікселів на точку
        r = rect.intersected(wrect).translated(-wrect.topLeft())
        return _fit(img.copy(int(r.x() * k), int(r.y() * k), int(r.width() * k), int(r.height() * k)))
    img = _grab_raw(target)
    return _fit(img) if img is not None else None


def _fit(img: QImage) -> QImage:
    if max(img.width(), img.height()) > GRAB_EDGE:
        img = img.scaled(GRAB_EDGE, GRAB_EDGE, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    return img.convertToFormat(QImage.Format.Format_RGB32)


def _grab_raw(target) -> QImage | None:
    fd, path = tempfile.mkstemp(suffix=".png", prefix="xcod_")
    os.close(fd)
    try:
        cmd = ["/usr/sbin/screencapture", "-x", "-t", "png"]
        if target[0] == "window":
            cmd += ["-o", "-l", str(target[1])]
        else:
            r = target[1]
            cmd += ["-R", f"{r.x()},{r.y()},{r.width()},{r.height()}"]
        subprocess.run(cmd + [path], timeout=5, capture_output=True)
        img = QImage(path)
        return None if img.isNull() else img
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


# ---------------------------------------------------------------- аналіз кадру
def _gray(img: QImage) -> np.ndarray:
    g = img.convertToFormat(QImage.Format.Format_Grayscale8)
    ptr = g.constBits()
    ptr.setsize(g.bytesPerLine() * g.height())
    return np.frombuffer(ptr, np.uint8).reshape(g.height(), g.bytesPerLine())[:, :g.width()].astype(np.int16)


def thumb(img: QImage) -> np.ndarray:
    return _gray(img.scaled(64, 40, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))


def changed(a: np.ndarray, b: np.ndarray) -> bool:
    return float(np.abs(a - b).mean()) > 5.0  # ~2% яскравості в середньому


def ocr(img: QImage) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Рядки тексту згори вниз з рамками (x, y, w, h) у частках кадру, y від верху."""
    import Vision
    from Foundation import NSData, NSDictionary
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    data = bytes(buf.data())
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(0)  # accurate
    req.setUsesLanguageCorrection_(True)
    req.setRecognitionLanguages_(["uk-UA", "en-US", "ru-RU"])
    handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(NSData.dataWithBytes_length_(data, len(data)), NSDictionary.dictionary())
    ok, _ = handler.performRequests_error_([req], None)
    out = []
    for o in (req.results() or []) if ok else []:
        cand = o.topCandidates_(1)
        if not cand:
            continue
        bb = o.boundingBox()
        x, y, w, h = bb.origin.x, bb.origin.y, bb.size.width, bb.size.height
        out.append((str(cand[0].string()), (x, 1 - y - h, w, h)))
    out.sort(key=lambda t: (round(t[1][1] * 60), t[1][0]))  # рядками згори вниз, у рядку зліва направо
    return out


def content_box(gray: np.ndarray) -> tuple[int, int, int, int]:
    """Прямокутник без однотонних полів (білі краї слайда, сірі панелі)."""
    border = np.concatenate([gray[0], gray[-1], gray[:, 0], gray[:, -1]])
    bg = int(np.median(border))
    ink = np.abs(gray - bg) > 30
    rows, cols = np.where(ink.any(1))[0], np.where(ink.any(0))[0]
    if len(rows) == 0:
        return 0, 0, gray.shape[1], gray.shape[0]
    pad = 8
    x0, x1 = max(0, cols[0] - pad), min(gray.shape[1], cols[-1] + pad)
    y0, y1 = max(0, rows[0] - pad), min(gray.shape[0], rows[-1] + pad)
    return x0, y0, x1 - x0, y1 - y0


def graphic_share(gray: np.ndarray, lines) -> float:
    """Частка «чорнила» поза текстом: графіки, схеми, рисунки. У коду й документів майже нуль."""
    h, w = gray.shape
    border = np.concatenate([gray[0], gray[-1], gray[:, 0], gray[:, -1]])
    ink = np.abs(gray - int(np.median(border))) > 40
    for _, (x, y, bw, bh) in lines:
        ink[max(0, int((y - 0.01) * h)):int((y + bh + 0.01) * h), max(0, int((x - 0.01) * w)):int((x + bw + 0.01) * w)] = False
    total = ink.sum() + sum(bw * bh * w * h * 0.15 for _, (_, _, bw, bh) in lines)  # текст ≈ 15% чорнила в рамці
    return float(ink.sum() / total) if total else 0.0


def jpeg(img: QImage, quality: int = 80) -> bytes:
    if max(img.width(), img.height()) > IMG_EDGE:
        img = img.scaled(IMG_EDGE, IMG_EDGE, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "JPEG", quality)
    return bytes(buf.data())


def image_tokens(img_bytes: bytes) -> int:
    img = QImage.fromData(img_bytes)
    return int(img.width() * img.height() / 750)


def text_tokens(text: str) -> int:
    return int(len(text) / 2.1)  # кирилиця: ~2.1 символа на токен (як у context.py)


class Shot:
    """Підготовлене для моделі: текст з екрана і картинки (лише графічні кадри)."""

    def __init__(self, text: str, images: list[bytes], n_frames: int):
        self.text, self.images, self.n_frames = text, images, n_frames
        self.t = time.time()

    def tokens(self) -> int:
        return text_tokens(self.text) + sum(image_tokens(b) for b in self.images)

    def label(self) -> str:
        parts = [f"{self.n_frames} кадр" + ("" if self.n_frames == 1 else "и" if self.n_frames < 5 else "ів")]
        if self.images:
            parts.append(f"{len(self.images)} картин" + ("ка" if len(self.images) == 1 else "ки"))
        return "📷 " + ", ".join(parts) + f", ≈{self.tokens()} ток."


def prepare(frames: list[QImage], question: str = "", force_image: bool = False) -> Shot:
    """Графічні кадри (графік, схема) йдуть картинкою разом з розпізнаними підписами.
    Текстові кадри (код, документ) йдуть тим, що дешевше: розпізнаним текстом без рядків,
    які повторюються між кадрами (при прогортуванні це основна економія), або картинками."""
    visual_q = force_image or bool(VISUAL_WORDS.search(question or ""))
    seen, text_lines, items = set(), [], []  # items: (частка графіки, jpeg, графічний?)
    for img in frames:
        lines = ocr(img)
        gray = _gray(img)
        share = graphic_share(gray, lines)
        for line, _ in lines:
            k = re.sub(r"\W+", "", line.lower())
            if len(k) >= 2 and k not in seen:
                seen.add(k)
                text_lines.append(line)
        x, y, w, h = content_box(gray)
        items.append((share, jpeg(img.copy(x, y, w, h)), share > 0.35 or len(lines) < 3))
    text = "\n".join(text_lines)
    has_graphic = any(g for _, _, g in items)
    textual_cost = sum(image_tokens(b) for _, b, g in items if not g)
    if visual_q or (textual_cost and textual_cost < text_tokens(text) * 0.8):
        chosen = items  # картинками дешевше (або питають саме про вигляд)
        if not has_graphic or text_tokens(text) > 400:
            text = ""  # текст і так видно на картинках; короткі підписи графіків лишаємо (дешево й точно)
    else:
        chosen = [it for it in items if it[2]]
    if len(chosen) > MAX_IMAGES:  # найбільш графічні, але в порядку часу
        keep = sorted(sorted(range(len(chosen)), key=lambda i: -chosen[i][0])[:MAX_IMAGES])
        chosen = [chosen[i] for i in keep]
    return Shot(text, [b for _, b, _ in chosen], len(frames))


# ---------------------------------------------------------------- запис
class Recorder(threading.Thread):
    """Кадри раз на ~0.8 с, лише коли екран змінився."""

    def __init__(self, target, on_progress):
        super().__init__(daemon=True)
        self.target, self.on_progress = target, on_progress
        self.frames: list[QImage] = []
        self.stop_ev = threading.Event()
        self.t0 = time.time()

    def run(self):
        last = None
        while not self.stop_ev.is_set() and time.time() - self.t0 < RECORD_SEC and len(self.frames) < MAX_FRAMES:
            t = time.time()
            img = grab(self.target)
            if img is not None:
                th = thumb(img)
                if last is None or changed(th, last):
                    self.frames.append(img)
                    last = th
            self.on_progress(time.time() - self.t0, len(self.frames))
            self.stop_ev.wait(max(0.0, 0.8 - (time.time() - t)))

    def stop(self):
        self.stop_ev.set()


# ---------------------------------------------------------------- вибір області
class AreaPicker(QWidget):
    """Напівпрозоре вікно на весь екран під курсором: обвести мишкою, Esc скасовує."""
    picked = pyqtSignal(object)  # QRect у точках екрана або None

    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setCursor(Qt.CursorShape.CrossCursor)
        scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self.setGeometry(scr.geometry())
        self.a = self.b = None

    def show_over_everything(self):
        self.show()
        try:  # поверх повноекранних програм (Zoom на весь екран)
            import objc
            nsw = objc.objc_object(c_void_p=int(self.winId())).window()
            nsw.setLevel_(1000)
            nsw.setCollectionBehavior_((1 << 0) | (1 << 8))  # CanJoinAllSpaces | FullScreenAuxiliary
            nsw.setHidesOnDeactivate_(False)  # Qt.Tool це NSPanel: інакше ховається, поки активний Zoom
        except Exception:
            pass
        self.raise_()
        self.activateWindow()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 70))
        if self.a and self.b:
            r = QRect(self.a, self.b).normalized()
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            p.fillRect(r, Qt.GlobalColor.transparent)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            p.setPen(QPen(QColor("#0a84ff"), 2))
            p.drawRect(r)
        p.setPen(QColor("white"))
        p.drawText(20, 30, "Обведи область мишкою · Esc скасувати")

    def mousePressEvent(self, e):
        self.a = self.b = e.position().toPoint()
        self.update()

    def mouseMoveEvent(self, e):
        self.b = e.position().toPoint()
        self.update()

    def mouseReleaseEvent(self, e):
        self.b = e.position().toPoint()
        r = QRect(self.a, self.b).normalized()
        self.close()
        self.picked.emit(r.translated(self.geometry().topLeft()) if r.width() > 20 and r.height() > 20 else None)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.close()
            self.picked.emit(None)


# ---------------------------------------------------------------- глобальні клавіші (Carbon, без «Універсального доступу»)
class GlobalHotkeys(QObject):
    pressed = pyqtSignal(int)

    CMD, SHIFT, OPT, CTRL = 0x100, 0x200, 0x800, 0x1000

    def __init__(self):
        super().__init__()
        self.ok = False
        self._refs = []
        try:
            self.carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
            self._install()
            self.ok = True
        except Exception:
            self.ok = False

    @staticmethod
    def _fourcc(s: str) -> int:
        return int.from_bytes(s.encode(), "big")

    def _install(self):
        c = self.carbon

        class HotKeyID(ctypes.Structure):
            _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]

        class EventTypeSpec(ctypes.Structure):
            _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]

        self.HotKeyID = HotKeyID
        HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        c.GetApplicationEventTarget.restype = ctypes.c_void_p
        c.InstallEventHandler.argtypes = [ctypes.c_void_p, HANDLER, ctypes.c_uint32, ctypes.POINTER(EventTypeSpec),
                                          ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        c.GetEventParameter.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                        ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
        c.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, HotKeyID, ctypes.c_void_p,
                                          ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]

        def handler(_call, event, _data):
            hk = HotKeyID()
            c.GetEventParameter(event, self._fourcc("----"), self._fourcc("hkid"), None,
                                ctypes.sizeof(hk), None, ctypes.byref(hk))
            self.pressed.emit(hk.id)
            return 0

        self._handler = HANDLER(handler)  # тримати посилання, інакше збирач сміття прибере колбек
        spec = EventTypeSpec(self._fourcc("keyb"), 5)  # kEventHotKeyPressed
        ref = ctypes.c_void_p()
        err = c.InstallEventHandler(c.GetApplicationEventTarget(), self._handler, 1, ctypes.byref(spec), None,
                                    ctypes.byref(ref))
        if err:
            raise OSError(err)

    def register(self, hid: int, keycode: int, mods: int) -> bool:
        if not self.ok:
            return False
        ref = ctypes.c_void_p()
        err = self.carbon.RegisterEventHotKey(keycode, mods, self.HotKeyID(self._fourcc("Xcod"), hid),
                                              self.carbon.GetApplicationEventTarget(), 0, ctypes.byref(ref))
        if not err:
            self._refs.append(ref)
        return not err
