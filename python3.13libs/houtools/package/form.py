"""资产形态派生、帧号提取与体积计算（纯函数层，无 hou 依赖）。

规则引擎的字段来源（设计文档 §3）。三个能力：

- **形态派生** ``form_of``：``single`` / ``sequence`` / ``udim`` / ``missing``。
  **不能复用** ``Ref.is_sequence``（只读 ``token``）——UDIM 会被误归序列，
  「序列模板但磁盘只有 1 帧」会被误归单帧。派生规则见 ``form_of``。
- **帧号提取** ``frame_numbers``：``{帧号: 文件路径}``，用与
  ``collect._digit_files`` **相同的 stem/ext 切分**，保证「只打包 1001」
  命中的文件与扫描 glob 的口径一致。首文件名不匹配帧模式时返回 ``None``。
- **体积** ``total_size``：按目录分组用 ``os.scandir`` **一次遍历**取大小
  （实测 2000 帧：逐文件 ``getsize`` 0.132s vs scandir 0.005s，差 26 倍）。

本模块**不修改任何 Ref**——``ref.files`` 必须保持扫描原样。行为规则只读
这些派生结果，产出独立的「选中文件集」（设计文档 §4.4）。
"""

from __future__ import annotations

import os
import re

from houtools.package import paths

# 形态取值（规则引擎 form 字段的枚举）
FORM_SINGLE = "single"
FORM_SEQUENCE = "sequence"
FORM_UDIM = "udim"
FORM_MISSING = "missing"

FORM_VALUES = (FORM_SINGLE, FORM_SEQUENCE, FORM_UDIM, FORM_MISSING)

# 键 → 中文显示标签（UI 下拉/表格用；存储与校验仍是键）
FORM_LABELS = {
    FORM_SINGLE: "单帧",
    FORM_SEQUENCE: "序列帧",
    FORM_UDIM: "UDIM",
    FORM_MISSING: "缺失",
}

# 帧文件名切分：与 collect._FRAME_NAME_RE 同款（<主体><数字><.扩展名链>）。
# 数字段带可选负号：Houdini $F4 写负帧是 -001，负号计入 4 位宽（hython 实证）。
# 负号若留在 stem 里，帧模板反推会把 $F4 算成 $F3（2026-12-07 用户实测）。
# 这里独立编译一份而不是 import collect._FRAME_NAME_RE：collect 顶层
# 依赖 tools.open_cache_folder 等模块，形态派生应当零依赖可无头测试；
# 两处口径必须保持一致，改动任一处都要同步另一处（见 _frame_split）。
_FRAME_NAME_RE = re.compile(
    r"^(?P<stem>.*?)(?P<digits>-?\d+)(?P<ext>\.[A-Za-z][A-Za-z0-9.]*)$")


def _frame_split(name):
    """文件名 → (stem, ext)；不匹配帧模式返回 None。

    ``cache.0001.bgeo.sc`` → ``("cache.", ".bgeo.sc")``。扩展名链至少以字母
    开头，这样 ``sim_v1.0001.bgeo.sc`` 只匹配 0001 + .bgeo.sc（v1 不当帧号）。
    """
    match = _FRAME_NAME_RE.match(os.path.basename(name or ""))
    if match is None:
        return None
    return match.group("stem"), match.group("ext")


def form_of(ref):
    """派生形态（设计文档 §3.2）。

    判定顺序刻意如此：

    1. ``token`` 是 ``<UDIM>`` → ``udim``（UDIM 模板不是帧序列）。
    2. 磁盘多个文件 → ``sequence``（**即使 token 为空**：缓存目录行的 token
       是按首帧文件名猜的，猜不中也不能把多帧判成单帧）。
    3. 单文件 + 有帧 token → ``sequence``（模板是序列，磁盘只渲了 1 帧）。
    4. 单文件 + 无 token → ``single``。
    5. 无文件 → ``missing``（不参与形态判定）。

    ``ref`` 鸭子类型：只读 ``token`` 与 ``files``（测试可喂 SimpleNamespace）。
    """
    token = getattr(ref, "token", "") or ""
    files = getattr(ref, "files", None) or []
    if token == paths.UDIM_TOKEN:
        return FORM_UDIM
    if len(files) > 1:
        return FORM_SEQUENCE
    if not files:
        return FORM_MISSING
    return FORM_SEQUENCE if token else FORM_SINGLE


