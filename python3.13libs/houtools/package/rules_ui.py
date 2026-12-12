"""资产规则编辑器：筛选规则 + 行为规则 + 模拟验证（设计文档 §4 / §5 / §11）。

独立配置窗口（经 ``window_manager.open_window`` 单例），不承担真实资产列表
——真实资产在单工程主面板。

**左右分栏**（SVG02）：左栏 = 规则配置（方案信息 / 纳入规则组 / 排除规则组 /
行为规则 / 规则说明，可滚动，底部「验证规则 · 重置模拟结果」）；右栏 = 规则
效果模拟预览（数字卡片 + 模拟结果表格 + 验证状态徽章，固定内置样本集）。

验证状态按方案指纹比对（``profile.fingerprint``）：规则改动后徽章转
「已过期」，需重新验证。模拟数据持续显示「模拟数据」徽章——只验证判定
逻辑，不预测真实工程数量或容量。

规则以结构化 JSON 为唯一来源（``profile.py``），UI 只编辑结构，不把控件
状态当唯一来源。规则 ID 稳定，报告按 ID 说明命中规则。

样式走 ``ui/theme.py`` token + ``ui/qss.py``，**不写裸 hex**。
"""

from __future__ import annotations

import copy

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPushButton, QScrollArea, QSpinBox, QSplitter, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from houtools.core.log import get_logger
from houtools.package import behavior as _behavior
from houtools.package import profile as _profile
from houtools.package import rules as _rules
from houtools.ui import components, dialogs, fonts, qss, qtcompat, theme

log = get_logger("package.rules_ui")

TOOL_ID = "package_rules_editor"

# 运算符显示名（按类型分组，UI 只列该字段支持的）
_OP_LABELS = {
    "eq": "等于", "neq": "不等于", "in": "属于", "not_in": "不属于",
    "contains": "包含", "not_contains": "不包含",
    "starts_with": "开头为", "ends_with": "结尾为",
    "not_ends_with": "结尾不为",
    "gt": "大于", "gte": "大于等于", "lt": "小于", "lte": "小于等于",
    "between": "介于", "is": "是", "is_not": "否",
}

# 体积字段用 MB 作单位（内部仍存字节）
_SIZE_FIELDS = ("size_bytes",)
_MB = 1024 * 1024

_DECISION_LABELS = {"include": "纳入", "exclude": "排除", "anomaly": "异常"}
_DECISION_COLORS = {
    "include": "SUCCESS_TEXT",
    "exclude": "TEXT_3",
    "anomaly": "ERROR_TEXT",
}


def _field_label(name):
    spec = _rules.FIELDS.get(name) or {}
    return spec.get("label", name)


def _enum_label(field, value):
    """枚举键 → 中文显示标签（未注册的键原样返回）。"""
    spec = _rules.FIELDS.get(field) or {}
    return (spec.get("choice_labels") or {}).get(value, value)


def _coerce_num(value):
    """异型存储值 → int（转不动落 0）。

    条件值可能来自字段切换的残留（字符串字段切到数字字段）或手改的方案
    JSON（between 写成字符串对）——数字分支一律先收敛，不让编辑器崩。
    """
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, (list, tuple)):
        return _coerce_num(value[0]) if value else 0
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return 0


def _op_label(op):
    return _OP_LABELS.get(op, op)


