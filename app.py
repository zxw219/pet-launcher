"""入口：加载配置 → 建索引 → 桌宠 + 右键面板 + 托盘。

启动方式（不要用会弹控制台的 python.exe）：
    <Python312>/pythonw.exe app.py
"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QAction, QBrush, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from core import icons as icon_tool
from core import launcher
from core import search as search_tool
from ui.panel import Panel
from ui.pet_window import PetWindow
from ui.search_window import SearchWindow

CONFIG_PATH = ROOT / "config" / "agents.json"
POS_PATH = ROOT / "data" / "pos.json"
CACHE_DIR = ROOT / "assets" / "cache"

RESULT_TEXT = {
    launcher.NOT_FOUND: "找不到程序",
    launcher.DENIED: "已打开，但没能切到前台",
    launcher.STARTED_SLOW: "正在启动…",
}


STARTUP_DIR = (Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows"
               / "Start Menu" / "Programs" / "Startup")
STARTUP_FILE = STARTUP_DIR / "pet-launcher.vbs"

VBS_TEMPLATE = (
    'Set shell = CreateObject("WScript.Shell")\n'
    'shell.CurrentDirectory = "{root}"\n'
    'shell.Run """{pythonw}"" ""{app}""", 0, False\n'
)


def _pythonw_path():
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe":
        candidate = exe.with_name("pythonw.exe")
        if candidate.exists():
            return candidate
    return exe


def autostart_enabled():
    return STARTUP_FILE.exists()


def set_autostart(enabled):
    """在启动目录放/删一个 vbs，实现开机自启。返回是否成功。"""
    try:
        if enabled:
            STARTUP_DIR.mkdir(parents=True, exist_ok=True)
            content = VBS_TEMPLATE.format(root=ROOT,
                                          pythonw=_pythonw_path(),
                                          app=ROOT / "app.py")
            STARTUP_FILE.write_text(content, encoding="utf-8")
        elif STARTUP_FILE.exists():
            STARTUP_FILE.unlink()
        return True
    except OSError:
        return False


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def build_target(icon):
    kind = icon.get("kind", "exe")
    return launcher.Target(kind, icon["target"])


class LauncherApp:
    def __init__(self):
        self.config = load_config()
        self.icons = self.config.get("icons", [])
        self.pet_cfg = self.config.get("pet", {})
        self.ui_cfg = self.config.get("ui", {})

        for icon in self.icons:
            icon["_avatar"] = self._resolve_avatar(icon)

        self.index = search_tool.build_index(
            extra=[search_tool.Entry(i["name"], (i.get("kind", "exe"), i["target"]))
                   for i in self.icons]
        )

        self.pet = PetWindow(self._default_pet_avatar(),
                             size=self.pet_cfg.get("size", 140),
                             config_path=str(POS_PATH))
        self.pet.panel_requested.connect(self._show_panel)
        self.pet.moved.connect(self._follow_pet)
        self.pet.show()

        self.panel = Panel(self.icons,
                           hide_ms=self.ui_cfg.get("panel_hide_ms", 900),
                           rows=self.config.get("panel", {}).get("rows"))
        self.panel.agent_clicked.connect(self._on_agent)
        self.panel.search_requested.connect(self._open_search)

        self.search = SearchWindow(self.index,
                                   hide_ms=self.ui_cfg.get("search_hide_ms", 1200))
        self.search.target_chosen.connect(self._on_target)

        self.tray = self._build_tray()

    # ── 资源 ──

    def _resolve_avatar(self, icon):
        custom = icon.get("avatar")
        if custom:
            path = ROOT / custom if not os.path.isabs(custom) else Path(custom)
            if path.exists():
                return str(path)
        if icon.get("kind", "exe") == "exe":
            return icon_tool.cached_avatar(icon["target"], str(CACHE_DIR))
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
        return None

    # ── 交互 ──

    def _show_panel(self, pet_rect: QRect):
        self.panel.show_at(pet_rect)

    def _follow_pet(self):
        """桌宠被拖动或缩放时，已经打开的面板跟着走。"""
        if self.panel.isVisible():
            self.panel.move_to(self.pet.frameGeometry())

    def _open_search(self):
        self.panel.hide()
        self.search.show_centered()

    def _on_agent(self, agent_id):
        icon = next((i for i in self.icons if i["id"] == agent_id), None)
        if not icon:
            return
        prompt = (icon.get("prompt") or "").strip()
        if prompt:
            QApplication.clipboard().setText(prompt)
        result, _hwnd = launcher.launch(build_target(icon))
        # 配置了固定形象（pet.avatar）就不跟随智能体切换
        if icon.get("_avatar") and not self.pet_cfg.get("avatar"):
            self.pet.set_avatar(icon["_avatar"])
        self.panel.hide()
        self._notify(result)

    def _on_target(self, entry):
        kind, path = entry.target if isinstance(entry.target, tuple) else ("exe", entry.target)
        result, _hwnd = launcher.launch(launcher.Target(kind, path))
        self.panel.hide()
        self._notify(result)

    def _notify(self, result):
        message = RESULT_TEXT.get(result)
        if message:
            self.tray.showMessage("桌宠启动器", f"{message}", QSystemTrayIcon.Information, 2000)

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

        menu = QMenu()

        show_action = QAction("显示桌宠", menu)
        show_action.triggered.connect(self._restore_pet)
        menu.addAction(show_action)

        hide_action = QAction("隐藏桌宠", menu)
        hide_action.triggered.connect(self.pet.hide)
        menu.addAction(hide_action)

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

    def _toggle_autostart(self, enabled):
        ok = set_autostart(enabled)
        if not ok:
            self._autostart_action.setChecked(not enabled)
            self.tray.showMessage("桌宠启动器", "开机自启设置失败", QSystemTrayIcon.Warning, 2500)
        else:
            self.tray.setToolTip("桌宠启动器 · 运行中" + ("（开机自启）" if enabled else ""))

    def _restore_pet(self):
        self.pet.show()
        self.pet.raise_()

    def _quit(self):
        self.tray.hide()
        QApplication.instance().quit()


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    launcher_app = LauncherApp()
    app._launcher = launcher_app
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
