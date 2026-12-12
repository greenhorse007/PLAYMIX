"""PLAYMIX UI (PySide6). Run with: python app.py"""

import os
import random
import sys
import threading
import time

from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QImage, QKeySequence, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QCheckBox, QFileDialog, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
                               QPushButton, QScrollArea, QSizePolicy, QSlider, QSpinBox,
                               QStyle, QVBoxLayout, QWidget)

import engine as eng

APP_NAME = "PLAYMIX"
SKIP_SEC = 10
AUTO_TICK = ("mivi", "realme")
LADDER = [(360, 25), (480, 30), (720, 30), (1080, 30)]   # (height, max fps)
TOP_LEVEL = len(LADDER) - 1
LAG_LIMIT = 0.25
COOLDOWN_SEC = 4.0
ASPECTS = ("fit", "fill", "stretch")
REPEAT_NEXT = {"off": "all", "all": "one", "one": "off"}
REPEAT_TEXT = {"off": "Repeat: Off", "all": "Repeat: All", "one": "Repeat: One"}
MEDIA_FILTER = ("Media files (*.mp4 *.mkv *.mov *.avi *.webm *.mp3 *.wav *.flac "
                "*.m4a *.aac *.ogg);;All files (*.*)")

BG, BAR, CARD_HI = "#0a0a0f", "#14141c", "#262634"
FIELD, ACCENT, ACCENT_HI = "#2a2a3a", "#7c5cff", "#6a4bf2"
CYAN, PINK, OK = "#22d3ee", "#ec4899", "#34d399"
DANGER, DANGER_HI = "#f43f5e", "#e11d48"
TEXT, MUTED = "#f2f2f7", "#8b8b9a"

QSS = f"""
QWidget {{ color: {TEXT}; font-family: "Segoe UI"; font-size: 10pt; }}
QWidget#root, QMainWindow {{ background: {BG}; }}
QFrame#bar {{ background: {BAR}; }}
QFrame#card {{ background: {CARD_HI}; border-radius: 10px; }}
QWidget#earhost {{ background: transparent; }}
QScrollArea {{ border: none; background: transparent; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#title {{ font-size: 15pt; font-weight: bold; }}
QLabel#mono {{ font-family: Consolas; font-weight: bold; }}
QLabel#section {{ color: {CYAN}; font-size: 8pt; font-weight: bold; }}
QPushButton {{ background: {CARD_HI}; color: {TEXT}; border: none;
              border-radius: 8px; padding: 6px 14px; }}
QPushButton:hover {{ background: #2a3650; }}
QPushButton#accent {{ background: {ACCENT}; color: #ffffff; font-weight: bold; }}
QPushButton#accent:hover {{ background: {ACCENT_HI}; }}
QPushButton#danger {{ background: {DANGER}; color: #ffffff; font-weight: bold; }}
QPushButton#danger:hover {{ background: {DANGER_HI}; }}
QPushButton#ghost {{ background: {BAR}; color: {MUTED}; }}
QPushButton#ghost:hover {{ background: {CARD_HI}; color: {TEXT}; }}
QPushButton#mute:checked {{ background: {DANGER}; color: #ffffff; }}
QSlider::groove:horizontal {{ height: 4px; background: {FIELD}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: #ffffff; width: 12px; height: 12px;
                             margin: -4px 0; border-radius: 6px; }}
QSpinBox {{ background: {FIELD}; color: {TEXT}; border: none;
           border-radius: 6px; padding: 3px 6px; }}
QCheckBox {{ font-weight: bold; spacing: 6px; }}
QMenuBar, QMenu {{ background: {BAR}; color: {TEXT}; }}
QMenuBar::item:selected, QMenu::item:selected {{ background: {ACCENT}; }}
"""


class Bus(QObject):
    """Carries results from background threads back to the UI thread."""
    still = Signal(object)
    failed = Signal(str)


