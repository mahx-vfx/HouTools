"""打包执行引擎：把窗口里的打包链路抽成无 Qt 的阶段函数。

设计（设计文档 §8）：**不能是单个同步 ``run()``**——复制/zip 在工作线程，
改写/HDA 内嵌/另存必须主线程（HOM 调用）。所以拆成阶段函数，调用方编排：

- 窗口：跨 QThread 编排（copy/zip 丢进 worker，其余主线程）
- 批量：hython 顺序调用同一套函数

阶段：``preflight`` → ``copy`` → ``rewrite`` → ``embed_hda`` → ``save_scene``
→ ``zip_package``，``build_report`` 纯文本生成。

**无 Qt 依赖**；``import hou`` 全部在函数内（模块可在 Houdini 外导入，无头
smoke 依赖）。线程与进度由调用方包装——这里只接受鸭子类型的 ``gate``
（``wait_if_paused()`` 返回 True 表示已取消）与 ``progress`` 回调。

**``selected`` 参数（行为层的接入口，设计文档 §4.4）**：``{ref_index: [文件]}``。
``None`` = 沿用 ``ref.files``（行为零变化的默认路径）。**绝不改 ``ref.files``**
——``rewrite`` 用「最终复制文件集是否为空」判跳过改写，行为层改 ``ref.files``
会让 ``ref.missing`` 转真、参数反而不改写。
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import zipfile
from dataclasses import dataclass, field

from houtools.core.log import get_logger
from houtools.package import collect, paths

log = get_logger("package.engine")

# 复制临时名后缀（报告 P2-03）：双实例/双进程并发打包同一包目录时 copy2
# 直写会交错写坏文件，原子替换保证目标时刻是一份完整拷贝。
_COPY_TMP = ".~htpart{}_{}"


class Cancelled(Exception):
    """协作式取消：只在任务/文件边界抛出（对齐 Automation 取消语义）。"""


# ----------------------------------------------------------------------
# 阶段结果（结构化，供调用方渲染与批量报告）
# ----------------------------------------------------------------------
@dataclass
class Preflight:
    """布局预检结果。``conflicts`` 非空时调用方必须中止打包。"""

    refs: list
    targets: list          # 与 refs 一一对应（Houdini 写法）
    plan: dict             # {源绝对路径: 包内绝对路径}
    notes: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    package_dir: str = ""

    @property
    def ok(self):
        return not self.conflicts


@dataclass
class CopyResult:
    copied: int = 0
    total: int = 0
    failures: list = field(default_factory=list)   # [(源, 原因)]
    cancelled: bool = False

    @property
    def failed_sources(self):
        return {source for source, _reason in self.failures}


@dataclass
class RewriteResult:
    rewritten: int = 0
    failures: list = field(default_factory=list)
    skipped: int = 0
    no_files: list = field(default_factory=list)     # 选中集为空 → 未改写
    expr_reclaimed: list = field(default_factory=list)


@dataclass
class EmbedResult:
    embedded: list = field(default_factory=list)
    failures: list = field(default_factory=list)


@dataclass
class ZipResult:
    count: int = 0
    skipped: int = 0
    error: str = ""
    cancelled: bool = False


# ----------------------------------------------------------------------
# 选中文件集（行为层接入口）
# ----------------------------------------------------------------------
def selected_files(refs, selected=None):
    """``{ref_index: [文件绝对路径]}``；``selected`` 为 None 时取 ``ref.files``。

    **只读** ``ref.files``，返回新字典——行为层过滤结果走这里，不污染扫描
    结果（``ref.missing`` 语义保持「扫描时文件就不存在」）。
    """
    if selected is None:
        return {index: list(getattr(ref, "files", None) or [])
                for index, ref in enumerate(refs)}
    return {index: list(selected.get(index, []) or [])
            for index in range(len(refs))}


# ----------------------------------------------------------------------
# 阶段 1：预检（纯路径计算，无 IO）
# ----------------------------------------------------------------------
def preflight(refs, prefix, base_dir, package_name, hip_dir="",
              by_category=True, selected=None):
    """算布局与复制计划，返回 :class:`Preflight`。

    ``selected`` 非 None 时，用「选中文件集」替换 ``ref.files`` 生成 plan
    （行为层只影响复制侧）。实现上构造轻量代理喂给 ``build_layout``，
    **不动原 ref**——``targets`` 仍按 ``ref.abs_path`` 算，参数改写不受行为
    影响（设计文档 §4.4）。
    """
    files_of = selected_files(refs, selected)
    if selected is None:
        layout_refs = refs
    else:
        layout_refs = [_RefView(ref, files_of.get(index, []))
                       for index, ref in enumerate(refs)]
    targets, plan, notes, conflicts = collect.build_layout(
        layout_refs, prefix, base_dir, package_name, hip_dir,
        by_category=by_category)
    package_dir = paths.package_dir_abs(base_dir, package_name) if base_dir \
        else ""
    return Preflight(refs=list(refs), targets=list(targets), plan=dict(plan),
                     notes=list(notes), conflicts=list(conflicts),
                     package_dir=package_dir)


class _RefView:
    """``build_layout`` 用的只读代理：files 换成选中集，其余字段透传。

    ``missing`` 按选中集派生（供 ``build_layout`` 内部判断），但**原 ref 的
    ``missing`` 不变**——扫描语义与报告都读原 ref。
    """

    __slots__ = ("_ref", "files")

    def __init__(self, ref, files):
        self._ref = ref
        self.files = list(files)

    def __getattr__(self, name):
        return getattr(self._ref, name)

    @property
    def missing(self):
        return not self.files

    @property
    def is_sequence(self):
        return bool(getattr(self._ref, "token", ""))


# ----------------------------------------------------------------------
# 阶段 2：复制（纯文件 IO，可放工作线程）
# ----------------------------------------------------------------------
def copy(plan, progress=None, gate=None, should_cancel=None):
    """按计划复制，返回 :class:`CopyResult`。

    单文件先写唯一临时名、成功后 ``os.replace`` 原子落位（报告 P2-03）：
    双实例/双进程并发打包同一包目录时 ``copy2`` 直写会交错写坏文件。

    协作式取消：单个 ``copy2`` 不可打断，只能在文件边界检查。
    """
    items = list(plan.items())
    result = CopyResult(total=len(items))
    for source, target in items:
        if should_cancel is not None and should_cancel():
            result.cancelled = True
            break
        if gate is not None and gate.wait_if_paused():
            result.cancelled = True
            break
        tmp_target = None
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            tmp_target = target + _COPY_TMP.format(
                os.getpid(), threading.get_ident())
            shutil.copy2(source, tmp_target)
            os.replace(tmp_target, target)
            tmp_target = None
            result.copied += 1
        except OSError as exc:
            result.failures.append((source, str(exc)))
        finally:
            if tmp_target is not None:
                try:
                    os.remove(tmp_target)
                except OSError:
                    pass
        if progress is not None:
            progress(result.copied, len(items))
    return result


# ----------------------------------------------------------------------
# 阶段 3：改写参数（主线程 HOM）
# ----------------------------------------------------------------------
def rewrite(refs, targets, failed_sources=(), selected=None):
    """把参数改写成包内路径，返回 :class:`RewriteResult`。

    **改写前置条件 = 最终复制文件集非空**（设计文档 §4.5）。这与旧的
    ``ref.missing`` 判定不同：行为层把 10 帧过滤成 0 帧时，参数**不能**改写
    （包内无该资产文件，参数改写反而指向不存在的路径）。

    保留既有分流：表达式驱动参数不覆盖（``keyframes()`` 检查）、被用户
    表达式接管的 ``sopoutput`` 走「恢复默认 + filemethod=1 + file」收回通道。
    """
    import hou

    result = RewriteResult()
    files_of = selected_files(refs, selected)
    failed = set(failed_sources or ())
    with hou.undos.group("HouTools: 打包工程"):
        for index, ref in enumerate(refs):
            chosen = files_of.get(index, [])
            if not chosen:
                # 选中集为空：扫描时就缺失 / 行为后零文件 → 不改写
                result.no_files.append(ref)
                result.skipped += 1
                continue
            if failed & set(chosen):
                result.skipped += 1
                continue
            if not ref.parm_name:
                continue        # HDA 定义文件行：无参数可改写（仅复制）
            node = hou.node(ref.node_path)
            parm = node.parm(ref.parm_name) if node is not None else None
            if parm is None:
                result.failures.append("{}:{}（节点或参数已不存在）".format(
                    ref.node_path, ref.parm_name))
                continue
            if getattr(ref, "expr_locked", False) and \
                    ref.parm_name == "sopoutput":
                ok, err = _reclaim_sopoutput(node, parm, targets[index])
                if ok:
                    result.rewritten += 1
                    result.expr_reclaimed.append(ref.node_path)
                else:
                    result.failures.append("{}:{}（{}）".format(
                        ref.node_path, ref.parm_name, err))
                continue
            try:
                driven = bool(parm.keyframes())
            except Exception:
                driven = False
            if driven:
                # 非接管通道的参数若在扫描→落写之间变成表达式驱动：
                # parm.set() 不覆盖已有表达式，按失败如实记录
                result.failures.append(
                    "{}:{}（落写时已是表达式驱动，未改写）".format(
                        ref.node_path, ref.parm_name))
                continue
            try:
                parm.set(targets[index])
                result.rewritten += 1
            except Exception as exc:          # 逐条记录，批次继续
                result.failures.append("{}:{}（{}）".format(
                    ref.node_path, ref.parm_name, exc))
    return result


def _reclaim_sopoutput(node, sop, target):
    """表达式接管的 sopoutput 收回标准机制（2026-12-07 用户拍板）。

    ``parm.set()`` 不覆盖已有表达式（paste_bbox 实测），所以顺序是：先
    ``revertToDefaults()`` 恢复官方默认表达式（内部按 filemethod 分支）→
    ``filemethod`` 置 1（直接模式）→ 整条包内路径（含 $F 模板）写进 ``file``
    ——参数重新归 Houdini 原生机制管，逐帧语义保留。

    置信检查：revert 后 ``isAtDefault()`` 仍为假 = 没恢复成功，按失败如实
    上报，不虚报改写成功。

    ★ hython 实测（2026-12-09）：表达式参数 ``set()`` 在无头下**不抛异常**、
    ``eval`` 立刻返回新值、另存重开后值仍是静态值，但 ``keyframes()`` 仍为 1、
    ``unexpandedString()`` 仍抛。**「改写成功」不能只看 set 没抛异常**——
    本函数的置信检查与 ``rewrite`` 的 ``keyframes()`` 分流就是为此保留。
    """
    fm = node.parm("filemethod")
    file_p = node.parm("file")
    if fm is None or file_p is None:
        return False, "节点缺少 filemethod/file 参数，无法收回标准机制"
    try:
        sop.revertToDefaults()
    except Exception as exc:
        return False, "sopoutput 恢复默认表达式失败（{}）".format(exc)
    try:
        if not sop.isAtDefault():
            return False, "sopoutput 恢复默认后仍非默认状态（表达式未还原）"
    except Exception:
        pass
    try:
        fm.set(1)
        file_p.set(target)
    except Exception as exc:
        return False, "写 filemethod/file 失败（{}）".format(exc)
    return True, ""


# ----------------------------------------------------------------------
# 阶段 4：HDA 定义内嵌（主线程 HOM）
# ----------------------------------------------------------------------
def embed_hda(refs, selected=None):
    """把勾选的 HDA 定义内嵌进打包 hip，返回 :class:`EmbedResult`。

    ``definition.copyToHDAFile("Embedded")`` 把定义写进当前会话的 hip，随后
    的另存让定义随打包 hip 自带，跨机器打开不再依赖原 .hda 文件；
    ``definitionsInFile("Embedded")`` + ``setIsPreferred(True)`` 让实例优先
    解析到内嵌定义。与复制相互独立：即使 .hda 复制失败，内嵌仍能保住工程的
    可打开性。

    只处理 ``parm_name`` 为空的 HDA 定义文件行。选中集为空（行为后零文件）
    的行不内嵌——包内没有该 .hda，内嵌定义反而让工程带着一个无源文件的资产。
    """
    import hou

    result = EmbedResult()
    files_of = selected_files(refs, selected)
    for index, ref in enumerate(refs):
        if ref.parm_name:
            continue            # 只有 HDA 定义文件行没有参数
        if files_of.get(index) == [] and selected is not None:
            continue            # 行为后零文件：不内嵌
        node = hou.node(ref.node_path)
        defn = node.type().definition() if node is not None else None
        if defn is None:
            result.failures.append("{}（节点或定义已不存在）".format(
                ref.node_path))
            continue
        try:
            defn.copyToHDAFile("Embedded")
        except Exception as exc:
            result.failures.append("{}（{}）".format(ref.raw, exc))
            continue
        try:
            for definition in hou.hda.definitionsInFile("Embedded"):
                definition.setIsPreferred(True)
        except Exception:
            pass                # 首选定义设置失败不阻断：内嵌已完成
        result.embedded.append(ref.raw)
    return result


# ----------------------------------------------------------------------
# 阶段 5：另存工程（主线程 HOM）
# ----------------------------------------------------------------------
def save_scene(base_dir, package_name, hip_name=""):
    """另存到包目录（唯一生成方式）；返回 ``(保存后的路径, 错误文本)``。

    保留**原工程文件名**（2026-12-07 用户拍板：包目录本身已把副本与原工程
    隔开，文件名不再加 _packed 后缀；扩展名也按原文保留，.hiplc/.hipnc 不被
    改写成 .hip）。

    ``hip_name`` 缺省时取 ``hou.hipFile.path()`` 的文件名；批量模式下调用方
    显式传入（子进程里 hipFile.path 已指向当前工程，显式传更稳）。
    """
    import hou

    try:
        name = hip_name
        if not name:
            hip_path = hou.hipFile.path() or ""
            name = os.path.basename(hip_path.replace("\\", "/"))
        name = name or "untitled.hip"
        target = os.path.join(base_dir, package_name, name)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        hou.hipFile.save(file_name=target, save_to_recent_files=False)
        return target, None
    except Exception as exc:                  # 原因回结果面板/报告展示
        return "", str(exc)


# ----------------------------------------------------------------------
# 阶段 6：压缩（纯文件 IO，可放工作线程）
# ----------------------------------------------------------------------
def zip_package(zip_path, base, package_dir, hip_path="", gate=None,
                should_cancel=None):
    """包目录整体压成 zip，返回 :class:`ZipResult`。

    先写 ``<zip>.part<PID>_<线程id>``（临时名唯一，报告 P2-03）、成功后
    ``os.replace`` 原子替换——取消/失败不会在正式路径留半截 zip 被下次误当
    成品。归档前用 ``realpath`` 检查边界：包内指向包外的符号链接/junction
    跳过，不把本机私有文件卷进提交农场的 zip（报告 P2-02）。
    """
    tmp_path = "{}.part{}_{}".format(
        zip_path, os.getpid(), threading.get_ident())
    result = ZipResult()
    real_pkg = os.path.realpath(package_dir)

    def _cancelled():
        if should_cancel is not None and should_cancel():
            return True
        return gate is not None and gate.wait_if_paused()

    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for root, dirs, files in os.walk(package_dir):
                if _cancelled():
                    raise Cancelled()
                # 目录级链接：os.walk 默认不跟随，但要计数并显式摘掉，
                # 否则用户看不到「跳过」，且 followlinks 语义一变就泄漏
                for name in list(dirs):
                    full_dir = os.path.join(root, name)
                    if not collect.archivable(full_dir, real_pkg):
                        result.skipped += 1
                        dirs.remove(name)
                for name in files:
                    if _cancelled():
                        raise Cancelled()
                    full = os.path.join(root, name)
                    if not collect.archivable(full, real_pkg):
                        result.skipped += 1   # 指向包外的链接：跳过，不泄漏
                        continue
                    arc = os.path.relpath(full, base).replace("\\", "/")
                    archive.write(full, arc)
                    result.count += 1
            # 若当前 hip 不在包目录内（打包后又手动另存到别处），单独附一份
            # 进 zip：hip 是当前工程本身，不是包内链接，故意不做边界检查；
            # 正常另存流程下 hip 已在包目录内，会被跳过。
            if hip_path and os.path.isfile(hip_path) and \
                    not paths.is_within(hip_path, package_dir):
                if _cancelled():
                    raise Cancelled()
                archive.write(hip_path, os.path.basename(hip_path))
                result.count += 1
    except Cancelled:
        _discard(tmp_path)
        result.cancelled = True
        result.count = 0
        result.skipped = 0
        return result
    except Exception as exc:                  # 错误文本回结果面板/报告
        _discard(tmp_path)
        result.error = str(exc)
        return result
    try:
        os.replace(tmp_path, zip_path)
    except OSError as exc:
        _discard(tmp_path)
        result.error = str(exc)
    return result


def _discard(path):
    """清理 .part 临时文件：已不存在/被占用时留着无碍（.part 不是正式名）。"""
    try:
        os.remove(path)
    except OSError:
        pass


# ----------------------------------------------------------------------
# 报告生成（纯文本）
# ----------------------------------------------------------------------
def build_report(refs, targets, plan, package_dir, package_name, mode_text,
                 prefix, stats, failures=None, notes=None,
                 houdini_version="", behavior_notes=None):
    """生成写入包目录的打包日志文本。

    ``behavior_notes`` 是行为层产出的记录行（设计文档 §9），非空时追加
    「打包行为结果」段落——无人值守的批量模式下这是唯一可观测渠道。
    """
    text = collect.build_package_log(
        refs=refs, plan=plan, targets=targets, stats=stats,
        package_dir=package_dir, package_name=package_name,
        mode_text=mode_text, prefix=prefix, failures=failures,
        notes=notes, houdini_version=houdini_version)
    if not behavior_notes:
        return text
    lines = [text.rstrip("\n")]
    lines.append("-" * 60)
    lines.append("打包行为结果（共 {} 项）:".format(len(behavior_notes)))
    for note in behavior_notes:
        lines.append("  {}".format(note))
    lines.append("=" * 60)
    return "\n".join(lines) + "\n"


def write_report(path, text):
    """把报告文本落盘；返回错误文本（成功返回空串）。失败不影响打包结果。"""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return ""
    except OSError as exc:
        log.debug("写打包日志失败: %s", exc)
        return str(exc)
