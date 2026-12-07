"""HDR Library - HDR 环境贴图浏览器。

浏览 HDR 库（缩略图网格），选中场景里的灯光节点（envlight 等，可多选）后
双击缩略图，把 HDR 路径写入这些灯光的环境贴图参数；左上角目标显示
单个灯光路径或选中灯光数量。

设计要点：
- 库按"总目录 / 一级分类子文件夹"组织（如 hdr白天、hdr黑夜、室内、户外），
  递归扫描；第一级子文件夹即分类，左侧侧栏切换（全部 / 收藏 / 各分类），
  分类文件夹可在侧栏右键新建/打开，后续下载的 HDR 放进对应分类即可。
- 打开秒开：扫描是单趟 os.scandir 遍历（Windows/SMB 下枚举数据自带
  mtime/size，整库成本 = 每目录一次列表往返，而非 os.walk+逐文件
  getmtime 的 2N 次往返）；结果落成本地快照（配置目录，目录 mtime 表
  + HDR 状态 + 缩略图对应状态），下次打开先比对目录 mtime——库没动
  就复用内存/快照直接出网格，不做全量重扫。快照比对是"快照 vs 本次
  扫描"的等值比较，双方都来自库盘，与本机时钟无关（NAS 时钟偏差
  不影响判定）。
- 缩略图按需生成：仅缺失/失效的由后台 QThread 调用 Houdini 自带
  hoiiotool 生成（linear→sRGB + 缩放），hoiiotool 路径与子进程环境在
  主线程解析好再传入（线程内不触 HOM——hou.* 非线程安全）；生成完
  线程即退出，无常驻开销；无主缓存（HDR 已删）在真重扫时清理。
  线程不 parent 到窗口：Reload 关窗销毁窗口时，运行中的线程改为
  自行跑完自删（每张图生成前后及子进程等待中均响应中断请求），
  避免 Qt "QThread: Destroyed while thread is still running" 崩溃；
  运行中的线程由模块级 _LIVE_THREADS 留引用（同 automation 的
  _LIVE_ENGINES），防窗口销毁后引用链断掉被 GC 连带析构。
- 缓存固定 256px 宽（清晰度），以相对路径+原扩展名命名（目录用
  __ 连接），子文件夹同名、同名字不同扩展（a.hdr 与 a.exr）不冲突；
  缩略图有效性按"状态等值"判定：生成时记下当时的 HDR mtime+size，
  当前状态与记录一致即有效——不做跨文件 mtime 比大小（缩略图由本机
  写入、HDR mtime 来自它的写入方，NAS 时钟偏差的库上比大小会把刚
  生成的图永久判过期、无限重生成）。文件状态随扫描免费带回参与比对，
  HDR 被原地同名覆盖更新（目录 mtime 对此不敏感）同样会被检出重生成；
  「刷新」按钮强制全量重扫，是一切可疑情形（快照损坏/NAS 时间戳
  异常等）的手动兜底。
- 显示大小：滑条值 = 缩略图宽，网格尺寸固定不随面板宽伸缩（面板宽窄
  只改变每排列数；原"列宽自适应铺满"方案会随面板宽拉伸缩略图，
  用户否决，缩略图是刚体——与 Recipe Library 卡片同一套逻辑）。
- 收藏：右键收藏/取消收藏，侧栏"★ 收藏"一键过滤；收藏以 normcase
  后的绝对路径存 settings（Windows 不区分大小写）。
- 用户设置（库目录/显示大小/全局置顶/收藏）经 houtools.core.settings.JsonStore
  持久化到项目 settings/ 目录（gitignored，随机器各自保存）。
- 窗口经 houtools.ui.window_manager 单例登记，Reload 热加载时自动关闭。
- 本机 hoiiotool（OIIO 2.5.18）的坑：--resize 不支持省略高度的
  "256x" 写法（静默无输出），必须先 --info 取分辨率写全 WxH；
  --colorconvert 需要 OCIO 配置，未设置时会崩溃（自动注入 packages/
  ocio/houdini-config*.ocio）。
"""

import concurrent.futures
import glob
import hashlib
import os
import re
import stat
import subprocess
import threading
import time
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from houtools.core.log import get_logger
from houtools.core.settings import JsonStore
from houtools.dev import status
from houtools.ui import dialogs, qss, theme
from houtools.ui import fonts as tool_fonts
from houtools.ui import sidebar as ui_sidebar
from houtools.ui.badge import FavoriteBadge
from houtools.ui.components import EmptyState, apply_window_surface
from houtools.ui.taskbar import apply_appwindow_flags

log = get_logger("hdrlight.browser")

TOOL_ID = "hdr_library"

HDR_EXTS = (".hdr", ".hdri", ".exr")
THUMB_WIDTH = 256          # 缓存缩略图宽度（固定，保证清晰度）
DEFAULT_THUMB_SIZE = 128   # 打开工具时的默认显示大小（滑条可调 64-256）
ICON_MAX_WIDTH = 400       # 显示图标上限（超过则相对缓存过度放大而模糊）
GRID_PADDING_X = 24        # 网格单元内图标左右的留白
GRID_PADDING_Y = 46        # 网格单元内图标下方留给文件名的高度

# 侧栏特殊分类键（普通分类键为子文件夹名，根目录文件为 ""）
KEY_ALL = "__all__"
KEY_FAV = "__fav__"

# 灯光节点上可能的环境贴图参数，按顺序精确匹配（parm 名全等）：
# env_map = Karma OBJ envlight 与 RenderMan pxrdomelight；
# rman__EnvMap = RenderMan pxrstdenvmaplight；light_texture = 遗留 hlight；
# "map" 放最后兜底（灯光过滤器已在 is_light_node 里排除）
MAP_PARMS = ("env_map", "rman__EnvMap", "envmap", "environment_map",
             "texture_map", "light_texture", "map")
# 灯光类节点判断：类型名包含这些关键字，或带有贴图参数
LIGHT_HINTS = ("light", "env")

_SETTINGS = JsonStore("hdr_library.json", defaults={
    "lib_dir": "",          # 空 = 未配置（不自动扫任何目录，见 get_lib_dir）
    "thumb_size": DEFAULT_THUMB_SIZE,
    "pin_on_top": False,    # 默认不置顶，勾选后按机器各自记住
    "favorites": [],        # 收藏的 HDR 绝对路径（normcase 后）
})

# 扫描快照（可再生缓存，非用户设置）：目录 mtime 表 + HDR 状态 +
# 各缩略图生成时的 HDR 状态。打开时先等值比对目录 mtime（双方都来自
# 库盘的 stat 返回，与本机时钟无关），库没动就直接复用快照——大库/
# 共享盘的日常打开不再触发全量重扫。存本机配置目录，绝不写网络库
# 目录；损坏由 JsonStore 留底 .bak 回退空值（= 视为无快照，全量重扫
# 一遍即恢复），换库目录同理。路径键统一 '/' 分隔的库内相对路径，
# 不存绝对路径（盘符映射/大小写在机器间与重挂载间会漂移）。
_SCAN_INDEX = JsonStore("hdr_scan_index.json", defaults={
    "lib_dir": "",   # normcase 后的库目录；与当前 lib_dir 不符 = 无快照
    "dirs": {},      # {相对目录路径（根为 ""）: mtime_ns}
    "files": {},     # {相对文件路径: [mtime_ns, size]}
    "thumbs": {},    # {相对文件路径: [mtime_ns, size]} 缩略图对应的 HDR 状态
})


# --------------------------------------------------------------------------
# 路径与外部工具
# --------------------------------------------------------------------------

def _suggested_lib_dir():
    """「更换目录」未配置时的对话框起始位置建议：配置目录同根的 HouTools/hdri。

    纯建议：只作 QFileDialog 起点，不产生任何扫描。HDR 库动辄数 GB，
    不设自动默认——必须用户显式指定，未配置就让界面空着。
    """
    pref = os.environ.get("HOUDINI_USER_PREF_DIR")
    if pref:
        return os.path.normpath(
            os.path.join(pref, os.pardir, "HouTools", "hdri"))
    return str(Path.home() / "Documents" / "HouTools" / "hdri")


def get_lib_dir():
    """配置的库目录；settings 里未配置时返回空串。

    不回退任何默认目录：未配置就让界面空着，不显示用户从没设置过
    的路径；「更换目录」对话框的起始位置建议见 _suggested_lib_dir。
    """
    return _SETTINGS.get("lib_dir") or ""


def _houdini_bin():
    """Houdini 安装目录下的 bin 路径（不依赖 cwd）。

    依赖 HOM 展开 $HFS，只能在主线程调用（hou.* 非线程安全）；
    后台线程要用的路径须先在此解析好再作为参数传入。
    """
    try:
        import hou
        return os.path.join(hou.text.expandString("$HFS"), "bin")
    except ImportError:
        env = os.environ.get("HFS")
        if env:
            return os.path.join(env, "bin")
        return None


def _oiiotool_path():
    """hoiiotool/oiiotool 可执行文件路径，找不到返回 None。

    须经 _houdini_bin 触 HOM，只能在主线程调用。
    """
    bin_dir = _houdini_bin()
    if not bin_dir:
        return None
    for name in ("hoiiotool.exe", "hoiiotool", "oiiotool.exe", "oiiotool"):
        p = os.path.join(bin_dir, name)
        if os.path.exists(p):
            return p
    return None


def _ocio_env():
    """hoiiotool 做 linear→sRGB 转换需要 OCIO 配置，缺失时会崩溃。

    内部经 _houdini_bin 触 HOM，只能在主线程调用，结果传给后台线程。
    """
    if os.environ.get("OCIO"):
        return dict(os.environ)
    env = dict(os.environ)
    bin_dir = _houdini_bin()
    if bin_dir:
        pkgs = os.path.join(bin_dir, "..", "packages", "ocio")
        cfgs = glob.glob(os.path.join(pkgs, "houdini-config*.ocio")) or \
            glob.glob(os.path.join(pkgs, "*config*.ocio"))
        if cfgs:
            env["OCIO"] = sorted(cfgs)[0]
    return env


# --------------------------------------------------------------------------
# 收藏
# --------------------------------------------------------------------------

def _norm_path(path):
    """收藏键：绝对路径 + normcase（Windows 不区分大小写）。"""
    return os.path.normcase(os.path.abspath(path))


def get_favorites():
    return {_norm_path(p) for p in (_SETTINGS.get("favorites") or [])}


def set_favorite(hdr_path, fav):
    """添加/移除收藏并持久化，返回操作后的收藏状态。"""
    favs = get_favorites()
    key = _norm_path(hdr_path)
    if fav:
        favs.add(key)
    else:
        favs.discard(key)
    _SETTINGS.set("favorites", sorted(favs))
    return fav


