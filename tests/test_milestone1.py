"""Milestone 1 regressions. No test starts or focuses an installed agent."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QEventLoop, QPoint, QRect, QTimer, Qt
from PySide6.QtGui import QInputMethodEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog

from core import launcher
from core.background import LatestJob
from core.instance import SingleInstance
from core.originals import (
    YOUMIND_SKILL_ID, YOUMIND_SKILL_PATH, discover_youmind, search_youmind_isolated,
    search_youmind_local, youmind_cache_status,
)
from core.search import Entry
from core.settings import checked_destination, default_config, load_checked, parse_config
from core.skill_catalog import SkillCatalog
from core.skill_store import SkillStore
from test_skill_workbench import ROOT, temporary_workspace, wait_for, write_file
from ui.panel import Panel
from ui.pet_window import PetWindow
from ui.search_window import SearchWindow
from ui.skill_window import SkillWindow
from ui.window_coordinator import WindowCoordinator, sufficiently_visible


class QtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def workspace(self):
        directory = temporary_workspace()
        self.addCleanup(directory.cleanup)
        return Path(directory.name)

    def keep_window(self, widget):
        self.addCleanup(widget.close)
        return widget


class SimulatedWindows:
    def __init__(self, image, *, open_now=False, minimized=False, opens=True):
        self.image = image
        self.open = open_now
        self.iconic = minimized
        self.opens = opens
        self.active = False
        self.can_focus = True
        self.verify_focus = True
        self.same_identity = True
        self.ambiguous = False
        self.calls = []

    def resolve(self, target):
        self.calls.append("resolve")
        return launcher.Prepared(target, self.image)

    def locate(self, _prepared):
        self.calls.append("locate")
        if self.ambiguous:
            return launcher.Match(ambiguous=True)
        if self.open:
            return launcher.Match(launcher.Window(1234, 44, self.image, minimized=self.iconic))
        return launcher.Match()

    def start(self, target, cancelled):
        self.calls.append(("start", target.kind, target.path))
        self.open = self.opens
        return not cancelled.is_set()

    def restore(self, _window, cancelled):
        self.calls.append("restore")
        self.iconic = False
        return not cancelled.is_set()

    def minimized(self, _window):
        return self.iconic

    def focus(self, _window, cancelled):
        self.calls.append("focus")
        self.active = self.can_focus and self.verify_focus and not cancelled.is_set()
        return self.can_focus

    def foreground(self, _window):
        return self.active

    def same_window(self, _window):
        self.calls.append("verify")
        return self.same_identity


class LauncherMilestoneTests(QtTests):
    def controller(self, backend, **options):
        controller = launcher.LaunchController(backend=backend, **options)
        self.addCleanup(controller.close)
        return controller

    def test_four_targets_running_minimized_and_cold(self):
        cases = [
            ("workbuddy", "lnk", "WorkBuddy.lnk", "WorkBuddy.exe"),
            ("dsh", "exe", "DeepSeek Harness.exe", "DeepSeek Harness.exe"),
            ("antigravity", "exe", "Antigravity.exe", "Antigravity.exe"),
            ("chatgpt", "uwp", "OpenAI.Codex_2p2nqsd0c76g0!App", "ChatGPT.exe"),
        ]
        for name, kind, path, image in cases:
            for mode in ("running", "minimized", "cold"):
                with self.subTest(target=name, mode=mode):
                    backend = SimulatedWindows(image, open_now=mode != "cold", minimized=mode == "minimized")
                    controller = self.controller(backend)
                    target = launcher.Target(kind, path)
                    events = []
                    self.assertTrue(controller.request(target, events.append))
                    self.assertFalse(controller.request(target, events.append))
                    wait_for(lambda: events[-1].final)
                    self.assertEqual(events[-1], launcher.LaunchUpdate(launcher.FOCUSED, True, 1234))
                    self.assertLess(backend.calls.index("restore"), backend.calls.index("focus"))
                    self.assertLess(backend.calls.index("focus"), backend.calls.index("verify"))
                    cold_requests = [call for call in backend.calls if isinstance(call, tuple)]
                    self.assertEqual(cold_requests, [("start", kind, path)] if mode == "cold" else [])
                    controller.close()

    def test_foreground_requires_a_successful_request_and_current_identity(self):
        for focus, foreground, identity in [(False, True, True), (True, False, True), (True, True, False)]:
            with self.subTest(focus=focus, foreground=foreground, identity=identity):
                backend = SimulatedWindows("Test.exe")
                backend.can_focus, backend.verify_focus, backend.same_identity = focus, foreground, identity
                events = []
                controller = self.controller(backend)
                controller.request(launcher.Target("exe", "Test.exe"), events.append)
                wait_for(lambda: events[-1].final)
                self.assertEqual(events[-1].state, launcher.DENIED)
                self.assertNotIn(launcher.FOCUSED, [event.state for event in events])

    def test_main_window_ambiguity_and_unverified_store_fallback(self):
        scoped = launcher.Window(1, 11, "Fixture.exe", cloaked=True)
        tool = launcher.Window(2, 11, "Fixture.exe", tool=True, area=30000)
        main = launcher.Window(3, 11, "Fixture.exe", minimized=True, on_screen=False)
        other = launcher.Window(4, 11, "Fixture.exe", area=50000)
        self.assertEqual(launcher.choose_window([scoped, tool, main], 2).window, main)
        self.assertTrue(launcher.choose_window([main, other], 0).ambiguous)
        self.assertEqual(launcher.choose_window([main, other], 4).window, other)
        for image, ambiguous in ((None, False), ("ChatGPT.exe", True)):
            backend = SimulatedWindows(image)
            backend.ambiguous = ambiguous
            events = []
            controller = self.controller(backend)
            controller.request(launcher.Target("uwp", "Sample!App"), events.append)
            wait_for(lambda: events[-1].final)
            self.assertEqual(events[-1], launcher.LaunchUpdate(launcher.LaunchState.LAUNCH_ACCEPTED, True))
            self.assertNotIn("focus", backend.calls)
        backend = SimulatedWindows("DSH.exe", open_now=True)
        backend.ambiguous = True
        controller = self.controller(backend)
        events = []
        controller.request(launcher.Target("exe", "DSH.exe"), events.append)
        wait_for(lambda: events[-1].final)
        self.assertEqual(events[-1].state, launcher.DENIED)
        self.assertIn("多个目标窗口", events[-1].detail)
        self.assertFalse(any(isinstance(call, tuple) for call in backend.calls))

    def test_cancel_switch_and_exit_drop_late_results(self):
        for action in ("cancel", "switch", "close"):
            with self.subTest(action=action):
                entered, release, returned = Event(), Event(), Event()
                original = SimulatedWindows("Test.exe")
                start = original.start

                def slow_start(target, cancelled):
                    if target.path == "First.exe":
                        entered.set()
                        release.wait(2)
                        returned.set()
                        return True
                    return start(target, cancelled)

                original.start = slow_start
                controller = self.controller(original)
                events, followup = [], []
                controller.request(launcher.Target("exe", "First.exe"), events.append)
                wait_for(entered.is_set)
                if action == "switch":
                    controller.request(launcher.Target("exe", "Second.exe"), followup.append)
                else:
                    getattr(controller, action)()
                release.set()
                wait_for(returned.is_set)
                if action == "switch":
                    wait_for(lambda: followup[-1].final)
                    self.assertEqual(followup[-1].state, launcher.FOCUSED)
                QTest.qWait(50)
                expected = [launcher.LaunchState.WAITING_WINDOW]
                if action != "close":
                    expected.append(launcher.LaunchState.CANCELLED)
                self.assertEqual([update.state for update in events], expected)

    def test_real_fifteen_second_timeout_keeps_the_qt_heartbeat(self):
        backend = SimulatedWindows("Test.exe", opens=False)
        controller = self.controller(backend)
        heartbeat = QTimer()
        heartbeat.setTimerType(Qt.PreciseTimer)
        heartbeat.setInterval(25)
        loop = QEventLoop()
        emergency = QTimer()
        emergency.setSingleShot(True)
        emergency.timeout.connect(loop.quit)
        samples = [monotonic()]
        heartbeat.timeout.connect(lambda: samples.append(monotonic()))
        updates = []

        def status(update):
            updates.append(update)
            if update.final:
                loop.quit()

        heartbeat.start()
        emergency.start(18000)
        controller.request(launcher.Target("exe", "Test.exe"), status)
        loop.exec()
        heartbeat.stop()
        samples.append(monotonic())
        max_gap = 1000 * max(right - left for left, right in zip(samples, samples[1:]))
        duration = samples[-1] - samples[0]
        print(f"\n[M1] cold timeout {duration:.3f}s, 25ms heartbeat max gap {max_gap:.2f}ms", flush=True)
        self.assertEqual(updates[-1].state, launcher.LaunchState.TIMEOUT)
        self.assertGreaterEqual(duration, 15)
        self.assertLessEqual(max_gap, 100)


class DesktopMilestoneTests(QtTests):
    def test_state_config_and_null_position_recovery_preserve_original_bytes(self):
        root = self.workspace()
        paths = {"agents.json": b'{"pet":{"edge_snap":"false"}}',
                 "pos.json": b"null", "skill_state.json": b'{"schemaVersion":1,"choices":[]}'}
        for name, raw in paths.items():
            (root / name).write_bytes(raw)
        config = load_checked(root / "agents.json", parse_config, default_config())
        pet = self.keep_window(PetWindow(None, config_path=root / "pos.json", opacity=0.75, edge_snap=False))
        store = SkillStore(root / "skill_state.json")
        self.assertTrue(config.warning and pet.position_warning and store.warning)
        self.assertFalse(pet._edge_snap)
        self.assertAlmostEqual(pet.windowOpacity(), 0.75, places=2)
        for name, raw in paths.items():
            self.assertEqual((root / name).read_bytes(), raw)
            backups = list(root.glob(f"{name}.corrupt.*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), raw)
        store.set_choice("test", "keep", True)
        self.assertTrue(SkillStore(root / "skill_state.json").choices["test"]["favorite"])

    def test_failed_backup_blocks_state_overwrite(self):
        path = write_file(self.workspace() / "state.json", "null")
        with patch("core.settings.atomic_write", side_effect=PermissionError("locked")):
            store = SkillStore(path)
        self.assertIn("已暂停写入", store.warning)
        with self.assertRaises(OSError):
            store.set_choice("test", "keep")
        self.assertEqual(path.read_text(encoding="utf-8"), "null")

    def test_wheel_debounce_and_noop_at_boundaries(self):
        path = self.workspace() / "pos.json"
        pet = self.keep_window(PetWindow(None, size=312, config_path=path))
        resize = QSignalSpy(pet.resized)

        def wheel(x, y):
            return SimpleNamespace(angleDelta=lambda: QPoint(x, y), pixelDelta=QPoint,
                                   accept=Mock(), ignore=Mock())

        horizontal = wheel(120, 0)
        pet.wheelEvent(horizontal)
        horizontal.ignore.assert_called_once()
        self.assertFalse(path.exists())
        pet.wheelEvent(wheel(0, 120))
        pet.wheelEvent(wheel(0, 120))
        self.assertEqual(resize.count(), 1)
        self.assertFalse(path.exists())
        wait_for(path.exists)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["size"], 320)

    def test_two_screen_loss_and_modal_coordination(self):
        primary, secondary = QRect(0, 0, 800, 740), QRect(1200, -20, 800, 740)
        self.assertTrue(sufficiently_visible(QRect(1300, 240, 140, 140), [primary, secondary]))
        self.assertFalse(sufficiently_visible(QRect(770, 240, 140, 140), [primary, secondary]))
        pet = self.keep_window(PetWindow(None))
        panel = self.keep_window(Panel([]))
        search = self.keep_window(SearchWindow([]))
        windows = WindowCoordinator(pet, panel, search)
        pet.move(1300, 240)
        with patch.object(QApplication, "screens", return_value=[SimpleNamespace(availableGeometry=lambda: primary)]):
            windows._schedule_recovery()
            wait_for(lambda: sufficiently_visible(pet.frameGeometry(), [primary]))
        windows.show_panel(pet.frameGeometry())
        self.assertTrue(panel._auto_timer.isActive())
        panel.hide()
        self.assertFalse(panel._auto_timer.isActive())
        windows.show_search()
        self.assertTrue(search.isVisible())
        with windows.modal():
            self.assertFalse(search.isVisible())
            self.assertFalse(search._auto_timer.isActive())
            windows.show_panel(pet.frameGeometry())
            windows.show_search()
            self.assertFalse(panel.isVisible())
            self.assertFalse(search.isVisible())

    def test_ime_return_enter_escape_and_navigation_do_not_trigger_launch(self):
        search = self.keep_window(SearchWindow([Entry("ChatGPT", "fixture.exe"), Entry("Chat", "fixture2.exe")]))
        search.show_centered()
        search._input.setText("ch")
        spy = QSignalSpy(search.target_chosen)
        self.qt.sendEvent(search._input, QInputMethodEvent("zhong", []))
        self.assertTrue(search._ime.active(search._input))
        for key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape, Qt.Key_Down, Qt.Key_Up):
            QTest.keyClick(search._input, key)
        self.assertTrue(search.isVisible())
        self.assertEqual(spy.count(), 0)
        self.assertEqual(search._results.currentRow(), 0)
        committed = QInputMethodEvent()
        committed.setCommitString("")
        self.qt.sendEvent(search._input, committed)
        wait_for(lambda: not search._ime.active(search._input))
        self.assertTrue(search.isVisible())
        search._input.setText("chatgpt")
        QTest.keyClick(search._input, Qt.Key_Return)
        self.assertEqual(spy.count(), 1)

    def test_single_instance_secondary_wakes_primary_across_processes(self):
        root = self.workspace()
        first = SingleInstance(root)
        self.addCleanup(first.close)
        self.assertTrue(first.acquire())
        wake = QSignalSpy(first.wake_requested)
        script = (
            "import sys; from PySide6.QtCore import QCoreApplication; "
            "from core.instance import SingleInstance; a=QCoreApplication([]); "
            "guard=SingleInstance(sys.argv[1]); print(guard.acquire()); guard.close()"
        )
        child = subprocess.Popen([sys.executable, "-B", "-c", script, str(root)], cwd=ROOT,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            wait_for(lambda: child.poll() is not None)
            stdout, stderr = child.communicate(timeout=2)
            self.assertEqual(child.returncode, 0, stderr)
            self.assertEqual(stdout.strip(), b"False")
            wait_for(lambda: wake.count() == 1)
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=2)
        first.close()
        replacement = SingleInstance(root)
        self.addCleanup(replacement.close)
        self.assertTrue(replacement.acquire())

    def test_latest_worker_never_publishes_cancelled_or_superseded_results(self):
        worker = LatestJob("test latest")
        self.addCleanup(worker.close)
        entered, finish = Event(), Event()
        visible = []

        def slow(cancelled):
            entered.set()
            finish.wait(2)
            self.assertTrue(cancelled.is_set())
            return "stale"

        worker.submit(slow, lambda result, error: visible.append(result))
        wait_for(entered.is_set)
        worker.submit(lambda _: "discard", lambda result, error: visible.append(result))
        worker.submit(lambda _: "current", lambda result, error: visible.append(result))
        finish.set()
        wait_for(lambda: visible)
        self.assertEqual(visible, ["current"])

    def test_bootstrap_checks_project_and_desktop_environments(self):
        for desktop_python, expected in ((False, b"Missing .venv"), (True, b"Missing app.py")):
            with self.subTest(desktop_python=desktop_python):
                root = self.workspace()
                script = root / "启动.vbs"
                script.write_bytes((ROOT / script.name).read_bytes())
                local_app_data = root / "local-appdata"
                if desktop_python:
                    write_file(local_app_data / "pet-launcher/venv/Scripts/pythonw.exe")
                started = subprocess.run(["cscript.exe", "//B", "//Nologo", str(script)],
                                         env={**os.environ, "LOCALAPPDATA": str(local_app_data)},
                                         capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
                self.assertEqual(started.returncode, 1, (started.stdout, started.stderr))
                self.assertIn(expected, (root / "data/pet-launcher.log").read_bytes())

    def test_desktop_script_uses_installed_pythonw_and_loads_venv_packages(self):
        root = self.workspace()
        script = root / "启动.vbs"
        script.write_bytes((ROOT / script.name).read_bytes())
        venv = root / ".venv"
        shim = write_file(venv / "Scripts/pythonw.exe", "This placeholder cannot be executed.")
        base = Path(sys._base_executable).with_name("pythonw.exe")
        write_file(venv / "pyvenv.cfg", f"home = {base.parent}\ninclude-system-site-packages = false\n")
        write_file(venv / "Lib/site-packages/pet_fixture.py", "value = 117")
        write_file(root / "app.py", """\
