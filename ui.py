"""Вікно програми."""

import datetime as dt
import html
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from PyQt6.QtCore import QEvent, QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QKeySequence, QShortcut, QTextCursor
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QSplitter, QTextEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

import cleanup
import config
import llm
import context as ctx
import reading
import screen
from asr import LANGUAGES, WHISPER_MODELS, Whisper
from audio import MicSource, Segmenter, input_devices
from llm import MODES, SITUATIONS, ApiAnswerer, Events, Router, build_system
from window_state import WindowController

BIG_CONTEXT = 150_000  # токенів: більше вже помітно повільніше і їсть ліміт

STYLE = """
QWidget { font-family: "Helvetica Neue"; font-size: 13px; color: #1d1d1f; }
Window, QDialog { background: #f5f5f7; }
QTextEdit, QLineEdit, QTreeWidget { background: #ffffff; border: 1px solid #e1e1e6; border-radius: 10px; padding: 6px; }
QLineEdit:focus, QTextEdit:focus { border: 1px solid #0a84ff; }
QPushButton { background: #ffffff; border: 1px solid #d2d2d7; border-radius: 8px; padding: 5px 12px; }
QPushButton:hover { background: #ececf0; }
QPushButton#primary { background: #0a84ff; color: white; border: none; font-weight: 600; padding: 6px 16px; }
QPushButton#primary:hover { background: #0070e0; }
QPushButton#primary[listening="true"] { background: #ff453a; }
QPushButton:disabled, QPushButton#primary:disabled { background: #e5e5ea; color: #a1a1a6; border: none; }
QLabel#section { color: #6e6e73; font-size: 11px; font-weight: 600; margin-top: 1px; }
QLabel#muted { color: #6e6e73; font-size: 12px; }
QPushButton#icon { padding: 5px 0px; min-width: 34px; max-width: 34px; }
QPushButton#recording { padding: 5px 0px; min-width: 34px; max-width: 34px; background: #ff453a; color: white; border: none; }
QPushButton#icon:checked { background: #dfe9fb; border-color: #0a84ff; }
QTextEdit#answer { font-size: 19px; padding: 12px; border: 1px solid #d0e3ff; }
QSplitter::handle { background: transparent; height: 8px; }
"""


class Bus(QObject):
    event = pyqtSignal(str, str, str)   # джерело, partial/final, текст
    level = pyqtSignal(str, float)
    status = pyqtSignal(str)
    shot = pyqtSignal(int, object)       # покоління сесії, screen.Shot
    rec_progress = pyqtSignal(float, int)


class AnswerBus(QObject):
    """Окремий на кожен бекенд: відключили, і запізнілі відповіді старої сесії вже нікуди не потраплять."""
    status = pyqtSignal(str)
    answer_start = pyqtSignal(str)
    answer_delta = pyqtSignal(str)
    answer_done = pyqtSignal(str, str)
    limits = pyqtSignal(dict)


