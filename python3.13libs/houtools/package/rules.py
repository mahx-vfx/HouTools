"""规则引擎：字段注册表 + 类型化运算符 + 条件组判定（纯函数，无 hou）。

设计文档 §4 / §5。三个概念：

- **字段注册表** ``FIELDS``：每个字段声明类型、支持的运算符、取值来源。
  **不允许任意字段配任意运算符**——UI 与校验都从这里取。
- **条件组** ``RuleGroup``：``logic``（AND/OR）+ ``conditions`` + ``branches``
  （嵌套，初版最多两层）。每行有稳定 ID，报告里按 ID 说明命中规则。
- **判定** ``evaluate``：异常 → 排除 → 纳入 → 默认策略，产出可解释的原因链。

筛选规则与行为规则**共用同一套资产字段注册表**（都基于扫描结果）；工程
发现规则用独立的文件系统字段注册表（``discovery.py``），不允许跨数据域引用。

**纯函数**：不碰文件系统、不碰 hou。字段值由 ``field_values(ref)`` 一次性
派生（含体积，scandir 聚合），判定器只读这张表。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from houtools.core.log import get_logger
from houtools.package import collect, form, paths

log = get_logger("package.rules")

# ----------------------------------------------------------------------
# 判定结果
# ----------------------------------------------------------------------
DECISION_INCLUDE = "include"
DECISION_EXCLUDE = "exclude"
DECISION_ANOMALY = "anomaly"      # 无法读取 / 引用缺失 / 不具备复制条件

ACTION_INCLUDE = "include"
ACTION_EXCLUDE = "exclude"


# ----------------------------------------------------------------------
# 运算符（按数据类型分组）
# ----------------------------------------------------------------------
OP_EQ = "eq"
OP_NEQ = "neq"
OP_IN = "in"
OP_NOT_IN = "not_in"
OP_CONTAINS = "contains"
OP_NOT_CONTAINS = "not_contains"
OP_STARTS_WITH = "starts_with"
OP_ENDS_WITH = "ends_with"
OP_NOT_ENDS_WITH = "not_ends_with"
OP_GT = "gt"
OP_GTE = "gte"
OP_LT = "lt"
OP_LTE = "lte"
OP_BETWEEN = "between"
OP_IS = "is"
OP_IS_NOT = "is_not"

# 字符串比较一律大小写不敏感（Windows 路径/扩展名语义）。
_STRING_OPS = (OP_EQ, OP_NEQ, OP_IN, OP_NOT_IN, OP_CONTAINS,
               OP_NOT_CONTAINS, OP_STARTS_WITH, OP_ENDS_WITH,
               OP_NOT_ENDS_WITH)
_NUMBER_OPS = (OP_EQ, OP_NEQ, OP_GT, OP_GTE, OP_LT, OP_LTE, OP_BETWEEN)
_ENUM_OPS = (OP_EQ, OP_NEQ, OP_IN, OP_NOT_IN)
_BOOL_OPS = (OP_IS, OP_IS_NOT)

# ----------------------------------------------------------------------
# 字段注册表
# ----------------------------------------------------------------------
# type: "enum" / "string" / "number" / "bool"
# source: 取值函数名（见 field_values）
# choices: enum 的合法取值（**键**，校验与存储唯一来源）
# choice_labels: enum 键 → 中文显示标签（UI 下拉/表格用；存储仍是键）
FIELDS = {
    "category": {
        "type": "enum",
        "ops": _ENUM_OPS,
        "label": "分类",
        "choices": tuple(key for key, _label in collect.DISPLAY_GROUPS),
        "choice_labels": dict(collect.DISPLAY_GROUPS),
    },
    "form": {
        "type": "enum",
        "ops": _ENUM_OPS,
        "label": "形态",
        "choices": form.FORM_VALUES,
        "choice_labels": form.FORM_LABELS,
    },
    "suffix": {
        "type": "string",
        "ops": _STRING_OPS,
        "label": "后缀",
    },
    "size_bytes": {
        "type": "number",
        "ops": _NUMBER_OPS,
        "label": "体积",
    },
    "frame_count": {
        "type": "number",
        "ops": _NUMBER_OPS,
        "label": "帧数",
    },
    "node_path": {
        "type": "string",
        "ops": _STRING_OPS,
        "label": "节点路径",
    },
    "in_hip": {
        "type": "bool",
        "ops": _BOOL_OPS,
        "label": "位于 $HIP 内",
    },
}

FIELD_NAMES = tuple(FIELDS)

MAX_NESTING = 2       # 条件组嵌套上限（初版）


def _is_number(value):
    """数值判定（bool 是 int 子类，先排除）。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def field_spec(name):
    """字段规格；未注册返回 None（调用方据此拒绝，不静默放行）。"""
    return FIELDS.get(name)


