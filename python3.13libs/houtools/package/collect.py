"""扫描当前 hip 的文件引用：手动引用的输入路径 + 节点缓存（filecache 等）。

规则（2026-12-08 用户定稿，当前状态）：

- **候选来源 = `hou.fileReferences()`**（官方 API，与业界成熟提交工具同源；
  hython 实测对比后用户拍板）：只收「文件引用」类型参数上的引用，不对
  全部字符串参数做启发式猜测——类型准确、零误报。
- **HDA 层 `_gather_hda_layer`**：非出厂 HDA（定义来源不在 `$HFS` 出厂
  目录、非 `sidefx_packages` 官方包、非内嵌）→ ① `.hda` 定义文件作为
  依赖收录（`parm_name` 为空，仅复制+内嵌）；② 实例上的普通 String 参数
  （spare 路径参数）定向扫描补回官方 API 盲区（FileReference 类型排除、
  bypassed/locked 跳过）。
- **缓存族分流**：缓存族节点（参数族判定，见 `_is_cache_family`）的
  `basedir`/`file`/`sopoutput` 走 `_filecache_action` 分流，只收一条；
  `loadfromdisk == 1`（读盘模式）才收录，写模式节点计入
  「未开启读取缓存」。
- **深度扫描输出参数（`deep_output`，勾选制）**：官方 API 对 `/out`
  Driver 节点的输出参数失明（实测连文件引用类型的 `sopoutput` 也不
  返回）——默认不遍历；勾「深度扫描输出参数」后按参数名
  （`sopoutput` / `vm_picture` / `picture` / `outputimage` 及
  `_EXTRA_OUTPUT_PARMS`）遍历启用节点补漏，与官方 API 结果按参数去重。
- **扩展名白名单**（2026-12-08 用户定稿，推翻启发式 + 排除黑名单）：
  值的小写形式 endswith `paths.WHITELIST_SUFFIXES`（72 项，含
  .usdc/.sim/.mp4/.py/.json 等补漏）才收；不在名单的后缀计入「未识别
  后缀」跳过统计，不静默。节点路径/目录/协议值没有白名单后缀，天然被挡。
- **输入引用**：只要手动填了值就收，文件不存在也列出来（标"缺失"，
  打包时跳过不复制不改写）。
- **表达式驱动**（keyframes 非空）的参数跳过（改静态值毁表达式）；唯一
  例外：被用户表达式接管的 filecache `sopoutput` 走「恢复默认表达式 +
  filemethod=1 + file」收回通道，帧模板由整段帧反推。
- **UDIM**：`texture.<UDIM>.exr` 这类贴图模板按 4 位 Tile 号（1001–1999）
  枚举复制，参数里保留 `<UDIM>` 模板（不同语义，不与 `$F` 混用）。
- **帧号由内嵌表达式算出**（``cam.`padzero(4,clamp($F4,950,1099))`.jpg``，
  Video to Sequence 给相机背景写的格式）：按当前帧把参数求值成具体文件，
  再按文件名段的结构 glob 整段帧；改写只换目录，文件名段（含表达式）原样保留。
- **两阶段扫描**：``gather()`` 只在主线程读 HOM（节点/参数/展开），
  ``resolve()`` 只做文件系统检查（isfile/glob/isdir）——后者可以放
  QThread，扫描大型工程/网络盘时不阻塞 GUI。``collect()`` 是两者串联，
  保留给无窗口调用。
- **目标唯一性**：``build_layout()`` 统一生成「每条引用的改写目标 + 复制
  计划」，同一个源目录只分配一个 assets 子目录；不同源目录展平后重名时
  自动加 ``_2/_3``，复制与改写共用这一份映射（不再各算各的）。
"""

from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass, field

from houtools.core.log import get_logger
from houtools.package import paths
from houtools.tools.open_cache_folder import _OUTPUT_PARMS

log = get_logger("package.collect")

# 具体帧文件名：<主体><数字><.扩展名链>，扩展名链至少以字母开头，
# 这样 sim_xxx_v1.0001.bgeo.sc 里只会匹配 0001 + .bgeo.sc（不会把 v1 当帧号）
# 数字段带可选负号：Houdini $F4 写负帧是 -001（负号计入 4 位宽，hython 实证）。
# 负号若留在 stem 里，帧模板反推会把 $F4 算成 $F3（2026-12-07 用户实测）。
_FRAME_NAME_RE = re.compile(
    r"^(?P<stem>.*?)(?P<digits>-?\d+)(?P<ext>\.[A-Za-z][A-Za-z0-9.]*)$")

# $HIP 下这些一级目录是 Houdini 自己的记账/备份目录，不打包
_SKIP_HIP_DIRS = {"galleries", "backup"}

# 名字不在 _OUTPUT_PARMS 里、但语义是"即将写出"的参数（默认只收已落盘的）
_EXTRA_OUTPUT_PARMS = {
    "dcmfilename", "vm_dcmfilename", "vm_dsmfilename",   # 深度/DSM 输出
    "productname", "savepath", "soho_diskfile",          # USD / IFD 输出
    # 【2026-12-08 全类型注册表实测补充】官方 API 对 /out Driver 节点的
    # 输出参数失明（连文件引用类型的 sopoutput 也不返回），深度扫描勾选
    # 后靠这些名字补漏
    "copoutput",                    # COP2 渲染（合成图输出）
    "lopoutput",                    # USD 保存节点（.usd 落盘）
    "outputfile",                   # Labs 烘焙类（uv_grid_texture 等 10 个类型）
    "soutputfile",                  # Arnold 渲染（sOutputFile，小写匹配）
}


@dataclass
class Ref:
    """一个参数位置上的文件引用。"""

    kind: str                  # "input" / "output"
    node_path: str
    parm_name: str             # 要改写的参数（filecache 是 basedir/sopoutput/file）
    raw: str                   # 展示用原始值（filecache 用 basedir 的 $HIP/$JOB 写法）
    abs_path: str = ""         # 具体文件；序列则为模板路径（含帧 token）
    token: str = ""            # 序列模板的帧 token（$F4 / <UDIM> / ...）
    files: list = field(default_factory=list)   # 实际存在的文件（绝对路径）
    in_hip: bool = False       # 位于当前 $HIP 内（展示/统计用）
    absolute_raw: bool = False  # 参数本身是绝对路径或 $VAR 写法
    rewrite_dir: bool = False  # True = 改的是目录参数（filecache basedir）
    basedir: str = ""          # rewrite_dir 时的目录绝对路径
    builtin: bool = False      # $HH/$HFS 内置引用（Houdini 安装目录资源）
    # 非空 = 文件名段由反引号表达式算出帧号：改写目标原样保留这一段，只换目录
    expr_tail: str = ""
    # sopoutput 被用户接管成表达式：收录+复制照常，改写走「恢复默认+
    # filemethod=1+file」收回通道（窗口 _reclaim_sopoutput）
    expr_locked: bool = False

    @property
    def is_sequence(self):
        return bool(self.token)

    @property
    def missing(self):
        return not self.files

    @property
    def label(self):
        base = "缓存" if self.kind == "output" else "引用"
        if not self.files:
            return base + "（缺失）"
        if self.token == paths.UDIM_TOKEN:
            return "{}（UDIM {} 块）".format(base, len(self.files))
        if self.is_sequence:
            return "{}（序列 {} 帧）".format(base, len(self.files))
        return base


@dataclass
class Candidate:
    """gather 阶段产物：只含 HOM 读到的内容，文件系统检查留给 resolve。"""

    kind: str
    node_path: str
    parm_name: str
    raw: str
    expanded: str
    abs_path: str
    token: str = ""
    absolute_raw: bool = False
    rewrite_dir: bool = False
    basedir: str = ""
    builtin: bool = False
    expr_tail: str = ""
    expr_locked: bool = False


def _hou():
    import hou
    return hou


def _node_bypassed(node):
    """``isBypassed`` 只有 SOP 等子类才有，网络容器（ObjNode/OpNode）没有
    这个方法——必须 getattr 探测，否则容器一抛异常会把整棵子树带死。"""
    bypass = getattr(node, "isBypassed", None)
    try:
        return bool(callable(bypass) and bypass())
    except Exception:
        return False