class _ConditionRow(QWidget):
    """一行条件：字段 / 运算符 / 值 / 删除。"""

    def __init__(self, condition, on_remove, on_changed=None, parent=None):
        super().__init__(parent)
        self._condition = condition
        self._on_remove = on_remove
        self._on_changed = on_changed
        self._loading = True          # 重建控件期间不触发脏标记
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self._field = QComboBox()
        for name in _rules.FIELD_NAMES:
            self._field.addItem(_field_label(name), name)
        index = self._field.findData(condition.get("field", "category"))
        self._field.setCurrentIndex(max(index, 0))
        self._field.currentIndexChanged.connect(self._on_field_changed)
        layout.addWidget(self._field)

        self._op = QComboBox()
        layout.addWidget(self._op)

        self._value = QWidget()
        self._value_layout = QHBoxLayout(self._value)
        self._value_layout.setContentsMargins(0, 0, 0, 0)
        self._value_layout.setSpacing(4)
        layout.addWidget(self._value, 1)

        self._remove = QPushButton("×")
        self._remove.setObjectName("htRowClose")
        self._remove.setFixedWidth(26)
        self._remove.setToolTip("删除条件")
        self._remove.clicked.connect(lambda: self._on_remove(self))
        layout.addWidget(self._remove)

        self._rebuild_op()
        self._rebuild_value()
        self._loading = False

    def _mark_changed(self, *_args):
        if not self._loading and self._on_changed is not None:
            self._on_changed()

    def _on_field_changed(self, *_args):
        self._rebuild_op()
        self._rebuild_value()
        self._mark_changed()

    def _rebuild_op(self):
        name = self._field.currentData()
        spec = _rules.FIELDS.get(name) or {}
        current = self._condition.get("op", "")
        self._op.blockSignals(True)
        self._op.clear()
        for op in spec.get("ops", ()):
            self._op.addItem(_op_label(op), op)
        index = self._op.findData(current)
        self._op.setCurrentIndex(index if index >= 0 else 0)
        self._op.blockSignals(False)
        self._condition["op"] = self._op.currentData() or ""

    def _clear_value(self):
        while self._value_layout.count():
            item = self._value_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _rebuild_value(self):
        self._clear_value()
        name = self._field.currentData()
        spec = _rules.FIELDS.get(name) or {}
        kind = spec.get("type", "string")
        op = self._op.currentData() or self._condition.get("op", "")
        value = self._condition.get("value")

        if kind == "enum":
            widget = QComboBox()
            choices = spec.get("choices", ())
            labels = spec.get("choice_labels") or {}
            if op in ("in", "not_in"):
                widget.setEditable(True)
                widget.setToolTip("多个值用逗号分隔；可用值：{}".format(
                    "、".join(labels.get(choice, choice)
                              for choice in choices)))
                values = value if isinstance(value, (list, tuple)) \
                    else (value or [])
                widget.setEditText(", ".join(
                    labels.get(v, str(v)) for v in values))
            else:
                for choice in choices:
                    widget.addItem(labels.get(choice, choice), choice)
                index = widget.findData(value)
                if index < 0 and value:
                    # 手改 JSON 的未知值原样保留展示（校验层会报），不静默改写
                    widget.addItem("{}（未注册）".format(value), value)
                    index = widget.count() - 1
                widget.setCurrentIndex(index if index >= 0 else 0)
            widget.currentIndexChanged.connect(self._mark_changed)
            widget.editTextChanged.connect(self._mark_changed)
            self._value_layout.addWidget(widget, 1)
            self._value_widget = widget
        elif kind == "bool":
            widget = QComboBox()
            widget.addItem("是", True)
            widget.addItem("否", False)
            widget.setCurrentIndex(0 if value else 1)
            widget.currentIndexChanged.connect(self._mark_changed)
            self._value_layout.addWidget(widget, 1)
            self._value_widget = widget
        elif kind == "number":
            if op == "between":
                low = QSpinBox()
                high = QSpinBox()
                for box in (low, high):
                    box.setRange(0, 2_000_000_000)
                    box.setSingleStep(1)
                scale = _MB if name in _SIZE_FIELDS else 1
                pair = value if isinstance(value, (list, tuple)) and \
                    len(value) == 2 else (0, 0)
                low.setValue(int(_coerce_num(pair[0]) / scale))
                high.setValue(int(_coerce_num(pair[1]) / scale))
                for box in (low, high):
                    box.valueChanged.connect(self._mark_changed)
                self._value_layout.addWidget(low)
                self._value_layout.addWidget(QLabel("~"))
                self._value_layout.addWidget(high)
                self._value_widget = (low, high)
                self._value_scale = scale
            else:
                box = QSpinBox()
                box.setRange(0, 2_000_000_000)
                scale = _MB if name in _SIZE_FIELDS else 1
                box.setValue(int(_coerce_num(value) / scale))
                if name in _SIZE_FIELDS:
                    box.setSuffix(" MB")
                box.valueChanged.connect(self._mark_changed)
                self._value_layout.addWidget(box, 1)
                self._value_widget = box
                self._value_scale = scale
        else:
            widget = QLineEdit()
            if op in ("in", "not_in"):
                widget.setText(", ".join(str(v) for v in (value or [])))
                widget.setToolTip("多个值用逗号分隔")
            else:
                widget.setText(str(value or ""))
            widget.textChanged.connect(self._mark_changed)
            self._value_layout.addWidget(widget, 1)
            self._value_widget = widget

    def collect(self):
        """把控件状态写回条件结构（结构是唯一来源）。"""
        self._condition["field"] = self._field.currentData()
        self._condition["op"] = self._op.currentData() or ""
        name = self._condition["field"]
        spec = _rules.FIELDS.get(name) or {}
        kind = spec.get("type", "string")
        op = self._condition["op"]
        widget = getattr(self, "_value_widget", None)

        if kind == "enum":
            if op in ("in", "not_in"):
                text = widget.currentText() if widget.isEditable() \
                    else widget.currentData()
                # 中文标签输入归一化回键（存储/校验只认键）；未知值原样保留
                by_label = {label: key
                            for key, label in
                            (spec.get("choice_labels") or {}).items()}
                self._condition["value"] = [
                    by_label.get(part.strip(), part.strip())
                    for part in str(text).split(",") if part.strip()]
            else:
                self._condition["value"] = widget.currentData()
        elif kind == "bool":
            self._condition["value"] = bool(widget.currentData())
        elif kind == "number":
            scale = getattr(self, "_value_scale", 1)
            if op == "between":
                low, high = widget
                self._condition["value"] = [low.value() * scale,
                                            high.value() * scale]
            else:
                self._condition["value"] = widget.value() * scale
        else:
            text = widget.text()
            if op in ("in", "not_in"):
                self._condition["value"] = [
                    part.strip() for part in text.split(",")
                    if part.strip()]
            else:
                self._condition["value"] = text
        return self._condition


