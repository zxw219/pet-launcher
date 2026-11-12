"""统一启动管线。

全项目唯一允许调用 ShellExecuteW / SetForegroundWindow 的地方。
输入一个 Target，输出一个结果码：

    focused      已运行，窗口已提到前台
    started      未运行，已启动并等到窗口
    started_slow 已启动，但超时没等到窗口
    not_found    目标路径不存在
    denied       找到窗口但抢前台失败（跨虚拟桌面等）
"""

import ctypes
import os
import subprocess
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SW_SHOWNORMAL = 1
SW_RESTORE = 9

FOCUSED = "focused"
STARTED = "started"
STARTED_SLOW = "started_slow"
NOT_FOUND = "not_found"
DENIED = "denied"

WAIT_WINDOW_SECONDS = 15.0
POLL_INTERVAL = 0.25

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


class Target:
    """一个可执行的启动目标。kind 决定怎么启动、怎么匹配。"""

    __slots__ = ("kind", "path", "workdir", "args")

    def __init__(self, kind, path, workdir=None, args=None):
        self.kind = kind
        self.path = os.path.normpath(path) if kind in ("exe", "lnk") else path
        self.workdir = workdir or (
            os.path.dirname(self.path) if kind in ("exe", "lnk") else None
        )
        self.args = list(args or [])

    def __repr__(self):
        return f"Target({self.kind}, {self.path})"


def _process_path(pid):
    """取进程的可执行文件全路径；拿不到返回空串。"""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
    finally:
        kernel32.CloseHandle(handle)
    return ""


def _iter_windows():
    """遍历所有可见顶层窗口，产出 (hwnd, pid, exe_path)。"""
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            found.append((hwnd, pid.value, _process_path(pid.value)))
        return True

    user32.EnumWindows(callback, 0)
    return found


def find_window(target_path):
    """按 exe 全路径找已运行且带窗口的进程，返回 hwnd（0 表示没有）。"""
    wanted = os.path.normcase(os.path.abspath(target_path))
    for hwnd, _pid, path in _iter_windows():
        if path and os.path.normcase(os.path.abspath(path)) == wanted:
            return hwnd
    return 0


def focus_window(hwnd):
    """还原并提到前台。抢前台失败返回 False。

    用 AttachThreadInput 借前台线程的输入队列，避免 keybd_event 那类副作用。
    """
    if not hwnd:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    else:
        user32.ShowWindow(hwnd, SW_SHOWNORMAL)

    foreground = user32.GetForegroundWindow()
    if foreground == hwnd:
        return True

    current = kernel32.GetCurrentThreadId()
    fg_thread = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
    target_thread = user32.GetWindowThreadProcessId(hwnd, None)

    attached = []
    for thread in {fg_thread, target_thread}:
        if thread and thread != current and user32.AttachThreadInput(current, thread, True):
            attached.append(thread)
    try:
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
    finally:
        for thread in attached:
            user32.AttachThreadInput(current, thread, False)

    return user32.GetForegroundWindow() == hwnd


def _start(target):
    """真正启动进程。失败返回 False。"""
    if target.kind == "uwp":
        # Store 应用只能由 explorer 代劳；os.startfile 对 shell: 会静默失败
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + target.path])
        return True
    if target.kind == "url":
        os.startfile(target.path)
        return True
    if not os.path.exists(target.path):
        return False
    if target.kind == "lnk":
        os.startfile(target.path)
        return True

    params = " ".join(f'"{a}"' for a in target.args) if target.args else None
    code = shell32.ShellExecuteW(
        None, "open", target.path, params, target.workdir, SW_SHOWNORMAL
    )
    return code > 32


def launch(target, wait_seconds=WAIT_WINDOW_SECONDS):
    """执行一次启动或唤醒，返回 (结果码, hwnd)。"""
    if target.kind in ("exe", "lnk") and not os.path.exists(target.path):
        return NOT_FOUND, 0

    if target.kind in ("exe", "lnk"):
        hwnd = find_window(target.path)
        if hwnd:
            return (FOCUSED if focus_window(hwnd) else DENIED), hwnd

    if not _start(target):
        return NOT_FOUND, 0

    if target.kind not in ("exe", "lnk"):
        return STARTED, 0

    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        time.sleep(POLL_INTERVAL)
        hwnd = find_window(target.path)
        if hwnd:
            focus_window(hwnd)
            return STARTED, hwnd
    return STARTED_SLOW, 0
