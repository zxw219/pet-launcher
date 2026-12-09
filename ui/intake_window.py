"""Read-only skill intake and preview before writing the local search overlay."""

import json
from functools import partial

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QHBoxLayout, QLabel, QListView,
                               QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout, QWidget)

from core.intake import intake_prompt, parse_submission
from ui.input_method import EditorDialog


def _button(text, action):
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.setDefault(False)
    button.clicked.connect(lambda: action())
    return button


class IntakeDialog(EditorDialog):
    def __init__(self, window, snapshot, store, overlay, icons):
        super().__init__(window, Qt.Dialog | Qt.WindowStaysOnTopHint)
        self.setWindowModality(Qt.WindowModal)
        self.setWindowTitle("新技能入库")
        self.resize(min(window.width(), 880), min(window.height(), 700))
        self._store, self._overlay = store, overlay
        self._inventory = {row[2] for row in snapshot.inventory}
        self._localized = snapshot.localized_ids
        self._skills = {skill["id"]: skill for skill in snapshot.skills if skill["id"] in self._inventory}
        self._selection = set()
        self._references = {}
        self._staged = None
        self.changed = False
        self.dispatch = window.intake_dispatch_requested.emit

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("勾选 1–3 项。入库提示词只允许读取列出的文件。"))
        scope_row = QHBoxLayout()
        self.scope = QComboBox()
        self.scope.addItems(["待整理新增", "历史待补充"])
        self.scope.currentIndexChanged.connect(self._populate)
        scope_row.addWidget(self.scope, 1)
        self.ignore = _button("标记忽略", self._ignore)
        scope_row.addWidget(self.ignore)
        layout.addLayout(scope_row)
        columns = QSplitter()
        layout.addWidget(columns, 3)

        entries = QWidget()
        row = QVBoxLayout(entries)
        self.skills = QListView()
        self.skills.setAccessibleName("入库待选技能")
        self.skills.setUniformItemSizes(True)
        self.model = QStandardItemModel(self.skills)
        self.model.itemChanged.connect(self._checked)
        self.skills.setModel(self.model)
        self.skills.selectionModel().currentChanged.connect(self._fill_references)
        row.addWidget(self.skills, 3)
        row.addWidget(QLabel("当前勾选技能的参考文件（选填）"))
        self.references = QListView()
        self.references.setAccessibleName("允许读取的参考文件")
        self.references.setUniformItemSizes(True)
        self.reference_model = QStandardItemModel(self.references)
        self.reference_model.itemChanged.connect(self._reference_changed)
        self.references.setModel(self.reference_model)
        row.addWidget(self.references, 1)
        columns.addWidget(entries)

        editors = QWidget()
        row = QVBoxLayout(editors)
        row.addWidget(_button("生成只读提示词", self._generate))
        self.prompt = QPlainTextEdit()
        self.prompt.setAccessibleName("入库提示词预览")
        self.prompt.setReadOnly(True)
        row.addWidget(self.prompt, 1)
        targets = QHBoxLayout()
        self.copy = _button("复制入库提示词", self._copy)
        targets.addWidget(self.copy)
        self.target = QComboBox()
        for agent_id, icon in icons.items():
            self.target.addItem(icon["name"], agent_id)
        targets.addWidget(self.target, 1)
        self.launch = _button("复制并切到所选目标", self._dispatch)
        targets.addWidget(self.launch)
        row.addLayout(targets)
        self.response = QPlainTextEdit()
        self.response.setAccessibleName("AI 输出 JSON")
        self.response.setPlaceholderText('粘贴 AI 输出的 {"entries": {...}, "diagnostics": [...]}')
        self.input_method.watch(self.response)
        self.response.textChanged.connect(self._invalidate_import)
        row.addWidget(self.response, 1)
        imports = QHBoxLayout()
        imports.addWidget(_button("校验并预览导入", self._preview))
        self.overwrite = QCheckBox("覆盖已有本地索引")
        self.overwrite.toggled.connect(self._invalidate_import)
        imports.addWidget(self.overwrite, 1)
        self.apply = _button("确认合并", self._apply)
        imports.addWidget(self.apply)
        row.addLayout(imports)
        columns.addWidget(editors)
        columns.setSizes([270, 540])

        self.diff = QPlainTextEdit()
        self.diff.setReadOnly(True)
        self.diff.setAccessibleName("索引导入差异")
        self.diff.setMaximumHeight(125)
        self.diff.hide()
        layout.addWidget(self.diff, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addWidget(_button("关闭", self.reject), 0, Qt.AlignRight)
        self._populate()

    def _populate(self):
        self._selection.clear()
        self._references.clear()
        self.model.clear()
        pending = self._store.intake_pending
        new = self.scope.currentIndex() == 0
        ids = sorted(pending.keys() if new else self._inventory - self._localized - pending.keys(),
                     key=lambda key: ((self._skills.get(key) or {}).get("title") or key).casefold())
        for key in ids:
            skill = self._skills.get(key)
            label = (skill.get("title") or key) if skill else key
            suffix = f"  ·  {pending[key]}" if new else ""
            item = QStandardItem(label + suffix + ("  ·  入口暂不可用" if not skill else ""))
            item.setData(key, Qt.UserRole)
            item.setToolTip(key)
            item.setEditable(False)
            item.setCheckable(True)
            self.model.appendRow(item)
        self.ignore.setVisible(new)
        self._invalidate()
        self.status.setText(f"待整理 {len(ids)} 项。" if new and ids else "本次无新增。" if new
                            else f"历史待补充 {len(ids)} 项，可分批处理。")

    def _checked(self, item):
        key = item.data(Qt.UserRole)
        if item.checkState() == Qt.Checked:
            if key not in self._selection and len(self._selection) == 3:
                with QSignalBlocker(self.model):
                    item.setCheckState(Qt.Unchecked)
                self.status.setText("每批最多 3 个技能。")
                return
            self._selection.add(key)
        else:
            self._selection.discard(key)
        self._invalidate()
        self._fill_references()
        self.status.setText(f"已勾选 {len(self._selection)} 项。")

    def _fill_references(self, *_args):
        self.reference_model.clear()
        key = self.skills.currentIndex().data(Qt.UserRole)
        skill = self._skills.get(key) if key in self._selection else None
        for name in skill.get("reference_files", ()) if skill else ():
            item = QStandardItem(name)
            item.setEditable(False)
            item.setCheckable(True)
            item.setCheckState(Qt.Checked if name in self._references.get(key, ()) else Qt.Unchecked)
            self.reference_model.appendRow(item)

    def _reference_changed(self, item):
        key = self.skills.currentIndex().data(Qt.UserRole)
        names = self._references.setdefault(key, set())
        if item.checkState() == Qt.Checked:
            names.add(item.text())
        else:
            names.discard(item.text())
        self._invalidate()

    def _invalidate(self):
        self.prompt.clear()
        self.copy.setEnabled(False)
        self.launch.setEnabled(False)
        self._invalidate_import()

    def _invalidate_import(self, *_args):
        self._staged = None
        self.diff.hide()
        self.apply.setEnabled(False)

    def _make_prompt(self):
        if any(key not in self._skills for key in self._selection):
            raise ValueError("勾选项包含暂不可用的技能，请刷新目录。")
        return intake_prompt([self._skills[key] for key in sorted(self._selection)],
                             {key: sorted(names) for key, names in self._references.items()})

    def _generate(self):
        try:
            self.prompt.setPlainText(self._make_prompt())
        except (OSError, RuntimeError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        self.copy.setEnabled(True)
        self.launch.setEnabled(self.target.count() > 0)
        self.status.setText("请确认可见的只读清单后复制。")

    def _copy(self):
        try:
            if self.prompt.toPlainText() != self._make_prompt():
                raise ValueError("允许读取的路径已变化，请重新生成和确认提示词。")
            QApplication.clipboard().setText(self.prompt.toPlainText())
        except (OSError, RuntimeError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        self.status.setText("已复制入库提示词，可手动粘贴。")

    def _dispatch(self):
        try:
            if self.prompt.toPlainText() != self._make_prompt():
                raise ValueError("允许读取的路径已变化，请重新生成和确认提示词。")
        except (OSError, RuntimeError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        self.dispatch(self.target.currentData(), self.prompt.toPlainText())

    def _preview(self):
        self._invalidate_import()
        try:
            if not self._selection:
                raise ValueError("请先勾选本次要导入的技能。")
            self._make_prompt()
            entries, diagnostics = parse_submission(self.response.toPlainText(), self._selection)
            current, warning = self._overlay.load()
            if warning:
                raise ValueError(warning)
        except (OSError, RuntimeError, ValueError) as exc:
            self.status.setText(f"校验失败：{exc}")
            return
        overwrite = self.overwrite.isChecked()
        lines = []
        for key, new in entries.items():
            old = current.get(key)
            if old is None or overwrite:
                lines.append(f"{key} · {'新增' if old is None else '更新' if old != new else '一致'}")
                before = old if old is not None else self._skills[key] if key in self._localized else {}
                for field in dict.fromkeys((*new, *(key for key in ("category",) if key in before and key not in new))):
                    previous = before.get(field)
                    if previous != new.get(field):
                        left = json.dumps(previous, ensure_ascii=False) if previous is not None else "（空）"
                        right = json.dumps(new[field], ensure_ascii=False) if field in new else "跟随原始分类"
                        lines.append(f"  {field}  {left} → {right}")
            else:
                lines.append(f"{key} · 保留已有本地索引")
        lines.extend(f"诊断  {message}" for message in diagnostics)
        self._staged = (entries, current, overwrite)
        self.diff.setPlainText("\n".join(lines) or "没有可合并的条目。")
        self.diff.show()
        self.apply.setEnabled(bool(entries))
        self.status.setText("请检查差异后确认合并。")

    def _apply(self):
        if not self._staged:
            return
        entries, current, overwrite = self._staged
        try:
            self._make_prompt()
            changed, warning = self._overlay.merge(entries, expected=current, overwrite=overwrite)
        except (OSError, RuntimeError, ValueError) as exc:
            self._invalidate_import()
            self.status.setText(f"合并失败：{exc}")
            return
        self.changed |= bool(changed)
        try:
            self._store.finish_intake(entries)
        except (OSError, RuntimeError, ValueError) as exc:
            self.status.setText(f"索引已处理，待整理队列未能保存：{exc}")
            return
        self._localized |= entries.keys()
        self._populate()
        self.status.setText(f"已写入 {len(changed)} 项本地索引，保留既有条目 {len(entries) - len(changed)} 项。\n{warning}".strip())

    def _ignore(self):
        if not self._selection:
            return
        try:
            self._store.finish_intake(self._selection)
        except (OSError, RuntimeError, ValueError) as exc:
            self.status.setText(f"无法保存忽略记录：{exc}")
            return
        self._populate()
        self.status.setText("已从待整理队列移除所选项。")