def _node_locked(node):
    """节点是否位于 locked HDA 内部（getattr 探测，同 _node_bypassed）。"""
    locked = getattr(node, "isInsideLockedHDA", None)
    try:
        return bool(callable(locked) and locked())
    except Exception:
        return False


def enabled_nodes():
    """遍历所有已启用节点（跳过 bypass 与 locked HDA 内部）。"""
    hou = _hou()
    for node in hou.node("/").allSubChildren():
        if _node_bypassed(node) or _node_locked(node):
            continue
        yield node


def _iter_string_parms(node):
    hou = _hou()
    for parm in node.parms():
        try:
            if parm.parmTemplate().type() != hou.parmTemplateType.String:
                continue
        except Exception:
            continue
        yield parm


def _looks_like_node_path(expanded):
    """/ 开头且末段无扩展名 → Houdini 节点路径（/obj/geo1/file1）。

    POSIX 形态绝对路径（/mnt/proj/a.jpg——Windows 上 os.path.isabs 返
    False、Houdini 文件参数视为绝对）末段带扩展名，不能误判成节点路径。
    """
    tail = expanded.rstrip("/").rpartition("/")[2]
    return bool(tail) and "." not in tail


def _is_noise(expanded, hip_dir):
    """节点路径 / 目录 / $HIP 记账目录 → 不是可打包的文件。

    注意：``$HFS``（Houdini 安装目录）里的引用**不再排除**——用户要求
    "满足条件的都要出现在列表里"，由勾选决定要不要打进去。
    """
    if expanded.startswith("/") and not expanded.startswith("//") \
            and _looks_like_node_path(expanded):
        return True                     # 节点路径 /obj/geo1/file1
    parent = os.path.dirname(expanded)
    hip = os.path.normpath(hip_dir)
    if paths.is_within(parent, hip):
        first = os.path.relpath(parent, hip).split(os.sep)[0].lower()
        if first in _SKIP_HIP_DIRS:
            return True
    return os.path.isdir(expanded)


def _norm_slash(path):
    """分隔符统一成正斜杠（匹配用）。

    ``$HIP`` 展开是 ``D:/...`` 正斜杠，Windows 上 ``glob.glob`` 返回的
    最后一层分隔符却是 ``\\``——严格正则若按原样拼 prefix，混合分隔符
    一条都匹配不上，序列全部误判"缺失"（2026-11-20 用户实测发现）。
    匹配前两边都归一成正斜杠，Windows/Linux 语义都不变。
    """
    return (path or "").replace(os.sep, "/")


def _digit_files(prefix, suffix):
    """严格数字序列：glob 之后再用 ``^prefix\\d+suffix$`` 二次过滤。

    只用 ``prefix*suffix`` 会把 ``sim.backup.bgeo.sc`` 这类文件一起收进来
    （报告 P3-01）。匹配在归一化分隔符后进行（见 _norm_slash）。
    """
    pattern = prefix + "*" + suffix
    # 负帧号 -003 的数字段含负号（Houdini $F<宽> 把负号计入位宽）
    rx = re.compile("^" + re.escape(_norm_slash(prefix)) + r"-?[0-9]+" +
                    re.escape(_norm_slash(suffix)) + "$", re.IGNORECASE)
    return sorted(f for f in glob.glob(pattern)
                  if os.path.isfile(f) and rx.match(_norm_slash(f)))


def _frames_from_path(path):
    """一个具体帧文件名 → 严格 glob 出同目录整段数字帧（filecache 用）。"""
    directory, name = os.path.split(path)
    match = _FRAME_NAME_RE.match(name)
    if match is None:
        return [path] if os.path.isfile(path) else []
    files = _digit_files(os.path.join(directory, match.group("stem")),
                         match.group("ext"))
    return files or ([path] if os.path.isfile(path) else [])


def _udim_files(expanded):
    """``texture.<UDIM>.exr`` → 枚举同目录 1001–1999 的 4 位 Tile。

    分隔符归一化后匹配（同 _digit_files：正斜杠展开路径 + Windows glob
    反斜杠返回值，不归一就是 0 Tile、整条 UDIM 误判缺失）。
    """
    expanded = _norm_slash(expanded)
    lowered = expanded.lower()
    index = lowered.find(paths.UDIM_TOKEN.lower())
    if index < 0:
        return []
    prefix = expanded[:index]
    suffix = expanded[index + len(paths.UDIM_TOKEN):]
    pattern = prefix + "*" + suffix
    # 用 [0-9] 而不是 \d：后者会匹配 Unicode 数字，帧/Tile 号只认 ASCII
    rx = re.compile("^" + re.escape(prefix) + r"([0-9]{4})" +
                    re.escape(suffix) + "$", re.IGNORECASE)
    found = []
    for candidate in glob.glob(pattern):
        if not os.path.isfile(candidate):
            continue
        match = rx.match(_norm_slash(candidate))
        # UDIM 规范只允许 1001–1999；只匹配 \d{4} 会把 0001/2001/9999
        # 这类别的 4 位数字序列误收进包（2026-11-19 合并后复审）
        if match and 1001 <= int(match.group(1)) <= 1999:
            found.append(_norm_slash(candidate))
    return sorted(found)


def _masked_files(expanded):
    """``foo.__HTFRAME__.exr`` → 只接受帧号位是纯数字的文件。"""
    prefix, sep, suffix = expanded.partition(paths.MARKER)
    if not sep:
        return []
    return _digit_files(prefix, suffix)


def archivable(full, real_pkg):
    """zip 归档边界：``realpath`` 后仍落在包目录内才允许写入。

    包内符号链接/junction 指向包外时返回 False（P2-02 复审）。抽成纯函数
    便于无头回归，也让文件与目录两种链接共用同一条判定。
    """
    try:
        return paths.is_within(os.path.realpath(full), real_pkg)
    except OSError:
        return False


def _gather_filecache(node, parm, include_output):
    """filecache：只取 basedir 一条引用（真实路径在 sopoutput）。"""
    import hou

    out_parm = node.parm("sopoutput")
    if out_parm is None:
        return None, None
    try:
        produced = out_parm.evalAsString()
    except Exception:
        return None, None
    if not produced:
        return None, None
    produced = os.path.normpath(hou.text.expandString(produced))
    try:
        if parm.keyframes():
            # basedir 表达式驱动：改写静态值破坏表达式（同 filecache_abs_path）
            return None, "expr"
    except Exception:
        pass
    try:
        basedir = os.path.normpath(hou.text.expandString(
            parm.evalAsString()))
    except Exception:
        return None, None
    if not basedir:
        return None, None
    token = ""
    if _FRAME_NAME_RE.match(os.path.basename(produced)):
        token = "$F"
    try:
        basedir_raw = parm.unexpandedString()
    except Exception:
        basedir_raw = parm.evalAsString()
    # 参数现值展示（2026-12-08 用户定稿，取代 2026-11-20 的「纯 basedir 原文」）：
    # 组合模式显示**完整缓存路径模式** = basedir 原文 + descriptivelabel 求值，
    # 如 `$HIP/geo/$HIPNAME.$OS_v1.$F4.bgeo.sc`——两个都是节点上的真实参数值
    # （参考业界成熟提交工具 的完整路径观感；hython 实测 descriptivelabel 求值
    # 就是干净的缓存文件名模式）。descriptivelabel 是表达式参数，
    # unexpandedString 会抛 OperationFailed，走 evalAsString；求值结果若已含
    # 路径分隔符（个别变体回显整条路径）就单独用，不再拼接。老版本节点没有
    # 该参数时回落 basedir 原文。直接模式（filemethod≠0）走 file 通用通道，
    # raw 本来就是完整路径，不经这里。注意：raw 只用于展示；扫描/复制一律
    # 走 expanded / abs_path / basedir。
    display_raw = basedir_raw or produced
    label_parm = node.parm("descriptivelabel")
    if basedir_raw and label_parm is not None:
        try:
            label = (label_parm.evalAsString() or "").strip()
        except Exception:
            label = ""
        if label:
            if "/" in label or "\\" in label:
                display_raw = label
            else:
                display_raw = basedir_raw.rstrip("/\\") + "/" + label.lstrip("/")
    return Candidate(
        kind="output",
        node_path=node.path(),
        parm_name=parm.name(),
        raw=display_raw,
        expanded=produced,
        abs_path=produced,
        token=token,
        absolute_raw=paths.needs_packaging(basedir_raw),
        rewrite_dir=True,
        basedir=basedir,
        builtin=paths.is_builtin_ref(basedir_raw),
    ), None


