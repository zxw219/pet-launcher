"""Let the focused editor handle IME keys before window-level actions."""

from weakref import WeakSet

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QDialog


class InputMethodGuard(QObject):
    def __init__(self, parent):
        super().__init__(parent)
        self._composing = WeakSet()
        self._committing = WeakSet()
        self._clear_commits = QTimer(self)
        self._clear_commits.setSingleShot(True)
        self._clear_commits.timeout.connect(self._committing.clear)

    def watch(self, widget):
        widget.installEventFilter(self)

    def reset(self):
        self._clear_commits.stop()
        self._composing.clear()
        self._committing.clear()

    def active(self, widget=None):
        if widget is None:
            return bool(self._composing or self._committing)
        return widget in self._composing or widget in self._committing

    def eventFilter(self, widget, event):
        if event.type() == QEvent.InputMethod:
            if event.preeditString():
                self._composing.add(widget)
                self._committing.discard(widget)
            elif widget in self._composing:
                self._composing.discard(widget)
                self._committing.add(widget)
                self._clear_commits.start(90)
        elif event.type() == QEvent.ShortcutOverride and self.active(widget):
            if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape, Qt.Key_Up, Qt.Key_Down):
                event.accept()
                return True
        return super().eventFilter(widget, event)


class EditorDialog(QDialog):
    def __init__(self, parent, flags):
        super().__init__(parent, flags)
        self.input_method = InputMethodGuard(self)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) or (
            event.key() == Qt.Key_Escape and self.input_method.active()
        ):
            event.accept()
            return
        super().keyPressEvent(event)
