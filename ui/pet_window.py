"""桌宠窗口：透明、无边框、置顶、可拖、可缩放、贴边吸附。"""

import json
import os

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QPainter, QPixmap, QRegion
from PySide6.QtWidgets import QApplication, QWidget

SNAP_DISTANCE = 24
MIN_SIZE = 72
MAX_SIZE = 320


class PetWindow(QWidget):
    """只负责形象和窗口行为；启动逻辑一律交给回调。"""

    panel_requested = Signal(QRect)      # 桌宠的全局矩形，面板据此定位
    resized = Signal(int)

    def __init__(self, avatar_path, size=140, config_path=None):
        super().__init__()
        self._config_path = config_path
        self._pixmap = QPixmap(avatar_path) if avatar_path else QPixmap()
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
        self.setCursor(Qt.OpenHandCursor)
        self._apply_size(size)
        self._restore_position()

    # ── 形象 ──

    def set_avatar(self, path):
        pixmap = QPixmap(path) if path else QPixmap()
        if pixmap.isNull():
            return
        self._pixmap = pixmap
        self.update()
        self._apply_mask()

    # ── 尺寸 ──

    def _apply_size(self, size):
        self._size = max(MIN_SIZE, min(MAX_SIZE, int(size)))
        self.setFixedSize(self._size, self._size)
        self._apply_mask()

    def _apply_mask(self):
        """按 alpha 生成遮罩：透明像素不接收点击，避免挡住下层窗口。"""
        if self._pixmap.isNull():
            return
        scaled = self._pixmap.scaled(self._size, self._size,
                                     Qt.KeepAspectRatio, Qt.SmoothTransformation)
        mask = scaled.mask()
        if not mask.isNull():
            self.setMask(QRegion(mask))

    # ── 绘制 ──

    def paintEvent(self, event):
        if self._pixmap.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        target = self._pixmap.scaled(self._size, self._size,
                                     Qt.KeepAspectRatio, Qt.SmoothTransformation)
        x = (self.width() - target.width()) // 2
        y = (self.height() - target.height()) // 2
        painter.drawPixmap(x, y, target)

    # ── 鼠标 ──

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._press_pos = event.globalPosition().toPoint()
            self._drag_origin = self._press_pos - self.frameGeometry().topLeft()
            self._moved = False
            self.setCursor(Qt.ClosedHandCursor)
        elif event.button() == Qt.RightButton:
            self.panel_requested.emit(self.frameGeometry())

    def mouseMoveEvent(self, event):
        if self._drag_origin is None:
            return
        point = event.globalPosition().toPoint()
        if (point - self._press_pos).manhattanLength() > 4:
            self._moved = True
        self.move(point - self._drag_origin)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        self.setCursor(Qt.OpenHandCursor)
        self._drag_origin = None
        if self._moved:
            self._snap_to_edge()
            self._save_position()

    def wheelEvent(self, event):
        step = 8 if event.angleDelta().y() > 0 else -8
        self._apply_size(self._size + step)
        self.resized.emit(self._size)
        self._save_position()

    # ── 贴边 ──

    def _snap_to_edge(self):
        screen = QApplication.screenAt(self.frameGeometry().center()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        x, y = self.x(), self.y()
        if abs(x - area.left()) < SNAP_DISTANCE:
            x = area.left()
        elif abs(area.right() - (x + self.width())) < SNAP_DISTANCE:
            x = area.right() - self.width()
        if abs(y - area.top()) < SNAP_DISTANCE:
            y = area.top()
        elif abs(area.bottom() - (y + self.height())) < SNAP_DISTANCE:
            y = area.bottom() - self.height()
        self.move(x, y)

    # ── 位置持久化 ──

    def _restore_position(self):
        screen = QApplication.primaryScreen().availableGeometry()
        default = QPoint(screen.right() - self._size - 40,
                         screen.bottom() - self._size - 60)
        position = default
        if self._config_path and os.path.exists(self._config_path):
            try:
                with open(self._config_path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                if all(isinstance(saved.get(k), int) for k in ("x", "y")):
                    position = QPoint(saved["x"], saved["y"])
                if isinstance(saved.get("size"), int):
                    self._apply_size(saved["size"])
            except (OSError, json.JSONDecodeError):
                pass
        self.move(position)

    def _save_position(self):
        if not self._config_path:
            return
        try:
            os.makedirs(os.path.dirname(self._config_path), exist_ok=True)
            with open(self._config_path, "w", encoding="utf-8") as f:
                json.dump({"x": self.x(), "y": self.y(), "size": self._size},
                          f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def panel_anchor(self):
        """面板贴在桌宠右侧；右边放不下时由面板自己翻到左侧。"""
        return self.frameGeometry().topRight()
