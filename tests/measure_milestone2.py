"""Run from the project venv. Measures real Qt offscreen delegate painting at 150%."""

import math
import os
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path
from statistics import median
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QT_SCALE_FACTOR"] = "1.5"

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication, QWidget

from core.skill_catalog import SkillCatalog
from core.skill_store import SkillStore
from test_milestone2 import live_config
from test_skill_workbench import temporary_workspace
from ui.skill_list import RowDelegate
from ui.skill_window import SkillWindow


class PaintProbe(RowDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.observe = None

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if self.observe is not None and option.rect.intersects(self.parent().viewport().rect()):
            self.observe()

    def measure(self, operation, visible_result):
        loop = QEventLoop()
        elapsed = None
        queued = False

        def done():
            nonlocal elapsed
            elapsed = (perf_counter_ns() - start) / 1_000_000
            loop.quit()

        def observe():
            nonlocal queued
            if not queued and visible_result():
                queued = True
                QTimer.singleShot(0, done)

        watchdog = QTimer()
        watchdog.setSingleShot(True)
        watchdog.timeout.connect(loop.quit)
        watchdog.start(3000)
        self.observe = observe
        try:
            start = perf_counter_ns()
            operation()
            loop.exec()
        finally:
            self.observe = None
            watchdog.stop()
        if elapsed is None:
            raise AssertionError("No delegate painted a visible row with the expected result")
        return elapsed


def drain():
    QApplication.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    QApplication.processEvents()


def sample(label, run, runs=30):
    readings = [run() for _ in range(runs)]
    p95 = sorted(readings)[math.ceil(runs * .95) - 1]
    print(f"[M2] {label}: n={runs}, median={median(readings):.2f} ms, p95={p95:.2f} ms, max={max(readings):.2f} ms", flush=True)
    if p95 > 50:
        raise AssertionError(f"{label}: p95 {p95:.2f} ms exceeds 50 ms")


def trials(count):
    return [{"id": f"trial-{i}", "skillId": "film-knowledge", "skillTitle": "影视知识技能",
             "brief": f"电影夜景调色工作草稿 {i}", "model": "dsh", "prompt": "/film-knowledge\n夜景调色",
             "time": "2026-12-09T10:00:00Z", "sessionId": "benchmark", "copyStatus": "copied",
             "deliveryStatus": "focused"} for i in range(count)]


def main():
    import json

    app = QApplication([])
    config = live_config()
    with temporary_workspace() as directory:
        store = SkillStore(Path(directory) / "skill_state.json")
        catalog = SkillCatalog(config["skills"])
        snapshot = catalog.load(store.catalog_state())
        # Preserve the original 442-row workload if the library has grown during development.
        rows = [row for row in snapshot.skills if row["id"] != "ai-vfx-video-pipeline"] if len(snapshot.skills) == 443 else snapshot.skills
        benchmark = replace(snapshot, skills=rows, stats={**snapshot.stats, "total": len(rows),
                            "available": sum(row["available"] for row in rows)})
        window = SkillWindow(config["icons"], catalog, store, config["skills"], deferred=True)
        window.install_snapshot(benchmark, store, announce=False)
        window.resize(980, 720)
        window.show()
        window._available.setChecked(False)
        directory_view, history_view = window._catalog_view, window._history_view
        directory = PaintProbe(directory_view)
        history = PaintProbe(history_view)
        directory_view.setItemDelegate(directory)
        history_view.setItemDelegate(history)
        drain()

        assert window.devicePixelRatioF() == 1.5, window.devicePixelRatioF()
        assert len(window._snapshot.skills) == 442, window._snapshot.stats
        families = Counter(row["familyId"] for row in window._snapshot.skills
                           if row.get("familyId") and not row.get("familyRoot"))
        family = "film-knowledge"
        assert families[family] == 90, families
        key = ("family", family)
        assert window._catalog_model.find(key).isValid()

        def install_trials(count):
            state = json.loads(store.export_backup())
            state["trials"] = trials(count)
            store.restore_backup(json.dumps(state))
            window.history_changed()

        def select_filter(query):
            window._search.setText(query)
            window._render_catalog()  # Exclude the deliberate search debounce.

        def clear_filter():
            window._tabs.setCurrentIndex(0)
            select_filter("obsidian-rest-api")
            assert window._catalog_model.rowCount() == 1
            drain()
            return directory.measure(window._clear_filters, lambda: window._catalog_model.rowCount() > 100)

        def expand_family():
            window._tabs.setCurrentIndex(0)
            window._show_children.setChecked(False)
            window._toggle_family(family, False)
            directory_view.focus_row(key)
            baseline = window._catalog_model.rowCount()
            drain()
            return directory.measure(lambda: window._toggle_family(family, True),
                                     lambda: window._catalog_model.rowCount() == baseline + 90)

        def show_history():
            window._tabs.setCurrentIndex(0)
            # Include populating the model as well as a real switching paint in every measurement.
            window._history_model.replace([])
            window._history_dirty = True
            drain()
            return history.measure(lambda: window._tabs.setCurrentIndex(1), lambda: window._history_model.rowCount() == 500)

        def widgets_at(count, query):
            install_trials(count)
            select_filter(query)
            window._tabs.setCurrentIndex(1)
            drain()
            return len(window.findChildren(QWidget)), len(directory_view.findChildren(QWidget)), len(history_view.findChildren(QWidget))

        small = widgets_at(5, "obsidian-rest-api")
        big = widgets_at(500, "")
        assert len(store.trials) == 500 and small == big, (small, big)
        print(f"[M2] DPR={window.devicePixelRatioF():g}, window={window.width()}×{window.height()}, "
              f"catalogue=442, histories=500, widgets (window/directory/history) {small} → {big}", flush=True)
        for run in (clear_filter, expand_family, show_history):
            for _ in range(3):
                run()
        sample("clear filters", clear_filter)
        sample("expand 90 family children", expand_family)
        sample("open and populate history", show_history)
        window.close()
        window.stop_background()
        drain()
        app.quit()


if __name__ == "__main__":
    main()