def supports(field_name, op):
    """该字段是否支持该运算符（UI 与校验共用）。"""
    spec = FIELDS.get(field_name)
    return bool(spec) and op in spec["ops"]


# ----------------------------------------------------------------------
# 字段取值
# ----------------------------------------------------------------------
def field_values(ref, hip_dir=""):
    """派生一个资产的全部规则字段值（纯读取，不改 ref）。

    体积走 ``form.total_size``（scandir 一次遍历），**按需计算**：只有规则
    真的用到 ``size_bytes`` 时才该调本函数——无条件调用会对每个资产做目录
    遍历。``with_size=False`` 时跳过体积（默认）。
    """
    values = {
        "category": collect.group_key_for(ref),
        "form": form.form_of(ref),
        "suffix": _suffix_of(ref),
        "frame_count": form.on_disk_frames(ref),
        "node_path": getattr(ref, "node_path", "") or "",
        "in_hip": bool(getattr(ref, "in_hip", False)),
        "size_bytes": None,        # 懒加载：见 values_with_size
    }
    return values


def values_with_size(ref, hip_dir="", base=None):
    """补上体积字段（scandir 聚合）。``base`` 可传入已算好的字段表。"""
    values = dict(base) if base is not None else field_values(ref, hip_dir)
    values["size_bytes"] = form.total_size(ref)
    return values


def _suffix_of(ref):
    """后缀（整链优先，``cache.bgeo.sc`` → ``bgeo.sc``；带前导点）。"""
    raw = getattr(ref, "raw", "") or getattr(ref, "abs_path", "") or ""
    chain = paths._ext_chain(raw)
    return "." + chain[0] if chain else ""


# ----------------------------------------------------------------------
# 单条件判定
# ----------------------------------------------------------------------
def _norm_text(value):
    return str(value or "").replace("\\", "/").lower()


def test_condition(condition, values):
    """单条条件 → bool。字段缺失/运算符不支持时返回 False（不静默 True）。

    **空值语义**：字段值为 None（体积未计算）时**一律判 False**——「体积 >
    100MB」在体积未知时不该命中，「体积 ≠ 100MB」同样不该命中（未知不等于
    不等于）。规则只在能验证时生效，纳入与排除两侧都走这个保守方向。
    """
    name = condition.get("field", "")
    op = condition.get("op", "")
    raw_value = condition.get("value")
    spec = FIELDS.get(name)
    if spec is None or op not in spec["ops"]:
        return False
    actual = values.get(name)
    if actual is None:
        return False
    kind = spec["type"]

    if kind == "number":
        return _test_number(op, actual, raw_value)
    if kind == "bool":
        want = bool(raw_value)
        if op == OP_IS:
            return bool(actual) is want
        return bool(actual) is not want
    # enum / string：一律按小写文本比较
    return _test_text(op, _norm_text(actual), raw_value)


def _test_number(op, actual, raw_value):
    if actual is None:
        return False
    try:
        left = float(actual)
    except (TypeError, ValueError):
        return False
    try:
        if op == OP_BETWEEN:
            low, high = raw_value
            return float(low) <= left <= float(high)
        right = float(raw_value)
    except (TypeError, ValueError):
        return False
    if op == OP_EQ:
        return left == right
    if op == OP_NEQ:
        return left != right
    if op == OP_GT:
        return left > right
    if op == OP_GTE:
        return left >= right
    if op == OP_LT:
        return left < right
    if op == OP_LTE:
        return left <= right
    return False


def _test_text(op, left, raw_value):
    if op in (OP_IN, OP_NOT_IN):
        try:
            candidates = [_norm_text(v) for v in raw_value]
        except TypeError:
            return False
        hit = left in candidates
        return hit if op == OP_IN else not hit
    right = _norm_text(raw_value)
    if op == OP_EQ:
        return left == right
    if op == OP_NEQ:
        return left != right
    if op == OP_CONTAINS:
        return right in left
    if op == OP_NOT_CONTAINS:
        return right not in left
    if op == OP_STARTS_WITH:
        return left.startswith(right)
    if op == OP_ENDS_WITH:
        return left.endswith(right)
    if op == OP_NOT_ENDS_WITH:
        return not left.endswith(right)
    return False


