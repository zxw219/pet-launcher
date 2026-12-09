"""One cooperative worker and one pending request, with results delivered on Qt's thread."""

import logging
from threading import Condition, Event, Thread

from PySide6.QtCore import QObject, Qt, Signal, Slot


class LatestJob(QObject):
    _completed = Signal(int, object, object)

    def __init__(self, name, parent=None):
        super().__init__(parent)
        self._name = name
        self._condition = Condition()
        self._serial = 0
        self._pending = None
        self._active = None
        self._callback = None
        self._closed = False
        self._thread = None
        self._completed.connect(self._deliver, Qt.QueuedConnection)

    def submit(self, work, callback):
        with self._condition:
            if self._closed:
                return
            if self._active is not None:
                self._active.set()
            self._serial += 1
            self._pending = (self._serial, Event(), work)
            self._callback = callback
            if self._thread is None:
                self._thread = Thread(target=self._run, name=self._name, daemon=True)
                self._thread.start()
            self._condition.notify()

    def cancel(self):
        with self._condition:
            self._invalidate()

    def close(self):
        with self._condition:
            self._invalidate()
            self._closed = True
            self._condition.notify()

    def wait(self, seconds):
        if self._thread is not None:
            self._thread.join(seconds)

    def _invalidate(self):
        self._serial += 1
        self._pending = None
        self._callback = None
        if self._active is not None:
            self._active.set()

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._pending is not None)
                if self._closed:
                    return
                serial, cancelled, work = self._pending
                self._pending = None
                self._active = cancelled
            result, error = None, None
            try:
                result = work(cancelled)
            except Exception as exc:
                error = exc
                if not cancelled.is_set():
                    logging.getLogger(__name__).exception("后台任务失败 (%s)", self._name)
            with self._condition:
                self._active = None
                if not self._closed and serial == self._serial and not cancelled.is_set():
                    self._completed.emit(serial, result, error)

    @Slot(int, object, object)
    def _deliver(self, serial, result, error):
        if serial == self._serial and self._callback is not None:
            callback, self._callback = self._callback, None
            callback(result, error)
