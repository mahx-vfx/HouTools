"""工程发现配置与真实结果面板（设计文档 §7，SVG03/04）。

两个独立窗口：

- **配置面板** ``DiscoveryConfigWindow``：**左右分栏**——左 = 扫描范围
  （根目录列表，每行带 × 删除 + 目录选项勾选）；右 = 工程文件条件
  （文件匹配条件 + 结果分组与选取 + 动态「筛选逻辑说明」）。
- **结果面板** ``DiscoveryResultWindow``：扫描摘要数字卡片（发现工程 /
  筛选保留 / 未选中）+ 配置回显 + 真实结果表格，醒目标「真实扫描」；
  可重新扫描、取消个别工程、加入批量队列。

扫描在**后台线程**执行（GUI 主线程绝不阻塞），目录边界可取消；
``discovery.scan`` 原生支持 ``should_cancel``。

**硬性边界**：只读文件系统元数据，**不打开 HIP**。面板不提供任何「是否
包含某类节点/贴图」的字段——那是资产扫描的事。

样式走 ``ui/theme.py`` token + ``ui/qss.py``，不写裸 hex。
"""

from __future__ import annotations

import copy
import os
import queue
import threading
import time

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QSpinBox,
    QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from houtools.core.log import get_logger
from houtools.package import discovery as _discovery
from houtools.ui import components, dialogs, fonts, qss, qtcompat, theme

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
    _discovery.SELECT_ALL: "全部",
    _discovery.SELECT_TOP_N: "最新 N 个",
    _discovery.SELECT_GLOBAL_TOP_N: "全局前 N 个",
}


def _field_label(name):
    spec = _discovery.FIELDS.get(name) or {}
    return spec.get("label", name)


class _ConditionRow(QWidget):
    """一行文件匹配条件：字段 / 运算符 / 值 / 删除。"""

    def __init__(self, condition, on_remove, on_changed=None, parent=None):
        super().__init__(parent)
        self._condition = condition
        self._on_changed = on_changed
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self._field = QComboBox()
        for name in _discovery.FIELD_NAMES:
            self._field.addItem(_field_label(name), name)
        index = self._field.findData(condition.get("field", "file_name"))
        self._field.setCurrentIndex(max(index, 0))
        self._field.currentIndexChanged.connect(self._on_field_changed)
        layout.addWidget(self._field)

        self._op = QComboBox()
        layout.addWidget(self._op)

        self._value = QLineEdit()
        self._value.setText(str(condition.get("value", "")))
        self._value.setPlaceholderText("值（多个用逗号分隔）")
        self._value.textChanged.connect(self._mark_changed)
        layout.addWidget(self._value, 1)

        remove = QPushButton("×")
        remove.setObjectName("htRowClose")
        remove.setFixedWidth(26)
        remove.setToolTip("删除条件")
        remove.clicked.connect(lambda: on_remove(self))
        layout.addWidget(remove)
        self._rebuild_op()

    def _mark_changed(self, *_args):
        if self._on_changed is not None:
            self._on_changed()

    def _on_field_changed(self, *_args):
        self._rebuild_op()
        self._mark_changed()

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


def _keep_text(config):
    """「每组保留」的一句话描述（配置回显与筛选说明共用）。"""
    selection = config.get("selection") or {}
    mode = selection.get("mode", _discovery.SELECT_TOP_N)
    count = int(selection.get("count", 1) or 1)
    if mode == _discovery.SELECT_ALL:
        return "保留全部结果"
    if mode == _discovery.SELECT_GLOBAL_TOP_N:
        return "全局保留前 {} 个".format(count)
    return "每组保留 {} 个".format(count)


def _echo_text(config):
    """配置回显行（结果面板「扫描摘要」卡片，SVG04）。"""
    roots = config.get("roots") or []
    if len(roots) == 1:
        scope = "1 个输入目录"
    elif roots:
        scope = "{} 个输入目录".format(len(roots))
    else:
        scope = "0 个输入目录"
    recursive = "递归扫描" if config.get("recursive", True) else "只扫当前层"
    sort_text = _SORT_LABELS.get(config.get("sort_by"), "修改日期")
    direction = "降序（最新优先）" \
        if config.get("sort_direction", "desc") == "desc" else "升序"
    return "{} · {} · {}{} · {}".format(
        scope, recursive, sort_text, direction, _keep_text(config))


