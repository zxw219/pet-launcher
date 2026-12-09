"""Fixed-height rows shared by the catalogue and history views."""

from dataclasses import dataclass
from html import escape

from PySide6.QtCore import QAbstractListModel, QModelIndex, QPoint, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPen
from PySide6.QtWidgets import QAbstractItemView, QListView, QStyle, QStyledItemDelegate

ROW_HEIGHT = 49
ROW_ROLE = Qt.UserRole + 1


@dataclass(frozen=True, slots=True)
class Row:
    key: str | tuple[str, str]
    title: str
    subtitle: str = ""
    badge: str = ""
    rating: str = ""
    tooltip: str = ""
    unavailable: bool = False
    chosen: bool = False
    primary: bool = False
    family: bool = False
    child: bool = False


class RowModel(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        self._indices = {}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        row = self.rows[index.row()]
        if role == ROW_ROLE:
            return row
        if role == Qt.DisplayRole:
            return row.title
        if role == Qt.AccessibleTextRole:
            selected = "主技能" if row.primary else "已选择" if row.chosen else ""
            return " · ".join(filter(None, (row.title, row.subtitle, row.badge, row.rating, selected)))
        if role == Qt.ToolTipRole:
            # Qt renders rich tooltip strings if they look like HTML.
            content = row.tooltip or "\n".join(filter(None, (row.title, row.subtitle)))
            return "<qt>" + escape(content).replace("\n", "<br>") + "</qt>"
        return None

    def _reindex(self):
        self._indices = {row.key: index for index, row in enumerate(self.rows)}

    def find(self, key):
        number = self._indices.get(key)
        return QModelIndex() if number is None else self.index(number, 0)

    def replace(self, rows):
        if rows == self.rows:
            return False
        self.beginResetModel()
        self.rows = rows
        self._reindex()
        self.endResetModel()
        return True

    def change(self, row):
        index = self.find(row.key)
        if index.isValid() and self.rows[index.row()] != row:
            self.rows[index.row()] = row
            self.dataChanged.emit(index, index, [ROW_ROLE, Qt.AccessibleTextRole, Qt.DisplayRole, Qt.ToolTipRole])

    def change_family(self, header, children, expanded):
        index = self.find(header.key)
        if not index.isValid() or not children:
            return
        first = index.row() + 1
        last = first + len(children) - 1
        if expanded:
            self.beginInsertRows(QModelIndex(), first, last)
            self.rows[first:first] = children
            self._reindex()
            self.endInsertRows()
        else:
            self.beginRemoveRows(QModelIndex(), first, last)
            del self.rows[first:last + 1]
            self._reindex()
            self.endRemoveRows()
        self.change(header)


class RowDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(200, ROW_HEIGHT)

    def paint(self, painter, option, index):
        row = index.data(ROW_ROLE)
        if row is None:
            return
        painter.save()
        active = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)
        rect = option.rect.adjusted(1, 1, -2, -2)
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        fill = "#2a3450" if active else "#292c3a" if hover else "#282a38" if row.family else "#22232d"
        border = "#b18aff" if row.primary else "#6f9aff" if row.chosen or active else "#393b4a"
        painter.setBrush(QColor(fill))
        painter.setPen(QPen(QColor(border), 2 if row.primary or row.chosen else 1))
        painter.drawRoundedRect(rect, 6, 6)
        content = rect.adjusted(20 if row.child else 9, 2, -9, -2)
        painter.setClipRect(content)
        font = QFont(option.font)
        metrics = QFontMetrics(font)
        left, right = content.left(), content.right()
        top = content.top() + 17
        bottom = content.top() + 35
        if row.rating:
            width = metrics.horizontalAdvance(row.rating)
            if right - left > width + 85:
                right -= width
                painter.setPen(QColor("#f5bd61"))
                painter.drawText(right, top, row.rating)
                right -= 8
        if row.badge:
            width = metrics.horizontalAdvance(row.badge) + 12
            if right - left > width + 85:
                right -= width
                badge = rect.adjusted(right - rect.left(), top - 15 - rect.top(),
                                      right + width - rect.right(), top + 4 - rect.bottom())
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor("#354263"))
                painter.drawRoundedRect(badge, 4, 4)
                painter.setPen(QColor("#d4e0ff"))
                painter.drawText(right + 6, top, row.badge)
                right -= 8
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor("#ee9b9b" if row.unavailable else "#f1f2f8"))
        painter.drawText(left, top, QFontMetrics(font).elidedText(row.title, Qt.ElideRight, max(0, right - left + 1)))
        painter.setFont(option.font)
        painter.setPen(QColor("#aeb5c8"))
        painter.drawText(left, bottom, metrics.elidedText(row.subtitle, Qt.ElideRight, content.width()))
        painter.restore()


class FixedRowView(QListView):
    def __init__(self, name):
        super().__init__()
        self.setAccessibleName(name)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setResizeMode(QListView.Adjust)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setMouseTracking(True)
        self.setItemDelegate(RowDelegate(self))
        self.setModel(RowModel(self))

    def current_key(self):
        row = self.currentIndex().data(ROW_ROLE)
        return row.key if row else ""

    def focus_row(self, key):
        index = self.model().find(key)
        if index.isValid():
            self.setCurrentIndex(index)
            self.scrollTo(index)

    def anchor(self):
        top = self.indexAt(QPoint(max(2, self.viewport().width() // 2), 0))
        row = top.data(ROW_ROLE)
        offset = -self.visualRect(top).top() if row else 0
        return self.current_key(), row.key if row else "", offset, self.verticalScrollBar().value()

    def restore(self, anchor, fallback=""):
        current, key, offset, position = anchor
        model = self.model()
        if not model.rowCount():
            return
        current = model.find(current)
        if not current.isValid():
            current = model.find(fallback)
        if current.isValid() and self.currentIndex() != current:
            self.setCurrentIndex(current)
        top = model.find(key)
        if not top.isValid():
            top = model.find(fallback)
        if top.isValid():
            self.scrollTo(top, QAbstractItemView.PositionAtTop)
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() + offset)
        else:
            self.verticalScrollBar().setValue(position)

    def set_rows(self, rows):
        anchor = self.anchor()
        if self.model().replace(rows):
            self.restore(anchor)