import ctypes, json, sys
from pathlib import Path
import pet_fixture
image = ctypes.create_unicode_buffer(32768)
ctypes.windll.kernel32.GetModuleFileNameW(None, image, len(image))
temp = Path(__file__).with_name("report.tmp")
temp.write_text(json.dumps([image.value, sys.executable, sys.prefix, pet_fixture.value]))
temp.replace(temp.with_suffix(".json"))
""")
        result = subprocess.run(["cscript.exe", "//B", "//Nologo", str(script)], cwd=root,
                                env={**os.environ, "LOCALAPPDATA": str(root / "local")},
                                capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        report = root / "report.json"
        wait_for(report.exists)
        image, executable, prefix, value = json.loads(report.read_bytes())
        self.assertEqual((Path(image), Path(executable), Path(prefix), value), (base, shim, venv, 117))

    def test_skill_center_button_reports_child_error_and_coalesces_double_click(self):
        import app
        from core.settings import Loaded
        from ui.panel import SkillCenterGlyph

        root = self.workspace()
        entry = write_file(root / "launch_app.py", """\
import sys, time
assert "--from-pet" in sys.argv
time.sleep(0.1)
print("浏览器未能置前", file=sys.stderr)
raise SystemExit(1)
""")
        config = {"icons": [], "skills": {"skill_roots": []},
                  "skill_center": {"name": "技能管理中心", "entry": str(entry)}}
        with (patch.object(app, "ROOT", root), patch.object(app, "POS_PATH", root / "pos.json"),
              patch.object(app, "load_config", return_value=Loaded(config)),
              patch.object(app, "autostart_enabled", return_value=False), patch.object(app.PetWindow, "show"),
              patch.object(app.launcher.user32, "AllowSetForegroundWindow") as grant,
              patch.object(app.QMessageBox, "warning") as warning):
            instance = app.LauncherApp()
            for widget in (instance.pet, instance.panel, instance.search):
                self.addCleanup(widget.close)
            self.addCleanup(instance.shutdown)
            instance._startup_timer.stop()
            button = instance.panel.findChild(SkillCenterGlyph)
            button.click()
            button.click()
            self.assertIn("skill-center", instance.pet._busy)
            wait_for(lambda: warning.called)
            self.assertNotIn("skill-center", instance.pet._busy)
            grant.assert_called_once()
            self.assertGreater(grant.call_args.args[0], 0)
            warning.assert_called_once_with(instance.pet, "技能中心启动失败", "浏览器未能置前")

            warning.reset_mock()
            with patch.object(app.sys, "_base_executable", str(root / "missing/python.exe")):
                button.click()
                wait_for(lambda: warning.called)
            self.assertTrue(warning.call_args.args[-1])
            grant.assert_called_once()

            warning.reset_mock()
            write_file(entry, "import time\ntime.sleep(10)\n")
            instance._center_deadline.setInterval(150)
            button.click()
            wait_for(lambda: warning.called)
            self.assertIn("限定时间", warning.call_args.args[-1])
            self.assertNotIn("skill-center", instance.pet._busy)

    def test_launcher_panel_contains_only_icon_rows_and_fits_grid(self):
        from PySide6.QtWidgets import QWidget

        import app
        from core.settings import Loaded
        from ui.panel import ICON_SIZE, PANEL_PADDING, SPACING, IconButton, SearchGlyph, SkillGlyph

        root = self.workspace()
        assets = ROOT / "assets"
        icons = [
            {"id": "workbuddy", "name": "WorkBuddy", "kind": "lnk", "target": "fixture.lnk",
             "avatar": str(assets / "workbuddy.png"),
             "pet_animation": str(assets / "desktop-pets/01-WorkBuddy-CN.webp")},
            {"id": "chatgpt", "name": "ChatGPT", "kind": "uwp", "target": "Fixture!App"},
        ]
        settings = {"icons": icons, "panel": {"rows": [["workbuddy"], ["chatgpt"]]},
                    "pet": {"animated": True}, "skills": {"skill_roots": []}}
        with (patch.object(app, "ROOT", root), patch.object(app, "POS_PATH", root / "pos.json"),
              patch.object(app, "load_config", return_value=Loaded(settings)),
              patch.object(app, "autostart_enabled", return_value=False), patch.object(app.PetWindow, "show")):
            instance = app.LauncherApp()
            for widget in (instance.pet, instance.panel, instance.search):
                self.addCleanup(widget.close)
            self.addCleanup(instance.shutdown)
            instance._startup_timer.stop()

            panel = instance.panel
            layout = panel.layout()
            self.assertEqual(layout.count(), 2)
            first_row, last_row = [layout.itemAt(index).layout() for index in range(2)]
            self.assertIsInstance(first_row.itemAt(0).widget(), IconButton)
            self.assertEqual([type(last_row.itemAt(index).widget()) for index in range(3)],
                             [IconButton, SkillGlyph, SearchGlyph])
            self.assertEqual(len(panel.findChildren(QWidget)), 4)
            self.assertEqual((panel.width(), panel.height()),
                             (3 * ICON_SIZE + 2 * SPACING + 2 * PANEL_PADDING,
                              2 * ICON_SIZE + SPACING + 2 * PANEL_PADDING))

            self.assertTrue(instance.pet._animated)
            with self.assertLogs(app.LOG, level="INFO") as logs:
                instance._log_tray_status()
            self.assertIn(hex(launcher.current_integrity_rid()), logs.output[0])
            actions = {action.text(): action for action in instance.tray.contextMenu().actions()}
            self.assertIn("退出", actions)
            toggle = actions["静态省电"]
            toggle.trigger()
            self.assertFalse(instance.pet._animated)
            self.assertEqual(toggle.text(), "动图桌宠")


class CacheMilestoneTests(QtTests):
    def fixture(self, root):
        entry = write_file(root / YOUMIND_SKILL_PATH, "Original skill")
        refs = entry.parent / "references"
        manifest = write_file(refs / "manifest.json", json.dumps(
            {"totalPrompts": 999, "categories": [{"slug": "one", "file": "one.json"}]}))
        records = [
            {"id": item, "title": f"Portrait {item}", "content": "portrait " * 15000,
             "sourceMedia": ["https://example.com/image.jpg"]} for item in range(4)
        ]
        category = write_file(refs / "one.json", json.dumps(records))
        return entry, manifest, category

    def test_cache_precedence_same_entry_and_isolated_query(self):
        base = self.workspace()
        installed = base / "profile/node_modules/dsh-skill-selector-default-manual"
        explicit = base / "explicit"
        development = base / "development"
        installed_entry, _, _ = self.fixture(installed)
        write_file(development / YOUMIND_SKILL_PATH, "Original without manifest")
        self.assertEqual(discover_youmind(development, profile=base / "profile").entry_path, installed_entry)
        explicit_entry, manifest, category = self.fixture(explicit)
        config = {"selector_repo": str(development), "skill_roots": [], "youmind_cache_roots": [str(explicit)]}
        catalog = SkillCatalog(config, youmind_profile=base / "profile")
        store = SkillStore(base / "state.json")
        snapshot = catalog.load(store)
        source = snapshot.youmind_source
        self.assertEqual(source.entry_path, explicit_entry)
        self.assertEqual(next(card for card in snapshot.skills if card["id"] == YOUMIND_SKILL_ID)["path"],
                         str(explicit_entry))
        status = youmind_cache_status(source)
        self.assertTrue(status["available"])
        self.assertIsNone(status["updated_at"])
        original_bytes = (manifest.read_bytes(), category.read_bytes())
        result = search_youmind_isolated(source, "portrait", Event())
        self.assertEqual((result["scanned_categories"], result["scanned_records"], len(result["items"])), (1, 4, 3))
        self.assertEqual((manifest.read_bytes(), category.read_bytes()), original_bytes)
        manifest.write_text('{"categories":[{"slug":"escape","file":"../outside.json"}]}', encoding="utf-8")
        self.assertFalse(youmind_cache_status(source)["available"])
        self.assertEqual(search_youmind_local(source, "portrait")["items"], [])

    def test_installed_cache_search_keeps_gui_heartbeat(self):
        source = discover_youmind(Path.home() / "Desktop/dsh-skill-selector")
        if not youmind_cache_status(source)["available"]:
            self.skipTest("A real local YouMind cache is required for this performance gate")
        runner = LatestJob("test YouMind heartbeat")
        self.addCleanup(runner.close)
        heartbeat = QTimer()
        heartbeat.setTimerType(Qt.PreciseTimer)
        heartbeat.setInterval(25)
        samples, received = [monotonic()], []
        heartbeat.timeout.connect(lambda: samples.append(monotonic()))
        heartbeat.start()
        try:
            runner.submit(lambda cancelled: search_youmind_isolated(source, "portrait", cancelled),
                          lambda result, error: received.append((result, error)))
            wait_for(lambda: received, 5)
        finally:
            heartbeat.stop()
        samples.append(monotonic())
        gap = 1000 * max(b - a for a, b in zip(samples, samples[1:]))
        result, error = received[0]
        self.assertIsNone(error)
        self.assertEqual(len(result["items"]), 3)
        self.assertGreater(result["scanned_records"], 0)
        print(f"\n[M1] YouMind {result['scanned_categories']} categories, {result['scanned_records']} records, "
              f"search {(samples[-1] - samples[0]) * 1000:.1f}ms, max heartbeat gap {gap:.2f}ms", flush=True)
        self.assertLessEqual(gap, 100)

    def test_export_rejects_junction_aliases_and_workbench_return_never_dispatches(self):
        base = self.workspace()
        protected = base / "protected"
        protected.mkdir()
        alias = base / "alias"
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(protected)],
                                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.addCleanup(alias.rmdir)
        with self.assertRaises(ValueError):
            checked_destination(alias / "export.json", (protected,))
        skill_root = base / "skills"
        write_file(skill_root / "fixture/SKILL.md", "Fixture")
        config = {"selector_repo": str(protected), "skill_roots": [str(skill_root)]}
        catalog = SkillCatalog(config, youmind_profile=base / "profile")
        icon = {"id": "chatgpt", "name": "ChatGPT"}
        window = self.keep_window(SkillWindow([icon], catalog, SkillStore(base / "state.json"), config))
        self.addCleanup(window.stop_background)
        window.show_centered()
        with patch.object(window, "_select_state_file", return_value=str(alias / "export.json")):
            window._export_json()
        self.assertFalse((protected / "export.json").exists())
        self.assertIn("只读目录", window._notice.text())
        window._task.setPlainText("需要一个草稿")
        window._select_skill("fixture")
        dispatch = QSignalSpy(window.dispatch_requested)
        button = window._dispatch_buttons["chatgpt"]
        button.setFocus()
        for key in (Qt.Key_Return, Qt.Key_Enter):
            QTest.keyClick(button, key)
        self.assertEqual(dispatch.count(), 0)
        self.assertFalse(button.autoDefault())
        confirmed = window._preview.toPlainText()
        button.click()
        self.assertEqual(dispatch.at(0)[1], confirmed)

    def test_native_file_dialog_uses_the_modal_coordinator(self):
        base = self.workspace()
        pet = self.keep_window(PetWindow(None))
        panel = self.keep_window(Panel([]))
        search = self.keep_window(SearchWindow([]))
        windows = WindowCoordinator(pet, panel, search)
        config = {"selector_repo": str(base / "selector"), "skill_roots": []}
        catalog = SkillCatalog(config, youmind_profile=base / "profile")
        window = self.keep_window(SkillWindow([], catalog, SkillStore(base / "state.json"), config,
                                              coordinator=windows))
        windows.workbench = window
        windows.show_panel(pet.frameGeometry())

        def inspect(dialog):
            self.assertEqual(dialog.parentWidget(), window)
            self.assertEqual(dialog.windowModality(), Qt.WindowModal)
            self.assertTrue(dialog.windowFlags() & Qt.WindowStaysOnTopHint)
            self.assertFalse(dialog.testOption(QFileDialog.DontUseNativeDialog))
            self.assertIs(windows._modals[-1], dialog)
            self.assertFalse(panel._auto_timer.isActive())
            return QDialog.Rejected

        with patch.object(QFileDialog, "exec", inspect):
            self.assertEqual(window._select_state_file(), "")
        self.assertFalse(windows._modals)


if __name__ == "__main__":
    unittest.main()