def _cache_loads_from_disk(node):
    """缓存节点是否开启 Load from Disk（读盘模式）。

    读盘模式 = 节点真正读取磁盘上的缓存文件（文件是打包依赖）；写模式的
    节点 cook 时会重新生成缓存，磁盘上的现成文件不是依赖——2026-12-08
    用户定稿：只有 ``loadfromdisk == 1`` 才收录缓存输出。参数缺失（老
    变体）按收录处理（保守，不丢依赖）。
    """
    parm = node.parm("loadfromdisk")
    if parm is None:
        return True
    try:
        return parm.eval() == 1
    except Exception:
        return True


def _filecache_action(node, name):
    """File Cache 节点收录分流（2026-12-07 用户定稿）。

    ``sopoutput`` 是唯一权威输出路径（求值即终值，两种模式都由它给出）：

    - sopoutput **非官方默认写法**（``isAtDefault()`` 为假 = 用户接管，
      改静态值或改表达式都算）→ 只收 sopoutput 整条路径，不再碰
      basedir/file（它们已与输出断联，收了只会重复计数）；
    - 官方默认表达式仍在 → 按 ``filemethod`` 分流：非零（直接模式
      Explicit）收 ``file``；零/缺参数（组合模式 Constructed 或老版本
      节点变体，能力探测）收 ``basedir``（现状逻辑）。

    返回 "sopoutput" / "file" / "dir" / None（None = 该参数跳过）。
    """
    if name not in ("basedir", "file", "sopoutput"):
        return None
    if not _cache_loads_from_disk(node):
        # 写模式（Load from Disk 未勾选）：cook 时重新生成缓存，磁盘上的
        # 现成文件不是依赖——2026-12-08 用户定稿，跳过收录
        return "write_mode"
    sop = node.parm("sopoutput")
    if sop is not None:
        try:
            if not sop.isAtDefault():
                return "sopoutput" if name == "sopoutput" else None
        except Exception:
            pass                       # 判不了就按默认表达式仍在处理
    fm = node.parm("filemethod")
    if fm is not None:
        try:
            if fm.evalAsInt() != 0:
                return "file" if name == "file" else None
        except Exception:
            pass
    return "dir" if name == "basedir" else None


def _frame_template_from_files(files):
    """具体帧文件列表 → (帧模板路径, 帧token)；推不出模板回退 (首文件, "")。

    供表达式接管的 sopoutput 改写通道使用：恢复默认后整条路径写进 `file`，
    必须保留逐帧语义（$F4/$F），不能冻结扫描时的当前帧号。

    - 所有帧数字段等宽且带前导零（0018/0019）→ ``$F<宽>``（padzero 语义）；
    - 数字段全部无前导零（数字串 == ``str(int(数字串))``，宽窄不一的未补齐
      序列也算）→ ``$F``（对已存在的每一帧都精确命中，``str(帧号)`` 原样）；
    - 单文件 / 数字段结构对不上 / 补齐宽窄混存 → (首文件, "")（保守：不猜
      模板，冻结扫描帧号）。

    **负帧号**：数字段含可选负号，``-001`` 是 4 位宽（Houdini ``$F4`` 的
    语义：负号计入位宽，hython 实证）。负号必须归进数字段而不是 stem，
    否则 ``-003/-002/-001`` 会被反推成 ``$F3``，正负混排序列更会因 stem
    不同而直接冻结首帧（2026-12-07 用户实测 bug）。
    """
    if not files:
        return "", ""
    first = files[0]
    if len(files) == 1:
        return first, ""
    directory, name = os.path.split(first)
    match = _FRAME_NAME_RE.match(name)
    if match is None:
        return first, ""
    stem, ext = match.group("stem"), match.group("ext")
    digits = []
    rx = re.compile("^" + re.escape(_norm_slash(stem)) + r"(-?[0-9]+)" +
                    re.escape(_norm_slash(ext)) + "$", re.IGNORECASE)
    for other in files:
        m = rx.match(os.path.basename(_norm_slash(other)))
        if m is None:
            return first, ""
        digits.append(m.group(1))
    if all(d == str(int(d)) for d in digits):
        # 未补齐序列：$F 对每一帧都原样命中（帧号 5 写 "5"，与源一致）
        token = "$F"
    else:
        width = len(digits[0])
        if len(set(len(d) for d in digits)) != 1:
            # 补齐宽窄混存（0018 与 18 同目录）：结构不自洽，保守回退
            return first, ""
        token = "$F{}".format(width) if width > 1 else "$F"
    return os.path.join(directory, stem + token + ext), token


def _gather_filecache_override(node, parm):
    """sopoutput 被用户接管（非官方默认写法）：它自己就是权威输出路径。

    真实路径 = sopoutput 求值结果——表达式内部怎么拼（file/basedir/
    basename 或任意自定义逻辑）都无所谓，求值即终值。分两种：

    - **静态接管**：raw 用 unexpandedString，走通用帧模板掩码（$F4 原样
      保留进改写目标），照常收录+改写；
    - **表达式接管**（keyframes 非空）：标 ``expr_locked``——收录+复制
      照常，改写走「恢复默认表达式 → filemethod=1 → 整条路径写 file」
      收回通道（窗口 ``_reclaim_sopoutput``；``parm.set()`` 不覆盖已有
      表达式，paste_bbox 实测，所以先 revert 再写 file）。真实路径只能
      按当前帧求值成具体文件，resolve 用 ``_frames_from_path`` glob 整段
      帧后由 ``_frame_template_from_files`` 反推 $F 模板。
    """
    import hou

    expr_locked = False
    try:
        expr_locked = bool(parm.keyframes())
    except Exception:
        pass
    try:
        produced = parm.evalAsString()
    except Exception:
        return None, None
    if not produced:
        return None, None
    produced = os.path.normpath(hou.text.expandString(produced))
    if expr_locked:
        # 表达式源码就是用户认得的「现值」（比展开后的绝对路径更可定位）
        try:
            raw = parm.expression().strip()
        except Exception:
            raw = produced
        return Candidate(
            kind="output",
            node_path=node.path(),
            parm_name=parm.name(),
            raw=raw,
            expanded=produced,
            abs_path=produced,
            absolute_raw=paths.needs_packaging(produced),
            expr_locked=True,
        ), None
    try:
        raw = parm.unexpandedString().strip()
    except Exception:
        raw = ""
    if not raw:
        raw = produced
    resolved = _expand(parm, raw)
    if resolved is None:
        return None, None
    expanded, token, abs_path = resolved[:3]
    return Candidate(
        kind="output",
        node_path=node.path(),
        parm_name=parm.name(),
        raw=raw,
        expanded=expanded,
        abs_path=abs_path,
        token=token,
        absolute_raw=paths.needs_packaging(raw),
        builtin=paths.is_builtin_ref(raw),
    ), None


def _expand(parm, raw):
    """展开变量并保护帧模板；返回 (expanded, token, abs_path) 或 None。"""
    hou = _hou()
    masked = paths.mask_frame_tokens(raw)
    try:
        expanded = hou.text.expandString(masked)
    except Exception:
        return None
    if not expanded:
        return None
    if not paths.is_absolute_like(expanded):
        expanded = os.path.normpath(os.path.join(
            hou.text.expandString("$HIP"), expanded))
    if paths.has_udim_token(raw):
        # <UDIM> 与帧模板同现时无法同时保留两套模板：直接拒绝，避免把
        # __HTFRAME__ 标记写进参数改写目标（2026-11-19 合并后复审）
        if paths.has_frame_token(raw):
            return None
        return expanded, paths.UDIM_TOKEN, expanded
    if paths.MARKER in expanded:
        token = paths.first_frame_token(raw)
        return expanded, token, paths.unmask(expanded, token)
    return expanded, "", expanded