# ---------------------------------------------------------------- вибір контекстів
class ContextDialog(QDialog):
    def __init__(self, parent, settings: dict):
        super().__init__(parent)
        self.setWindowTitle("Xcod · контексти")
        self.setStyleSheet(STYLE)
        self.resize(640, 480)
        self.settings = settings
        self.external = list(settings["external_folders"])
        self.hidden = list(settings.get("hidden_folders", []))
        v = QVBoxLayout(self)
        v.addWidget(QLabel("Галочками вибери папки й файли, які модель бачитиме. Менше контексту = швидше і менше ліміту."))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Папка / файл", "≈ токенів"])
        self.tree.setColumnWidth(0, 470)
        self.tree.itemChanged.connect(self._update_total)
        v.addWidget(self.tree, 1)
        self.total = QLabel()
        v.addWidget(self.total)
        row = QHBoxLayout()
        add = QPushButton("Додати папку…"); add.clicked.connect(self._add)
        self.rem = QPushButton("Прибрати з Xcod"); self.rem.clicked.connect(self._remove)
        self.rem.setToolTip("Папка зникне зі списку, файли на диску лишаться")
        dele = QPushButton("Видалити в Кошик…"); dele.clicked.connect(self._delete)
        dele.setToolTip("Перемістити саму папку з файлами в Кошик (можна відновити)")
        opn = QPushButton("Відкрити context/ у Finder")
        opn.clicked.connect(lambda: subprocess.run(["open", str(config.CONTEXT_DIR)]))
        for b in (add, self.rem, dele, opn):
            row.addWidget(b)
        v.addLayout(row)
        self.show_hidden = QCheckBox("показати прибрані")
        self.show_hidden.toggled.connect(lambda _: (self._collect(), self._populate()))
        v.addWidget(self.show_hidden)
        self.tree.currentItemChanged.connect(lambda *_: self._update_rem())
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept); bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.selected = set(settings["contexts"])
        self.excluded = set(settings["excluded_files"])
        self._populate()

    def _populate(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        for f in ctx.list_folders(self.external):
            hid = f.key in self.hidden
            if hid and not self.show_hidden.isChecked():
                continue
            icon = "🙈 " if hid else ("📁 " if not f.external else "🔗 ")
            top = QTreeWidgetItem([icon + f.name + ("  (прибрана)" if hid else ""), ""])
            if hid:
                top.setData(0, Qt.ItemDataRole.UserRole, ("hidden", f.key))
                self.tree.addTopLevelItem(top)
                continue
            top.setData(0, Qt.ItemDataRole.UserRole, ("folder", f.key))
            top.setFlags(top.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
            for p in f.files:
                tok = ctx.est_tokens(len(ctx.read_file(p)))
                it = QTreeWidgetItem([str(p.relative_to(f.path)), f"{tok:,}".replace(",", " ")])
                it.setData(0, Qt.ItemDataRole.UserRole, ("file", str(p), tok))
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                on = f.key in self.selected and str(p) not in self.excluded
                it.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
                top.addChild(it)
            if not f.files:
                top.setCheckState(0, Qt.CheckState.Checked if f.key in self.selected else Qt.CheckState.Unchecked)
            self.tree.addTopLevelItem(top)
            top.setExpanded(f.key in self.selected)
        self.tree.blockSignals(False)
        self._update_total()

    def _update_total(self, *_):
        tok = files = 0
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            sub = 0
            for j in range(top.childCount()):
                c = top.child(j)
                if c.checkState(0) == Qt.CheckState.Checked:
                    sub += c.data(0, Qt.ItemDataRole.UserRole)[2]
                    files += 1
            top.setText(1, f"{sub:,}".replace(",", " ") if sub else "")
            tok += sub
        warn = "  ⚠ великий контекст: відповіді повільніші, ліміт іде швидше" if tok > BIG_CONTEXT else ""
        self.total.setText(f"Вибрано файлів: {files}, ≈ {tok:,} токенів на кожен запит (з кешу){warn}".replace(",", " "))

    def _add(self):
        opts = QFileDialog.Option.ShowDirsOnly
        if self.settings.get("on_top"):  # системна панель не стає «поверх» і губиться за вікном
            opts |= QFileDialog.Option.DontUseNativeDialog
        d = QFileDialog.getExistingDirectory(self, "Папка з контекстом", str(Path.home()), opts)
        if not d:
            return
        d = config.norm_path(d)
        self._collect()
        if d.startswith(str(config.CONTEXT_DIR.resolve()) + "/"):
            d = Path(d).relative_to(config.CONTEXT_DIR.resolve()).parts[0]  # вона й так у context/
        elif d not in self.external:
            self.external.append(d)
        if d in self.hidden:
            self.hidden.remove(d)  # була прибрана: повертаємо
        self.selected.add(d)
        self._populate()
        for i in range(self.tree.topLevelItemCount()):  # показати й виділити додану
            top = self.tree.topLevelItem(i)
            if top.data(0, Qt.ItemDataRole.UserRole)[1] == d:
                self.tree.setCurrentItem(top); top.setExpanded(True)
                break

    def _current_folder(self):
        it = self.tree.currentItem()
        while it and it.parent():
            it = it.parent()
        if not it:
            self.total.setText("Спершу клацни на папку в списку.")
            return None, None
        kind, key = it.data(0, Qt.ItemDataRole.UserRole)[:2]
        return kind, key

    def _update_rem(self):
        it = self.tree.currentItem()
        while it and it.parent():
            it = it.parent()
        hid = bool(it) and it.data(0, Qt.ItemDataRole.UserRole)[0] == "hidden"
        self.rem.setText("Повернути в Xcod" if hid else "Прибрати з Xcod")

    def _remove(self):
        """Прибрати зі списку Xcod (файли на диску не чіпаються) або повернути прибрану."""
        kind, key = self._current_folder()
        if not key:
            return
        self._collect()
        if kind == "hidden":
            self.hidden.remove(key)
        elif Path(key).is_absolute():
            self.external.remove(key)  # додана ззовні: просто забути шлях
        else:
            self.hidden.append(key)  # з context/: сховати, папка лишається на диску
        self.selected.discard(key)
        self._populate()

    def _delete(self):
        """Перемістити саму папку в Кошик."""
        kind, key = self._current_folder()
        if not key:
            return
        outside = Path(key).is_absolute()
        path = Path(key) if outside else config.CONTEXT_DIR / key
        where = "Це твоя папка поза Xcod, з усіма файлами в ній." if outside else "Її файли теж підуть у Кошик."
        ans = QMessageBox.question(self, "Xcod", f"Перемістити папку «{path.name}» у Кошик?\n{where}\nЇї можна буде відновити з Кошика.")
        if ans != QMessageBox.StandardButton.Yes:
            return
        from Foundation import NSURL, NSFileManager
        ok, _, err = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(
            NSURL.fileURLWithPath_(str(path)), None, None)
        if not ok:
            QMessageBox.warning(self, "Xcod", f"Не вдалося: {err}")
            return
        self._collect()
        for lst in (self.external, self.hidden):
            if key in lst:
                lst.remove(key)
        self.selected.discard(key)
        self._populate()

    def _collect(self):
        sel, exc = set(), set()
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            key = top.data(0, Qt.ItemDataRole.UserRole)[1]
            if top.checkState(0) != Qt.CheckState.Unchecked:
                sel.add(key)
                for j in range(top.childCount()):
                    c = top.child(j)
                    if c.checkState(0) != Qt.CheckState.Checked:
                        exc.add(c.data(0, Qt.ItemDataRole.UserRole)[1])
        self.selected, self.excluded = sel, exc

    def result_settings(self):
        self._collect()
        return sorted(self.selected), sorted(self.excluded), self.external, self.hidden


# ---------------------------------------------------------------- головне вікно
class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.s = config.load_settings()
        self.bus = Bus()
        self.lines: list[str] = []            # уся почута розмова (без нашого читання)
        self.shooting = False                 # знімок чи кадри запису ще обробляються
        self.spec_shown = False               # рання здогадка справді показана (не відкинута і не SKIP)
        self.last_line_t = 0.0                # коли почули останню репліку
        self.pending: list[str] = []          # почуте, на що ще не відповідали
        self.lock = threading.Lock()
        self.past: list[tuple[str, str]] = []  # (питання, відповідь) для історії
        self.cur_q, self.cur_a, self.read_upto = "", "", -1
        self.spec_text, self.spec_words, self.spec_count = "", 0, 0
        self.limits_info: dict = {}
        self.shot = None                       # кадри з екрана, що чекають на питання
        self.recorder = None
        self.area = None                       # вибрана область екрана (QRect) або None

        self.asr = Whisper()
        self.asr.key = self.s["whisper"] if self.s["whisper"] in WHISPER_MODELS else "turbo"
        self.asr.language = self.s["language"]
        self.asr.use_vocab = self.s["vocab"]
        self.epoch = 0                         # росте при очищенні даних: відсікає запізнілі знімки
        self._picker = None
        self.answerer, self.answer_bus = None, None
        self._old_buses = []                   # не знищувати: потік старого бекенда ще може в них писати
        self.seg = Segmenter("mic", self.asr, self.bus.event.emit, self.bus.level.emit, self.bus.status.emit)
        self.seg.partials = self.s["early"]
        self.mic = MicSource(self.seg)
        self.listening = False

        self._build()
        self._make_answerer()
        self.bus.event.connect(self._on_event)
        self.bus.level.connect(lambda _src, p: self.level.setText("●" if p > 0.5 else "○"))
        self.bus.status.connect(self.status.setText)
        self.bus.shot.connect(self._shot_ready)
        self.bus.rec_progress.connect(lambda sec, n: self.status.setText(
            f"⏺ запис {sec:.0f} с · {n} кадр(ів) · ⌃⌥R або «Стоп», щоб відповісти"))
        self.windows = WindowController(self, lambda: self.top.isChecked(), lambda: self.hide_capture.isChecked())
        self.windows.restore(self.s.get("geometry"))
        self._apply_context()
        threading.Thread(target=self._warmup, daemon=True).start()

    def _make_answerer(self):
        if self.answerer is not None:
            old = self.answer_bus
            for sig in (old.status, old.answer_start, old.answer_delta, old.answer_done, old.limits):
                sig.disconnect()
            self._old_buses.append(old)
            self.answerer.close()
        b = self.answer_bus = AnswerBus()
        b.status.connect(self.status.setText)
        b.answer_start.connect(self._answer_start)
        b.answer_delta.connect(self._answer_delta)
        b.answer_done.connect(self._answer_done)
        b.limits.connect(self._show_limits)
        ev = Events(b.answer_start.emit, b.answer_delta.emit, b.answer_done.emit, b.status.emit, b.limits.emit)
        self.answerer = ApiAnswerer(ev) if os.environ.get("ANTHROPIC_API_KEY") else Router(ev)

    # ---------- очищення даних (окрема дія)
    def wipe_data(self, daily_logs: bool = False) -> int:
        """Розмова, черга запитів, кадри, тимчасові файли; журнали лише на прохання. Слухання не зупиняє."""
        self.epoch += 1
        if self.recorder is not None:
            self.recorder.stop()
            self.recorder = None
            self.rec_btn.setText("⏺ Запис"); self.rec_btn.setObjectName(""); self._repolish(self.rec_btn)
        self.shot, self.shooting = None, False
        with self.lock:
            self.lines.clear(); self.pending.clear()
        self.past.clear()
        self.cur_q, self.cur_a, self.read_upto = "", "", -1
        self.spec_text, self.spec_words, self.spec_count, self.spec_shown = "", 0, 0, False
        self.last_line_t = 0.0
        self.transcript.clear(); self.answer.clear(); self.history.clear(); self.input.clear(); self._set_partial("")
        n = cleanup.purge(config.ROOT, config.LOG_DIR, daily_logs)
        self._make_answerer()
        self._apply_context()
        self.status.setText(f"очищено, видалено файлів: {n}")
        return n

    def _ask_wipe(self):
        box = QMessageBox(QMessageBox.Icon.Warning, "Xcod",
                          "Стерти розмову, чергу запитів, кадри екрана й тимчасові файли?\n"
                          "Це не відновити.", parent=self)
        keep = box.addButton("Стерти, журнали лишити", QMessageBox.ButtonRole.AcceptRole)
        everything = box.addButton("Стерти разом із журналами", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(box.addButton("Скасувати", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        if box.clickedButton() in (keep, everything):
            self.wipe_data(box.clickedButton() is everything)

    # ---------- побудова інтерфейсу
    def _combo(self, items: dict, current, on_change):
        c = QComboBox()
        for key, title in items.items():
            c.addItem(title, key)
        i = c.findData(current)
        c.setCurrentIndex(max(i, 0))
        c.currentIndexChanged.connect(lambda _: on_change(c.currentData()))
        return c

    def _check(self, title, key, tip=""):
        b = QCheckBox(title)
        b.setChecked(bool(self.s[key]))
        b.setToolTip(tip)
        b.toggled.connect(lambda on: self._set(key, on))
        return b

    def _build(self):
        self.setWindowTitle("Xcod")
        self.setObjectName("Window")
        self.setStyleSheet(STYLE)
        self.resize(640, 760)
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 6, 10, 6); v.setSpacing(4)

        self.ctx_btn = QPushButton("Контексти…")
        self.ctx_btn.clicked.connect(self._choose_contexts)
        self.device = QComboBox()
        for name, idx in input_devices():
            self.device.addItem(name, idx)
        if self.s["device"] is not None:
            self.device.setCurrentIndex(max(self.device.findText(self.s["device"]), 0))
        self.device.currentTextChanged.connect(lambda t: self._set("device", t))
        self.situation = self._combo({k: v[0] for k, v in SITUATIONS.items()}, self.s.get("situation", "general"),
                                     self._set_situation)
        self.model = self._combo(MODES, self.s["model"] if self.s["model"] in MODES else "mix",
                                 lambda k: (self._set("model", k), self.answerer.configure(model=k)))
        self.quality = self._combo({"low": "швидко", "medium": "ретельніше"}, self.s["quality"],
                                   lambda k: (self._set("quality", k), self.answerer.configure(effort=k)))
        self.lang = self._combo(LANGUAGES, self.s["language"],
                                lambda k: (self._set("language", k), setattr(self.asr, "language", k)))
        self.wmodel = self._combo({k: v[0] for k, v in WHISPER_MODELS.items()}, self.asr.key, self._set_whisper)
        self.gear = QPushButton("⚙"); self.gear.setCheckable(True); self.gear.setObjectName("icon")
        self.gear.setToolTip("Налаштування: контексти, ситуація, модель, мікрофон, мова, whisper")

        self.wipe_btn = QPushButton("Очистити дані…")
        self.wipe_btn.setToolTip("Стерти розмову, кадри екрана й тимчасові файли (спитає підтвердження)")
        self.wipe_btn.clicked.connect(self._ask_wipe)

        r3 = QHBoxLayout(); r3.setSpacing(6)
        self.btn = QPushButton("▶ Слухати"); self.btn.setObjectName("primary"); self.btn.clicked.connect(self._toggle)
        ans = QPushButton("Відповісти (⌘↩)"); ans.clicked.connect(self._send_input)
        clr = QPushButton("Очистити"); clr.clicked.connect(self._clear)
        self.auto = self._check("авто", "auto", "Відповідати самому, щойно фраза закінчилась")
        self.early = self._check("раніше", "early", "Відповідати ще поки питання звучить (більше запитів)")
        self.early.toggled.connect(lambda on: setattr(self.seg, "partials", on))
        self.vocab = self._check("словник", "vocab", "Підказувати whisper терміни з контексту (PuLP, ResNet...)")
        self.vocab.toggled.connect(lambda on: setattr(self.asr, "use_vocab", on))
        self.top = self._check("поверх", "on_top")
        self.top.toggled.connect(self._set_on_top)
        self.hide_capture = self._check("не в демці", "hide_capture",
                                        "Вікно видно тобі, але не видно в демонстрації екрана, записі й знімках")
        self.hide_capture.toggled.connect(lambda _on: self.windows.apply_capture())
        self.level = QLabel("○")
        smaller = QPushButton("A−"); smaller.setToolTip("Менший шрифт відповіді (⌘−)")
        bigger = QPushButton("A+"); bigger.setToolTip("Більший шрифт відповіді (⌘+)")
        for b, d in ((smaller, -2), (bigger, 2)):
            b.setFixedWidth(46); b.setStyleSheet("padding: 5px 0px;"); b.clicked.connect(lambda _=False, d=d: self._font_step(d))
        for keys, d in (("Ctrl+-", -2), ("Ctrl+=", 2), ("Ctrl++", 2)):
            QShortcut(QKeySequence(keys), self, activated=lambda d=d: self._font_step(d))
        for w in (self.btn, ans, clr, self.auto, self.early, smaller, bigger, self.gear, self.level):
            r3.addWidget(w)
        v.addLayout(r3)

        r4 = QHBoxLayout(); r4.setSpacing(6)
        snap = QPushButton("📷 Знімок"); snap.clicked.connect(self._snap)
        snap.setToolTip("Знімок вікна, з яким ти працюєш: відповідь врахує, що на екрані")
        self.rec_btn = QPushButton("⏺ Запис"); self.rec_btn.clicked.connect(self._toggle_record)
        self.rec_btn.setToolTip("Знімати вікно, поки гортаєш (до 20 с); повторне натискання зупиняє і відповідає")
        area = QPushButton("▭ Область"); area.clicked.connect(self._pick_area)
        area.setToolTip("Обвести частину екрана: знімок і запис братимуть лише її (дешевше й точніше)")
        self.keys_hint = QLabel(); self.keys_hint.setObjectName("muted")
        self.hide_btn = QPushButton("Сховати"); self.hide_btn.clicked.connect(self._hide_window)
        for w in (snap, self.rec_btn, area, self.hide_btn, self.keys_hint):
            r4.addWidget(w)
        r4.addStretch(1)
        v.addLayout(r4)

        # налаштування, що задаються до розмови: сховані під ⚙
        self.settings_box = QWidget()
        sv = QVBoxLayout(self.settings_box); sv.setContentsMargins(0, 2, 0, 2); sv.setSpacing(4)
        for row_ws in ((self.ctx_btn, self.situation, self.model),
                       (self.device, self.quality, self.lang, self.wmodel),
                       (self.vocab, self.top, self.hide_capture, self.wipe_btn)):
            hl = QHBoxLayout(); hl.setSpacing(6)
            for w in row_ws:
                hl.addWidget(w)
            if self.wipe_btn in row_ws:
                hl.addStretch(1)
            sv.addLayout(hl)
        v.addWidget(self.settings_box)
        self.gear.toggled.connect(lambda on: (self.settings_box.setVisible(on), self._set("show_settings", on)))
        self.gear.setChecked(bool(self.s.get("show_settings", False)))
        self.settings_box.setVisible(self.gear.isChecked())

        self.transcript = QTextEdit(readOnly=True)
        self.transcript.setMaximumHeight(80)
        self.transcript.setFont(QFont("Menlo", 11))
        self.partial = QLabel()
        self.partial.setStyleSheet("color:#888")
        self.partial.setWordWrap(True)
        self.partial.hide()
        v.addWidget(_section("ЧУЮ")); v.addWidget(self.transcript); v.addWidget(self.partial)

        self.input = QLineEdit()
        self.input.setPlaceholderText("Допиши питання чи уточнення і натисни Enter (порожній Enter = відповісти на почуте)")
        self.input.returnPressed.connect(self._send_input)
        v.addWidget(self.input)

        self.answer = QTextEdit(readOnly=True)
        self.answer.setObjectName("answer")
        self.history = QTextEdit(readOnly=True)
        self.history.setFont(QFont("Helvetica Neue", 13))
        self.history.setPlaceholderText("Тут будуть попередні відповіді, найновіші зверху")
        top, bottom = QWidget(), QWidget()
        tl, bl = QVBoxLayout(top), QVBoxLayout(bottom)
        for l in (tl, bl):
            l.setContentsMargins(0, 0, 0, 0); l.setSpacing(2)
        tl.addWidget(_section("ВІДПОВІДЬ ЗАРАЗ  ·  прочитане сіріє")); tl.addWidget(self.answer)
        bl.addWidget(_section("ПОПЕРЕДНІ")); bl.addWidget(self.history)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(top); split.addWidget(bottom)
        split.setSizes([400, 200])
        v.addWidget(split, 1)
        self._font_step(0)

        self.ctx_label = QLabel(); self.ctx_label.setWordWrap(True)
        self.limit_label = QLabel("")
        self.status = QLabel("завантажую розпізнавання...")
        for w in (self.ctx_label, self.limit_label, self.status):
            w.setObjectName("muted")
        v.addWidget(self.ctx_label)
        foot = QHBoxLayout(); foot.addWidget(self.status, 1); foot.addWidget(self.limit_label)
        v.addLayout(foot)

        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self._send_input)
        QShortcut(QKeySequence("Ctrl+L"), self, activated=self._clear)
        # без іконки в Dock («поверх») у Xcod немає меню, тож ⌘Q окремо
        QShortcut(QKeySequence(QKeySequence.StandardKey.Quit), self, activated=QApplication.quit)
        QShortcut(QKeySequence("Ctrl+Shift+C"), self, activated=self._copy_code)
        # знімок / запис / область: глобально ⌃⌥S / ⌃⌥R / ⌃⌥A (працюють і коли активний Zoom чи браузер)
        self.hotkeys = screen.GlobalHotkeys()
        acts = {1: self._snap, 2: self._toggle_record, 3: self._pick_area}
        ok = all(self.hotkeys.register(i, key, screen.GlobalHotkeys.CTRL | screen.GlobalHotkeys.OPT)
                 for i, key in ((1, 1), (2, 15), (3, 0)))  # S, R, A
        acts[4] = self._copy_code
        if self.hotkeys.register(4, 8, screen.GlobalHotkeys.CTRL | screen.GlobalHotkeys.OPT):  # ⌃⌥C: код у буфер
            self._copy_keys = "⌃⌥C"
        else:
            self._copy_keys = "⌘⇧C"
        # ⌃⌥H: сховати / повернути. Без глобальної клавіші сховане вікно нічим повернути, тож кнопка вимкнена
        if self.hotkeys.register(5, 4, screen.GlobalHotkeys.CTRL | screen.GlobalHotkeys.OPT):
            acts[5] = lambda: self.windows.toggle_hidden()
            self.hide_btn.setToolTip("Сховати вікно, програма працює далі; повернути: ⌃⌥H")
        else:
            self.hide_btn.setEnabled(False)
            self.hide_btn.setToolTip("Клавіша ⌃⌥H зайнята іншою програмою")
        self.hotkeys.pressed.connect(lambda i: acts.get(i, lambda: None)())
        if not ok:  # запасний варіант: лише коли вікно Xcod активне
            for keys, fn in (("Ctrl+Shift+S", self._snap), ("Ctrl+Shift+R", self._toggle_record),
                             ("Ctrl+Shift+A", self._pick_area)):
                QShortcut(QKeySequence(keys), self, activated=fn)
        keys = ("⌃⌥S", "⌃⌥R", "⌃⌥A") if ok else ("⌘⇧S", "⌘⇧R", "⌘⇧A")
        self.keys_hint.setText(f"{keys[0]} знімок · {keys[1]} запис · {keys[2]} область")
        for b, k, tip in ((snap, keys[0], "Знімок вікна, з яким ти працюєш: відповідь врахує, що на екрані"),
                          (self.rec_btn, keys[1], "Запис, поки гортаєш (до 20 с); повторне натискання зупиняє і відповідає"),
                          (area, keys[2], "Обвести частину екрана: знімок і запис братимуть лише її")):
            b.setToolTip(f"{tip} ({k})")

    # ---------- екран
    def _screen_target(self):
        if self.area is not None:
            return screen.area_target(self.area)
        t = screen.target_window()
        if not t:
            return None
        # вікно не перекрите Xcod: знімаємо його ділянку екрана як є (так видно все, що бачиш ти,
        # навіть якщо програма малює сторінку кількома вікнами, як Chrome на повному екрані)
        if self.isMinimized() or not self.isVisible() or self.windows.hidden or not self.frameGeometry().intersects(t[1]):
            return ("rect", t[1])
        return ("window", t[0])

    def _hide_window(self):
        if not self.windows.hide_window():
            self.status.setText("Вікно не сховано: спершу вийди з повного екрана")

    def _screen_ok(self) -> bool:
        if screen.has_permission():
            return True
        screen.request_permission()
        self.status.setText("Дозволь Xcod запис екрана: Системні параметри → Конфіденційність і безпека → "
                            "Запис екрана, потім перезапусти Xcod")
        return False

    def _heard_question(self) -> str:
        with self.lock:
            return " ".join(self.pending or self.lines[-2:])

    def _snap(self):
        if self.recorder is not None:
            return self._toggle_record()
        if not self._screen_ok():
            return
        target = self._screen_target()
        if target is None:
            self.status.setText("не знайшов вікна для знімка")
            return
        self.status.setText("📷 знімаю...")
        self.shooting = True
        q = self._heard_question()
        epoch = self.epoch

        def work():
            shot = None
            try:
                img = screen.grab(target)
                shot = screen.prepare([img], q) if img is not None else None
                self._keep_frames(epoch, [img] if img is not None else [], shot)
            except Exception:  # noqa: BLE001  (без цього shooting лишився б True назавжди)
                shot = None
            finally:
                self.bus.shot.emit(epoch, shot)
        threading.Thread(target=work, daemon=True).start()

    def _keep_frames(self, epoch, frames, shot):
        if epoch == self.epoch:
            _save_last_shot(frames, shot)

    def _toggle_record(self):
        if self.recorder is not None:
            rec, self.recorder = self.recorder, None
            self.rec_btn.setText("⏺ Запис"); self.rec_btn.setObjectName(""); self._repolish(self.rec_btn)
            self.status.setText("📷 обробляю кадри...")
            self.shooting = True
            q = self._heard_question()
            epoch = self.epoch

            def work():
                shot = None
                try:
                    rec.stop(); rec.join()
                    shot = screen.prepare(rec.frames, q) if rec.frames else None
                    self._keep_frames(epoch, rec.frames, shot)
                except Exception:  # noqa: BLE001
                    shot = None
                finally:
                    self.bus.shot.emit(epoch, shot)
            threading.Thread(target=work, daemon=True).start()
            return
        if not self._screen_ok():
            return
        target = self._screen_target()
        if target is None:
            self.status.setText("не знайшов вікна для запису")
            return
        self.recorder = screen.Recorder(target, self.bus.rec_progress.emit)
        self.rec_btn.setText("⏹ Стоп"); self.rec_btn.setObjectName("primary"); self._repolish(self.rec_btn)
        self.recorder.start()
        QTimer.singleShot(int(screen.RECORD_SEC * 1000) + 300,
                          lambda r=self.recorder: self._toggle_record() if self.recorder is r else None)

    def _pick_area(self):
        if self.area is not None:
            self.area = None
            self.status.setText("▭ область скинута: знімаю все вікно")
            return
        if not self._screen_ok():
            return
        if self._picker is not None:
            return  # друге натискання, поки область ще обводять
        self._picker = screen.AreaPicker()
        self._picker.picked.connect(self._area_picked)
        self._picker.show_over_everything()

    def _area_picked(self, rect):
        self._picker = None
        self.area = rect
        self.status.setText("▭ область вибрана: знімок і запис беруть лише її (⌃⌥A ще раз, щоб скинути)"
                            if rect else "область не вибрана")

    def _capturing(self) -> bool:
        return self.recorder is not None or self.shooting

    def _shot_ready(self, epoch, shot):
        if epoch != self.epoch:
            return
        self.shooting = False
        if shot is None:
            self.status.setText("знімок не вдався (перевір дозвіл на запис екрана)")
            if self.pending and self.auto.isChecked():
                self._fire(False)  # питання, що чекало на кадри, все одно треба відповісти
            return
        self.shot = shot
        self.status.setText(f"{shot.label()} · відповідаю")
        self._fire(True)

    def _take_shot(self):
        shot, self.shot = self.shot, None
        if shot is not None and time.time() - shot.t > 60:
            return None
        return shot

    @staticmethod
    def _repolish(w):
        w.style().unpolish(w); w.style().polish(w)

    def _restyle_btn(self):
        self.btn.setProperty("listening", "true" if self.listening else "false")
        self.btn.style().unpolish(self.btn); self.btn.style().polish(self.btn)

    # ---------- налаштування
    def _set(self, key, value):
        self.s[key] = value
        config.save_settings(self.s)

    def _set_situation(self, key):
        self._set("situation", key)
        # англійська співбесіда: питання англійською, тож і розпізнавання англійське
        if key == "english" and self.lang.currentData() != "en":
            self.lang.setCurrentIndex(self.lang.findData("en"))
        elif key != "english" and self.lang.currentData() == "en":
            self.lang.setCurrentIndex(self.lang.findData("uk"))
        self._apply_context()

    def _font_step(self, delta: int):
        """Розмір шрифту відповіді (і пропорційно попередніх), зберігається між запусками."""
        size = max(12, min(40, int(self.s.get("font_size", 19)) + delta))
        if delta:
            self._set("font_size", size)
        self.answer.setStyleSheet(f"font-size: {size}px;")
        self.history.setFont(QFont("Helvetica Neue", max(11, size - 6)))
        if delta:
            self._render_answer(); self._render_history()

    def _set_on_top(self, on):
        self.windows.apply()
        self.raise_()
        self.activateWindow()  # зміна типу застосунку (accessory/звичайний) знімає фокус

    def showEvent(self, e):
        super().showEvent(e)
        if hasattr(self, "windows"):
            self.windows.schedule()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.Type.WindowStateChange and hasattr(self, "windows"):
            self.windows.schedule()

    def _set_whisper(self, key):
        self._set("whisper", key)
        self.asr.key = key
        self.status.setText("завантажую розпізнавання...")
        threading.Thread(target=self._warmup, daemon=True).start()

    def _warmup(self):
        try:
            self.asr.warmup()
            self.bus.status.emit("готово, натисни ▶ Слухати")
        except Exception as e:  # noqa: BLE001
            self.bus.status.emit(f"розпізнавання не завантажилось: {e}")

    # ---------- контексти
    def _choose_contexts(self):
        d = ContextDialog(self, self.s)
        if d.exec():
            sel, exc, ext, hid = d.result_settings()
            self.s.update(contexts=sel, excluded_files=exc, external_folders=ext, hidden_folders=hid)
            config.save_settings(self.s)
            self._apply_context()

    def _apply_context(self):
        folders = ctx.list_folders(self.s["external_folders"])
        keys = {f.key for f in folders}
        selected = set(self.s["contexts"]) & keys
        text, n_files, tok = ctx.build_context(folders, selected, set(self.s["excluded_files"]))
        self.asr.terms = ctx.extract_terms(text)
        names = [f.path.name for f in folders if f.key in selected]
        self.ctx_btn.setText(f"Контексти… ({len(names)})")
        if names:
            warn = " ⚠ великий" if tok > BIG_CONTEXT else ""
            self.ctx_label.setText(f"Контекст: {', '.join(names)}, файлів {n_files}, ≈{tok:,} ток.{warn}".replace(",", " ")
                                   + (f" · словник: {len(self.asr.terms)} термінів" if self.asr.terms else ""))
        else:
            self.ctx_label.setText("Контекст не вибрано: відповіді лише з загальних знань (кнопка «Контексти…»)")

        self.answerer.configure(model=self.s["model"], effort=self.s["quality"],
                                system=build_system(text, self.s.get("situation", "general")))

    # ---------- слухання
    def _toggle(self):
        if self.listening:
            self.mic.stop()
            self.listening = False
            self.btn.setText("▶ Слухати")
            self._restyle_btn()
            self.status.setText("пауза")
            return
        try:
            self.mic.start(self.device.currentData())
        except Exception as e:  # noqa: BLE001
            self.status.setText(f"мікрофон не відкрився: {e}")
            return
        self.listening = True
        self.btn.setText("■ Стоп")
        self._restyle_btn()
        self.status.setText("слухаю")

    def _clear(self):
        with self.lock:
            self.lines.clear(); self.pending.clear()
        self.past.clear()
        self.cur_q, self.cur_a, self.read_upto = "", "", -1
        self.transcript.clear(); self.answer.clear(); self.history.clear(); self._set_partial("")
        threading.Thread(target=self.answerer.restart, daemon=True).start()

    def _answers_for_reading(self) -> list[str]:
        # читають лише основну частину (без перекладу після ---)
        return [_main_part(self.cur_a)] + [_main_part(a) for _, a in self.past[-3:][::-1]]

    def _check_reading(self, text: str) -> bool:
        hit = reading.detect(text, self._answers_for_reading(), self.read_upto)
        if hit is None:
            return False
        k, upto = hit
        # фраза з "?" це скоріше уточнення співрозмовника словами з відповіді; читанням вважаємо її, лише якщо
        # вона просуває читання поточної відповіді вперед (whisper іноді ставить "?" і на прочитаному шматку)
        if text.rstrip().endswith("?") and not (k == 0 and upto > self.read_upto):
            return False
        if k == 0 and upto > self.read_upto:
            self.read_upto = upto
            self._render_answer()
        return True

    def _on_event(self, src: str, kind: str, text: str):
        if kind in ("partial", "pause"):
            if self._check_reading(text):
                self._set_partial("… (читаєш відповідь)")
                return
            self._set_partial("… " + text)
            words = len(text.split())
            # після справжньої паузи фраза зі знаком питання, найімовірніше, вже повне питання: відповідаємо одразу
            asked = (kind == "pause" and text.rstrip().endswith("?") and words >= 3
                     and not _same(text, self.spec_text))
            grew = kind == "partial" and words >= 5 and words - self.spec_words >= 4 and self.spec_count < 3
            if self.auto.isChecked() and self.early.isChecked() and (asked or grew) and not self._capturing():
                with self.lock:
                    prev = " ".join(self.pending)
                if self.answerer.ask((prev + " " + text).strip(), partial=True, history=self._history()):
                    self.spec_text, self.spec_words = text, words
                    self.spec_count += 1
                    self.spec_shown = False  # стане True, коли здогадка справді почне показуватись
                    self.status.setText("думаю (питання ще звучить)...")
            return

        # кінець фрази
        self._set_partial("")
        spec = self.spec_text
        self.spec_text, self.spec_words, self.spec_count = "", 0, 0
        if self._check_reading(text):
            self._append_transcript(f'<span style="color:#aaa">(читаю) {html.escape(text)}</span>')
            return
        with self.lock:
            self.lines.append(text)
            self.pending.append(text)
            self.last_line_t = time.time()
        self._append_transcript(html.escape(text))
        if not self.auto.isChecked():
            return
        if spec and self.spec_shown and _same(spec, text):
            # рання відповідь уже була саме на цей текст. У міксі її дав Haiku: остаточну дає Sonnet,
            # якщо ти ще не почав її читати (інакше текст підмінився б під очима)
            if not (getattr(self.answerer, "last_partial_fast", False) and self.read_upto < 2):
                with self.lock:
                    self.pending.clear()
                return
        if len(text.split()) < 3 and "?" not in text:
            with self.lock:
                self.pending.clear()  # "так", "угу", "добре": не витрачаємо запит і не чіпляємо до наступного питання
            return
        if self._capturing():
            self.status.setText("питання почуто: відповім разом з кадрами, коли закінчиш запис")
            return  # питання лишається в pending і піде разом з кадрами
        self._fire(False)

    def _set_partial(self, text: str):
        self.partial.setText(text); self.partial.setVisible(bool(text))

    def _history(self) -> str:
        with self.lock:
            return "\n".join(self.lines[-20:])

    def _send_input(self):
        extra = self.input.text().strip()
        self.input.clear()
        self._fire(True, extra)

    def _fire(self, force: bool, extra: str = ""):
        with self.lock:
            if self.pending:
                latest = " ".join(self.pending)
                self.pending.clear()
                if self.shot is not None and not _is_question(latest):
                    # "я щас подумала" це не питання до екрана, але текст не губимо: там може бути номер задачі
                    latest = f"{llm.NO_QUESTION_SCREEN}\nПочута репліка (можливо, не до екрана): «{latest}»"
            elif force and self.lines and not extra and (self.shot is None or time.time() - self.last_line_t < 30):
                latest = self.lines[-1]
            elif extra:
                latest = ""
            elif self.shot is not None:
                latest = llm.NO_QUESTION_SCREEN
            else:
                return
            history = "\n".join(self.lines[-20:])
        self.status.setText("думаю...")
        self.answerer.ask(latest, force=force, extra=extra, history=history, screen=self._take_shot())

    # ---------- відповіді
    def _append_transcript(self, html_text: str):
        self.transcript.append(html_text)
        self.transcript.moveCursor(QTextCursor.MoveOperation.End)

    def _render_answer(self):
        main, trans = _split_translation(self.cur_a)
        spans = reading.word_spans(main)
        cut = spans[self.read_upto][1] if 0 <= self.read_upto < len(spans) else 0
        tr = (f'<div style="margin-top:10px;color:#8a8a8e;font-size:{max(12, int(self.s.get("font_size", 19)) - 5)}px">{_rich(trans)}</div>'
              if trans else "")
        self.answer.setHtml(f'<div style="color:#888;font-size:12px">{html.escape(self.cur_q)}</div>'
                            f'<div style="margin-top:6px">{_rich(main, cut, _first_sentence_end(main), max(13, int(self.s.get("font_size", 19)) - 4))}</div>{tr}')
        if cut:  # довга відповідь: тримати в полі зору місце, де читаєш
            cur = self.answer.textCursor()
            cur.setPosition(min(len(self.cur_q) + 1 + cut, len(self.answer.toPlainText())))
            self.answer.setTextCursor(cur)
            self.answer.ensureCursorVisible()

    def _render_history(self):
        sb = self.history.verticalScrollBar()
        pos = sb.value()
        blocks = [f'<p style="color:#888;font-size:11px;margin:10px 0 2px 0">#{i} · {html.escape(q)}</p>'
                  f'<p style="margin:0">{_rich(a)}</p>'
                  for i, (q, a) in reversed(list(enumerate(self.past, 1)))]
        self.history.setHtml("<hr>".join(blocks))
        sb.setValue(pos)

    def _answer_start(self, question: str):
        if " …" in question:  # почала показуватись рання здогадка
            self.spec_shown = True
        if self.cur_a.strip():
            self.past.append((self.cur_q, self.cur_a.strip()))
            self._render_history()
        self.cur_q, self.cur_a, self.read_upto = question, "", -1
        self._render_answer()

    def _answer_delta(self, text: str):
        self.cur_a += text
        self._render_answer()

    def _copy_code(self):
        blocks = code_blocks(self.cur_a)
        if blocks:
            QApplication.clipboard().setText("\n".join(blocks))  # у лайвкодингу кроки склеюються в повний код
            self.status.setText("код скопійовано")

    def _answer_done(self, question: str, answer: str):
        if code_blocks(answer):
            QTimer.singleShot(50, lambda: self.status.setText(
                self.status.text() + f" · {getattr(self, '_copy_keys', '⌘⇧C')} скопіювати код"))
        try:
            config.LOG_DIR.mkdir(exist_ok=True)
            f = config.LOG_DIR / f"{dt.date.today().isoformat()}.md"
            with f.open("a") as fh:
                fh.write(f"### {dt.datetime.now():%H:%M:%S} · {question}\n\n{answer.strip()}\n\n")
        except OSError:
            pass

    def _show_limits(self, info: dict):
        self.limits_info.update(info)
        parts, worst = [], 0.0
        for key, title in (("five_hour", "5 год"), ("seven_day", "тиждень")):
            if key in self.limits_info:
                u, reset = self.limits_info[key]
                worst = max(worst, u)
                when = ""
                if reset:
                    t = dt.datetime.fromtimestamp(int(reset))
                    when = f" (до {t:%H:%M})" if key == "five_hour" else f" (до {t:%d.%m})"
                parts.append(f"{title}: {u * 100:.0f}%{when}")
        color = "#c0392b" if worst >= 0.9 else "#d68910" if worst >= 0.7 else "#555"
        self.limit_label.setStyleSheet(f"color:{color}")
        self.limit_label.setText("Ліміт · " + " · ".join(parts))

    def shutdown(self):
        """Один раз при виході будь-яким шляхом: ⌘Q, закриття вікна, SIGTERM."""
        if getattr(self, "_down", False):
            return
        self._down = True
        geometry = self.windows.geometry()
        if geometry:
            self._set("geometry", geometry)
        if self.recorder is not None:
            self.recorder.stop()
        self.mic.stop()
        self.answerer.close()
        self.windows.close()
        cleanup.remove_temp(config.ROOT)  # logs/last_shot лишається: він для перевірки знімків

    def closeEvent(self, e):
        try:
            self.shutdown()
        finally:
            super().closeEvent(e)


_QWORDS = re.compile(r"\b(що|шо|як|яка|який|які|чому|навіщо|де|коли|скільки|чи|поясн\w*|розкаж\w*|скаж\w*|"
                     r"назв\w*|покаж\w*|бачите|дивіться|ось|цей|ця|це|ці|розв.?яж\w*|зроб\w*|напиш\w*|допиш\w*|"
                     r"сдела\w*|реши\w*|задач\w*|what|how|why|which|where|explain|tell|show|write|solve|implement)\b",
                     re.IGNORECASE)


def _is_question(text: str) -> bool:
    return "?" in text or bool(_QWORDS.search(text))


def _save_last_shot(frames, shot):
    """logs/last_shot: що саме Xcod зняв і що пішло моделі (щоб перевірити, якщо відповідь «не бачить» екрана)."""
    try:
        d = config.LOG_DIR / "last_shot"
        d.mkdir(parents=True, exist_ok=True)
        for f in d.iterdir():
            f.unlink()
        for i, img in enumerate(frames):
            img.save(str(d / f"frame_{i + 1}.png"))
        if shot is not None:
            for i, b in enumerate(shot.images):
                (d / f"sent_{i + 1}.jpg").write_bytes(b)
            (d / "sent_text.txt").write_text(shot.text)
    except Exception:  # noqa: BLE001
        pass


def _split_translation(text: str) -> tuple[str, str]:
    """Англійська співбесіда: "відповідь\n---\nпереклад". Інакше перекладу немає."""
    lines = text.split("\n")
    in_code = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        if line.strip() == "---" and not in_code:
            return "\n".join(lines[:i]).strip(), "\n".join(lines[i + 1:]).strip()
    return text, ""


_SENT_END = re.compile(r"[.!?…](?=\s|$)")


_FENCE = re.compile(r"```[^\n`]*\n?(.*?)(?:```|$)", re.DOTALL)
_PRE = ("<pre style=\"font-family:Menlo;font-size:13px;background:#f3f3f6;color:#1d1d1f;"
        "border-radius:6px;padding:8px;margin:4px 0\">{}</pre>")


def _first_sentence_end(text: str) -> int:
    """Кінець першого речення (головна відповідь). Поки речення ще пишеться, увесь текст. Не заходить у код."""
    fence = text.find("```")
    head = text if fence < 0 else text[:fence]
    m = _SENT_END.search(head, 4)
    return m.end() if m else len(head)


def code_blocks(text: str) -> list[str]:
    return [m.group(1).rstrip() for m in _FENCE.finditer(text) if m.group(1).strip()]


def _plain(text: str, cut: int, bold_end: int, base: int) -> str:
    marks = sorted({base, base + len(text)} | {x for x in (cut, bold_end) if base < x < base + len(text)})
    out = []
    for a, b in zip(marks, marks[1:]):
        h = html.escape(text[a - base:b - base]).replace("\n", "<br>")
        if a < bold_end:
            h = f"<b>{h}</b>"
        out.append(f'<span style="color:#b0b0b0">{h}</span>' if a < cut else h)
    return "".join(out)


_STEP = '<div style="margin-top:12px;color:#0a5bd3;font-weight:600">{n}. {t}</div>'


def _rich(text: str, cut: int = 0, bold_end: int = 0, code_px: int = 15) -> str:
    """Текст відповіді в HTML: перше речення жирним, прочитане (до cut) сірим, код блоком моноширинним.
    Рядок перед кожним блоком коду це крок лайвкодингу «що кажу»: номер і синій колір, щоб не губитися."""
    out, pos, step = [], 0, 0
    pre = _PRE.replace("font-size:13px", f"font-size:{code_px}px")
    for m in _FENCE.finditer(text):
        seg = text[pos:m.start()].rstrip("\n")
        nl = seg.rfind("\n")
        say = seg[nl + 1:]
        if m.group(1).strip() and say.strip() and (nl >= 0 or step > 0 or pos > 0):
            step += 1
            out.append(_plain(seg[:max(nl, 0)].rstrip("\n"), cut, bold_end, pos))
            lead = len(say) - len(say.lstrip())
            out.append(_STEP.format(n=step, t=_plain(say.strip(), cut, bold_end, pos + nl + 1 + lead)))
        else:
            out.append(_plain(seg, cut, bold_end, pos))
        if m.group(1).strip():
            out.append(pre.format(html.escape(m.group(1).rstrip("\n"))))
        pos = m.end()
        while pos < len(text) and text[pos] == "\n":  # порожні рядки навколо коду дає вже сам блок
            pos += 1
    tail = text[pos:]
    if step and tail.strip():
        out.append('<div style="margin-top:12px"></div>')
    out.append(_plain(tail, cut, bold_end, pos))
    return "".join(out)


def _main_part(text: str) -> str:
    return _split_translation(text)[0]


def _section(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("section")
    return lab


def _same(a: str, b: str) -> bool:
    """Той самий текст з точністю до розділових знаків і одного слова розбіжності.
    Два й більше нових слів ("...навіщо там?" -> "...навіщо там змінні у?") це вже інше питання."""
    if not a or not b:
        return False
    from collections import Counter
    wa, wb = Counter(_norm(a).split()), Counter(_norm(b).split())
    return sum((wb - wa).values()) <= 1 and sum((wa - wb).values()) <= 1


def _norm(t: str) -> str:
    return " ".join("".join(c for c in t.lower() if c.isalnum() or c.isspace()).split())