# --------------------------------------------------------------------------
# 缩略图
# --------------------------------------------------------------------------

def thumb_cache_dir(lib_dir):
    return os.path.join(lib_dir, ".thumb_cache")


def _thumb_name(rel):
    """库内相对路径（统一 '/' 分隔）→ 缩略图缓存文件名。

    目录用 __ 连接，子文件夹同名、同名字不同扩展不冲突；相对路径
    本身含 __ 时（a__b/x.hdr 与 a/b/x.hdr 得到同一个缓存名互相覆盖），
    追加相对路径（按平台原生分隔符，与历史缓存命名一致）的 8 位 md5
    短哈希消歧；不含 __ 的路径命名保持不变，旧缓存不受影响。缓存可
    重新生成，新旧命名并存无害。
    """
    native = rel.replace("/", os.sep)
    safe = native.replace(os.sep, "__").replace("/", "__")
    if "__" in native:
        digest = hashlib.md5(native.encode("utf-8")).hexdigest()[:8]
        safe += "-" + digest
    return safe + ".jpg"


def thumb_path(lib_dir, hdr_path):
    """缓存缩略图路径：按相对路径+原扩展名命名（目录用 __ 连接），
    子文件夹同名、同名字不同扩展（a.hdr 与 a.exr）不冲突。"""
    rel = os.path.relpath(hdr_path, lib_dir).replace(os.sep, "/")
    return os.path.join(thumb_cache_dir(lib_dir), _thumb_name(rel))


def _run_oiiotool(cmd, env, timeout, interrupt=None):
    """运行 hoiiotool 子进程，1 秒粒度轮询等待，返回 (stdout, rc)。

    interrupt() 返回 True（Reload/关窗）或超时都立即 kill 子进程，
    不让生成线程卡在最长 120s 的外部调用上。CREATE_NO_WINDOW 防止
    每次调用弹控制台窗口（后台批量生成时会连续闪黑框）。
    """
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
        creationflags=flags)
    deadline = time.monotonic() + timeout
    while True:
        try:
            out, _err = proc.communicate(timeout=1)
            return out, proc.returncode
        except subprocess.TimeoutExpired:
            if (interrupt is not None and interrupt()) \
                    or time.monotonic() >= deadline:
                proc.kill()
                try:
                    proc.communicate(timeout=5)
                except Exception as exc:
                    # kill 后收尾仍失败（管道异常等罕见情况）：留痕迹再兜底等待
                    log.debug("oiiotool post-kill cleanup failed: %s", exc)
                    proc.wait()
                return b"", -1


def _image_size(oiiotool, image_path, env, interrupt=None):
    """用 hoiiotool --info 读取分辨率，返回 (w, h)，失败返回 None。"""
    out, rc = _run_oiiotool(
        [oiiotool, "--info", image_path], env, 30, interrupt)
    if rc != 0:
        # 停止/关窗/刷新打断时子进程被 kill（rc=-1）属有意行为，与
        # make_thumbnail 同款守卫，不记假告警
        if interrupt is None or not interrupt():
            log.warning("oiiotool --info failed for %s (rc=%s)",
                        image_path, rc)
        return None
    text = out.decode("utf-8", "ignore")
    # --info 首行格式 "<路径> :   <宽> x   <高>, <N> channel, ..."：
    # 尺寸锚定在" : "分隔符之后的行首并后跟逗号——裸 search 会把
    # 路径里的 NxM（如 v2x4_test.hdr 的 2x4）抢先当成分辨率
    for line in text.splitlines():
        m = re.search(r"\s:\s*(\d+)\s*x\s*(\d+)\s*,", line)
        if m:
            return (int(m.group(1)), int(m.group(2)))
    # 兜底：输出格式变化（无 " : " 锚点）时取最后一个匹配（尺寸行
    # 靠近输出末尾），避免文件名里的 NxM 抢占首次匹配
    matches = re.findall(r"(\d+)\s*x\s*(\d+)", text)
    if matches:
        w, h = matches[-1]
        return (int(w), int(h))
    log.warning("cannot parse image size from oiiotool --info: %s",
                image_path)
    return None


def make_thumbnail(lib_dir, hdr_path, oiiotool, env, interrupt=None):
    """生成单张缩略图，返回缩略图路径；失败或被中断返回 None。

    oiiotool 与 env 须由调用方在主线程解析好传入（_oiiotool_path/
    _ocio_env 依赖 HOM 展开 $HFS，工作线程内不得调 hou.*）；
    oiiotool 为空（未找到 hoiiotool）时记告警并跳过。
    先写 ~tmp_ 临时文件再原子改名，避免被中断/失败时留下半张
    比 HDR 新的坏缩略图（mtime 失效机制会被它骗过）。临时名必须
    以 .jpg 结尾：OIIO 靠扩展名选输出格式写入器，未知后缀（曾用
    .part）会让 hoiiotool 直接报错，整条生成链路失败。
    """
    if not oiiotool:
        log.warning("hoiiotool not found, cannot generate thumbnails")
        return None
    out = thumb_path(lib_dir, hdr_path)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    # 临时名带线程标识：刷新时旧线程未及停止而新线程已开工，两者可能
    # 同时生成同一张 HDR，固定临时名会互相覆写留下坏缩略图
    tmp_out = os.path.join(
        os.path.dirname(out),
        "~tmp_{}_{}".format(threading.get_ident(), os.path.basename(out)))
    size = _image_size(oiiotool, hdr_path, env, interrupt)
    if not size or size[0] <= 0:
        return None
    th = max(1, int(round(size[1] * float(THUMB_WIDTH) / size[0])))
    cmd = [
        oiiotool, hdr_path,
        "--colorconvert", "linear", "sRGB",
        "--resize", "{}x{}".format(THUMB_WIDTH, th),
        "-d", "uint8",
        "-o", tmp_out,
    ]
    _out, rc = _run_oiiotool(cmd, env, 120, interrupt)
    if rc != 0:
        if os.path.exists(tmp_out):
            try:
                os.remove(tmp_out)
            except OSError as exc:
                log.warning("cannot remove partial thumb %s: %s", tmp_out, exc)
        if interrupt is None or not interrupt():
            log.warning("thumbnail generation failed for %s (rc=%s)",
                        hdr_path, rc)
        return None
    os.replace(tmp_out, out)
    return out if os.path.exists(out) else None


def _scan_library(lib_dir):
    """单趟 os.scandir 遍历库目录 → (records, dir_mtimes, thumb_names)。

    - records: [(rel, category, mtime_ns, size)]，rel 统一 '/' 分隔；
      category 为第一级子文件夹名（嵌套归第一级，根目录文件为 ""），
      已按 (分类小写, 文件名小写) 排序（与旧 _iter_hdrs 输出序一致）
    - dir_mtimes: {相对目录路径: mtime_ns}，含根 ""（根目录文件的
      增删只改根 mtime，必须记档）；跳过隐藏目录（含 .thumb_cache）
    - thumb_names: {缓存文件名: mtime_ns}，.thumb_cache 下的 .jpg

    Windows（含 SMB）上 scandir 的目录枚举数据自带 mtime/size，
    entry.stat(follow_symlinks=False) 直接取缓存值、不产生额外系统
    调用——整库成本 = 每目录一次列表往返。旧实现 os.walk 丢掉这些
    数据再逐文件 getmtime，是 2N 次往返，网络盘上那才是打开卡顿的
    大头。任何一层目录列表失败只告警跳过（该子树本轮视作不存在，
    下轮目录比对自然判变化重扫）。

    返回第 4 个值 complete：本轮扫描是否完整（根目录 stat 失败、任一
    子树列表失败、任一文件 stat 失败都算不完整）。调用方必须拿它把关：
    **扫描不完整 ⇒ 不做破坏性清理、不覆写快照**——否则失败子树的
    缩略图不在 expected_names 里，会被 clean_stale_thumbs 当"无主"
    整批物理删除（根目录失败时清空整个缓存），NAS 上重生成是小时级
    成本（与 AGENTS.md"喂 os.remove 前必须校验"同一精神）。
    """
    records = []
    dir_mtimes = {}
    thumb_names = {}
    complete = True
    if not lib_dir:
        return records, dir_mtimes, thumb_names, complete  # 未配置：不扫文件系统
    try:
        dir_mtimes[""] = os.stat(lib_dir).st_mtime_ns
    except OSError as exc:
        log.warning("cannot stat %s: %s", lib_dir, exc)
        complete = False
        return records, dir_mtimes, thumb_names, complete
    stack = [(lib_dir, "")]
    while stack:
        abs_dir, rel_dir = stack.pop()
        try:
            with os.scandir(abs_dir) as it:
                entries = list(it)
        except OSError as exc:
            log.warning("cannot scan %s: %s", abs_dir, exc)
            complete = False
            continue
        for entry in entries:
            name = entry.name
            try:
                if entry.is_dir(follow_symlinks=False):
                    if name.startswith("."):
                        continue  # 隐藏目录（.thumb_cache 等）不扫不记
                    st = entry.stat(follow_symlinks=False)
                    child_rel = name if not rel_dir else rel_dir + "/" + name
                    dir_mtimes[child_rel] = st.st_mtime_ns
                    stack.append((os.path.join(abs_dir, name), child_rel))
                elif name.lower().endswith(HDR_EXTS):
                    st = entry.stat(follow_symlinks=False)
                    rel = name if not rel_dir else rel_dir + "/" + name
                    records.append((
                        rel,
                        rel_dir.split("/", 1)[0] if rel_dir else "",
                        st.st_mtime_ns, st.st_size))
            except OSError as exc:
                log.warning("cannot stat %s: %s", entry.path, exc)
                complete = False
    records.sort(key=lambda r: (r[1].lower(), r[0].rsplit("/", 1)[-1].lower()))
    # 缩略图缓存单独一趟列表（目录 mtime 走查里它被当作隐藏目录跳过，
    # 但跳扫路径需要"现存缓存名"来判有效性）；目录不存在属首跑常态
    cache = thumb_cache_dir(lib_dir)
    try:
        with os.scandir(cache) as it:
            for entry in it:
                if entry.name.lower().endswith(".jpg"):
                    thumb_names[entry.name] = \
                        entry.stat(follow_symlinks=False).st_mtime_ns
    except OSError as exc:
        log.debug("no thumb cache listing %s: %s", cache, exc)
    return records, dir_mtimes, thumb_names, complete