def _expr_frame_files(expanded, tail):
    """表达式算帧号的引用：按文件名段的结构 glob 整段帧。

    ``tail`` 是原始值的文件名段（含反引号表达式），最后一个表达式之后的
    静态尾部记作 ``S``。当前帧的具体文件名去掉 ``S``、再去掉末尾数字段就是
    glob 前缀——``shot_`padzero(4,$F)`_beauty.exr`` 这种帧号后面还带字符的
    名字也能收全；``_frames_from_path`` 只认「末尾数字段 + 字母开头的扩展名
    链」，对不上时会把序列当成单个文件。结构对不上或一帧都没 glob 到时回退
    ``_frames_from_path``（缺帧的引用仍按「当前帧文件在不在」判缺失）。
    """
    directory, name = os.path.split(expanded)
    static_suffix = tail.rpartition("`")[2]
    if static_suffix:
        if not name.endswith(static_suffix):
            return _frames_from_path(expanded)
        name = name[:-len(static_suffix)]
    match = re.search(r"[0-9]+$", name)
    if match is None:
        return _frames_from_path(expanded)
    files = _digit_files(os.path.join(directory, name[:match.start()]),
                         static_suffix)
    return files or _frames_from_path(expanded)


def _expand_expr_frame(parm, raw):
    """帧号由内嵌表达式算出的路径：按当前帧求值成具体文件。

    ``cam.`padzero(4,clamp($F4,950,1099))`.jpg`` 这类值不能走 ``_expand``：
    模板遮罩会把表达式里的 ``$F4`` 一起换掉，表达式求值失败、展开成
    ``cam..jpg``，整条引用被误判缺失（2026-12-06 用户实测）。这里改用
    ``parm.evalAsString()`` 拿当前帧的具体文件，整段帧由 ``resolve()`` 用
    ``_expr_frame_files`` 按文件名段的结构 glob；``expr_tail`` 是原始值的
    文件名段，改写目标原样保留它（表达式继续逐帧生效，只换目录）。

    返回 ``(具体路径, "$F", 具体路径, 文件名段)``；没有可保留的文件名段、
    表达式含路径分隔符（见 ``paths.expr_has_separator``）或求不出具体文件时
    返回 None。
    """
    hou = _hou()
    tail = paths.expr_file_tail(raw)
    if not tail or paths.expr_has_separator(tail):
        return None
    try:
        expanded = parm.evalAsString()
    except Exception:
        return None
    if not expanded:
        return None
    if not paths.is_absolute_like(expanded):
        expanded = os.path.normpath(os.path.join(
            hou.text.expandString("$HIP"), expanded))
    return expanded, "$F", expanded, tail


def _is_cache_family(node):
    """缓存节点族判定（2026-12-08 用户定稿：纯参数族判定）。

    File Cache / Labs File Cache / Vellum IO 是同一套缓存模板出来的家族
    （hython 实测三者都齐 ``descriptivelabel + filemethod + basedir + file +
    sopoutput``），不能按类型名前缀区分（``labs::filecache::2.0`` 不以
    ``filecache`` 开头）。判定 = 节点同时有 ``descriptivelabel`` 与
    ``filemethod/basedir/sopoutput`` 之一——后者防第三方 HDA 恰好定义
    同名 spare ``descriptivelabel`` 参数的误判。
    """
    try:
        if node.parm("descriptivelabel") is None:
            return False
        return any(node.parm(n) is not None
                   for n in ("filemethod", "basedir", "sopoutput"))
    except Exception:
        return False


def _gather_ref(node, parm, include_output=False):
    """单个参数 → (Candidate|None, 排除原因|None)。"""
    name = parm.name()
    kind = ("output" if name in _OUTPUT_PARMS
            or name.lower() in _EXTRA_OUTPUT_PARMS else "input")

    if name in ("basedir", "file", "sopoutput") and _is_cache_family(node):
        # 缓存族（File Cache / Labs File Cache / Vellum IO…）收录分流
        # （_filecache_action，2026-12-07 用户定稿；族判定 2026-12-08）：
        # sopoutput 被接管 → 整条路径收 sopoutput；默认 + 直接模式 → 收
        # file；默认 + 组合模式/老版本 → 收 basedir（真实路径按 sopoutput
        # 求值，改写只动目录，下游 chs("…/sopoutput") 引用跟着走）。
        # file/basename 在组合模式只是拼路径片段，永远不单独收。
        # 注意：只拦截族内这三个参数名——缓存族实例上的 spare 参数
        # （2026-12-08 HDA 层新增扫描）必须落到下面的通用处理，不能被
        # 分流吞掉。
        action = _filecache_action(node, name)
        if action == "write_mode":
            # 写模式缓存：静默跳过（计数在官方路由层按节点只记一次）
            return None, None
        if action == "dir":
            return _gather_filecache(node, parm, include_output)
        if action == "sopoutput":
            return _gather_filecache_override(node, parm)
        if action != "file":
            return None, None
        kind = "output"        # 直接模式：file 就是整条输出路径

    try:
        if parm.keyframes():
            # 表达式驱动（关键帧/chs 链接）：改写静态值等于破坏表达式
            return None, "expr"
    except Exception:
        pass

    try:
        raw = parm.unexpandedString().strip()
    except Exception:
        return None, None
    if not raw or "\n" in raw or raw.startswith("`") or "\x00" in raw:
        return None, None

    # 只保留"用户改过的"参数：默认值（如 karma/hoseksolarmap.rat 这种
    # Houdini 内置默认路径）不算用户引用。filecache 的 basedir 即便处于默认
    # 也要收——它代表用户实际写出的缓存目录（上面已分流）。
    try:
        if parm.isAtDefault():
            return None, None
    except Exception:
        pass

    # 扩展名白名单（2026-12-08 用户拍板，取代启发式 + 排除黑名单）：
    # 值的小写形式 endswith 白名单元组才收——判定口径固定。
    # 不在名单的后缀（.usdc/.sim/.mp4/.json/.py…）计入「未识别后缀」
    # 跳过统计，不静默；已知缺口随后续版本逐步补进 paths.WHITELIST_SUFFIXES。
    # 节点路径/目录/协议值没有白名单后缀，在这里天然被挡（不再需要
    # 旧的 _looks_like_file_path 启发式）。
    if not paths.is_whitelisted(raw):
        return None, "unlisted"

    # 帧模板只出现在反引号表达式里（cam.`padzero(4,clamp($F4,950,1099))`.jpg）：
    # 不能走模板遮罩，按当前帧求值取具体文件（见 _expand_expr_frame）。
    expr_frame = paths.frame_token_in_expr(raw)
    if expr_frame and paths.frame_token_outside_expr(raw):
        # 表达式内外都有帧模板：求值会丢掉外面的 $F4、遮罩会毁掉里面的
        # 表达式，两种写法无法同时保留——按表达式驱动拒绝
        return None, "expr"
    if expr_frame:
        # 文件名段没法原样保留（表达式含分隔符）或求不出具体文件：同样按
        # 表达式驱动计入跳过统计，不要静默不出现在列表里
        resolved = _expand_expr_frame(parm, raw)
        if resolved is None:
            return None, "expr"
        expr_tail = resolved[3]
    else:
        resolved = _expand(parm, raw)
        expr_tail = ""
    if resolved is None:
        return None, None
    expanded, token, abs_path = resolved[:3]
    return Candidate(
        kind=kind,
        node_path=node.path(),
        parm_name=name,
        raw=raw,
        expanded=expanded,
        abs_path=abs_path,
        token=token,
        absolute_raw=paths.needs_packaging(raw),
        builtin=paths.is_builtin_ref(raw),
        expr_tail=expr_tail,
    ), None