def _build_qss():
    """窗口 QSS = 基础表 + 配置面板公共片段 + 表格片段（Reload 后运行时解析）。

    基础表不含 QTableWidget 样式（那是可选的 table_qss）——结果窗口的
    候选工程表不加就是白底，与整窗主题脱节。
    """
    return qss.window_qss(qss.panel_qss() + qss.table_qss())


class DiscoveryConfigWindow(components.BlankClickFocusMixin, QWidget):
    """工程筛选规则配置（独立窗口，左右分栏）。"""

    def __init__(self, config=None, on_scanned=None, parent=None):
        super().__init__(parent, Qt.Window)
        self.setObjectName("htWindow")
        components.apply_window_surface(self, qss_builder=_build_qss)
        # apply_window_surface 只登记重刷不应用初始 QSS（见其 docstring），
        # 构造时必须自己应用一次——漏了只剩 palette 暗底，控件全是默认色。
        self.setStyleSheet(_build_qss())
        fonts.apply(self)
        # 首开不落焦点到控件（与主窗口 2026-12-07 策略同源）：窗口自己
        # 持焦，激活时不抓 tab 序首控件，避免控件带着蓝焦点环亮相。
        self.setFocus()
        self.setWindowTitle("工程筛选规则")
        self.setMinimumSize(1000, 600)
        self.resize(1240, 720)

        self._config = copy.deepcopy(config) if config is not None \
            else _discovery.new_config()
        self._on_scanned = on_scanned
        self._rows = []
        self._roots = []
        self._scan_thread = None
        self._stop_event = None
        self._poll_queue = None
        self._timer = None
        self._build_ui()
        self._load_config(self._config)
        self._reload_profiles()

    # ------------------------------------------------------------------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("工程筛选规则 · 文件系统发现配置")
        title.setObjectName("htDialogTitle")
        title_col.addWidget(title)
        hint = QLabel("扫描真实文件系统；不打开 HIP，不读取工程内部节点和依赖。")
        hint.setObjectName("htHint")
        title_col.addWidget(hint)
        top.addLayout(title_col, 1)
        top.addWidget(QLabel("方案"))
        self._profile_combo = QComboBox()
        self._profile_combo.setMinimumWidth(170)
        self._profile_combo.currentIndexChanged.connect(self._on_load_profile)
        top.addWidget(self._profile_combo)
        save_btn = QPushButton("保存方案")
        save_btn.clicked.connect(self._on_save_profile)
        top.addWidget(save_btn)
        # SVG03：加载/保存过方案后显示 Project Profile 徽章
        self._project_pill = components.Pill("Project Profile",
                                             theme.color("INFO"))
        self._project_pill.hide()
        top.addWidget(self._project_pill)
        top.addWidget(components.Pill("真实文件系统", theme.color("INFO")))
        root.addLayout(top)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ---------------- 左栏：扫描范围 ----------------
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(8)
        left_layout.addWidget(components.SectionHeader("扫描范围"))
        scope_hint = QLabel("添加一个或多个根目录；扫描时向下递归。")
        scope_hint.setObjectName("htHint")
        scope_hint.setWordWrap(True)
        left_layout.addWidget(scope_hint)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        add_btn = QPushButton("＋ 添加文件夹")
        add_btn.clicked.connect(self._on_add_folder)
        btn_row.addWidget(add_btn)
        paste_btn = QPushButton("从列表粘贴路径")
        paste_btn.clicked.connect(self._on_paste_paths)
        btn_row.addWidget(paste_btn)
        btn_row.addStretch(1)
        clear_btn = QPushButton("清空")
        clear_btn.clicked.connect(self._on_clear_roots)
        btn_row.addWidget(clear_btn)
        left_layout.addLayout(btn_row)

        self._roots_list = QListWidget(self)
        self._roots_list.setAlternatingRowColors(True)
        left_layout.addWidget(self._roots_list, 1)

        self._roots_count = QLabel("已添加 0 个目录")
        self._roots_count.setObjectName("htHint")
        left_layout.addWidget(self._roots_count)

        self._recursive = QCheckBox("包含所有子文件夹")
        self._recursive.toggled.connect(self._refresh_filter_desc)
        left_layout.addWidget(self._recursive)
        self._skip_hidden = QCheckBox("跳过隐藏目录")
        self._skip_hidden.toggled.connect(self._refresh_filter_desc)
        left_layout.addWidget(self._skip_hidden)
        self._follow_links = QCheckBox("不跟随符号链接（推荐）")
        self._follow_links.toggled.connect(self._refresh_filter_desc)
        left_layout.addWidget(self._follow_links)

        left_layout.addStretch(1)
        scope_note = QLabel("扫描范围仅用于发现 HIP 文件。")
        scope_note.setObjectName("htHint")
        left_layout.addWidget(scope_note)

        # ---------------- 右栏：工程文件条件 ----------------
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(8, 0, 0, 0)
        right_layout.setSpacing(8)
        right_layout.addWidget(components.SectionHeader("工程文件条件"))
        cond_hint = QLabel("用真实文件元数据筛选工程；字段不会包含 HIP 内部资产信息。")
        cond_hint.setObjectName("htHint")
        cond_hint.setWordWrap(True)
        right_layout.addWidget(cond_hint)

        cond = QFrame()
        cond.setObjectName("htCard")
        cond_layout = QVBoxLayout(cond)
        cond_layout.setContentsMargins(12, 10, 12, 10)
        cond_layout.setSpacing(8)
        chead = QHBoxLayout()
        chead.setSpacing(8)
        ctitle = QLabel("文件匹配条件")
        ctitle.setObjectName("htCardTitle")
        chead.addWidget(ctitle)
        chead.addWidget(QLabel("条件逻辑"))
        self._logic = QComboBox()
        self._logic.addItem("全部满足 AND", "AND")
        self._logic.addItem("任一满足 OR", "OR")
        self._logic.currentIndexChanged.connect(self._refresh_filter_desc)
        chead.addWidget(self._logic)
        chead.addStretch()
        add_cond = QPushButton("＋ 添加条件")
        add_cond.clicked.connect(self._on_add_condition)
        chead.addWidget(add_cond)
        cond_layout.addLayout(chead)
        self._cond_layout = QVBoxLayout()
        self._cond_layout.setSpacing(6)
        cond_layout.addLayout(self._cond_layout)
        right_layout.addWidget(cond)

        group = QFrame()
        group.setObjectName("htCard")
        group_layout = QVBoxLayout(group)
        group_layout.setContentsMargins(12, 10, 12, 10)
        group_layout.setSpacing(8)
        gtitle = QLabel("结果分组与选取")
        gtitle.setObjectName("htCardTitle")
        group_layout.addWidget(gtitle)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("分组依据"))
        self._group_by = QComboBox()
        for key, label in _GROUP_LABELS.items():
            self._group_by.addItem(label, key)
        self._group_by.currentIndexChanged.connect(self._refresh_filter_desc)
        row.addWidget(self._group_by)
        row.addWidget(QLabel("排序字段"))
        self._sort_by = QComboBox()
        for key, label in _SORT_LABELS.items():
            self._sort_by.addItem(label, key)
        self._sort_by.currentIndexChanged.connect(self._refresh_filter_desc)
        row.addWidget(self._sort_by)
        row.addWidget(QLabel("方向"))
        self._sort_dir = QComboBox()
        self._sort_dir.addItem("降序（最新优先）", "desc")
        self._sort_dir.addItem("升序", "asc")
        self._sort_dir.currentIndexChanged.connect(self._refresh_filter_desc)
        row.addWidget(self._sort_dir)
        row.addStretch()
        group_layout.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("保留"))
        self._select_mode = QComboBox()
        for key, label in _SELECT_LABELS.items():
            self._select_mode.addItem(label, key)
        self._select_mode.currentIndexChanged.connect(
            self._refresh_filter_desc)
        row2.addWidget(self._select_mode)
        row2.addWidget(QLabel("数量"))
        self._count = QSpinBox()
        self._count.setRange(1, 100000)
        self._count.valueChanged.connect(self._refresh_filter_desc)
        row2.addWidget(self._count)
        row2.addStretch()
        group_layout.addLayout(row2)
        date_note = QLabel(
            "日期取文件修改时间；修改时间并列时按完整路径稳定排序。")
        date_note.setObjectName("htHint")
        group_layout.addWidget(date_note)
        right_layout.addWidget(group)

        desc = QFrame()
        desc.setObjectName("htCard")
        desc_layout = QVBoxLayout(desc)
        desc_layout.setContentsMargins(12, 10, 12, 10)
        desc_layout.setSpacing(6)
        dtitle = QLabel("筛选逻辑说明")
        dtitle.setObjectName("htCardTitle")
        desc_layout.addWidget(dtitle)
        self._filter_desc = QLabel("")
        self._filter_desc.setObjectName("htHint")
        self._filter_desc.setWordWrap(True)
        desc_layout.addWidget(self._filter_desc)
        right_layout.addWidget(desc)

        right_layout.addStretch(1)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self._scan_btn = components.PrimaryButton("扫描并查看结果")
        self._scan_btn.clicked.connect(self._on_scan)
        bottom.addWidget(self._scan_btn)
        clear_cond = QPushButton("清空条件")
        clear_cond.clicked.connect(self._on_clear_conditions)
        bottom.addWidget(clear_cond)
        bottom.addStretch()
        self._status = QLabel("")
        self._status.setObjectName("htHint")
        bottom.addWidget(self._status)
        right_layout.addLayout(bottom)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 8)
        splitter.setSizes([420, 820])
        root.addWidget(splitter, 1)

    def _reload_profiles(self, select_path=""):
        """刷新方案下拉（工程筛选方案独立于打包方案，存 Discovery_Profiles/）。"""
        self._profile_combo.blockSignals(True)
        self._profile_combo.clear()
        self._profile_combo.addItem("（未保存草稿）", "")
        target = 0
        for item in _discovery.list_config_profiles():
            self._profile_combo.addItem(item["name"], item["path"])
            if select_path and item["path"] == select_path:
                target = self._profile_combo.count() - 1
        self._profile_combo.setCurrentIndex(target)
        self._profile_combo.blockSignals(False)

    def _on_save_profile(self):
        """保存方案（SVG03）：结构化 dict 落一个 JSON，独立于打包方案。"""
        config = self.collect_config()
        problems = _discovery.validate_config(config)
        if problems:
            dialogs.warn(self, "保存方案", "\n".join(
                "· " + p for p in problems[:12]))
            return
        default_name = self._config.get("name") or "工程筛选方案"
        name, ok = dialogs.prompt_text(self, "保存方案", "方案名称",
                                       text=default_name)
        if not ok or not name.strip():
            return
        path, error = _discovery.save_config_profile(
            config, name=name.strip())
        if error:
            dialogs.warn(self, "保存方案", "保存失败：{}".format(error))
            return
        self._config = config
        self._config["name"] = name.strip()
        self._reload_profiles(select_path=path)
        self._project_pill.show()
        self._status.setText("已保存：{}".format(path))

    def _on_load_profile(self, *_args):
        """从下拉加载已存方案（重填整个配置窗）。"""
        path = self._profile_combo.currentData() or ""
        if not path:
            return
        data = _discovery.load_config_profile(path)
        if data is None:
            dialogs.warn(self, "加载方案", "方案文件缺失或损坏：{}".format(path))
            self._reload_profiles()
            return
        self._load_config(data)
        self._project_pill.show()
        self._status.setText(
            "已加载方案「{}」；修改后需重新扫描。".format(data.get("name", "")))

    def _load_config(self, config):
        """用配置结构重填整个配置窗（构造/加载方案共用；先清空既有状态）。"""
        self._config = copy.deepcopy(config) if config is not None \
            else _discovery.new_config()
        config = self._config
        # 清空既有行（加载方案覆盖当前草稿）
        self.set_roots([])
        for row in list(self._rows):
            self._remove_condition(row)
        self.set_roots(list(config.get("roots") or []))
        self._recursive.setChecked(bool(config.get("recursive", True)))
        self._skip_hidden.setChecked(bool(config.get("skip_hidden", False)))
        self._follow_links.setChecked(
            not bool(config.get("follow_symlinks", False)))
        conditions = config.get("conditions") or {}
        self._logic.setCurrentIndex(
            1 if conditions.get("logic") == "OR" else 0)
        for condition in conditions.get("conditions") or []:
            self._append_condition(condition)
        index = self._group_by.findData(
            config.get("group_by", _discovery.GROUP_BY_ROOT))
        self._group_by.setCurrentIndex(max(index, 0))
        index = self._sort_by.findData(
            config.get("sort_by", _discovery.SORT_MODIFIED))
        self._sort_by.setCurrentIndex(max(index, 0))
        self._sort_dir.setCurrentIndex(
            0 if config.get("sort_direction", "desc") == "desc" else 1)
        selection = config.get("selection") or {}
        index = self._select_mode.findData(
            selection.get("mode", _discovery.SELECT_TOP_N))
        self._select_mode.setCurrentIndex(max(index, 0))
        self._count.setValue(int(selection.get("count", 1) or 1))
        self._refresh_filter_desc()

    # ------------------------------------------------------------------
    # 根目录列表（每行带 × 删除，去重；SVG03）
    # ------------------------------------------------------------------
    def set_roots(self, paths):
        """重设根目录列表（测试与批量导入用）。"""
        self._roots = []
        self._roots_list.clear()
        for path in paths or []:
            self._add_root(path)

    def _add_root(self, path):
        path = str(path).strip()
        if not path:
            return False
        norm = os.path.normcase(os.path.normpath(path))
        for existing in self._roots:
            if os.path.normcase(os.path.normpath(existing)) == norm:
                return False
        self._roots.append(path)
        item = QListWidgetItem()
        item.setData(Qt.UserRole, path)
        item.setSizeHint(QSize(0, 28))
        self._roots_list.addItem(item)
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(8, 0, 4, 0)
        row_layout.setSpacing(4)
        label = QLabel(path)
        label.setStyleSheet("color: {};".format(theme.color("TEXT_2")))
        label.setToolTip(path)
        row_layout.addWidget(label, 1)
        remove = QPushButton("×")
        remove.setObjectName("htRowClose")
        remove.setFixedSize(22, 22)
        remove.setToolTip("移除该根目录")
        remove.clicked.connect(lambda _checked=False, it=item:
                               self._remove_root(it))
        row_layout.addWidget(remove)
        self._roots_list.setItemWidget(item, row)
        self._refresh_root_count()
        return True

    def _remove_root(self, item):
        path = item.data(Qt.UserRole)
        if path in self._roots:
            self._roots.remove(path)
        row_index = self._roots_list.row(item)
        if row_index >= 0:
            self._roots_list.takeItem(row_index)
        self._refresh_root_count()

    def _refresh_root_count(self):
        self._roots_count.setText("已添加 {} 个目录".format(len(self._roots)))
        self._refresh_filter_desc()

    def _on_add_folder(self):
        directory = QFileDialog.getExistingDirectory(self, "选择根目录")
        if directory:
            self._add_root(directory)

    def _on_paste_paths(self):
        text, ok = dialogs.prompt_text(
            self, "从列表粘贴路径", "每行一个根目录路径（支持多行粘贴）")
        if not ok or not text.strip():
            return
        for line in text.splitlines():
            self._add_root(line)

    def _on_clear_roots(self):
        self.set_roots([])
        self._refresh_filter_desc()

    # ------------------------------------------------------------------
    # 条件行
    # ------------------------------------------------------------------
    def _append_condition(self, condition):
        row = _ConditionRow(condition, self._remove_condition,
                            self._refresh_filter_desc)
        self._rows.append(row)
        self._cond_layout.addWidget(row)

    def _remove_condition(self, row):
        if row in self._rows:
            self._rows.remove(row)
            row.setParent(None)
            row.deleteLater()
            self._refresh_filter_desc()

    def _on_add_condition(self):
        self._config.setdefault("conditions", _discovery.new_config()[
            "conditions"])
        condition = {"id": "cond_" + os.urandom(6).hex(),
                     "field": "file_name", "op": "not_contains",
                     "value": "backup"}
        self._config["conditions"].setdefault("conditions", []).append(
            condition)
        self._append_condition(condition)
        self._refresh_filter_desc()

    def _on_clear_conditions(self):
        """清空条件（SVG03）：条件行清空，分组选取复位默认。"""
        for row in list(self._rows):
            self._remove_condition(row)
        self._config.setdefault("conditions", _discovery.new_config()[
            "conditions"])
        self._config["conditions"]["conditions"] = []
        self._logic.setCurrentIndex(0)
        self._group_by.setCurrentIndex(0)
        self._sort_by.setCurrentIndex(0)
        self._sort_dir.setCurrentIndex(0)
        self._select_mode.setCurrentIndex(0)
        self._count.setValue(1)
        self._refresh_filter_desc()
        self._status.setText("已清空匹配条件；根目录保留。")

    # ------------------------------------------------------------------
    def _refresh_filter_desc(self, *_args):
        """动态「筛选逻辑说明」（SVG03：按当前配置生成）。"""
        conditions = len(self._rows)
        logic_text = "全部满足" \
            if (self._logic.currentData() or "AND") == "AND" else "任一满足"
        cond_text = "文件条件 {} 条（{}）".format(conditions, logic_text) \
            if conditions else "无文件条件（不过滤）"
        group = self._group_by.currentData()
        if group == _discovery.GROUP_BY_ROOT:
            base = "每个输入根目录独立分组"
        elif group == _discovery.GROUP_BY_DIR:
            base = "按工程所在目录分别分组"
        else:
            base = "全部候选合并为一组"
        recursive = "递归扫描" if self._recursive.isChecked() \
            else "只扫当前层"
        text = "{}；{}找到符合条件的工程后，按{}{}排序，{}。".format(
            cond_text, recursive, self._sort_by.currentText(),
            self._sort_dir.currentText(), _keep_text(self.collect_config()))
        self._filter_desc.setText(text)

    # ------------------------------------------------------------------
    def collect_config(self):
        """把 UI 状态写回配置结构（结构是唯一来源）。"""
        config = dict(self._config)
        config["roots"] = list(self._roots)
        config["recursive"] = bool(self._recursive.isChecked())
        config["skip_hidden"] = bool(self._skip_hidden.isChecked())
        config["follow_symlinks"] = not bool(self._follow_links.isChecked())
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

    # ------------------------------------------------------------------
    # 后台扫描（GUI 主线程绝不阻塞；目录边界可取消）
    # ------------------------------------------------------------------
    def _on_scan(self):
        if self._scan_thread is not None:
            self._stop_event.set()
            self._status.setText("正在取消…")
            return
        config = self.collect_config()
        problems = _discovery.validate_config(config)
        if problems:
            dialogs.warn(self, "工程筛选规则", "\n".join(
                "· " + p for p in problems[:12]))
            return
        self._scanned_config = config
        self._stop_event = threading.Event()
        self._poll_queue = queue.Queue()

        def _worker():
            try:
                result = _discovery.scan(
                    config, should_cancel=self._stop_event.is_set)
                self._poll_queue.put(("done", result))
            except Exception as exc:      # 兜底：线程里绝不让异常逃逸
                log.debug("工程发现扫描异常: %s", exc)
                self._poll_queue.put(("error", str(exc)))

        self._scan_thread = threading.Thread(target=_worker, daemon=True)
        self._scan_thread.start()
        self._scan_btn.setText("停止扫描")
        self._status.setText("正在扫描…")
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._drain_scan)
        self._timer.start()

    def _drain_scan(self):
        while True:
            try:
                kind, payload = self._poll_queue.get_nowait()
            except queue.Empty:
                return
            self._finish_scan()
            if kind == "done":
                result = payload
                self._status.setText(
                    "发现 {} · 保留 {} · 未选中 {}{}".format(
                        result.discovered_count, result.selected_count,
                        result.unselected_count,
                        "（已取消，结果不完整）" if result.cancelled else ""))
                if self._on_scanned is not None:
                    self._on_scanned(self._scanned_config, result)
            else:
                self._status.setText("扫描失败")
                dialogs.warn(self, "工程筛选规则",
                             "扫描失败：{}".format(payload))
            return

    def _finish_scan(self):
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        self._scan_thread = None
        self._stop_event = None
        self._scan_btn.setText("扫描并查看结果")

    def is_close_deferred(self):
        """扫描运行中关窗：先取消（延迟关闭协议）。"""
        return self._scan_thread is not None

    def closeEvent(self, event):
        if self._scan_thread is not None and self._stop_event is not None:
            self._stop_event.set()
            event.ignore()
            self.hide()
            return
        super().closeEvent(event)


