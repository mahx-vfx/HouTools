"""资产规则编辑器：筛选规则 + 行为规则 + 模拟验证（设计文档 §4 / §5 / §11）。

独立配置窗口（经 ``window_manager.open_window`` 单例），不承担真实资产列表
——真实资产在单工程主面板。

界面三块：

- **方案信息**：名称、未匹配默认策略。
- **筛选规则**：纳入规则组 / 排除规则组（条件行 + AND/OR + 嵌套分支）。
- **行为规则**：每条 = 行为（做什么）+ 谁执行（条件组）。
- **模拟验证**：固定内置样本集跑规则，**持续显示「示例数据」标识**——
  模拟结果只回答「这些示例资产按当前规则会如何判定」，不预测真实工程数量。

规则以结构化 JSON 为唯一来源（``profile.py``），UI 只编辑结构，不把控件
状态当唯一来源。规则 ID 稳定，报告按 ID 说明命中规则。

样式走 ``ui/theme.py`` token + ``ui/qss.py``，**不写裸 hex**。
"""

from __future__ import annotations

import copy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from houtools.core.log import get_logger
from houtools.package import behavior as _behavior
from houtools.package import profile as _profile
from houtools.package import rules as _rules
from houtools.ui import components, dialogs, fonts, qss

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


def _field_label(name):
    spec = _rules.FIELDS.get(name) or {}
    return spec.get("label", name)


def _op_label(op):
    return _OP_LABELS.get(op, op)


class _ConditionRow(QWidget):
    """一行条件：字段 / 运算符 / 值 / 删除。"""

    def __init__(self, condition, on_remove, parent=None):
        super().__init__(parent)
        self._condition = condition
        self._on_remove = on_remove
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
        self._remove.setFixedWidth(28)
        self._remove.setToolTip("删除条件")
        self._remove.clicked.connect(lambda: self._on_remove(self))
        layout.addWidget(self._remove)

        self._rebuild_op()
        self._rebuild_value()

    def _on_field_changed(self, *_args):
        self._rebuild_op()
        self._rebuild_value()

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
            if op in ("in", "not_in"):
                widget.setEditable(True)
                widget.setToolTip("多个值用逗号分隔")
                widget.setEditText(", ".join(str(v) for v in (value or [])))
            else:
                for choice in choices:
                    widget.addItem(choice, choice)
                index = widget.findData(value)
                widget.setCurrentIndex(index if index >= 0 else 0)
            self._value_layout.addWidget(widget, 1)
            self._value_widget = widget
        elif kind == "bool":
            widget = QComboBox()
            widget.addItem("是", True)
            widget.addItem("否", False)
            widget.setCurrentIndex(0 if value else 1)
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
                low.setValue(int((pair[0] or 0) / scale))
                high.setValue(int((pair[1] or 0) / scale))
                self._value_layout.addWidget(low)
                self._value_layout.addWidget(QLabel("~"))
                self._value_layout.addWidget(high)
                self._value_widget = (low, high)
                self._value_scale = scale
            else:
                box = QSpinBox()
                box.setRange(0, 2_000_000_000)
                scale = _MB if name in _SIZE_FIELDS else 1
                box.setValue(int((value or 0) / scale))
                if name in _SIZE_FIELDS:
                    box.setSuffix(" MB")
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
                self._condition["value"] = [
                    part.strip() for part in str(text).split(",")
                    if part.strip()]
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

    def __init__(self, group, on_remove=None, depth=0, parent=None):
        super().__init__(parent)
        self._group = group
        self._on_remove = on_remove
        self._depth = depth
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
        head.addWidget(self._enabled)

        head.addWidget(QLabel("组内逻辑"))
        self._logic = QComboBox()
        self._logic.addItem("全部满足 AND", "AND")
        self._logic.addItem("任一满足 OR", "OR")
        logic = (group.get("logic") or "AND").upper()
        self._logic.setCurrentIndex(1 if logic == "OR" else 0)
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

    def _append_row(self, condition):
        row = _ConditionRow(condition, self._remove_row)
        self._rows.append(row)
        self._rows_layout.addWidget(row)

    def _remove_row(self, row):
        if row in self._rows:
            self._rows.remove(row)
            row.setParent(None)
            row.deleteLater()

    def _add_condition(self):
        self._group.setdefault("conditions", [])
        condition = _profile.new_condition("category", "eq", "cache")
        self._group["conditions"].append(condition)
        self._append_row(condition)

    def _append_branch(self, branch):
        box = _GroupBox(branch, self._remove_branch, self._depth + 1)
        self._branches.append(box)
        self._branches_layout.addWidget(box)

    def _remove_branch(self, box):
        if box in self._branches:
            self._branches.remove(box)
            box.setParent(None)
            box.deleteLater()

    def _add_branch(self):
        self._group.setdefault("branches", [])
        branch = _profile.new_group("OR")
        self._group["branches"].append(branch)
        self._append_branch(branch)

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

    def __init__(self, rule, on_remove, parent=None):
        super().__init__(parent)
        self._rule = rule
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
        head.addWidget(self._enabled)

        head.addWidget(QLabel("行为"))
        self._action = QComboBox()
        for action in _behavior.ACTION_TYPES:
            self._action.addItem(
                _behavior.ACTION_LABELS.get(action, action), action)
        index = self._action.findData(
            (rule.get("action") or {}).get("type", "frames"))
        self._action.setCurrentIndex(max(index, 0))
        self._action.currentIndexChanged.connect(self._rebuild_params)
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

        head2 = QHBoxLayout()
        head2.addWidget(QLabel("谁执行"))
        self._name = QLineEdit(rule.get("name", ""))
        self._name.setPlaceholderText("行为名称（写进报告）")
        head2.addWidget(self._name, 1)
        layout.addLayout(head2)

        layout.addWidget(QLabel("条件（全部满足才执行；命中资产方案是总前置条件）"))
        self._who = _GroupBox(rule.get("who") or _profile.new_group("AND"))
        layout.addWidget(self._who)

        self._rebuild_params()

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