def _load_scan_index(lib_dir):
    """读取扫描快照；lib_dir 不匹配或内容不完整返回 None（走全量重扫）。

    快照是可再生缓存：损坏（JsonStore 已留底 .bak）或换库目录都按
    无快照处理，全量重扫一遍即恢复，无需任何修复动作。
    """
    if _SCAN_INDEX.get("lib_dir") != os.path.normcase(os.path.abspath(lib_dir)):
        return None
    dirs = _SCAN_INDEX.get("dirs")
    files = _SCAN_INDEX.get("files")
    thumbs = _SCAN_INDEX.get("thumbs")
    if not isinstance(dirs, dict) or not isinstance(files, dict) \
            or not isinstance(thumbs, dict) or "" not in dirs:
        return None
    return {"dirs": dirs, "files": files, "thumbs": thumbs}


def _save_scan_index(lib_dir, dirs, files, thumbs):
    _SCAN_INDEX.set("lib_dir", os.path.normcase(os.path.abspath(lib_dir)),
                    save=False)
    _SCAN_INDEX.set("dirs", dict(dirs), save=False)
    _SCAN_INDEX.set("files", dict(files), save=False)
    _SCAN_INDEX.set("thumbs", dict(thumbs), save=False)
    _SCAN_INDEX.save()  # 单次原子写（JsonStore 临时文件 + os.replace）


def _rel_of(lib_dir, path):
    """绝对路径 → 库内相对路径（'/' 分隔）；无法相对化（跨盘符等）
    返回 None。"""
    try:
        return os.path.relpath(path, lib_dir).replace(os.sep, "/")
    except ValueError:
        return None


def _resolve_thumbs(lib_dir, records, thumb_names, recorded):
    """判定每个 HDR 的缩略图有效性，返回 (thumb_by_rel, states, need_gen,
    adopted)。

    - thumb_by_rel: {rel: 缩略图绝对路径或 None}
    - states: {rel: [mtime_ns, size]} 本轮采用的最终记档状态（含新
      采用项，调用方回写快照）
    - need_gen: 需要重新生成的 rel 列表（保序）
    - adopted: 凭迁移启发式沿用的历史缓存数量

    有效性判定是**状态等值**：生成缩略图时记下当时的 HDR mtime+size
    （recorded），当前状态与记录一致即有效。不做"缩略图比 HDR 新"的
    跨文件 mtime 比大小——缩略图由本机经 SMB 写入、盖的是本机时钟，
    HDR 的 mtime 来自它各自的写入方；NAS 时钟偏差几十分钟的库上，
    比大小会把刚生成的图永久判过期、每轮刷新无限重生成。等值比较
    双方都是库盘返回的同一套时间戳，与任何本机时钟无关。

    无记录的历史缓存（首次升级 / 快照丢失）按旧启发式迁移采用：缓存
    不旧于 HDR 即沿用并立即记档，此后走状态等值——存量库升级零重生成。
    """
    thumb_by_rel = {}
    states = {}
    need_gen = []
    adopted = 0
    for rel, _category, mtime_ns, size in records:
        name = _thumb_name(rel)
        tpath = os.path.join(thumb_cache_dir(lib_dir), name)
        rec = recorded.get(rel)
        if rec is not None:
            if name in thumb_names and list(rec) == [mtime_ns, size]:
                thumb_by_rel[rel] = tpath
                states[rel] = [mtime_ns, size]
                continue
        elif name in thumb_names and thumb_names[name] >= mtime_ns:
            # 迁移采用（仅无记录的缓存走这里；mtime 比大小继承旧版
            # 语义，时钟差库上判不准的个别图会重生成一次后记档稳定）
            thumb_by_rel[rel] = tpath
            states[rel] = [mtime_ns, size]
            adopted += 1
            continue
        thumb_by_rel[rel] = None
        need_gen.append(rel)
    return thumb_by_rel, states, need_gen, adopted


def _iter_hdrs(lib_dir):
    """递归列出库里的 HDR，返回 [(path, category)]。

    category 为第一级子文件夹名（嵌套子文件夹归到第一级），
    根目录文件为 ""；跳过隐藏目录（含 .thumb_cache）。
    兼容入口（脚本/测试用；窗口扫描走 _scan_library 单趟 scandir 版）。
    """
    records, _dirs, _thumbs, _complete = _scan_library(lib_dir)
    return [(os.path.join(lib_dir, rel.replace("/", os.sep)), category)
            for rel, category, _m, _s in records]


def list_categories(lib_dir):
    """库目录下的一级子文件夹（含空分类），已排除隐藏目录，排序返回。

    lib_dir 为空（未配置）直接返回空——不 os.listdir("")，否则控制台
    每次 reload/刷新都刷一条 cannot list 警告。独立辅助函数：窗口的
    侧栏分类改从扫描快照的目录表推导（见 _rebuild_sidebar），不再
    listdir+isdir 逐项探测（网络盘上那又是 K 次往返）。
    """
    if not lib_dir:
        return []
    try:
        names = os.listdir(lib_dir)
    except OSError as exc:
        log.warning("cannot list %s: %s", lib_dir, exc)
        return []
    return sorted(
        (n for n in names
         if not n.startswith(".") and os.path.isdir(os.path.join(lib_dir, n))),
        key=str.lower)


def scan_hdrs(lib_dir):
    """递归扫描 HDR 库目录，返回 [(hdr_path, category, thumb_path_or_None), ...]。

    兼容入口（脚本/测试用）：有效性与窗口 reload 同语义——快照记录的
    状态等值优先，无记录的历史缓存按迁移启发式沿用。
    """
    records, _dirs, thumb_names, _complete = _scan_library(lib_dir)
    snapshot = _load_scan_index(lib_dir) if lib_dir else None
    thumb_by_rel, _states, _gen, _adopted = _resolve_thumbs(
        lib_dir, records, thumb_names, snapshot["thumbs"] if snapshot else {})
    return [(os.path.join(lib_dir, rel.replace("/", os.sep)), category,
             thumb_by_rel[rel])
            for rel, category, _m, _s in records]


