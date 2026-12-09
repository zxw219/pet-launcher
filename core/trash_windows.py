"""Windows handles used by skill-trash transactions. No path-based move fallback."""

import ctypes as C
import msvcrt
import os
from contextlib import contextmanager
from ctypes import wintypes as W
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4


_INVALID = C.c_void_p(-1).value
_READ_ATTRIBUTES = 0x80
_TRAVERSE = 0x20
_DELETE = 0x10000
_SYNCHRONIZE = 0x100000
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_SHARE_READ = 1
_SHARE_WRITE = 2
_DIRECTORY = 0x10
_REPARSE = 0x400


class _UnicodeString(C.Structure):
    _fields_ = [("length", W.USHORT), ("maximum", W.USHORT), ("buffer", W.LPWSTR)]


class _ObjectAttributes(C.Structure):
    _fields_ = [("length", W.ULONG), ("root", W.HANDLE), ("name", C.POINTER(_UnicodeString)),
                ("flags", W.ULONG), ("descriptor", C.c_void_p), ("quality", C.c_void_p)]


class _IoStatus(C.Structure):
    _fields_ = [("status_or_pointer", C.c_void_p), ("information", C.c_size_t)]


class _RenameInfo(C.Structure):
    _fields_ = [("flags", W.ULONG), ("root", W.HANDLE), ("length", W.ULONG), ("name", W.WCHAR * 1)]


class _FileId(C.Structure):
    _fields_ = [("volume", C.c_uint64), ("identifier", C.c_ubyte * 16)]


class _FileInfo(C.Structure):
    _fields_ = [("attributes", W.DWORD), ("creation", W.FILETIME), ("access", W.FILETIME),
                ("write", W.FILETIME), ("serial", W.DWORD), ("size_high", W.DWORD),
                ("size_low", W.DWORD), ("links", W.DWORD), ("index_high", W.DWORD), ("index_low", W.DWORD)]


def _filetime(value):
    return (value.dwHighDateTime << 32) | value.dwLowDateTime


@dataclass(frozen=True)
class FileInfo:
    identity: tuple[int, str, int]
    attributes: int
    write_time: int
    size: int
    links: int

    @property
    def directory(self):
        return bool(self.attributes & _DIRECTORY)

    @property
    def reparse(self):
        return bool(self.attributes & _REPARSE)


