"""居中搜索窗：Spotlight / Flow Launcher 那种形态。

独立窗口，不依赖桌宠位置；打开后输入即过滤，回车运行，Esc 关闭。
"""

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout, QWidget,
)

WIDTH = 620
CORNER = 16
INPUT_HEIGHT = 54
ROW_HEIGHT = 40
PADDING = 10


class SearchWindow(QWidget):
    target_chosen = Signal(object)

    def __init__(self, index, hide_ms=1200, parent=None):
        super().__init__(parent)
        self._index = index

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(WIDTH, INPUT_HEIGHT + PADDING * 2)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        layout.setSpacing(6)
        layout.setAlignment(Qt.AlignTop)

        self._input = QLineEdit()
        self._input.setPlaceholderText("输入软件名，回车运行…  Esc 关闭")
        self._input.setFixedHeight(INPUT_HEIGHT)
        self._input.setStyleSheet(
            """
            QLineEdit {
                border: none;
                background: transparent;
                color: #f4f4f8;
                font-size: 19px;
                padding: 0 8px;
                selection-background-color: rgba(90,140,255,0.55);
            }
            """
        )
        self._input.textChanged.connect(self._refresh)
        self._input.returnPressed.connect(self._commit_first)
        self._input.installEventFilter(self)
        layout.addWidget(self._input)

        self._results = QListWidget()
        self._results.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._results.setStyleSheet(
            """
            QListWidget {
                border: none;
                background: transparent;
                color: #e8e8ef;
                font-size: 14px;
                outline: none;
            }
            QListWidget::item { padding: 8px 10px; border-radius: 8px; }
            QListWidget::item:selected { background: rgba(90,140,255,0.45); }
            """
        )
        self._results.itemClicked.connect(self._commit_item)
        self._results.hide()
        layout.addWidget(self._results)

        # 与图标面板一致的收起方式：鼠标真正离开后自动关闭
        self._entered = False
        self._outside_clicked = False
        self._miss = 0
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(100)
        self._miss_limit = max(2, int(hide_ms / 100))
        self._auto_timer.timeout.connect(self._check_pointer)

    # ── 外观 ──

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(self.rect(), CORNER, CORNER)
        painter.fillPath(path, QColor(26, 26, 32, 245))
        painter.setPen(QPen(QColor(255, 255, 255, 34), 1))
        painter.drawPath(path)

    # ── 搜索 ──

    def _refresh(self, text):
        from core.search import search
        self._results.clear()
        if text.strip():
            for entry in search(text, self._index, limit=8):
                item = QListWidgetItem(entry.name)
                item.setData(Qt.UserRole, entry)
                self._results.addItem(item)
            if self._results.count():
                self._results.setCurrentRow(0)
        count = self._results.count()
        if count:
            self._results.setFixedHeight(count * ROW_HEIGHT + 6)
            self._results.show()
        else:
            self._results.hide()
        self._reflow()

    def _reflow(self):
        """高度按内容算，避免 adjustSize 在固定宽度下把窗口压扁。"""
        count = self._results.count()
        height = INPUT_HEIGHT + PADDING * 2
        if count:
            height += count * ROW_HEIGHT + 12
        self.setFixedSize(WIDTH, height)

    def _commit_first(self):
        if self._results.count():
            self._commit_item(self._results.item(0))
        elif self._input.text().strip():
            from core.search import search
            hits = search(self._input.text(), self._index, limit=1)
            if hits:
                self.target_chosen.emit(hits[0])

    def _commit_item(self, item):
        entry = item.data(Qt.UserRole)
        if entry:
            self.target_chosen.emit(entry)

    # ── 键盘 ──

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            self.dismiss()
            return True
        if obj is self._input and event.type() == QEvent.KeyPress:
            key = event.key()
            if key in (Qt.Key_Down, Qt.Key_Up) and self._results.count():
                row = self._results.currentRow()
                step = 1 if key == Qt.Key_Down else -1
                self._results.setCurrentRow(max(0, min(self._results.count() - 1, row + step)))
                return True
        return super().eventFilter(obj, event)

    def _force_foreground(self):
        """Qt 的 activateWindow 对 topmost Tool 窗口常被系统拒绝，借前台线程硬拉一次。"""
        try:
            import ctypes
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            hwnd = int(self.winId())
            current = kernel32.GetCurrentThreadId()
            fg = user32.GetForegroundWindow()
            threads = {user32.GetWindowThreadProcessId(fg, None) if fg else 0,
                       user32.GetWindowThreadProcessId(hwnd, None)}
            attached = []
            for thread in threads:
                if thread and thread != current and user32.AttachThreadInput(current, thread, True):
                    attached.append(thread)
            try:
                user32.SetForegroundWindow(hwnd)
                user32.BringWindowToTop(hwnd)
            finally:
                for thread in attached:
                    user32.AttachThreadInput(current, thread, False)
        except Exception:
            pass

    def _is_foreground(self):
        """用 Win32 前台窗口判断，Qt 的 isActiveWindow 在 Tool 窗口上可能不准。"""
        try:
            import ctypes
            return ctypes.windll.user32.GetForegroundWindow() == int(self.winId())
        except Exception:
            return True

    def dismiss(self):
        self._auto_timer.stop()
        self.hide()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.dismiss()
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.dismiss()

    def enterEvent(self, event):
        super().enterEvent(event)
        self._entered = True
        self._miss = 0

    def _check_pointer(self):
        """三种情况开始计时：鼠标离开窗口、点了别的窗口、或窗口已失去焦点。

        只有「从没进过窗口 + 窗口仍是前台」才不计时——那是正在用键盘打字。
        """
        if self.frameGeometry().contains(QCursor.pos()):
            self._miss = 0
            self._entered = True
            return
        if not self._entered and self._is_foreground():
            return
        self._miss += 1
        if self._miss >= self._miss_limit:
            self.dismiss()

    # ── 显示 ──

    def show_centered(self):
        self._input.clear()
        self._results.clear()
        self._results.hide()
        self._reflow()
        screen = QApplication.screenAt(self.cursor().pos()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        x = area.left() + (area.width() - self.width()) // 2
        y = area.top() + int(area.height() * 0.26)
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self._input.setFocus(Qt.OtherFocusReason)
        self._force_foreground()
        self._entered = False
        self._outside_clicked = False
        self._miss = 0
        self._auto_timer.start()