def _cache_dir_is_link(cache):
    """`.thumb_cache` 是否为符号链接 / Windows junction（reparse point）。

    Python 3.12+ 才有 ``os.path.isjunction``，H21（3.11）没有——统一走
    lstat：Windows 用 FILE_ATTRIBUTE_REPARSE_POINT（symlink 与 junction
    都带该位），POSIX 用 S_ISLNK。链接目标可能是任意目录，跟随清理会把
    目标里所有"不认识"的 JPG 物理删掉。
    """
    try:
        st = os.lstat(str(cache))
    except OSError:
        return False
    if os.name == "nt":
        return bool(getattr(st, "st_file_attributes", 0)
                    & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return stat.S_ISLNK(st.st_mode)


def clean_stale_thumbs(lib_dir, expected_names=None):
    """删除已无对应 HDR 的残留缩略图（含历史 .part 残片），返回删除数量。

    ⚠ `~tmp_<线程id>_*.jpg` 在途临时文件一律不删：reload 先 _stop_worker
    打断旧线程，但中断按 1s 粒度生效（子进程 kill + 收尾可超 1s）、
    wait(1000) 未必等到线程真正退出——把顺序防护升级为内容防护，旧线程
    随后的 os.replace 才不会对着被删的临时名失败（单张有兜底但那张白
    生成）。.part 是历史版本残片、新代码不产，仍照删。

    ⚠ `.thumb_cache` 本身是 junction/symlink 时跳过清理：isdir/scandir
    会跟随链接，把目标目录里的非工具 JPG 当"无主缓存"整批物理删除。
    """
    cache = thumb_cache_dir(lib_dir)
    if not os.path.isdir(cache):
        return 0
    if _cache_dir_is_link(cache):
        log.warning("thumb cache is a symlink/junction, skip stale thumb "
                    "cleanup: %s", cache)
        return 0
    if expected_names is None:
        records, _dirs, _thumbs, complete = _scan_library(lib_dir)
        if not complete:
            # 扫描不完整：expected_names 缺失败子树，按它清理会误删——
            # 宁可留残留（下次完整扫描再清）也不做破坏性动作
            log.warning("scan incomplete, skip stale thumb cleanup")
            return 0
        expected_names = {_thumb_name(rel)
                          for rel, _c, _m, _s in records}
    removed = 0
    try:
        with os.scandir(cache) as it:
            candidates = [e.name for e in it
                          if e.name.lower().endswith((".jpg", ".part"))]
    except OSError as exc:
        log.warning("cannot list %s: %s", cache, exc)
        return 0
    for base in candidates:
        if base.startswith("~tmp_"):
            continue
        if base not in expected_names:
            try:
                os.remove(os.path.join(cache, base))
                removed += 1
            except OSError as exc:
                log.warning("cannot remove stale thumb %s: %s",
                            os.path.join(cache, base), exc)
    return removed


# --------------------------------------------------------------------------
# 灯光赋值逻辑
# --------------------------------------------------------------------------

def find_map_parm(node):
    """返回节点上第一个存在的环境贴图参数名，找不到返回 None。"""
    for name in MAP_PARMS:
        if node.parm(name) is not None:
            return name
    return None


def _find_lop_texture_parm(node):
    """找 LOP 灯（domelight 家族等）的环境贴图参数。

    Solaris 灯的环境贴图是 USD 输入 inputs:texture:file，LOP 把带特
    殊字符的参数名 punycode 化（如 xn__inputstexturefile_r3ah），无法
    按名字直取；按"名字含 texturefile"特征匹配，并返回其 _control
    姊妹参数（USD 属性作者状态，须为 'set' 值才会写入 stage）。
    返回 (值参数, 控制参数或 None)。
    """
    value = None
    control = None
    for parm in node.parms():
        name = parm.name().lower()
        if "texturefile" not in name:
            continue
        if "_control" in name:
            control = control or parm
        else:
            value = value or parm
    return value, control


def is_light_node(node):
    """判断节点是否可作为 HDR 赋值目标。灯光过滤器不接收环境贴图。"""
    try:
        type_name = node.type().name().lower()
        if "filter" in type_name:
            return False
        if find_map_parm(node):
            return True
        return any(h in type_name for h in LIGHT_HINTS)
    except Exception as exc:
        # 已销毁/非法节点（如选中推送里的 network box）落在这里，属预期
        log.debug("is_light_node check failed: %s", exc)
        return False


def get_target_nodes():
    """当前选中的全部灯光目标（保持选择顺序），没有则返回空列表。"""
    import hou
    return [node for node in hou.selectedNodes() if is_light_node(node)]


def get_target_node():
    """从当前选中节点里找第一个灯光目标，没有则返回 None。"""
    nodes = get_target_nodes()
    return nodes[0] if nodes else None


def assign_hdr(hdr_path, node=None):
    """把 HDR 路径赋给一个灯光节点，返回 (节点路径, 参数显示名)。

    node 缺省时取当前选中的第一个灯光；多选批量赋值用 assign_hdr_to_nodes。
    支持的灯型与参数结构见 _assign_hdr_to_node。
    """
    node = node or get_target_node()
    if node is None:
        raise RuntimeError(
            "请先在场景中选中一个灯光节点（如 OBJ envlight / LOP domelight）")
    return _assign_hdr_to_node(hdr_path, node)


def assign_hdr_to_nodes(hdr_path, nodes):
    """把 HDR 路径批量赋给多个灯光节点，返回 (成功, 失败) 两个列表。

    成功项为 (节点路径, 参数显示名)，失败项为 (节点路径, 错误说明)；
    单个节点失败（如非 dome 灯没有环境贴图参数）不中断其余节点。
    """
    ok, failed = [], []
    for node in nodes:
        try:
            ok.append(_assign_hdr_to_node(hdr_path, node))
        except Exception as exc:
            log.warning("assign to %s failed: %s", node.path(), exc)
            failed.append((node.path(), str(exc)))
    return ok, failed


def _assign_hdr_to_node(hdr_path, node):
    """单灯光赋值核心，返回 (节点路径, 参数显示名)。

    支持（已用 hython 实测参数结构）：
    - OBJ envlight（Karma）：env_map；skymap_enable != 0（程序化天空）
      时 env_map 被禁用，先关天空模式再赋值
    - RenderMan dome 灯（pxrdomelight / pxrstdenvmaplight）：
      env_map / rman__EnvMap，走通用匹配
    - LOP domelight 全家族（Solaris）：USD 输入 inputs:texture:file，
      参数名被 punycode 化（xn__inputstexturefile_*），按特征匹配；
      其 _control 参数（作者状态）默认即 'set'，若被改过则修正，否则
      值不会写入 USD stage
    其余灯型（distant/point/rect 等非 dome 灯）本无环境贴图参数，抛错说明。
    写入显式 follow_parm_reference=False：Parm.set 默认沿 channel
    reference 链改到被引用参数头上（HOM 文档），赋贴图应当直接改本参数
    并就地断链，而不是把路径写进别人的参数。
    """
    path = os.path.abspath(hdr_path).replace("\\", "/")

    parm_name = find_map_parm(node)
    if parm_name:
        sky = node.parm("skymap_enable")
        if sky is not None and sky.eval():
            sky.set(0, follow_parm_reference=False)
        node.parm(parm_name).set(path, follow_parm_reference=False)
        return node.path(), parm_name

    value, control = _find_lop_texture_parm(node)
    if value is not None:
        if control is not None and control.evalAsString() != "set" \
                and "set" in (control.menuItems() or []):
            control.set("set", follow_parm_reference=False)
        value.set(path, follow_parm_reference=False)
        return node.path(), value.description() or value.name()

    raise RuntimeError(
        "节点 {} 上找不到环境贴图参数——该灯类型可能不支持环境贴图"
        "（如 distant / point / rect 等非 dome 灯）".format(node.path()))


# --------------------------------------------------------------------------
# 后台缩略图线程
# --------------------------------------------------------------------------

# 运行中的缩略图线程留引用位：线程无 parent，窗口销毁后若这是唯一
# Python 引用，GC 析构运行中的 QThread 在 Qt6 下直接 qFatal。
# NameError 守卫：本模块会被 Reload Modules 重载，模块体重跑会把绑定
# 换成新空集合、让旧集合失去引用根——reload 在同一 module dict 里
# 执行、已有名字可见，守卫让重载后沿用旧集合（同 automation 的
# _LIVE_ENGINES 手法）。
try:
    _LIVE_THREADS
except NameError:
    _LIVE_THREADS = set()


class ThumbnailThread(QtCore.QThread):
    """后台线程池批量生成缺失缩略图。

    - 不 parent 到窗口：Reload/关窗时窗口可能被 deleteLater，QObject 带
      运行中的 QThread 一起销毁会报 "QThread: Destroyed while thread is
      still running"（Windows 上有崩溃风险）。改为窗口持 Python 引用 +
      模块级 _LIVE_THREADS 留引用，线程结束自删；中断请求在每张开工
      前后及子进程等待中响应。
    - 并发数按机器性能取中低档（核数/4，夹在 2..4）：每张 hoiiotool
      是独立子进程，几张并行能吃掉空闲核，又给 Houdini 留足余量。
    - oiiotool 与 oiiotool_env 由调用方在主线程解析好传入：线程内
      不 import hou、不调任何 HOM（hou.* 非线程安全）。
    - progress(done, total) 每完成一张发一次；pause()/resume() 让每张
      开工前挂起等待（进行中的一张会跑完），停止用 requestInterruption。
    """

    thumbReady = QtCore.Signal(str, str)   # hdr_path, thumb_path
    finishedCount = QtCore.Signal(int)     # 成功数量
    progress = QtCore.Signal(int, int)     # 已完成数, 总数

    def __init__(self, lib_dir, hdr_paths, oiiotool, oiiotool_env):
        super().__init__()
        self.lib_dir = lib_dir
        self.hdr_paths = hdr_paths
        # 主线程已解析好的 hoiiotool 路径与子进程环境（线程内零 HOM）
        self.oiiotool = oiiotool
        self.oiiotool_env = oiiotool_env
        cores = os.cpu_count() or 4
        self.workers = max(2, min(4, cores // 4))
        self._mutex = QtCore.QMutex()
        self._pause_cond = QtCore.QWaitCondition()
        self._paused = False

    def pause(self):
        self._mutex.lock()
        self._paused = True
        self._mutex.unlock()

    def resume(self):
        self._mutex.lock()
        self._paused = False
        self._mutex.unlock()
        self._pause_cond.wakeAll()

    def is_paused(self):
        return self._paused

    def _wait_if_paused(self):
        """在暂停标志与中断请求之间等待；唤醒条件：resume 或停止。"""
        self._mutex.lock()
        try:
            while self._paused and not self.isInterruptionRequested():
                self._pause_cond.wait(self._mutex)
        finally:
            self._mutex.unlock()

    def run(self):
        total = len(self.hdr_paths)
        counter = {"done": 0, "ok": 0}
        lock = threading.Lock()
        interrupt = self.isInterruptionRequested

        def work(path):
            out = None
            try:
                if not interrupt():
                    self._wait_if_paused()
                    if not interrupt():
                        out = make_thumbnail(
                            self.lib_dir, path, self.oiiotool,
                            self.oiiotool_env, interrupt=interrupt)
            except Exception as exc:
                # 单张异常不能让 pool.map 中止：剩余任务会被跳过，
                # finishedCount 不再发射，进度条永远停住
                log.warning("thumbnail worker failed for %s: %s", path, exc)
            with lock:
                counter["done"] += 1
                counter["ok"] += 1 if out else 0
            if out:
                self.thumbReady.emit(path, out)
            self.progress.emit(counter["done"], total)

        with concurrent.futures.ThreadPoolExecutor(
                max_workers=self.workers) as pool:
            list(pool.map(work, self.hdr_paths))
        self.finishedCount.emit(counter["ok"])


class _ThumbList(QtWidgets.QListWidget):
    """缩略图网格：左键点在条目外的空白处则取消选中
    （与 Recipe Library 网格同款交互）。"""

    emptyClicked = QtCore.Signal()

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton \
                and self.itemAt(event.position().toPoint()) is None:
            self.emptyClicked.emit()
        super().mousePressEvent(event)


# --------------------------------------------------------------------------
# 窗口
# --------------------------------------------------------------------------

class _HdrLibraryWindow(QtWidgets.QWidget):
    """HDR 库浏览器主窗口（经 window_manager 单例登记）。"""

    FIT_DELAY_MS = 150     # 面板尺寸变化后重排网格的防抖
    SIDEBAR_MIN = 140
    SIDEBAR_MAX = 300

    STYLE_SHEET = qss.window_qss()

    def __init__(self, lib_dir, parent=None, flags=None, embedded=False):
        if embedded:
            # 页面形态：无窗口标志（QStackedWidget 子部件）
            super().__init__(parent)
        else:
            if flags is None:
                flags = QtCore.Qt.Window
            super().__init__(parent, flags)
        self._embedded = bool(embedded)
        self.setObjectName("htWindow")
        self.lib_dir = lib_dir
        apply_window_surface(self)
        self._thread = None
        self._last_targets = None
        self._category_key = KEY_ALL
        self._favs = get_favorites()
        self._hdrs = []   # 最近一次 scan_hdrs 的结果，供侧栏计数复用
        self._thumbs = {}        # path -> 缩略图路径或 None
        self._item_by_path = {}  # path -> 当前网格里的条目（随过滤重建）
        self._pending_icons = {}  # 待批量应用的缩略图（防每张一重排）
        # 扫描快照的内存镜像（None = 本窗口还没完成过任何一轮 reload；
        # showEvent 的自动扫描用它区分"会话内重开复用内存"与"重启后
        # 从快照重建"）
        self._scan_dirs = None    # {相对目录: mtime_ns} 目录 mtime 表
        self._file_states = None  # {相对路径: [mtime_ns, size]}
        self._thumb_states = None  # {相对路径: [mtime_ns, size]} 缩略图对应状态
        self._badge = FavoriteBadge()  # 收藏角标（共享组件，见 ui.badge）
        self._placeholder = self._make_placeholder()

        if not embedded:
            self.setWindowTitle("HDR Library")
            self.resize(1080, 620)
        self.setStyleSheet(self.STYLE_SHEET)
        if not embedded:
            apply_appwindow_flags(self)  # 任务栏常驻（失败静默）
        tool_fonts.apply(self)   # 工具统一字体（子树继承）
        # ---- 顶部栏 ----
        self.target_label = QtWidgets.QLabel("灯光: (未选中)")
        self.target_label.setStyleSheet(
            "padding: 4px 8px; color: {}; background: transparent;".format(
                theme.color("TEXT_2")))
        self.dir_label = QtWidgets.QLabel()
        self.dir_label.setStyleSheet(
            "color: {}; background: transparent;".format(
                theme.color("TEXT_3")))
        self.dir_btn = QtWidgets.QPushButton("更换目录...")
        self.refresh_btn = QtWidgets.QPushButton("刷新")
        self.pin_chk = QtWidgets.QCheckBox("全局置顶")
        self.pin_chk.setChecked(bool(
            self.windowFlags() & QtCore.Qt.WindowStaysOnTopHint))
        self.pin_chk.setToolTip("勾选后窗口始终浮在所有软件之上；"
                                "取消勾选或手动最小化则恢复正常")
        if embedded:
            # 页面没有窗口标志可设，置顶无意义——隐藏（窗口模式保留）
            self.pin_chk.setVisible(False)
        self.size_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.size_slider.setRange(64, 256)
        self.size_slider.setValue(int(_SETTINGS.get("thumb_size")))
        self.size_slider.setFixedWidth(140)
        self.size_slider.setToolTip(
            "基准大小：决定缩略图尺寸与每排列数（网格不随面板宽拉伸）")
        self.size_label = QtWidgets.QLabel("{}px".format(self.size_slider.value()))

        top = QtWidgets.QHBoxLayout()
        # 全部控件从左往右依次排列（面板拉宽不重排）：功能组之间用固定
        # 间隔留白（路径与"更换目录"、大小滑条与数值保持组内紧凑），
        # 行尾弹性间隔吸收多余宽度
        top.addWidget(self.target_label)
        top.addSpacing(16)
        top.addWidget(self.dir_label)
        top.addWidget(self.dir_btn)
        top.addSpacing(16)
        top.addWidget(self.refresh_btn)
        top.addSpacing(16)
        top.addWidget(self.pin_chk)
        top.addSpacing(16)
        top.addWidget(QtWidgets.QLabel("大小:"))
        top.addWidget(self.size_slider)
        top.addWidget(self.size_label)
        top.addStretch(1)

        # ---- 分类侧栏 ----
        self.sidebar = QtWidgets.QListWidget()
        self.sidebar.setMinimumWidth(self.SIDEBAR_MIN)
        self.sidebar.setMaximumWidth(self.SIDEBAR_MAX)
        # 行绘制共享 delegate（图标 + 名称 + 右对齐计数 + 选中高亮，
        # 与 Recipe Library 分类板块同款）；行底色与视口同色保证全栏统一
        self.sidebar.setItemDelegate(ui_sidebar.SidebarDelegate())
        # 底色实时取 FIELD token（PANEL_BG 固化常量已删，2026-12-02 审查
        # 修复 U-2——固化值切主题后不跟随）
        self.sidebar.viewport().setStyleSheet(
            "background-color: %s;" % theme.color("FIELD"))
        self.sidebar.currentItemChanged.connect(self._on_category_changed)
        self.sidebar.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.sidebar.customContextMenuRequested.connect(self._on_sidebar_menu)

        # ---- 缩略图列表 ----
        self.list = _ThumbList()
        self.list.setViewMode(QtWidgets.QListWidget.IconMode)
        # 空状态覆盖层（网格无条目时显示品牌空状态；不拦截鼠标）
        self._empty_state = EmptyState(
            "还没有 HDR 文件",
            "点「更换目录」指定 HDR 库；库有增删时点「刷新」重新扫描。",
            "empty_folder.svg", parent=self.list.viewport())
        self._empty_state.setAttribute(
            QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._empty_state.hide()
        self.list.viewport().installEventFilter(self)
        # IconMode 默认 movement=Free（桌面图标语义：条目可被按住拖离
        # 网格槽位，且不区分左右键），拖过的条目还会记住自定义位置
        # 不再随网格重排。固定 Static 锁定网格位置
        self.list.setMovement(QtWidgets.QListWidget.Static)
        self.list.setResizeMode(QtWidgets.QListWidget.Adjust)
        # 性能关键项：Batched 分批重排 + UniformItemSizes，
        # 条目多时拖动面板/滚动不卡顿
        self.list.setLayoutMode(QtWidgets.QListWidget.Batched)
        self.list.setUniformItemSizes(True)
        self.list.setWordWrap(True)
        self.list.itemDoubleClicked.connect(self._on_double_click)
        self.list.emptyClicked.connect(self._on_empty_clicked)
        self.list.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._on_context_menu)

        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self.splitter.setHandleWidth(4)
        self.splitter.addWidget(self.sidebar)
        self.splitter.addWidget(self.list)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([190, 890])

        # ---- 底部状态行（保留边框，仅承载非通知的常驻信息）----
        # 动作结果与错误统一走 dev.status → 左下角 Toast，不在这里闪烁
        self.status_line = QtWidgets.QLabel(
            "选中场景里的灯光节点后，双击缩略图即可链接贴图")
        self.status_line.setObjectName("hdrStatusLine")

        # ---- 缩略图生成进度（仅生成中显示）----
        self.progress_label = QtWidgets.QLabel()
        self.progress_bar = QtWidgets.QProgressBar()
        self.pause_btn = QtWidgets.QPushButton("暂停")
        self.stop_btn = QtWidgets.QPushButton("停止")
        self.pause_btn.setToolTip("暂停后台缩略图生成；进行中的一张会跑完")
        self.stop_btn.setToolTip("停止后台缩略图生成；已生成的保留，下次刷新只补缺的")
        prow = QtWidgets.QHBoxLayout()
        prow.setContentsMargins(0, 0, 0, 0)
        prow.addWidget(self.progress_label)
        prow.addWidget(self.progress_bar, 1)
        prow.addWidget(self.pause_btn)
        prow.addWidget(self.stop_btn)
        self.progress_widget = QtWidgets.QWidget()
        self.progress_widget.setLayout(prow)
        self.progress_widget.setVisible(False)

        lay = QtWidgets.QVBoxLayout(self)
        if self._embedded:
            # 页面形态加页头与主页视觉融合；窗口模式不加（系统标题栏
            # 已有工具名，独立弹窗不新增品牌头）
            from houtools.ui.components import PageHeader
            lay.addWidget(PageHeader(
                "HDR Library", "HDR 环境贴图库", "home_hdr.svg"))
        lay.addLayout(top)
        lay.addWidget(self.splitter, 1)
        lay.addWidget(self.progress_widget)
        lay.addWidget(self.status_line)

        self.dir_btn.clicked.connect(self._choose_dir)
        # 手动「刷新」= 强制全量重扫（自动扫描走快照跳扫；clicked 自带
        # 的 checked 参数不传入 reload，force 必须显式）
        self.refresh_btn.clicked.connect(lambda: self.reload(force=True))
        self.pin_chk.toggled.connect(self._toggle_pin)
        self.pause_btn.clicked.connect(self._on_pause_resume)
        self.stop_btn.clicked.connect(self._on_stop)

        # 缩略图基准大小变化做 150ms 防抖，拖动滑条时不反复重排
        self._size_timer = QtCore.QTimer(self)
        self._size_timer.setSingleShot(True)
        self._size_timer.setInterval(self.FIT_DELAY_MS)
        self._size_timer.timeout.connect(self._fit_grid)
        self.size_slider.valueChanged.connect(self._on_size_changed)
        self._fit_grid()   # 初始尺寸应用（格宽恒定，不再依赖视口宽）

        # 缩略图就绪后批量应用图标，避免每张触发一次全网格重排
        self._icon_timer = QtCore.QTimer(self)
        self._icon_timer.setSingleShot(True)
        self._icon_timer.setInterval(400)
        self._icon_timer.timeout.connect(self._flush_pending_icons)

        # 选中灯光跟踪：注册 Houdini 原生选中变化推送
        # （hou.ui.addSelectionCallback），无常驻轮询；无 GUI 环境
        # （无头冒烟测试）没有 hou.ui，跳过注册、label 保持初始文案
        self._selection_cb_registered = False
        self._register_selection_callback()
        if self._selection_cb_registered:
            self._on_selection_changed()  # 回调只在变化时触发，先初始化一次

        self._need_reload = True    # 首次/每次从隐藏到显示时自动扫描
                                    # （见 showEvent/hideEvent，同 Recipe
                                    # Library 生命周期）
        self._update_dir_label()
        # 首次显示即自动扫描（showEvent 经 singleShot 排队，会覆盖本行
        # 占位文案）；无头/未显示环境保留提示
        self.status_line.setText("点击「刷新」扫描 HDR 库")

        if self._embedded:
            # 嵌入页面收不到 closeEvent（pane 关闭无否决通道）：销毁时
            # 兜底做 closeEvent 的无损收尾（automation 同款协议）
            self.destroyed.connect(self._on_destroyed_embedded)

    def _on_destroyed_embedded(self, *_args):
        """页面销毁（关 pane / 关主窗）兜底：存设置、停定时器、摘选中
        回调、请求中断后台线程（不等待——线程无 parent，跑完自灭）。"""
        try:
            _SETTINGS.set("thumb_size", int(self.size_slider.value()))
        except RuntimeError:
            return
        self._size_timer.stop()
        self._icon_timer.stop()
        self._unregister_selection_callback()
        thread = self._thread
        if thread is not None:
            try:
                if thread.isRunning():
                    thread.resume()  # 暂停中的线程必须先唤醒才能响应中断
                    thread.requestInterruption()
            except RuntimeError:
                pass

    # ---------------- 数据加载 ----------------

    def reload(self, force=False):
        """扫描库目录并重建界面。

        force=False（showEvent 自动扫描/建分类后）：单趟 scandir 拿到
        全量数据（免费 stat），先与本地快照等值比对目录 mtime——库没动
        就不重扫：会话内重开直接复用内存数据连重建都跳过（日常打开
        秒开的主路径），重启后首开从快照重建（零额外文件系统访问）。
        文件级状态（mtime+size）随扫描免费带回并参与比对，HDR 被原地
        同名覆盖更新（目录 mtime 对此不敏感）同样会被检出重生成。
        force=True（「刷新」按钮）：无条件全量重扫并回写快照——对一切
        可疑情形（快照损坏/NAS 时间戳异常等）的手动兜底。
        """
        if not self.lib_dir:
            # 未配置库目录：清空视图只给提示，绝不扫文件系统
            self._hdrs = []
            self._thumbs = {}
            self._rebuild_sidebar()
            self._apply_filter()
            self.status_line.setText("未设置库目录，请先点「更换目录」选择 HDR 库")
            return
        records, dir_mtimes, thumb_names, scan_complete = _scan_library(
            self.lib_dir)
        if not scan_complete:
            # 扫描不完整（共享盘 SMB 抖动/权限瞬变/盘符瞬断等）：本轮
            # 数据不可信——照常走下去会让 clean_stale_thumbs 把失败
            # 子树的缩略图当"无主"整批物理删除（根目录失败时清空整个
            # 缓存），快照也被覆写成残缺版。原则：**扫描不完整 ⇒ 不做
            # 破坏性清理、不覆写快照**；已有会话数据原样保留，首开无
            # 数据则如实提示。压回 _need_reload 让下次显示自动重试。
            self._need_reload = True
            if self._hdrs:
                self.status_line.setText(
                    "库扫描不完整（目录暂时无法访问？），已保留现有列表；"
                    "请稍后点「刷新」重试")
            else:
                self.status_line.setText(
                    "库扫描失败（目录暂时无法访问？），未获取到 HDR；"
                    "请检查库目录后点「刷新」重试")
            return
        snapshot = _load_scan_index(self.lib_dir)
        unchanged = (not force and snapshot is not None
                     and snapshot["dirs"] == dir_mtimes)
        # 文件状态恒取本轮扫描的新鲜值（scandir 免费 stat）：thumbReady
        # 记档用的是它——若取快照旧值，原地覆盖过的文件会"记录状态永
        # 远追不上新鲜状态"而被无限重生成
        file_states = {rel: [m, s] for rel, _c, m, s in records}
        if unchanged and self._scan_dirs is not None \
                and self._file_states == file_states:
            # 会话内重开（单例窗口隐藏过再显示）：目录与文件状态都未变，
            # 内存数据即最新（缩略图生成线程的更新一直在写内存并回写
            # 快照），跳过全部重建——窗口条目本来就还在，字面秒开
            self.status_line.setText(
                "{}：{}/{} 个 HDR，库未变化。选中场景灯光后双击缩略图链接贴图"
                .format(self._category_label(self._category_key),
                        self.list.count(), len(self._hdrs)))
            return
        if unchanged:
            # 重启后首开：内存是空的，从快照重建网格（后续零额外文件
            # 系统访问——目录表与本轮扫描比对已通过，缩略图按快照记录
            # 的状态等值判定，新鲜文件状态不一致的（原地覆盖过）照样
            # 失效进生成队列）
            thumb_by_rel, thumb_states, need_gen, _adopted = _resolve_thumbs(
                self.lib_dir, records, thumb_names, snapshot["thumbs"])
            notes = ["库未变化，已从本地快照恢复"]
        else:
            # 真重扫：先打断仍在跑的上一轮生成线程再清理缓存目录——
            # clean_stale_thumbs 会把 ~tmp_<线程id>_ 临时文件当"无主
            # 缩略图"删掉，旧线程随后的 os.replace 就会失败（单张异常
            # 有兜底，但这一张白生成了）
            self._stop_worker()
            stale = clean_stale_thumbs(
                self.lib_dir,
                {_thumb_name(rel) for rel, _c, _m, _s in records})
            thumb_by_rel, thumb_states, need_gen, _adopted = _resolve_thumbs(
                self.lib_dir, records, thumb_names,
                snapshot["thumbs"] if snapshot else {})
            _save_scan_index(self.lib_dir, dir_mtimes, file_states,
                             thumb_states)
            notes = []
            if stale:
                notes.append("已清理 {} 张无主缩略图".format(stale))
        if need_gen:
            notes.append("正在后台生成 {} 张缩略图".format(len(need_gen)))
        self._scan_dirs = dir_mtimes
        self._file_states = file_states
        self._thumb_states = thumb_states
        self._hdrs = [
            (os.path.join(self.lib_dir, rel.replace("/", os.sep)),
             category, thumb_by_rel[rel])
            for rel, category, _m, _s in records]
        self._thumbs = {p: t for p, _c, t in self._hdrs}
        need_gen_paths = [
            os.path.join(self.lib_dir, rel.replace("/", os.sep))
            for rel in need_gen]

        self._favs = get_favorites()
        self._rebuild_sidebar()
        # 状态文案与过滤视图一次写好：这里先写会被 _apply_filter 覆盖
        self._apply_filter(
            note="（{}）".format("；".join(notes)) if notes else "")
        if need_gen_paths:
            self._start_worker(need_gen_paths)

    # ---------------- 分类侧栏 ----------------

    def _rebuild_sidebar(self):
        """按最近一次扫描结果重建分类侧栏。

        空分类文件夹也列出（方便"按分类下载"先建目录）；
        保持当前选中分类，原分类不存在（换目录/被删）时回"全部"。
        分类集合从扫描目录表推导（目录表含全部非隐藏目录，含空分类），
        不再 listdir+isdir 逐项探测——网络盘上那是一级目录数级的往返。
        """
        counts = {}
        fav_count = 0
        for hdr_path, category, _thumb in self._hdrs:
            counts[category] = counts.get(category, 0) + 1
            if _norm_path(hdr_path) in self._favs:
                fav_count += 1
        categories = {rel.split("/", 1)[0]
                      for rel in (self._scan_dirs or {}) if rel}
        categories.update(counts)

        self.sidebar.blockSignals(True)
        self.sidebar.clear()
        entries = [(KEY_ALL, "全部", len(self._hdrs)),
                   (KEY_FAV, "收藏", fav_count)]
        entries.extend(
            (cat, cat or "未分类", counts.get(cat, 0))
            for cat in sorted(categories, key=str.lower))
        icon_kind = {KEY_ALL: "grid", KEY_FAV: "star"}
        for key, label, n in entries:
            item = QtWidgets.QListWidgetItem(label)
            item.setData(QtCore.Qt.UserRole, key)
            item.setData(ui_sidebar.SIDEBAR_COUNT_ROLE, n)
            item.setData(ui_sidebar.SIDEBAR_ICON_ROLE,
                         icon_kind.get(key, "folder"))
            if key not in (KEY_ALL, KEY_FAV):
                item.setToolTip(os.path.join(self.lib_dir, key))
            self.sidebar.addItem(item)
        row = -1
        for i in range(self.sidebar.count()):
            if self.sidebar.item(i).data(QtCore.Qt.UserRole) \
                    == self._category_key:
                row = i
                break
        if row < 0:
            # 原分类不存在（换目录/被删）：回"全部"。setCurrentRow 在
            # blockSignals 内不触发 _on_category_changed，_category_key
            # 必须在此同步，否则侧栏选中"全部"、网格却按旧分类过滤成空
            row = 0
            self._category_key = KEY_ALL
        self.sidebar.setCurrentRow(row)
        self.sidebar.blockSignals(False)

    def _on_category_changed(self, current, _previous=None):
        if current is None:
            return
        data = current.data(QtCore.Qt.UserRole)
        # 空串是"未分类"（根目录文件）的合法键，不能按 falsy 回退成"全部"
        self._category_key = KEY_ALL if data is None else data
        self._apply_filter()

    def _select_category(self, key):
        """切换分类（侧栏编程入口，测试也用它）。"""
        self._category_key = key
        self._apply_filter()
        self.sidebar.blockSignals(True)
        for i in range(self.sidebar.count()):
            if self.sidebar.item(i).data(QtCore.Qt.UserRole) == key:
                self.sidebar.setCurrentRow(i)
                break
        self.sidebar.blockSignals(False)

    @staticmethod
    def _category_label(key):
        if key == KEY_ALL:
            return "全部"
        if key == KEY_FAV:
            return "收藏"
        return key or "未分类"

    def eventFilter(self, obj, event):
        """视口尺寸变化时让空状态覆盖层跟随（布局/分割条拖动都会触发）。"""
        if obj is self.list.viewport()                 and event.type() == QtCore.QEvent.Type.Resize:
            self._empty_state.setGeometry(self.list.viewport().rect())
        return super().eventFilter(obj, event)

    def _update_empty_state(self):
        """网格无条目时显示空状态（有库但当前分类为空同样提示）。"""
        empty = self.list.count() == 0
        self._empty_state.setVisible(empty)
        if empty:
            self._empty_state.setGeometry(self.list.viewport().rect())

    def _apply_filter(self, note=""):
        """按当前分类重建网格条目（只添加匹配的）。

        不用 item.setHidden()：IconMode+gridSize 下隐藏条目不绘制但
        仍占据网格槽位，分类视图顶部会先铺满一片被隐藏条目的空槽
        （表现为"第一个位置空着"）。重建顺带把条目数压到可见范围，
        后台补图标时的重绘量也最小。
        """
        key = self._category_key
        favs = self._favs
        entries = []
        for path, category, _thumb in self._hdrs:
            if key == KEY_ALL:
                show = True
            elif key == KEY_FAV:
                show = _norm_path(path) in favs
            else:
                show = category == key
            if show:
                entries.append(path)
        self.list.setUpdatesEnabled(False)
        try:
            self.list.clear()
            self._item_by_path = {}
            for path in entries:
                item = QtWidgets.QListWidgetItem()
                name = os.path.basename(path)
                fav = _norm_path(path) in favs
                item.setData(QtCore.Qt.UserRole, path)
                item.setToolTip(path)
                # 收藏不加名字前缀，角标画在缩略图右上角（见 _item_icon）
                item.setText(name)
                item.setIcon(self._item_icon(path, fav))
                self.list.addItem(item)
                self._item_by_path[path] = item
        finally:
            self.list.setUpdatesEnabled(True)
        self._update_empty_state()
        self.status_line.setText("{}：{}/{} 个 HDR{}。选中场景灯光后双击缩略图链接贴图".format(
            self._category_label(key), len(entries), len(self._hdrs), note))

    # ---------------- 收藏 ----------------

    def _item_icon(self, path, fav):
        """条目图标：缩略图（无则占位图）；收藏项在右上角合成角标。"""
        thumb = self._thumbs.get(path)
        base = QtGui.QIcon(thumb) if thumb else self._placeholder
        if fav:
            # request_size 给大值拿底图自然尺寸（QIcon 不放大），
            # 角标大小随缩略图等比；QIcon 在绘制时按 iconSize 缩小
            return self._badge.composite(base, 1024)
        return base

    def _set_favorite(self, item, fav):
        """收藏/取消收藏一个条目，重建网格与侧栏（更新星标与计数）。"""
        path = item.data(QtCore.Qt.UserRole)
        set_favorite(path, fav)
        self._favs = get_favorites()
        self._rebuild_sidebar()
        self._apply_filter()
        status("{}：{}".format(
            os.path.basename(path), "已收藏" if fav else "已取消收藏"),
               severity="success")

    # ---------------- 缩略图尺寸滑条（网格固定，不随面板宽伸缩） ----------------

    def showEvent(self, event):
        super().showEvent(event)
        # 关窗时注销了选中推送（隐藏期零开销）；重开是同一实例、__init__
        # 不再执行，在此重注册，并刷一次显示（隐藏期间选择可能已变）
        self._register_selection_callback()
        self._on_selection_changed()
        # 每次从隐藏到显示都自动扫描（库文件可能已被外部增删；单例窗口
        # 关闭只是隐藏，重开面板时 showEvent 会再次触发）。hideEvent 置
        # 标志，避免最小化/置顶切换等无谓刷新——同 Recipe Library 生命周期
        if self._need_reload:
            self._need_reload = False
            self.status_line.setText("正在扫描 HDR 库…")
            # singleShot 让窗口先画出来再进主线程扫描（大库/共享盘的全量
            # os.walk 可达数秒，卡在 showEvent 里窗口迟迟不出现）；排队
            # 期间窗口可能已被 Reload 销毁，由 _auto_reload 兜底
            QtCore.QTimer.singleShot(0, self._auto_reload)

    def _auto_reload(self):
        """showEvent 排队的自动扫描；窗口可能已被 Reload 销毁（RuntimeError
        在访问 C++ 成员时抛出，属预期，静默跳过）。"""
        try:
            self.reload()
        except RuntimeError as exc:
            log.debug("auto reload skipped (window deleted): %s", exc)

    def hideEvent(self, event):
        # 关闭/隐藏后重开时由 showEvent 自动重扫（库可能已被外部增删）
        self._need_reload = True
        super().hideEvent(event)

    def _fit_grid(self):
        """缩略图尺寸只由滑条决定（固定，不随面板宽伸缩）。

        格宽 = 图标宽 + GRID_PADDING_X、行高 = 图标高 + GRID_PADDING_Y，
        恒定不随面板宽变化——面板宽窄只改变每列数量（Qt 原生换行），
        缩略图间距恒定。（原实现按面板宽拉伸图标铺满面板，用户否决：
        缩略图是刚体，与 Recipe Library 卡片同一套逻辑。）
        """
        icon_w = max(64, min(self.size_slider.value(), ICON_MAX_WIDTH))
        icon_h = icon_w // 2
        icon_size = QtCore.QSize(icon_w, icon_h)
        grid_size = QtCore.QSize(icon_w + GRID_PADDING_X,
                                 icon_h + GRID_PADDING_Y)
        if (self.list.iconSize() == icon_size
                and self.list.gridSize() == grid_size):
            return
        self.list.setIconSize(icon_size)
        self.list.setGridSize(grid_size)

    def _on_size_changed(self, val):
        self.size_label.setText("{}px".format(val))
        self._size_timer.start()

    # ---------------- 目标灯光跟踪 ----------------

    def _register_selection_callback(self):
        """注册 Houdini 全局选中变化推送（幂等，可反复调用）。

        无 GUI 环境（无头冒烟测试）没有 hou.ui，注册失败属预期，
        此时左上角 label 不跟踪选择。
        """
        if self._selection_cb_registered:
            return
        try:
            import hou
            hou.ui.addSelectionCallback(self._on_selection_changed)
            self._selection_cb_registered = True
        except Exception as exc:
            log.debug("selection push unavailable: %s", exc)

    def _unregister_selection_callback(self):
        """注销选中推送回调。HOM 注册表持有回调强引用，不注销会阻止
        窗口回收，且 Reload 后回调会打进已销毁的控件。"""
        if not self._selection_cb_registered:
            return
        try:
            import hou
            hou.ui.removeSelectionCallback(self._on_selection_changed)
        except Exception as exc:
            # 未注册（无头环境）或已注销（OperationFailed）：预期内跳过
            log.debug("selection push removal skipped: %s", exc)
        self._selection_cb_registered = False

    def _on_selection_changed(self, selection=None):
        """全局选中变化推送回调（也可手动调用做初始刷新）。

        selection 是 Houdini 推来的新选中项全集（含 network box 等非节点
        项，is_light_node 内部会兜底排除），过滤出灯光后按 0/1/N 更新。
        """
        try:
            if selection is None:
                targets = get_target_nodes()
            else:
                targets = [item for item in selection if is_light_node(item)]
        except Exception as exc:  # 窗口在无场景/非 GUI 环境下静默
            log.debug("selection update failed: %s", exc)
            return
        key = tuple(node.path() for node in targets) or None
        if key == self._last_targets:
            return  # 显示无变化就不动 label
        self._last_targets = key
        if not targets:
            self.target_label.setText("灯光: (未选中灯光节点)")
            self.target_label.setStyleSheet(
                "padding: 4px 8px; color: {};".format(
                    theme.color("WARNING_TEXT")))
        elif len(targets) == 1:
            self.target_label.setText("灯光: {}".format(targets[0].path()))
            self.target_label.setStyleSheet(
                "padding: 4px 8px; color: {};".format(
                    theme.color("SUCCESS_TEXT")))
        else:
            self.target_label.setText("灯光: {} 个灯光".format(len(targets)))
            self.target_label.setStyleSheet(
                "padding: 4px 8px; color: {};".format(
                    theme.color("SUCCESS_TEXT")))

    # ---------------- 交互 ----------------

    def _on_empty_clicked(self):
        """点空白处取消选中：连 current 一起清空（Qt 默认点空白保留
        选中态），避免选中高亮一直挂在缩略图上。"""
        self.list.setCurrentRow(-1)

    # 同一贴图重复赋值去重窗口（秒）：双击序列偶尔会漏进第二发（平台级
    # DblClick、事件循环重入、连点节奏尾巴等），表现为重复 Toast + 赋值
    # 执行两遍；窗口与 Recipe Library 的 _apply_gated 同款契约：失败不占
    # 闸，修正后可立即重试
    ASSIGN_DEDUP_WINDOW = 1.2

    def _on_double_click(self, item):
        """双击赋贴图；入口层同贴图去重见 ASSIGN_DEDUP_WINDOW。"""
        hdr_path = item.data(QtCore.Qt.UserRole)
        now = time.monotonic()
        last = getattr(self, "_last_assign", None)
        if last is not None and last[0] == hdr_path \
                and now - last[1] < self.ASSIGN_DEDUP_WINDOW:
            status("（同一贴图的重复赋值已忽略，稍候再试）", severity="info")
            return
        if self._do_assign(hdr_path):
            self._last_assign = (hdr_path, now)

    def _do_assign(self, hdr_path):
        """执行赋值；返回 True = 已真正应用（占用去重闸），False = 未应用
        （回滚时间戳：失败/未选中不占闸，修正后可立即重试）。"""
        if not os.path.exists(hdr_path):
            # 网格数据可能过期（文件被外部删除/盘断开）：坏路径写进
            # env_map 会渲染出黑天还报"成功"
            status("贴图文件不存在（可能已被移动或删除），请刷新库",
                   severity="error")
            return False
        try:
            targets = get_target_nodes()
        except Exception as exc:  # 无场景/非 GUI 环境兜底
            log.debug("target lookup failed: %s", exc)
            targets = []
        if not targets:
            status("请先在场景中选中灯光节点（可多选），再双击缩略图",
                   severity="warning")
            return False
        if len(targets) == 1:
            try:
                node_path, parm = assign_hdr(hdr_path, targets[0])
                status("已把贴图赋给 {} 的 {} 参数".format(node_path, parm),
                       severity="success")
            except Exception as exc:
                log.warning("assign failed: %s", exc, exc_info=True)
                status("赋值失败: {}: {}".format(type(exc).__name__, exc),
                       severity="error")
                return False
            return True
        ok, failed = assign_hdr_to_nodes(hdr_path, targets)
        msg = "已把贴图赋给 {}/{} 个灯光".format(len(ok), len(targets))
        if failed:
            msg += "；失败 {} 个（{}）".format(len(failed), failed[0][1])
        if ok:
            status(msg, severity="success")
            return True
        status(msg, severity="error")
        return False

    def _on_context_menu(self, pos):
        item = self.list.itemAt(pos)
        if item is None:
            return
        path = item.data(QtCore.Qt.UserRole)
        fav = _norm_path(path) in self._favs
        menu = QtWidgets.QMenu(self)
        act_fav = menu.addAction("取消收藏" if fav else "收藏")
        menu.addSeparator()
        act_copy = menu.addAction("复制路径")
        act_open = menu.addAction("打开所在文件夹")
        # QListWidget 是 QAbstractScrollArea：右键事件投递给 viewport，
        # pos 是 viewport 坐标，须经 viewport 转全局（用控件自身会偏移
        # 一个 frame，同 recipelib 网格的约定）
        act = menu.exec_(self.list.viewport().mapToGlobal(pos))
        menu.deleteLater()   # exec_ 后释放：右键反复弹菜单会在窗口上积累
        if act is act_fav:
            self._set_favorite(item, not fav)
        elif act is act_copy:
            QtWidgets.QApplication.clipboard().setText(path)
        elif act is act_open:
            try:
                # /select, 与路径必须并成单 token：拆开时 list2cmdline 产出
                # explorer "/select," "C:\...\x.hdr"，部分 Windows 版本
                # 解析不了（打开文档或父目录而不选中文件）
                subprocess.Popen(["explorer",
                                  "/select," + os.path.normpath(path)])
            except OSError as exc:
                log.warning("explorer 启动失败: %s", exc)
                status("无法启动文件资源管理器: {}".format(exc),
                       severity="error")

    def _on_sidebar_menu(self, pos):
        item = self.sidebar.itemAt(pos)
        menu = QtWidgets.QMenu(self)
        act_new = menu.addAction("新建分类...")
        act_open = None
        if item is not None:
            key = item.data(QtCore.Qt.UserRole)
            if key not in (KEY_ALL, KEY_FAV):
                act_open = menu.addAction("打开分类文件夹")
        act = menu.exec_(self.sidebar.mapToGlobal(pos))
        menu.deleteLater()
        if act is act_new:
            self._create_category()
        elif act is act_open and item is not None:
            try:
                subprocess.Popen(["explorer",
                                  os.path.join(self.lib_dir,
                                               item.data(QtCore.Qt.UserRole))])
            except OSError as exc:
                log.warning("explorer 启动失败: %s", exc)
                status("无法启动文件资源管理器: {}".format(exc),
                       severity="error")

    # Windows 保留名（大小写不敏感）：作分类文件夹名会创建失败或不可用
    _WINDOWS_RESERVED = frozenset(
        {"CON", "PRN", "AUX", "NUL"}
        | {f"COM{i}" for i in range(1, 10)}
        | {f"LPT{i}" for i in range(1, 10)})

    def _create_category(self):
        if not self.lib_dir:
            # 未配置库目录时 os.path.join("", name) 退化成裸名字，目录会
            # 建到进程 CWD 且侧栏永远不显示（reload 对空目录直接 return）
            dialogs.warn(self, "新建分类",
                         "请先点「更换目录」选择 HDR 库目录，再新建分类。")
            return
        name, ok = dialogs.prompt_text(self, "新建分类", "分类文件夹名：")
        name = (name or "").strip()
        if not ok or not name:
            return
        # 校验面与 automation._sanitize_config_name 一致：分隔符之外还须
        # 拒 NUL、纯点号（".." 不含非法字符，makedirs 会静默"成功"并在
        # 侧栏留下一个指向库目录上级的分类）、Windows 保留名（含保留名+
        # 扩展名形态）与结尾点/空格——Win32 CreateDirectory 会剥掉结尾
        # 点/空格，实际建出 "abc" 而 _category_key 记 "abc."，重建侧栏后
        # 匹配不到（_WINDOWS_RESERVED 检查同样过首个点号前的 stem）
        if any(c in name for c in '\\/:*?"<>|') or "\x00" in name \
                or name.replace(".", "") == "" \
                or name != name.rstrip(". ") \
                or name.upper() in self._WINDOWS_RESERVED \
                or name.split(".", 1)[0].upper() in self._WINDOWS_RESERVED:
            dialogs.warn(self, "新建分类",
                         "名称不能包含 \\/ : * ? \" < > | 等字符，"
                         "也不能是纯点号、Windows 保留名（CON/NUL 等）"
                         "或以点/空格结尾")
            return
        try:
            os.makedirs(os.path.join(self.lib_dir, name), exist_ok=True)
        except OSError as exc:
            log.warning("create category failed: %s", exc)
            status("新建分类失败: {}".format(exc), severity="error")
            return
        self._category_key = name  # 重建后停在新分类上
        self.reload()
        status("已创建分类文件夹 {}，把下载的 HDR 放进去后点刷新".format(name),
               severity="success")

    def _choose_dir(self):
        start = self.lib_dir or _suggested_lib_dir()
        # 原生目录选择器（同 Recipe 库 _add_dir 的静态便利函数调用）：
        # Explorer 风格（面包屑地址栏/侧栏/底部文件夹框），观感与系统
        # 一致。代价比非原生大——静态便利函数拿不到内部按钮，按钮文字
        # 跟系统语言走（中文系统即中文；见 ui.dialogs 模块说明）——
        # 用户拍板要原生观感
        d = QtWidgets.QFileDialog.getExistingDirectory(
            self, "选择 HDR 库文件夹", start)
        if not d:
            return
        self.lib_dir = os.path.abspath(d)
        _SETTINGS.set("lib_dir", self.lib_dir)  # 记住该机器上的选择
        self._update_dir_label()
        self.reload()

    def _toggle_pin(self, on):
        _SETTINGS.set("pin_on_top", bool(on))
        self.setWindowFlag(QtCore.Qt.WindowStaysOnTopHint, on)
        # 置顶切换引发的隐藏/重显不触发重扫（hideEvent 置 _need_reload、
        # showEvent 同步检查后排队 reload）。show 前清标志——showEvent 的
        # 检查在 show() 内同步执行，晚了拦不住。同 Recipe Library 写法
        self._need_reload = False
        self.show()  # setWindowFlag 会使窗口隐藏，需要重新 show

    def _make_placeholder(self):
        pm = QtGui.QPixmap(THUMB_WIDTH, THUMB_WIDTH // 2)
        pm.fill(QtGui.QColor(theme.color("INK_800")))  # 比背景亮一档，读作"待生成"
        return QtGui.QIcon(pm)

    def _stop_worker(self):
        """打断当前生成线程（有界等待收尾）；刷新/重开生成前调用。"""
        thread = self._thread
        if thread is None:
            return
        try:
            if thread.isRunning():
                thread.resume()  # 若在暂停中，先唤醒使其能响应中断
                thread.requestInterruption()
                thread.wait(1000)
        except RuntimeError as exc:
            # 已被 deleteLater，C++ 对象不在了
            log.debug("stop worker failed (deleted C++ obj): %s", exc)

    def _start_worker(self, hdr_paths):
        self._stop_worker()
        # hoiiotool 路径与环境在主线程（此刻）解析好传入；找不到时线程
        # 照常启动，每张在 make_thumbnail 里记告警跳过（进度仍会走完）
        self._thread = ThumbnailThread(
            self.lib_dir, hdr_paths, _oiiotool_path(), _ocio_env())
        self._thread.thumbReady.connect(self._on_thumb_ready)
        self._thread.finishedCount.connect(self._on_thumbs_done)
        self._thread.progress.connect(self._on_thumb_progress)
        self._thread.finished.connect(self._on_worker_finished)
        self._thread.finished.connect(self._thread.deleteLater)
        # 模块级留引用 + 收尾摘除：窗口销毁后线程靠它活到自然结束
        _LIVE_THREADS.add(self._thread)
        self._thread.finished.connect(
            lambda t=self._thread: _LIVE_THREADS.discard(t))
        self.progress_bar.setRange(0, max(1, len(hdr_paths)))
        self.progress_bar.setValue(0)
        self.progress_label.setText("生成缩略图 0/{}（{} 线程）".format(
            len(hdr_paths), self._thread.workers))
        self.pause_btn.setText("暂停")
        self.progress_widget.setVisible(True)
        self._thread.start()

    def _on_worker_finished(self):
        if self._thread is not self.sender():
            return  # 被打断的旧线程收尾：新线程还在跑，UI 不动
        self._thread = None
        self.progress_widget.setVisible(False)
        self.pause_btn.setText("暂停")

    def _on_thumb_progress(self, done, total):
        if self._thread is not self.sender():
            return  # 旧线程的余量进度不写新进度条
        self.progress_bar.setValue(done)
        self.progress_label.setText("生成缩略图 {}/{}".format(done, total))

    def _on_pause_resume(self):
        thread = self._thread
        if thread is None:
            return
        try:
            if thread.is_paused():
                thread.resume()
                self.pause_btn.setText("暂停")
            else:
                thread.pause()
                self.pause_btn.setText("继续")
        except RuntimeError as exc:
            log.debug("pause/resume failed (deleted C++ obj): %s", exc)

    def _on_stop(self):
        thread = self._thread
        if thread is None:
            return
        try:
            thread.resume()  # 暂停中的线程必须先唤醒才能响应中断
            thread.requestInterruption()
        except RuntimeError as exc:
            log.debug("stop failed (deleted C++ obj): %s", exc)

    def _on_thumb_ready(self, hdr_path, thumb_path):
        # 批量应用：每张 setIcon 都会触发 QListWidget 一次全网格延迟
        # 重排（条目上千时表现为持续闪烁），攒 400ms 合成一次重绘
        self._thumbs[hdr_path] = thumb_path
        self._pending_icons[hdr_path] = thumb_path
        # 记档缩略图对应的 HDR 状态（取自本轮扫描——生成队列就是按它
        # 排的）：此后有效性走状态等值，不再比跨机器/跨时钟的 mtime
        # 大小（NAS 时钟偏差的库上比大小会把刚生成的图永久判过期）。
        # 路径不在本轮记录 = 旧线程余量，只刷图标不记档
        rel = _rel_of(self.lib_dir, hdr_path)
        state = self._file_states.get(rel) \
            if rel is not None and self._file_states else None
        if state is not None:
            self._thumb_states[rel] = [state[0], state[1]]
        self._icon_timer.start()

    def _flush_pending_icons(self):
        pending = self._pending_icons
        if not pending:
            return
        self._pending_icons = {}
        self.list.setUpdatesEnabled(False)
        try:
            for path, thumb in pending.items():
                item = self._item_by_path.get(path)
                if item is not None:  # 被过滤掉的条目不在当前网格，跳过
                    item.setIcon(self._item_icon(
                        path, _norm_path(path) in self._favs))
        finally:
            self.list.setUpdatesEnabled(True)

    def _on_thumbs_done(self, ok_count):
        if self._thread is not self.sender():
            return  # 旧线程的完成数不覆盖新状态
        # 本批缩略图状态回写快照：下次打开（含 Houdini 重启后首开）按
        # 状态等值直接判定有效，不再重生成这批。快照在本机配置目录，
        # 写失败只影响下次判定起点（JsonStore 内部已告警留底）
        if self._scan_dirs is not None:
            _save_scan_index(self.lib_dir, self._scan_dirs,
                             self._file_states, self._thumb_states)
        self.status_line.setText("共 {} 个 HDR，缩略图就绪（本次新生成 {} 张）。"
                            "选中灯光后双击缩略图链接贴图".format(
                                len(self._hdrs), ok_count))

    def _update_dir_label(self):
        """顶部路径显示：未配置库目录时显示为空（不展示未设置过的路径）。"""
        if not self.lib_dir:
            self.dir_label.setText("")
            self.dir_label.setToolTip("")
            return
        fm = self.dir_label.fontMetrics()
        text = fm.elidedText(self.lib_dir, QtCore.Qt.ElideMiddle, 240)
        self.dir_label.setText("当前目录: {}".format(text))
        self.dir_label.setToolTip(self.lib_dir)

    def closeEvent(self, event):
        _SETTINGS.set("thumb_size", int(self.size_slider.value()))
        self._size_timer.stop()
        self._icon_timer.stop()
        self._unregister_selection_callback()
        thread = self._thread
        if thread is not None:
            try:
                if thread.isRunning():
                    thread.resume()  # 暂停中的线程必须先唤醒才能响应中断
                    thread.requestInterruption()
                    thread.wait(2000)
            except RuntimeError as exc:
                log.debug("close-time stop failed (deleted C++ obj): %s",
                          exc)
            # 2 秒内没停完就随它去：线程无 parent，窗口销毁不影响它，
            # 信号连到已销毁的窗口会被 Qt 自动断开，跑完自删。
        super().closeEvent(event)


# --------------------------------------------------------------------------
# 入口（tools.hdr_library.run 调用）
# --------------------------------------------------------------------------

def create_page_widget(parent=None):
    """创建嵌入形态页面（HouTools Home 控制台路由入口）。

    与独立窗口共用同一个类：embedded=True 剥离窗口壳（无窗口标志/
    任务栏/置顶 pin），生命周期兜底走 destroyed 信号。页面实例与
    窗口实例互不登记、状态不互通（双入口并存，2026-11 用户拍板）。
    """
    return _HdrLibraryWindow(get_lib_dir(), parent, embedded=True)


def show_hdr_library():
    """打开（或置前）HDR 库窗口（window_manager 单例登记）。"""
    from houtools.ui import window_manager

    parent = None
    try:
        import hou
        parent = hou.qt.mainWindow()
    except (ImportError, AttributeError) as exc:
        log.debug("hou parent unavailable (headless): %s", exc)

    lib_dir = get_lib_dir()
    pin = bool(_SETTINGS.get("pin_on_top"))

    def factory():
        flags = QtCore.Qt.Window
        if pin:
            flags |= QtCore.Qt.WindowStaysOnTopHint
        return _HdrLibraryWindow(lib_dir, parent, flags)

    return window_manager.open_window(TOOL_ID, factory)
