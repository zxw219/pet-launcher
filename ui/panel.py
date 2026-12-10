"""右键面板：多排智能体图标 + 末尾的技能选择和搜索按钮。

排布由配置里的 panel.rows 决定（每组 id 占一排），没列到的图标追加到最后一行。
面板只负责显示与收集点击，启动逻辑和搜索窗都由调用方处理。
"""

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QCursor, QIcon, QPainter, QPainterPath, QPen,
                           QPixmap)
from PySide6.QtWidgets import QApplication, QHBoxLayout, QToolButton, QVBoxLayout, QWidget

ICON_SIZE = 44
PANEL_PADDING = 10
SPACING = 6
CORNER = 14


class IconButton(QToolButton):
    """一个智能体图标：圆角、hover 变色；没有图标时退化成首字母。"""

    def __init__(self, icon_path, tooltip, parent=None):
        super().__init__(parent)
        self.setFixedSize(ICON_SIZE, ICON_SIZE)
        self.setToolTip(tooltip)
        self.setCursor(Qt.PointingHandCursor)
        self.setIconSize(QSize(32, 32))
        if icon_path:
            self.setIcon(QIcon(QPixmap(icon_path)))
        else:
            self.setText((tooltip or "?")[:1].upper())
        self.setStyleSheet(
            """
            QToolButton {
                border: 1px solid rgba(255,255,255,0.10);
                border-radius: 10px;
                background: rgba(255,255,255,0.06);
                color: #e8e8ef;
                font-size: 15px;
                font-weight: 600;
            }
            QToolButton:hover {
                background: rgba(255,255,255,0.18);
                border-color: rgba(255,255,255,0.28);
            }
            QToolButton:pressed { background: rgba(255,255,255,0.28); }
            """
        )


class _PanelGlyph(QToolButton):
    def __init__(self, tooltip, parent=None):
        super().__init__(parent)
        self.setFixedSize(ICON_SIZE, ICON_SIZE)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setStyleSheet(
            """
            QToolButton {
                border: 1px dashed rgba(255,255,255,0.22);
                border-radius: 10px;
                background: transparent;
            }
            QToolButton:hover { background: rgba(255,255,255,0.14); }
            """
        )


class SearchGlyph(_PanelGlyph):
    """虚线方框 + 手绘放大镜，避免 emoji 字体不可控。"""

    def __init__(self, parent=None):
        super().__init__("搜索并运行软件", parent)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(226, 226, 235), 1.8))
        painter.setBrush(Qt.NoBrush)
        cx, cy, radius = self.width() / 2 - 2.0, self.height() / 2 - 2.0, 7.0
        painter.drawEllipse(QPointF(cx - 1, cy - 1), radius, radius)
        start = QPointF(cx - 1 + radius * 0.72, cy - 1 + radius * 0.72)
        painter.drawLine(start, QPointF(cx + 7, cy + 7))


class SkillGlyph(_PanelGlyph):
    def __init__(self, parent=None):
        super().__init__("技能选择器（双击桌宠也可打开）", parent)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(226, 226, 235, 150), 1.5))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(QRectF(12, 11, 15, 18), 3, 3)
        painter.setPen(QPen(QColor(226, 226, 235), 1.5))
        painter.setBrush(QColor(36, 37, 46))
        painter.drawRoundedRect(QRectF(16, 15, 15, 18), 3, 3)
        star = QPainterPath(QPointF(24, 18.5))
        star.lineTo(25.5, 22.5)
        star.lineTo(29.5, 24)
        star.lineTo(25.5, 25.5)
        star.lineTo(24, 29.5)
        star.lineTo(22.5, 25.5)
        star.lineTo(18.5, 24)
        star.lineTo(22.5, 22.5)
        star.closeSubpath()
        painter.fillPath(star, QColor(180, 168, 255))


class SkillCenterGlyph(_PanelGlyph):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(152, 189, 255), 1.5))
        painter.setBrush(QColor(36, 48, 71))
        painter.drawRoundedRect(QRectF(11, 16, 22, 16), 3, 3)
        painter.drawLine(QPointF(12, 17), QPointF(12, 13))
        painter.drawLine(QPointF(12, 13), QPointF(21, 13))
        painter.drawLine(QPointF(21, 13), QPointF(24, 17))
        painter.drawLine(QPointF(16, 22), QPointF(28, 22))
        painter.drawLine(QPointF(16, 26), QPointF(24, 26))


