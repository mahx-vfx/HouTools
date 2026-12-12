"""行为规则层：决定命中资产带多少帧（纯函数，无 hou）。

设计文档 §4.3 / §4.4。三条硬规则：

1. **行为只作用在复制侧**——产出独立的「选中文件集」，``targets``（参数改写
   目标）不变。**绝不修改** ``ref.files``（``ref.missing`` 语义保持「扫描时
   就缺失」，改它会让 ``engine.rewrite`` 反而不改写参数）。
2. **多条行为取并集，不排他**——同一资产命中多条规则就全部执行，重复文件
   自动跳过（按路径去重）。不存在「谁赢」的问题。
3. **异常不静默**——帧不存在 / 行为后零文件 → 跳过或不改写参数，但必须产出
   日志行。批量无人值守时日志是唯一可观测渠道。

行为规则的总前置条件是**被打包方案命中**（``included`` 索引集合）；行为
规则不参与筛选判定。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from houtools.core.log import get_logger
from houtools.package import form

log = get_logger("package.behavior")

# ----------------------------------------------------------------------
# 行为类型
# ----------------------------------------------------------------------
ACTION_ALL = "all"
ACTION_FRAMES = "frames"
ACTION_FIRST_FRAME = "first_frame"
ACTION_LAST_FRAME = "last_frame"
ACTION_EVERY_N = "every_n"
ACTION_FRAME_RANGE = "frame_range"

ACTION_TYPES = (ACTION_ALL, ACTION_FRAMES, ACTION_FIRST_FRAME,
                ACTION_LAST_FRAME, ACTION_EVERY_N, ACTION_FRAME_RANGE)

ACTION_LABELS = {
    ACTION_ALL: "全部帧",
    ACTION_FRAMES: "只打包指定帧",
    ACTION_FIRST_FRAME: "只打包首帧",
    ACTION_LAST_FRAME: "只打包末帧",
    ACTION_EVERY_N: "每隔 N 帧取一帧",
    ACTION_FRAME_RANGE: "帧范围",
}

DEFAULT_ACTION = ACTION_ALL      # 未命中任何行为规则时的默认行为


@dataclass
class BehaviorNote:
    """单条行为的执行记录（写进打包报告）。"""

    node_path: str = ""
    parm_name: str = ""
    kind: str = ""                 # applied / skipped / no_files / default
    rule_id: str = ""
    rule_name: str = ""
    detail: str = ""

    def render(self):
        """报告里的多行文本（设计文档 §9 的三件套：原帧数/实带帧号/参数说明）。"""
        label = "{}:{}".format(self.node_path, self.parm_name) \
            if self.parm_name else "{}（HDA 定义）".format(self.node_path)
        lines = ["[{}] {}".format(self.rule_id or "-", label)]
        if self.detail:
            for line in self.detail.splitlines():
                lines.append("    " + line)
        return "\n".join(lines)


@dataclass
class AssetSelection:
    """单个资产的行为执行结果。"""

    index: int
    files: list = field(default_factory=list)      # 选中的文件（去重、保序）
    notes: list = field(default_factory=list)      # BehaviorNote 列表
    matched: bool = False                          # 是否命中过行为规则
    original_count: int = 0                        # 扫描到的文件数
    frame_numbers: tuple = ()                      # 选中帧号（升序）

    @property
    def has_files(self):
        return bool(self.files)

    @property
    def downgraded(self):
        """是否降级（原文件数 > 选中数）。"""
        return self.original_count > len(self.files)


# ----------------------------------------------------------------------
# 单条行为：算出要挑的帧号
# ----------------------------------------------------------------------
def _wanted_numbers(action, numbers):
    """按行为算出要挑的帧号集合；行为不适用返回 None。

    ``numbers`` 是 ``frame_numbers(ref)`` 的结果（``{帧号: 路径}``）；
    ``None`` 表示该资产提取不了帧号（首文件名不匹配帧模式）。
    """
    kind = (action or {}).get("type", ACTION_ALL)
    if kind == ACTION_ALL:
        return None                     # 全部帧：调用方直接取 ref.files
    if numbers is None:
        return None                     # 提取不了帧号 → 该行为不适用
    ordered = sorted(numbers)
    if kind == ACTION_FRAMES:
        try:
            wanted = {int(v) for v in action.get("frames") or []}
        except (TypeError, ValueError):
            return None
        return wanted
    if kind == ACTION_FIRST_FRAME:
        return {ordered[0]}
    if kind == ACTION_LAST_FRAME:
        return {ordered[-1]}
    if kind == ACTION_EVERY_N:
        try:
            step = int(action.get("n", 1))
            offset = int(action.get("offset", 0))
        except (TypeError, ValueError):
            return None
        if step <= 0:
            return None
        return {frame for i, frame in enumerate(ordered)
                if (i - offset) % step == 0 and i >= offset}
    if kind == ACTION_FRAME_RANGE:
        try:
            low = int(action.get("start"))
            high = int(action.get("end"))
        except (TypeError, ValueError):
            return None
        return {frame for frame in ordered if low <= frame <= high}
    return None


def _describe(action, picked_numbers, original_count, total_numbers):
    """行为说明文本（含原帧数 + 实带帧号 + 参数未改写说明）。"""
    kind = (action or {}).get("type", ACTION_ALL)
    label = ACTION_LABELS.get(kind, kind)
    parts = ["行为「{}」".format(label)]
    if total_numbers:
        parts.append("原 {} 帧（{}-{}）→ 实带 {} 帧".format(
            original_count, min(total_numbers), max(total_numbers),
            len(picked_numbers)))
    else:
        parts.append("原 {} 个文件 → 实带 {} 个".format(
            original_count, len(picked_numbers)))
    if picked_numbers:
        shown = sorted(picked_numbers)
        text = ", ".join(str(n) for n in shown[:12])
        if len(shown) > 12:
            text += " …（共 {} 帧）".format(len(shown))
        parts.append("已打包帧: {}".format(text))
    parts.append("说明: 参数未改写，仍按原模板；除上述帧外其余帧未包含，"
                 "打开工程定位到对应帧可查看缓存结果")
    return "\n".join(parts)


# ----------------------------------------------------------------------
# 执行
# ----------------------------------------------------------------------
def apply_behaviors(refs, profile, included=None, hip_dir="", values_map=None):
    """对命中资产逐条执行行为规则，返回 ``{ref_index: AssetSelection}``。

    ``included`` 是筛选命中的索引集合（行为规则的总前置条件）；None 表示
    全部资产（单测/模拟用）。未命中的资产不出现在结果里。

    ``values_map`` 可选：``{ref_index: 字段值表}``。**模拟验证必须传**——
    否则行为条件里的体积字段会对虚拟路径做 scandir（读不到 → 0），体积条件
    永远不命中。真实资产走默认路径（按需 scandir）。

    执行语义：
    - 逐条规则从上到下，条件命中就执行，**结果取并集**。
    - 同一文件被多条行为选中 → 按路径去重（只拷贝一次）。
    - 行为指定帧不存在 → 跳过该行为，不影响其他行为，记日志。
    - 全部行为都没选中任何文件 → ``files`` 为空，调用方据此不改写参数。
    - 未命中任何行为规则 → 默认行为「全部打包」。
    """
    from houtools.package import rules as _rules

    behavior_rules = profile.get("behavior_rules") or []
    if included is None:
        included = set(range(len(refs)))
    result = {}

    for index in sorted(included):
        ref = refs[index]
        original = list(getattr(ref, "files", None) or [])
        selection = AssetSelection(index=index, original_count=len(original))
        numbers = form.frame_numbers(ref)
        total_numbers = tuple(sorted(numbers)) if numbers else ()

        picked = []           # 保持 ref.files 原顺序
        seen = set()
        picked_numbers = set()

        for rule in behavior_rules:
            if not rule.get("enabled", True):
                continue
            who = rule.get("who")
            base = values_map.get(index) if values_map else None
            if base is not None:
                values = dict(base)
                if _rules._uses_size({"include_rules": [who]}):
                    values["size_bytes"] = _rules.values_with_size(
                        ref, hip_dir, values)["size_bytes"] \
                        if values.get("size_bytes") is None \
                        else values["size_bytes"]
            else:
                values = _rules.field_values(ref, hip_dir)
                if _rules._uses_size({"include_rules": [who]}):
                    values = _rules.values_with_size(ref, hip_dir, values)
            ok, _ids = _rules.eval_group(who, values)
            if not ok:
                continue

            selection.matched = True
            action = rule.get("action") or {}
            rule_id = rule.get("id", "")
            rule_name = rule.get("name", "") or \
                ACTION_LABELS.get(action.get("type", ""), "")

            wanted = _wanted_numbers(action, numbers)
            if wanted is None and action.get("type", ACTION_ALL) != ACTION_ALL:
                # 提取不了帧号 / 行为参数非法 → 跳过该行为
                selection.notes.append(BehaviorNote(
                    node_path=getattr(ref, "node_path", ""),
                    parm_name=getattr(ref, "parm_name", ""),
                    kind="skipped", rule_id=rule_id, rule_name=rule_name,
                    detail="行为「{}」不适用：无法提取帧号（文件名不含帧号段），"
                           "已跳过该行为".format(rule_name)))
                continue

            if wanted is None:
                # 全部帧
                chosen = list(original)
            else:
                chosen = form.pick_frames(ref, wanted)
                if not chosen:
                    selection.notes.append(BehaviorNote(
                        node_path=getattr(ref, "node_path", ""),
                        parm_name=getattr(ref, "parm_name", ""),
                        kind="skipped", rule_id=rule_id, rule_name=rule_name,
                        detail="行为「{}」→ 指定帧不存在（序列范围 {}），"
                               "已跳过该行为".format(
                                   rule_name,
                                   "{}-{}".format(min(total_numbers),
                                                  max(total_numbers))
                                   if total_numbers else "未知")))
                    continue

            added = 0
            for path in chosen:
                if path in seen:
                    continue          # 重复文件跳过（并集去重）
                seen.add(path)
                picked.append(path)
                added += 1
            for path in chosen:
                if numbers:
                    for number, mapped in numbers.items():
                        if mapped == path:
                            picked_numbers.add(number)
                            break
            selection.notes.append(BehaviorNote(
                node_path=getattr(ref, "node_path", ""),
                parm_name=getattr(ref, "parm_name", ""),
                kind="applied", rule_id=rule_id, rule_name=rule_name,
                detail=_describe(action, picked_numbers, len(original),
                                 total_numbers) +
                       ("\n（本次新增 {} 个文件）".format(added)
                        if added and len(behavior_rules) > 1 else "")))

        if not selection.matched:
            # 默认行为：全部打包。**必须登记进 result**——漏掉会让
            # selected_map 缺这一项，engine.preflight 把它当零文件，
            # 参数反而不改写（默认行为反而变成「不打包」）。
            selection.files = list(original)
            selection.frame_numbers = total_numbers
            if original:
                selection.notes.append(BehaviorNote(
                    node_path=getattr(ref, "node_path", ""),
                    parm_name=getattr(ref, "parm_name", ""),
                    kind="default", rule_id="default",
                    rule_name="默认行为",
                    detail="未命中任何行为规则 → 全部打包（{} 个文件）".format(
                        len(original))))
            result[index] = selection
            continue

        # 保持 ref.files 原顺序（报告与复制计划依赖该顺序）
        order = {path: i for i, path in enumerate(original)}
        selection.files = sorted(picked, key=lambda p: order.get(p, 0))
        selection.frame_numbers = tuple(sorted(picked_numbers))

        if not selection.files:
            selection.notes.append(BehaviorNote(
                node_path=getattr(ref, "node_path", ""),
                parm_name=getattr(ref, "parm_name", ""),
                kind="no_files", rule_id="-", rule_name="",
                detail="最终未选中任何文件（原 {} 个文件）\n"
                       "参数未改写（保留原路径），包内无该资产文件".format(
                           len(original))))
        result[index] = selection
    return result


def selected_map(selections):
    """``{ref_index: [文件]}``——喂给 ``engine.preflight(selected=...)``。"""
    return {index: list(sel.files) for index, sel in selections.items()}


def report_notes(selections):
    """汇总成报告行列表（只收有内容的记录，默认行为不刷屏）。"""
    lines = []
    for index in sorted(selections):
        selection = selections[index]
        for note in selection.notes:
            if note.kind == "default" and not selection.downgraded:
                continue        # 默认全部打包且未降级：不占报告篇幅
            lines.append(note.render())
    return lines
