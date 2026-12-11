"""技能目录、草稿、使用历史与原版提示词库工作台。"""

from collections import defaultdict
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path

from PySide6.QtCore import QEvent, QSignalBlocker, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QIcon, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog,
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit, QMenu,
    QPlainTextEdit, QPushButton, QScrollArea, QSizeGrip, QSizePolicy, QSplitter,
    QStackedWidget, QTabBar, QToolButton, QVBoxLayout, QWidget,
)

from core.background import LatestJob
from core.drafts import Draft, USAGE_MODES, draft_basis, dsh_envelope_matches
from core.originals import ORIGINALS, YOUMIND_SKILL_ID, search_youmind_isolated
from core.settings import atomic_write, checked_destination
from core.skill_catalog import apply_skill_state
from core.skill_logic import (
    CATEGORY_LABELS, DRAFT_MODE_LABELS, STATUS_LABELS, build_dispatch_prompt,
    filter_and_score_skills, recommendation_category, recommend_skills,
)
from ui.intake_window import IntakeDialog
from ui.input_method import EditorDialog, InputMethodGuard
from ui.skill_list import FixedRowView, Row
from ui.window_coordinator import sufficiently_visible


_STYLE = """
QWidget { color: #eef0f7; font-size: 13px; }
QDialog, QMenu { background: #242530; }
QMenu { border: 1px solid #4c4e62; padding: 4px; }
QMenu::item { padding: 6px 14px; }
QMenu::item:selected { background: #334878; border-radius: 4px; }
QFrame#card {
    background: #23242e;
    border: 1px solid #363743;
    border-radius: 9px;
}
QFrame#card[selected="true"] { background: #252e45; border-color: #5a8cff; }
QFrame#card[unavailable="true"] { background: #23232b; border-color: #31323c; }
QLabel#title { font-size: 16px; font-weight: 700; }
QLabel#heading { font-weight: 650; }
QLabel#secondary, QLabel#skillId { color: #a9adbf; }
QLabel#skillId { font-family: Consolas; font-size: 11px; }
QLabel#badge, QLabel#primary, QLabel#warning {
    border-radius: 5px;
    padding: 3px 6px;
}
QLabel#badge { color: #cbdaff; background: #2e3956; font-size: 11px; }
QLabel#primary { color: #e1d2ff; background: #482f70; border: 1px solid #9b72ff; }
QLabel#rating, QPushButton#favorite { color: #f5b841; }
QLabel#warning { color: #ffd895; background: #352b22; }
QLabel#missing { color: #ffacac; }
QListView { background: #1d1e27; border: 1px solid #393b4a; border-radius: 6px; padding: 2px; }
QListView:focus { border-color: #5a8cff; }
QPushButton, QToolButton {
    color: #eef0f7;
    background: #2c2d39;
    border: 1px solid #454658;
    border-radius: 6px;
    padding: 4px 7px;
    min-height: 19px;
}
QPushButton:hover, QToolButton:hover { background: #383b4e; border-color: #666b86; }
QPushButton:checked, QToolButton:checked { background: #344879; border-color: #5a8cff; }
QPushButton:focus, QToolButton:focus, QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus {
    border-color: #5a8cff;
}
QPushButton:disabled { color: #8a8d9c; background: #272832; border-color: #383943; }
QPushButton#action { background: #354d85; border-color: #5a8cff; }
QPushButton#action:hover { background: #405e9e; }
QToolButton#recommendToggle { text-align: left; }
QLineEdit, QComboBox, QPlainTextEdit {
    color: #f1f2fa;
    background: #1d1e27;
    border: 1px solid #414354;
    border-radius: 6px;
    padding: 4px 6px;
    selection-background-color: #435fab;
}
QComboBox QAbstractItemView {
    color: #eef0f7;
    background: #292b37;
    selection-background-color: #435fab;
}
QScrollArea { background: transparent; border: 0; }
QWidget#scrollContent { background: transparent; }
QScrollBar:vertical { background: transparent; width: 9px; margin: 0; }
QScrollBar:horizontal { background: transparent; height: 9px; margin: 0; }
QScrollBar::handle { background: #52556d; border-radius: 4px; min-height: 24px; min-width: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QSplitter::handle { background: #343544; border-radius: 2px; }
QTabBar::tab {
    color: #b9bfce;
    border-bottom: 2px solid transparent;
    padding: 6px 9px;
}
QTabBar::tab:selected { color: #e1eaff; border-bottom-color: #5a8cff; }
QTabBar::tab:hover { color: #ffffff; }
"""


def _label(text="", name="", *, wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.PlainText)
    widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