# ----------------------------------------------------------------------
# 条件组
# ----------------------------------------------------------------------
@dataclass
class GroupHit:
    """条件组命中记录（报告用）：哪个组、哪条规则行。"""

    group_id: str = ""
    condition_ids: tuple = ()

    def describe(self):
        if not self.condition_ids:
            return "组 {}".format(self.group_id or "?")
        return "组 {} 条件 {}".format(
            self.group_id or "?", "/".join(self.condition_ids))


def eval_group(group, values, depth=0):
    """条件组 → (是否命中, 命中的条件 ID 元组)。

    - 组停用（``enabled`` 为假）→ 不命中。
    - ``logic == "AND"``：全部条件与全部分支都要命中。
    - ``logic == "OR"``：任一条件或任一分支命中即可。
    - 嵌套超过 ``MAX_NESTING`` 层的分支被忽略（初版限制，UI 也不让建）。
    """
    if not group or not group.get("enabled", True):
        return False, ()
    conditions = group.get("conditions") or []
    branches = group.get("branches") or [] if depth < MAX_NESTING else []
    logic = (group.get("logic") or "AND").upper()

    hits = []
    misses = []
    for condition in conditions:
        if test_condition(condition, values):
            hits.append(condition.get("id", ""))
        else:
            misses.append(condition.get("id", ""))
    for branch in branches:
        ok, ids = eval_group(branch, values, depth + 1)
        if ok:
            hits.extend(ids)
        else:
            misses.append(branch.get("id", ""))

    if logic == "OR":
        return (bool(hits), tuple(hits)) if hits else (False, ())
    # AND：全部命中才算（含"没有条件也没有分支"的空组 → 不命中）
    if not conditions and not branches:
        return False, ()
    if misses:
        return False, ()
    return True, tuple(hits)


# ----------------------------------------------------------------------
# 规则集判定
# ----------------------------------------------------------------------
@dataclass
class Verdict:
    """单个资产的筛选判定结果（可解释）。"""

    decision: str                       # include / exclude / anomaly
    reason: str = ""                    # 人类可读原因
    rule_ids: tuple = ()                # 命中的规则 ID
    group_hits: tuple = ()              # GroupHit 元组
    anomaly: str = ""                   # 异常状态说明（decision=anomaly 时）

    @property
    def included(self):
        return self.decision == DECISION_INCLUDE


def _any_group_hit(groups, values):
    """按顺序找第一个命中的条件组 → (group_id, condition_ids)；全不命中 None。"""
    for group in groups or []:
        ok, ids = eval_group(group, values)
        if ok:
            return group.get("id", ""), ids
    return None


def evaluate(ref, profile, hip_dir="", values=None):
    """对单个资产跑筛选规则，返回 :class:`Verdict`。

    判定顺序（设计文档 §4.2）：

    1. 扫描器基础状态异常（引用缺失）→ ``anomaly``，**不得标记为正常纳入**。
    2. 排除规则命中任一 → ``exclude``。
    3. 纳入规则命中 → ``include``。
    4. 未命中纳入规则 → 方案默认策略（推荐 ``exclude``）。

    体积字段按需加载：只有规则里出现 ``size_bytes`` 时才算（scandir）。
    """
    if values is None:
        values = field_values(ref, hip_dir)

    if getattr(ref, "missing", False):
        return Verdict(
            decision=DECISION_ANOMALY,
            reason="引用缺失：文件不存在",
            anomaly="missing")

    if _uses_size(profile):
        values = values_with_size(ref, hip_dir, values)

    exclude_hit = _any_group_hit(profile.get("exclude_rules"), values)
    if exclude_hit is not None:
        return Verdict(
            decision=DECISION_EXCLUDE,
            reason="命中排除规则",
            rule_ids=(exclude_hit[0],),
            group_hits=(GroupHit(exclude_hit[0], exclude_hit[1]),))

    include_hit = _any_group_hit(profile.get("include_rules"), values)
    if include_hit is not None:
        return Verdict(
            decision=DECISION_INCLUDE,
            reason="命中纳入规则",
            rule_ids=(include_hit[0],),
            group_hits=(GroupHit(include_hit[0], include_hit[1]),))

    default = profile.get("default_unmatched_action", ACTION_EXCLUDE)
    if default == ACTION_INCLUDE:
        return Verdict(decision=DECISION_INCLUDE,
                       reason="未命中纳入规则，按方案默认策略纳入")
    return Verdict(decision=DECISION_EXCLUDE,
                   reason="未命中纳入规则，按方案默认策略排除")


