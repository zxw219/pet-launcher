"""技能目录、草稿、使用历史与原版提示词库工作台。"""

from collections import defaultdict
from datetime import datetime
from functools import partial
from pathlib import Path

from PySide6.QtCore import QEvent, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QIcon, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog,
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit, QMenu,
    QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSplitter,
    QStackedWidget, QTabBar, QToolButton, QVBoxLayout, QWidget,
)

from core import launcher
from core.originals import ORIGINALS, YOUMIND_SKILL_ID, YOUMIND_SKILL_PATH, search_youmind_local, youmind_cache_status
from core.skill_catalog import DEFAULT_SELECTOR_REPO, apply_skill_state
from core.skill_logic import (
    CATEGORY_LABELS, DRAFT_MODE_LABELS, STATUS_LABELS, build_dispatch_prompt,
    filter_and_score_skills, recommend_skills, reference_list,
)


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
QPushButton#familyToggle, QToolButton#recommendToggle { text-align: left; }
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


def _clear_layout(layout, keep_type=None):
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            if keep_type is None or not isinstance(widget, keep_type):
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


def _family_title(skill):
    title = skill.get("familyTitle")
    if isinstance(title, dict):
        title = title.get("zh") or title.get("en")
    return title or skill.get("familyId", "")


class _SkillCard(QFrame):
    def __init__(self, skill, select, favorite, details):
        super().__init__()
        self.skill = None
        self.setObjectName("card")
        layout = _column(self, (8, 6, 8, 6), spacing=4)
        summary = QHBoxLayout()
        self.title = _SingleLine(name="heading")
        self.category = _label(name="badge")
        self.rating = _label(name="rating")
        summary.addWidget(self.title, 1)
        summary.addWidget(self.category)
        summary.addWidget(self.rating)
        layout.addLayout(summary)

        self.skill_id = _SingleLine(skill["id"], "skillId")
        self.description = _SingleLine(name="secondary")
        layout.addWidget(self.skill_id)
        layout.addWidget(self.description)
        actions = QHBoxLayout()
        actions.setSpacing(5)
        self.select = _button("选择", partial(select, skill["id"]))
        self.select.setCheckable(True)
        self.favorite = _button("☆ 收藏", partial(favorite, skill["id"]), "favorite")
        actions.addWidget(self.select)
        actions.addWidget(self.favorite)
        actions.addWidget(_button("详情", partial(details, skill["id"])))
        actions.addStretch(1)
        self.reason = _label(name="secondary")
        actions.addWidget(self.reason)
        layout.addLayout(actions)
        self.update_card(skill, False)

    def update_card(self, skill, selected):
        available = bool(_can_select(skill))
        if self.skill != skill:
            self.skill = skill
            title = skill.get("title") or skill["id"]
            if skill.get("familyRoot") and title == skill["id"]:
                title = _family_title(skill) or title
            self.title.set_content(title)
            category = skill.get("category", "other")
            self.category.setText(CATEGORY_LABELS.get(category, category))
            self.description.set_content(skill.get("description"))
            self.favorite.setText("★ 已收藏" if skill.get("favorite") else "☆ 收藏")
            self.favorite.setToolTip("取消收藏" if skill.get("favorite") else "收藏技能")
            rating = skill.get("averageRating")
            _show_text(self.rating, f"★ {rating:.1f} ({skill['reviewCount']})" if rating is not None else "")
            reason = "" if available else ("已隐藏" if skill.get("status") == "retired" else "未找到本机技能")
            _show_text(self.reason, reason)
            self.select.setEnabled(available)
            self.select.setToolTip(reason or "选入当前草稿")
        self.select.setChecked(selected)
        self.select.setText("已选" if selected else "选择")
        if self.property("selected") != selected or self.property("unavailable") != (not available):
            self.setProperty("selected", selected)
            self.setProperty("unavailable", not available)
            self.style().unpolish(self)
            self.style().polish(self)


