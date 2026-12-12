"""工程发现引擎：按文件系统元数据发现并筛选 HIP（**不打开 HIP**）。

设计文档 §7。硬性边界：只读文件系统可直接获得的信息，**不能**判断 HIP 内部
是否有某节点、贴图、Alembic 或缓存——那是资产扫描的事，必须打开工程。

五步流水线：

1. **扫描范围**：一个或多个根目录、递归、隐藏目录策略、符号链接策略。
2. **候选发现**：支持的工程扩展名，过滤非文件对象。
3. **条件匹配**：扩展名 / 名称 / 路径 / 大小 / 日期的 AND / OR 条件。
4. **分组排序**：按输入根目录 / 按工程所在目录 / 不分组；排序字段与方向；
   相同值用规范化完整路径稳定次级排序。
5. **结果选取**：每组保留全部 / 最新 N 个；或全局保留前 N 个。

字段注册表**独立于资产字段**（``rules.FIELDS``）——不允许跨数据域引用。

无 hou / 无 Qt 依赖，可无头测试。
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field

from houtools.core.constants import SETTINGS_DIR
from houtools.core.log import get_logger

log = get_logger("package.discovery")

# Houdini 工程扩展名（候选发现用）
HIP_EXTENSIONS = (".hip", ".hiplc", ".hipnc")

# 永远排除的目录名（大小写不敏感，2026-12-12 用户反馈）：Houdini 保存备份
# 会在工程旁自动创建 backup/ 存放历史版本 HIP，任何扫描方案都不应纳入。
EXCLUDED_DIR_NAMES = frozenset(("backup",))

# ----------------------------------------------------------------------
# 字段注册表（文件系统元数据，与资产字段完全独立）
# ----------------------------------------------------------------------
OP_EQ = "eq"
OP_NEQ = "neq"
OP_IN = "in"
OP_NOT_IN = "not_in"
OP_CONTAINS = "contains"
OP_NOT_CONTAINS = "not_contains"
OP_STARTS_WITH = "starts_with"
OP_ENDS_WITH = "ends_with"
OP_GT = "gt"
OP_GTE = "gte"
OP_LT = "lt"
OP_LTE = "lte"
OP_BETWEEN = "between"
OP_WITHIN_DAYS = "within_days"

_STRING_OPS = (OP_EQ, OP_NEQ, OP_IN, OP_NOT_IN, OP_CONTAINS,
               OP_NOT_CONTAINS, OP_STARTS_WITH, OP_ENDS_WITH)
_NUMBER_OPS = (OP_EQ, OP_NEQ, OP_GT, OP_GTE, OP_LT, OP_LTE, OP_BETWEEN)
_DATE_OPS = (OP_GT, OP_GTE, OP_LT, OP_LTE, OP_BETWEEN, OP_WITHIN_DAYS)
_ENUM_OPS = (OP_EQ, OP_NEQ, OP_IN, OP_NOT_IN)

FIELDS = {
    "file_name": {"type": "string", "ops": _STRING_OPS, "label": "文件名"},
    "full_path": {"type": "string", "ops": _STRING_OPS, "label": "完整路径"},
    "rel_path": {"type": "string", "ops": _STRING_OPS, "label": "相对路径"},
    "parent_dir": {"type": "string", "ops": _STRING_OPS, "label": "父目录"},
    "extension": {"type": "enum", "ops": _ENUM_OPS, "label": "扩展名",
                  "choices": HIP_EXTENSIONS},
    "size_bytes": {"type": "number", "ops": _NUMBER_OPS, "label": "文件大小"},
    "modified_time": {"type": "date", "ops": _DATE_OPS, "label": "文件修改时间"},
    "root_id": {"type": "string", "ops": _STRING_OPS, "label": "来源根目录"},
    "depth": {"type": "number", "ops": _NUMBER_OPS, "label": "目录层级"},
}

FIELD_NAMES = tuple(FIELDS)

# 分组方式
GROUP_BY_ROOT = "input_root"
GROUP_BY_DIR = "project_dir"
GROUP_BY_NONE = "none"

GROUP_MODES = (GROUP_BY_ROOT, GROUP_BY_DIR, GROUP_BY_NONE)

# 排序字段
SORT_MODIFIED = "modified_time"
SORT_SIZE = "size_bytes"
SORT_NAME = "file_name"
SORT_PATH = "full_path"

SORT_FIELDS = (SORT_MODIFIED, SORT_SIZE, SORT_NAME, SORT_PATH)

# 选取方式
SELECT_ALL = "all"
SELECT_TOP_N = "top_n_per_group"
SELECT_GLOBAL_TOP_N = "global_top_n"

SELECT_MODES = (SELECT_ALL, SELECT_TOP_N, SELECT_GLOBAL_TOP_N)


@dataclass
class Candidate:
    """一个候选 HIP（只含文件系统元数据）。"""

    full_path: str
    file_name: str = ""
    parent_dir: str = ""
    rel_path: str = ""
    extension: str = ""
    size_bytes: int = 0
    modified_time: float = 0.0
    root_id: str = ""
    root_path: str = ""
    depth: int = 0

    @property
    def norm_path(self):
        return os.path.normcase(os.path.normpath(self.full_path))


@dataclass
class ScanResult:
    """一次扫描的完整结果（真实数据 + 异常汇总）。"""

    candidates: list = field(default_factory=list)     # 全部候选（条件后）
    selected: list = field(default_factory=list)       # 分组排序选取后
    warnings: list = field(default_factory=list)       # [(路径, 原因)]
    scanned_dirs: int = 0
    cancelled: bool = False
    elapsed: float = 0.0
    fingerprint: str = ""                              # 配置指纹（过期判定）
    roots: tuple = ()

    @property
    def discovered_count(self):
        return len(self.candidates)

    @property
    def selected_count(self):
        return len(self.selected)

    @property
    def unselected_count(self):
        return len(self.candidates) - len(self.selected)


# ----------------------------------------------------------------------
# 配置
# ----------------------------------------------------------------------
def new_config(roots=()):
    """工程发现方案骨架。"""
    return {
        "roots": list(roots),
        "recursive": True,
        "skip_hidden": False,
        "follow_symlinks": False,
        "candidate_extensions": list(HIP_EXTENSIONS),
        "conditions": {
            "id": "grp_root",
            "enabled": True,
            "logic": "AND",
            "conditions": [],
            "branches": [],
        },
        "group_by": GROUP_BY_ROOT,
        "sort_by": SORT_MODIFIED,
        "sort_direction": "desc",
        "selection": {"mode": SELECT_TOP_N, "count": 1},
    }


def config_fingerprint(config):
    """配置指纹：扫描结果与配置绑定，改配置即过期。"""
    import hashlib
    import json
    payload = {
        "roots": sorted(os.path.normcase(os.path.normpath(r))
                        for r in config.get("roots") or []),
        "recursive": bool(config.get("recursive", True)),
        "skip_hidden": bool(config.get("skip_hidden", False)),
        "follow_symlinks": bool(config.get("follow_symlinks", False)),
        "candidate_extensions": sorted(
            config.get("candidate_extensions") or []),
        "conditions": config.get("conditions"),
        "group_by": config.get("group_by"),
        "sort_by": config.get("sort_by"),
        "sort_direction": config.get("sort_direction"),
        "selection": config.get("selection"),
    }
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# ----------------------------------------------------------------------
# 工程筛选方案存储（一个方案一个 JSON；独立于打包方案库 Package_Profiles）
# ----------------------------------------------------------------------
DISCOVERY_SCHEMA_VERSION = 1
PROFILE_DIR_NAME = "Discovery_Profiles"

_BAD_NAME_RE = re.compile(r'[\\/:*?"<>|]')
_DEFAULT_PROFILE_DIR = None
_PROFILE_DIR_LOCK = threading.Lock()


def default_profile_dir():
    """工程筛选方案库默认目录（懒取，不在 import 期碰文件系统）。"""
    global _DEFAULT_PROFILE_DIR
    with _PROFILE_DIR_LOCK:
        if _DEFAULT_PROFILE_DIR is None:
            _DEFAULT_PROFILE_DIR = str(SETTINGS_DIR / PROFILE_DIR_NAME)
        return _DEFAULT_PROFILE_DIR


def _sanitize_name(name):
    """方案名 → 合法文件名片段（显示保留原名）。"""
    cleaned = _BAD_NAME_RE.sub("_", str(name or "").strip())
    cleaned = cleaned.strip(". ")
    return cleaned[:64] or "discovery"


def profile_path(name, directory=None):
    """方案名 → 文件路径。"""
    base = directory or default_profile_dir()
    return os.path.join(base, _sanitize_name(name) + ".json")


def _atomic_write(path, data):
    """临时文件 + ``os.replace`` 原子写；失败抛 OSError 由调用方处理。"""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = "{}.~tmp{}_{}".format(path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def save_config_profile(config, path=None, directory=None, name=None):
    """落盘，返回 ``(路径, 错误文本)``；成功时错误文本为空串。

    自动刷新 ``updated_at`` 与配置指纹。写盘失败不抛——调用方拿错误文本
    决定 UI 反馈（异常逃出 Qt 槽会零反馈）。
    """
    data = copy.deepcopy(config)
    if name:
        data["name"] = name
    data["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    data["schema_version"] = DISCOVERY_SCHEMA_VERSION
    data["fingerprint"] = config_fingerprint(data)
    target = path or profile_path(data.get("name", ""), directory)
    try:
        _atomic_write(target, data)
    except OSError as exc:
        log.debug("保存工程筛选方案失败 %s: %s", target, exc)
        return target, str(exc)
    return target, ""


def load_config_profile(path):
    """读一个方案；缺失/损坏/顶层非对象一律 ``None``。

    不留底改名——方案文件是用户资产，损坏时**不自动覆盖**（与
    ``profile.load_profile`` 同一策略）。
    """
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        log.debug("读取工程筛选方案失败 %s: %s", path, exc)
        return None
    return data if isinstance(data, dict) else None


def list_config_profiles(directory=None):
    """枚举方案库，返回 ``[{"name", "path", "config"}]``（按名称排序）。

    单个文件损坏不影响其余（跳过 + 记 debug）。
    """
    base = directory or default_profile_dir()
    if not os.path.isdir(base):
        return []
    items = []
    try:
        names = sorted(os.listdir(base))
    except OSError as exc:
        log.debug("枚举工程筛选方案库失败 %s: %s", base, exc)
        return []
    for filename in names:
        if not filename.lower().endswith(".json") or ".~tmp" in filename:
            continue
        path = os.path.join(base, filename)
        data = load_config_profile(path)
        if data is None:
            continue
        items.append({
            "name": data.get("name") or os.path.splitext(filename)[0],
            "path": path,
            "config": data,
        })
    return items


# ----------------------------------------------------------------------
# 字段取值与条件判定
# ----------------------------------------------------------------------
def field_values(candidate, now=None):
    """候选的全部字段值。"""
    return {
        "file_name": candidate.file_name,
        "full_path": candidate.full_path,
        "rel_path": candidate.rel_path,
        "parent_dir": candidate.parent_dir,
        "extension": candidate.extension,
        "size_bytes": candidate.size_bytes,
        "modified_time": candidate.modified_time,
        "root_id": candidate.root_id,
        "depth": candidate.depth,
    }


def _norm_text(value):
    return str(value or "").replace("\\", "/").lower()


def test_condition(condition, values, now=None):
    """单条条件 → bool。字段未注册/运算符不支持 → False。"""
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

    if kind in ("number", "date"):
        return _test_number(op, actual, raw_value,
                            kind == "date", now)
    # enum / string
    if op in (OP_IN, OP_NOT_IN):
        try:
            candidates = [_norm_text(v) for v in raw_value]
        except TypeError:
            return False
        hit = _norm_text(actual) in candidates
        return hit if op == OP_IN else not hit
    left = _norm_text(actual)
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
    return False


def _test_number(op, actual, raw_value, is_date=False, now=None):
    try:
        left = float(actual)
    except (TypeError, ValueError):
        return False
    if op == OP_WITHIN_DAYS:
        if not is_date:
            return False
        try:
            days = float(raw_value)
        except (TypeError, ValueError):
            return False
        current = now if now is not None else time.time()
        return (current - left) <= days * 86400.0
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


def eval_group(group, values, now=None, depth=0):
    """条件组 → (是否命中, 命中的条件 ID)。嵌套上限 2 层。

    **空组返回 (False, ())**——与 ``rules.eval_group`` 一致。但工程发现的
    默认语义是「无条件 = 不过滤」，所以 :func:`scan` 对空条件组**跳过判定**
    直接放行（见 ``_is_empty_group``）；资产规则那边空纳入组必须不命中
    （未命中纳入规则要走默认策略）。
    """
    if not group or not group.get("enabled", True):
        return False, ()
    conditions = group.get("conditions") or []
    branches = group.get("branches") or [] if depth < 2 else []
    logic = (group.get("logic") or "AND").upper()
    hits, misses = [], []
    for condition in conditions:
        (hits if test_condition(condition, values, now)
         else misses).append(condition.get("id", ""))
    for branch in branches:
        ok, ids = eval_group(branch, values, now, depth + 1)
        if ok:
            hits.extend(ids)
        else:
            misses.append(branch.get("id", ""))
    if logic == "OR":
        return (bool(hits), tuple(hits)) if hits else (False, ())
    if not conditions and not branches:
        return False, ()
    if misses:
        return False, ()
    return True, tuple(hits)


def _is_empty_group(group):
    """条件组是否一条条件都没有（递归看分支）。"""
    if not group:
        return True
    if group.get("conditions"):
        return False
    return all(_is_empty_group(branch) for branch in group.get("branches") or [])


# ----------------------------------------------------------------------
# 扫描
# ----------------------------------------------------------------------
def _is_hidden(name):
    return name.startswith(".") or (os.name == "nt" and _is_win_hidden(name))


def _is_win_hidden(name):
    """Windows 隐藏属性（只读属性位，失败按非隐藏处理）。"""
    try:
        import stat
        return bool(os.stat(name).st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN)
    except (OSError, AttributeError):
        return False


def scan(config, progress=None, should_cancel=None):
    """执行扫描，返回 :class:`ScanResult`。

    异常**不静默**：根目录不存在/无权限/超长路径/网络盘断开都记进
    ``warnings``，不让整个扫描无提示失败。取消时保留已完成的部分结果并标
    ``cancelled``（调用方必须显示「不完整」）。

    重叠根目录：同一规范化路径只生成一个候选项，归属取**最具体（最长匹配）**
    根目录，避免重复分组。
    """
    started = time.time()
    result = ScanResult(fingerprint=config_fingerprint(config),
                        roots=tuple(config.get("roots") or []))
    extensions = tuple(
        e.lower() for e in (config.get("candidate_extensions")
                            or HIP_EXTENSIONS))
    recursive = bool(config.get("recursive", True))
    skip_hidden = bool(config.get("skip_hidden", False))
    follow_links = bool(config.get("follow_symlinks", False))
    now = started

    # 规范化根目录，按长度降序（最长匹配优先）
    roots = []
    for index, raw in enumerate(config.get("roots") or []):
        path = os.path.normpath(raw)
        if not os.path.isdir(path):
            result.warnings.append((raw, "根目录不存在或不是目录"))
            continue
        roots.append((os.path.normcase(path), path, "root_{}".format(index)))
    roots.sort(key=lambda item: -len(item[0]))

    seen = set()

    def _own_root(full_norm):
        for norm, path, root_id in roots:
            if full_norm == norm or full_norm.startswith(norm + os.sep):
                return path, root_id
        return "", ""

    for norm_root, root_path, root_id in roots:
        if should_cancel is not None and should_cancel():
            result.cancelled = True
            break
        walked = []
        try:
            if recursive:
                for dirpath, dirnames, filenames in os.walk(
                        root_path, followlinks=follow_links):
                    # backup/ 等排除目录在遍历期剪枝：不进入、不产生候选
                    # （放在 walk 循环内才真正阻止下探，事后过滤只是白走）。
                    dirnames[:] = [d for d in dirnames
                                   if d.lower() not in EXCLUDED_DIR_NAMES]
                    walked.append((dirpath, dirnames, filenames))
            else:
                try:
                    with os.scandir(root_path) as entries:
                        names = [e.name for e in entries if e.is_file()]
                        dirs = [e.name for e in entries if e.is_dir()]
                    walked.append((root_path, dirs, names))
                except OSError as exc:
                    result.warnings.append((root_path, str(exc)))
                    continue
        except OSError as exc:
            result.warnings.append((root_path, str(exc)))
            continue

        for dirpath, dirnames, filenames in walked:
            if should_cancel is not None and should_cancel():
                result.cancelled = True
                break
            result.scanned_dirs += 1
            if skip_hidden:
                dirnames[:] = [d for d in dirnames if not _is_hidden(
                    os.path.join(dirpath, d))]
            for filename in filenames:
                ext = os.path.splitext(filename)[1].lower()
                if ext not in extensions:
                    continue
                full = os.path.join(dirpath, filename)
                norm = os.path.normcase(os.path.normpath(full))
                if norm in seen:
                    continue          # 重叠根目录：同一路径只收一次
                seen.add(norm)
                if skip_hidden and _is_hidden(full):
                    continue
                try:
                    stat = os.stat(full)
                except OSError as exc:
                    result.warnings.append((full, str(exc)))
                    continue
                owner_path, owner_id = _own_root(norm)
                try:
                    rel = os.path.relpath(full, owner_path or root_path)
                except ValueError:
                    rel = filename
                depth = 0
                if owner_path:
                    try:
                        depth = len(os.path.relpath(
                            dirpath, owner_path).split(os.sep))
                    except ValueError:
                        depth = 0
                candidate = Candidate(
                    full_path=full, file_name=filename,
                    parent_dir=dirpath, rel_path=rel.replace("\\", "/"),
                    extension=ext, size_bytes=stat.st_size,
                    modified_time=stat.st_mtime,
                    root_id=owner_id or root_id,
                    root_path=owner_path or root_path, depth=depth)
                values = field_values(candidate, now)
                if _is_empty_group(config.get("conditions")):
                    ok = True      # 无条件 = 不过滤（工程发现的默认语义）
                else:
                    ok, _ids = eval_group(config.get("conditions"), values, now)
                if ok:
                    result.candidates.append(candidate)
                if progress is not None:
                    progress(result.scanned_dirs, len(result.candidates))
            if result.cancelled:
                break
        if result.cancelled:
            break

    result.selected = select(result.candidates, config)
    result.elapsed = time.time() - started
    return result


# ----------------------------------------------------------------------
# 分组排序与选取
# ----------------------------------------------------------------------
def _sort_key(candidate, sort_by):
    if sort_by == SORT_MODIFIED:
        return candidate.modified_time
    if sort_by == SORT_SIZE:
        return candidate.size_bytes
    if sort_by == SORT_NAME:
        return candidate.file_name.lower()
    return candidate.full_path.lower()


def _group_key(candidate, group_by):
    if group_by == GROUP_BY_ROOT:
        return candidate.root_id or candidate.root_path
    if group_by == GROUP_BY_DIR:
        return os.path.normcase(os.path.normpath(candidate.parent_dir))
    return ""


def select(candidates, config):
    """分组排序并按每组保留 N 个选取。

    相同排序值用**规范化完整路径**稳定次级排序，保证重复扫描结果稳定。
    """
    group_by = config.get("group_by", GROUP_BY_ROOT)
    sort_by = config.get("sort_by", SORT_MODIFIED)
    descending = (config.get("sort_direction") or "desc").lower() == "desc"
    selection = config.get("selection") or {}
    mode = selection.get("mode", SELECT_ALL)
    try:
        count = int(selection.get("count", 1))
    except (TypeError, ValueError):
        count = 1

    def _ordered(items):
        # 主排序 + 稳定次级（规范化路径）；次级始终升序，保证可复现
        return sorted(items,
                      key=lambda c: (_sort_key(c, sort_by), c.norm_path),
                      reverse=descending) if descending else sorted(
            items, key=lambda c: (_sort_key(c, sort_by), c.norm_path))

    if mode == SELECT_GLOBAL_TOP_N:
        ordered = _ordered(list(candidates))
        return ordered[:max(count, 0)] if count > 0 else ordered

    groups = {}
    for candidate in candidates:
        groups.setdefault(_group_key(candidate, group_by), []).append(candidate)

    selected = []
    for key in sorted(groups):
        ordered = _ordered(groups[key])
        if mode == SELECT_TOP_N:
            selected.extend(ordered[:max(count, 0)])
        else:
            selected.extend(ordered)
    return selected


# ----------------------------------------------------------------------
# 校验
# ----------------------------------------------------------------------
def validate_config(config):
    """校验工程发现方案，返回问题列表（空 = 通过）。"""
    problems = []
    if not config.get("roots"):
        problems.append("未添加任何根目录")
    if config.get("group_by") not in GROUP_MODES:
        problems.append("未知分组方式 {!r}".format(config.get("group_by")))
    if config.get("sort_by") not in SORT_FIELDS:
        problems.append("未知排序字段 {!r}".format(config.get("sort_by")))
    if (config.get("sort_direction") or "").lower() not in ("asc", "desc"):
        problems.append("未知排序方向 {!r}".format(config.get(
            "sort_direction")))
    selection = config.get("selection") or {}
    if selection.get("mode") not in SELECT_MODES:
        problems.append("未知选取方式 {!r}".format(selection.get("mode")))
    if selection.get("mode") in (SELECT_TOP_N, SELECT_GLOBAL_TOP_N):
        try:
            if int(selection.get("count", 1)) < 1:
                problems.append("每组保留数量必须 ≥ 1")
        except (TypeError, ValueError):
            problems.append("每组保留数量不是整数")
    for extension in config.get("candidate_extensions") or []:
        if not str(extension).startswith("."):
            problems.append("扩展名必须带前导点: {!r}".format(extension))

    def _check(group, where, depth=0):
        if depth > 2:
            problems.append("{}: 条件组嵌套超过 2 层".format(where))
            return
        for ci, condition in enumerate(group.get("conditions") or []):
            name = condition.get("field", "")
            op = condition.get("op", "")
            spec = FIELDS.get(name)
            if spec is None:
                problems.append("{}.条件[{}]: 未注册字段 {!r}".format(
                    where, ci, name))
                continue
            if op not in spec["ops"]:
                problems.append(
                    "{}.条件[{}]: 字段 {!r} 不支持运算符 {!r}".format(
                        where, ci, name, op))
                continue
            if op == OP_BETWEEN:
                value = condition.get("value")
                if not isinstance(value, (list, tuple)) or len(value) != 2:
                    problems.append(
                        "{}.条件[{}]: between 需要 [低, 高] 两个值".format(
                            where, ci))
        for bi, branch in enumerate(group.get("branches") or []):
            _check(branch, "{}.分支[{}]".format(where, bi), depth + 1)

    _check(config.get("conditions"), "文件匹配条件")
    return problems