def _uses_size(profile):
    """规则里是否出现 ``size_bytes``（决定是否要算体积）。"""
    def _scan(groups, depth=0):
        for group in groups or []:
            for condition in group.get("conditions") or []:
                if condition.get("field") == "size_bytes":
                    return True
            if depth < MAX_NESTING and _scan(group.get("branches"), depth + 1):
                return True
        return False
    return _scan(profile.get("include_rules")) or \
        _scan(profile.get("exclude_rules"))


def evaluate_all(refs, profile, hip_dir=""):
    """批量判定，返回与 ``refs`` 同序的 :class:`Verdict` 列表。"""
    return [evaluate(ref, profile, hip_dir) for ref in refs]


def included_indices(refs, profile, hip_dir=""):
    """命中集合的索引（行为规则的总前置条件）。"""
    return {index for index, verdict
            in enumerate(evaluate_all(refs, profile, hip_dir))
            if verdict.included}


# ----------------------------------------------------------------------
# 校验（保存方案前）
# ----------------------------------------------------------------------
def validate_profile(profile):
    """校验方案结构，返回问题列表（空 = 通过）。

    检查：字段已注册、运算符被该字段支持、enum 值合法、嵌套不超限、
    ``between`` 的值是二元、行为规则的 action 合法。
    """
    from houtools.package import behavior

    problems = []

    def _check_groups(groups, where, depth=0):
        if depth > MAX_NESTING:
            problems.append("{}: 条件组嵌套超过 {} 层".format(where,
                                                            MAX_NESTING))
            return
        for gi, group in enumerate(groups or []):
            label = "{}[{}]".format(where, gi)
            logic = (group.get("logic") or "AND").upper()
            if logic not in ("AND", "OR"):
                problems.append("{}: 未知组逻辑 {!r}".format(label, logic))
            for ci, condition in enumerate(group.get("conditions") or []):
                name = condition.get("field", "")
                op = condition.get("op", "")
                spec = FIELDS.get(name)
                if spec is None:
                    problems.append("{}.条件[{}]: 未注册字段 {!r}".format(
                        label, ci, name))
                    continue
                if op not in spec["ops"]:
                    problems.append(
                        "{}.条件[{}]: 字段 {!r} 不支持运算符 {!r}".format(
                            label, ci, name, op))
                    continue
                if spec["type"] == "enum":
                    value = condition.get("value")
                    if op in (OP_EQ, OP_NEQ):
                        if value not in spec["choices"]:
                            problems.append(
                                "{}.条件[{}]: 字段 {!r} 的值 {!r} 不在合法取值内"
                                .format(label, ci, name, value))
                    elif op in (OP_IN, OP_NOT_IN):
                        if not isinstance(value, (list, tuple)) or not value:
                            problems.append(
                                "{}.条件[{}]: 属于/不属于需要值列表".format(
                                    label, ci))
                        else:
                            bad = [v for v in value
                                   if v not in spec["choices"]]
                            if bad:
                                problems.append(
                                    "{}.条件[{}]: 字段 {!r} 的值 {!r} 不在合法"
                                    "取值内".format(label, ci, name, bad))
                elif spec["type"] == "number":
                    value = condition.get("value")
                    if op == OP_BETWEEN:
                        if not isinstance(value, (list, tuple)) \
                                or len(value) != 2 \
                                or not all(_is_number(v) for v in value):
                            problems.append(
                                "{}.条件[{}]: 介于需要 [低, 高] 两个数值"
                                .format(label, ci))
                    elif not _is_number(value):
                        problems.append(
                            "{}.条件[{}]: 字段 {!r} 的值必须是数值，当前 {!r}"
                            .format(label, ci, name, value))
                elif spec["type"] == "bool":
                    if not isinstance(condition.get("value"), bool):
                        problems.append(
                            "{}.条件[{}]: 字段 {!r} 的值必须是 是/否".format(
                                label, ci, name))
            _check_groups(group.get("branches"),
                          "{}.分支".format(label), depth + 1)

    _check_groups(profile.get("include_rules"), "纳入规则")
    _check_groups(profile.get("exclude_rules"), "排除规则")

    for bi, rule in enumerate(profile.get("behavior_rules") or []):
        label = "行为规则[{}]".format(bi)
        action = (rule.get("action") or {}).get("type", "")
        if action not in behavior.ACTION_TYPES:
            problems.append("{}: 未知行为类型 {!r}".format(label, action))
        _check_groups([rule.get("who")], "{}.谁执行".format(label))
    return problems