class _GroupBox(QFrame):
    """一个条件组：逻辑 + 条件行 + 分支。"""

    def __init__(self, group, on_remove=None, depth=0, on_changed=None,
                 parent=None):
        super().__init__(parent)
        self._group = group
        self._on_remove = on_remove
        self._depth = depth
        self._on_changed = on_changed
        self._loading = True
        self._rows = []
        self._branches = []
        self.setObjectName("htRuleGroup")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        self._enabled = QComboBox()
        self._enabled.addItem("启用", True)
        self._enabled.addItem("停用", False)
        self._enabled.setCurrentIndex(0 if group.get("enabled", True) else 1)
        self._enabled.currentIndexChanged.connect(self._mark_changed)
        head.addWidget(self._enabled)

        head.addWidget(QLabel("组内逻辑"))
        self._logic = QComboBox()
        self._logic.addItem("全部满足 AND", "AND")
        self._logic.addItem("任一满足 OR", "OR")
        logic = (group.get("logic") or "AND").upper()
        self._logic.setCurrentIndex(1 if logic == "OR" else 0)
        self._logic.currentIndexChanged.connect(self._mark_changed)
        head.addWidget(self._logic)

        add_cond = QPushButton("＋ 添加条件")
        add_cond.clicked.connect(self._add_condition)
        head.addWidget(add_cond)

        if depth < _rules.MAX_NESTING:
            add_branch = QPushButton("＋ 条件分支")
            add_branch.clicked.connect(self._add_branch)
            head.addWidget(add_branch)

        head.addStretch(1)
        if on_remove is not None:
            remove = QPushButton("删除组")
            remove.clicked.connect(lambda: on_remove(self))
            head.addWidget(remove)
        layout.addLayout(head)

        self._rows_layout = QVBoxLayout()
        self._rows_layout.setSpacing(6)
        layout.addLayout(self._rows_layout)

        self._branches_layout = QVBoxLayout()
        self._branches_layout.setSpacing(8)
        layout.addLayout(self._branches_layout)

        for condition in group.get("conditions") or []:
            self._append_row(condition)
        for branch in group.get("branches") or []:
            self._append_branch(branch)
        self._loading = False

    def _mark_changed(self, *_args):
        if not self._loading and self._on_changed is not None:
            self._on_changed()

    def _append_row(self, condition):
        row = _ConditionRow(condition, self._remove_row, self._mark_changed)
        self._rows.append(row)
        self._rows_layout.addWidget(row)

    def _remove_row(self, row):
        if row in self._rows:
            self._rows.remove(row)
            row.setParent(None)
            row.deleteLater()
            self._mark_changed()

    def _add_condition(self):
        self._group.setdefault("conditions", [])
        condition = _profile.new_condition("category", "eq", "cache")
        self._group["conditions"].append(condition)
        self._append_row(condition)
        self._mark_changed()

    def _append_branch(self, branch):
        box = _GroupBox(branch, self._remove_branch, self._depth + 1,
                        self._mark_changed)
        self._branches.append(box)
        self._branches_layout.addWidget(box)

    def _remove_branch(self, box):
        if box in self._branches:
            self._branches.remove(box)
            box.setParent(None)
            box.deleteLater()
            self._mark_changed()

    def _add_branch(self):
        self._group.setdefault("branches", [])
        branch = _profile.new_group("OR")
        self._group["branches"].append(branch)
        self._append_branch(branch)
        self._mark_changed()

    def collect(self):
        """把控件状态写回组结构（递归）。"""
        self._group["enabled"] = bool(self._enabled.currentData())
        self._group["logic"] = self._logic.currentData()
        # 条件行顺序即规则顺序：按 UI 顺序重写 conditions
        self._group["conditions"] = [row.collect() for row in self._rows]
        self._group["branches"] = [box.collect() for box in self._branches]
        return self._group


