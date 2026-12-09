"""Own the desktop's transient windows and recovery on monitor changes."""

from contextlib import contextmanager

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication


def sufficiently_visible(rect, areas):
    for area in areas:
        intersection = rect.intersected(area)
        if intersection.width() >= 40 and intersection.height() >= 40:
            return True
    return False


class WindowCoordinator(QObject):
    def __init__(self, pet, panel, search, parent=None):
        super().__init__(parent)
        self.pet, self.panel, self.search = pet, panel, search
        self.workbench = None
        self._modals = []
        self._recover_timer = QTimer(self)
        self._recover_timer.setSingleShot(True)
        self._recover_timer.timeout.connect(self.recover_positions)
        app = QApplication.instance()
        app.screenRemoved.connect(self._schedule_recovery)
        app.screenAdded.connect(self._follow_screen)
        for screen in app.screens():
            self._follow_screen(screen)

    def _follow_screen(self, screen):
        screen.availableGeometryChanged.connect(self._schedule_recovery)
        self._schedule_recovery()

    def _schedule_recovery(self, *_args):
        self._recover_timer.start(0)

    def recover_positions(self):
        self.pet.recover_position()
        if self.workbench and self.workbench.isVisible():
            self.workbench.recover_position()
        if self.search.isVisible():
            self.search.recover_position()
        dialog = self._modals[-1] if self._modals else None
        if dialog is not None and dialog.isVisible():
            areas = [screen.availableGeometry() for screen in QApplication.screens()]
            if not sufficiently_visible(dialog.frameGeometry(), areas):
                center = QApplication.primaryScreen().availableGeometry().center()
                dialog.move(center - dialog.rect().center())
        self.follow_pet()

    def restore_pet(self, *, reset=False):
        if reset:
            self.pet.reset_position()
        else:
            self.pet.recover_position()
        self.pet.show()
        self.pet.raise_()
        self._bring_modal_forward()

    def follow_pet(self):
        self.panel.move_to(self.pet.frameGeometry())

    def _bring_modal_forward(self):
        if not self._modals:
            return False
        dialog = QApplication.activeModalWidget() or self._modals[-1]
        if dialog is not None:
            dialog.raise_()
            dialog.activateWindow()
        # A native file picker may not expose its HWND as a Qt widget.
        return True

    @contextmanager
    def modal(self, dialog=None):
        self.panel.hide()
        self.search.dismiss()
        self._modals.append(dialog)
        try:
            yield
        finally:
            self._modals.pop()

    def show_panel(self, rect):
        if not self._bring_modal_forward():
            self.search.dismiss()
            self.panel.show_at(rect)

    def show_search(self):
        if not self._bring_modal_forward():
            self.panel.hide()
            self.search.show_centered()

    def show_workbench(self):
        if not self._bring_modal_forward():
            self.panel.hide()
            self.search.dismiss()
            self.workbench.show_centered()

    def hide_after_launch(self):
        if self.workbench and not self._modals:
            self.workbench.hide()
