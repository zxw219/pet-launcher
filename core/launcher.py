"""Win32 launch primitives and the cancellable Qt launch coordinator."""

import ctypes
import logging
import os
import subprocess
import uuid
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit
from xml.etree import ElementTree

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from core.background import LatestJob


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
ole32 = ctypes.WinDLL("ole32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SW_SHOWNORMAL = 1
SW_RESTORE = 9
WAIT_WINDOW_SECONDS = 15.0
ERROR_INSUFFICIENT_BUFFER = 122
LOG = logging.getLogger(__name__)


class LaunchState(str, Enum):
    FOCUSED = "focused"
    WAITING_WINDOW = "waiting_window"
    LAUNCH_ACCEPTED = "launch_accepted"
    DENIED = "denied"
    TIMEOUT = "timeout"
    NOT_FOUND = "not_found"
    CANCELLED = "cancelled"


FOCUSED = LaunchState.FOCUSED
DENIED = LaunchState.DENIED
NOT_FOUND = LaunchState.NOT_FOUND
STARTED = LaunchState.LAUNCH_ACCEPTED


def _bind(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


_bind(user32, "GetForegroundWindow", wintypes.HWND)
_bind(user32, "AllowSetForegroundWindow", wintypes.BOOL, wintypes.DWORD)
_bind(user32, "GetWindowThreadProcessId", wintypes.DWORD, wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_bind(user32, "IsWindowVisible", wintypes.BOOL, wintypes.HWND)
_bind(user32, "IsIconic", wintypes.BOOL, wintypes.HWND)
_bind(user32, "ShowWindowAsync", wintypes.BOOL, wintypes.HWND, ctypes.c_int)
_bind(user32, "SetForegroundWindow", wintypes.BOOL, wintypes.HWND)
_bind(user32, "GetWindow", wintypes.HWND, wintypes.HWND, wintypes.UINT)
_bind(user32, "GetWindowLongPtrW", ctypes.c_ssize_t, wintypes.HWND, ctypes.c_int)
_bind(user32, "GetWindowTextLengthW", ctypes.c_int, wintypes.HWND)
_bind(user32, "GetWindowRect", wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT))
_bind(user32, "MonitorFromWindow", wintypes.HMONITOR, wintypes.HWND, wintypes.DWORD)
_bind(dwmapi, "DwmGetWindowAttribute", wintypes.LONG, wintypes.HWND, wintypes.DWORD,
      ctypes.c_void_p, wintypes.DWORD)
_bind(kernel32, "OpenProcess", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_bind(kernel32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
_bind(kernel32, "QueryFullProcessImageNameW", wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD,
      wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
_bind(shell32, "ShellExecuteW", ctypes.c_ssize_t, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
      wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int)
_bind(kernel32, "GetPackagesByPackageFamily", wintypes.LONG, wintypes.LPCWSTR,
      ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.LPWSTR),
      ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR)
_bind(kernel32, "GetPackagePathByFullName", wintypes.LONG, wintypes.LPCWSTR,
      ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR)
_bind(ole32, "CoInitializeEx", wintypes.LONG, ctypes.c_void_p, wintypes.DWORD)


def current_integrity_rid():
    """Read the current process token's mandatory integrity SID on Windows 10/11."""
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    get_info = _bind(advapi, "GetTokenInformation", wintypes.BOOL, wintypes.HANDLE, ctypes.c_int,
                     ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    count = _bind(advapi, "GetSidSubAuthorityCount", ctypes.POINTER(ctypes.c_ubyte), ctypes.c_void_p)
    authority = _bind(advapi, "GetSidSubAuthority", ctypes.POINTER(wintypes.DWORD),
                      ctypes.c_void_p, wintypes.DWORD)
    token = wintypes.HANDLE(-4)  # GetCurrentProcessToken pseudo-handle
    size = wintypes.DWORD()
    get_info(token, 25, None, 0, ctypes.byref(size))  # TokenIntegrityLevel
    if not size.value:
        return None
    label = ctypes.create_string_buffer(size.value)
    if not get_info(token, 25, label, size.value, ctypes.byref(size)):
        return None
    sid = ctypes.c_void_p.from_buffer(label).value
    return authority(sid, count(sid)[0] - 1)[0]


class Target:
    def __init__(self, kind, path, workdir=None, args=None):
        self.kind = kind
        self.path = os.path.normpath(path) if kind in ("exe", "lnk") else path
        self.workdir = workdir or (os.path.dirname(self.path) if kind in ("exe", "lnk") else None)
        self.args = tuple(args or ())

    @property
    def key(self):
        path = _image_key(self.path) if self.kind in ("exe", "lnk") else self.path.casefold()
        return self.kind, path, self.args


def _image_key(path):
    return os.path.normcase(os.path.abspath(path))


def _process_path(pid):
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buffer))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
        if ctypes.get_last_error() == ERROR_INSUFFICIENT_BUFFER:
            buffer = ctypes.create_unicode_buffer(32768)
            size.value = len(buffer)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return buffer.value
    finally:
        kernel32.CloseHandle(handle)
    return ""


def _window_pid(hwnd):
    pid = wintypes.DWORD()
    if hwnd:
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _iter_windows():
    found = []
    paths = {}
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback_type
    def callback(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            pid = _window_pid(hwnd)
            if pid:
                if pid not in paths:
                    paths[pid] = _process_path(pid)
                found.append((hwnd, pid, paths[pid]))
        return True

    _bind(user32, "EnumWindows", wintypes.BOOL, callback_type, wintypes.LPARAM)(callback, 0)
    return found


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    image: str
    owned: bool = False
    cloaked: bool = False
    tool: bool = False
    titled: bool = True
    area: int = 0
    on_screen: bool = True
    minimized: bool = False

    @property
    def score(self):
        return (32 * (not self.owned) + 16 * (not self.tool) + 8 * self.titled
                + 4 * (self.on_screen or self.minimized) + 2 * (self.area >= 16000) + (self.area > 0))


@dataclass(frozen=True)
class Match:
    window: Window | None = None
    ambiguous: bool = False


def choose_window(candidates, foreground):
    eligible = [window for window in candidates if not window.cloaked]
    if not eligible:
        return Match()
    main = [window for window in eligible if not window.owned and not window.tool and window.titled
            and (window.minimized or (window.on_screen and window.area >= 16000))]
    if len(main) > 1:
        current = next((window for window in main if window.hwnd == foreground), None)
        return Match(current, current is None)
    ranked = sorted(main or eligible, key=lambda window: window.score, reverse=True)
    winner = ranked[0]
    if winner.tool or (not winner.titled and not winner.area and not winner.minimized):
        return Match()
    if len(ranked) > 1 and ranked[1].score == winner.score:
        return Match(ambiguous=True)
    return Match(winner)


def _describe_window(hwnd, pid, image):
    rect = wintypes.RECT()
    area = 0
    if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
    cloaked = wintypes.DWORD()
    dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    style = user32.GetWindowLongPtrW(hwnd, -20)
    return Window(hwnd, pid, image, bool(user32.GetWindow(hwnd, 4)), bool(cloaked.value),
                  bool(style & (0x80 | 0x08000000)), bool(user32.GetWindowTextLengthW(hwnd)), area,
                  bool(user32.MonitorFromWindow(hwnd, 0)), bool(user32.IsIconic(hwnd)))


def _locate(image):
    if not image:
        return Match()
    key = _image_key(image)
    candidates = [_describe_window(hwnd, pid, path) for hwnd, pid, path in _iter_windows()
                  if path and _image_key(path) == key]
    return choose_window(candidates, user32.GetForegroundWindow())


def find_window(target_path):
    window = _locate(target_path).window
    return window.hwnd if window else 0


def is_foreground_window(hwnd):
    return bool(hwnd) and user32.GetForegroundWindow() == hwnd


def focus_window(hwnd, *, restore=True):
    """Ask Windows to activate a window without joining its input queue."""
    if not hwnd:
        return False
    if restore and user32.IsIconic(hwnd):
        user32.ShowWindowAsync(hwnd, SW_RESTORE)
    return is_foreground_window(hwnd) or bool(user32.SetForegroundWindow(hwnd))


class _Guid(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_ubyte * 16)]


def _guid(value):
    return _Guid.from_buffer_copy(uuid.UUID(value).bytes_le)


_bind(ole32, "CoCreateInstance", wintypes.LONG, ctypes.POINTER(_Guid), ctypes.c_void_p,
      wintypes.DWORD, ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_void_p))


def _com_call(interface, slot, result, *arguments):
    table = ctypes.cast(interface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *arguments)(table[slot])


@contextmanager
def _com_object(class_id, interface_id, context):
    status = ole32.CoInitializeEx(None, 2)
    if status < 0:
        raise OSError(f"COM initialization failed ({status:#x})")
    interface = ctypes.c_void_p()
    try:
        result = ole32.CoCreateInstance(ctypes.byref(_guid(class_id)), None, context,
                                        ctypes.byref(_guid(interface_id)), ctypes.byref(interface))
        if result < 0 or not interface:
            raise OSError(f"COM activation failed ({result:#x})")
        yield interface
    finally:
        if interface:
            _com_call(interface, 2, wintypes.ULONG)(interface)
        ole32.CoUninitialize()


def resolve_shortcut(path):
    """Read IShellLink/IPersistFile without invoking Resolve or writing the link."""
    try:
        with _com_object("00021401-0000-0000-c000-000000000046",
                         "000214f9-0000-0000-c000-000000000046", 1) as link:
            persist = ctypes.c_void_p()
            query = _com_call(link, 0, wintypes.LONG, ctypes.POINTER(_Guid),
                              ctypes.POINTER(ctypes.c_void_p))
            result = query(link, ctypes.byref(_guid("0000010b-0000-0000-c000-000000000046")),
                           ctypes.byref(persist))
            if result < 0 or not persist:
                return None
            try:
                load = _com_call(persist, 5, wintypes.LONG, wintypes.LPCWSTR, wintypes.DWORD)
                if load(persist, os.path.abspath(path), 0) < 0:
                    return None
                buffer = ctypes.create_unicode_buffer(32768)
                get_path = _com_call(link, 3, wintypes.LONG, wintypes.LPWSTR, ctypes.c_int,
                                     ctypes.c_void_p, wintypes.DWORD)
                if get_path(link, buffer, len(buffer), None, 4) == 0 and buffer.value:
                    target = Path(os.path.expandvars(buffer.value))
                    if target.is_absolute() and target.suffix.lower() == ".exe" and target.is_file():
                        return str(target.resolve())
            finally:
                _com_call(persist, 2, wintypes.ULONG)(persist)
    except (OSError, RuntimeError, ValueError):
        LOG.debug("无法读取快捷方式", exc_info=True)
    return None


def _package_roots(family):
    count, size = wintypes.UINT(), wintypes.UINT()
    result = kernel32.GetPackagesByPackageFamily(family, ctypes.byref(count), None,
                                                 ctypes.byref(size), None)
    if result != ERROR_INSUFFICIENT_BUFFER or not (count.value and size.value):
        return
    names = (wintypes.LPWSTR * count.value)()
    buffer = ctypes.create_unicode_buffer(size.value)
    if kernel32.GetPackagesByPackageFamily(family, ctypes.byref(count), names,
                                          ctypes.byref(size), buffer):
        return
    for package in names[:count.value]:
        length = wintypes.UINT()
        if kernel32.GetPackagePathByFullName(package, ctypes.byref(length), None) != ERROR_INSUFFICIENT_BUFFER:
            continue
        location = ctypes.create_unicode_buffer(length.value)
        if kernel32.GetPackagePathByFullName(package, ctypes.byref(length), location) == 0:
            yield Path(location.value)


def _manifest_executable(root, app_id):
    root = root.resolve()
    manifest = ElementTree.parse(root / "AppxManifest.xml").getroot()
    for app in manifest.findall("./{*}Applications/{*}Application"):
        executable = app.get("Executable")
        if app.get("Id", "").casefold() == app_id.casefold() and executable:
            image = (root / executable).resolve()
            if image.is_relative_to(root) and image.suffix.lower() == ".exe" and image.is_file():
                return str(image)
    return None


def resolve_packaged_executable(aumid):
    family, separator, app_id = aumid.partition("!")
    if not (family and separator and app_id):
        return None
    images = set()
    for root in _package_roots(family):
        try:
            image = _manifest_executable(root, app_id)
            if image:
                images.add(image)
        except (OSError, ValueError, RuntimeError, ElementTree.ParseError):
            LOG.debug("无法读取 Store 包主程序", exc_info=True)
    return next(iter(images)) if len(images) == 1 else None


def _activate_package(aumid, cancelled=None):
    try:
        with _com_object("45ba127d-10a8-46ea-8ab7-56ea9078943c",
                         "2e941141-7f97-4756-ba1d-9decde894a3d", 4) as manager:
            activate = _com_call(manager, 3, wintypes.LONG, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                 wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
            pid = wintypes.DWORD()
            if cancelled is not None and cancelled.is_set():
                return False
            return activate(manager, aumid, None, 2, ctypes.byref(pid)) >= 0
    except OSError:
        LOG.debug("Store 应用激活接口不可用", exc_info=True)
        return False


def _start(target, cancelled=None):
    try:
        if cancelled is not None and cancelled.is_set():
            return False
        if target.kind == "uwp":
            return _activate_package(target.path, cancelled)
        if target.kind in ("url", "lnk"):
            os.startfile(target.path)
            return True
        if target.kind == "exe":
            args = subprocess.list2cmdline(target.args) if target.args else None
            return shell32.ShellExecuteW(None, "open", target.path, args, target.workdir, SW_SHOWNORMAL) > 32
    except OSError:
        LOG.warning("系统未接受 %s 启动请求", target.kind, exc_info=True)
    return False


def launch(target):
    """Submit a Shell request without waiting for or claiming a foreground window."""
    return (STARTED if _start(target) else NOT_FOUND), 0


@dataclass(frozen=True)
class Prepared:
    target: Target
    image: str | None


class WindowsLaunch:
    @staticmethod
    def resolve(target):
        if target.kind in ("exe", "lnk") and not Path(target.path).is_file():
            return None
        if target.kind == "exe":
            return Prepared(target, str(Path(target.path).resolve()))
        if target.kind == "lnk":
            return Prepared(target, resolve_shortcut(target.path))
        if target.kind == "uwp":
            return Prepared(target, resolve_packaged_executable(target.path))
        return Prepared(target, None)

    @staticmethod
    def locate(prepared):
        return _locate(prepared.image)

    start = staticmethod(_start)

    @staticmethod
    def same_window(window):
        path = _process_path(window.pid)
        return (_window_pid(window.hwnd) == window.pid and bool(path)
                and _image_key(path) == _image_key(window.image))

    def restore(self, window, cancelled):
        if not self.same_window(window) or cancelled.is_set():
            return False
        return not self.minimized(window) or bool(user32.ShowWindowAsync(window.hwnd, SW_RESTORE))

    @staticmethod
    def minimized(window):
        return bool(user32.IsIconic(window.hwnd))

    def focus(self, window, cancelled):
        return (self.same_window(window) and not cancelled.is_set()
                and focus_window(window.hwnd, restore=False))

    @staticmethod
    def foreground(window):
        return (_window_pid(window.hwnd) == window.pid and is_foreground_window(window.hwnd))


@dataclass(frozen=True)
class LaunchUpdate:
    state: LaunchState
    final: bool
    hwnd: int = 0
    detail: str = ""


@dataclass
class _Request:
    target: Target
    callback: object
    deadline: float
    phase: str = "resolve"
    prepared: Prepared | None = None
    window: Window | None = None
    accepted: bool = False
    step_deadline: float = 0.0
    busy: bool = False


class LaunchController(QObject):
    """Keep scheduling and foreground confirmation on Qt, with a single native worker."""

    waiting_changed = Signal(bool)

    def __init__(self, parent=None, *, backend=None, wait_seconds=WAIT_WINDOW_SECONDS, clock=monotonic):
        super().__init__(parent)
        self._native = backend if backend is not None else WindowsLaunch()
        self._clock = clock
        self._wait = wait_seconds
        self._current = None
        self._closed = False
        self._work = LatestJob("pet-launch", self)
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._tick)

    def pending_for(self, target):
        return self._current is not None and self._current.target.key == target.key

    def request(self, target, callback):
        if self._closed or self.pending_for(target):
            return False
        self.cancel()
        request = _Request(target, callback, self._clock() + self._wait)
        self._current = request
        self._timer.start()
        self.waiting_changed.emit(True)
        callback(LaunchUpdate(LaunchState.WAITING_WINDOW, False))
        if self._current is request:
            self._run(request, lambda _: self._native.resolve(target), self._resolved)
        return True

    def cancel(self):
        if self._current is not None:
            self._finish(self._current, LaunchState.CANCELLED)

    def close(self):
        self._closed = True
        self._current = None
        self._timer.stop()
        self._work.close()

    def _run(self, request, work, complete):
        request.busy = True

        def done(result, error):
            if request is not self._current:
                return
            request.busy = False
            if self._expired(request):
                return
            if error is not None:
                status = LaunchState.DENIED if request.window else LaunchState.NOT_FOUND
                self._finish(request, status, "Windows 请求失败")
            else:
                complete(request, result)

        self._work.submit(lambda cancelled: None if cancelled.is_set() else work(cancelled), done)

    def _resolved(self, request, prepared):
        if prepared is None:
            self._finish(request, LaunchState.NOT_FOUND)
            return
        request.prepared = prepared
        if prepared.image:
            self._probe(request)
        else:
            self._start_request(request, wait_for_match=False)

    def _probe(self, request):
        self._run(request, lambda _: self._native.locate(request.prepared), self._matched)

    def _matched(self, request, match):
        if match.ambiguous:
            if request.target.kind == "uwp":
                if request.accepted:
                    self._finish(request, LaunchState.LAUNCH_ACCEPTED, "无法唯一识别目标窗口")
                else:
                    self._start_request(request, wait_for_match=False)
            else:
                self._finish(request, LaunchState.DENIED, "发现多个目标窗口，请手动选择")
        elif match.window:
            request.window = match.window
            self._run(request, lambda cancelled: self._native.restore(match.window, cancelled), self._restored)
        elif not request.accepted:
            self._start_request(request, wait_for_match=True)

    def _start_request(self, request, *, wait_for_match):
        def started(active, accepted):
            if not accepted:
                self._finish(active, LaunchState.NOT_FOUND, "系统未接受启动请求")
                return
            active.accepted = True
            if wait_for_match:
                active.phase = "window"
                active.callback(LaunchUpdate(LaunchState.LAUNCH_ACCEPTED, False))
            else:
                self._finish(active, LaunchState.LAUNCH_ACCEPTED)
        self._run(request, lambda cancelled: self._native.start(request.target, cancelled), started)

    def _restored(self, request, ok):
        if not ok:
            self._finish(request, LaunchState.DENIED, "窗口未能还原")
            return
        request.phase = "restore"
        request.step_deadline = min(request.deadline, self._clock() + 1.0)
        self._tick()

    def _focused(self, request, ok):
        if not ok:
            self._finish(request, LaunchState.DENIED)
            return
        request.phase = "foreground"
        request.step_deadline = min(request.deadline, self._clock() + 0.75)
        self._tick()

    def _verified(self, request, valid):
        if valid and self._native.foreground(request.window):
            self._finish(request, LaunchState.FOCUSED, hwnd=request.window.hwnd)

    def _expired(self, request):
        now = self._clock()
        if request.phase in ("restore", "foreground") and now >= request.step_deadline:
            self._finish(request, LaunchState.DENIED)
            return True
        if now >= request.deadline:
            if request.accepted and request.target.kind == "uwp":
                self._finish(request, LaunchState.LAUNCH_ACCEPTED)
            else:
                self._finish(request, LaunchState.TIMEOUT)
            return True
        return False

    def _tick(self):
        request = self._current
        if request is None or self._expired(request) or request.busy:
            return
        if request.phase == "window":
            self._probe(request)
        elif request.phase == "restore" and not self._native.minimized(request.window):
            self._run(request, lambda cancelled: self._native.focus(request.window, cancelled), self._focused)
        elif request.phase == "foreground" and self._native.foreground(request.window):
            self._run(request, lambda _: self._native.same_window(request.window), self._verified)

    def _finish(self, request, state, detail="", hwnd=0):
        self._current = None
        self._timer.stop()
        self._work.cancel()
        self.waiting_changed.emit(False)
        request.callback(LaunchUpdate(state, True, hwnd, detail))


def find_chrome_executable(env=None):
    source = os.environ if env is None else env
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        root = source.get(key)
        if root:
            candidate = os.path.join(root, "Google", "Chrome", "Application", "chrome.exe")
            if os.path.isfile(candidate):
                return candidate
    return None


def open_url_in_chrome(url):
    try:
        valid = (isinstance(url, str) and url.lower().startswith("https://") and not any(c.isspace() for c in url)
                 and "\0" not in url and urlsplit(url).hostname)
    except ValueError:
        valid = False
    if not valid:
        return DENIED, "原版网站入口仅支持有效的 HTTPS 地址。"
    chrome = find_chrome_executable()
    if chrome:
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen([chrome, "--new-window", url], creationflags=flags)
        except OSError as exc:
            return DENIED, f"无法打开 Chrome 新窗口：{exc}"
        return STARTED, "已请求在 Chrome 新窗口打开原版网站。"
    result, _hwnd = launch(Target("url", url))
    if result == STARTED:
        return result, "未检测到 Chrome，已请求使用系统默认浏览器打开。"
    return result, "未检测到 Chrome，系统默认浏览器打开失败。"