class _BehaviorRow(QFrame):
    """一条行为规则：行为（做什么）+ 谁执行（条件组）。"""

    def __init__(self, rule, on_remove, on_changed=None, parent=None):
        super().__init__(parent)
        self._rule = rule
        self._on_changed = on_changed
        self._loading = True
        self.setObjectName("htBehaviorRow")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        self._enabled = QComboBox()
        self._enabled.addItem("启用", True)
        self._enabled.addItem("停用", False)
        self._enabled.setCurrentIndex(0 if rule.get("enabled", True) else 1)
        self._enabled.currentIndexChanged.connect(self._mark_changed)
        head.addWidget(self._enabled)

        head.addWidget(QLabel("行为"))
        self._action = QComboBox()
        for action in _behavior.ACTION_TYPES:
            self._action.addItem(
                _behavior.ACTION_LABELS.get(action, action), action)
        index = self._action.findData(
            (rule.get("action") or {}).get("type", "frames"))
        self._action.setCurrentIndex(max(index, 0))
        self._action.currentIndexChanged.connect(self._on_action_changed)
        head.addWidget(self._action)

        self._params = QWidget()
        self._params_layout = QHBoxLayout(self._params)
        self._params_layout.setContentsMargins(0, 0, 0, 0)
        self._params_layout.setSpacing(4)
        head.addWidget(self._params)

        head.addStretch(1)
        remove = QPushButton("删除行为")
        remove.clicked.connect(lambda: on_remove(self))
        head.addWidget(remove)
        layout.addLayout(head)

        self._name = QLineEdit(rule.get("name", ""))
        self._name.setPlaceholderText(
            "行为名称（写进报告）；条件全部满足才执行，命中打包方案是总前置条件")
        self._name.textChanged.connect(self._mark_changed)
        layout.addWidget(self._name)

        self._who = _GroupBox(rule.get("who") or _profile.new_group("AND"),
                              None, 0, self._mark_changed)
        layout.addWidget(self._who)

        self._rebuild_params()
        self._loading = False

    def _mark_changed(self, *_args):
        if not self._loading and self._on_changed is not None:
            self._on_changed()

    def _on_action_changed(self, *_args):
        self._rebuild_params()
        self._mark_changed()

    def _rebuild_params(self, *_args):
        while self._params_layout.count():
            item = self._params_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        action = self._rule.setdefault("action", {})
        kind = self._action.currentData()
        action["type"] = kind
        self._param_widgets = {}
        if kind == "frames":
            box = QLineEdit(", ".join(
                str(v) for v in (action.get("frames") or [])))
            box.setPlaceholderText("帧号，逗号分隔")
            box.setFixedWidth(160)
            box.textChanged.connect(self._mark_changed)
            self._params_layout.addWidget(QLabel("帧号"))
            self._params_layout.addWidget(box)
            self._param_widgets["frames"] = box
        elif kind == "every_n":
            spin = QSpinBox()
            spin.setRange(1, 100000)
            spin.setValue(int(action.get("n", 1) or 1))
            offset = QSpinBox()
            offset.setRange(0, 100000)
            offset.setValue(int(action.get("offset", 0) or 0))
            for box in (spin, offset):
                box.valueChanged.connect(self._mark_changed)
            self._params_layout.addWidget(QLabel("每"))
            self._params_layout.addWidget(spin)
            self._params_layout.addWidget(QLabel("帧取一帧，偏移"))
            self._params_layout.addWidget(offset)
            self._param_widgets["n"] = spin
            self._param_widgets["offset"] = offset
        elif kind == "frame_range":
            low = QSpinBox()
            low.setRange(-1000000, 1000000)
            low.setValue(int(action.get("start", 0) or 0))
            high = QSpinBox()
            high.setRange(-1000000, 1000000)
            high.setValue(int(action.get("end", 0) or 0))
            for box in (low, high):
                box.valueChanged.connect(self._mark_changed)
            self._params_layout.addWidget(QLabel("从"))
            self._params_layout.addWidget(low)
            self._params_layout.addWidget(QLabel("到"))
            self._params_layout.addWidget(high)
            self._param_widgets["start"] = low
            self._param_widgets["end"] = high

    def collect(self):
        self._rule["enabled"] = bool(self._enabled.currentData())
        self._rule["name"] = self._name.text()
        action = self._rule.setdefault("action", {})
        action["type"] = self._action.currentData()
        for key, widget in getattr(self, "_param_widgets", {}).items():
            if isinstance(widget, QSpinBox):
                action[key] = widget.value()
            elif key == "frames":
                action["frames"] = [
                    int(part.strip()) for part in widget.text().split(",")
                    if part.strip().lstrip("-").isdigit()]
        self._rule["who"] = self._who.collect()
        return self._rule


