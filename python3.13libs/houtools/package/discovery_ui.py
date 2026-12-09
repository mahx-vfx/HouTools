"""工程发现配置与真实结果面板（设计文档 §7）。

两个独立窗口：

- **配置面板** ``DiscoveryConfigWindow``：根目录列表、递归/隐藏/符号链接
  开关、文件匹配条件、分组排序与每组保留数量。
- **结果面板** ``DiscoveryResultWindow``：真实文件系统扫描结果，醒目标
  「真实扫描」；可取消个别工程、加入批量队列。

**硬性边界**：只读文件系统元数据，**不打开 HIP**。面板不提供任何「是否
包含某类节点/贴图」的字段——那是资产扫描的事。

样式走 ``ui/theme.py`` token + ``ui/qss.py``，不写裸 hex。
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from houtools.core.log import get_logger
from houtools.package import discovery as _discovery
from houtools.ui import components, dialogs, fonts, qss

log = get_logger("package.discovery_ui")

TOOL_ID = "package_discovery"

_OP_LABELS = {
    "eq": "等于", "neq": "不等于", "in": "属于", "not_in": "不属于",
    "contains": "包含", "not_contains": "不包含",
    "starts_with": "开头为", "ends_with": "结尾为",
    "gt": "大于", "gte": "大于等于", "lt": "小于", "lte": "小于等于",
    "between": "介于", "within_days": "最近 N 天",
}

_GROUP_LABELS = {
    _discovery.GROUP_BY_ROOT: "按输入目录",
    _discovery.GROUP_BY_DIR: "按工程所在目录",
    _discovery.GROUP_BY_NONE: "不分组",
}
_SORT_LABELS = {
    _discovery.SORT_MODIFIED: "修改日期",
    _discovery.SORT_SIZE: "文件大小",
    _discovery.SORT_NAME: "文件名",
    _discovery.SORT_PATH: "完整路径",
}
_SELECT_LABELS = {
    _discovery.SELECT_ALL: "每组全部",
    _discovery.SELECT_TOP_N: "每组保留最新 N 个",
    _discovery.SELECT_GLOBAL_TOP_N: "全局保留前 N 个",
}


def _field_label(name):
    spec = _discovery.FIELDS.get(name) or {}
    return spec.get("label", name)


class _ConditionRow(QWidget):
    """一行文件匹配条件：字段 / 运算符 / 值 / 删除。"""

    def __init__(self, condition, on_remove, parent=None):
        super().__init__(parent)
        self._condition = condition
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self._field = QComboBox()
        for name in _discovery.FIELD_NAMES:
            self._field.addItem(_field_label(name), name)
        index = self._field.findData(condition.get("field", "file_name"))
        self._field.setCurrentIndex(max(index, 0))
        self._field.currentIndexChanged.connect(self._rebuild_op)
        layout.addWidget(self._field)

        self._op = QComboBox()
        layout.addWidget(self._op)

        self._value = QLineEdit()
        self._value.setText(str(condition.get("value", "")))
        self._value.setPlaceholderText("值（多个用逗号分隔）")
        layout.addWidget(self._value, 1)

        remove = QPushButton("×")
        remove.setFixedWidth(28)
        remove.setToolTip("删除条件")
        remove.clicked.connect(lambda: on_remove(self))
        layout.addWidget(remove)
        self._rebuild_op()

    def _rebuild_op(self, *_args):
        name = self._field.currentData()
        spec = _discovery.FIELDS.get(name) or {}
        current = self._condition.get("op", "")
        self._op.blockSignals(True)
        self._op.clear()
        for op in spec.get("ops", ()):
            self._op.addItem(_OP_LABELS.get(op, op), op)
        index = self._op.findData(current)
        self._op.setCurrentIndex(index if index >= 0 else 0)
        self._op.blockSignals(False)
        self._condition["op"] = self._op.currentData() or ""

    def collect(self):
        self._condition["field"] = self._field.currentData()
        self._condition["op"] = self._op.currentData() or ""
        text = self._value.text()
        op = self._condition["op"]
        if op in ("in", "not_in"):
            self._condition["value"] = [
                p.strip() for p in text.split(",") if p.strip()]
        elif op == "between":
            parts = [p.strip() for p in text.split(",") if p.strip()]
            self._condition["value"] = parts[:2] if len(parts) >= 2 else [0, 0]
        else:
            self._condition["value"] = text
        return self._condition


class DiscoveryConfigWindow(QWidget):
    """工程筛选规则配置（独立窗口）。"""

    def __init__(self, config=None, on_scanned=None, parent=None):
        super().__init__(parent, Qt.Window)
        self.setObjectName("htWindow")
        components.apply_window_surface(self, qss_builder=qss.window_qss)
        fonts.apply(self)
        self.setWindowTitle("工程筛选规则")
        self.setMinimumSize(920, 700)
        self.resize(1120, 820)

        self._config = dict(config) if config is not None \
            else _discovery.new_config()
        self._on_scanned = on_scanned
        self._rows = []
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        title = QLabel("工程筛选规则 · 文件系统发现配置")
        title.setObjectName("htDialogTitle")
        root.addWidget(title)

        hint = QLabel(
            "扫描真实文件系统；**不打开 HIP**，不读取工程内部节点和依赖。"
            "字段只有文件系统元数据。")
        hint.setObjectName("htHint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        badge_row = QHBoxLayout()
        badge = QLabel("真实文件系统")
        badge.setObjectName("htBadgeInfo")
        badge_row.addWidget(badge)
        badge_row.addStretch()
        root.addLayout(badge_row)

        # 扫描范围
        scope = QFrame()
        scope.setObjectName("htCard")
        scope_layout = QVBoxLayout(scope)
        scope_layout.setContentsMargins(12, 10, 12, 10)
        scope_layout.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(QLabel("扫描范围"))
        head.addStretch()
        add_btn = QPushButton("＋ 添加文件夹")
        add_btn.clicked.connect(self._on_add_folder)
        head.addWidget(add_btn)
        paste_btn = QPushButton("从列表粘贴路径")
        paste_btn.clicked.connect(self._on_paste_paths)
        head.addWidget(paste_btn)
        clear_btn = QPushButton("清空")
        clear_btn.clicked.connect(self._on_clear_roots)
        head.addWidget(clear_btn)
        scope_layout.addLayout(head)

        self._roots_edit = QPlainTextEdit()
        self._roots_edit.setObjectName("htMono")
        self._roots_edit.setPlaceholderText("每行一个根目录路径")
        self._roots_edit.setMinimumHeight(120)
        self._roots_edit.setPlainText(
            "\n".join(self._config.get("roots") or []))
        scope_layout.addWidget(self._roots_edit)

        opt = QHBoxLayout()
        opt.setSpacing(8)
        self._recursive = QComboBox()
        self._recursive.addItem("包含所有子文件夹", True)
        self._recursive.addItem("只扫当前层", False)
        self._recursive.setCurrentIndex(
            0 if self._config.get("recursive", True) else 1)
        opt.addWidget(self._recursive)
        self._skip_hidden = QComboBox()
        self._skip_hidden.addItem("不跳过隐藏目录", False)
        self._skip_hidden.addItem("跳过隐藏目录", True)
        self._skip_hidden.setCurrentIndex(
            1 if self._config.get("skip_hidden") else 0)
        opt.addWidget(self._skip_hidden)
        self._follow_links = QComboBox()
        self._follow_links.addItem("不跟随符号链接（推荐）", False)
        self._follow_links.addItem("跟随符号链接", True)
        self._follow_links.setCurrentIndex(
            1 if self._config.get("follow_symlinks") else 0)
        opt.addWidget(self._follow_links)
        opt.addStretch()
        scope_layout.addLayout(opt)
        root.addWidget(scope)

        # 文件匹配条件
        cond = QFrame()
        cond.setObjectName("htCard")
        cond_layout = QVBoxLayout(cond)
        cond_layout.setContentsMargins(12, 10, 12, 10)
        cond_layout.setSpacing(8)
        chead = QHBoxLayout()
        chead.addWidget(QLabel("文件匹配条件"))
        chead.addWidget(QLabel("条件逻辑"))
        self._logic = QComboBox()
        self._logic.addItem("全部满足 AND", "AND")
        self._logic.addItem("任一满足 OR", "OR")
        self._logic.setCurrentIndex(
            1 if (self._config.get("conditions") or {}).get("logic") == "OR"
            else 0)
        chead.addWidget(self._logic)
        chead.addStretch()
        add_cond = QPushButton("＋ 添加条件")
        add_cond.clicked.connect(self._on_add_condition)
        chead.addWidget(add_cond)
        cond_layout.addLayout(chead)
        self._cond_layout = QVBoxLayout()
        self._cond_layout.setSpacing(6)
        cond_layout.addLayout(self._cond_layout)
        for condition in (self._config.get("conditions") or {}).get(
                "conditions") or []:
            self._append_condition(condition)
        root.addWidget(cond)

        # 分组与选取
        group = QFrame()
        group.setObjectName("htCard")
        group_layout = QVBoxLayout(group)
        group_layout.setContentsMargins(12, 10, 12, 10)
        group_layout.setSpacing(8)
        group_layout.addWidget(QLabel("结果分组与选取"))
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("分组依据"))
        self._group_by = QComboBox()
        for key, label in _GROUP_LABELS.items():
            self._group_by.addItem(label, key)
        index = self._group_by.findData(
            self._config.get("group_by", _discovery.GROUP_BY_ROOT))
        self._group_by.setCurrentIndex(max(index, 0))
        row.addWidget(self._group_by)
        row.addWidget(QLabel("排序字段"))
        self._sort_by = QComboBox()
        for key, label in _SORT_LABELS.items():
            self._sort_by.addItem(label, key)
        index = self._sort_by.findData(
            self._config.get("sort_by", _discovery.SORT_MODIFIED))
        self._sort_by.setCurrentIndex(max(index, 0))
        row.addWidget(self._sort_by)
        row.addWidget(QLabel("方向"))
        self._sort_dir = QComboBox()
        self._sort_dir.addItem("降序（最新优先）", "desc")
        self._sort_dir.addItem("升序", "asc")
        self._sort_dir.setCurrentIndex(
            0 if self._config.get("sort_direction", "desc") == "desc" else 1)
        row.addWidget(self._sort_dir)
        row.addStretch()
        group_layout.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("每组保留"))
        self._select_mode = QComboBox()
        for key, label in _SELECT_LABELS.items():
            self._select_mode.addItem(label, key)
        selection = self._config.get("selection") or {}
        index = self._select_mode.findData(
            selection.get("mode", _discovery.SELECT_TOP_N))
        self._select_mode.setCurrentIndex(max(index, 0))
        row2.addWidget(self._select_mode)
        row2.addWidget(QLabel("数量"))
        self._count = QSpinBox()
        self._count.setRange(1, 100000)
        self._count.setValue(int(selection.get("count", 1) or 1))
        row2.addWidget(self._count)
        row2.addStretch()
        group_layout.addLayout(row2)
        root.addWidget(group)

        root.addStretch(1)

        # 底部
        bottom = QHBoxLayout()
        self._status = QLabel("")
        self._status.setObjectName("htHint")
        bottom.addWidget(self._status)
        bottom.addStretch()
        scan = components.PrimaryButton("扫描并查看结果")
        scan.clicked.connect(self._on_scan)
        bottom.addWidget(scan)
        root.addLayout(bottom)

    # ------------------------------------------------------------------
    def _append_condition(self, condition):
        row = _ConditionRow(condition, self._remove_condition)
        self._rows.append(row)
        self._cond_layout.addWidget(row)

    def _remove_condition(self, row):
        if row in self._rows:
            self._rows.remove(row)
            row.setParent(None)
            row.deleteLater()

    def _on_add_condition(self):
        self._config.setdefault("conditions", _discovery.new_config()[
            "conditions"])
        condition = {"id": "cond_" + os.urandom(6).hex(),
                     "field": "file_name", "op": "not_contains",
                     "value": "backup"}
        self._config["conditions"].setdefault("conditions", []).append(
            condition)
        self._append_condition(condition)

    def _on_add_folder(self):
        directory = QFileDialog.getExistingDirectory(self, "选择根目录")
        if not directory:
            return
        current = self._roots_edit.toPlainText().strip()
        self._roots_edit.setPlainText(
            (current + "\n" + directory).strip() if current else directory)

    def _on_paste_paths(self):
        text, ok = dialogs.prompt_text(
            self, "从列表粘贴路径", "每行一个根目录路径（支持多行粘贴）")
        if not ok or not text.strip():
            return
        current = self._roots_edit.toPlainText().strip()
        merged = "\n".join(
            [line for line in (current + "\n" + text).splitlines()
             if line.strip()])
        self._roots_edit.setPlainText(merged)

    def _on_clear_roots(self):
        self._roots_edit.clear()

    # ------------------------------------------------------------------
    def collect_config(self):
        """把 UI 状态写回配置结构（结构是唯一来源）。"""
        config = dict(self._config)
        config["roots"] = [line.strip()
                           for line in self._roots_edit.toPlainText().splitlines()
                           if line.strip()]
        config["recursive"] = bool(self._recursive.currentData())
        config["skip_hidden"] = bool(self._skip_hidden.currentData())
        config["follow_symlinks"] = bool(self._follow_links.currentData())
        conditions = dict(config.get("conditions") or {})
        conditions["logic"] = self._logic.currentData()
        conditions["conditions"] = [row.collect() for row in self._rows]
        config["conditions"] = conditions
        config["group_by"] = self._group_by.currentData()
        config["sort_by"] = self._sort_by.currentData()
        config["sort_direction"] = self._sort_dir.currentData()
        config["selection"] = {
            "mode": self._select_mode.currentData(),
            "count": self._count.value(),
        }
        return config

    def _on_scan(self):
        config = self.collect_config()
        problems = _discovery.validate_config(config)
        if problems:
            dialogs.warn(self, "工程筛选规则", "\n".join(
                "· " + p for p in problems[:12]))
            return
        self._status.setText("正在扫描…")
        result = _discovery.scan(config)
        self._status.setText(
            "发现 {} · 保留 {} · 未选中 {}".format(
                result.discovered_count, result.selected_count,
                result.unselected_count))
        if self._on_scanned is not None:
            self._on_scanned(config, result)


class DiscoveryResultWindow(QWidget):
    """工程筛选结果（真实文件系统扫描数据）。"""

    def __init__(self, config, result, on_queued=None, parent=None):
        super().__init__(parent, Qt.Window)
        self.setObjectName("htWindow")
        components.apply_window_surface(self, qss_builder=qss.window_qss)
        fonts.apply(self)
        self.setWindowTitle("工程筛选结果")
        self.setMinimumSize(980, 640)
        self.resize(1180, 760)

        self._config = config
        self._result = result
        self._on_queued = on_queued
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        head = QHBoxLayout()
        title = QLabel("工程筛选结果 · 真实扫描数据")
        title.setObjectName("htDialogTitle")
        head.addWidget(title)
        head.addStretch()
        badge = QLabel("扫描完成" if not self._result.cancelled else "扫描不完整")
        badge.setObjectName("htBadgeWarning" if self._result.cancelled
                            else "htBadgeSuccess")
        head.addWidget(badge)
        root.addLayout(head)

        hint = QLabel("扫描结果来自文件系统；确认后可将选中工程加入批量打包队列。")
        hint.setObjectName("htHint")
        root.addWidget(hint)

        summary = QLabel(
            "发现工程 {} · 筛选保留 {} · 未选中 {}".format(
                self._result.discovered_count, self._result.selected_count,
                self._result.unselected_count))
        summary.setObjectName("htSectionTitle")
        root.addWidget(summary)

        if self._result.cancelled:
            warn = QLabel("扫描被取消：以下是已完成部分的结果，不完整。")
            warn.setObjectName("htBadgeWarning")
            root.addWidget(warn)

        if self._result.warnings:
            wtext = QLabel("扫描警告 {} 条：{}".format(
                len(self._result.warnings),
                "；".join("{}（{}）".format(os.path.basename(p), r)
                          for p, r in self._result.warnings[:5])))
            wtext.setObjectName("htHint")
            wtext.setWordWrap(True)
            root.addWidget(wtext)

        self._table = QTableWidget(0, 5, self)
        self._table.setHorizontalHeaderLabels(
            ["选择", "来源目录", "选中工程", "修改时间", "筛选原因"])
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QTableWidget.NoEditTriggers)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        self._table.setColumnWidth(0, 54)
        header.setStretchLastSection(True)
        root.addWidget(self._table, 1)

        self._selected = set(range(len(self._result.selected)))
        self._fill_table()

        bottom = QHBoxLayout()
        self._count_label = QLabel("")
        self._count_label.setObjectName("htHint")
        bottom.addWidget(self._count_label)
        bottom.addStretch()
        back = QPushButton("返回修改规则")
        back.clicked.connect(self.close)
        bottom.addWidget(back)
        queue = components.PrimaryButton("加入批量队列")
        queue.clicked.connect(self._on_queue)
        bottom.addWidget(queue)
        root.addLayout(bottom)
        self._update_count()

    def _fill_table(self):
        import time
        self._table.setRowCount(len(self._result.selected))
        for row, candidate in enumerate(self._result.selected):
            check = QTableWidgetItem("")
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check.setCheckState(Qt.Checked if row in self._selected
                                else Qt.Unchecked)
            self._table.setItem(row, 0, check)
            self._table.setItem(row, 1, QTableWidgetItem(candidate.root_path))
            self._table.setItem(row, 2, QTableWidgetItem(candidate.file_name))
            self._table.setItem(row, 3, QTableWidgetItem(
                time.strftime("%Y-%m-%d %H:%M",
                              time.localtime(candidate.modified_time))))
            self._table.setItem(row, 4, QTableWidgetItem("该目录最新"))
        self._table.itemChanged.connect(self._on_item_changed)

    def _on_item_changed(self, item):
        if item.column() != 0:
            return
        row = item.row()
        if item.checkState() == Qt.Checked:
            self._selected.add(row)
        else:
            self._selected.discard(row)
        self._update_count()

    def _update_count(self):
        self._count_label.setText("已选择 {} 个工程".format(len(self._selected)))

    def selected_paths(self):
        """用户勾选的工程路径（人工选择只作用于本次扫描结果）。"""
        return [self._result.selected[row].full_path
                for row in sorted(self._selected)]

    def _on_queue(self):
        paths = self.selected_paths()
        if not paths:
            dialogs.warn(self, "加入批量队列", "没有勾选任何工程。")
            return
        if self._on_queued is not None:
            self._on_queued(paths, self._config)
        self.close()


def create_page_widget(parent=None):
    """window_manager 工厂用：新建配置窗口。"""
    return DiscoveryConfigWindow(parent=parent)
