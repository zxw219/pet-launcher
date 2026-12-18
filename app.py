"""入口：加载配置 → 建索引 → 桌宠 + 右键面板 + 托盘。

启动方式（不要用会弹控制台的 python.exe）：
    <Python312>/pythonw.exe app.py
"""

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import monotonic

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QProcess, QRect, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QAction, QBrush, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from core import icons as icon_tool
from core import launcher
from core import search as search_tool
from core.background import LatestJob
from core.instance import SingleInstance
from core.originals import original_web_url
from core.settings import atomic_write, checked_destination, default_config, load_checked, parse_config
from core.skill_catalog import SkillCatalog
from core.skill_store import SkillStore
from core.skill_trash import SkillTrash
from ui.panel import Panel
from ui.pet_window import PetWindow
from ui.search_window import SearchWindow
from ui.skill_window import SkillWindow
from ui.window_coordinator import WindowCoordinator

CONFIG_PATH = ROOT / "config" / "agents.json"
POS_PATH = ROOT / "data" / "pos.json"
CACHE_DIR = ROOT / "assets" / "cache"

RESULT_TEXT = {
    launcher.LaunchState.WAITING_WINDOW: "正在查找目标窗口…",
    launcher.LaunchState.LAUNCH_ACCEPTED: "已请求打开，前台未核验。",
    launcher.LaunchState.DENIED: "未能将目标窗口切到前台。",
    launcher.LaunchState.TIMEOUT: "等待目标窗口超时。",
    launcher.LaunchState.NOT_FOUND: "找不到目标或系统未接受启动请求。",
    launcher.LaunchState.CANCELLED: "已停止等待，系统已受理的请求可能继续。",
}


STARTUP_DIR = (Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "Microsoft" / "Windows"
               / "Start Menu" / "Programs" / "Startup")
STARTUP_FILE = STARTUP_DIR / "pet-launcher.vbs"

LOG = logging.getLogger("pet-launcher")
ANIMATION_TRIAL_AVAILABLE = True  # Opt-in while physical hit testing is pending.
SKILL_TRASH_AVAILABLE = False  # Requires the native symbolic-link regression to pass.


def autostart_enabled():
    try:
        return STARTUP_FILE.exists()
    except OSError:
        LOG.exception("无法读取开机自启状态")
        return False


def set_autostart(enabled):
    """在启动目录放/删一个 vbs，实现开机自启。返回是否成功。"""
    try:
        if enabled:
            script = str(ROOT / "启动.vbs").replace('"', '""')
            content = ('Set shell = CreateObject("WScript.Shell")\r\n'
                       f'shell.Run """wscript.exe"" ""{script}""", 0, False\r\n')
            atomic_write(STARTUP_FILE, content.encode("utf-16"))
        elif STARTUP_FILE.exists():
            checked_destination(STARTUP_FILE)
            STARTUP_FILE.unlink()
        return True
    except (OSError, ValueError, RuntimeError):
        LOG.exception("开机自启设置失败")
        return False


def load_config():
    local = CONFIG_PATH.with_name("agents.local.json")
    return load_checked(local if local.is_file() else CONFIG_PATH, parse_config, default_config())


def build_target(icon):
    kind = icon.get("kind", "exe")
    return launcher.Target(kind, icon["target"])