def _gather_filecache_node(node, include_output, handled):
    """filecache 节点收录（官方 API 来源的入口，2026-12-07）。

    官方 API 对 filecache 节点恒返回 `basedir`（FileReference 类型）与
    `descriptivelabel`（标签，已按参数名跳过），以任一参数为入口触发本
    函数：按 basedir → file → sopoutput 顺序试 `_gather_ref` 的既有分流
    （`_filecache_action`），只收分流出的一条，与旧的全参数遍历等价。
    `handled` 记录已产出候选的参数路径——同一节点的多个入口参数
    （basedir + descriptivelabel）只收一次。
    """
    if not _cache_loads_from_disk(node):
        # 写模式缓存（Load from Disk 未勾选）：cook 时重新生成缓存，
        # 磁盘上的现成文件不是依赖——2026-12-08 用户定稿，跳过收录并计数
        return None, "cache_write"
    for name in ("basedir", "file", "sopoutput"):
        parm = node.parm(name)
        if parm is None:
            continue
        try:
            parm_path = parm.path()
        except Exception:
            parm_path = name
        if parm_path in handled:
            return None, None              # 本节点已从别的入口收过
        cand, reason = _gather_ref(node, parm, include_output)
        if cand is not None:
            handled.add(parm_path)
            return cand, None
        if reason:
            return None, reason
    return None, None


def _hda_is_factory(lib, hfs):
    """库文件是否在出厂目录（$HFS）下。"""
    lib_n = os.path.normcase((lib or "").replace("\\", "/").rstrip("/"))
    hfs_n = os.path.normcase((hfs or "").replace("\\", "/").rstrip("/"))
    return bool(hfs_n) and lib_n.startswith(hfs_n)


def _hda_is_sidefx_package(lib):
    """库文件是否来自 SideFX 官方包目录（Labs 等，2026-12-08 用户拍板排除）。

    Labs 安装器把库放在 ``…/sidefx_packages/SideFXLabs<版本>/otls/`` 下，
    且整个库是单个大 .hda（用到任意 Labs 节点就得整库带上）——按用户
    要求整包排除：不出文件行、不做实例字符串扫描。判定按路径段精确
    匹配 ``sidefx_packages``，不误伤用户自建的同名文件。
    """
    lib_n = (lib or "").replace("\\", "/").lower()
    return "sidefx_packages/" in lib_n + "/"


def _gather_hda_layer(hou, handled, skip_stats, include_output):
    """HDA 层（2026-12-08 用户定稿），返回候选列表（与官方 API 并列的一层）。

    ① **定义文件收录**：非出厂 HDA 类型（definition 来源不在 $HFS 出厂
       目录、也不是内嵌在当前 hip 里的定义）在场景中有实例 → 其 .hda
       定义文件作为依赖收录。这类行 ``parm_name`` 为空——没有参数可改写
       （落写阶段跳过，仅复制进包内 hda/ 分类），``node_path`` 取首个
       实例（双击可跳转），状态列由窗口标「HDA 定义」。
    ② **实例定向字符串扫描**：官方 API 不返回普通 String 参数，自定义
       HDA 的 spare 路径参数靠这层补回——只扫非出厂 HDA 实例，不做全
       工程遍历。FileReference 类型的参数官方 API 已覆盖，排除；缓存族
       实例整体跳过（basedir/file/sopoutput 已由分流处理）；结果经
       ``handled`` 与官方 API 去重。
    Labs 等 SideFX 官方包（``sidefx_packages`` 目录下的库）整包排除：
    不出文件行、不做实例扫描（2026-12-08 用户拍板——Labs 库是单个大
    .hda，跟着任意 Labs 节点整库带上不合理）。
    """
    candidates = []
    try:
        hfs = hou.text.expandString("$HFS")
    except Exception:
        hfs = ""
    seen_libs = set()
    for cat in hou.nodeTypeCategories().values():
        for nt in cat.nodeTypes().values():
            try:
                defn = nt.definition()
                if defn is None:
                    continue
                lib = defn.libraryFilePath()
            except Exception:
                continue
            if not lib:
                continue
            if _hda_is_factory(lib, hfs):
                continue                      # 出厂库（OPlib 等）不是依赖
            if _hda_is_sidefx_package(lib):
                continue                      # Labs 等官方包：用户拍板排除
            nlib = os.path.normcase(lib.replace("\\", "/"))
            if nlib.endswith((".hip", ".hiplc", ".hipnc")):
                continue                      # 内嵌在 hip 里的定义：随另存
            try:
                insts = sorted(nt.instances(), key=lambda n: n.path())
            except Exception:
                continue
            if not insts:
                continue                      # 场景里没用到 → 不是依赖
            if nlib not in seen_libs:
                seen_libs.add(nlib)
                candidates.append(Candidate(
                    kind="input", node_path=insts[0].path(), parm_name="",
                    raw=lib, expanded=lib, abs_path=lib, token="",
                    absolute_raw=paths.needs_packaging(lib),
                    rewrite_dir=False, builtin=False))
            for inst in insts:
                if _node_bypassed(inst) or _node_locked(inst):
                    continue                  # 这两类实例官方层已计数
                # 缓存族实例不跳过：族内参数有既有保护（basedir/file 是
                # FileReference 类型被排除、cachename 等无白名单后缀被挡、
                # file 走 _gather_ref 的缓存分流），用户的 spare 参数照扫
                for parm in _iter_string_parms(inst):
                    try:
                        tpl = parm.parmTemplate()
                        st = getattr(tpl, "stringType", None)
                        if st is not None and \
                                st() == hou.stringParmType.FileReference:
                            continue          # 官方 API 已覆盖文件引用类型
                    except Exception:
                        pass
                    try:
                        parm_path = parm.path()
                    except Exception:
                        parm_path = ""
                    if parm_path and parm_path in handled:
                        continue
                    try:
                        cand, reason = _gather_ref(inst, parm, include_output)
                        if cand is not None and parm_path:
                            handled.add(parm_path)
                    except Exception as exc:
                        log.debug("gather hda %s failed: %s", parm_path, exc)
                        continue
                    if cand is not None:
                        candidates.append(cand)
                    elif reason:
                        skip_stats[reason] = skip_stats.get(reason, 0) + 1
    return candidates