class RulesEditorWindow(QWidget):
    """资产规则编辑器（独立配置窗口）。"""

    def __init__(self, profile=None, on_saved=None, parent=None):
        super().__init__(parent, Qt.Window)
        self.setObjectName("htWindow")
        components.apply_window_surface(self, qss_builder=qss.window_qss)
        fonts.apply(self)
        self.setWindowTitle("资产打包规则")
        self.setMinimumSize(980, 720)
        self.resize(1180, 860)

        self._profile = copy.deepcopy(profile) if profile is not None \
            else _profile.new_profile()
        self._on_saved = on_saved
        self._include_boxes = []
        self._exclude_boxes = []
        self._behavior_rows = []
        self._build_ui()

    # ------------------------------------------------------------------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        header = QLabel("资产打包规则 · 条件配置与模拟验证")
        header.setObjectName("htDialogTitle")
        root.addWidget(header)

        hint = QLabel(
            "筛选规则决定哪些资产进包；行为规则决定命中资产带多少帧。"
            "行为规则的总前置条件是「被资产方案命中」。")
        hint.setObjectName("htHint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(14)

        # 方案信息
        info = QFrame()
        info.setObjectName("htCard")
        info_layout = QHBoxLayout(info)
        info_layout.setContentsMargins(12, 10, 12, 10)
        info_layout.setSpacing(8)
        info_layout.addWidget(QLabel("方案名称"))
        self._name = QLineEdit(self._profile.get("name", ""))
        info_layout.addWidget(self._name, 1)
        info_layout.addWidget(QLabel("未匹配纳入规则"))
        self._default = QComboBox()
        self._default.addItem("默认排除", "exclude")
        self._default.addItem("默认纳入", "include")
        self._default.setCurrentIndex(
            0 if self._profile.get("default_unmatched_action",
                                   "exclude") == "exclude" else 1)
        info_layout.addWidget(self._default)
        body_layout.addWidget(info)

        # 纳入 / 排除
        for key, title, store in (
                ("include_rules", "纳入规则组", self._include_boxes),
                ("exclude_rules", "排除规则组（优先于纳入）", self._exclude_boxes)):
            section = QFrame()
            section.setObjectName("htCard")
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(12, 10, 12, 10)
            section_layout.setSpacing(8)
            head = QHBoxLayout()
            title_label = QLabel(title)
            title_label.setObjectName("htSectionTitle")
            head.addWidget(title_label)
            head.addStretch(1)
            add = QPushButton("＋ 添加规则组")
            add.clicked.connect(
                lambda _checked=False, k=key, s=store: self._add_group(k, s))
            head.addWidget(add)
            section_layout.addLayout(head)
            holder = QVBoxLayout()
            holder.setSpacing(8)
            section_layout.addLayout(holder)
            body_layout.addWidget(section)
            setattr(self, "_{}_layout".format(key), holder)
            for group in self._profile.get(key) or []:
                box = _GroupBox(group, lambda b, s=store: self._remove_group(
                    s, b))
                store.append(box)
                holder.addWidget(box)

        # 行为规则
        bsection = QFrame()
        bsection.setObjectName("htCard")
        bsection_layout = QVBoxLayout(bsection)
        bsection_layout.setContentsMargins(12, 10, 12, 10)
        bsection_layout.setSpacing(8)
        bhead = QHBoxLayout()
        btitle = QLabel("行为规则（逐条执行，取并集；未命中 → 默认全部打包）")
        btitle.setObjectName("htSectionTitle")
        bhead.addWidget(btitle)
        bhead.addStretch(1)
        badd = QPushButton("＋ 添加行为")
        badd.clicked.connect(self._add_behavior)
        bhead.addWidget(badd)
        bsection_layout.addLayout(bhead)
        self._behavior_layout = QVBoxLayout()
        self._behavior_layout.setSpacing(8)
        bsection_layout.addLayout(self._behavior_layout)
        body_layout.addWidget(bsection)
        for rule in self._profile.get("behavior_rules") or []:
            row = _BehaviorRow(rule, self._remove_behavior)
            self._behavior_rows.append(row)
            self._behavior_layout.addWidget(row)

        # 模拟验证
        sim = QFrame()
        sim.setObjectName("htCard")
        sim_layout = QVBoxLayout(sim)
        sim_layout.setContentsMargins(12, 10, 12, 10)
        sim_layout.setSpacing(8)
        sim_head = QHBoxLayout()
        sim_title = QLabel("规则效果模拟预览")
        sim_title.setObjectName("htSectionTitle")
        sim_head.addWidget(sim_title)
        badge = QLabel("模拟数据")
        badge.setObjectName("htBadgeWarning")
        sim_head.addWidget(badge)
        sim_head.addStretch(1)
        sim_layout.addLayout(sim_head)
        sim_note = QLabel(
            "固定内置样本集 · 仅验证判定逻辑，不预测真实工程数量。"
            "示例数据不代表当前 HIP 中真实存在的文件。")
        sim_note.setObjectName("htHint")
        sim_note.setWordWrap(True)
        sim_layout.addWidget(sim_note)
        self._sim_output = QLabel("")
        self._sim_output.setObjectName("htMono")
        self._sim_output.setWordWrap(True)
        self._sim_output.setTextInteractionFlags(Qt.TextSelectableByMouse)
        sim_layout.addWidget(self._sim_output)
        body_layout.addWidget(sim)

        body_layout.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        # 底部按钮
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self._validate_btn = QPushButton("校验规则")
        self._validate_btn.clicked.connect(self._on_validate)
        buttons.addWidget(self._validate_btn)
        self._sim_btn = QPushButton("验证规则")
        self._sim_btn.clicked.connect(self._on_simulate)
        buttons.addWidget(self._sim_btn)
        buttons.addStretch(1)
        self._status = QLabel("")
        self._status.setObjectName("htHint")
        buttons.addWidget(self._status)
        save = components.PrimaryButton("保存方案")
        save.clicked.connect(self._on_save)
        buttons.addWidget(save)
        root.addLayout(buttons)

    # ------------------------------------------------------------------
    def _add_group(self, key, store):
        self._profile.setdefault(key, [])
        group = _profile.new_group("AND")
        self._profile[key].append(group)
        box = _GroupBox(group, lambda b, s=store: self._remove_group(s, b))
        store.append(box)
        getattr(self, "_{}_layout".format(key)).addWidget(box)

    def _remove_group(self, store, box):
        if box in store:
            store.remove(box)
            box.setParent(None)
            box.deleteLater()

    def _add_behavior(self):
        self._profile.setdefault("behavior_rules", [])
        rule = _profile.new_behavior("", "frames", frames=[1001])
        self._profile["behavior_rules"].append(rule)
        row = _BehaviorRow(rule, self._remove_behavior)
        self._behavior_rows.append(row)
        self._behavior_layout.addWidget(row)

    def _remove_behavior(self, row):
        if row in self._behavior_rows:
            self._behavior_rows.remove(row)
            row.setParent(None)
            row.deleteLater()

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

    def _on_validate(self):
        problems = _rules.validate_profile(self.collect_profile())
        if problems:
            self._status.setText("校验发现 {} 个问题".format(len(problems)))
            dialogs.warn(self, "规则校验", "\n".join(
                "· " + p for p in problems[:12]))
            return False
        self._status.setText("校验通过")
        return True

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
        self._sim_output.setText(result.render())
        self._status.setText("模拟完成（示例数据）")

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
        if self._on_saved is not None:
            self._on_saved(data, path)


def create_page_widget(parent=None):
    """window_manager 工厂用：新建编辑器窗口。"""
    return RulesEditorWindow(parent=parent)