class _SingleLine(QLabel):
    """单行卡片文字，按可用宽度省略，并保留完整 tooltip。"""

    def __init__(self, text="", name=""):
        super().__init__()
        self.setTextFormat(Qt.PlainText)
        self.setObjectName(name)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.set_content(text)

    def set_content(self, text):
        self._content = " ".join(str(text or "").split())
        self.setToolTip(self._content)
        self._elide()

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(self._content, Qt.ElideRight, self.contentsRect().width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()


def _button(text, action, name=""):
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.setDefault(False)
    button.setObjectName(name)
    button.setCursor(Qt.PointingHandCursor)
    button.clicked.connect(lambda _checked=False: action())
    return button


def _combo(options, name=""):
    combo = QComboBox()
    combo.setObjectName(name)
    combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(7)
    for label, value in options:
        combo.addItem(label, value)
    return combo


def _column(widget, margins=(0, 0, 0, 0), spacing=7):
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def _scroll_column():
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    content = QWidget()
    content.setObjectName("scrollContent")
    layout = _column(content, (0, 0, 3, 0), spacing=6)
    layout.setAlignment(Qt.AlignTop)
    scroll.setWidget(content)
    return scroll, layout


def _card():
    frame = QFrame()
    frame.setObjectName("card")
    return frame, _column(frame, (9, 7, 9, 7), spacing=5)


def _clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()


def _show_text(widget, text):
    widget.setText(text)
    widget.setVisible(bool(text))


def _local_time(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return value


def _can_select(skill):
    return skill and skill.get("available") and skill.get("status") != "retired"


def _family_title(family):
    title = family.get("title")
    if isinstance(title, dict):
        title = title.get("zh") or title.get("en")
    return title or family["id"]


class SkillWindow(QWidget):
    dispatch_requested = Signal(str, str, dict)
    intake_dispatch_requested = Signal(str, str)
    open_original_web_requested = Signal(str)
    reload_requested = Signal()
    cancel_launch_requested = Signal()

    def __init__(self, icons, catalog, store, config, parent=None, *, coordinator=None, deferred=False, trash=None):
        super().__init__(parent, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setWindowTitle("技能选择器 · 跨智能体工作台")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(_STYLE)
        self._icons = {icon["id"]: icon for icon in icons}
        self._catalog = catalog
        self._store = store
        self._coordinator = coordinator
        self._deferred = deferred
        self._ime = InputMethodGuard(self)
        self._youmind_jobs = LatestJob("pet-youmind", self)
        self._recommend_jobs = LatestJob("pet-recommend", self)
        self._trash = trash
        self._trash_probe = LatestJob("pet-trash-inspect", self) if trash else None
        self._trash_jobs = LatestJob("pet-trash-move", self) if trash else None
        self._trash_busy = False
        self._youmind_draft = None
        self._youmind_counts = None
        self._default_draft_mode = config.get("default_draft_mode", "portable")
        self._window_width = config.get("window_width", 980)
        self._window_height = config.get("window_height", 720)
        self._selected = []
        self._roles = {}
        self._expanded_families = {}
        self._query_expanded = {}
        self._family_query = ""
        self._frequency = {}
        self._scene_id = ""
        self._family_groups = {}
        self._recommended_task = None
        self._recommend_in_flight = False
        self._drafts = {mode: Draft() for mode in USAGE_MODES}
        self._active_mode = "single"
        self._restored_state = False
        self._recent_ids = ()
        self._history_dirty = True
        self._history_lookup = {}
        self._dispatch_buttons = {}
        self._drag_origin = None
        self._compact_header = None
        self._snapshot = None
        self._skills = {}
        self._filter_timer = self._debounce(self._render_catalog)
        self._preview_timer = self._debounce(self._update_preview)
        self._history_timer = self._debounce(self._render_history)
        self._save_timer = self._debounce(self._save_workbench)
        self._save_timer.setInterval(350)
        self._center_resizing = False
        self.setMinimumSize(720, 560)

        layout = _column(self, (12, 10, 12, 12), spacing=8)
        layout.setSizeConstraint(QLayout.SetNoConstraint)
        layout.addWidget(self._build_header())
        self._notice = _label(name="warning", wrap=True)
        self._notice.hide()
        notice_row = QHBoxLayout()
        notice_row.addWidget(self._notice, 1)
        self._cancel_launch = _button("取消等待", self.cancel_launch_requested.emit)
        self._cancel_launch.hide()
        notice_row.addWidget(self._cancel_launch)
        layout.addLayout(notice_row)
        self._pages = QStackedWidget()
        self._pages.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self._pages.addWidget(self._build_catalog_page())
        self._pages.addWidget(self._build_history_page())
        self._pages.addWidget(self._build_originals_page())
        self._tabs.currentChanged.connect(self._change_tab)
        layout.addWidget(self._pages, 1)
        grip = QSizeGrip(self)
        grip.setToolTip("拖动调整工作台大小")
        layout.addWidget(grip, 0, Qt.AlignRight)
        self._escape = QShortcut(QKeySequence(Qt.Key_Escape), self)
        self._escape.activated.connect(self._close_from_escape)
        if not deferred:
            self.reload(announce=False)
        else:
            self._pages.widget(0).setEnabled(False)
            self._stats.setText("正在准备技能目录…")
            self._update_youmind_status()

    def _debounce(self, action):
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(130)
        timer.timeout.connect(action)
        return timer

    def _build_header(self):
        header = QWidget()
        header.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._header_layout = QGridLayout(header)
        self._header_layout.setContentsMargins(0, 0, 0, 0)
        self._header_layout.setHorizontalSpacing(8)
        self._header_layout.setVerticalSpacing(2)

        heading = QWidget()
        left = _column(heading, spacing=2)
        title = _label(self.windowTitle(), "title")
        self._stats = _label(name="badge")
        left.addWidget(title)
        left.addWidget(self._stats, 0, Qt.AlignLeft)
        for widget in (header, heading, title, self._stats):
            widget.installEventFilter(self)
        self._header_layout.addWidget(heading, 0, 0)

        self._tabs = QTabBar()
        self._tabs.setExpanding(False)
        self._tabs.setDrawBase(False)
        for title in ("技能目录", "使用历史", "原版提示词库"):
            self._tabs.addTab(title)
        self._header_layout.addWidget(self._tabs, 0, 1, Qt.AlignHCenter)
        self._header_layout.setColumnStretch(1, 1)

        actions = QWidget()
        right = QHBoxLayout(actions)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(5)
        right.addWidget(_button("刷新目录", self._request_reload))
        self._intake_button = _button("新技能入库", self._open_intake)
        self._intake_button.setEnabled(False)
        right.addWidget(self._intake_button)
        if self._trash:
            self._trash_button = _button("技能回收站", self._open_trash)
            self._trash_button.setEnabled(self._trash.ready)
            right.addWidget(self._trash_button)
        json_menu = QToolButton()
        json_menu.setText("导入/导出 JSON")
        json_menu.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(json_menu)
        menu.addAction("导入 DSH v1 交换文件", self._import_json)
        menu.addAction("导出 DSH v1 交换文件", self._export_json)
        menu.addSeparator()
        menu.addAction("从桌宠备份恢复", self._restore_backup)
        menu.addAction("导出桌宠 V2 备份", partial(self._export_json, backup=True))
        json_menu.setMenu(menu)
        right.addWidget(json_menu)
        close = _button("×", self.hide)
        close.setToolTip("关闭 (Esc)")
        close.setAccessibleName("关闭技能选择器")
        right.addWidget(close)
        self._header_layout.addWidget(actions, 0, 2, Qt.AlignRight | Qt.AlignTop)
        return header

    def _build_catalog_page(self):
        page = QWidget()
        layout = _column(page)
        self._scene_scroll = QScrollArea()
        self._scene_scroll.setWidgetResizable(True)
        self._scene_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scene_scroll.setFixedHeight(43)
        bar = QWidget()
        self._scene_bar = QHBoxLayout(bar)
        self._scene_bar.setContentsMargins(2, 0, 2, 0)
        self._scene_bar.setSizeConstraint(QLayout.SetMinimumSize)
        self._scene_scroll.setWidget(bar)
        self._scene_scroll.hide()
        layout.addWidget(self._scene_scroll)
        self._splitter = QSplitter(Qt.Horizontal)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.setHandleWidth(5)
        self._splitter.addWidget(self._build_directory_column())
        self._splitter.addWidget(self._build_draft_column())
        layout.addWidget(self._splitter, 1)
        return page

    def _build_directory_column(self):
        pane = QWidget()
        layout = _column(pane, (0, 0, 7, 0))
        task_label = _label("这次想做什么？", "heading")
        layout.addWidget(task_label)
        task_row = QHBoxLayout()
        self._task = QPlainTextEdit()
        self._ime.watch(self._task)
        self._task.setObjectName("taskDescription")
        self._task.setPlaceholderText("描述任务、期望结果和限制条件…")
        self._task.setFixedHeight(72)
        self._task.textChanged.connect(self._task_changed)
        task_label.setBuddy(self._task)
        task_row.addWidget(self._task, 1)
        task_row.addWidget(_button("帮我挑技能", self._recommend, "action"), 0, Qt.AlignTop)
        layout.addLayout(task_row)

        self._recommend_toggle = QToolButton()
        self._recommend_toggle.setObjectName("recommendToggle")
        self._recommend_toggle.setCheckable(True)
        self._recommend_toggle.hide()
        self._recommend_scroll = QScrollArea()
        self._recommend_scroll.setWidgetResizable(True)
        self._recommend_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        chips = QWidget()
        chips.setObjectName("scrollContent")
        self._recommend_items = QHBoxLayout(chips)
        self._recommend_items.setContentsMargins(0, 0, 0, 0)
        self._recommend_items.setAlignment(Qt.AlignLeft)
        self._recommend_scroll.setWidget(chips)
        self._recommend_scroll.setFixedHeight(61)
        self._recommend_toggle.toggled.connect(self._toggle_recommendations)
        self._recommend_scroll.hide()
        layout.addWidget(self._recommend_toggle)
        layout.addWidget(self._recommend_scroll)

        self._search = QLineEdit()
        self._ime.watch(self._search)
        self._search.setObjectName("skillSearch")
        self._search.setPlaceholderText("搜索技能、分类、别名或拼音（空格分词）")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(lambda _text: self._filter_timer.start())
        layout.addWidget(self._search)
        selectors = QHBoxLayout()
        self._category = _combo([("全部分类", ""), *((label, key) for key, label in CATEGORY_LABELS.items())])
        self._status = _combo([("全部状态", ""), *((label, key) for key, label in STATUS_LABELS.items())])
        self._origin = _combo([("全部来源", "")])
        self._origin.setAccessibleName("按来源筛选")
        self._origin.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        for combo in (self._category, self._origin, self._status):
            combo.currentIndexChanged.connect(self._render_catalog)
            selectors.addWidget(combo, 1)
        layout.addLayout(selectors)
        options = QHBoxLayout()
        options.setSpacing(5)
        self._available = QCheckBox("仅可用")
        self._available.setChecked(True)
        self._favorites = QCheckBox("仅收藏")
        self._show_children = QCheckBox("展开全部家族")
        for check in (self._available, self._favorites, self._show_children):
            options.addWidget(check)
        self._available.toggled.connect(self._render_catalog)
        self._favorites.toggled.connect(self._render_catalog)
        self._show_children.toggled.connect(self._reset_expanded_families)
        options.addStretch(1)
        options.addWidget(_button("清空筛选", self._clear_filters))
        layout.addLayout(options)

        self._recent = QWidget()
        self._recent_row = QHBoxLayout(self._recent)
        self._recent_row.setContentsMargins(0, 0, 0, 0)
        self._recent.hide()
        layout.addWidget(self._recent)

        self._catalog_view = FixedRowView("技能目录")
        self._catalog_model = self._catalog_view.model()
        self._catalog_view.installEventFilter(self)
        self._catalog_view.selectionModel().currentChanged.connect(self._update_catalog_actions)
        self._catalog_view.doubleClicked.connect(lambda: self._catalog_action())
        layout.addWidget(self._catalog_view, 1)
        self._catalog_empty = _label("正在准备技能目录…", "secondary")
        layout.addWidget(self._catalog_empty)
        actions = QHBoxLayout()
        self._current_choose = _button("选择", self._catalog_action, "action")
        self._current_favorite = _button("收藏", lambda: self._on_current_skill(self._toggle_favorite))
        self._current_details = _button("详情", lambda: self._on_current_skill(self._show_details))
        self._current_folder = _button("打开文件夹", lambda: self._on_current_skill(self._open_skill_folder))
        for button in (self._current_choose, self._current_favorite, self._current_details, self._current_folder):
            actions.addWidget(button)
        layout.addLayout(actions)
        self._update_catalog_actions()
        return pane

    def _build_draft_column(self):
        pane = QWidget()
        layout = _column(pane, (7, 0, 0, 0))
        modes = QHBoxLayout()
        modes.setSpacing(4)
        self._usage_mode = QButtonGroup(pane)
        self._single = _button("单独使用", partial(self._change_mode, False))
        self._combine = _button("组合使用", partial(self._change_mode, True))
        for button in (self._single, self._combine):
            button.setCheckable(True)
            self._usage_mode.addButton(button)
            modes.addWidget(button)
        self._single.setChecked(True)
        modes.addStretch(1)
        modes.addWidget(_button("清空已选", self._clear_selected))
        layout.addLayout(modes)

        presets = QHBoxLayout()
        self._preset_list = QComboBox()
        self._preset_list.setAccessibleName("技能套装")
        self._preset_list.currentIndexChanged.connect(self._update_preset_actions)
        presets.addWidget(self._preset_list, 1)
        self._apply_preset_button = _button("应用套装", self._apply_preset)
        self._save_preset_button = _button("保存套装", self._save_preset)
        presets.addWidget(self._apply_preset_button)
        presets.addWidget(self._save_preset_button)
        layout.addLayout(presets)

        self._selected_scroll, self._selected_cards = _scroll_column()
        self._selected_scroll.setMinimumHeight(55)
        layout.addWidget(self._selected_scroll, 1)

        format_row = QHBoxLayout()
        format_label = _label("草稿格式")
        self._draft_format = _combo([
            ("自动按目标智能体适配（推荐）", ""),
            ("强制路径模式（Portable）", "portable"),
            ("强制 DSH 首行斜杠模式", "dsh_slash"),
        ], "draftFormat")
        self._draft_format.view().setMinimumWidth(220)
        self._draft_format.currentIndexChanged.connect(self._update_preview)
        format_label.setBuddy(self._draft_format)
        format_row.addWidget(format_label)
        format_row.addWidget(self._draft_format, 1)
        layout.addLayout(format_row)

        preview_row = QHBoxLayout()
        preview_label = _label("预览目标")
        self._preview_target = _combo([
            ("默认草稿", ""), *((icon["name"], key) for key, icon in self._icons.items()),
        ], "previewTarget")
        self._preview_target.currentIndexChanged.connect(self._update_preview)
        preview_label.setBuddy(self._preview_target)
        preview_row.addWidget(preview_label)
        preview_row.addWidget(self._preview_target, 1)
        layout.addLayout(preview_row)

        self._draft_warning = _label(name="warning", wrap=True)
        self._draft_warning.hide()
        layout.addWidget(self._draft_warning)
        self._preview = QPlainTextEdit()
        self._preview.setObjectName("draftPreview")
        self._preview.setAccessibleName("可编辑草稿")
        self._ime.watch(self._preview)
        self._preview.textChanged.connect(self._edit_preview)
        self._preview.setPlaceholderText("填写任务并选择技能后，可在这里检查完整草稿。")
        layout.addWidget(self._preview, 2)

        self._conflict_actions = QWidget()
        conflict = QHBoxLayout(self._conflict_actions)
        conflict.setContentsMargins(0, 0, 0, 0)
        self._adopt = _button("采用新生成稿", self._adopt_draft)
        self._keep = _button("保留手改稿", self._keep_draft)
        for button in (_button("对比", self._compare_drafts), self._adopt, self._keep):
            conflict.addWidget(button)
        self._conflict_actions.hide()
        layout.addWidget(self._conflict_actions)

        self._draft_status = _label(name="warning", wrap=True)
        self._draft_status.hide()
        layout.addWidget(self._draft_status)
        layout.addWidget(self._agent_buttons(self._dispatch, include_copy=True))
        return pane

    def _agent_buttons(self, dispatch, *, include_copy=False):
        widget = QWidget()
        layout = QGridLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        buttons = []
        if include_copy:
            button = _button("复制草稿", partial(dispatch, ""), "action")
            self._dispatch_buttons[""] = button
        for agent_id, icon in self._icons.items():
            button = _button(f"复制并切到 {icon['name']}", partial(dispatch, agent_id))
            if icon.get("_avatar"):
                button.setIcon(QIcon(icon["_avatar"]))
                button.setIconSize(QSize(24, 24))
            buttons.append(button)
            if include_copy:
                self._dispatch_buttons[agent_id] = button
            else:
                button.setToolTip(f"生成 YouMind 草稿 → 复制 → 切到 {icon['name']}")
        if include_copy:
            self._dispatch_grid = layout
            self._position_dispatch_buttons(2)
        else:
            for index, button in enumerate(buttons):
                layout.addWidget(button, index // 2, index % 2)
        return widget

    def _position_dispatch_buttons(self, columns):
        for button in self._dispatch_buttons.values():
            self._dispatch_grid.removeWidget(button)
        self._dispatch_grid.addWidget(self._dispatch_buttons[""], 0, 0, 1, columns)
        agents = (button for key, button in self._dispatch_buttons.items() if key)
        for index, button in enumerate(agents):
            self._dispatch_grid.addWidget(button, 1 + index // columns, index % columns)

    def _build_history_page(self):
        page = QWidget()
        layout = _column(page)
        self._history_query = QLineEdit()
        self._ime.watch(self._history_query)
        self._history_query.setPlaceholderText("搜索任务、技能、成员或目标智能体")
        self._history_query.setClearButtonEnabled(True)
        self._history_query.textChanged.connect(self._queue_history)
        layout.addWidget(self._history_query)
        self._history_view = FixedRowView("使用历史")
        self._history_model = self._history_view.model()
        self._history_view.selectionModel().currentChanged.connect(self._update_history_actions)
        layout.addWidget(self._history_view, 1)
        self._history_empty = _label("正在加载使用记录…", "secondary")
        layout.addWidget(self._history_empty)
        actions = QHBoxLayout()
        callbacks = (
            ("恢复原稿", self._load_trial), ("按当前目录重建", partial(self._load_trial, rebuild=True)),
            ("复制原稿", self._copy_history), ("评价", self._review_trial), ("删除", self._delete_trial),
        )
        self._history_buttons = []
        for label, action in callbacks:
            button = _button(label, partial(self._on_current_trial, action))
            self._history_buttons.append(button)
            actions.addWidget(button)
        layout.addLayout(actions)
        self._update_history_actions()
        return page

    def _build_originals_page(self):
        scroll, library = _scroll_column()
        for item in ORIGINALS:
            card, layout = _card()
            layout.addWidget(_label(item["title"], "heading", wrap=True))
            layout.addWidget(_label(item["description"], "secondary", wrap=True))
            if item["kind"] == "web":
                opener = partial(self.open_original_web_requested.emit, item["id"])
                layout.addWidget(_button("在 Chrome 新窗口打开", opener), 0, Qt.AlignLeft)
            else:
                self._youmind_status = _label(name="secondary", wrap=True)
                layout.addWidget(self._youmind_status)
                search = QHBoxLayout()
                self._youmind_query = QLineEdit()
                self._ime.watch(self._youmind_query)
                self._youmind_query.setPlaceholderText("按主题或用途搜索本地模板")
                self._youmind_query.returnPressed.connect(self._search_from_return)
                self._youmind_query.textChanged.connect(self._cancel_youmind_search)
                search.addWidget(self._youmind_query, 1)
                search.addWidget(_button("检索本地模板", self._search_youmind))
                layout.addLayout(search)
                results = QWidget()
                self._youmind_results = _column(results)
                layout.addWidget(results)
                self._youmind_preview = QPlainTextEdit()
                self._youmind_preview.setReadOnly(True)
                self._youmind_preview.setAccessibleName("YouMind 草稿预览")
                self._youmind_preview.setFixedHeight(128)
                self._youmind_preview.hide()
                layout.addWidget(self._youmind_preview)
                self._youmind_copy = _button("复制草稿", partial(self._dispatch_youmind, ""), "action")
                self._youmind_copy.hide()
                layout.addWidget(self._youmind_copy)
                layout.addWidget(self._agent_buttons(self._dispatch_youmind), 0, Qt.AlignLeft)
            library.addWidget(card)
        return scroll

    # ── 窗口 ──

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        shape = QPainterPath()
        shape.addRoundedRect(self.rect().adjusted(1, 1, -1, -1), 16, 16)
        painter.fillPath(shape, QColor(24, 24, 30, 248))
        painter.setPen(QPen(QColor(255, 255, 255, 34), 1))
        painter.drawPath(shape)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < 1040
        if compact != self._compact_header:
            self._header_layout.removeWidget(self._tabs)
            if compact:
                self._header_layout.addWidget(self._tabs, 1, 0, 1, 3, Qt.AlignLeft)
            else:
                self._header_layout.addWidget(self._tabs, 0, 1, Qt.AlignHCenter)
            self._position_dispatch_buttons(2)
            self._compact_header = compact
        if self.isVisible() and not self._center_resizing:
            self._window_width, self._window_height = self.width(), self.height()
            self._save_timer.start()

    def eventFilter(self, widget, event):
        event_type = event.type()
        if widget is getattr(self, "_catalog_view", None):
            if event_type == QEvent.KeyPress and event.key() == Qt.Key_Space and event.modifiers() == Qt.NoModifier:
                if not event.isAutoRepeat() and self._current_choose.isEnabled():
                    self._catalog_action()
                return True
            return super().eventFilter(widget, event)
        if event_type == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self._drag_origin = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            return True
        if event_type == QEvent.MouseMove and self._drag_origin is not None:
            self.move(event.globalPosition().toPoint() - self._drag_origin)
            return True
        if event_type == QEvent.MouseButtonRelease and self._drag_origin is not None:
            self._drag_origin = None
            return True
        return super().eventFilter(widget, event)

    def show_centered(self):
        dialog = QApplication.activeModalWidget()
        if dialog is not None and dialog.parentWidget() is self:
            self._force_foreground(dialog)
            return

        if not self.isVisible():
            screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
            self._center_on(screen.availableGeometry())
            self.show()
        else:
            self.recover_position()
        self._force_foreground()
        fields = (self._task, self._history_query, self._youmind_query)
        fields[self._tabs.currentIndex()].setFocus(Qt.OtherFocusReason)

    def _center_on(self, area):
        width = max(1, min(self._window_width, int(area.width() * 0.9)))
        height = max(1, min(self._window_height, int(area.height() * 0.9)))
        self._center_resizing = True
        try:
            self.resize(width, height)
            self.move(area.center() - self.rect().center())
            self._splitter.setSizes([int(self.width() * 0.55), int(self.width() * 0.45)])
        finally:
            self._center_resizing = False

    def recover_position(self):
        if not sufficiently_visible(self.frameGeometry(), [screen.availableGeometry() for screen in QApplication.screens()]):
            self._center_on(QApplication.primaryScreen().availableGeometry())

    def _close_from_escape(self):
        if not self._ime.active():
            self.hide()

    def hideEvent(self, event):
        self._ime.reset()
        self._save_workbench()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._save_workbench()
        super().closeEvent(event)

    def stop_background(self):
        self._youmind_jobs.close()
        self._recommend_jobs.close()
        if self._trash:
            self._trash_probe.close()
            self._trash_jobs.close()
        self._save_workbench()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            event.accept()
            return
        super().keyPressEvent(event)

    def _force_foreground(self, window=None):
        window = self if window is None else window
        window.raise_()
        window.activateWindow()

    def _modal_dialog(self, title):
        # 工作台也置顶，子弹窗需要同一置顶标志才能保持在工作台前面。
        dialog = EditorDialog(self, Qt.Dialog | Qt.WindowStaysOnTopHint)
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setWindowTitle(title)
        return dialog

    def _modal_scope(self, dialog=None):
        return self._coordinator.modal(dialog) if self._coordinator else nullcontext()

    def _change_tab(self, index):
        self._pages.setCurrentIndex(index)
        if index == 1 and self._history_dirty:
            self._render_history()
        elif index == 2:
            self._update_youmind_status()

    def show_notice(self, text):
        _show_text(self._notice, text)

    def set_launch_pending(self, pending):
        self._cancel_launch.setVisible(pending)
        for agent_id, button in self._dispatch_buttons.items():
            if agent_id:
                button.setEnabled(not pending)

    # ── 目录 ──

    def reload(self, *, announce=True):
        snapshot = self._catalog.load(self._store)
        if self._store:
            try:
                self._store.register_inventory(snapshot, retained_ids=self._trash.blocked_ids if self._trash else ())
            except (OSError, ValueError, RuntimeError) as exc:
                snapshot.warnings.append(f"技能入库基线保存失败：{exc}")
        return self.install_snapshot(snapshot, self._store, announce=announce)

    def _request_reload(self):
        if self._deferred:
            self.reload_requested.emit()
        else:
            self.reload()

    def install_snapshot(self, snapshot, store, *, announce=True):
        self._store = store
        old_source = self._snapshot.youmind_source if self._snapshot else None
        self._snapshot = snapshot
        if old_source != snapshot.youmind_source:
            self._cancel_youmind_search()
            self._youmind_draft = None
            self._youmind_preview.hide()
            self._youmind_copy.hide()
        self._snapshot.skills = [self._apply_trash_status(apply_skill_state(skill, store)) for skill in snapshot.skills]
        self._skills = {skill["id"]: skill for skill in self._snapshot.skills}
        if not self._restored_state:
            self._load_workbench()
            self._pages.widget(0).setEnabled(True)
        self._refresh_stats()
        self._refresh_taxonomy()
        self._render_catalog()
        self._render_selected()
        self._update_preview(queue_save=False)
        self._update_youmind_status()
        self._refresh_intake()
        self._refresh_presets()
        self.history_changed()
        if self._youmind_query.text().strip():
            self._search_youmind()
        warnings = [*self._snapshot.warnings, *(f"目录不存在：{p}" for p in snapshot.stats["missing_roots"]),
                    self._store.warning]
        self.show_notice("\n".join(item for item in warnings if item) or ("目录已刷新。" if announce else ""))
        return self._snapshot

    def _refresh_stats(self):
        stats = self._snapshot.stats
        available = sum(bool(skill.get("available")) for skill in self._snapshot.skills) if self._trash else stats["available"]
        self._stats.setText(f"可用 {available} / 共 {stats['total']}")
        tooltip = [f"扫描 {stats['scanned_roots']} 个来源、{stats['scanned_dirs']} 个目录，耗时 {stats['load_ms']} ms"]
        tooltip.extend(f"目录不存在：{root}" for root in stats["missing_roots"])
        tooltip.extend(self._snapshot.warnings)
        if self._store.warning:
            tooltip.append(self._store.warning)
        self._stats.setToolTip("\n".join(tooltip))

    def _skill_row(self, skill, *, child=False):
        key = skill["id"]
        title = skill.get("title") or key
        category = CATEGORY_LABELS.get(skill.get("category"), skill.get("category") or "")
        status = STATUS_LABELS.get(skill.get("status"), "") if skill.get("available") else "未找到入口"
        description = " ".join((skill.get("whenToUse") or skill.get("description") or "").split())
        subtitle = " · ".join(filter(None, (skill.get("variant"), description)))
        badge = " · ".join(filter(None, (skill.get("originLabel"), category)))
        rating = skill.get("averageRating")
        marked = "★ 已收藏" if skill.get("favorite") else ""
        score = f"★ {rating:.1f} ({skill['reviewCount']})" if rating is not None else ""
        return Row(key, title, subtitle, badge, " · ".join(filter(None, (marked, score))),
                   "\n".join(filter(None, (title, key, badge, skill.get("subtopic"), status, subtitle))),
                   unavailable=not _can_select(skill), chosen=key in self._selected,
                   primary=bool(self._selected and key == self._selected[0]), child=child)

    @staticmethod
    def _family_row(key, family, members, expanded):
        indicator, action = ("▾", "收起") if expanded else ("▸", "展开")
        return Row(key, f"{indicator} {_family_title(family)}", f"{len(members)} 个技能 · {action}", family=True)

    def _refresh_taxonomy(self):
        taxonomy = self._snapshot.taxonomy or {}
        origin = self._origin.currentData()
        with QSignalBlocker(self._origin):
            self._origin.clear()
            self._origin.addItem("全部来源", "")
            for key, row in taxonomy.get("origins", {}).items():
                self._origin.addItem(row["label"], key)
            self._origin.setCurrentIndex(max(0, self._origin.findData(origin)))
        self._scenes = {s["id"]: s for s in taxonomy.get("scenes", ())}
        if self._scene_id not in self._scenes:
            self._scene_id = ""
        _clear_layout(self._scene_bar)
        self._scene_buttons = {}
        self._scene_scroll.setVisible(bool(self._scenes))
        if self._scenes:
            self._scene_bar.addWidget(_label("我想干什么", "heading"))
            for key, title in [("", "全部"), *((k, s["title"]) for k, s in self._scenes.items())]:
                button = _button(title, partial(self._set_scene, key))
                button.setCheckable(True)
                button.setChecked(key == self._scene_id)
                self._scene_buttons[key] = button
                self._scene_bar.addWidget(button)
            self._scene_bar.addStretch(1)

    def _set_scene(self, key):
        self._scene_id = key
        for item, button in self._scene_buttons.items():
            button.setChecked(item == key)
        self._render_catalog()

    def _family_state(self):
        return self._query_expanded if self._family_query else self._expanded_families

    def _is_family_open(self, family):
        return self._family_state().get(family, bool(self._family_query) or self._show_children.isChecked())

    def _render_catalog(self):
        if self._snapshot is None:
            return
        self._filter_timer.stop()
        query = self._search.text().strip()
        favorites_only = self._favorites.isChecked()
        skills = filter_and_score_skills(
            self._snapshot.skills, query, category=self._category.currentData(),
            status_filter=self._status.currentData(), available_only=self._available.isChecked(),
            favorites_only=favorites_only, show_children=True,
        )
        if query != self._family_query:
            self._query_expanded.clear()
            self._family_query = query
        origin = self._origin.currentData()
        if origin:
            skills = [skill for skill in skills if skill.get("originId") == origin]
        scene = self._scenes.get(self._scene_id)
        if scene:
            members = set(scene["memberIds"])
            skills = [skill for skill in skills if skill["id"] in members]
        if not query:
            skills.sort(key=lambda s: (not s.get("favorite"), -self._frequency.get(s["id"], 0)))

        by_id = {skill["id"]: skill for skill in skills}
        priority = scene["coreIds"] if scene else ()
        rows = [self._skill_row(by_id[key]) for key in priority if key in by_id]
        core_ids = set(priority)
        children = defaultdict(list)
        singles = []
        families = {row["id"]: row for row in self._snapshot.families}
        for skill in skills:
            if skill["id"] in core_ids:
                continue
            family = families.get(skill.get("familyId"))
            if family and (family.get("shared") or not skill.get("familyRoot")):
                children[family["id"]].append(skill)
            else:
                singles.append(skill)
        self._family_groups.clear()
        if query:
            # Preserve search relevance between drawers and standalone entries.
            order = [("family", s["familyId"]) if s.get("familyId") in children and
                     (families[s["familyId"]].get("shared") or not s.get("familyRoot")) else s["id"]
                     for s in skills if s["id"] not in core_ids]
        else:
            order = [("family", key) for key in families if key in children] + [s["id"] for s in singles]
        for key in dict.fromkeys(order):
            if isinstance(key, str):
                rows.append(self._skill_row(by_id[key]))
                continue
            family_id = key[1]
            members = children[family_id]
            family = families[family_id]
            self._family_groups[key] = (family, members)
            expanded = self._is_family_open(family_id)
            rows.append(self._family_row(key, family, members, expanded))
            if expanded:
                rows.extend(self._skill_row(member, child=True) for member in members)
        self._catalog_view.set_rows(rows)
        _show_text(self._catalog_empty, "" if rows else "没有匹配的技能。")
        self._update_catalog_actions()

    def _toggle_family(self, family, expanded):
        key = ("family", family)
        group = self._family_groups.get(key)
        if not group or self._is_family_open(family) == expanded:
            return
        anchor = self._catalog_view.anchor()
        self._family_state()[family] = expanded
        root, members = group
        self._catalog_model.change_family(self._family_row(key, root, members, expanded),
                                          [self._skill_row(skill, child=True) for skill in members], expanded)
        self._catalog_view.restore(anchor, fallback=key)
        self._update_catalog_actions()

    def _current_family(self):
        return self._family_groups.get(self._catalog_view.current_key())

    def _catalog_action(self):
        group = self._current_family()
        if group:
            family = group[0]["id"]
            self._toggle_family(family, not self._is_family_open(family))
        else:
            self._on_current_skill(self._select_skill)

    def _on_current_skill(self, action):
        key = self._catalog_view.current_key()
        if key in self._skills:
            action(key)

    def _update_catalog_actions(self, *_args):
        key = self._catalog_view.current_key()
        skill = self._skills.get(key)
        group = self._current_family()
        if group:
            expanded = self._is_family_open(group[0]["id"])
            select_label = "收起子技能" if expanded else "展开子技能"
        else:
            select_label = "取消选择" if key in self._selected else "选择"
        self._current_choose.setText(select_label)
        self._current_choose.setEnabled(bool(group or _can_select(skill)))
        self._current_favorite.setText("取消收藏" if skill and skill.get("favorite") else "收藏")
        self._current_favorite.setEnabled(bool(skill))
        self._current_details.setEnabled(bool(skill))
        self._current_folder.setEnabled(bool(skill and skill.get("available") and skill.get("path")))

    def _open_skill_folder(self, skill_id):
        path = self._skills[skill_id].get("path")
        try:
            if not path or not Path(path).is_file():
                raise ValueError("技能入口已失效，请刷新目录。")
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent))):
                raise ValueError("系统未接受打开文件夹的请求。")
        except (OSError, ValueError, RuntimeError) as exc:
            self.show_notice(str(exc))

    def _reset_expanded_families(self):
        self._expanded_families.clear()
        self._query_expanded = {key[1]: self._show_children.isChecked() for key in self._family_groups}
        self._render_catalog()

    def _clear_filters(self, *, category=""):
        widgets = (self._search, self._category, self._origin, self._status, self._available, self._favorites, self._show_children)
        blockers = [QSignalBlocker(widget) for widget in widgets]
        self._search.clear()
        self._category.setCurrentIndex(self._category.findData(category))
        self._origin.setCurrentIndex(0)
        self._scene_id = ""
        for key, button in self._scene_buttons.items():
            button.setChecked(not key)
        self._status.setCurrentIndex(0)
        self._available.setChecked(True)
        self._favorites.setChecked(False)
        self._show_children.setChecked(False)
        for blocker in blockers:
            blocker.unblock()
        self._expanded_families.clear()
        self._render_catalog()

    def _task_changed(self):
        self._preview_timer.start()
        if self._recommend_in_flight:
            self._recommend_jobs.cancel()
            self._recommend_in_flight = False
        if self._recommended_task is not None:
            self._toggle_recommendations(self._recommend_toggle.isChecked())

    def _recommend(self):
        if self._snapshot is None:
            self.show_notice("技能目录正在加载。")
            return
        brief = self._task.toPlainText().strip()
        if not brief:
            _show_text(self._draft_status, "请先写下要完成的任务。")
            return
        self._recommended_task = brief
        category = recommendation_category(brief)
        if category:
            self._recommend_jobs.cancel()
            self._recommend_in_flight = False
            self._clear_filters(category=category)
            self._show_recommendations([], message=f"已浏览「{CATEGORY_LABELS[category]}」分类。")
            return
        self._recommend_in_flight = True
        self._show_recommendations([], message="正在按任务匹配技能…")
        skills = tuple(self._snapshot.skills)

        def complete(results, error):
            self._recommend_in_flight = False
            if self._task.toPlainText().strip() == brief:
                self._show_recommendations(results or [], message=f"推荐失败：{error}" if error else "")

        self._recommend_jobs.submit(lambda _: recommend_skills(skills, brief), complete)

    def _show_recommendations(self, results, *, message=""):
        _clear_layout(self._recommend_items)
        for skill in results:
            choose = partial(self._select_skill, skill["id"], select_only=True)
            chip = _button(f"{skill['title']}\n{skill['reason']}", choose)
            chip.setToolTip(skill["reason"])
            self._recommend_items.addWidget(chip)
        if not results:
            self._recommend_items.addWidget(_label(message or "暂无高置信推荐，可补充想要的产物类型。", "secondary"))
        self._recommend_toggle.show()
        self._recommend_toggle.setChecked(True)
        self._toggle_recommendations(True)

    def _toggle_recommendations(self, expanded):
        stale = self._task.toPlainText().strip() != self._recommended_task
        buttons = [self._recommend_items.itemAt(i).widget() for i in range(self._recommend_items.count())]
        buttons = [button for button in buttons if isinstance(button, QPushButton)]
        for button in buttons:
            button.setEnabled(not stale)
        title = "旧推荐已过期" if stale else "正在挑选" if self._recommend_in_flight else f"建议试试 · {len(buttons)} 项"
        self._recommend_toggle.setText(f"{'−' if expanded else '+'} {title}")
        self._recommend_scroll.setVisible(expanded)

    def _refresh_intake(self):
        count = len(self._store.intake_pending)
        self._intake_button.setEnabled(self._catalog.overlay is not None)
        self._intake_button.setText(f"新技能入库 +{count}" if count else "新技能入库")

    def _open_intake(self):
        if not (self._snapshot and self._store and self._catalog.overlay):
            return
        dialog = IntakeDialog(self, self._snapshot, self._store, self._catalog.overlay, self._icons)
        with self._modal_scope(dialog):
            dialog.exec()
        self._refresh_intake()
        if dialog.changed:
            self._request_reload()
        dialog.deleteLater()

    def _toggle_favorite(self, skill_id):
        self._save_choice(skill_id, favorite=not self._skills[skill_id].get("favorite"))

    def _save_choice(self, skill_id, **choice):
        try:
            self._store.set_choice(skill_id, **choice)
        except (OSError, ValueError) as exc:
            self.show_notice(f"无法保存技能状态：{exc}")
            return
        self._apply_state(skill_id)

    def _apply_state(self, skill_id=None):
        for index, old in enumerate(self._snapshot.skills):
            if skill_id is None or old["id"] == skill_id:
                current = self._apply_trash_status(apply_skill_state(old, self._store))
                self._snapshot.skills[index] = current
                self._skills[old["id"]] = current
        self._refresh_stats()
        self._render_catalog()
        self._render_selected()
        self._update_preview()
        self._refresh_presets()
        self.history_changed()

    def _show_details(self, skill_id):
        skill = self._skills[skill_id]
        dialog = self._modal_dialog(skill.get("title") or skill_id)
        dialog.resize(min(self.width() - 24, 560), min(self.height() - 24, 480))
        layout = _column(dialog, (12, 12, 12, 12))
        layout.addWidget(_label(skill.get("title") or skill_id, "title", wrap=True))
        layout.addWidget(_label(skill_id, "skillId"))
        details = QPlainTextEdit()
        details.setReadOnly(True)
        fields = (
            ("简介", skill.get("description")),
            ("适用场景", skill.get("whenToUse")),
            ("副作用", skill.get("sideEffects")),
            ("来源", skill.get("originLabel")),
            ("完整出处", skill.get("sourceDetail")),
            ("家族子主题", skill.get("subtopic")),
            ("版本区别", skill.get("variant")),
            ("来源目录", skill.get("source_root")),
            ("SKILL.md", skill.get("path") or "未找到本机技能"),
            ("原版标题", skill.get("originalTitle")),
            ("原版简介", skill.get("originalDescription")),
            ("原版适用场景", skill.get("originalWhenToUse")),
        )
        details.setPlainText("\n\n".join(f"{title}\n{value}" for title, value in fields if value))
        layout.addWidget(details, 1)
        row = QHBoxLayout()
        row.addWidget(_label("工作台状态"))
        status = _combo([(label, key) for key, label in STATUS_LABELS.items()])
        status.setCurrentIndex(status.findData(skill["status"]))
        row.addWidget(status, 1)
        row.addWidget(_button("关闭", dialog.reject))
        row.addWidget(_button("保存状态", dialog.accept, "action"))
        layout.addLayout(row)
        probe = self._trash and not self._trash_busy and self._trash.candidate(skill)
        if probe:
            def inspected(ticket, error):
                if ticket is not None and not error and dialog.isVisible():
                    button = _button("移入桌宠回收站", partial(self._confirm_trash, ticket, dialog))
                    layout.insertWidget(layout.count() - 1, button, 0, Qt.AlignLeft)

            self._trash_probe.submit(lambda _: self._inspect_trash_skill(skill), inspected)
        with self._modal_scope(dialog):
            accepted = dialog.exec() == QDialog.Accepted
        if probe:
            self._trash_probe.cancel()
        if accepted and status.currentData() != skill["status"]:
            self._save_choice(skill_id, status=status.currentData())
        dialog.deleteLater()

    def _inspect_trash_skill(self, skill):
        try:
            return self._trash.inspect(skill)
        except (OSError, ValueError, RuntimeError):
            # An ineligible directory has no move action in the details pane.
            return None

    def _apply_trash_status(self, skill):
        if self._trash is None:
            return skill
        scanned = skill.get("_scanned_available", skill.get("available", False))
        in_trash = skill["id"] in self._trash.blocked_ids
        return {**skill, "_scanned_available": scanned, "available": scanned and not in_trash, "in_trash": in_trash}

    def refresh_trash_status(self):
        if self._trash:
            self._trash_button.setEnabled(self._trash.ready and not self._trash_busy)
            if self._snapshot:
                self._apply_state()

    def _confirm_trash(self, ticket, details):
        if self._trash_busy:
            return
        shared = (".dsh\\skills 与主库共用目录，移出后 DSH 也会失去此入口。" if ticket.dsh_shared
                  else "当前未发现 .dsh\\skills 指向这个主技能库。")
        confirm = f"{self._trash.library / ticket.folder}\n{ticket.file_count} 个文件 · {ticket.git}\n\n{shared}"
        if self._confirm("确认移入桌宠回收站", confirm, "确认移入回收站"):
            details.reject()
            self._perform_trash(partial(self._trash.move, ticket), f"{ticket.title} 已移入桌宠回收站。")

    def _open_trash(self):
        if not self._trash.ready or self._trash_busy:
            return
        dialog = self._modal_dialog("桌宠技能回收站")
        dialog.resize(min(self.width() - 24, 600), min(self.height() - 24, 425))
        layout = _column(dialog, (12, 12, 12, 12))
        view = FixedRowView("回收站内的技能")
        layout.addWidget(view, 1)
        message = _label("正在核对回收记录…", "secondary", wrap=True)
        layout.addWidget(message)
        opened = True

        def show_records(records, text=""):
            if opened:
                view.set_rows([Row(key, row["title"], f"{row['folder']} · {row['time'][:16]} · {row['fileCount']} 个文件")
                               for key, row in reversed(tuple(records.items()))])
                if view.model().rowCount() and not view.currentIndex().isValid():
                    view.setCurrentIndex(view.model().index(0, 0))
                restore_button.setEnabled(view.currentIndex().isValid() and self._trash.ready and not self._trash_busy)
                message.setText(text or ("选择要恢复的技能。" if records else "回收站为空。"))

        def restore():
            token = view.current_key()
            if token and not self._trash_busy:
                restore_button.setEnabled(False)
                message.setText("正在核验并尝试原位恢复…")
                self._perform_trash(partial(self._trash.restore, token), "技能已原位恢复。", show_records)

        actions = QHBoxLayout()
        restore_button = _button("原位恢复", restore, "action")
        restore_button.setEnabled(False)
        view.selectionModel().currentChanged.connect(
            lambda *_: restore_button.setEnabled(view.currentIndex().isValid() and self._trash.ready and not self._trash_busy))
        actions.addStretch(1)
        actions.addWidget(_button("关闭", dialog.reject))
        actions.addWidget(restore_button)
        layout.addLayout(actions)

        def checked(records, error):
            if error:
                self.refresh_trash_status()
            show_records(records or {}, f"无法核对回收站：{error}" if error else "")

        self._trash_probe.submit(lambda _: self._trash.recover(), checked)
        with self._modal_scope(dialog):
            dialog.exec()
        opened = False
        self._trash_probe.cancel()
        dialog.deleteLater()

    def _perform_trash(self, action, success, update_dialog=None):
        self._trash_busy = True
        self.refresh_trash_status()

        def run(cancelled):
            if cancelled.is_set():
                return {}, ""
            message = success
            try:
                action()
            except (OSError, ValueError, RuntimeError) as exc:
                message = f"回收站操作未确认完成。{exc}"
            try:
                return self._trash.recover(), message
            except (OSError, ValueError, RuntimeError) as exc:
                return {}, f"{message}\n回收记录待核对：{exc}"

        def complete(result, error):
            records, message = result if not error else ({}, f"回收站操作失败：{error}")
            self._trash_busy = False
            self.refresh_trash_status()
            self._request_reload()
            self.show_notice(message)
            if update_dialog:
                update_dialog(records, message)

        self._trash_jobs.submit(run, complete)

    # ── 当前选择与草稿 ──

    def _select_skill(self, skill_id, *, select_only=False):
        if not _can_select(self._skills.get(skill_id)):
            _show_text(self._draft_status, "此技能当前不可选，请刷新目录或调整状态。")
            return
        if skill_id in self._selected:
            if not select_only:
                self._remove_skill(skill_id)
            return
        if self._combine.isChecked():
            self._selected.append(skill_id)
        else:
            self._selected[:] = [skill_id]
            self._roles.clear()
        self._selection_changed()

    def _remove_skill(self, skill_id):
        self._selected.remove(skill_id)
        self._roles.pop(skill_id, None)
        self._selection_changed()

    def _change_mode(self, combination):
        next_mode = "combination" if combination else "single"
        if self._active_mode == next_mode:
            return
        self._update_preview()
        self._active_mode = next_mode
        draft = self._drafts[next_mode]
        self._set_form_controls(draft.form, draft.format_override)
        self._selection_changed()

    def _set_primary(self, skill_id):
        self._selected.remove(skill_id)
        self._selected.insert(0, skill_id)
        self._selection_changed()

    def _move_helper(self, skill_id, step):
        index = self._selected.index(skill_id)
        target = index + step
        if 0 < index < len(self._selected) and 0 < target < len(self._selected):
            self._selected[index], self._selected[target] = self._selected[target], self._selected[index]
            self._selection_changed()

    def _clear_selected(self):
        self._selected.clear()
        self._roles.clear()
        self._selection_changed()

    def _selection_changed(self):
        chosen = set(self._selected)
        primary = self._selected[0] if self._selected else ""
        for row in self._catalog_model.rows:
            if row.chosen != (row.key in chosen) or row.primary != (row.key == primary):
                self._catalog_model.change(replace(row, chosen=row.key in chosen, primary=row.key == primary))
        self._update_catalog_actions()
        self._update_preset_actions()
        self._render_selected()
        self._update_preview()

    def _render_selected(self):
        _clear_layout(self._selected_cards)
        if not self._selected:
            height = 55
        else:
            height = 184 if self._combine.isChecked() else 112
        self._selected_scroll.setMaximumHeight(height)
        if not self._selected:
            self._selected_cards.addWidget(_label("从目录选择技能。", "secondary", wrap=True))
            return
        for index, skill_id in enumerate(self._selected):
            skill = self._skills.get(skill_id) or {"id": skill_id, "title": skill_id}
            card, layout = _card()
            summary = QHBoxLayout()
            summary.addWidget(_label("主技能", "primary") if index == 0 else _label(f"辅助技能 {index}", "badge"))
            summary.addWidget(_SingleLine(skill["title"], "heading"), 1)
            if not _can_select(skill):
                summary.addWidget(_label("不可用", "missing"))
            layout.addLayout(summary)
            if self._combine.isChecked():
                self._add_member_controls(layout, skill, index)
            else:
                source, path = skill.get("source_root") or "—", skill.get("path") or "—"
                layout.addWidget(_SingleLine(f"来源目录  {source}", "secondary"))
                layout.addWidget(_SingleLine(f"SKILL.md  {path}", "skillId"))
                layout.addWidget(_label(f"检测到 {len(skill.get('reference_files', ()))} 个可参考文件", "secondary"))
            self._selected_cards.addWidget(card)

    def _add_member_controls(self, layout, skill, index):
        skill_id = skill["id"]
        controls = QHBoxLayout()
        controls.setSpacing(4)
        if index > 0:
            controls.addWidget(_button("设为主技能", partial(self._set_primary, skill_id)))
            for text, step, enabled in (("↑ 上移", -1, index > 1), ("↓ 下移", 1, index < len(self._selected) - 1)):
                button = _button(text, partial(self._move_helper, skill_id, step))
                button.setEnabled(enabled)
                controls.addWidget(button)
        controls.addWidget(_button("移除", partial(self._remove_skill, skill_id)))
        controls.addStretch(1)
        layout.addLayout(controls)
        role = QLineEdit()
        self._ime.watch(role)
        role.setAccessibleName(f"{skill['title']} 的职责")
        role.setPlaceholderText("职责（选填，最多 1000 字）")
        role.setMaxLength(1000)
        role.setText(self._roles.get(skill_id, ""))
        role.textChanged.connect(partial(self._set_role, skill_id))
        layout.addWidget(role)

    def _set_role(self, skill_id, role):
        self._roles[skill_id] = role
        self._preview_timer.start()

    def _configured_mode(self, agent_id):
        icon = self._icons.get(agent_id, {})
        default = "dsh_slash" if agent_id == "dsh" else self._default_draft_mode
        mode = icon.get("draft_mode", default)
        return mode if mode in DRAFT_MODE_LABELS else "portable"

    def _effective_mode(self, agent_id):
        return self._draft_format.currentData() or self._configured_mode(agent_id)

    def _task_text(self):
        return self._task.toPlainText().strip()[:6000]

    @property
    def _draft(self):
        return self._drafts[self._active_mode]

    def _form_basis(self):
        agent = self._preview_target.currentData() or ""
        return draft_basis(self._task.toPlainText(), self._selected, self._roles, self._effective_mode(agent), agent)

    def _set_form_controls(self, basis, format_override):
        basis = basis or draft_basis("", (), {}, self._default_draft_mode, "")
        self._selected = basis["members_order"].copy()
        self._roles = basis["roles"].copy()
        with QSignalBlocker(self._task), QSignalBlocker(self._preview_target), QSignalBlocker(self._draft_format):
            self._task.setPlainText(basis["task"])
            self._preview_target.setCurrentIndex(max(0, self._preview_target.findData(basis["target_id"])))
            self._draft_format.setCurrentIndex(max(0, self._draft_format.findData(format_override)))
        (self._combine if self._active_mode == "combination" else self._single).setChecked(True)
        if self._recommended_task is not None:
            self._toggle_recommendations(self._recommend_toggle.isChecked())

    def _load_workbench(self):
        self._drafts = {mode: Draft.read(self._store.drafts.get(mode, {})) for mode in USAGE_MODES}
        self._active_mode = self._store.active_mode
        self._set_form_controls(self._draft.form, self._draft.format_override)
        size = self._store.workbench_size
        if size:
            self._window_width, self._window_height = size
            if self.isVisible():
                self._center_on(self.screen().availableGeometry())
        self._restored_state = True

    def _save_workbench(self):
        self._save_timer.stop()
        if not self._restored_state:
            return
        workbench = self._workbench_record()
        try:
            self._store.save_workbench(workbench["drafts"], workbench["activeMode"], workbench["workbenchSize"])
        except (OSError, ValueError, RuntimeError) as exc:
            self.show_notice(f"草稿或窗口尺寸暂未写入磁盘，仍保留在工作台：{exc}")

    def _workbench_record(self):
        if self._preview_timer.isActive():
            self._update_preview(queue_save=False)
        return {"drafts": {key: draft.record() for key, draft in self._drafts.items()}, "activeMode": self._active_mode,
                "workbenchSize": [self._window_width, self._window_height]}

    def _draft_error(self, basis, *, check_disk=False):
        if self._snapshot is None:
            return "技能目录正在加载。"
        if not basis["task"].strip():
            return "请填写任务描述。"
        if len(basis["task"].strip()) > 6000:
            return "任务超过 6000 字，请缩短任务描述。"
        ids = basis["members_order"]
        if self._active_mode == "combination" and len(ids) < 2:
            return "组合使用至少需要选择 2 个可用技能。"
        if not ids:
            return "请从目录选择技能。"
        for key in ids:
            skill = self._skills.get(key)
            if self._trash and key in self._trash.blocked_ids:
                return f"技能 {key} 位于桌宠回收站，原位恢复后可继续投递。"
            if not _can_select(skill):
                return f"技能 {key} 当前不可用或已隐藏，请刷新、替换或移除该成员。"
            if check_disk:
                try:
                    entry = Path(skill["path"]).resolve(strict=True)
                    root = Path(skill["source_root"]).resolve(strict=True)
                    if entry.name.casefold() == "skill.md" and entry.is_relative_to(root) and entry.is_file():
                        continue
                except (OSError, RuntimeError, TypeError, KeyError, ValueError):
                    pass
                return f"技能 {key} 的 SKILL.md 已失效，请刷新目录。草稿仍在工作台。"
        return ""

    def _build_draft(self, basis):
        if self._draft_error(basis):
            return "", []
        return build_dispatch_prompt(
            basis["effective_mode"], [self._skills[key] for key in basis["members_order"]], basis["primary_id"],
            basis["roles"], basis["task"].strip(),
        )

    def _update_preview(self, *, queue_save=True):
        self._preview_timer.stop()
        basis = self._form_basis()
        self._draft.format_override = self._draft_format.currentData() or ""
        paths = {key: self._skills.get(key, {}).get("path") or "" for key in basis["members_order"]}
        self._draft.set_form(basis, paths, self._build_draft)
        self._preview.setPlaceholderText(self._draft_error(basis) or "可在这里编辑和检查草稿。")
        _show_text(self._draft_status, "")
        self._show_draft()
        if queue_save and self._restored_state:
            self._save_timer.start()

    def _show_draft(self):
        draft = self._draft
        if self._preview.toPlainText() != draft.text:
            with QSignalBlocker(self._preview):
                self._preview.setPlainText(draft.text)
        self._conflict_actions.setVisible(draft.conflicted)
        restore = draft.replacement and draft.replacement["text"] is not None
        self._adopt.setText("恢复历史原稿" if restore else "采用新生成稿")
        error = self._draft_error(draft.form)
        self._adopt.setEnabled(bool(restore) or not error)
        self._keep.setEnabled(self._compatible_manual())
        conflict = "当前仍显示手改稿。请对比后选择要使用的版本。" if draft.conflicted else ""
        if draft.conflicted and draft.member_paths != draft.form_paths:
            conflict = "技能入口路径已变化。当前仍显示手改稿，请对比后确认新稿。"
        if restore:
            conflict = "历史原稿等待确认。当前手改稿已保留。"
        _show_text(self._draft_warning, "\n".join(filter(None, (conflict, error if draft.text else "", *draft.warnings))))

    def _edit_preview(self):
        text = self._preview.toPlainText()
        self._draft.edit(text)
        self._update_preview()

    def _compatible_manual(self):
        draft = self._draft
        old, new = draft.basis, draft.form
        if (draft.manual_text is None or not old or not new or old["effective_mode"] != new["effective_mode"]
                or old["members_order"] != new["members_order"] or draft.member_paths != draft.form_paths
                or self._draft_error(new)):
            return False
        return self._valid_envelope(self._preview.toPlainText(), new)

    def _valid_envelope(self, text, basis):
        if basis["effective_mode"] == "portable":
            first = text.lstrip().split("\n", 1)[0]
            return not first.startswith("/")
        skills = [self._skills[key] for key in basis["members_order"]]
        return dsh_envelope_matches(text, skills, basis["primary_id"])

    def _compare_drafts(self):
        draft = self._draft
        restore = draft.replacement and draft.replacement["text"] is not None
        candidate = draft.replacement["text"] if restore else self._build_draft(draft.form)[0]
        dialog = self._modal_dialog("对比草稿版本")
        dialog.resize(min(self.width() - 20, 860), min(self.height() - 20, 560))
        layout = _column(dialog, (10, 10, 10, 10))
        comparison = QSplitter()
        for title, basis, text in (("当前手改稿", draft.basis, self._preview.toPlainText()),
                                   ("历史原稿" if restore else "新生成稿", draft.form, candidate)):
            pane = QWidget()
            column = _column(pane)
            column.addWidget(_label(title, "heading"))
            target = self._icons.get(basis["target_id"], {}).get("name", "默认草稿")
            context = f"{DRAFT_MODE_LABELS[basis['effective_mode']]} · {target} · {', '.join(basis['members_order'])}"
            column.addWidget(_SingleLine(context, "secondary"))
            editor = QPlainTextEdit()
            editor.setAccessibleName(title)
            editor.setReadOnly(True)
            editor.setPlainText(text or "当前表单缺少生成草稿所需的信息。")
            column.addWidget(editor, 1)
            comparison.addWidget(pane)
        layout.addWidget(comparison, 1)
        layout.addWidget(_button("关闭", dialog.reject), 0, Qt.AlignRight)
        with self._modal_scope(dialog):
            dialog.exec()
        dialog.deleteLater()

    def _adopt_draft(self):
        self._draft.regenerate(self._build_draft, restore=True)
        self._show_draft()
        self._save_timer.start()

    def _keep_draft(self):
        if self._compatible_manual():
            self._draft.keep_manual()
            self._show_draft()
            self._save_timer.start()

    def _dispatch(self, agent_id):
        if agent_id and agent_id not in self._icons:
            return
        previous, current = self._draft.form, self._form_basis()
        input_error = self._draft_error(current)
        if input_error:
            _show_text(self._draft_status, input_error)
            return
        requested_mode = self._configured_mode(agent_id) if agent_id else current["effective_mode"]
        retarget_manual = (agent_id and current["target_id"] != agent_id and self._draft.manual_text is not None)
        if agent_id and (requested_mode != current["effective_mode"] or retarget_manual):
            with QSignalBlocker(self._preview_target), QSignalBlocker(self._draft_format):
                self._preview_target.setCurrentIndex(self._preview_target.findData(agent_id))
                if requested_mode != current["effective_mode"]:
                    self._draft_format.setCurrentIndex(0)
            self._update_preview()
            _show_text(self._draft_status, "已切换预览目标。请确认可见草稿后再次点击。")
            return
        if current != previous:
            self._update_preview()
            _show_text(self._draft_status, "表单已更新。请确认可见草稿后再次点击。")
            return
        if self._draft.conflicted or self._draft.basis != current:
            _show_text(self._draft_status, "请先处理草稿版本冲突。")
            return
        error = self._draft_error(current, check_disk=True)
        text = self._preview.toPlainText()
        if not error and not text.strip():
            error = "当前预览没有可复制的草稿。"
        if not error and not self._valid_envelope(text, current):
            error = "DSH 首行斜杠指令与当前成员顺序不符。" if requested_mode == "dsh_slash" else "当前路径草稿含有 DSH 首行斜杠指令。"
        if error:
            _show_text(self._draft_status, error)
            return
        selected = [self._skills[key] for key in current["members_order"]]
        self._emit_draft(agent_id, selected, current["roles"], current["task"].strip(), text, self._draft.warnings,
                         context=current)

    def _emit_draft(self, agent_id, selected, roles, brief, draft, warnings, *, context=None):
        primary = selected[0]
        payload = {"skill_id": primary["id"], "skill_title": primary["title"], "brief": brief, "warnings": warnings,
                   "draft_context": context,
                   "draft_paths": {skill["id"]: skill["path"] for skill in selected} if context else None}
        if len(selected) > 1:
            payload.update(
                kind="combination", primary_id=primary["id"],
                members=[{"skillId": skill["id"], "title": skill["title"],
                          "role": roles.get(skill["id"], "")[:1000], "isPrimary": index == 0}
                         for index, skill in enumerate(selected)],
            )
        self.dispatch_requested.emit(agent_id, draft, payload)

    def _refresh_presets(self, selected=None):
        selected = selected or self._preset_list.currentData()
        with QSignalBlocker(self._preset_list):
            self._preset_list.clear()
            self._preset_list.addItem("选择技能套装", None)
            for preset in self._store.presets:
                missing = [key for key in preset["members"] if not _can_select(self._skills.get(key))]
                title = f"{preset['name']}（缺 {len(missing)} 项）" if missing else preset["name"]
                self._preset_list.addItem(title, preset["id"])
                if missing:
                    index = self._preset_list.count() - 1
                    self._preset_list.setItemData(index, QColor("#ffacac"), Qt.ForegroundRole)
                    self._preset_list.setItemData(index, "不可用成员：" + "、".join(missing), Qt.ToolTipRole)
            self._preset_list.setCurrentIndex(max(0, self._preset_list.findData(selected)))
        self._update_preset_actions()

    def _update_preset_actions(self, *_args):
        self._apply_preset_button.setEnabled(bool(self._preset_list.currentData()))
        self._save_preset_button.setEnabled(self._active_mode == "combination" and len(self._selected) >= 2)

    def _apply_preset(self):
        preset_id = self._preset_list.currentData()
        preset = next((item for item in self._store.presets if item["id"] == preset_id), None)
        if not preset:
            return
        self._change_mode(True)
        self._selected = preset["members"].copy()
        self._roles = preset["roles"].copy()
        with QSignalBlocker(self._draft_format):
            self._draft_format.setCurrentIndex(self._draft_format.findData(preset["preferredMode"]))
        self._selection_changed()

    def _save_preset(self):
        if len(self._selected) < 2:
            return
        dialog = self._modal_dialog("保存技能套装")
        layout = _column(dialog, (12, 12, 12, 12))
        name = QLineEdit()
        name.setAccessibleName("套装名称")
        name.setMaxLength(80)
        dialog.input_method.watch(name)
        layout.addWidget(name)
        save = _button("保存", dialog.accept, "action")
        save.setEnabled(False)
        name.textChanged.connect(lambda text: save.setEnabled(bool(text.strip())))
        layout.addWidget(save)
        with self._modal_scope(dialog):
            accepted = dialog.exec() == QDialog.Accepted
        if accepted:
            try:
                preset = self._store.save_preset(name.text(), self._selected, self._roles, self._draft_format.currentData())
                self._refresh_presets(preset["id"])
            except (OSError, ValueError, RuntimeError) as exc:
                self.show_notice(f"套装保存失败：{exc}")
        dialog.deleteLater()

    # ── 使用历史与评价 ──

    def _queue_history(self, *_args):
        self._history_dirty = True
        self._history_timer.start()

    def history_changed(self):
        self._history_dirty = True
        frequency = defaultdict(int)
        for trial in self._store.trials if self._store else ():
            ids = {trial["skillId"], *(member["skillId"] for member in trial.get("members", ()))}
            for key in ids:
                frequency[key] += 1
        if frequency != self._frequency:
            self._frequency = frequency
            self._render_catalog()
        self._refresh_recents()
        if self._tabs.currentIndex() == 1:
            self._render_history()

    def _refresh_recents(self):
        if not self._store:
            return
        recent = {}
        for trial in self._store.trials:
            ids = [trial["skillId"], *(member["skillId"] for member in trial.get("members", ()))]
            for key in ids:
                if _can_select(self._skills.get(key)):
                    recent[key] = self._skills[key]["title"]
                if len(recent) == 3:
                    break
            if len(recent) == 3:
                break
        signature = tuple(recent.items())
        if signature == self._recent_ids:
            return
        self._recent_ids = signature
        _clear_layout(self._recent_row)
        self._recent.setVisible(bool(recent))
        if recent:
            self._recent_row.addWidget(_label("最近使用", "secondary"))
        for key, title in recent.items():
            button = _button(title, partial(self._select_skill, key, select_only=True))
            button.setAccessibleName(f"选择最近使用的 {title}")
            button.setToolTip(f"{title} · {key}")
            button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            self._recent_row.addWidget(button, 1)

    def _render_history(self):
        self._history_timer.stop()
        if self._store is None:
            return
        self._history_dirty = False
        query = self._history_query.text().strip().casefold()
        reviews = defaultdict(list)
        for review in self._store.reviews:
            reviews[review.get("trialId")].append(review)
        rows = []
        self._history_lookup = {trial["id"]: trial for trial in self._store.trials}
        labels = {"copied": "已复制", "focused": "已切到前台", "launch_accepted": "已请求打开，未核验前台",
                  "denied": "切窗未成功", "timeout": "等待超时", "cancelled": "已取消等待", "unknown": "切窗结果未知"}
        trashed = self._trash.blocked_ids if self._trash else frozenset()
        for trial in self._store.trials:
            target = trial.get("model", "")
            agent = self._icons.get(target, {}).get("name", target or "仅复制")
            title, brief = trial.get("skillTitle") or trial["skillId"], trial.get("brief", "")
            members = trial.get("members", ())
            searchable = [trial["skillId"], title, brief, target, agent]
            for member in members:
                searchable.extend(member.get(key, "") for key in ("skillId", "title", "role"))
            if query and query not in " ".join(searchable).casefold():
                continue
            assessments = reviews[trial["id"]]
            latest = max(assessments, key=lambda review: review["time"], default=None)
            rating = f"★ {latest['rating']} · {len(assessments)} 条" if latest else ""
            outcome = labels[trial.get("deliveryStatus", "unknown")]
            copy = trial.get("copyStatus", "unknown")
            if copy == "failed":
                outcome = "复制失败"
            elif copy == "copied" and trial.get("deliveryStatus") != "copied":
                outcome = "已复制 · " + outcome
            status = f"{agent} · {outcome} · {_local_time(trial['time'])}"
            in_trash = trashed and trashed.intersection(
                [trial["skillId"], *(member["skillId"] for member in members)])
            if in_trash:
                status = f"回收站中 {len(in_trash)} 项 · {status}"
            mode = "组合" if trial.get("kind") == "combination" else "单用"
            rows.append(Row(trial["id"], title, f"{status} · {' '.join(brief.split())}", mode, rating,
                            "\n".join(filter(None, (title, status, brief, (latest or {}).get("note")))),
                            unavailable=bool(in_trash)))
        self._history_view.set_rows(rows)
        _show_text(self._history_empty, "" if rows else "没有匹配的使用记录。" if query else "复制草稿后，使用记录会显示在这里。")
        self._update_history_actions()

    def _update_history_actions(self, *_args):
        trial = self._history_lookup.get(self._history_view.current_key())
        for index, button in enumerate(self._history_buttons):
            button.setEnabled(bool(trial and (index not in (0, 2) or trial.get("prompt"))))

    def _on_current_trial(self, action):
        trial = self._history_lookup.get(self._history_view.current_key())
        if trial:
            action(trial)

    def _copy_history(self, trial):
        self._copy_text(trial.get("prompt", ""), "已复制历史原稿。")

    def _load_trial(self, trial, *, rebuild=False):
        combination = trial.get("kind") == "combination"
        self._change_mode(combination)
        model = trial.get("model", "")
        prompt = trial.get("prompt", "")
        basis = trial.get("draftContext")
        if basis is None:
            members = trial.get("members", []) if combination else []
            primary = trial.get("primaryId") or trial["skillId"]
            selected = list(dict.fromkeys([primary, *(member["skillId"] for member in members)]))
            roles = {member["skillId"]: member.get("role", "")[:1000] for member in members}
            inferred = self._configured_mode(model)
            if prompt.startswith("请按下面给出的技能定义"):
                inferred = "portable"
            elif prompt.startswith(("/", "组合使用技能", "请完整读取技能入口 ")):
                inferred = "dsh_slash"
            basis = draft_basis(trial.get("brief", ""), selected, roles, inferred, model)
        forced = basis["effective_mode"] if basis["effective_mode"] != self._configured_mode(basis["target_id"]) else ""
        self._set_form_controls(basis, forced)
        self._tabs.setCurrentIndex(0)
        self._selection_changed()
        draft = self._draft
        if draft.manual_text is not None or not rebuild:
            draft.replacement = {"basis": draft.form, "text": None if rebuild else prompt,
                                 "paths": None if rebuild else trial.get("draftPaths")}
        if draft.manual_text is None and not rebuild:
            draft.regenerate(self._build_draft, restore=True)
        self._show_draft()
        self._save_timer.start()
        self.show_notice("已载入历史表单。请处理草稿版本冲突。" if draft.conflicted else
                         "已按当前目录重建。" if rebuild else "已恢复历史原稿，可在工作台继续编辑。")

    def _confirm(self, title, description, action):
        dialog = self._modal_dialog(title)
        layout = _column(dialog, (12, 12, 12, 12))
        layout.addWidget(_label(description, wrap=True))
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(_button("取消", dialog.reject))
        buttons.addWidget(_button(action, dialog.accept))
        layout.addLayout(buttons)
        with self._modal_scope(dialog):
            accepted = dialog.exec() == QDialog.Accepted
        dialog.deleteLater()
        return accepted

    def _delete_trial(self, trial):
        if not self._confirm("删除使用记录", "删除这一条使用记录。已有评价将保留。", "删除该记录"):
            return
        try:
            self._store.remove_trial(trial["id"])
        except (OSError, ValueError, RuntimeError) as exc:
            self.show_notice(f"删除记录失败：{exc}")
            return
        self.history_changed()

    def _review_trial(self, trial):
        dialog = self._modal_dialog("评价使用记录")
        dialog.resize(420, 300)
        layout = _column(dialog, (12, 12, 12, 12))
        layout.addWidget(_label(trial.get("skillTitle", trial["skillId"]), "title", wrap=True))
        combination = trial.get("kind") == "combination"
        if combination:
            layout.addWidget(_label("仅评价组合整体，不影响成员独立评分。", "secondary", wrap=True))
        rating = _combo([(f"{'★' * value}  {value} 星", value) for value in range(1, 6)])
        note = QPlainTextEdit()
        dialog.input_method.watch(note)
        note.setPlaceholderText("评价说明（选填，最多 2000 字）")
        reviews = sorted((row for row in self._store.reviews if row.get("trialId") == trial["id"]),
                         key=lambda row: row["time"], reverse=True)
        previous = _combo([*((f"编辑 {_local_time(row['time'])} · {row['rating']} 星", row) for row in reviews),
                           ("新增评价", None)])
        previous.setAccessibleName("要编辑的评价")

        def load_review():
            review = previous.currentData() or {}
            rating.setCurrentIndex(rating.findData(review.get("rating", 5)))
            note.setPlainText(review.get("note") or "")

        previous.currentIndexChanged.connect(load_review)
        load_review()
        layout.addWidget(previous)
        layout.addWidget(rating)
        layout.addWidget(note, 1)
        if not combination:
            status = _combo([("保留当前状态", None), *((label, key) for key, label in STATUS_LABELS.items())])
            favorite = _combo([("保留当前收藏状态", None), ("加入收藏", True), ("取消收藏", False)])
            choices = QHBoxLayout()
            choices.addWidget(status)
            choices.addWidget(favorite)
            layout.addLayout(choices)
        actions = QHBoxLayout()
        actions.addStretch(1)
        actions.addWidget(_button("取消", dialog.reject))
        actions.addWidget(_button("保存评价", dialog.accept, "action"))
        layout.addLayout(actions)
        with self._modal_scope(dialog):
            accepted = dialog.exec() == QDialog.Accepted
        if not accepted:
            dialog.deleteLater()
            return
        try:
            options = {} if combination else {"status": status.currentData(), "favorite": favorite.currentData()}
            self._store.add_review(trial["skillId"], rating.currentData(), note.toPlainText(),
                                   trial_id=trial["id"], review_id=(previous.currentData() or {}).get("id"), **options)
        except (OSError, ValueError, RuntimeError) as exc:
            self.show_notice(f"无法保存评价：{exc}")
            return
        finally:
            dialog.deleteLater()
        self._apply_state(trial["skillId"])
        self.show_notice("评价已保存。")

    def _copy_text(self, text, notice):
        if not text:
            self.show_notice("此记录没有草稿内容。")
            return
        try:
            QApplication.clipboard().setText(text)
            self.show_notice(notice)
        except (OSError, RuntimeError) as exc:
            self.show_notice(f"复制失败：{exc}")

    # ── 状态互通 ──

    def _select_state_file(self, *, save=False, backup=False):
        format_name = "桌宠备份" if backup else "DSH v1 交换文件"
        title = f"{'导出' if save else '导入'} {format_name}"
        dialog = QFileDialog(self, title, "", "JSON (*.json)")
        dialog.setWindowFlag(Qt.WindowStaysOnTopHint)
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setFileMode(QFileDialog.AnyFile if save else QFileDialog.ExistingFile)
        if save:
            dialog.setAcceptMode(QFileDialog.AcceptSave)
            dialog.setDefaultSuffix("json")
            dialog.selectFile("pet-launcher-backup.json" if backup else "dsh-skill-state-v1.json")
        try:
            with self._modal_scope(dialog):
                if dialog.exec() == QDialog.Accepted:
                    return next(iter(dialog.selectedFiles()), "")
                return ""
        finally:
            dialog.deleteLater()

    def _import_json(self):
        if self._store is None:
            self.show_notice("正在加载使用记录。")
            return
        filename = self._select_state_file()
        if not filename:
            return
        try:
            stats = self._store.import_dsh_json(Path(filename).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            self.show_notice(f"导入失败：{exc}")
            return
        self._apply_state()
        self.show_notice(
            f"已合并技能选择（新增 {stats['choices_added']}、更新 {stats['choices_updated']}）、"
            f"使用记录 {stats['trials_added']} 条和评价 {stats['reviews_added']} 条。"
        )

    def _restore_backup(self):
        if self._store is None:
            self.show_notice("正在加载使用记录。")
            return
        filename = self._select_state_file(backup=True)
        if not filename or not self._confirm("恢复桌宠备份", "备份内容会替换当前草稿、套装与本地使用记录。", "恢复备份"):
            return
        try:
            self._store.restore_backup(Path(filename).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RuntimeError) as exc:
            self.show_notice(f"恢复备份失败：{exc}")
            return
        self._load_workbench()
        self._apply_state()
        self._refresh_intake()
        self.show_notice("已恢复桌宠备份。")

    def _export_json(self, *, backup=False):
        if self._store is None:
            self.show_notice("正在加载使用记录。")
            return
        filename = self._select_state_file(save=True, backup=True) if backup else self._select_state_file(save=True)
        if not filename:
            return
        try:
            root = Path(__file__).resolve().parents[1]
            readonly = (root / "config", root / "data", self._store.path, self._catalog.selector_repo,
                        *self._catalog.skill_roots, *self._catalog.youmind_roots)
            path = checked_destination(filename, readonly)
            raw = self._store.export_backup(workbench=self._workbench_record()) if backup else self._store.export_json()
            atomic_write(path, (raw + "\n").encode("utf-8"))
        except (OSError, ValueError, RuntimeError) as exc:
            self.show_notice(f"导出失败：{exc}")
            return
        self.show_notice(f"已导出状态 JSON 到 {path}。")

    # ── 原版提示词库 ──

    def _update_youmind_status(self):
        if self._snapshot is None:
            self._youmind_status.setText("正在探测本地缓存…")
            return
        status = self._snapshot.youmind_status or {"notice": "未找到本地缓存。", "available": False}
        text = status["notice"]
        if status["available"]:
            time = f"更新于 {_local_time(status['updated_at'])}" if status["updated_at"] else "更新时间未知"
            text = f"可检索 · {status['category_count']} 个分类文件 · {time}"
        source = self._snapshot.youmind_source
        if source:
            text += f"\n来源 {source.origin_label} · {source.categories_dir}"
            if status["problem"] and status["problem"] != status["notice"]:
                text += f"\n{status['problem']}"
        if self._youmind_counts:
            categories, records = self._youmind_counts
            text += f"\n本次读取 {categories} 个分类、{records} 条分类记录（含跨分类重复）"
        self._youmind_status.setText(text)

    def _search_from_return(self):
        if not self._ime.active(self._youmind_query):
            self._search_youmind()

    def _cancel_youmind_search(self, *_args):
        self._youmind_jobs.cancel()
        self._youmind_counts = None
        _clear_layout(self._youmind_results)
        self._update_youmind_status()

    def _search_youmind(self):
        source = self._snapshot.youmind_source if self._snapshot else None
        query = self._youmind_query.text().strip()
        _clear_layout(self._youmind_results)
        if not query:
            self._youmind_results.addWidget(_label("请输入想找的主题或用途。", "secondary"))
            return
        self._youmind_results.addWidget(_label("正在检索本地模板…", "secondary"))

        def complete(results, error):
            if error:
                results = {"notice": f"检索失败：{error}", "items": [],
                           "scanned_categories": 0, "scanned_records": 0}
            self._show_youmind_results(results)

        self._youmind_jobs.submit(lambda cancelled: search_youmind_isolated(source, query, cancelled), complete)

    def _show_youmind_results(self, results):
        _clear_layout(self._youmind_results)
        self._youmind_counts = (results["scanned_categories"], results["scanned_records"])
        self._update_youmind_status()
        if results["notice"]:
            self._youmind_results.addWidget(_label(results["notice"], "secondary", wrap=True))
        for item in results["items"]:
            card, layout = _card()
            layout.addWidget(_label(item["title"], "heading", wrap=True))
            layout.addWidget(_label(item["preview"], wrap=True))
            layout.addWidget(_label(str(item["attribution"]), "secondary", wrap=True))
            media = _SingleLine(item["sourceMedia"][0], "secondary")
            media.setAccessibleName("模板来源样图地址")
            media.setTextInteractionFlags(Qt.TextSelectableByMouse)
            layout.addWidget(media)
            copy = partial(self._copy_text, item["content"], "已复制完整原模板。")
            layout.addWidget(_button("复制原模板", copy), 0, Qt.AlignLeft)
            self._youmind_results.addWidget(card)

    def _dispatch_youmind(self, agent_id):
        source = self._snapshot.youmind_source if self._snapshot else None
        if source is None or not source.entry_path.is_file():
            self.show_notice("未找到 YouMind 原版技能入口。")
            return
        skill = {**self._skills.get(YOUMIND_SKILL_ID, {}),
                 "id": YOUMIND_SKILL_ID, "title": ORIGINALS[0]["title"],
                 "path": str(source.entry_path), "userInvocable": False, "reference_files": ()}
        brief = self._task_text() or "请先询问我想做什么图片。"
        task = (
            f"只读使用当前 YouMind 缓存。请先读取 {source.manifest_path}，"
            f"在 {source.categories_dir} 中按清单定位分类文件。"
            "缓存缺失时请说明。最多推荐 3 条原始模板，展示每条样图、来源和不超过 100 字的预览，"
            "保留完整原模板，等我选中后再改写。\n\n" + brief
        )
        target = agent_id or (self._youmind_draft[0] if self._youmind_draft else "")
        mode = self._configured_mode(agent_id) if agent_id else self._youmind_draft[1] if self._youmind_draft else self._effective_mode("")
        if not self._youmind_draft or self._youmind_draft[1:3] != (mode, task) or not self._youmind_preview.isVisible():
            draft, warnings = build_dispatch_prompt(mode, [skill], YOUMIND_SKILL_ID, {}, task)
            self._youmind_draft = (target, mode, task, warnings)
            self._youmind_preview.setPlainText(draft)
            self._youmind_preview.show()
            self._youmind_copy.show()
            self.show_notice("已生成 YouMind 草稿。请查看预览，再点击复制或切换目标。")
            return
        context = draft_basis(task, [YOUMIND_SKILL_ID], {}, mode, self._youmind_draft[0])
        self._emit_draft(agent_id, [skill], {}, brief, self._youmind_preview.toPlainText(), self._youmind_draft[3],
                         context=context)