def gather(hip_dir="", include_output=False, deep_output=False):
    """主线程阶段：枚举候选并展开，返回 (candidates, skip_stats)。

    候选来源（2026-12-07 起）：官方 API ``hou.fileReferences()``——只收
    「文件引用」类型参数，不再对全部字符串参数做启发式猜测（与业界成熟
    提交工具同源，hython 实测对比后用户拍板）。三点补充：

    - **输出参数补充遍历（deep_output，2026-12-08 改为勾选制）**：官方
      API 实测不含 ``vm_picture`` / ``picture`` / ``outputimage`` 等
      输出参数（不是 FileReference 类型），连 ROP Geometry 的
      ``sopoutput`` 也不返回（文件引用类型也不返回，实测）——默认不
      遍历；勾「深度扫描输出参数」后才按参数名遍历启用节点补充收录，
      与官方 API 结果按参数路径去重（``handled``）；
    - **filecache 节点**：官方 API 恒返回其 ``basedir``，以此为入口走
      ``_gather_filecache_node`` 的既有分流；
    - **HDA 层**：``_gather_hda_layer`` 收录非出厂 HDA 定义文件与实例
      定向字符串扫描。

    官方 API 不可用（无头测试的假 hou / 异常）时回退旧的「遍历全部
    字符串参数」逻辑，行为与 2026-12-07 之前的版本一致。

    ``hip_dir`` 仅为兼容旧签名保留：HOM 阶段不用它，文件系统归一由
    ``resolve()`` 负责；``collect()`` 串联时会先展开 `$HIP` 再同时传给两
    个阶段（2026-11-19 合并后复审，原实现展开后丢弃导致兼容回归）。
    """
    hou = _hou()
    candidates = []
    skip_stats = {}
    handled = set()
    cache_counted = set()

    def _emit(cand, reason):
        if cand is not None:
            candidates.append(cand)
        elif reason:
            skip_stats[reason] = skip_stats.get(reason, 0) + 1

    official = None
    try:
        official = hou.fileReferences()
    except Exception as exc:
        log.debug("hou.fileReferences 不可用，回退全参数遍历: %s", exc)

    if official is None:
        # 兜底：旧的「遍历全部字符串参数」逻辑（无头测试 / 官方 API 异常）
        for node in enabled_nodes():
            for parm in _iter_string_parms(node):
                try:
                    cand, reason = _gather_ref(node, parm, include_output)
                except Exception as exc:
                    log.debug("gather %s failed: %s",
                              getattr(node, "path", lambda: "?")(), exc)
                    continue
                _emit(cand, reason)
        return candidates, skip_stats

    def _entry_sort_key(entry):
        parm, path = entry
        try:
            parm_path = parm.path() if parm is not None else ""
        except Exception:
            parm_path = ""
        return (parm_path, path or "")

    for parm, _path in sorted(official, key=_entry_sort_key):
        try:
            if parm is None:
                # 无参数引用 = HDA 定义文件安装源。这类依赖由 HDA 层
                # （_gather_hda_layer）以文件行真正收录，这里直接放行
                continue
            try:
                parm_path = parm.path()
            except Exception:
                parm_path = ""
            if parm_path and parm_path in handled:
                continue                   # 同一参数官方 API 重复返回
            node = parm.node()
            if node is None:
                continue
            if _node_bypassed(node):
                # 用户定稿：未启用节点不收（2026-11）；官方 API 会返回
                # bypass 节点的参数，计入统计不静默
                skip_stats["bypassed"] = skip_stats.get("bypassed", 0) + 1
                continue
            if _node_locked(node):
                # locked HDA 内部参数不可改写（收了也只能复制不能改路径），
                # 维持不收录；官方 API 会返回，计入统计不静默
                skip_stats["locked_hda"] = skip_stats.get("locked_hda", 0) + 1
                continue
            if _is_cache_family(node):
                cand, reason = _gather_filecache_node(
                    node, include_output, handled)
                if reason == "cache_write":
                    # 写模式缓存：一个节点有多条官方条目，只计一次
                    try:
                        node_key = node.path()
                    except Exception:
                        node_key = id(node)
                    if node_key not in cache_counted:
                        cache_counted.add(node_key)
                        skip_stats["cache_write"] = \
                            skip_stats.get("cache_write", 0) + 1
                    continue
                _emit(cand, reason)
                continue
            cand, reason = _gather_ref(node, parm, include_output)
            if cand is not None and parm_path:
                handled.add(parm_path)
            _emit(cand, reason)
        except Exception as exc:
            log.debug("gather official entry failed: %s", exc)

    # HDA 层（2026-12-08 用户定稿）：非出厂 HDA 定义文件收录 + 实例定向
    # 字符串扫描。整层失败不影响其余扫描（假 hou / API 异常时静默跳过）。
    try:
        for cand in _gather_hda_layer(hou, handled, skip_stats,
                                      include_output):
            candidates.append(cand)
    except Exception as exc:
        log.debug("gather hda layer failed: %s", exc)

    # 输出参数补充遍历（deep_output 勾选制，2026-12-08 用户定稿）：官方
    # API 不含 vm_picture/picture/outputimage 等输出参数（不是
    # FileReference 类型），连 ROP Geometry 的 sopoutput 也不返回——
    # 默认关闭，勾「深度扫描输出参数」后才遍历
    if deep_output:
        for node in enabled_nodes():
            for parm in _iter_string_parms(node):
                name = parm.name()
                if name not in _OUTPUT_PARMS and name.lower() not in \
                        _EXTRA_OUTPUT_PARMS:
                    continue
                try:
                    parm_path = parm.path()
                except Exception:
                    parm_path = ""
                if parm_path and parm_path in handled:
                    continue
                try:
                    cand, reason = _gather_ref(node, parm, include_output)
                    if cand is not None and parm_path:
                        handled.add(parm_path)
                except Exception as exc:
                    log.debug("gather output %s/%s failed: %s",
                              getattr(node, "path", lambda: "?")(), name, exc)
                    continue
                _emit(cand, reason)
    return candidates, skip_stats


def resolve(candidates, hip_dir, include_output=False, should_cancel=None,
             gate=None):
    """文件系统阶段：对候选做 isfile/glob/isdir，返回 (refs, skip_stats)。

    可以在 QThread 里跑（只碰文件系统，不碰 HOM）。``gate`` 可选（鸭子类型）：
    每个候选项前调 ``wait_if_paused()``——暂停时阻塞、返回 True 表示已取消；
    不传则行为与旧版完全一致（无窗口调用/纯函数测试不受影响）。
    """
    hip = os.path.normpath(hip_dir) if hip_dir else ""
    refs = []
    skip_stats = {}
    for cand in candidates:
        if should_cancel is not None and should_cancel():
            break
        if gate is not None and gate.wait_if_paused():
            break
        expanded = cand.expanded
        if _is_noise(expanded, hip):
            skip_stats["noise"] = skip_stats.get("noise", 0) + 1
            continue
        # 候选是鸭子类型（测试直接喂 SimpleNamespace）：新增字段用 getattr 取
        expr_tail = getattr(cand, "expr_tail", "")
        expr_locked = getattr(cand, "expr_locked", False)
        abs_path = cand.abs_path
        token = cand.token
        if cand.rewrite_dir or expr_locked:
            # 目录改写（filecache basedir）与表达式接管的 sopoutput 都按
            # 具体帧文件名严格 glob 整段帧（abs_path 是当前帧的具体文件）
            files = _frames_from_path(cand.abs_path)
            if expr_locked and files:
                # 表达式接管的改写走「恢复默认 + filemethod=1 + file」通道，
                # 写进 file 的必须是帧模板（$F4/$F）而不是冻结的当前帧号——
                # 从整段帧反推（推不出模板回退单文件，见
                # _frame_template_from_files）
                abs_path, token = _frame_template_from_files(files)
        elif expr_tail:
            # 表达式算帧号：expanded 是当前帧的具体文件，按文件名段结构 glob
            files = _expr_frame_files(cand.expanded, expr_tail)
        elif cand.token == paths.UDIM_TOKEN:
            files = _udim_files(expanded)
        elif cand.token:
            files = _masked_files(expanded)
        else:
            files = [expanded] if os.path.isfile(expanded) else []
        if not files and cand.kind == "output" and not include_output:
            skip_stats["not_written"] = skip_stats.get("not_written", 0) + 1
            continue
        refs.append(Ref(
            kind=cand.kind,
            node_path=cand.node_path,
            parm_name=cand.parm_name,
            raw=cand.raw,
            abs_path=abs_path,
            token=token,
            files=files,
            in_hip=paths.is_within(os.path.dirname(expanded), hip),
            absolute_raw=cand.absolute_raw,
            rewrite_dir=cand.rewrite_dir,
            basedir=cand.basedir if cand.rewrite_dir else "",
            builtin=cand.builtin,
            expr_tail=expr_tail,
            expr_locked=expr_locked,
        ))
    return refs, skip_stats


# 结果分组（2026-12-08 用户定稿）：扫描表按组分隔展示，组顺序 = 显示顺序，
# 组名与 About 手册「结果分组」小节一致。分组键 = group_key_for(ref)。
DISPLAY_GROUPS = (
    ("cache", "缓存"),
    ("render", "渲染输出"),
    ("geo", "几何"),
    ("abc", "Alembic"),
    ("sim", "模拟"),
    ("tex", "贴图"),
    ("flip", "视频"),
    ("hda", "数字资产"),
    ("scripts", "脚本/配置"),
    ("builtin", "内置资源"),
    ("other", "其他"),
)


def group_key_for(ref):
    """结果列表分组键（纯函数，2026-12-08 用户定稿）。

    行语义优先于扩展名：
    ① 缓存 ``cache``：重写目录行（rewrite_dir）、表达式接管行
       （expr_locked）、以及其他输出引用中的非图像类（缓存族 file /
       ROP Geometry 烘焙输出等——输出几何/缓存 farm 会重新生成或直接
       使用，语义一致）；
    ② 渲染输出 ``render``：输出引用中的图像类（vm_picture/picture/
       outputimage 等，深度扫描产物）；
    ③ 数字资产 ``hda``：HDA 定义文件行（parm_name 为空）；
    ④ 内置资源 ``builtin``：``$HH/$HFS`` 指向 Houdini 安装目录的引用
       （默认不勾选，见 default_checked_indices）；
    ⑤ 其余按 ``paths.category_for``（geo/abc/sim/tex/flip/scripts/other）。
    """
    if getattr(ref, "expr_locked", False) or ref.rewrite_dir:
        return "cache"
    if ref.kind == "output":
        cat = paths.category_for(ref.raw, "output")
        return "render" if cat == paths.CATEGORY_RENDER else "cache"
    if not ref.parm_name:
        return "hda"
    if getattr(ref, "builtin", False) or paths.is_builtin_ref(ref.raw):
        return "builtin"
    return paths.category_for(ref.raw, ref.kind)