class Panel(QWidget):
    agent_clicked = Signal(str)
    search_requested = Signal()
    skill_workbench_requested = Signal()
    skill_center_requested = Signal()
    dismissed = Signal()

    def __init__(self, icons, hide_ms=900, rows=None, parent=None, *, skill_center_name=None):
        super().__init__(parent)

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(PANEL_PADDING, PANEL_PADDING,
                                  PANEL_PADDING, PANEL_PADDING)
        layout.setSpacing(SPACING)
        layout.setAlignment(Qt.AlignTop)

        groups = self._group_icons(icons, rows)
        counts = []
        for index, group in enumerate(groups):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(SPACING)
            for icon in group:
                button = IconButton(icon.get("_avatar"), icon.get("name", ""))
                button.clicked.connect(lambda _=False, i=icon["id"]: self.agent_clicked.emit(i))
                row.addWidget(button)
            count = len(group)
            # 技能选择和搜索接在最后一排末尾
            if index == len(groups) - 1:
                self._skill_toggle = SkillGlyph()
                self._skill_toggle.clicked.connect(self.skill_workbench_requested.emit)
                row.addWidget(self._skill_toggle)
                if skill_center_name:
                    center = SkillCenterGlyph(skill_center_name)
                    center.clicked.connect(self.skill_center_requested.emit)
                    row.addWidget(center)
                    count += 1
                self._search_toggle = SearchGlyph()
                self._search_toggle.clicked.connect(self.search_requested.emit)
                row.addWidget(self._search_toggle)
                count += 2
            row.addStretch(1)
            layout.addLayout(row)
            counts.append(count)

        widest = max(counts)
        self.setFixedSize(widest * ICON_SIZE + (widest - 1) * SPACING + PANEL_PADDING * 2,
                          len(groups) * ICON_SIZE + (len(groups) - 1) * SPACING
                          + PANEL_PADDING * 2)

        # 鼠标离开（且不在桌宠上）后自动收起
        self._pet_rect = QRect()
        self._miss = 0
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(100)
        self._miss_limit = max(2, int(hide_ms / 100))
        self._auto_timer.timeout.connect(self._check_pointer)

    @staticmethod
    def _group_icons(icons, rows):
        """按 rows 里的 id 分组；未列出的图标按原顺序追加到最后一行。"""
        icons = list(icons)
        if not rows:
            return [icons] if icons else [[]]
        by_id = {icon["id"]: icon for icon in icons}
        used = set()
        groups = []
        for row_ids in rows:
            group = []
            for icon_id in row_ids:
                icon = by_id.get(icon_id)
                if icon is not None and icon_id not in used:
                    group.append(icon)
                    used.add(icon_id)
            if group:
                groups.append(group)
        rest = [icon for icon in icons if icon["id"] not in used]
        if rest:
            if groups:
                groups[-1] = groups[-1] + rest
            else:
                groups.append(rest)
        return groups or [[]]

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(self.rect(), CORNER, CORNER)
        painter.fillPath(path, QColor(28, 28, 34, 238))
        painter.setPen(QPen(QColor(255, 255, 255, 30), 1))
        painter.drawPath(path)

    def _place(self, pet_rect):
        anchor = pet_rect.center()
        screen = QApplication.screenAt(anchor) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        width, height = self.width(), self.height()
        x = pet_rect.right() + 12
        if x + width > area.right():
            x = pet_rect.left() - width - 12
        x = max(area.left(), min(x, area.x() + area.width() - width))
        y = max(area.top(), min(pet_rect.top(), area.y() + area.height() - height))
        self.move(x, y)

    def show_at(self, pet_rect):
        self._pet_rect = pet_rect
        self._place(pet_rect)
        self.show()
        self.raise_()
        self.activateWindow()
        self._miss = 0
        self._auto_timer.start()

    def move_to(self, pet_rect):
        """桌宠被拖动/缩放时跟着挪，不重新抢焦点也不重置关闭计时。"""
        self._pet_rect = pet_rect
        if self.isVisible():
            self._place(pet_rect)

    def _check_pointer(self):
        pos = QCursor.pos()
        if self.frameGeometry().contains(pos) or self._pet_rect.contains(pos):
            self._miss = 0
            return
        self._miss += 1
        if self._miss >= self._miss_limit:
            self._auto_timer.stop()
            self.hide()
            self.dismissed.emit()

    def hideEvent(self, event):
        self._auto_timer.stop()
        super().hideEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.hide()
            self.dismissed.emit()
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if self.isVisible():
            self.hide()
            self.dismissed.emit()