class LauncherApp:
    def __init__(self):
        loaded_config = load_config()
        self.config = loaded_config.value
        self.icons = self.config.get("icons", [])
        self.pet_cfg = self.config.get("pet", {})
        self.ui_cfg = self.config.get("ui", {})

        for icon in self.icons:
            icon["_avatar"] = self._resolve_avatar(icon)

        qt = QApplication.instance()
        self._launch = launcher.LaunchController(qt)
        self._catalog_jobs = LatestJob("pet-catalog", qt)
        self._index_jobs = LatestJob("pet-software-index", qt)
        self._browser_jobs = LatestJob("pet-browser", qt)
        self._center_process = QProcess(qt)
        self._center_process.started.connect(self._center_started)
        self._center_process.errorOccurred.connect(self._center_error)
        self._center_process.finished.connect(self._center_finished)
        self._center_deadline = QTimer(self._center_process)
        self._center_deadline.setSingleShot(True)
        self._center_deadline.setInterval(30000)
        self._center_deadline.timeout.connect(self._center_process.kill)
        self._trash_recovery = LatestJob("pet-trash-recovery", qt)
        self._closed = False
        self._catalog_loading = False
        self._catalog_reload_again = False
        self._indexed = False

        self.pet = PetWindow(self._default_pet_avatar(),
                             size=self.pet_cfg.get("size", 140),
                             config_path=POS_PATH, opacity=self.pet_cfg.get("opacity", 1.0),
                             edge_snap=self.pet_cfg.get("edge_snap", True),
                             animation_path=self._default_pet_animation(),
                             animated=ANIMATION_TRIAL_AVAILABLE and self.pet_cfg.get("animated", False))
        self._launch.waiting_changed.connect(
            lambda waiting: self.pet.set_busy("launch", "正在等待目标窗口…" if waiting else ""))
        self.pet.animation_failed.connect(self._animation_fallback)
        self.pet.panel_requested.connect(self._show_panel)
        self.pet.skill_workbench_requested.connect(self._open_skill_workbench)
        self.pet.moved.connect(self._follow_pet)
        self.pet.show()

        center = self.config.get("skill_center")
        entry = center.get("entry") if isinstance(center, dict) else None
        self._skill_center_entry = None
        center_name = None
        if isinstance(entry, str) and "\0" not in entry:
            path = Path(entry)
            if path.is_absolute() and path.name.casefold() == "launch_app.py":
                self._skill_center_entry = path
                label = center.get("name")
                center_name = label.strip() if isinstance(label, str) and label.strip() else "技能中心"
        self.panel = Panel(self.icons,
                           hide_ms=self.ui_cfg.get("panel_hide_ms", 900),
                           rows=self.config.get("panel", {}).get("rows"), skill_center_name=center_name)
        self.panel.agent_clicked.connect(self._on_agent)
        self.panel.search_requested.connect(self._open_search)
        self.panel.skill_workbench_requested.connect(self._open_skill_workbench)
        self.panel.skill_center_requested.connect(self._open_skill_center)

        self.search = SearchWindow([],
                                   hide_ms=self.ui_cfg.get("search_hide_ms", 1200))
        self.search.target_chosen.connect(self._on_target)

        self.skill_config = self.config.get("skills", {})
        self.skill_catalog = SkillCatalog(self.skill_config, overlay_path=ROOT / "data" / "custom_localizations.json")
        home = Path.home()
        primary = home / "Desktop" / "my-skills"
        self.skill_trash = None
        if SKILL_TRASH_AVAILABLE and primary in self.skill_catalog.skill_roots:
            try:
                self.skill_trash = SkillTrash(primary, ROOT / "data", dsh_alias=home / ".dsh" / "skills")
            except (OSError, AttributeError, ValueError):
                LOG.exception("无法初始化技能回收站，技能库保持只读")
        self.skill_store = self.skill_window = self._catalog_snapshot = None
        self.windows = WindowCoordinator(self.pet, self.panel, self.search, qt)
        self.tray = self._build_tray()
        if qt.platformName() == "windows":
            QTimer.singleShot(1000, self.tray, self._log_tray_status)
        self._startup_warning = "\n".join(message for message in (loaded_config.warning, self.pet.position_warning)
                                         if message)
        self._startup_timer = QTimer(qt)
        self._startup_timer.setSingleShot(True)
        self._startup_timer.timeout.connect(self._after_start)
        self._startup_timer.start(0)
        qt.aboutToQuit.connect(self.shutdown)

    # ── 资源 ──

    def _resolve_avatar(self, icon):
        custom = icon.get("avatar")
        if custom:
            path = ROOT / custom if not os.path.isabs(custom) else Path(custom)
            if path.exists():
                return str(path)
        if icon.get("kind", "exe") == "exe":
            try:
                return icon_tool.cached_avatar(icon["target"], str(checked_destination(CACHE_DIR)))
            except (OSError, RuntimeError, ValueError):
                LOG.exception("无法加载或缓存智能体图标")
        return None

    def _default_pet_avatar(self):
        last = self.pet_cfg.get("avatar")
        if last:
            path = ROOT / last if not os.path.isabs(last) else Path(last)
            if path.exists():
                return str(path)
        for icon in self.icons:
            if icon.get("_avatar"):
                return icon["_avatar"]
        return str(ROOT / "assets" / "pet.png")

    @staticmethod
    def _animation_for(icon):
        animation = icon.get("pet_animation")
        return ROOT / animation if animation else None

    def _default_pet_animation(self):
        if self.pet_cfg.get("avatar"):
            return None
        icon = next((icon for icon in self.icons if icon.get("_avatar")), None)
        return self._animation_for(icon) if icon else None

    # ── 交互 ──

    def _show_panel(self, pet_rect: QRect):
        self.windows.show_panel(pet_rect)

    def _follow_pet(self):
        """桌宠被拖动或缩放时，已经打开的面板跟着走。"""
        self.windows.follow_pet()

    def _after_start(self):
        if self._startup_warning:
            self._skill_notice(self._startup_warning)
        if self.skill_trash:
            self._trash_recovery.submit(lambda _: self.skill_trash.recover(), self._trash_recovered)
        if not self._indexed:
            self._indexed = True
            extras = [search_tool.Entry(i["name"], (i.get("kind", "exe"), i["target"]), aliases=i.get("aliases", ()))
                      for i in self.icons]
            self._index_jobs.submit(lambda _: search_tool.build_index(extra=extras),
                                    lambda index, error: self.search.set_index(index) if not error else None)

    def _open_search(self):
        self.windows.show_search()

    def _open_skill_center(self):
        entry = self._skill_center_entry
        if entry is None or self._center_process.state() != QProcess.NotRunning:
            return
        self.pet.set_busy("skill-center", "正在打开技能中心…")
        self._center_deadline.start()
        pythonw = Path(sys._base_executable).with_name("pythonw.exe")
        self._center_process.setWorkingDirectory(str(entry.parent))
        self._center_process.start(str(pythonw), ["-B", "-X", "utf8", str(entry), "--from-pet"])

    def _center_started(self):
        launcher.user32.AllowSetForegroundWindow(self._center_process.processId())
        self.panel.hide()

    def _center_error(self, error):
        if error == QProcess.FailedToStart and not self._closed:
            self._center_deadline.stop()
            self.pet.set_busy("skill-center")
            self.panel.hide()
            self._center_warning(self._center_process.errorString())

    def _center_finished(self, code, status):
        detail = bytes(self._center_process.readAllStandardError()).decode("utf-8", "replace").strip()
        if self._closed:
            return
        expired = not self._center_deadline.isActive()
        self._center_deadline.stop()
        self.pet.set_busy("skill-center")
        if expired:
            logfile = self._skill_center_entry.parent / "data" / "skill-center.log"
            self._center_warning(f"未能在限定时间内确认浏览器窗口。启动日志位于\n{logfile}")
        elif code or status == QProcess.CrashExit:
            self._center_warning(detail or f"启动程序提前退出，退出码 0x{code & 0xffffffff:08X}。")

    def _center_warning(self, detail):
        LOG.error("技能中心启动失败：%s", detail)
        QMessageBox.warning(self.pet, "技能中心启动失败", detail)

    def _trash_recovered(self, _records, error):
        if self.skill_window:
            self.skill_window.refresh_trash_status()
        if error:
            self._report_catalog(f"技能回收站暂不可用：{error}")

    def _open_skill_workbench(self):
        if self.skill_window is None:
            window = SkillWindow(self.icons, self.skill_catalog, self.skill_store, self.skill_config,
                                 coordinator=self.windows, deferred=True, trash=self.skill_trash)
            self.skill_window = self.windows.workbench = window
            window.dispatch_requested.connect(self._on_skill_dispatch)
            window.intake_dispatch_requested.connect(self._on_intake_dispatch)
            window.open_original_web_requested.connect(self._on_open_original_web)
            window.reload_requested.connect(self._reload_skill_catalog)
            window.cancel_launch_requested.connect(self._launch.cancel)
            if self._catalog_snapshot:
                window.install_snapshot(self._catalog_snapshot, self.skill_store, announce=False)
        self.windows.show_workbench()
        if self._catalog_snapshot is None and not self._catalog_loading:
            self._reload_skill_catalog(announce=False)

    def _reload_skill_catalog(self, *, announce=True):
        if self._catalog_loading:
            self._catalog_reload_again = True
            return
        self._catalog_loading = True
        self.pet.set_busy("catalog", "正在刷新技能目录…")
        if self.skill_window and announce:
            self.skill_window.show_notice("正在刷新技能目录…")
        current_store = self.skill_store
        current_state = current_store.catalog_state() if current_store else None

        def load(cancelled):
            store = current_store or SkillStore(ROOT / "data" / "skill_state.json")
            snapshot = self.skill_catalog.load(current_state or store.catalog_state(), cancelled=cancelled)
            if snapshot and not cancelled.is_set():
                try:
                    store.register_inventory(snapshot, retained_ids=self.skill_trash.blocked_ids if self.skill_trash else ())
                except (OSError, RuntimeError, ValueError) as exc:
                    snapshot.warnings.append(f"技能入库基线保存失败：{exc}")
            return snapshot, store

        def complete(result, error):
            self._catalog_loading = False
            if self._catalog_reload_again:
                self._catalog_reload_again = False
                QTimer.singleShot(0, lambda: self._reload_skill_catalog(announce=False) if not self._closed else None)
            self.pet.set_busy("catalog")
            if error:
                self._report_catalog(f"技能目录加载失败：{error}")
                return
            snapshot, store = result
            if not snapshot:
                return
            if self._catalog_snapshot and snapshot.stats["missing_roots"]:
                missing = "、".join(snapshot.stats["missing_roots"])
                self._report_catalog(f"技能目录不可用：{missing}。已保留上次可用目录。")
                return
            self._catalog_snapshot, self.skill_store = snapshot, store
            if self.skill_window:
                self.skill_window.install_snapshot(snapshot, store, announce=announce)
            elif announce:
                warnings = [*snapshot.warnings,
                            *(f"目录不存在：{root}" for root in snapshot.stats["missing_roots"]),
                            store.warning]
                stats = snapshot.stats
                self._skill_notice("\n".join(filter(None, warnings)) or
                                   f"技能目录已刷新。可用 {stats['available']} / 共 {stats['total']}。")

        self._catalog_jobs.submit(load, complete)

    def _report_catalog(self, message):
        if self.skill_window:
            self.skill_window.show_notice(message)
        self._skill_notice(message)

    def _on_skill_dispatch(self, agent_id, draft_text, trial_payload):
        icon = next((item for item in self.icons if item["id"] == agent_id), None)
        target = build_target(icon) if icon else None
        if target and self._launch.pending_for(target):
            return
        self._launch.cancel()
        notices = list(trial_payload.get("warnings", []))
        copied = True
        try:
            QApplication.clipboard().setText(draft_text)
        except (OSError, RuntimeError) as exc:
            notices.append(f"无法复制草稿：{exc}")
            copied = False
        trial_id = None
        try:
            trial = self.skill_store.add_trial(
                trial_payload["skill_id"], trial_payload["skill_title"], trial_payload["brief"],
                agent_id, draft_text, kind=trial_payload.get("kind"),
                primary_id=trial_payload.get("primary_id"), members=trial_payload.get("members"),
                copy_status="copied" if copied else "failed",
                delivery_status="copied" if copied and not agent_id else "unknown" if target else "denied",
                draft_context=trial_payload.get("draft_context"),
                draft_paths=trial_payload.get("draft_paths"),
            )
            trial_id = trial["id"]
            self.skill_window.history_changed()
        except (OSError, RuntimeError, ValueError) as exc:
            notices.append(f"使用记录保存失败：{exc}")

        def publish(message, pending=False):
            lines = "\n".join([message, *notices])
            if agent_id:
                self.skill_window.set_launch_pending(pending)
            self.skill_window.show_notice(lines)
            if not pending:
                self._skill_notice(lines)

        if not copied:
            publish("未复制草稿。")
            return
        if not target:
            message = "找不到目标智能体。草稿已复制。" if agent_id else "草稿已复制，可手动粘贴。"
            publish(message)
            return

        def update(outcome):
            if trial_id and (outcome.final or outcome.state == launcher.LaunchState.LAUNCH_ACCEPTED):
                status = {launcher.FOCUSED: "focused", launcher.LaunchState.LAUNCH_ACCEPTED: "launch_accepted",
                          launcher.LaunchState.DENIED: "denied", launcher.LaunchState.TIMEOUT: "timeout",
                          launcher.LaunchState.NOT_FOUND: "denied", launcher.LaunchState.CANCELLED: "cancelled"}
                try:
                    self.skill_store.update_delivery(trial_id, status.get(outcome.state, "unknown"))
                    self.skill_window.history_changed()
                except (OSError, RuntimeError, ValueError) as exc:
                    notices.append(f"投递状态保存失败：{exc}")
            if outcome.state == launcher.FOCUSED:
                self._sync_pet_avatar(icon)
                self.windows.hide_after_launch()
                message = f"已复制草稿并切到 {icon['name']}，请手动粘贴。"
            else:
                message = f"草稿已复制。{self._result_message(outcome)}"
            publish(message, pending=not outcome.final)

        self._launch.request(target, update)

    def _on_intake_dispatch(self, agent_id, prompt):
        icon = next((item for item in self.icons if item["id"] == agent_id), None)
        if not icon:
            return
        target = build_target(icon)
        if self._launch.pending_for(target):
            self._skill_notice("正在等待该目标窗口，入库提示词尚未复制。")
            return
        try:
            QApplication.clipboard().setText(prompt)
        except (OSError, RuntimeError) as exc:
            self._skill_notice(f"无法复制入库提示词：{exc}")
            return

        def update(outcome):
            if outcome.final:
                result = f"已切到 {icon['name']}，请手动粘贴。" if outcome.state == launcher.FOCUSED else self._result_message(outcome)
                self._skill_notice(f"入库提示词已复制。{result}")

        self._launch.request(target, update)

    def _on_open_original_web(self, original_id):
        url = original_web_url(original_id)
        if url is None:
            self._skill_notice("请选择工作台中的原版网站入口。")
            return
        self._browser_jobs.submit(lambda _: launcher.open_url_in_chrome(url),
                                  lambda result, error: self._skill_notice(result[1] if not error else "打开网站失败。"))

    def _skill_notice(self, message):
        self.tray.showMessage("技能选择器", message, QSystemTrayIcon.Information, 4000)

    def _on_agent(self, agent_id):
        icon = next((i for i in self.icons if i["id"] == agent_id), None)
        if not icon:
            return
        target = build_target(icon)
        if self._launch.pending_for(target):
            return
        prompt = (icon.get("prompt") or "").strip()
        if prompt:
            QApplication.clipboard().setText(prompt)
        self.panel.hide()
        self._launch.request(target, lambda result: self._notify(result, icon))

    def _sync_pet_avatar(self, icon):
        if icon.get("_avatar") and not self.pet_cfg.get("avatar"):
            self.pet.set_avatar(icon["_avatar"], self._animation_for(icon))

    def _on_target(self, entry):
        kind, path = entry.target if isinstance(entry.target, tuple) else ("exe", entry.target)
        self.panel.hide()
        self._launch.request(launcher.Target(kind, path), self._notify)

    @staticmethod
    def _result_message(outcome):
        if outcome.state == launcher.LaunchState.LAUNCH_ACCEPTED and not outcome.final:
            return "系统已受理，正在等待窗口…"
        return outcome.detail or RESULT_TEXT.get(outcome.state, "目标启动失败。")

    def _notify(self, outcome, icon=None):
        if not outcome.final:
            return
        if outcome.state == launcher.FOCUSED:
            if icon:
                self._sync_pet_avatar(icon)
            return
        self.tray.showMessage("桌宠启动器", self._result_message(outcome), QSystemTrayIcon.Information, 2000)

    # ── 托盘 ──

    def _tray_icon(self):
        """托盘图标：合体形象（assets/pet.png）；图缺失时退化为九宫格。"""
        pixmap = QPixmap(str(ROOT / "assets" / "pet.png"))
        if not pixmap.isNull():
            return QIcon(pixmap.scaled(32, 32, Qt.KeepAspectRatio, Qt.SmoothTransformation))

        size = 64
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor(64, 74, 96)))
        painter.drawRoundedRect(2, 2, size - 4, size - 4, 15, 15)
        painter.setBrush(QBrush(QColor(255, 255, 255, 235)))
        block, gap, origin = 18, 8, 10
        for row in range(2):
            for col in range(2):
                painter.drawRoundedRect(origin + col * (block + gap),
                                        origin + row * (block + gap),
                                        block, block, 4, 4)
        painter.end()
        return QIcon(pixmap)

    def _build_tray(self):
        tray = QSystemTrayIcon(self._tray_icon(), self.pet)
        tray.setToolTip("桌宠启动器 · 运行中")

        menu = QMenu(self.pet)

        show_action = QAction("显示桌宠", menu)
        show_action.triggered.connect(self._restore_pet)
        menu.addAction(show_action)

        hide_action = QAction("隐藏桌宠", menu)
        hide_action.triggered.connect(self.pet.hide)
        menu.addAction(hide_action)

        menu.addAction("重置桌宠位置", lambda: self.windows.restore_pet(reset=True))
        self._animation_action = QAction("动图桌宠", menu)
        self._animation_action.setCheckable(True)
        self._animation_action.setEnabled(ANIMATION_TRIAL_AVAILABLE and self._default_pet_animation() is not None)
        animated = self._animation_action.isEnabled() and self.pet_cfg.get("animated", False)
        self._animation_action.setChecked(animated)
        self._animation_action.setText("静态省电" if animated else "动图桌宠")
        self._animation_action.toggled.connect(self._toggle_animation)
        menu.addAction(self._animation_action)

        menu.addSeparator()

        menu.addAction("技能选择器", self._open_skill_workbench)
        menu.addAction("刷新技能目录", self._reload_skill_catalog)
        cancel_launch = menu.addAction("取消启动等待", self._launch.cancel)
        cancel_launch.setVisible(False)
        self._launch.waiting_changed.connect(cancel_launch.setVisible)
        menu.addSeparator()

        self._autostart_action = QAction("开机自动启动", menu)
        self._autostart_action.setCheckable(True)
        self._autostart_action.setChecked(autostart_enabled())
        self._autostart_action.toggled.connect(self._toggle_autostart)
        menu.addAction(self._autostart_action)

        menu.addSeparator()

        quit_action = QAction("退出", menu)
        quit_action.triggered.connect(self._quit)
        menu.addAction(quit_action)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        return tray

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._restore_pet()

    def _log_tray_status(self):
        if self._closed:
            return
        level = launcher.current_integrity_rid()
        rect = self.tray.geometry()
        LOG.info("桌宠 PID=%s，完整性=%s，托盘可用=%s，Windows 返回的图标位置=%s",
                 os.getpid(), hex(level) if level is not None else "未知",
                 self.tray.isSystemTrayAvailable(), rect.getRect() if not rect.isEmpty() else "未取得")

    def _toggle_autostart(self, enabled):
        ok = set_autostart(enabled)
        if not ok:
            with QSignalBlocker(self._autostart_action):
                self._autostart_action.setChecked(not enabled)
            self.tray.showMessage("桌宠启动器", "开机自启设置失败", QSystemTrayIcon.Warning, 2500)
        else:
            self.tray.setToolTip("桌宠启动器 · 运行中" + ("（开机自启）" if enabled else ""))

    def _toggle_animation(self, enabled):
        self.pet.set_animated(enabled)
        self._animation_action.setText("静态省电" if enabled else "动图桌宠")

    def _animation_fallback(self, message):
        LOG.warning("桌宠动图不可用，已回到静态：%s", message)
        self._animation_action.setChecked(False)
        self.tray.showMessage("桌宠启动器", "动图不可用，已切回静态形象。", QSystemTrayIcon.Information, 3000)

    def _restore_pet(self):
        self.windows.restore_pet()

    def _quit(self):
        QApplication.instance().quit()

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        self._startup_timer.stop()
        self._launch.close()
        self._catalog_jobs.close()
        self._index_jobs.close()
        self._browser_jobs.close()
        self._center_deadline.stop()
        if self._center_process.state() != QProcess.NotRunning:
            self._center_process.kill()
        self._trash_recovery.close()
        if self.skill_window:
            self.skill_window.stop_background()
        self.pet.set_busy("launch")
        self.pet.set_busy("catalog")
        self.pet.set_busy("skill-center")
        self.pet.stop_animation()
        self.pet.flush_position()
        self.tray.hide()

    def wait_for_workers(self):
        workers = QApplication.instance().findChildren(LatestJob)
        workers.extend(self.pet.findChildren(LatestJob))
        if self.skill_window:
            workers.extend(self.skill_window.findChildren(LatestJob))
        deadline = monotonic() + 0.5
        for worker in workers:
            worker.wait(max(0, deadline - monotonic()))


def _configure_logging():
    path = checked_destination(ROOT / "data" / "pet-launcher.log")
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=512 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.INFO)

    def report(kind, value, traceback):
        LOG.critical("未捕获异常", exc_info=(kind, value, traceback))

    sys.excepthook = report


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    instance = SingleInstance(ROOT, app)
    try:
        if not instance.acquire():
            return 0
        _configure_logging()
        launcher_app = LauncherApp()
        app._launcher = launcher_app
        instance.wake_requested.connect(launcher_app._restore_pet)
        result = app.exec()
        launcher_app.wait_for_workers()
        return result
    except Exception as exc:
        LOG.exception("桌宠启动失败")
        QMessageBox.critical(None, "桌宠启动失败", str(exc))
        return 1
    finally:
        instance.close()


if __name__ == "__main__":
    sys.exit(main())