def _build_qss():
    """窗口 QSS = 基础表 + 配置面板公共片段 + 表格片段（Reload 后运行时解析）。

    基础表不含 QTableWidget 样式（那是可选的 table_qss）——模拟预览表
    不加就是白底，与整窗主题脱节。
    """
    return qss.window_qss(qss.panel_qss() + qss.table_qss())


class RulesEditorWindow(components.BlankClickFocusMixin, QWidget):
    """资产规则编辑器（独立配置窗口，左右分栏）。"""

    def __init__(self, profile=None, on_saved=None, parent=None):
        super().__init__(parent, Qt.Window)
        self.setObjectName("htWindow")
        components.apply_window_surface(self, qss_builder=_build_qss)
        # apply_window_surface 只登记重刷不应用初始 QSS（见其 docstring），
        # 构造时必须自己应用一次——漏了只剩 palette 暗底，控件全是默认色。
        self.setStyleSheet(_build_qss())
        fonts.apply(self)
        # 首开不落焦点到控件（与主窗口 2026-12-07 策略同源）：show 前
        # 窗口自己持焦，激活时不会抓 tab 序首控件——否则「保存方案」
        # 主按钮带着蓝焦点环亮相，像警示态。
        self.setFocus()
        self.setWindowTitle("资产打包规则")
        self.setMinimumSize(1040, 640)
        self.resize(1280, 800)

        self._profile = copy.deepcopy(profile) if profile is not None \
            else _profile.new_profile()
        self._on_saved = on_saved
        self._include_boxes = []
        self._exclude_boxes = []
        self._behavior_rows = []
        # 已验证的规则指纹；None = 未验证（本会话未跑过模拟）。规则改动后
        # 与当前指纹不一致 → 徽章转「已过期」（SVG02：修改规则后已有模拟
        # 结果标记为过期）。
        self._sim_fingerprint = None
        self._build_ui()
        self._refresh_state_badge()

    # ------------------------------------------------------------------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        # 顶栏：标题 + 保存方案
        top = QHBoxLayout()
        top.setSpacing(8)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("资产打包规则 · 条件配置与模拟验证")
        title.setObjectName("htDialogTitle")
        title_col.addWidget(title)
        hint = QLabel(
            "虚拟样本只用于验证规则逻辑；不代表当前 HIP 中真实存在的文件。")
        hint.setObjectName("htHint")
        title_col.addWidget(hint)
        top.addLayout(title_col, 1)
        save = components.PrimaryButton("保存方案")
        save.clicked.connect(self._on_save)
        top.addWidget(save)
        root.addLayout(top)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ---------------- 左栏：规则配置 ----------------
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 6, 0)
        left_layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(components.SectionHeader("规则配置"))
        head.addWidget(components.Pill("条件模式", theme.color("INFO")))
        left_layout.addLayout(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(10)

        # 方案信息
        info = QFrame()
        info.setObjectName("htCard")
        info_layout = QHBoxLayout(info)
        info_layout.setContentsMargins(12, 10, 12, 10)
        info_layout.setSpacing(8)
        info_layout.addWidget(QLabel("方案名称"))
        self._name = QLineEdit(self._profile.get("name", ""))
        info_layout.addWidget(self._name, 1)
        info_layout.addWidget(QLabel("未匹配资源"))
        self._default = QComboBox()
        self._default.addItem("默认排除", "exclude")
        self._default.addItem("默认纳入", "include")
        self._default.setCurrentIndex(
            0 if self._profile.get("default_unmatched_action",
                                   "exclude") == "exclude" else 1)
        self._default.currentIndexChanged.connect(self._mark_dirty)
        info_layout.addWidget(self._default)
        body_layout.addWidget(info)

        # 纳入 / 排除规则组
        for key, title, store, badge in (
                ("include_rules", "纳入规则组", self._include_boxes, None),
                ("exclude_rules", "排除规则组", self._exclude_boxes,
                 "排除优先")):
            section = QFrame()
            section.setObjectName("htCard")
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(12, 10, 12, 10)
            section_layout.setSpacing(8)
            head_row = QHBoxLayout()
            head_row.setSpacing(8)
            title_label = QLabel(title)
            title_label.setObjectName("htCardTitle")
            head_row.addWidget(title_label)
            if badge:
                head_row.addWidget(components.Pill(
                    badge, theme.color("WARNING")))
            head_row.addStretch(1)
            add = QPushButton("＋ 添加规则组")
            add.clicked.connect(
                lambda _checked=False, k=key, s=store: self._add_group(k, s))
            head_row.addWidget(add)
            section_layout.addLayout(head_row)
            holder = QVBoxLayout()
            holder.setSpacing(8)
            section_layout.addLayout(holder)
            body_layout.addWidget(section)
            setattr(self, "_{}_layout".format(key), holder)
            for group in self._profile.get(key) or []:
                box = _GroupBox(group,
                                lambda b, s=store: self._remove_group(s, b),
                                0, self._mark_dirty)
                store.append(box)
                holder.addWidget(box)

        # 行为规则
        bsection = QFrame()
        bsection.setObjectName("htCard")
        bsection_layout = QVBoxLayout(bsection)
        bsection_layout.setContentsMargins(12, 10, 12, 10)
        bsection_layout.setSpacing(8)
        bhead = QHBoxLayout()
        bhead.setSpacing(8)
        btitle = QLabel("行为规则")
        btitle.setObjectName("htCardTitle")
        bhead.addWidget(btitle)
        bhead.addWidget(components.Pill("只作用复制侧 · 取并集",
                                        theme.color("INFO")))
        bhead.addStretch(1)
        badd = QPushButton("＋ 添加行为")
        badd.clicked.connect(self._add_behavior)
        bhead.addWidget(badd)
        bsection_layout.addLayout(bhead)
        bnote = QLabel("逐条执行；未命中任何行为规则的资产默认全部打包。")
        bnote.setObjectName("htHint")
        bnote.setWordWrap(True)
        bsection_layout.addWidget(bnote)
        self._behavior_layout = QVBoxLayout()
        self._behavior_layout.setSpacing(8)
        bsection_layout.addLayout(self._behavior_layout)
        body_layout.addWidget(bsection)
        for rule in self._profile.get("behavior_rules") or []:
            row = _BehaviorRow(rule, self._remove_behavior, self._mark_dirty)
            self._behavior_rows.append(row)
            self._behavior_layout.addWidget(row)

        # 规则说明
        notes = QFrame()
        notes.setObjectName("htCard")
        notes_layout = QVBoxLayout(notes)
        notes_layout.setContentsMargins(12, 10, 12, 10)
        notes_layout.setSpacing(6)
        ntitle = QLabel("规则说明")
        ntitle.setObjectName("htCardTitle")
        notes_layout.addWidget(ntitle)
        for line in (
                "• 规则组可以启用 / 停用；支持 AND、OR 与条件分支。",
                "• 排除规则优先于纳入规则；未命中纳入规则的资产按"
                "「未匹配策略」处理。",
                "• 行为规则只作用在复制侧，参数改写不受影响；"
                "多条行为取并集，重复文件跳过。",
                "• 资产规则字段来自扫描器注册的资源属性，"
                "不允许跨数据域引用。"):
            note_label = QLabel(line)
            note_label.setObjectName("htHint")
            note_label.setWordWrap(True)
            notes_layout.addWidget(note_label)
        expiry = QLabel("修改规则后，已有模拟结果标记为过期；需重新验证。")
        expiry.setObjectName("htHint")
        expiry.setWordWrap(True)
        notes_layout.addWidget(expiry)
        body_layout.addWidget(notes)

        body_layout.addStretch(1)
        scroll.setWidget(body)
        left_layout.addWidget(scroll, 1)

        # 左栏底部按钮
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self._sim_btn = QPushButton("验证规则")
        self._sim_btn.clicked.connect(self._on_simulate)
        buttons.addWidget(self._sim_btn)
        self._reset_btn = QPushButton("重置模拟结果")
        self._reset_btn.clicked.connect(self._on_reset_sim)
        buttons.addWidget(self._reset_btn)
        buttons.addStretch(1)
        self._status = QLabel("")
        self._status.setObjectName("htHint")
        buttons.addWidget(self._status)
        left_layout.addLayout(buttons)

        # ---------------- 右栏：模拟预览 ----------------
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(8)

        sim_head = QHBoxLayout()
        sim_head.setSpacing(8)
        sim_head.addWidget(components.SectionHeader("规则效果模拟预览"))
        sim_head.addStretch(1)
        self._data_badge = components.Pill("模拟数据", theme.color("WARNING"))
        sim_head.addWidget(self._data_badge)
        self._state_badge = components.Pill("待验证")
        sim_head.addWidget(self._state_badge)
        right_layout.addLayout(sim_head)

        sim_note = QLabel(
            "固定内置样本集 · 仅验证判定逻辑，不预测真实工程数量或容量。")
        sim_note.setObjectName("htHint")
        sim_note.setWordWrap(True)
        right_layout.addWidget(sim_note)

        stats = QHBoxLayout()
        stats.setSpacing(8)
        self._card_total = components.StatCard("样本总数", "—")
        self._card_included = components.StatCard("模拟纳入", "—")
        self._card_excluded = components.StatCard("模拟排除", "—")
        stats.addWidget(self._card_total, 1)
        stats.addWidget(self._card_included, 1)
        stats.addWidget(self._card_excluded, 1)
        right_layout.addLayout(stats)

        self._sim_table = QTableWidget(0, 4, self)
        self._sim_table.setHorizontalHeaderLabels(
            ["模拟资产", "分类", "判定原因", "结果"])
        self._sim_table.verticalHeader().setVisible(False)
        self._sim_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self._sim_table.setAlternatingRowColors(True)
        # H21 / PySide6 6.5 表头指针可能粘连成祖先类包装（见 ui/qtcompat）：
        # 取派生 API 前按 C++ 指针重包；失败只少列宽策略，窗口仍要能打开。
        header = qtcompat.rewrap(self._sim_table.horizontalHeader(), QHeaderView)
        if hasattr(header, "setSectionResizeMode"):
            header.setSectionResizeMode(0, QHeaderView.Interactive)
            header.setSectionResizeMode(1, QHeaderView.Interactive)
            header.setSectionResizeMode(2, QHeaderView.Stretch)
            header.setSectionResizeMode(3, QHeaderView.Fixed)
        self._sim_table.setColumnWidth(0, 190)
        self._sim_table.setColumnWidth(1, 110)
        self._sim_table.setColumnWidth(3, 64)
        right_layout.addWidget(self._sim_table, 1)

        sim_foot = QLabel(
            "注意：样本是工具维护的代表性虚拟资产；不同资源分类需覆盖典型"
            "属性和边界情况。样本判定与真实资产走同一套规则引擎。")
        sim_foot.setObjectName("htHint")
        sim_foot.setWordWrap(True)
        right_layout.addWidget(sim_foot)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 11)
        splitter.setStretchFactor(1, 9)
        splitter.setSizes([700, 560])
        root.addWidget(splitter, 1)

    # ------------------------------------------------------------------
    def _mark_dirty(self, *_args):
        """规则改动：已验证的模拟结果标记过期（徽章转「已过期」）。"""
        self._refresh_state_badge()

    def _refresh_state_badge(self):
        """验证状态徽章：待验证 / 已验证（指纹一致）/ 已过期（规则改动）。"""
        if self._sim_fingerprint is None:
            self._state_badge.setText("待验证")
            self._state_badge.setStyleSheet(components.pill_style())
        elif self._sim_fingerprint == _profile.fingerprint(
                self.collect_profile()):
            self._state_badge.setText("已验证")
            self._state_badge.setStyleSheet(components.pill_style(
                theme.color("SUCCESS_TEXT")))
        else:
            self._state_badge.setText("已过期")
            self._state_badge.setStyleSheet(components.pill_style(
                theme.color("WARNING_TEXT")))

    def _add_group(self, key, store):
        self._profile.setdefault(key, [])
        group = _profile.new_group("AND")
        self._profile[key].append(group)
        box = _GroupBox(group, lambda b, s=store: self._remove_group(s, b),
                        0, self._mark_dirty)
        store.append(box)
        getattr(self, "_{}_layout".format(key)).addWidget(box)
        self._mark_dirty()

    def _remove_group(self, store, box):
        if box in store:
            store.remove(box)
            box.setParent(None)
            box.deleteLater()
            self._mark_dirty()

    def _add_behavior(self):
        self._profile.setdefault("behavior_rules", [])
        rule = _profile.new_behavior("", "frames", frames=[1001])
        self._profile["behavior_rules"].append(rule)
        row = _BehaviorRow(rule, self._remove_behavior, self._mark_dirty)
        self._behavior_rows.append(row)
        self._behavior_layout.addWidget(row)
        self._mark_dirty()

    def _remove_behavior(self, row):
        if row in self._behavior_rows:
            self._behavior_rows.remove(row)
            row.setParent(None)
            row.deleteLater()
            self._mark_dirty()

    # ------------------------------------------------------------------
    def collect_profile(self):
        """把 UI 状态写回方案结构（结构是唯一来源）。"""
        data = self._profile
        data["name"] = self._name.text() or "未命名方案"
        data["default_unmatched_action"] = self._default.currentData()
        data["include_rules"] = [box.collect() for box in self._include_boxes]
        data["exclude_rules"] = [box.collect() for box in self._exclude_boxes]
        data["behavior_rules"] = [row.collect() for row in self._behavior_rows]
        return data

    def _fill_sim_table(self, result):
        """模拟结果 → 表格（资产 / 分类 · 形态 / 判定原因 / 结果）。"""
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.Monospace)
        self._sim_table.setRowCount(len(result.rows))
        for row_i, sim_row in enumerate(result.rows):
            asset = QTableWidgetItem(sim_row.label)
            asset.setFont(mono)
            self._sim_table.setItem(row_i, 0, asset)
            category = QTableWidgetItem("{} · {}".format(
                _enum_label("category", sim_row.category),
                _enum_label("form", sim_row.form)))
            self._sim_table.setItem(row_i, 1, category)
            reason = sim_row.reason
            if sim_row.decision == "include" and sim_row.original:
                if sim_row.downgraded:
                    reason += "\n原 {} 个文件 → 实带 {} 个".format(
                        sim_row.original, sim_row.selected)
                else:
                    reason += "\n全部打包（{} 个文件）".format(sim_row.original)
            for note in sim_row.behavior_notes:
                reason += "\n" + note
            reason_item = QTableWidgetItem(reason)
            self._sim_table.setItem(row_i, 2, reason_item)
            mark = _DECISION_LABELS.get(sim_row.decision, sim_row.decision)
            decision_item = QTableWidgetItem(mark)
            decision_item.setForeground(QColor(
                theme.color(_DECISION_COLORS.get(
                    sim_row.decision, "TEXT_3"))))
            self._sim_table.setItem(row_i, 3, decision_item)
        # 行高适应多行原因
        for row_i in range(len(result.rows)):
            self._sim_table.resizeRowToContents(row_i)

    def _on_simulate(self):
        """跑模拟验证（固定内置样本集）。"""
        from houtools.package import simulate
        data = self.collect_profile()
        problems = _rules.validate_profile(data)
        if problems:
            self._status.setText("规则有误，无法模拟")
            dialogs.warn(self, "规则校验", "\n".join(
                "· " + p for p in problems[:12]))
            return
        result = simulate.simulate(data)
        self._fill_sim_table(result)
        self._card_total.set_value(result.total)
        self._card_included.set_value(result.included)
        self._card_excluded.set_value(result.excluded)
        self._sim_fingerprint = _profile.fingerprint(data)
        self._refresh_state_badge()
        extra = " · 行为降级 {} 项".format(result.downgraded) \
            if result.downgraded else ""
        self._status.setText("模拟完成（示例数据）{}".format(extra))

    def _on_reset_sim(self):
        """重置模拟结果（SVG02：清空预览，徽章回「待验证」）。"""
        self._sim_table.setRowCount(0)
        self._card_total.set_value("—")
        self._card_included.set_value("—")
        self._card_excluded.set_value("—")
        self._sim_fingerprint = None
        self._refresh_state_badge()
        self._status.setText("已重置模拟结果")

    def _on_save(self):
        data = self.collect_profile()
        problems = _rules.validate_profile(data)
        if problems:
            dialogs.warn(self, "规则校验", "\n".join(
                "· " + p for p in problems[:12]))
            return
        path, error = _profile.save_profile(data)
        if error:
            dialogs.warn(self, "保存方案", "保存失败：{}".format(error))
            return
        self._status.setText("已保存：{}".format(path))
        self._refresh_state_badge()
        if self._on_saved is not None:
            self._on_saved(data, path)


def create_page_widget(parent=None):
    """window_manager 工厂用：新建编辑器窗口。"""
    return RulesEditorWindow(parent=parent)