def group_label(key):
    """分组键 → 显示名（未知键回落「其他」）。"""
    for group_key, label in DISPLAY_GROUPS:
        if group_key == key:
            return label
    return "其他"


def default_checked_indices(refs):
    """扫描完成后的默认勾选集合（纯函数）。

    全部勾选，唯独「内置资源」组默认不勾：它们在 Houdini 安装目录里，
    农场本来就有，默认带着打包只会白白拖慢上传（2026-12-08 用户定稿，
    可手动勾选）。
    """
    return {index for index, ref in enumerate(refs)
            if group_key_for(ref) != "builtin"}


def collect(hip_dir="", include_output=False, deep_output=False):
    """扫描整个场景，返回 (refs, skip_stats)（无窗口调用用）。"""
    hou = _hou()
    hip_dir = hip_dir or hou.text.expandString("$HIP")
    candidates, stats = gather(hip_dir, include_output, deep_output)
    refs, more = resolve(candidates, hip_dir, include_output)
    for key, count in more.items():
        stats[key] = stats.get(key, 0) + count
    log.info("扫描完成：%d 个引用", len(refs))
    return refs, stats


def session_matches_hip(session, current_hip, is_new_file=False):
    """打包会话是否属于当前 hip（P1-02；纯函数便于无头回归）。

    只认打包时登记的 ``source_hip`` / ``saved_hip`` 精确匹配——不能因为
    当前 hip 恰好位于包目录内就放行，否则在包目录里另存/打开别的 hip
    仍会把旧工程内容打进 zip（2026-11-19 合并后复审）。
    """
    if not session or is_new_file or not current_hip:
        return False
    current = os.path.normcase(os.path.normpath(current_hip))
    for key in ("source_hip", "saved_hip"):
        value = session.get(key) or ""
        if value and current == os.path.normcase(os.path.normpath(value)):
            return True
    return False


def selection_summary(refs, checked, plan, size_of=None):
    """按当前勾选统计「待复制文件数 + 总体积」（供窗口状态栏，纯函数可测）。

    ``plan`` 是 build_layout 生成的 ``{源: 目标}``；只统计被勾选 ref 的 files
    且在 plan 中出现的源，按源去重（同一文件被多参数引用只算一次）。取消勾选
    某个 ref 后，它的文件立即从统计里消失——修复「取消勾选后总数/体积不变」。
    """
    size_of = size_of or os.path.getsize
    # plan 的键与 ref.files 理论上同源；用 normcase 建索引兼容大小写/分隔符
    # 差异，保证取消勾选后统计正确联动（Windows 大小写不敏感）。
    plan_keys = {os.path.normcase(k): k for k in plan}
    sources = set()
    for index, ref in enumerate(refs):
        if index not in checked:
            continue
        for source in ref.files:
            key = plan_keys.get(os.path.normcase(source))
            if key is not None:
                sources.add(key)
    total = 0
    for source in sources:
        try:
            total += size_of(source)
        except OSError:
            pass
    return len(sources), total


def compact_copy_plan(plan):
    """复制计划按「源目录 → 目标目录」聚合（纯函数，日志瘦身用）。

    逐文件列序列会把日志刷成几百行（2026-11-20 用户反馈可读性差）；
    同一对目录之间的搬运合并成一行 + 文件数，散文件保持逐条可读。
    返回 ``[(显示源, 显示目标, 文件数)]``：文件数 > 1 时显示目录对，
    == 1 时显示完整文件路径。
    """
    groups = {}
    for source, target in plan.items():
        key = (os.path.dirname(source), os.path.dirname(target))
        groups.setdefault(key, []).append((source, target))
    entries = []
    for (src_dir, dst_dir), pairs in sorted(groups.items()):
        if len(pairs) == 1:
            entries.append((pairs[0][0], pairs[0][1], 1))
        else:
            entries.append((src_dir, dst_dir, len(pairs)))
    return entries


# 工具仓库地址（打包日志首部标明打包来源）
REPO_URL = "https://gitcode.com/mahx-vfx/HouTools"


def build_file_report(refs, title="", meta_lines=None):
    """生成文件链接报告文本（纯函数，无 hou/Qt 依赖）。

    首部风格与打包日志一致：``title``（调用方拼时间戳的标题行）→
    仓库地址行 → 分隔线 → ``meta_lines``（工程/包根/包名等）。内容
    上下两段：上 = 缺失文件（files 为空的引用），下 = 不缺失文件。
    每条引用三行：节点:参数、参数现值、预期/实际路径（序列标帧数，
    不逐帧罗列）。
    """
    missing = [r for r in refs if r.missing]
    present = [r for r in refs if not r.missing]
    lines = []
    if title:
        lines.append(title)
    lines.append("仓库地址 : {}".format(REPO_URL))
    lines.append("=" * 60)
    lines.extend(meta_lines or [])
    lines.append("-" * 60)

    lines.append("缺失文件（{} 条）:".format(len(missing)))
    for index, ref in enumerate(missing):
        label = "{}:{}".format(ref.node_path, ref.parm_name) if ref.parm_name \
            else "{}（HDA 定义）".format(ref.node_path)
        lines.append("  [{:>3}] {}  ({})".format(index + 1, label, ref.kind))
        lines.append("         参数值: {}".format(ref.raw))
        lines.append("         预期路径: {}".format(ref.abs_path or ref.raw))

    lines.append("-" * 60)
    lines.append("不缺失文件（{} 条）:".format(len(present)))
    for index, ref in enumerate(present):
        if ref.rewrite_dir:
            detail = "缓存目录 · {} 帧".format(len(ref.files))
        elif ref.token == paths.UDIM_TOKEN:
            detail = "UDIM {} 块".format(len(ref.files))
        elif ref.is_sequence:
            detail = "序列 {} 帧".format(len(ref.files))
        else:
            detail = "单文件"
        label = "{}:{}".format(ref.node_path, ref.parm_name) if ref.parm_name \
            else "{}（HDA 定义）".format(ref.node_path)
        lines.append("  [{:>3}] {}  ({})".format(index + 1, label, ref.kind))
        lines.append("         参数值: {}".format(ref.raw))
        lines.append("         实际路径: {}（{}）".format(
            ref.files[0] if len(ref.files) == 1 else ref.abs_path, detail))
    return "\n".join(lines) + "\n"


