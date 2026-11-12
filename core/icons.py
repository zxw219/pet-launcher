"""从 exe / lnk 提取高分辨率图标，转成 PNG。

优先 256px（SHDefExtractIconW），兜底用系统图像列表；失败返回 None。
结果缓存在 assets/cache/ 下，按 exe 路径的哈希命名，避免每次重读 PE 资源。
"""

import ctypes
import hashlib
import os
from ctypes import wintypes

shell32 = ctypes.WinDLL("shell32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

JUMBO_SIZE = 256


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", ctypes.c_void_p),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER),
                ("bmiColors", wintypes.DWORD * 3)]


# 64 位下必须显式声明，否则句柄按 int32 传参会溢出
gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
gdi32.GetObjectW.restype = ctypes.c_int
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
gdi32.SelectObject.restype = wintypes.HANDLE
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT,
                            wintypes.UINT, ctypes.c_void_p,
                            ctypes.POINTER(BITMAPINFO), wintypes.UINT]
gdi32.GetDIBits.restype = ctypes.c_int
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
user32.GetIconInfo.argtypes = [wintypes.HICON, ctypes.POINTER(ICONINFO)]
user32.GetIconInfo.restype = wintypes.BOOL
user32.DestroyIcon.argtypes = [wintypes.HICON]
user32.DestroyIcon.restype = wintypes.BOOL
shell32.SHDefExtractIconW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.UINT,
                                      ctypes.POINTER(wintypes.HICON),
                                      ctypes.POINTER(wintypes.HICON), wintypes.UINT]
shell32.SHDefExtractIconW.restype = ctypes.c_int


def _hicon_to_image(hicon):
    """HICON → PIL.Image（RGBA）。"""
    from PIL import Image

    info = ICONINFO()
    if not user32.GetIconInfo(hicon, ctypes.byref(info)):
        return None
    try:
        if not info.hbmColor:
            return None
        bitmap = BITMAP()
        if not gdi32.GetObjectW(info.hbmColor, ctypes.sizeof(bitmap), ctypes.byref(bitmap)):
            return None
        width, height = bitmap.bmWidth, bitmap.bmHeight
        if width <= 0 or height <= 0:
            return None

        header = BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        header.biWidth = width
        header.biHeight = -height          # 负数 = top-down
        header.biPlanes = 1
        header.biBitCount = 32
        header.biCompression = 0           # BI_RGB

        info_struct = BITMAPINFO()
        info_struct.bmiHeader = header

        buffer = ctypes.create_string_buffer(width * height * 4)
        dc = gdi32.CreateCompatibleDC(None)
        if not dc:
            return None
        try:
            gdi32.SelectObject(dc, info.hbmColor)
            lines = gdi32.GetDIBits(dc, info.hbmColor, 0, height,
                                    buffer, ctypes.byref(info_struct), 0)
            if not lines:
                return None
        finally:
            gdi32.DeleteDC(dc)

        return Image.frombuffer("RGBA", (width, height), buffer.raw,
                                "raw", "BGRA", 0, 1).copy()
    finally:
        if info.hbmColor:
            gdi32.DeleteObject(info.hbmColor)
        if info.hbmMask:
            gdi32.DeleteObject(info.hbmMask)


def extract_png(source_path, out_path, size=JUMBO_SIZE):
    """从 exe/lnk 提取图标存成 PNG。成功返回 out_path，否则 None。"""
    if not os.path.exists(source_path):
        return None

    large = wintypes.HICON()
    small = wintypes.HICON()
    count = shell32.SHDefExtractIconW(source_path, 0, 0,
                                      ctypes.byref(large), ctypes.byref(small), size)
    if count < 0 or not large.value:
        return None

    try:
        image = _hicon_to_image(large)
    finally:
        user32.DestroyIcon(large)
        if small.value:
            user32.DestroyIcon(small)

    if image is None:
        return None

    if image.width != size or image.height != size:
        from PIL import Image as _Image
        image = image.resize((size, size), _Image.Resampling.LANCZOS)

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    image.save(out_path, "PNG")
    return out_path


def cached_avatar(source_path, cache_dir, size=JUMBO_SIZE):
    """带缓存的提取：同一个 exe 只解析一次。"""
    if not source_path or not os.path.exists(source_path):
        return None
    digest = hashlib.sha1(
        f"{os.path.normcase(source_path)}|{size}".encode("utf-8")
    ).hexdigest()[:16]
    out_path = os.path.join(cache_dir, f"{digest}_{size}.png")
    if os.path.exists(out_path):
        return out_path
    return extract_png(source_path, out_path, size)
