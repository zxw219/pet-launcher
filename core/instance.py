"""A per-installation Windows mutex with a local wake notification."""

import ctypes
import hashlib
import os
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QEventLoop, QObject, QTimer, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket


class SingleInstance(QObject):
    wake_requested = Signal()

    def __init__(self, root, parent=None):
        super().__init__(parent)
        scope = os.path.normcase(str(Path(root).resolve()) + "|" + str(Path.home()))
        self.name = "pet-launcher-" + hashlib.sha256(scope.encode()).hexdigest()[:32]
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
        self._kernel.CreateMutexW.restype = wintypes.HANDLE
        self._kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        self._handle = None
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.UserAccessOption)
        self._server.newConnection.connect(self._wake)

    def acquire(self):
        ctypes.set_last_error(0)
        handle = self._kernel.CreateMutexW(None, False, "Local\\" + self.name)
        error = ctypes.get_last_error()
        if not handle:
            raise ctypes.WinError(error)
        if error == 183:  # ERROR_ALREADY_EXISTS
            self._kernel.CloseHandle(handle)
            self._notify_existing()
            return False
        self._handle = handle
        if not self._server.listen(self.name):
            error = self._server.errorString()
            self.close()
            raise OSError(f"无法启动单实例唤醒通道：{error}")
        return True

    def _notify_existing(self):
        socket = QLocalSocket()
        loop = QEventLoop()
        retry = QTimer()
        retry.setInterval(40)
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(loop.quit)
        socket.connected.connect(loop.quit)

        def connect():
            socket.abort()
            socket.connectToServer(self.name)

        retry.timeout.connect(connect)
        connect()
        if socket.state() != QLocalSocket.ConnectedState:
            retry.start()
            deadline.start(750)
            loop.exec()
        socket.abort()

    def _wake(self):
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            socket.disconnectFromServer()
            socket.deleteLater()
            self.wake_requested.emit()

    def close(self):
        self._server.close()
        if self._handle:
            self._kernel.CloseHandle(self._handle)
            self._handle = None