def build_package_log(refs, plan, targets, stats, package_dir, package_name,
                      mode_text, prefix, failures=None, notes=None,
                      houdini_version=""):
    """生成写入包目录的打包日志文本（纯函数，无 hou/Qt 依赖）。

    首部为仓库地址行（``REPO_URL`` 常量）；首行「<时间> 由开源工具
    HouTools · Package Project 打包生成」由调用方拼（时间戳只在会话里取），
    这里保持纯函数。内容含：包目录、包名、Houdini 版本、包根前缀、生成方式、
    逐条引用（节点:参数 → 目标）、复制计划、失败项、改名说明、汇总。
    ``houdini_version`` 由调用方从 ``hou.applicationVersionString()`` 取，
    为空时不打该行（无头测试不传）。
    """
    failures = failures or []
    notes = notes or []
    lines = []
    lines.append("仓库地址 : {}".format(REPO_URL))
    lines.append("=" * 60)
    lines.append("包目录   : {}".format(package_dir))
    lines.append("包名     : {}".format(package_name))
    if houdini_version:
        lines.append("Houdini  : {}".format(houdini_version))
    lines.append("包根前缀 : {}".format(prefix))
    lines.append("生成方式 : {}".format(mode_text))
    lines.append("-" * 60)
    lines.append("引用清单（共 {} 条）:".format(len(refs)))
    for index, ref in enumerate(refs):
        target = targets[index] if index < len(targets) else ""
        label = "{}:{}".format(ref.node_path, ref.parm_name) if ref.parm_name \
            else "{}（HDA 定义）".format(ref.node_path)
        lines.append("  [{:>3}] {:<8} {}".format(index + 1, ref.kind, label))
        lines.append("         源: {}".format(ref.raw))
        # filecache 等目录参数：raw 是 `$HIP/geo` 写法，另列实际扫描到的
        # 绝对路径，便于排查帧序列 glob 是否命中（不影响参数现值展示）。
        if getattr(ref, "rewrite_dir", False) and getattr(ref, "abs_path", ""):
            lines.append("         扫描: {}".format(ref.abs_path))
        lines.append("         目标: {}".format(target))
    lines.append("-" * 60)
    lines.append("复制计划（共 {} 个文件，按来源目录聚合）:".format(len(plan)))
    for source, target, count in compact_copy_plan(plan):
        if count > 1:
            lines.append("  {}  ->  {}（{} 个文件）".format(source, target, count))
        else:
            lines.append("  {}  ->  {}".format(source, target))
    if notes:
        lines.append("-" * 60)
        lines.append("目录改名:")
        for note in notes:
            lines.append("  - {}".format(note))
    if failures:
        lines.append("-" * 60)
        lines.append("失败项:")
        for failure in failures:
            lines.append("  - {}".format(failure))
    lines.append("=" * 60)
    lines.append("汇总: {}".format(stats or ""))
    return "\n".join(lines) + "\n"


def copy_plan(refs, base_dir, package_name=paths.PACKAGE_DIR, hip_dir=""):
    """{源绝对路径: 包内目标绝对路径}；同一文件只复制一次，缺失的不进计划。

    注意：窗口实际用 ``build_layout()``（带目标唯一性 + 越界/冲突检测）；
    这个函数保留给无窗口调用/测试，不处理展平碰撞，**不要用于打包**。
    """
    plan = {}
    for ref in refs:
        for path in ref.files:
            plan[path] = paths.package_abs_target(
                path, base_dir, package_name, hip_dir)
    return plan


def _target(prefix, sub, name):
    """``<prefix>/assets[/<sub>][/<name>]``（Houdini 写法）。"""
    base = prefix + "/" + paths.PACKAGE_ASSETS
    if sub:
        base += "/" + sub
    if name:
        base += "/" + name
    return base


def build_layout(refs, prefix, base_dir="", package_name=paths.PACKAGE_DIR,
                 hip_dir="", by_category=False):
    """统一生成目标路径与复制计划，保证目标唯一。

    返回 ``(targets, plan, notes, conflicts)``：

    - ``targets`` 与 ``refs`` 一一对应（Houdini 写法，序列/UDIM 保留模板）；
    - ``plan`` 是 ``{源绝对路径: 包内绝对路径}``；
    - 不同源目录展平后重名时，后来的目录加 ``_2/_3``，并写一条 note
      （复制与改写共用这份映射，杜绝"复制覆盖、参数指同一文件"）；
    - ``conflicts`` 收集「目标越出包目录」与「同一源文件被映射到多个目标」，
      窗口据此中止打包——不再静默产出缺文件的包（2026-11-19 合并后复审）。

    ``by_category=True``（窗口默认开启）：素材按类型归入 Houdini 官方
    New Project 目录（``geo/ tex/ render/ …``），去掉统一 ``assets/`` 层；
    默认 False 保留旧的 ``assets/<展平目录>/`` 布局，供旧调用/测试兼容。
    """
    def subdir_of(path, kind, dir_path=None):
        if by_category:
            return paths.category_subdir_for(path, kind, hip_dir, dir_path)
        return paths.subdir_for_dir(dir_path or os.path.dirname(path or ""), hip_dir)

    def target_of(sub, name=""):
        if by_category:
            return paths.cat_target(prefix, sub, name)
        return _target(prefix, sub, name)

    def abs_of(sub, name):
        if by_category:
            return paths.package_cat_abs_path(base_dir, package_name, sub, name)
        return paths.package_abs_path(base_dir, package_name, sub, name)

    assigned = {}
    used = {}
    reported = set()
    plan = {}
    notes = []
    conflicts = []
    package_root = paths.package_dir_abs(base_dir, package_name) if base_dir else ""

    def assign(source_dir, base_sub):
        key = os.path.normcase(os.path.normpath(source_dir))
        if key in assigned:
            return assigned[key]
        candidate = base_sub
        index = 2
        while candidate.casefold() in used and used[candidate.casefold()] != key:
            candidate = "{}_{}".format(base_sub, index) if base_sub \
                else "dir_{}".format(index)
            index += 1
        assigned[key] = candidate
        used[candidate.casefold()] = key
        return candidate

    def note_renamed(source_dir, sub, base_sub):
        if sub == base_sub:
            return
        key = os.path.normcase(os.path.normpath(source_dir))
        if key in reported:          # 同一源目录的多条引用只报一次
            return
        reported.add(key)
        notes.append("{} 的目标目录重名，已改为 {}".format(
            source_dir, sub or ("包根" if by_category else "assets 根")))

    def add_plan(source, target):
        if os.path.normcase(target) == os.path.normcase(source):
            return                   # 源=目标：跳过复制（二次打包）
        if package_root and not paths.is_within(target, package_root):
            conflicts.append("{} → {}（目标越出包目录）".format(source, target))
            return
        previous = plan.get(source)
        if previous is not None and \
                os.path.normcase(previous) != os.path.normcase(target):
            conflicts.append("{} → {} / {}（多个目标）".format(
                source, previous, target))
            return
        plan[source] = target

    targets = []
    for ref in refs:
        if ref.rewrite_dir and ref.basedir:
            base_sub = subdir_of(ref.abs_path, ref.kind, ref.basedir)
            sub = assign(ref.basedir, base_sub)
            note_renamed(ref.basedir, sub, base_sub)
            targets.append(target_of(sub))
            if not base_dir:
                continue
            for file_path in ref.files:
                try:
                    rel_dir = os.path.relpath(os.path.dirname(file_path),
                                              ref.basedir)
                except ValueError:
                    # Windows 跨盘符时 relpath 会抛 ValueError：无法表示成
                    # 包内相对路径，一律按越界处理（不能让 Qt 槽炸掉）
                    rel_dir = ".."
                # sopoutput 被指到 basedir 之外时 rel_dir 带 ".."，拼进
                # file_sub 后 normpath 会把复制目标写出包目录
                if rel_dir == ".." or rel_dir.startswith(".." + os.sep) \
                        or os.path.isabs(rel_dir):
                    conflicts.append("{} 不在 basedir {} 内，已跳过".format(
                        file_path, ref.basedir))
                    continue
                if rel_dir in (".", ""):
                    file_sub = sub
                else:
                    rel = paths.rel_posix(rel_dir)
                    file_sub = "{}/{}".format(sub, rel) if sub else rel
                target = abs_of(file_sub, os.path.basename(file_path))
                add_plan(file_path, target)
            continue

        src_dir = os.path.dirname(ref.abs_path)
        base_sub = subdir_of(ref.abs_path, ref.kind)
        sub = assign(src_dir, base_sub)
        note_renamed(src_dir, sub, base_sub)
        # 表达式算帧号的引用：文件名段（含反引号表达式）原样保留，只换目录
        targets.append(target_of(
            sub, getattr(ref, "expr_tail", "") or os.path.basename(ref.abs_path)))
        if not base_dir:
            continue
        for file_path in ref.files:
            target = abs_of(sub, os.path.basename(file_path))
            add_plan(file_path, target)
    return targets, plan, notes, conflicts


def target_for(ref, prefix, hip_dir=""):
    """单条引用的改写目标（兼容旧调用；窗口用 build_layout 统一算）。"""
    if ref.rewrite_dir and ref.basedir:
        sub = paths.subdir_for_dir(ref.basedir, hip_dir)
        return _target(prefix, sub, "")
    return paths.package_target(ref.abs_path, prefix, hip_dir)