class SkillWindow(QWidget):
    dispatch_requested = Signal(str, str, dict)
    open_original_web_requested = Signal(str)
    reload_requested = Signal()

    def __init__(self, icons, catalog, store, config, parent=None):
        super().__init__(parent, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setWindowTitle("技能选择器 · 跨智能体工作台")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(_STYLE)
        self._icons = {icon["id"]: icon for icon in icons}
        self._catalog = catalog
        self._store = store
        self._default_draft_mode = config.get("default_draft_mode", "portable")
        self._window_width = config.get("window_width", 980)
        self._window_height = config.get("window_height", 720)
        self._selected = []
        self._roles = {}
        self._expanded_families = {}
        self._cards = {}
        self._dispatch_buttons = {}
        self._drag_origin = None
        self._compact_header = None
        self._snapshot = None
        self._skills = {}
        self._filter_timer = self._debounce(self._render_catalog)
        self._preview_timer = self._debounce(self._update_preview)
        self._history_timer = self._debounce(self._render_history)

        layout = _column(self, (12, 10, 12, 12), spacing=8)
        layout.setSizeConstraint(QLayout.SetNoConstraint)
        layout.addWidget(self._build_header())
        self._notice = _label(name="warning", wrap=True)
        self._notice.hide()
        layout.addWidget(self._notice)
        self._pages = QStackedWidget()
        self._pages.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self._pages.addWidget(self._build_catalog_page())
        self._pages.addWidget(self._build_history_page())
        self._pages.addWidget(self._build_originals_page())
        self._tabs.currentChanged.connect(self._change_tab)
        layout.addWidget(self._pages, 1)
        self._escape = QShortcut(QKeySequence(Qt.Key_Escape), self)
        self._escape.activated.connect(self.hide)
        self.reload(announce=False)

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
        right.addWidget(_button("刷新目录", self.reload_requested.emit))
        json_menu = QToolButton()
        json_menu.setText("导入/导出 JSON")
        json_menu.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(json_menu)
        menu.addAction("导入 DSH 状态 JSON", self._import_json)
        menu.addAction("导出状态 JSON", self._export_json)
        json_menu.setMenu(menu)
        right.addWidget(json_menu)
        close = _button("×", self.hide)
        close.setToolTip("关闭 (Esc)")
        close.setAccessibleName("关闭技能选择器")
        right.addWidget(close)
        self._header_layout.addWidget(actions, 0, 2, Qt.AlignRight | Qt.AlignTop)
        return header

    def _build_catalog_page(self):
        self._splitter = QSplitter(Qt.Horizontal)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.setHandleWidth(5)
        self._splitter.addWidget(self._build_directory_column())
        self._splitter.addWidget(self._build_draft_column())
        return self._splitter

    def _build_directory_column(self):
        pane = QWidget()
        layout = _column(pane, (0, 0, 7, 0))
        task_label = _label("这次想做什么？", "heading")
        layout.addWidget(task_label)
        task_row = QHBoxLayout()
        self._task = QPlainTextEdit()
        self._task.setObjectName("taskDescription")
        self._task.setPlaceholderText("描述任务、期望结果和限制条件…")
        self._task.setFixedHeight(72)
        self._task.textChanged.connect(self._preview_timer.start)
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
        self._search.setObjectName("skillSearch")
        self._search.setPlaceholderText("搜索技能（空格分词，多个词同时命中）")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(lambda _text: self._filter_timer.start())
        layout.addWidget(self._search)
        selectors = QHBoxLayout()
        self._category = _combo([("全部分类", ""), *((label, key) for key, label in CATEGORY_LABELS.items())])
        self._status = _combo([("全部状态", ""), *((label, key) for key, label in STATUS_LABELS.items())])
        for combo in (self._category, self._status):
            combo.currentIndexChanged.connect(self._render_catalog)
            selectors.addWidget(combo, 1)
        layout.addLayout(selectors)
        options = QHBoxLayout()
        options.setSpacing(5)
        self._available = QCheckBox("仅可用")
        self._available.setChecked(True)
        self._favorites = QCheckBox("仅收藏")
        self._show_children = QCheckBox("显示子技能")
        for check in (self._available, self._favorites, self._show_children):
            options.addWidget(check)
        self._available.toggled.connect(self._render_catalog)
        self._favorites.toggled.connect(self._render_catalog)
        self._show_children.toggled.connect(self._reset_expanded_families)
        options.addStretch(1)
        options.addWidget(_button("清空筛选", self._clear_filters))
        layout.addLayout(options)

        self._catalog_scroll, self._catalog_cards = _scroll_column()
        layout.addWidget(self._catalog_scroll, 1)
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
        self._preview.setAccessibleName("草稿预览")
        self._preview.setReadOnly(True)
        self._preview.setPlaceholderText("填写任务并选择技能后，可在这里检查完整草稿。")
        layout.addWidget(self._preview, 2)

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
        for agent_id, icon in self._icons.items():
            button = _button(icon["name"], partial(dispatch, agent_id), "action" if include_copy else "")
            if icon.get("_avatar"):
                button.setIcon(QIcon(icon["_avatar"]))
                button.setIconSize(QSize(24, 24))
            buttons.append(button)
            if include_copy:
                self._dispatch_buttons[agent_id] = button
            else:
                button.setToolTip(f"生成 YouMind 草稿 → 复制 → 切到 {icon['name']}")
        if include_copy:
            button = _button("仅复制草稿", partial(dispatch, ""))
            self._dispatch_buttons[""] = button
            buttons.append(button)
        if include_copy:
            self._dispatch_grid = layout
            self._position_dispatch_buttons(3)
        else:
            for index, button in enumerate(buttons):
                layout.addWidget(button, index // 4, index % 4)
        return widget

    def _position_dispatch_buttons(self, columns):
        for index, button in enumerate(self._dispatch_buttons.values()):
            self._dispatch_grid.removeWidget(button)
            self._dispatch_grid.addWidget(button, index // columns, index % columns)

    def _build_history_page(self):
        page = QWidget()
        layout = _column(page)
        self._history_query = QLineEdit()
        self._history_query.setPlaceholderText("搜索任务、技能、成员或目标智能体")
        self._history_query.setClearButtonEnabled(True)
        self._history_query.textChanged.connect(lambda _text: self._history_timer.start())
        layout.addWidget(self._history_query)
        scroll, self._history_cards = _scroll_column()
        layout.addWidget(scroll, 1)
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
                self._youmind_query.setPlaceholderText("按主题或用途搜索本地模板")
                self._youmind_query.returnPressed.connect(self._search_youmind)
                search.addWidget(self._youmind_query, 1)
                search.addWidget(_button("检索本地模板", self._search_youmind))
                layout.addLayout(search)
                results = QWidget()
                self._youmind_results = _column(results)
                layout.addWidget(results)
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
        compact = self.width() < 850
        if compact != self._compact_header:
            self._header_layout.removeWidget(self._tabs)
            if compact:
                self._header_layout.addWidget(self._tabs, 1, 0, 1, 3, Qt.AlignLeft)
            else:
                self._header_layout.addWidget(self._tabs, 0, 1, Qt.AlignHCenter)
            self._position_dispatch_buttons(2 if compact else 3)
            self._compact_header = compact

    def eventFilter(self, widget, event):
        event_type = event.type()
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
            area = screen.availableGeometry()
            width = max(1, min(self._window_width, int(area.width() * 0.9)))
            height = max(1, min(self._window_height, int(area.height() * 0.9)))
            self.resize(width, height)
            self.move(area.x() + (area.width() - width) // 2, area.y() + (area.height() - height) // 2)
            self.show()
            self._splitter.setSizes([int(width * 0.58), int(width * 0.42)])
        self._force_foreground()
        fields = (self._task, self._history_query, self._youmind_query)
        fields[self._tabs.currentIndex()].setFocus(Qt.OtherFocusReason)

    def _force_foreground(self, window=None):
        window = self if window is None else window
        window.raise_()
        window.activateWindow()
        if QApplication.platformName() == "windows":
            launcher.focus_window(int(window.winId()), restore=False)

    def _modal_dialog(self, title):
        # 工作台也置顶，子弹窗需要同一置顶标志才能保持在工作台前面。
        dialog = QDialog(self, Qt.Dialog | Qt.WindowStaysOnTopHint)
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setWindowTitle(title)
        return dialog

    def _change_tab(self, index):
        self._pages.setCurrentIndex(index)
        if index == 1:
            self._render_history()
        elif index == 2:
            self._update_youmind_status()

    def show_notice(self, text):
        _show_text(self._notice, text)

    # ── 目录 ──

    def reload(self, *, announce=True):
        self._snapshot = self._catalog.load(self._store)
        self._skills = {skill["id"]: skill for skill in self._snapshot.skills}
        for skill_id in self._cards.keys() - self._skills.keys():
            self._cards.pop(skill_id).deleteLater()
        self._refresh_stats()
        self._prune_selected()
        self._render_catalog()
        self._render_selected()
        self._update_preview()
        self._update_youmind_status()
        if self._recommend_toggle.isChecked():
            self._recommend()
        if self._youmind_query.text().strip():
            self._search_youmind()
        if self._tabs.currentIndex() == 1:
            self._render_history()
        warnings = [*self._snapshot.warnings, self._store.warning]
        self.show_notice(next((message for message in warnings if message), "目录已刷新。" if announce else ""))
        return self._snapshot

    def _refresh_stats(self):
        stats = self._snapshot.stats
        self._stats.setText(f"可用 {stats['available']} / 共 {stats['total']}")
        tooltip = [f"扫描 {stats['scanned_roots']} 个来源、{stats['scanned_dirs']} 个目录，耗时 {stats['load_ms']} ms"]
        tooltip.extend(f"目录不存在：{root}" for root in stats["missing_roots"])
        tooltip.extend(self._snapshot.warnings)
        if self._store.warning:
            tooltip.append(self._store.warning)
        self._stats.setToolTip("\n".join(tooltip))

    def _render_catalog(self):
        if self._snapshot is None:
            return
        self._filter_timer.stop()
        query = self._search.text().strip()
        favorites_only = self._favorites.isChecked()
        show_children = self._show_children.isChecked()
        skills = filter_and_score_skills(
            self._snapshot.skills, query, category=self._category.currentData(),
            status_filter=self._status.currentData(), available_only=self._available.isChecked(),
            favorites_only=favorites_only, show_children=True,
        )
        group_results = not (query or favorites_only)
        rooted = {skill["familyId"] for skill in self._snapshot.skills if skill.get("familyRoot")}
        visible_roots = {skill["familyId"] for skill in skills if skill.get("familyRoot")}
        children = defaultdict(list)
        if group_results:
            for skill in skills:
                family = skill.get("familyId")
                if family in visible_roots and not skill.get("familyRoot"):
                    children[family].append(skill)

        scroll = self._catalog_scroll
        scroll.setUpdatesEnabled(False)
        _clear_layout(self._catalog_cards, _SkillCard)
        shown_families = set()
        for skill in skills:
            family = skill.get("familyId")
            if group_results and family in rooted and not skill.get("familyRoot"):
                if family in visible_roots or not show_children:
                    continue
            self._add_skill_card(skill)
            if group_results and skill.get("familyRoot") and children.get(family) and family not in shown_families:
                shown_families.add(family)
                self._add_family_header(family, skill, children[family])
        if not self._catalog_cards.count():
            self._catalog_cards.addWidget(_label("没有匹配的技能。", "secondary"))
        scroll.setUpdatesEnabled(True)

    def _add_skill_card(self, skill):
        skill_id = skill["id"]
        if skill_id not in self._cards:
            self._cards[skill_id] = _SkillCard(skill, self._select_skill, self._toggle_favorite, self._show_details)
        card = self._cards[skill_id]
        card.update_card(skill, skill_id in self._selected)
        self._catalog_cards.addWidget(card)
        card.show()

    def _add_family_header(self, family, root, children):
        expanded = self._expanded_families.get(family, self._show_children.isChecked())
        sign, action = ("−", "收起") if expanded else ("+", "展开")
        toggle = _button(f"{sign} {_family_title(root)} · {len(children)} 个子技能 · {action}",
                         partial(self._toggle_family, family, not expanded), "familyToggle")
        self._catalog_cards.addWidget(toggle)
        if expanded:
            for child in children:
                self._add_skill_card(child)

    def _toggle_family(self, family, expanded):
        self._expanded_families[family] = expanded
        self._render_catalog()

    def _reset_expanded_families(self):
        self._expanded_families.clear()
        self._render_catalog()

    def _clear_filters(self):
        widgets = (self._search, self._category, self._status, self._available, self._favorites, self._show_children)
        blockers = [QSignalBlocker(widget) for widget in widgets]
        self._search.clear()
        self._category.setCurrentIndex(0)
        self._status.setCurrentIndex(0)
        self._available.setChecked(True)
        self._favorites.setChecked(False)
        self._show_children.setChecked(False)
        for blocker in blockers:
            blocker.unblock()
        self._reset_expanded_families()
        self._catalog_scroll.verticalScrollBar().setValue(0)

    def _recommend(self):
        brief = self._task.toPlainText().strip()
        if not brief:
            _show_text(self._draft_status, "请先写下要完成的任务。")
            return
        _clear_layout(self._recommend_items)
        results = recommend_skills(self._snapshot.skills, brief)
        for skill in results:
            choose = partial(self._select_skill, skill["id"], select_only=True)
            chip = _button(f"{skill['title']}\n{skill['reason']}", choose)
            chip.setToolTip(skill["reason"])
            self._recommend_items.addWidget(chip)
        if not results:
            self._recommend_items.addWidget(_label("暂未找到建议，可补充任务描述或浏览目录。", "secondary"))
        self._recommend_toggle.show()
        self._recommend_toggle.setChecked(True)
        self._toggle_recommendations(True)

    def _toggle_recommendations(self, expanded):
        count = sum(isinstance(self._recommend_items.itemAt(i).widget(), QPushButton)
                    for i in range(self._recommend_items.count()))
        self._recommend_toggle.setText(f"{'−' if expanded else '+'} 建议试试 · {count} 项")
        self._recommend_scroll.setVisible(expanded)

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
                current = apply_skill_state(old, self._store)
                self._snapshot.skills[index] = current
                self._skills[old["id"]] = current
        self._refresh_stats()
        self._prune_selected()
        self._render_catalog()
        self._render_selected()
        self._update_preview()
        if self._tabs.currentIndex() == 1:
            self._render_history()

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
        if dialog.exec() == QDialog.Accepted and status.currentData() != skill["status"]:
            self._save_choice(skill_id, status=status.currentData())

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
        if not combination:
            self._selected[:] = self._selected[:1]
            self._roles.clear()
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

    def _prune_selected(self):
        self._selected[:] = [skill_id for skill_id in self._selected if _can_select(self._skills.get(skill_id))]
        self._roles = {skill_id: role for skill_id, role in self._roles.items() if skill_id in self._selected}

    def _selection_changed(self):
        for skill_id, card in self._cards.items():
            if skill_id in self._skills:
                card.update_card(self._skills[skill_id], skill_id in self._selected)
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
            skill = self._skills[skill_id]
            card, layout = _card()
            summary = QHBoxLayout()
            summary.addWidget(_label("主技能", "primary") if index == 0 else _label(f"辅助技能 {index}", "badge"))
            summary.addWidget(_SingleLine(skill["title"], "heading"), 1)
            layout.addLayout(summary)
            if self._combine.isChecked():
                self._add_member_controls(layout, skill, index)
            else:
                source, path = skill.get("source_root") or "—", skill.get("path") or "—"
                layout.addWidget(_SingleLine(f"来源目录  {source}", "secondary"))
                layout.addWidget(_SingleLine(f"SKILL.md  {path}", "skillId"))
                layout.addWidget(_label(f"检测到 {len(reference_list(skill.get('path')))} 个可参考文件", "secondary"))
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

    def _draft_error(self, brief):
        if not brief:
            return "请填写任务描述。"
        if self._combine.isChecked() and len(self._selected) < 2:
            return "组合使用至少需要选择 2 个可用技能。"
        if not self._selected or any(not _can_select(self._skills.get(skill_id)) for skill_id in self._selected):
            return "请从目录选择可用且未隐藏的技能。"
        return ""

    def _update_preview(self):
        self._preview_timer.stop()
        preview_agent = self._preview_target.currentData()
        for agent_id, button in self._dispatch_buttons.items():
            mode = self._effective_mode(agent_id or preview_agent)
            label = DRAFT_MODE_LABELS[mode]
            action = f" → 切到 {self._icons[agent_id]['name']}" if agent_id else ""
            button.setToolTip(f"生成{label} → 复制{action}")
        _show_text(self._draft_status, "")
        brief = self._task_text()
        error = self._draft_error(brief)
        if error:
            draft, warnings = "", []
            self._preview.setPlaceholderText(error)
        else:
            selected = [self._skills[skill_id] for skill_id in self._selected]
            draft, warnings = build_dispatch_prompt(
                self._effective_mode(preview_agent), selected, self._selected[0], self._roles, brief,
            )
        if self._preview.toPlainText() != draft:
            self._preview.setPlainText(draft)
        _show_text(self._draft_warning, "\n".join(warnings))

    def _dispatch(self, agent_id):
        brief = self._task_text()
        error = self._draft_error(brief)
        if error:
            _show_text(self._draft_status, error)
            return
        if agent_id:
            self._preview_target.setCurrentIndex(self._preview_target.findData(agent_id))
        selected = [self._skills[skill_id] for skill_id in self._selected]
        self._emit_draft(agent_id, selected, self._roles, brief)

    def _emit_draft(self, agent_id, selected, roles, brief, *, task_in_draft=None):
        primary = selected[0]
        mode = self._effective_mode(agent_id or self._preview_target.currentData())
        draft, warnings = build_dispatch_prompt(
            mode, selected, primary["id"], roles, brief if task_in_draft is None else task_in_draft,
        )
        payload = {"skill_id": primary["id"], "skill_title": primary["title"], "brief": brief, "warnings": warnings}
        if len(selected) > 1:
            payload.update(
                kind="combination", primary_id=primary["id"],
                members=[{"skillId": skill["id"], "title": skill["title"],
                          "role": roles.get(skill["id"], "")[:1000], "isPrimary": index == 0}
                         for index, skill in enumerate(selected)],
            )
        self.dispatch_requested.emit(agent_id, draft, payload)

    # ── 使用历史与评价 ──

    def _render_history(self):
        self._history_timer.stop()
        _clear_layout(self._history_cards)
        query = self._history_query.text().strip().lower()
        reviews = defaultdict(list)
        for review in self._store.reviews:
            reviews[review.get("trialId")].append(review)
        for trial in self._store.trials:
            model = trial.get("model", "")
            agent = self._icons.get(model, {}).get("name", model or "仅复制")
            members = trial.get("members", [])
            searchable = [trial["skillId"], trial.get("skillTitle", ""), trial.get("brief", ""), model, agent]
            for member in members:
                searchable.extend(member.get(key, "") for key in ("skillId", "title", "role"))
            if query not in " ".join(searchable).lower():
                continue
            self._add_trial_card(trial, agent, reviews[trial["id"]])
        if not self._history_cards.count():
            caption = "没有匹配的使用记录。" if query else "投递或复制草稿后，使用记录会显示在这里。"
            self._history_cards.addWidget(_label(caption, "secondary", wrap=True))

    def _add_trial_card(self, trial, agent, reviews):
        card, layout = _card()
        row = QHBoxLayout()
        mode = "组合使用" if trial.get("kind") == "combination" else "单独使用"
        row.addWidget(_label(_local_time(trial["time"]), "secondary"))
        row.addWidget(_label(agent, "badge"))
        row.addWidget(_label(mode, "badge"))
        row.addStretch(1)
        if reviews:
            latest = max(reviews, key=lambda review: review["time"])
            score = _label(f"★ {latest['rating']} · {len(reviews)} 条评价", "rating")
            score.setToolTip(latest.get("note") or "")
            row.addWidget(score)
        layout.addLayout(row)
        layout.addWidget(_SingleLine(trial.get("skillTitle", trial["skillId"]), "heading"))
        layout.addWidget(_SingleLine(trial.get("brief", ""), "secondary"))

        actions = QHBoxLayout()
        actions.addWidget(_button("重新载入到工作台", partial(self._load_trial, trial)))
        actions.addWidget(_button("复制草稿", partial(self._copy_text, trial.get("prompt", ""), "已复制历史草稿。")))
        actions.addWidget(_button("评价 1–5 星", partial(self._review_trial, trial)))
        actions.addStretch(1)
        layout.addLayout(actions)
        self._history_cards.addWidget(card)

    def _load_trial(self, trial):
        combination = trial.get("kind") == "combination"
        members = trial.get("members", []) if combination else []
        primary = trial.get("primaryId") or trial["skillId"]
        selected = list(dict.fromkeys([primary, *(member["skillId"] for member in members)]))
        self._selected[:] = selected
        self._roles = {member["skillId"]: member.get("role", "")[:1000] for member in members}
        self._prune_selected()
        (self._combine if combination else self._single).setChecked(True)
        self._task.setPlainText(trial.get("brief", ""))
        model = trial.get("model", "")
        prompt = trial.get("prompt", "")
        inferred = ""
        if prompt.startswith("请按下面给出的技能定义"):
            inferred = "portable"
        elif prompt.startswith(("/", "组合使用技能", "请完整读取技能入口 ")):
            inferred = "dsh_slash"
        forced = inferred if inferred != self._configured_mode(model) else ""
        with QSignalBlocker(self._preview_target), QSignalBlocker(self._draft_format):
            self._preview_target.setCurrentIndex(max(0, self._preview_target.findData(model)))
            self._draft_format.setCurrentIndex(self._draft_format.findData(forced))
        self._tabs.setCurrentIndex(0)
        self._selection_changed()
        missing = len(selected) - len(self._selected)
        notice = f"已载入任务。{missing} 个历史技能当前不可选，请在目录中补选。" if missing else "已载入历史任务。"
        self.show_notice(notice)

    def _review_trial(self, trial):
        dialog = self._modal_dialog("评价使用记录")
        dialog.resize(420, 300)
        layout = _column(dialog, (12, 12, 12, 12))
        layout.addWidget(_label(trial.get("skillTitle", trial["skillId"]), "title", wrap=True))
        combination = trial.get("kind") == "combination"
        if combination:
            layout.addWidget(_label("仅评价组合整体，不影响成员独立评分。", "secondary", wrap=True))
        rating = _combo([(f"{'★' * value}  {value} 星", value) for value in range(1, 6)])
        rating.setCurrentIndex(4)
        layout.addWidget(rating)
        note = QPlainTextEdit()
        note.setPlaceholderText("评价说明（选填，最多 2000 字）")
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
        if dialog.exec() != QDialog.Accepted:
            return
        try:
            options = {} if combination else {"status": status.currentData(), "favorite": favorite.currentData()}
            self._store.add_review(trial["skillId"], rating.currentData(), note.toPlainText(),
                                   trial_id=trial["id"], **options)
        except (OSError, ValueError) as exc:
            self.show_notice(f"无法保存评价：{exc}")
            return
        self._apply_state(trial["skillId"])
        self.show_notice("评价已保存。")

    def _copy_text(self, text, notice):
        if text:
            QApplication.clipboard().setText(text)
            self.show_notice(notice)
        else:
            self.show_notice("此记录没有草稿内容。")

    # ── 状态互通 ──

    def _import_json(self):
        filename, _ = QFileDialog.getOpenFileName(self, "导入 DSH 状态 JSON", "", "JSON (*.json)")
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

    def _export_json(self):
        filename, _ = QFileDialog.getSaveFileName(self, "导出状态 JSON", "skill-workbench.json", "JSON (*.json)")
        if not filename:
            return
        try:
            path = Path(filename).resolve()
            readonly = (self._catalog.selector_repo.resolve(), Path(DEFAULT_SELECTOR_REPO).expanduser().resolve())
            if any(path.is_relative_to(root) for root in readonly):
                self.show_notice("DSH 选择器目录为只读，请将 JSON 导出到其他目录。")
                return
            path.write_text(self._store.export_json() + "\n", encoding="utf-8")
        except (OSError, ValueError, RuntimeError) as exc:
            self.show_notice(f"导出失败：{exc}")
            return
        self.show_notice(f"已导出状态 JSON 到 {path}。")

    # ── 原版提示词库 ──

    def _update_youmind_status(self):
        status = youmind_cache_status(self._catalog.selector_repo)
        text = status["notice"]
        if status["available"]:
            text = (f"已缓存 {status['category_count']} 个分类 · {status['total_prompts']} 条模板"
                    f" · 更新于 {_local_time(status['updated_at'])}")
        self._youmind_status.setText(text)

    def _search_youmind(self):
        _clear_layout(self._youmind_results)
        results = search_youmind_local(self._catalog.selector_repo, self._youmind_query.text())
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
        path = self._catalog.selector_repo / YOUMIND_SKILL_PATH
        if not path.is_file():
            self.show_notice(f"未找到 YouMind 原版技能入口 {path}。")
            return
        skill = {
            "id": YOUMIND_SKILL_ID, "title": ORIGINALS[0]["title"], "path": str(path), "userInvocable": False,
        }
        brief = self._task_text() or "请先询问我想做什么图片。"
        task = (
            "本次只读使用 DSH 选择器目录与已有 YouMind 缓存。在 references/manifest.json 中定位分类后读取相关 JSON。"
            "缓存缺失时请提示我在 DSH 选择器手动更新。最多推荐 3 条原始模板，展示每条样图、来源和不超过 100 字的预览，"
            "保留完整原模板，等我选中后再改写。\n\n" + brief
        )
        self._emit_draft(agent_id, [skill], {}, brief, task_in_draft=task)
