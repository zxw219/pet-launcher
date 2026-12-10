"""桌宠窗口：透明、无边框、置顶、可拖、可缩放、贴边吸附。"""

import logging
from collections import OrderedDict
from pathlib import Path
from time import perf_counter

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QBitmap, QColor, QMovie, QPainter, QPixmap, QRegion
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from core.background import LatestJob
from core.settings import load_checked, parse_position, write_json
from ui.pet_animation import FRAME_DELAY_MS, build_union_bitmap
from ui.window_coordinator import sufficiently_visible

SNAP_DISTANCE = 24
MIN_SIZE = 72
MAX_SIZE = 320
_DPR_EVENT = getattr(QEvent.Type, "DevicePixelRatioChange", None)


class PetWindow(QWidget):
    """只负责形象和窗口行为；启动逻辑一律交给回调。"""

    panel_requested = Signal(QRect)      # 桌宠的全局矩形，面板据此定位
    skill_workbench_requested = Signal()
    resized = Signal(int)
    moved = Signal()                     # 位置变化，面板需要跟着挪
    animation_failed = Signal(str)

    def __init__(self, avatar_path, size=140, config_path=None, *, opacity=1.0, edge_snap=True,
                 animation_path=None, animated=False):
        super().__init__()
        self._config_path = Path(config_path) if config_path else None
        self._pixmap = QPixmap(str(avatar_path)) if avatar_path else QPixmap()
        self._animation_path = Path(animation_path) if animation_path else None
        self._animated = animated
        self._movie = None
        self._movie_key = None
        self._movie_clock = None
        self._frame_deadline = 0.0
        self._active_mask = None
        self._union_masks = OrderedDict()
        self._mask_jobs = LatestJob("pet-animation-mask", self)
        self._animation_timer = QTimer(self)
        self._animation_timer.setSingleShot(True)
        self._animation_timer.setInterval(180)
        self._animation_timer.timeout.connect(self._load_animation)
        self._screen_hooked = False
        self._busy = {}
        self._bubble = None
        self._edge_snap = edge_snap
        self.position_warning = ""
        self._position_writable = True
        self._position_timer = QTimer(self)
        self._position_timer.setSingleShot(True)
        self._position_timer.setInterval(300)
        self._position_timer.timeout.connect(self._save_position)
        self._size = size
        self._drag_origin = None
        self._press_pos = None
        self._moved = False

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowOpacity(opacity)
        self.setCursor(Qt.OpenHandCursor)
        self._apply_size(size)
        self._restore_position()

    # ── 形象 ──

    def set_avatar(self, path, animation_path=None):
        pixmap = QPixmap(str(path)) if path else QPixmap()
        if not pixmap.isNull():
            self._pixmap = pixmap
        self._animation_path = Path(animation_path) if animation_path else None
        self._drop_movie()
        self._rebuild_surface()
        self._schedule_animation()

    def set_animated(self, enabled):
        if self._animated == enabled:
            return
        self._animated = enabled
        if not enabled:
            self._drop_movie()
        self._schedule_animation()

    def _drop_movie(self):
        movie, self._movie = self._movie, None
        self._movie_key = None
        self._movie_clock = None
        self._active_mask = None
        if movie:
            movie.stop()
            movie.deleteLater()

    def _schedule_animation(self):
        self._animation_timer.stop()
        self._mask_jobs.cancel()
        self._active_mask = None
        if self._movie and self._movie.state() == QMovie.MovieState.Running:
            self._movie.setPaused(True)
        self._use_static_mask()
        if self._animated and self._animation_path and self.isVisible():
            self._animation_timer.start()

    def _load_animation(self):
        if not (self._animated and self._animation_path and self.isVisible()):
            return
        try:
            path = self._animation_path.resolve(strict=True)
            st = path.stat()
            if not path.is_file() or path.suffix.casefold() != ".webp":
                raise ValueError("未找到 WebP 动图文件")
        except (OSError, ValueError, RuntimeError) as exc:
            self._animation_error(str(exc))
            return
        size, dpr = self._size, self.devicePixelRatioF()
        key = (path, size, dpr)
        revision = (st.st_ino, st.st_size, st.st_mtime_ns)

        def build(cancelled):
            try:
                return build_union_bitmap(path, size, dpr, cancelled), ""
            except (OSError, ValueError) as exc:
                return None, str(exc)

        def ready(result, error):
            bitmap, message = result if not error else (None, str(error))
            if message:
                self._animation_error(message)
                return
            if bitmap is not None and self.isVisible():
                try:
                    latest = path.stat()
                    if (latest.st_ino, latest.st_size, latest.st_mtime_ns) != revision:
                        self._schedule_animation()
                        return
                except OSError as exc:
                    self._animation_error(str(exc))
                    return
                self._play_animation(key, revision, QRegion(QBitmap.fromImage(bitmap)))

        cached = self._union_masks.get(key)
        if cached and cached[0] == revision:
            self._play_animation(key, revision, cached[1])
        else:
            self._mask_jobs.submit(build, ready)

    def _play_animation(self, key, revision, region):
        if region.isEmpty():
            self._animation_error("动图没有可见像素")
            return
        source = (key[0], revision)
        if source != self._movie_key:
            self._drop_movie()
            movie = QMovie(str(key[0]), b"webp", self)
            movie.setCacheMode(QMovie.CacheMode.CacheNone)
            # Qt's native movie uses a single-shot child timer. On Windows a
            # coarse timer can turn 50 ms frames into ~62.5 ms frames.
            timers = [child for child in movie.children() if isinstance(child, QTimer) and child.isSingleShot()]
            if not movie.isValid():
                movie.deleteLater()
                self._animation_error("QMovie 无法读取该 WebP")
                return
            self._movie, self._movie_key = movie, source
            if len(timers) == 1:
                self._movie_clock = timers[0]
                self._movie_clock.setTimerType(Qt.PreciseTimer)
                self._movie_clock.timeout.connect(self._align_native_clock)
            movie.frameChanged.connect(self._request_animation_paint)
            movie.error.connect(self._on_movie_error)
        self._union_masks[key] = (revision, region)
        self._union_masks.move_to_end(key)
        if len(self._union_masks) > 12:
            self._union_masks.popitem(last=False)
        self._active_mask = key
        self.setMask(region)
        self._resume_movie()
        self.update()

    def _resume_movie(self):
        self._frame_deadline = perf_counter() + FRAME_DELAY_MS / 1000
        if self._movie.state() == QMovie.MovieState.Paused:
            self._movie.setPaused(False)
        elif self._movie.state() == QMovie.MovieState.NotRunning:
            self._movie.start()

    def _align_native_clock(self):
        # QMovie has already decoded the next frame and rearmed its timer.
        # Keep the same timer on the 50 ms timeline so Windows rounding does
        # not accumulate. After a main-loop stall, resume at normal spacing.
        timer = self._movie_clock
        if not (timer and self.sender() is timer and timer.isActive() and self._active_mask is not None):
            return
        interval = FRAME_DELAY_MS / 1000
        now = perf_counter()
        self._frame_deadline += interval
        if self._frame_deadline - now < interval / 2:
            self._frame_deadline = now + interval
        timer.start(round((self._frame_deadline - now) * 1000))

    def _request_animation_paint(self, _frame):
        if self._active_mask is not None and self.isVisible():
            self.update()

    def _on_movie_error(self, _error):
        if self.sender() is self._movie:
            self._animation_error(self._movie.lastErrorString())

    def _animation_error(self, message):
        self._drop_movie()
        self._use_static_mask()
        self.animation_failed.emit(message)

    def stop_animation(self):
        self._animation_timer.stop()
        self._mask_jobs.close()
        self._drop_movie()

    def showEvent(self, event):
        super().showEvent(event)
        handle = self.windowHandle()
        if handle and not self._screen_hooked:
            handle.screenChanged.connect(self._on_screen_change)
            self._screen_hooked = True
        if self._active_mask is not None and self._active_mask[1:] == (self._size, self.devicePixelRatioF()) and self._movie:
            self._resume_movie()
        elif self._animated:
            self._schedule_animation()
        self._refresh_bubble()

    def hideEvent(self, event):
        self._animation_timer.stop()
        self._mask_jobs.cancel()
        if self._movie and self._movie.state() == QMovie.MovieState.Running:
            self._movie.setPaused(True)
        if self._bubble:
            self._bubble.hide()
        super().hideEvent(event)

    def event(self, event):
        result = super().event(event)
        if event.type() == _DPR_EVENT:
            self._on_screen_change()
        return result

    def _on_screen_change(self, *_args):
        if self._animated:
            self._schedule_animation()
        self._refresh_bubble()

    def set_busy(self, operation, message=""):
        if message:
            self._busy[operation] = message
        else:
            self._busy.pop(operation, None)
        self._refresh_bubble()

    def _refresh_bubble(self):
        message = self._busy.get("skill-center") or self._busy.get("launch") or self._busy.get("catalog")
        if not message or not self.isVisible():
            if self._bubble:
                self._bubble.hide()
            return
        if self._bubble is None:
            self._bubble = QLabel(self, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                                  | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
            self._bubble.setAttribute(Qt.WA_ShowWithoutActivating)
            self._bubble.setAttribute(Qt.WA_TransparentForMouseEvents)
            self._bubble.setTextFormat(Qt.PlainText)
            self._bubble.setStyleSheet("background: #262834; color: #eef0f7; padding: 5px 9px; border: 1px solid #49516b;")
        self._bubble.setText(message)
        self._bubble.adjustSize()
        self._place_bubble()
        self._bubble.show()

    def _place_bubble(self):
        if not self._bubble:
            return
        pet = self.frameGeometry()
        screen = QApplication.screenAt(pet.center()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        x = pet.center().x() - self._bubble.width() // 2
        y = pet.top() - self._bubble.height() - 6
        if y < area.top():
            y = min(pet.bottom() + 7, area.bottom() + 1 - self._bubble.height())
        self._bubble.move(max(area.left(), min(x, area.right() + 1 - self._bubble.width())), y)

    def moveEvent(self, event):
        super().moveEvent(event)
        self._place_bubble()

    # ── 尺寸 ──

    def _apply_size(self, size):
        self._size = max(MIN_SIZE, min(MAX_SIZE, int(size)))
        self.setFixedSize(self._size, self._size)
        self._rebuild_surface()
        self._schedule_animation()
        self._place_bubble()

    def _rebuild_surface(self):
        """把形象居中绘制到 size×size 的画布上，遮罩与画面同源，避免错位或被裁掉。"""
        canvas = QPixmap(self._size, self._size)
        canvas.fill(Qt.transparent)
        painter = QPainter(canvas)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        if self._pixmap.isNull():
            inset = self._size // 6
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#536991"))
            painter.drawEllipse(canvas.rect().adjusted(inset, inset, -inset, -inset))
        else:
            target = self._pixmap.scaled(self._size, self._size,
                                         Qt.KeepAspectRatio, Qt.SmoothTransformation)
            painter.drawPixmap((self._size - target.width()) // 2,
                               (self._size - target.height()) // 2, target)
        painter.end()

        self._surface = canvas
        self._static_mask = canvas.mask()

    def _use_static_mask(self):
        mask = self._static_mask
        if mask.isNull():
            self.clearMask()
        else:
            self.setMask(QRegion(mask))
        self.update()

    # ── 绘制 ──

    def paintEvent(self, event):
        surface = getattr(self, "_surface", None)
        if surface is None:
            return
        painter = QPainter(self)
        movie = self._movie if self._active_mask is not None else None
        frame = movie.currentPixmap() if movie else QPixmap()
        if frame.isNull():
            painter.drawPixmap(0, 0, surface)
        else:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawPixmap(self.rect(), frame, frame.rect())

    # ── 鼠标 ──

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._press_pos = event.globalPosition().toPoint()
            self._drag_origin = self._press_pos - self.frameGeometry().topLeft()
            self._moved = False
            self.setCursor(Qt.ClosedHandCursor)
        elif event.button() == Qt.RightButton:
            self.panel_requested.emit(self.frameGeometry())

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_origin = None
            self._moved = False
            self.setCursor(Qt.OpenHandCursor)
            self.skill_workbench_requested.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_origin is None:
            return
        point = event.globalPosition().toPoint()
        if (point - self._press_pos).manhattanLength() > 4:
            self._moved = True
        self.move(point - self._drag_origin)
        self.moved.emit()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        self.setCursor(Qt.OpenHandCursor)
        self._drag_origin = None
        if self._moved:
            if self._edge_snap:
                self._snap_to_edge()
            self.recover_position()
            self._save_position()
            self.moved.emit()

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if not delta:
            event.ignore()
            return
        size = max(MIN_SIZE, min(MAX_SIZE, self._size + (8 if delta > 0 else -8)))
        if size == self._size:
            event.accept()
            return
        self._apply_size(size)
        self.resized.emit(self._size)
        self._position_timer.start()
        self.moved.emit()
        event.accept()

    # ── 贴边 ──

    def _snap_to_edge(self):
        screen = QApplication.screenAt(self.frameGeometry().center()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        x, y = self.x(), self.y()
        right = area.x() + area.width() - self.width()
        bottom = area.y() + area.height() - self.height()
        if abs(x - area.left()) < SNAP_DISTANCE:
            x = area.left()
        elif abs(right - x) < SNAP_DISTANCE:
            x = right
        if abs(y - area.top()) < SNAP_DISTANCE:
            y = area.top()
        elif abs(bottom - y) < SNAP_DISTANCE:
            y = bottom
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    # ── 位置持久化 ──

    def _default_position(self):
        screen = QApplication.primaryScreen().availableGeometry()
        return QPoint(max(screen.left(), screen.right() - self._size - 40),
                      max(screen.top(), screen.bottom() - self._size - 60))

    def _restore_position(self):
        if self._config_path:
            loaded = load_checked(self._config_path, parse_position, None)
            self.position_warning = loaded.warning
            self._position_writable = loaded.writable
            if loaded.value:
                saved = loaded.value
                if saved.get("size", self._size) != self._size:
                    self._apply_size(saved["size"])
                self.move(saved["x"], saved["y"])
                self.recover_position(persist=False)
                return
        self.move(self._default_position())

    def recover_position(self, *, persist=True):
        areas = [screen.availableGeometry() for screen in QApplication.screens()]
        if areas and not sufficiently_visible(self.frameGeometry(), areas):
            self.move(self._default_position())
            if persist:
                self._position_timer.start()
            self.moved.emit()

    def reset_position(self):
        self.move(self._default_position())
        self._save_position()
        self.moved.emit()

    def flush_position(self):
        if self._position_timer.isActive():
            self._save_position()

    def _save_position(self):
        self._position_timer.stop()
        if not self._config_path or not self._position_writable:
            return
        try:
            write_json(self._config_path, {"x": self.x(), "y": self.y(), "size": self._size})
        except (OSError, RuntimeError, ValueError):
            logging.getLogger(__name__).exception("无法保存桌宠位置")

    def panel_anchor(self):
        """面板贴在桌宠右侧；右边放不下时由面板自己翻到左侧。"""
        return self.frameGeometry().topRight()
