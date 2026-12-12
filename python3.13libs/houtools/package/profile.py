"""方案库：一个方案一个 JSON 文件（筛选规则 + 行为规则，一个整体）。

设计文档 §6。默认存 ``constants.SETTINGS_DIR / Package_Profiles /``，可另存到
任意位置（分享/随工程走）。

**不走 ``core.settings.JsonStore``**：它的路径硬编码 ``SETTINGS_DIR /
filename``（``core/settings.py:72``），且是「单文件多键 + 脏键合并」模型；
方案库是「一个方案一个文件」的集合，枚举/分享/导入导出天然简单。这里自建
目录 + 原子写（临时文件 + ``os.replace``），与 ``JsonStore._save_locked``
同一手法。

**指纹** ``fingerprint``：规则内容的稳定哈希。判定「已验证」只看指纹是否
与验证时一致——规则改了旧验证结果即失效（规划稿 §4.2）。

无 hou / 无 Qt 依赖，可无头测试。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
import time
import uuid

from houtools.core.constants import SETTINGS_DIR
from houtools.core.log import get_logger

log = get_logger("package.profile")

SCHEMA_VERSION = 1
PROFILE_DIR_NAME = "Package_Profiles"

# 文件名净化：与 paths._PKG_NAME_RE 同类（Windows 非法字符）
_BAD_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

_INIT_LOCK = threading.Lock()
_DEFAULT_DIR = None


def default_dir():
    """方案库默认目录（懒建，不在 import 期碰文件系统）。"""
    global _DEFAULT_DIR
    with _INIT_LOCK:
        if _DEFAULT_DIR is None:
            _DEFAULT_DIR = str(SETTINGS_DIR / PROFILE_DIR_NAME)
        return _DEFAULT_DIR


def _sanitize_name(name):
    """方案名 → 合法文件名片段（保留原名用于显示）。"""
    cleaned = _BAD_NAME_RE.sub("_", str(name or "").strip())
    cleaned = cleaned.strip(". ")
    return cleaned[:64] or "profile"


# ----------------------------------------------------------------------
# 构造与默认值
# ----------------------------------------------------------------------
def new_profile(name="未命名方案"):
    """新建方案骨架（不落盘）。"""
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    return {
        "schema_version": SCHEMA_VERSION,
        "id": uuid.uuid4().hex,
        "name": name,
        "default_unmatched_action": "exclude",
        "include_rules": [],
        "exclude_rules": [],
        "behavior_rules": [],
        "output_policy": {
            "root_mode": "hip_relative",
            "directory_mapping": "preserve_relative",
        },
        "created_at": now,
        "updated_at": now,
    }


def new_group(logic="AND"):
    """新建条件组骨架。"""
    return {
        "id": "grp_" + uuid.uuid4().hex[:12],
        "enabled": True,
        "logic": logic,
        "conditions": [],
        "branches": [],
    }


def new_condition(field="category", op="eq", value=""):
    """新建条件行骨架。"""
    return {
        "id": "cond_" + uuid.uuid4().hex[:12],
        "field": field,
        "op": op,
        "value": value,
    }


def new_behavior(name="", action_type="frames", who=None, **params):
    """新建行为规则骨架。"""
    action = {"type": action_type}
    action.update(params)
    return {
        "id": "beh_" + uuid.uuid4().hex[:12],
        "enabled": True,
        "name": name,
        "action": action,
        "who": who if who is not None else new_group("AND"),
    }


# ----------------------------------------------------------------------
# 内置方案「全部打包」（批量面板默认首项，2026-12-12 用户拍板）
# ----------------------------------------------------------------------
ALL_PACK_NAME = "全部打包"
ALL_PACK_SENTINEL = "builtin:all-pack"   # 下拉里的哨兵 data，不对应磁盘文件


def builtin_all_pack():
    """内置方案「全部打包」：纳入所有扫描到的资产，不带行为规则。

    批量无人值守必须有规则替人决定，"全都要"也是一套规则——空规则集 +
    未匹配默认纳入 = 全进包（``evaluate_all`` 全命中，行为层默认全量
    选中）。**不落盘**：代码即定义，不与用户方案库互踩；批量链路按
    ``ALL_PACK_SENTINEL`` 识别（batch.py 取 id/指纹、batch_worker 加载），
    用户方案照常读 JSON。
    """
    data = new_profile(ALL_PACK_NAME)
    data["id"] = "builtin-all-pack"
    data["default_unmatched_action"] = "include"
    data["fingerprint"] = fingerprint(data)
    return data


# ----------------------------------------------------------------------
# 指纹
# ----------------------------------------------------------------------
def fingerprint(profile):
    """规则内容的稳定指纹（不含 id / 时间戳 / 名称）。

    只取影响判定的字段：默认策略、纳入/排除规则、行为规则。JSON 序列化用
    ``sort_keys`` 保证同内容同指纹——规则顺序有意义（行为按顺序执行），所以
    **不排序列表**，只排序字典键。
    """
    payload = {
        "schema_version": profile.get("schema_version", SCHEMA_VERSION),
        "default_unmatched_action": profile.get(
            "default_unmatched_action", "exclude"),
        "include_rules": profile.get("include_rules") or [],
        "exclude_rules": profile.get("exclude_rules") or [],
        "behavior_rules": profile.get("behavior_rules") or [],
    }
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def with_fingerprint(profile):
    """返回带最新指纹的副本（不改原对象）。"""
    out = copy.deepcopy(profile)
    out["fingerprint"] = fingerprint(out)
    return out


# ----------------------------------------------------------------------
# 读写
# ----------------------------------------------------------------------
def _atomic_write(path, data):
    """临时文件 + ``os.replace`` 原子写；失败抛 OSError 由调用方处理。"""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = "{}.~tmp{}_{}".format(path, os.getpid(),
                                threading.get_ident())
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


def profile_path(name, directory=None):
    """方案名 → 文件路径。"""
    base = directory or default_dir()
    return os.path.join(base, _sanitize_name(name) + ".json")


def save_profile(profile, path=None, directory=None, name=None):
    """落盘，返回 ``(路径, 错误文本)``。成功时错误文本为空串。

    自动刷新 ``updated_at`` 与 ``fingerprint``。写盘失败不抛——调用方拿
    错误文本决定 UI 反馈（异常逃出 Qt 槽会零反馈）。
    """
    data = copy.deepcopy(profile)
    if name:
        data["name"] = name
    data["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    data["schema_version"] = SCHEMA_VERSION
    data["fingerprint"] = fingerprint(data)
    target = path or profile_path(data.get("name", ""), directory)
    try:
        _atomic_write(target, data)
    except OSError as exc:
        log.debug("保存方案失败 %s: %s", target, exc)
        return target, str(exc)
    return target, ""


def load_profile(path):
    """读一个方案文件；缺失/损坏/顶层非对象一律返回 ``None``。

    不留底改名——方案文件是用户资产，损坏时**不自动覆盖**，让用户自己看到
    原文件（与 ``JsonStore`` 的 ``.bak`` 留底策略不同：那里是配置，这里是
    可能含大量规则劳动的文档）。
    """
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        log.debug("读取方案失败 %s: %s", path, exc)
        return None
    if not isinstance(data, dict):
        return None
    return migrate(data)


def migrate(data):
    """按 ``schema_version`` 迁移到当前版本。

    当前只有 v1；未来加版本时在这里补迁移分支。未知高版本**原样返回**（不
    降级破坏），由调用方决定是否拒绝加载。
    """
    version = data.get("schema_version", 1)
    if version > SCHEMA_VERSION:
        return data
    out = dict(data)
    out.setdefault("default_unmatched_action", "exclude")
    out.setdefault("include_rules", [])
    out.setdefault("exclude_rules", [])
    out.setdefault("behavior_rules", [])
    out.setdefault("output_policy", {
        "root_mode": "hip_relative",
        "directory_mapping": "preserve_relative",
    })
    out["schema_version"] = SCHEMA_VERSION
    return out


def list_profiles(directory=None):
    """枚举方案库，返回 ``[{"name", "path", "profile"}]``（按名称排序）。

    单个文件损坏不影响其余（跳过 + 记 debug）。
    """
    base = directory or default_dir()
    if not os.path.isdir(base):
        return []
    items = []
    try:
        names = sorted(os.listdir(base))
    except OSError as exc:
        log.debug("枚举方案库失败 %s: %s", base, exc)
        return []
    for filename in names:
        if not filename.lower().endswith(".json"):
            continue
        if ".~tmp" in filename:
            continue
        path = os.path.join(base, filename)
        profile = load_profile(path)
        if profile is None:
            continue
        items.append({
            "name": profile.get("name") or os.path.splitext(filename)[0],
            "path": path,
            "profile": profile,
        })
    items.sort(key=lambda item: item["name"])
    return items


def delete_profile(path):
    """删除方案文件；返回是否成功。"""
    try:
        os.remove(path)
        return True
    except OSError as exc:
        log.debug("删除方案失败 %s: %s", path, exc)
        return False


def duplicate_profile(profile, new_name):
    """复制方案（换新 id 与名称，规则 ID 保持不变——规则 ID 用于报告追溯，
    同一套规则的副本共享 ID 是有意的）。"""
    out = copy.deepcopy(profile)
    out["id"] = uuid.uuid4().hex
    out["name"] = new_name
    out["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    out["updated_at"] = out["created_at"]
    out.pop("fingerprint", None)
    return out