class DiscoveryResultWindow(components.BlankClickFocusMixin, QWidget):
    """工程筛选结果（真实文件系统扫描数据，SVG04）。"""

    def __init__(self, config, result, on_queued=None, parent=None):
        super().__init__(parent, Qt.Window)
        self.setObjectName("htWindow")
        components.apply_window_surface(self, qss_builder=_build_qss)
        # apply_window_surface 只登记重刷不应用初始 QSS（见其 docstring），
        # 构造时必须自己应用一次——漏了只剩 palette 暗底，控件全是默认色。
        self.setStyleSheet(_build_qss())
        fonts.apply(self)
        # 首开不落焦点到控件（与主窗口 2026-12-07 策略同源）：窗口自己
        # 持焦，激活时不抓 tab 序首控件，避免控件带着蓝焦点环亮相。
        self.setFocus()
        self.setWindowTitle("工程筛选结果")
        self.setMinimumSize(1000, 600)
        self.resize(1240, 720)

        self._config = config
        self._result = result
        self._on_queued = on_queued
        self._selected = set()
        self._scan_thread = None
        self._stop_event = None
        self._poll_queue = None
        self._timer = None
        self._filling = False
        self._build_ui()
        self._show_result()

    # ------------------------------------------------------------------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("工程筛选结果 · 真实扫描数据")
        title.setObjectName("htDialogTitle")
        title_col.addWidget(title)
        hint = QLabel("扫描结果来自文件系统；确认后可将选中工程加入批量打包队列。")
        hint.setObjectName("htHint")
        title_col.addWidget(hint)
        top.addLayout(title_col, 1)
        self._rescan_btn = QPushButton("重新扫描")
        self._rescan_btn.clicked.connect(self._on_rescan)
        top.addWidget(self._rescan_btn)
        self._badge = components.Pill("扫描完成", theme.color("SUCCESS_TEXT"))
        top.addWidget(self._badge)
        root.addLayout(top)

        summary = QFrame()
        summary.setObjectName("htCard")
        summary_layout = QVBoxLayout(summary)
        summary_layout.setContentsMargins(12, 10, 12, 10)
        summary_layout.setSpacing(8)
        srow = QHBoxLayout()
        srow.setSpacing(8)
        stitle = QLabel("扫描摘要")
        stitle.setObjectName("htCardTitle")
        srow.addWidget(stitle)
        self._echo = QLabel("")
        self._echo.setObjectName("htHint")
        srow.addWidget(self._echo, 1)
        summary_layout.addLayout(srow)
        self._warnings = QLabel("")
        self._warnings.setObjectName("htHint")
        self._warnings.setWordWrap(True)
        self._warnings.hide()
        summary_layout.addWidget(self._warnings)
        stats = QHBoxLayout()
        stats.setSpacing(8)
        self._card_discovered = components.StatCard("发现工程")
        self._card_selected = components.StatCard("筛选保留")
        self._card_unselected = components.StatCard("未选中")
        stats.addWidget(self._card_discovered, 1)
        stats.addWidget(self._card_selected, 1)
        stats.addWidget(self._card_unselected, 1)
        summary_layout.addLayout(stats)
        root.addWidget(summary)

        self._table = QTableWidget(0, 5, self)
        self._table.setHorizontalHeaderLabels(
            ["选择", "来源目录", "选中工程", "修改时间", "筛选原因"])
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QTableWidget.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        # H21 / PySide6 6.5 表头指针可能粘连成祖先类包装（见 ui/qtcompat）：
        # 取派生 API 前按 C++ 指针重包；失败只少列宽策略，窗口仍要能打开。
        header = qtcompat.rewrap(self._table.horizontalHeader(), QHeaderView)
        if hasattr(header, "setSectionResizeMode"):
            header.setSectionResizeMode(0, QHeaderView.Fixed)
            header.setSectionResizeMode(1, QHeaderView.Interactive)
            header.setSectionResizeMode(2, QHeaderView.Interactive)
            header.setSectionResizeMode(4, QHeaderView.Stretch)
        self._table.setColumnWidth(0, 48)
        self._table.setColumnWidth(1, 260)
        self._table.setColumnWidth(2, 220)
        self._table.setColumnWidth(3, 150)
        root.addWidget(self._table, 1)
        self._table.itemChanged.connect(self._on_item_changed)

        self._table_hint = QLabel("")
        self._table_hint.setObjectName("htHint")
        self._table_hint.hide()
        root.addWidget(self._table_hint)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        left_col = QVBoxLayout()
        left_col.setSpacing(0)
        self._count_label = QLabel("")
        self._count_label.setObjectName("htHint")
        left_col.addWidget(self._count_label)
        note = QLabel("可取消个别项目；此处的人工选择只作用于本次扫描结果，"
                      "不修改已保存的工程筛选规则。")
        note.setObjectName("htHint")
        note.setWordWrap(True)
        left_col.addWidget(note)
        bottom.addLayout(left_col, 1)
        back = QPushButton("返回修改规则")
        back.clicked.connect(self.close)
        bottom.addWidget(back)
        queue_btn = components.PrimaryButton("加入批量队列")
        queue_btn.clicked.connect(self._on_queue)
        bottom.addWidget(queue_btn)
        root.addLayout(bottom)

    # ------------------------------------------------------------------
    def _show_result(self):
        result = self._result
        if result.cancelled:
            self._badge.setText("扫描不完整")
            self._badge.setStyleSheet(components.pill_style(
                theme.color("WARNING_TEXT")))
        else:
            self._badge.setText("扫描完成")
            self._badge.setStyleSheet(components.pill_style(
                theme.color("SUCCESS_TEXT")))
        self._echo.setText(_echo_text(self._config))
        self._card_discovered.set_value(result.discovered_count)
        self._card_selected.set_value(result.selected_count)
        self._card_unselected.set_value(result.unselected_count)
        if result.warnings:
            self._warnings.setText("扫描警告 {} 条：{}".format(
                len(result.warnings),
                "；".join("{}（{}）".format(os.path.basename(p), r)
                          for p, r in result.warnings[:5])))
            self._warnings.show()
        else:
            self._warnings.hide()
        self._selected = set(range(len(result.selected)))
        self._fill_table()
        count = len(result.selected)
        if count > 10:
            self._table_hint.setText(
                "共 {} 个工程 · 列表可滚动查看".format(count))
            self._table_hint.show()
        else:
            self._table_hint.hide()
        self._update_count()

    def _reason_text(self):
        mode = (self._config.get("selection") or {}).get(
            "mode", _discovery.SELECT_TOP_N)
        if mode == _discovery.SELECT_ALL:
            return "命中筛选条件"
        if mode == _discovery.SELECT_GLOBAL_TOP_N:
            return "全局排序保留"
        return "该目录最新"

    def _fill_table(self):
        self._filling = True
        try:
            rows = self._result.selected
            self._table.setRowCount(len(rows))
            reason = self._reason_text()
            for row, candidate in enumerate(rows):
                check = QTableWidgetItem("")
                check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                check.setCheckState(Qt.Checked
                                    if row in self._selected
                                    else Qt.Unchecked)
                self._table.setItem(row, 0, check)
                self._table.setItem(row, 1, QTableWidgetItem(
                    candidate.root_path))
                self._table.setItem(row, 2, QTableWidgetItem(
                    candidate.file_name))
                self._table.setItem(row, 3, QTableWidgetItem(
                    time.strftime("%Y-%m-%d %H:%M",
                                  time.localtime(candidate.modified_time))))
                self._table.setItem(row, 4, QTableWidgetItem(reason))
        finally:
            self._filling = False

    def _on_item_changed(self, item):
        if self._filling or item.column() != 0:
            return
        row = item.row()
        if item.checkState() == Qt.Checked:
            self._selected.add(row)
        else:
            self._selected.discard(row)
        self._update_count()

    def _update_count(self):
        self._count_label.setText("已选择 {} 个工程".format(len(self._selected)))

    # ------------------------------------------------------------------
    # 重新扫描（后台线程；同配置重跑，结果就刷新）
    # ------------------------------------------------------------------
    def _on_rescan(self):
        if self._scan_thread is not None:
            self._stop_event.set()
            return
        self._stop_event = threading.Event()
        self._poll_queue = queue.Queue()

        def _worker():
            try:
                result = _discovery.scan(
                    self._config, should_cancel=self._stop_event.is_set)
                self._poll_queue.put(("done", result))
            except Exception as exc:
                log.debug("工程发现重扫异常: %s", exc)
                self._poll_queue.put(("error", str(exc)))

        self._scan_thread = threading.Thread(target=_worker, daemon=True)
        self._scan_thread.start()
        self._rescan_btn.setText("停止扫描")
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._drain_rescan)
        self._timer.start()

    def _drain_rescan(self):
        while True:
            try:
                kind, payload = self._poll_queue.get_nowait()
            except queue.Empty:
                return
            if self._timer is not None:
                self._timer.stop()
                self._timer = None
            self._scan_thread = None
            self._stop_event = None
            self._rescan_btn.setText("重新扫描")
            if kind == "done":
                self._result = payload
                self._show_result()
            else:
                dialogs.warn(self, "重新扫描", "扫描失败：{}".format(payload))
            return

    def is_close_deferred(self):
        return self._scan_thread is not None

    def closeEvent(self, event):
        if self._scan_thread is not None and self._stop_event is not None:
            self._stop_event.set()
            event.ignore()
            self.hide()
            return
        super().closeEvent(event)

    # ------------------------------------------------------------------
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
        # 回到批量打包并关闭工程筛选两个窗口（2026-12-12 用户拍板）：入队
        # 即完成筛选使命——批量窗口由 on_queued 回调弹到前台，规则窗口
        # （本窗口的打开者，登记 id = TOOL_ID）随之关闭，结果窗口自关。
        from houtools.ui import window_manager
        window_manager.close_window(TOOL_ID)
        self.close()


def create_page_widget(parent=None):
    """window_manager 工厂用：新建配置窗口。"""
    return DiscoveryConfigWindow(parent=parent)