class WindowsTrash:
    def __init__(self):
        kernel = self._kernel = C.WinDLL("kernel32", use_last_error=True)
        native = self._native = C.WinDLL("ntdll")
        kernel.CreateFileW.argtypes = (W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE)
        kernel.CreateFileW.restype = W.HANDLE
        kernel.CloseHandle.argtypes = (W.HANDLE,)
        kernel.CloseHandle.restype = W.BOOL
        kernel.GetFileInformationByHandle.argtypes = (W.HANDLE, C.POINTER(_FileInfo))
        kernel.GetFileInformationByHandle.restype = W.BOOL
        kernel.GetFileInformationByHandleEx.argtypes = (W.HANDLE, C.c_int, C.c_void_p, W.DWORD)
        kernel.GetFileInformationByHandleEx.restype = W.BOOL
        kernel.GetFinalPathNameByHandleW.argtypes = (W.HANDLE, W.LPWSTR, W.DWORD, W.DWORD)
        kernel.GetFinalPathNameByHandleW.restype = W.DWORD
        kernel.FindFirstChangeNotificationW.argtypes = (W.LPCWSTR, W.BOOL, W.DWORD)
        kernel.FindFirstChangeNotificationW.restype = W.HANDLE
        kernel.FindCloseChangeNotification.argtypes = (W.HANDLE,)
        kernel.FindCloseChangeNotification.restype = W.BOOL
        kernel.WaitForSingleObject.argtypes = (W.HANDLE, W.DWORD)
        kernel.WaitForSingleObject.restype = W.DWORD
        kernel.CreateMutexW.argtypes = (C.c_void_p, W.BOOL, W.LPCWSTR)
        kernel.CreateMutexW.restype = W.HANDLE
        native.NtCreateFile.argtypes = (C.POINTER(W.HANDLE), W.ULONG, C.POINTER(_ObjectAttributes),
                                      C.POINTER(_IoStatus), C.c_void_p, W.ULONG, W.ULONG, W.ULONG,
                                      W.ULONG, C.c_void_p, W.ULONG)
        native.NtCreateFile.restype = W.LONG
        native.NtSetInformationFile.argtypes = (W.HANDLE, C.POINTER(_IoStatus), C.c_void_p, W.ULONG, W.ULONG)
        native.NtSetInformationFile.restype = W.LONG
        native.RtlNtStatusToDosError.argtypes = (W.LONG,)
        native.RtlNtStatusToDosError.restype = W.ULONG

    def _check(self, status):
        if status != 0:
            raise C.WinError(self._native.RtlNtStatusToDosError(status))

    @contextmanager
    def exclusive(self, name):
        C.set_last_error(0)
        handle = self._kernel.CreateMutexW(None, False, "Local\\" + name)
        code = C.get_last_error()
        if not handle:
            raise C.WinError(code)
        try:
            if code == 183:
                raise OSError("回收站正由另一个进程操作，请重试")
            yield
        finally:
            self._kernel.CloseHandle(handle)

    @contextmanager
    def drive(self, path):
        handle = self._kernel.CreateFileW("\\\\?\\" + str(path), _READ_ATTRIBUTES | _TRAVERSE,
                                          _SHARE_READ | _SHARE_WRITE, None, 3, 0x02200000, None)
        if not handle or handle == _INVALID:
            raise C.WinError(C.get_last_error())
        try:
            self.verify_path(handle, path)
            yield handle
        finally:
            self._kernel.CloseHandle(handle)

    def _open_child(self, parent, name, *, directory=False, moving=False, reading=False, creating=False, writing=False):
        # RootDirectory + a single component keep an alias or reparse added
        # to an ancestor out of both the read path and the rename target.
        if not name or name in (".", "..") or any(char in name for char in "\\/:\0"):
            raise ValueError("需要单个文件系统名称")
        buffer = C.create_unicode_buffer(name)
        length = len(name.encode("utf-16-le"))
        text = _UnicodeString(length, length + 2, C.cast(buffer, W.LPWSTR))
        attrs = _ObjectAttributes(C.sizeof(_ObjectAttributes), parent, C.pointer(text), 0x1040, None, None)
        access = _READ_ATTRIBUTES | _SYNCHRONIZE
        if directory:
            access |= _TRAVERSE
        if moving:
            access |= _DELETE
        if reading:
            access |= _GENERIC_READ
        if writing:
            access |= _GENERIC_WRITE | _DELETE
        share = _SHARE_READ if moving or reading or writing else _SHARE_READ | _SHARE_WRITE
        # FILE_OPEN_REPARSE_POINT, FILE_SYNCHRONOUS_IO_NONALERT, optionally FILE_DIRECTORY_FILE.
        options = 0x200020 | (1 if directory else 0)
        handle = W.HANDLE()
        self._check(self._native.NtCreateFile(C.byref(handle), access, C.byref(attrs), C.byref(_IoStatus()),
                                             None, 0, share, 2 if creating else 1, options, None, 0))
        return handle.value

    @contextmanager
    def child(self, parent, name, *, directory=False, moving=False, creating=False):
        handle = self._open_child(parent, name, directory=directory, moving=moving, creating=creating)
        try:
            yield handle
        finally:
            self._kernel.CloseHandle(handle)

    @contextmanager
    def stream(self, parent, name):
        handle = self._open_child(parent, name, reading=True)
        try:
            info = self.info(handle)
            if info.directory or info.reparse or info.links != 1:
                raise ValueError(f"拒绝打开非独立普通文件 {name}")
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            handle = None
            with os.fdopen(fd, "rb") as stream:
                yield stream, info
        finally:
            if handle:
                self._kernel.CloseHandle(handle)

    def info(self, handle):
        details, file_id = _FileInfo(), _FileId()
        if (not self._kernel.GetFileInformationByHandle(handle, C.byref(details))
                or not self._kernel.GetFileInformationByHandleEx(handle, 18, C.byref(file_id), C.sizeof(file_id))):
            raise C.WinError(C.get_last_error())
        file_identity = (file_id.volume, bytes(file_id.identifier).hex(), _filetime(details.creation))
        return FileInfo(file_identity, details.attributes, _filetime(details.write),
                        (details.size_high << 32) | details.size_low, details.links)

    def verify_path(self, handle, expected):
        buffer = C.create_unicode_buffer(32768)
        length = self._kernel.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
        if not length or length >= len(buffer):
            raise C.WinError(C.get_last_error())
        actual = Path(buffer.value.removeprefix("\\\\?\\"))
        if actual != expected or self.info(handle).reparse:
            raise ValueError(f"目录指向别名、重解析点或已被替换：{expected}")

    @contextmanager
    def watch(self, directory):
        # Watch the entire candidate. Reads and last-access timestamp updates
        # intentionally do not signal, whereas name, content or attribute changes do.
        handle = self._kernel.FindFirstChangeNotificationW("\\\\?\\" + str(directory), True, 0x15f)
        if not handle or handle == _INVALID:
            raise C.WinError(C.get_last_error())
        try:
            yield handle
        finally:
            self._kernel.FindCloseChangeNotification(handle)

    def unchanged(self, watch):
        if self._kernel.WaitForSingleObject(watch, 0) != 258:  # WAIT_TIMEOUT = no pending change
            raise ValueError("确认后候选目录发生变动，已停止操作")

    def rename(self, source, parent, name):
        """FileRenameInformation with ReplaceIfExists=False and a held target parent."""
        self._rename(source, parent, name, replace=False)

    def _rename(self, source, parent, name, *, replace):
        if not name or name in (".", "..") or any(char in name for char in "\\/:\0"):
            raise ValueError("重命名目标必须是单个文件系统名称")
        data = name.encode("utf-16-le")
        buffer = C.create_string_buffer(max(C.sizeof(_RenameInfo), _RenameInfo.name.offset + len(data) + 2))
        info = _RenameInfo.from_buffer(buffer)
        info.flags = int(replace)
        info.root, info.length = parent, len(data)
        C.memmove(C.addressof(buffer) + _RenameInfo.name.offset, data, len(data))
        self._check(self._native.NtSetInformationFile(source, C.byref(_IoStatus()), buffer, len(buffer), 10))

    def write_manifest(self, parent, data):
        temporary = ".trash_manifest-" + uuid4().hex + ".tmp"
        handle = self._open_child(parent, temporary, creating=True, writing=True)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
        except OSError:
            self._kernel.CloseHandle(handle)
            raise
        with os.fdopen(fd, "wb") as stream:
            try:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
                self._rename(handle, parent, "trash_manifest.json", replace=True)
            except OSError:
                delete = C.c_ubyte(1)
                self._native.NtSetInformationFile(handle, C.byref(_IoStatus()), C.byref(delete), 1, 13)
                raise
