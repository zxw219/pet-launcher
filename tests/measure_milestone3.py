"""Measure Windows private bytes and visible QMovie paints in isolated processes."""

import ctypes as C
import json
import os
import subprocess
import sys
from ctypes import wintypes as W
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QT_SCALE_FACTOR"] = "1.5"

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QMovie
from PySide6.QtWidgets import QApplication

import ui.pet_window as pet_module
from core.settings import parse_config


class _MemoryCounters(C.Structure):
    _fields_ = [("size", W.DWORD), ("faults", W.DWORD)] + [(name, C.c_size_t) for name in (
        "peak_working_set", "working_set", "peak_paged_pool", "paged_pool", "peak_nonpaged_pool", "nonpaged_pool",
        "pagefile", "peak_pagefile", "private_bytes",
    )]


def private_bytes_sampler():
    kernel, psapi = C.WinDLL("kernel32"), C.WinDLL("psapi", use_last_error=True)
    kernel.GetCurrentProcess.restype = W.HANDLE
    sample = psapi.GetProcessMemoryInfo
    sample.argtypes = (W.HANDLE, C.POINTER(_MemoryCounters), W.DWORD)
    sample.restype = W.BOOL
    process = kernel.GetCurrentProcess()

    def private_bytes():
        counters = _MemoryCounters()
        counters.size = C.sizeof(counters)
        if not sample(process, C.byref(counters), counters.size):
            raise C.WinError(C.get_last_error())
        return counters.private_bytes

    return private_bytes


class ObservedPet(pet_module.PetWindow):
    def __init__(self, *args, **kwargs):
        self.frames = []
        self.paints = 0
        super().__init__(*args, **kwargs)

    def _request_animation_paint(self, frame):
        self.frames.append((perf_counter(), frame))
        super()._request_animation_paint(frame)

    def paintEvent(self, event):
        if self._active_mask is not None:
            self.paints += 1
        super().paintEvent(event)


def pulse(milliseconds, done=None):
    loop = QEventLoop()
    timer, deadline = QTimer(), QTimer()
    deadline.setSingleShot(True)
    deadline.timeout.connect(loop.quit)
    deadline.start(milliseconds)
    if done:
        timer.timeout.connect(lambda: loop.quit() if done() else None)
        timer.start(15)
    loop.exec()
    if done:
        assert done(), "Qt did not reach the expected playback state"


def measure(icon):
    app = QApplication([])
    sample = private_bytes_sampler()
    pet = ObservedPet(ROOT / icon["avatar"], size=320, animation_path=ROOT / icon["pet_animation"])
    union_times = []
    build = pet_module.build_union_bitmap

    def timed_build(*args):
        start = perf_counter()
        result = build(*args)
        union_times.append((perf_counter() - start) * 1000)
        return result

    pet_module.build_union_bitmap = timed_build
    try:
        pet.show()
        pulse(80)
        assert pet.devicePixelRatioF() == 1.5
        baseline = sample()
        peak = baseline

        def record_memory():
            nonlocal peak
            peak = max(peak, sample())

        timer = QTimer()
        timer.timeout.connect(record_memory)
        timer.start(20)
        pet.set_animated(True)
        pulse(12000, lambda: len(pet.frames) >= 66)
        movie = pet._movie
        assert movie.cacheMode() == QMovie.CacheMode.CacheNone
        assert len(pet.findChildren(QMovie)) == 1
        assert any(frame == 59 for _, frame in pet.frames) and pet.frames[-1][1] < 59
        assert pet.paints >= 30, pet.paints
        assert len(union_times) == 1, union_times
        count, paints = len(pet.frames), pet.paints
        first, last = pet.frames[0][0], pet.frames[-1][0]
        last_frame = pet.frames[-1][1]
        pet.hide()
        pulse(230)
        assert pet._movie.state() == QMovie.MovieState.Paused
        extra_frames = len(pet.frames) - count
        extra_paints = pet.paints - paints
        assert not extra_frames and not extra_paints
        pet.show()
        pulse(2000, lambda: len(pet.frames) > count)
        assert pet.frames[count][1] == (last_frame + 1) % 60
        assert len(union_times) == 1
        record_memory()
        timer.stop()
        delta = (peak - baseline) / (1024 ** 2)
        assert delta <= 24, (icon["id"], delta)
        fps = (count - 1) / (last - first)
        assert 18.5 <= fps <= 20.5, (icon["id"], fps)
        print(json.dumps({"id": icon["id"], "private_mib": round(delta, 2), "union_ms": round(union_times[0], 2),
                          "playback_mask_rebuilds": len(union_times) - 1, "fps": round(fps, 2),
                          "post_hide_frames": extra_frames, "post_hide_paints": extra_paints}))
    finally:
        pet.stop_animation()
        pet.close()
        pet._mask_jobs.wait(1)
        app.quit()


def main():
    config = parse_config((ROOT / "config/agents.json").read_text(encoding="utf-8"))
    icons = [icon for icon in config["icons"] if icon.get("pet_animation")]
    assert len(icons) == 4 and not config["pet"]["animated"]
    if len(sys.argv) > 1:
        measure(next(icon for icon in icons if icon["id"] == sys.argv[1]))
        return
    for icon in icons:
        run = subprocess.run([sys.executable, "-B", "-X", "utf8", str(__file__), icon["id"]], cwd=ROOT,
                             capture_output=True, text=True, encoding="utf-8", timeout=20,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        if run.returncode:
            raise RuntimeError(run.stderr or run.stdout)
        print("[M3]", run.stdout.strip(), flush=True)


if __name__ == "__main__":
    main()