def fmt_time(sec):
    sec = int(max(0, sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def short(name, limit=30):
    return name if len(name) <= limit else name[: limit - 1] + "..."


def initial_level():
    cores = os.cpu_count() or 2
    if cores >= 8:
        return 2
    if cores >= 4:
        return 1
    return 0


def btn(text, kind=None, slot=None, checkable=False):
    b = QPushButton(text)
    if kind:
        b.setObjectName(kind)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b.setCheckable(checkable)
    if slot:
        b.clicked.connect(lambda *_, f=slot: f())
    return b


class ClickSlider(QSlider):
    """Slider that jumps to the clicked spot. Emits released_at when the mouse is let go."""
    released_at = Signal(int)

    def __init__(self, orientation):
        super().__init__(orientation)
        self.dragging = False

    def _value_at(self, x):
        pad = 7
        span = max(1, self.width() - 2 * pad)
        pos = min(max(int(x) - pad, 0), span)
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), pos, span)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.dragging = True
            self.setValue(self._value_at(e.position().x()))
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self.dragging:
            self.setValue(self._value_at(e.position().x()))
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.dragging and e.button() == Qt.MouseButton.LeftButton:
            self.dragging = False
            self.released_at.emit(self.value())
            e.accept()
            return
        super().mouseReleaseEvent(e)


class VideoView(QWidget):
    double_clicked = Signal()

    def __init__(self):
        super().__init__()
        self.pix = None
        self.mode = "fit"
        self.message = ""
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_image(self, img):
        self.pix = QPixmap.fromImage(img)
        self.update()

    def clear(self, message=""):
        self.pix = None
        self.message = message
        self.update()

    def mouseDoubleClickEvent(self, e):
        self.double_clicked.emit()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#000000"))
        if self.pix is None:
            p.setPen(QColor(MUTED))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.message)
            p.end()
            return
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        W, H = self.width(), self.height()
        pw, ph = self.pix.width(), self.pix.height()
        if self.mode == "stretch":
            p.drawPixmap(QRectF(0, 0, W, H), self.pix, QRectF(0, 0, pw, ph))
        elif self.mode == "fill":
            s = max(W / pw, H / ph)
            sw, sh = W / s, H / s
            p.drawPixmap(QRectF(0, 0, W, H), self.pix,
                         QRectF((pw - sw) / 2, (ph - sh) / 2, sw, sh))
        else:
            s = min(W / pw, H / ph)
            dw, dh = pw * s, ph * s
            p.drawPixmap(QRectF((W - dw) / 2, (H - dh) / 2, dw, dh), self.pix,
                         QRectF(0, 0, pw, ph))
        p.end()


class Equalizer(QWidget):
    BARS = 7

    def __init__(self):
        super().__init__()
        self.setFixedSize(64, 30)
        self.active = False
        self.heights = [5.0] * self.BARS
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._step)
        self.timer.start(120)

    def set_active(self, on):
        self.active = on

    def _step(self):
        for i in range(self.BARS):
            goal = random.randint(8, 26) if self.active else 4
            self.heights[i] += (goal - self.heights[i]) * 0.5
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setPen(Qt.PenStyle.NoPen)
        for i, h in enumerate(self.heights):
            p.setBrush(QColor(CYAN if i % 2 == 0 else PINK))
            p.drawRoundedRect(QRectF(2 + i * 8, self.height() - h, 5, h), 2, 2)
        p.end()


class EarCard(QFrame):
    """One earphone: tick box, connection state, and its own sync delay."""

    def __init__(self, name, idx, checked, delay):
        super().__init__()
        self.setObjectName("card")
        self.setFixedWidth(360)
        self.name, self.idx = name, idx
        online = idx is not None

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 12, 8)
        dot = QLabel("●")
        dot.setStyleSheet(f"color: {OK if online else DANGER}; font-size: 12pt;")
        self.check = QCheckBox(short(name))
        self.check.setChecked(checked)
        self.check.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        status = QLabel("Connected" if online else "Not connected")
        status.setObjectName("muted")
        self.delay = QSpinBox()
        self.delay.setRange(0, 2000)
        self.delay.setSingleStep(10)
        self.delay.setSuffix(" ms")
        self.delay.setValue(delay)
        self.delay.setFixedWidth(100)

        row.addWidget(dot)
        row.addWidget(self.check)
        row.addWidget(status)
        row.addStretch(1)
        row.addWidget(self.delay)


class PlaymixWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.fullscreen = False
        self.panels = True
        self.playing = False
        self.path = None
        self.duration = 0.0
        self.pos_base = 0.0
        self.tracks = []
        self.current = -1
        self.played = set()
        self.repeat = "off"
        self.shuffle = False
        self.aspect = "fit"
        self.rate, self.channels = 48000, 2
        self.level = 0
        self.session_max = TOP_LEVEL
        self.movie_fps, self.src_w, self.src_h = 25.0, 16, 9
        self.good_checks = 0
        self.cooldown_until = 0.0
        self.ticks = 0
        self.rate_cache = {}
        self.info_cache = {}
        self.ear_state = {}
        self.ear_key = None
        self.cards = []
        self.hide_job = None
        self.grab_id = 0

        self.mixer = eng.Mixer()
        self.audio = eng.AudioOut(self.mixer)
        self.clock = eng.Clock()
        self.video = eng.VideoFeed()
        self.bus = Bus()
        self.bus.still.connect(self.show_still)
        self.bus.failed.connect(self.set_status)

        self.setWindowTitle(APP_NAME)
        self.resize(1280, 800)
        self.setMinimumSize(980, 640)
        self.setStyleSheet(QSS)
        ico = os.path.join(eng.app_dir(), "playmix.ico")
        if os.path.exists(ico):
            self.setWindowIcon(QIcon(ico))

        self.build_menu()
        self.build_ui()

        self.setMouseTracking(True)
        for w in self.findChildren(QWidget):
            w.setMouseTracking(True)
        # one app-wide filter: sees every key and mouse move before any widget does
        QApplication.instance().installEventFilter(self)

        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.timeout.connect(self.hide_bottom)
        self.frame_timer = QTimer(self)
        self.frame_timer.timeout.connect(self.on_frame)
        self.frame_timer.start(16)
        self.tick_timer = QTimer(self)
        self.tick_timer.timeout.connect(self.on_tick)
        self.tick_timer.start(250)

        self.refresh_devices(force=True)
        self.update_title()
        self.set_aspect(self.aspect)

    # ---------- layout ----------

    def build_menu(self):
        bar = self.menuBar()
        m = bar.addMenu("Media")
        self._act(m, "Add files...   Ctrl+O", self.open_files, "Ctrl+O")
        self._act(m, "Clear queue", self.clear_queue)
        m.addSeparator()
        self._act(m, "Exit", self.close)

        p = bar.addMenu("Playback")
        self._act(p, "Play / Pause   Space", self.toggle_play)
        self._act(p, "Stop", self.stop)
        p.addSeparator()
        self._act(p, "Previous   P", self.prev_track)
        self._act(p, "Next   N", self.next_track)
        self._act(p, f"Back {SKIP_SEC}s   Left", lambda: self.skip(-SKIP_SEC))
        self._act(p, f"Forward {SKIP_SEC}s   Right", lambda: self.skip(SKIP_SEC))
        p.addSeparator()
        self._act(p, "Cycle repeat   R", self.cycle_repeat)
        self._act(p, "Toggle shuffle   S", self.toggle_shuffle)

        a = bar.addMenu("Audio")
        self._act(a, "Mute / Unmute   M", lambda: self.mute_btn.toggle())
        self._act(a, "Volume up   Up", lambda: self.nudge_volume(5))
        self._act(a, "Volume down   Down", lambda: self.nudge_volume(-5))
        a.addSeparator()
        self._act(a, "Refresh earphones", self.manual_refresh)

        v = bar.addMenu("Video")
        self._act(v, "Fullscreen   F11", self.toggle_fullscreen)
        v.addSeparator()
        for mode, text in (("fit", "Fit to window (keeps shape)"),
                           ("fill", "Fill window (crops edges)"),
                           ("stretch", "Stretch to window")):
            self._act(v, text, lambda _=False, m=mode: self.set_aspect(m))
        v.addSeparator()
        self._act(v, "Show / hide panels   H", self.toggle_panels)

        h = bar.addMenu("Help")
        self._act(h, "About", self.about)

    def _act(self, menu, text, slot, shortcut=None):
        act = QAction(text, self)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        act.triggered.connect(lambda *_, f=slot: f())
        menu.addAction(act)

    def build_ui(self):
        central = QWidget()
        central.setObjectName("root")
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # header
        self.top = QFrame()
        self.top.setObjectName("bar")
        h = QHBoxLayout(self.top)
        h.setContentsMargins(14, 8, 14, 8)
        logo = os.path.join(eng.app_dir(), "playmix.png")
        if os.path.exists(logo):
            lab = QLabel()
            lab.setPixmap(QPixmap(logo).scaled(36, 36, Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation))
            h.addWidget(lab)
        name = QLabel(APP_NAME)
        name.setObjectName("title")
        h.addWidget(name)
        h.addSpacing(16)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.title_lbl = QLabel("Add files to start")
        self.title_lbl.setStyleSheet("font-weight: bold;")
        self.sub_lbl = QLabel("")
        self.sub_lbl.setObjectName("muted")
        titles.addWidget(self.title_lbl)
        titles.addWidget(self.sub_lbl)
        h.addLayout(titles, 1)
        self.eq = Equalizer()
        h.addWidget(self.eq)
        h.addWidget(btn("Add files", "accent", self.open_files))
        h.addWidget(btn("Fullscreen", None, self.toggle_fullscreen))
        layout.addWidget(self.top)

        # earphone strip
        self.ear_bar = QFrame()
        self.ear_bar.setObjectName("bar")
        e = QHBoxLayout(self.ear_bar)
        e.setContentsMargins(14, 6, 14, 6)
        left = QVBoxLayout()
        left.setSpacing(0)
        sec = QLabel("OUTPUTS")
        sec.setObjectName("section")
        self.ear_count = QLabel("")
        self.ear_count.setObjectName("muted")
        left.addWidget(sec)
        left.addWidget(self.ear_count)
        e.addLayout(left)
        self.ear_scroll = QScrollArea()
        self.ear_scroll.setWidgetResizable(True)
        self.ear_scroll.setFixedHeight(92)
        self.ear_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.ear_host = QWidget()
        self.ear_host.setObjectName("earhost")
        self.ear_row = QHBoxLayout(self.ear_host)
        self.ear_row.setContentsMargins(8, 4, 8, 4)
        self.ear_row.setSpacing(8)
        self.ear_scroll.setWidget(self.ear_host)
        e.addWidget(self.ear_scroll, 1)
        dl = QLabel("Video delay")
        dl.setObjectName("muted")
        e.addWidget(dl)
        self.vdelay = QSpinBox()
        self.vdelay.setRange(-2000, 2000)
        self.vdelay.setSingleStep(10)
        self.vdelay.setSuffix(" ms")
        self.vdelay.setFixedWidth(100)
        e.addWidget(self.vdelay)
        e.addWidget(btn("Refresh", "ghost", self.manual_refresh))
        layout.addWidget(self.ear_bar)

        # picture
        self.view = VideoView()
        self.view.double_clicked.connect(self.toggle_fullscreen)
        layout.addWidget(self.view, 1)

        # bottom controls
        self.bottom = QFrame()
        self.bottom.setObjectName("bar")
        b = QVBoxLayout(self.bottom)
        b.setContentsMargins(14, 6, 14, 8)
        b.setSpacing(4)

        seek_row = QHBoxLayout()
        self.time_now = QLabel("00:00")
        self.time_now.setObjectName("mono")
        self.seek_bar = ClickSlider(Qt.Orientation.Horizontal)
        self.seek_bar.setRange(0, 1000)
        self.seek_bar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.seek_bar.released_at.connect(self.on_seek_value)
        self.time_total = QLabel("--:--")
        self.time_total.setObjectName("muted")
        seek_row.addWidget(self.time_now)
        seek_row.addWidget(self.seek_bar, 1)
        seek_row.addWidget(self.time_total)
        b.addLayout(seek_row)

        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(btn("|<", "ghost", self.prev_track))
        row.addWidget(btn("<<", "ghost", lambda: self.skip(-SKIP_SEC)))
        self.play_btn = btn("Play", "accent", self.toggle_play)
        self.play_btn.setMinimumWidth(96)
        row.addWidget(self.play_btn)
        row.addWidget(btn("Stop", "danger", self.stop))
        row.addWidget(btn(">>", "ghost", lambda: self.skip(SKIP_SEC)))
        row.addWidget(btn(">|", "ghost", self.next_track))
        row.addSpacing(16)
        self.repeat_btn = btn(REPEAT_TEXT["off"], "ghost", self.cycle_repeat)
        row.addWidget(self.repeat_btn)
        self.shuffle_btn = btn("Shuffle: Off", "ghost", self.toggle_shuffle)
        row.addWidget(self.shuffle_btn)
        self.aspect_btn = btn("Fit", "ghost", self.cycle_aspect)
        row.addWidget(self.aspect_btn)
        row.addStretch(1)
        self.mute_btn = btn("Mute", "mute", None, checkable=True)
        self.mute_btn.toggled.connect(self.on_mute)
        row.addWidget(self.mute_btn)
        self.vol = ClickSlider(Qt.Orientation.Horizontal)
        self.vol.setRange(0, 150)
        self.vol.setValue(100)
        self.vol.setFixedWidth(150)
        self.vol.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.vol.valueChanged.connect(self.on_volume)
        row.addWidget(self.vol)
        self.vol_lbl = QLabel("100%")
        self.vol_lbl.setObjectName("mono")
        self.vol_lbl.setFixedWidth(64)
        row.addWidget(self.vol_lbl)
        b.addLayout(row)

        self.status_lbl = QLabel("Ready")
        self.status_lbl.setObjectName("muted")
        b.addWidget(self.status_lbl)
        layout.addWidget(self.bottom)

    def apply_panels(self):
        visible = self.panels and not self.fullscreen
        self.top.setVisible(visible)
        self.ear_bar.setVisible(visible)
        self.bottom.setVisible(visible)

    def toggle_panels(self):
        self.panels = not self.panels
        self.apply_panels()
        self.set_status("Panels shown" if self.panels else "Panels hidden. Press H to show.")

    # ---------- fullscreen ----------

    def toggle_fullscreen(self):
        self.set_fullscreen(not self.fullscreen)

    def set_fullscreen(self, on):
        self.fullscreen = on
        if on:
            self.showFullScreen()
            self.menuBar().hide()
        else:
            self.showMaximized()
            self.menuBar().show()
            self.hide_timer.stop()
        self.apply_panels()
        self.show_bottom_briefly()

    def show_bottom_briefly(self):
        # in fullscreen, moving the mouse shows the controls for 3 seconds
        if self.fullscreen and self.panels:
            self.bottom.show()
            self.hide_timer.start(3000)

    def hide_bottom(self):
        if self.fullscreen:
            self.bottom.hide()

    # ---------- keys and mouse (app-wide) ----------

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.MouseMove and self.fullscreen:
            self.show_bottom_briefly()
        elif event.type() == QEvent.Type.KeyPress and self.isActiveWindow():
            if self.handle_hotkey(event):
                return True
        return super().eventFilter(obj, event)

    def handle_hotkey(self, e):
        """Global keys. Returns True when the key was used."""
        if QApplication.activePopupWidget() is not None:
            return False  # a menu is open, let it handle the keys
        if e.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier):
            return False  # Ctrl+O and other shortcuts stay with the menu
        k = e.key()

        # Left / Right always skip, even if a spin box has focus
        if k == Qt.Key.Key_Left:
            self.skip(-SKIP_SEC)
            return True
        if k == Qt.Key.Key_Right:
            self.skip(SKIP_SEC)
            return True
        if k == Qt.Key.Key_Escape and self.fullscreen:
            self.set_fullscreen(False)
            return True

        # while typing in a number box, leave the other keys alone
        focus = QApplication.focusWidget()
        if isinstance(focus, (QAbstractSpinBox, QLineEdit)):
            return False

        actions = {
            Qt.Key.Key_Space: self.toggle_play,
            Qt.Key.Key_Up: lambda: self.nudge_volume(5),
            Qt.Key.Key_Down: lambda: self.nudge_volume(-5),
            Qt.Key.Key_M: lambda: self.mute_btn.toggle(),
            Qt.Key.Key_N: self.next_track,
            Qt.Key.Key_P: self.prev_track,
            Qt.Key.Key_R: self.cycle_repeat,
            Qt.Key.Key_S: self.toggle_shuffle,
            Qt.Key.Key_A: self.cycle_aspect,
            Qt.Key.Key_H: self.toggle_panels,
            Qt.Key.Key_F11: self.toggle_fullscreen,
        }
        act = actions.get(k)
        if act is None:
            return False
        act()
        return True

    # ---------- picture ----------

    def set_aspect(self, mode):
        self.aspect = mode
        self.view.mode = mode
        self.view.update()
        self.aspect_btn.setText(mode.capitalize())
        self.set_status(f"Picture: {mode}")

    def cycle_aspect(self):
        self.set_aspect(ASPECTS[(ASPECTS.index(self.aspect) + 1) % len(ASPECTS)])

    def on_frame(self):
        if not self.playing:
            return
        target = self.position() - self.vdelay.value() / 1000.0
        frame = self.video.due(target)
        if frame is not None:
            raw, w, h = frame
            img = QImage(raw, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
            self.view.set_image(img)

    def show_still(self, result):
        """Shows one picture while paused, after a skip."""
        raw, w, h = result
        if self.playing:
            return  # playback already took over
        img = QImage(raw, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
        self.view.set_image(img)
        self.set_status(f"Paused at {fmt_time(self.pos_base)}. Press Play to continue.")

    def show_paused_frame(self, target):
        """While paused, load the picture at the new position in the background."""
        if not self.path:
            return
        if not hasattr(eng, "grab_frame"):
            self.set_status("engine.py-la grab_frame function illa. Adha add pannunga.")
            return
        try:
            if self.path not in self.info_cache:
                self.info_cache[self.path] = eng.probe_info(self.path)
            _, sw, sh = self.info_cache[self.path]
            height = LADDER[self.level][0]
        except Exception as e:
            self.set_status(f"Skip error: {e}")
            return
        self.grab_id += 1
        my_id = self.grab_id
        self.set_status("Loading picture...")

        def work():
            msg = "Could not load the picture at this position."
            res = None
            try:
                res = eng.grab_frame(self.path, target, height, sw, sh)
            except Exception as e:
                msg = f"Skip error: {e}"
            if my_id != self.grab_id:
                return  # a newer skip was pressed
            if res is None:
                self.bus.failed.emit(msg)
            else:
                self.bus.still.emit(res)

        threading.Thread(target=work, daemon=True).start()

    # ---------- earphones ----------

    def snapshot_cards(self):
        for c in self.cards:
            self.ear_state[c.name] = {"checked": c.check.isChecked(),
                                      "delay": c.delay.value()}

    def rebuild_cards(self, desired):
        while self.ear_row.count():
            item = self.ear_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.cards = []
        for idx, name in desired:
            if name not in self.ear_state:
                self.ear_state[name] = {"checked": any(k in name.lower() for k in AUTO_TICK),
                                        "delay": 0}
            st = self.ear_state[name]
            card = EarCard(name, idx, st["checked"], st["delay"])
            self.ear_row.addWidget(card)
            self.cards.append(card)
        self.ear_row.addStretch(1)

    def refresh_devices(self, force=False):
        present = eng.wasapi_outputs()
        names = {n for _, n in present}
        desired = list(present)
        for name, st in self.ear_state.items():
            if st["checked"] and name not in names:
                desired.append((None, name))  # ticked but unplugged: keep it, marked
        key = tuple(desired)
        if force or key != self.ear_key:
            self.snapshot_cards()
            self.ear_key = key
            self.rebuild_cards(desired)
        ready = sum(1 for c in self.cards if c.check.isChecked() and c.idx is not None)
        self.ear_count.setText(f"{ready} selected and connected" if ready else "none selected")
        if not self.playing:
            if ready:
                self.set_status(f"{ready} earphone ready. Press Play.")
            elif not self.cards:
                self.set_status("No earphones found. Connect them and press Refresh.")
            else:
                self.set_status("Tick at least one connected earphone.")

    def manual_refresh(self):
        self.rate_cache.clear()
        self.refresh_devices(force=True)

    def chosen(self):
        chosen, missing = [], []
        for c in self.cards:
            if not c.check.isChecked():
                continue
            if c.idx is None:
                missing.append(c.name)
            else:
                chosen.append((c.idx, c.delay.value(), c.name))
        return chosen, missing

    # ---------- queue ----------

    def update_title(self):
        n = len(self.tracks)
        if 0 <= self.current < n:
            name = os.path.basename(self.tracks[self.current])
            self.title_lbl.setText(name)
            self.sub_lbl.setText(f"Track {self.current + 1} of {n}")
            self.setWindowTitle(f"{name} - {APP_NAME}")
        else:
            self.title_lbl.setText(f"{n} file(s) in queue" if n else "Add files to start")
            self.sub_lbl.setText("Press Play" if n else "")
            self.setWindowTitle(APP_NAME)

    def open_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add media", "", MEDIA_FILTER)
        if not paths:
            return
        first_new = len(self.tracks)
        self.tracks.extend(paths)
        self.played = {self.current} if self.current >= 0 else set()
        if not self.playing:
            self.play_index(first_new, autoplay=True)
        else:
            self.update_title()
            self.set_status(f"{len(paths)} file(s) added to queue.")

    def clear_queue(self):
        self.halt(keep_pos=False)
        self.tracks = []
        self.current = -1
        self.path = None
        self.duration = 0.0
        self.pos_base = 0.0
        self.played = set()
        self.view.clear("Add files to start")
        self.update_title()
        self.refresh_progress()
        self.set_status("Queue cleared")

    def play_index(self, i, autoplay=True):
        if not 0 <= i < len(self.tracks):
            return
        self.halt(keep_pos=False)
        self.current = i
        self.path = self.tracks[i]
        self.pos_base = 0.0
        self.played.add(i)
        self.duration = eng.get_duration(self.path)
        self.view.clear("Loading...")
        self.update_title()
        self.refresh_progress()
        if autoplay:
            self.play()
        else:
            self.view.clear("Press Play")
            self.set_status("Ready. Press Play.")

    def pick_next(self, step):
        n = len(self.tracks)
        if n == 0:
            return None
        if self.shuffle and step > 0:
            remaining = [i for i in range(n) if i not in self.played]
            if not remaining:
                if self.repeat == "off":
                    return None
                self.played = set()
                remaining = list(range(n))
            return random.choice(remaining)
        nxt = self.current + step
        if 0 <= nxt < n:
            return nxt
        if self.repeat == "all":
            return nxt % n
        return None

    def next_track(self):
        nxt = self.pick_next(1)
        if nxt is None:
            self.halt(keep_pos=False)
            self.pos_base = 0.0
            self.set_status("End of queue. Press Play to start again.")
            self.refresh_progress()
            return
        self.play_index(nxt, autoplay=True)

    def prev_track(self):
        if not self.tracks:
            return
        if self.path and self.position() > 3:
            self.seek(0)
            return
        prv = self.pick_next(-1)
        if prv is None:
            self.seek(0)
        else:
            self.play_index(prv, autoplay=True)

    def track_ended(self):
        if self.repeat == "one" and self.current >= 0:
            self.play_index(self.current, autoplay=True)
        else:
            self.next_track()

    def cycle_repeat(self):
        self.repeat = REPEAT_NEXT[self.repeat]
        self.repeat_btn.setText(REPEAT_TEXT[self.repeat])
        self.set_status(REPEAT_TEXT[self.repeat])

    def toggle_shuffle(self):
        self.shuffle = not self.shuffle
        self.played = {self.current} if self.current >= 0 else set()
        self.shuffle_btn.setText("Shuffle: On" if self.shuffle else "Shuffle: Off")
        self.set_status("Shuffle on" if self.shuffle else "Shuffle off")

    # ---------- playback ----------

    def level_settings(self):
        height, cap = LADDER[self.level]
        return height, min(self.movie_fps, cap)

    def start_playback(self):
        chosen, missing = self.chosen()
        if missing:
            raise ValueError("These earphones are ticked but not connected:\n\n"
                             + "\n".join(missing)
                             + "\n\nConnect them and press Refresh, or untick them.")
        if not chosen:
            raise ValueError("Tick at least one connected earphone.")

        key = tuple(sorted(i for i, _, _ in chosen))
        if key not in self.rate_cache:
            self.rate_cache[key] = eng.negotiate(list(key))
        self.rate, self.channels = self.rate_cache[key]

        if self.path not in self.info_cache:
            self.info_cache[self.path] = eng.probe_info(self.path)
        self.movie_fps, self.src_w, self.src_h = self.info_cache[self.path]

        self.level = min(initial_level(), self.session_max)
        height, fps = self.level_settings()
        start = self.pos_base
        self.clock.start(start, self.rate)
        try:
            self.audio.start(self.path, [(i, d) for i, d, _ in chosen],
                             self.rate, self.channels, start, self.clock)
            self.video.start(self.path, start, height, fps, self.src_w, self.src_h)
        except Exception:
            self.audio.stop()
            self.video.stop()
            self.clock.stop()
            raise
        self.playing = True
        self.good_checks = 0
        self.cooldown_until = time.perf_counter() + COOLDOWN_SEC
        self.play_btn.setText("Pause")
        names = ", ".join(n for _, _, n in chosen)
        mode = "stereo" if self.channels == 2 else "mono"
        self.set_status(f"Playing on {names}  |  {self.rate} Hz {mode}  |  "
                        f"video {height}p @ {fps:.0f} fps (auto)  |  "
                        f"delay {self.vdelay.value()} ms")

    def play(self):
        if not self.path:
            QMessageBox.warning(self, "Warning", "Add files first (Media > Add files).")
            return
        if self.playing:
            return
        self.refresh_devices()
        if self.duration and self.pos_base >= self.duration - 0.5:
            self.pos_base = 0.0
        try:
            self.start_playback()
        except Exception as e:
            self.view.clear("Press Play")
            QMessageBox.warning(self, "Warning", str(e))

    def halt(self, keep_pos):
        if self.playing and keep_pos:
            self.pos_base = self.clock.position()
        self.playing = False
        self.clock.stop()
        self.audio.stop()
        self.video.stop()
        self.play_btn.setText("Play")

    def stop(self):
        self.halt(keep_pos=True)
        self.set_status("Stopped. Press Play to continue.")
        self.refresh_progress()

    def toggle_play(self):
        if self.playing:
            self.stop()
        else:
            self.play()

    def position(self):
        if self.playing:
            pos = self.clock.position()
            return min(pos, self.duration) if self.duration else pos
        return self.pos_base

    def seek(self, target):
        if not self.path:
            self.set_status("Add a file first.")
            return
        target = max(0.0, target)
        if self.duration:
            target = min(target, self.duration)
        was_playing = self.playing
        if was_playing:
            self.halt(keep_pos=False)
        self.pos_base = target
        self.refresh_progress()
        if was_playing:
            try:
                self.start_playback()
            except Exception as e:
                self.play_btn.setText("Play")
                self.set_status(str(e))
        else:
            self.show_paused_frame(target)

    def skip(self, delta):
        if not self.path:
            self.set_status("Add a file first.")
            return
        self.seek(self.position() + delta)

    def on_seek_value(self, value):
        """Called when the mouse is released on the seek bar."""
        if not self.path:
            self.set_status("Add a file first.")
            return
        total = self.duration or 3600.0
        self.seek(value / 1000 * total)

    def refresh_progress(self):
        pos = self.position()
        total = self.duration or 3600.0
        if not self.seek_bar.dragging:
            self.seek_bar.blockSignals(True)
            self.seek_bar.setValue(int(min(1000, pos / total * 1000)))
            self.seek_bar.blockSignals(False)
        self.time_now.setText(fmt_time(pos))
        self.time_total.setText(fmt_time(self.duration) if self.duration else "--:--")

    # ---------- automatic video quality ----------

    def apply_video(self, reason):
        height, fps = self.level_settings()
        self.video.start(self.path, self.position(), height, fps, self.src_w, self.src_h)
        self.cooldown_until = time.perf_counter() + COOLDOWN_SEC
        self.good_checks = 0
        self.set_status(f"Video {height}p @ {fps:.0f} fps ({reason})")

    def review_quality(self):
        lag = self.video.take_worst_lag()
        if time.perf_counter() < self.cooldown_until:
            return
        if lag > LAG_LIMIT:
            if self.level > 0:
                self.level -= 1
                self.session_max = min(self.session_max, self.level)
                self.apply_video("PC slow, quality lowered")
        elif lag < 0.05:
            self.good_checks += 1
            if self.good_checks >= 3 and self.level < self.session_max:
                self.level += 1
                self.apply_video("PC fast, quality raised")
        else:
            self.good_checks = 0

    # ---------- volume ----------

    def on_volume(self, value):
        self.mixer.volume = value / 100
        self.update_vol_label()

    def on_mute(self, checked):
        self.mixer.muted = checked
        self.mute_btn.setText("Unmute" if checked else "Mute")
        self.update_vol_label()

    def update_vol_label(self):
        self.vol_lbl.setText("Muted" if self.mixer.muted else f"{self.vol.value()}%")

    def nudge_volume(self, delta):
        self.vol.setValue(max(0, min(150, self.vol.value() + delta)))

    # ---------- loops and misc ----------

    def on_tick(self):
        self.ticks += 1
        if self.playing:
            if self.audio.errors:
                msg = self.audio.errors[0]
                self.halt(keep_pos=True)
                self.set_status("Stopped because of an error")
                QMessageBox.critical(self, "Error", msg)
            elif not self.audio.active():
                self.track_ended()
            elif self.ticks % 8 == 0:
                self.review_quality()
        self.eq.set_active(self.playing)
        if self.ticks % 12 == 0 and not self.seek_bar.dragging:
            self.refresh_devices()
        self.refresh_progress()

    def set_status(self, msg):
        self.status_lbl.setText(msg)

    def about(self):
        QMessageBox.information(self, "About " + APP_NAME,
                                f"{APP_NAME}\n\n"
                                "Plays a queue of files on several Bluetooth earphones, in sync.\n"
                                "Video quality adjusts automatically to this PC.\n"
                                "Powered by FFmpeg.")

    def closeEvent(self, e):
        self.halt(keep_pos=False)
        self.audio.stop()
        self.video.stop()
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    win = PlaymixWindow()
    win.showMaximized()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()