def on_disk_frames(ref):
    """磁盘上实际存在的文件数（形态的子属性）。"""
    return len(getattr(ref, "files", None) or [])


def frame_numbers(ref):
    """``{帧号: 文件绝对路径}``；提取不了返回 ``None``。

    用与 ``collect._digit_files`` 相同的 stem/ext 切分逐文件匹配，负帧号
    已被 ``-?`` 覆盖。任一文件匹配不上即整体返回 ``None``（宁可判"提取不了"
    也不给半套帧号——「只打包 1001」拿半套帧号会静默漏文件）。

    UDIM 的 Tile 号（1001–1999）走同一套切分，由调用方按形态解释语义。
    """
    files = getattr(ref, "files", None) or []
    if not files:
        return None
    split = _frame_split(files[0])
    if split is None:
        return None
    stem, ext = split
    rx = re.compile("^" + re.escape(stem) + r"(-?[0-9]+)" +
                    re.escape(ext) + "$", re.IGNORECASE)
    result = {}
    for path in files:
        match = rx.match(os.path.basename(path))
        if match is None:
            return None
        result[int(match.group(1))] = path
    return result


def pick_frames(ref, wanted):
    """按帧号挑文件，返回选中的绝对路径列表（保持 ``ref.files`` 原顺序）。

    ``wanted`` 是帧号集合（可迭代）。**提取不了帧号时返回空列表**——调用方
    据此记「指定帧行为不适用」并跳过该行为（设计文档 §4.4）。指定帧不存在
    同样返回空列表，不回退全带（静默全带会让包体量失控）。

    帧号 → 路径的映射由 ``frame_numbers`` 提供；这里按 ``ref.files`` 原顺序
    过滤，输出顺序与扫描结果一致（报告与复制计划都依赖这个顺序）。
    """
    numbers = frame_numbers(ref)
    if numbers is None:
        return []
    wanted = set(wanted)
    # numbers 是 {帧号: 路径}；反查路径 → 帧号才能按 files 原顺序过滤
    by_path = {path: number for number, path in numbers.items()}
    return [path for path in (getattr(ref, "files", None) or [])
            if by_path.get(path) in wanted]


def _dir_sizes(directory):
    """一次 scandir 取该目录下全部文件大小 ``{basename: size}``。

    读不到目录返回空 dict（调用方按「体积未知」处理，不抛异常——网络盘
    断开/权限不足不该让整条规则判定炸掉）。
    """
    try:
        with os.scandir(directory) as entries:
            sizes = {}
            for entry in entries:
                try:
                    if entry.is_file():
                        sizes[entry.name] = entry.stat().st_size
                except OSError:
                    continue
            return sizes
    except OSError:
        return {}


def total_size(ref):
    """引用全部文件的总体积（字节）。

    按目录分组用 ``os.scandir`` 一次遍历（实测比逐文件 stat 快 26 倍），
    同一目录只遍历一次。取不到大小的文件不计入——返回值是**已知体积之和**，
    规则条件按此比较；需要严格判定时调用方应另行确认文件存在性。

    体积按需计算，不缓存：scandir 已经足够快（2000 帧 0.005s），缓存要处理
    文件在扫描后被改动的失效问题，得不偿失。
    """
    files = getattr(ref, "files", None) or []
    if not files:
        return 0
    by_dir = {}
    for path in files:
        by_dir.setdefault(os.path.dirname(path), []).append(
            os.path.basename(path))
    total = 0
    for directory, names in by_dir.items():
        sizes = _dir_sizes(directory)
        for name in names:
            size = sizes.get(name)
            if size is None:
                # scandir 没覆盖到（大小写差异/刚被删）：单独 stat 兜底
                try:
                    total += os.path.getsize(os.path.join(directory, name))
                except OSError:
                    continue
            else:
                total += size
    return total
