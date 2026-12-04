"""Video to Sequence - 视频转序列图工具

将 mov/mp4/avi 等视频格式转换为 JPG 序列图。
使用 ffmpeg 进行视频解码和 JPEG 编码。

静帧序列（EXR/PNG/TIF）同样支持：浏览按钮走 Houdini 文件选择器
（collapse_sequences 把同一序列折叠成一个 $F 模式选项，2026-11 用户
拍板，不做"拖任意一帧识别整条序列"），拖入/手输单个具体帧只转换
该帧。EXR 是线性编码，转换时经解码器 -apply_trc 转 sRGB——实测
SideFX hffmpeg 7.1 默认直通（0.502 线性灰转出 YAVG≈128 全片偏暗），
apply_trc iec61966_2_1 后 ≈188 与 hoiiotool --colorconvert 一致。

图标按钮改版（2026-11 用户指定）：视频源/输出目录两个「浏览」按钮
改 Automation flipbook 同款文件夹图标按钮（行为不变）；相机行「选择」
改官方 BUTTONS/chooser_node.svg 图标（即参数面板 "Open floating operator
chooser"），点击打开 Houdini 原生浮动操作员选择器（hou.ui.selectNode，
node_type_filter=ObjCamera 原生过滤只列 OBJ cam）选相机，前面带跳转
按钮（ui/networknav.jump_to_node）在网络编辑器中定位所选相机。

文件夹拖入（2026-11 新增）：拖入文件夹自动扫描第一层中的静帧序列
（scan_folder_sequences 归组 stem.<数字>.ext），唯一序列直接装载，
多条弹出列表选择；单帧编号文件不算序列。

负帧号（2026-12 新增）：Houdini 帧范围允许负帧，起始帧可直接填负数；
首帧为负的静帧序列同样可读。Houdini 自带 hffmpeg 的 image2 两侧都
卡死在 0（实测），所以输出侧由 ffmpeg 从 0 临时编号写盘、收尾改名
成真实帧号，输入侧改走 concat 显式帧列表；文件名与 Houdini $F4 的
负帧命名同一规则（负号计入位宽，-5 → "-005"），见模块「负帧号」节。

越界水印帧（2026-12 新增，默认开）：相机背景 clamp 表达式让播放条
出界时背景停在首/末帧，但用户无法从画面判断是否已出界。勾选后转换
完成时在真帧范围前后各外扩一帧——内容为相邻真帧 + 「序列外」上下
横幅水印（风格 B，2026-12 用户选定），clamp 范围随之扩到
[首-1, 末+1]，播放条越界即停在带水印的标记帧上，一眼可见。
"""

import os
import re
import json
import subprocess
import tempfile
import time
from dataclasses import dataclass
from typing import Optional

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QSpinBox, QAbstractSpinBox, QSlider, QGroupBox, QFormLayout,
    QFileDialog, QProgressBar, QMenu, QToolTip, QWidget,
    QListWidget, QListWidgetItem, QDialogButtonBox, QCheckBox,
)
from PySide6.QtCore import Qt, QThread, Signal, QTimer, QSize, QRectF
from PySide6.QtGui import (
    QImage, QPainter, QColor, QFont, QFontDatabase, QFontMetrics,
    QPen, QBrush, QPainterPath,
)

from houtools.videoseq.ffmpeg import concat_text as _concat_text
from houtools.videoseq.ffmpeg import find_ffprobe as _get_ffprobe_path
from houtools.videoseq.ffmpeg import get_startup_kwargs as _get_startup_kwargs

from houtools.core.log import get_logger
from houtools.ui import dialogs, theme
from houtools.ui import fonts as tool_fonts
from houtools.ui import icons as tool_icons
from houtools.ui.components import apply_window_surface
from houtools.ui.networknav import jump_to_node
logger = get_logger("videoseq.window")

# 支持的视频格式
VIDEO_EXTENSIONS = [
    ".mov", ".mp4", ".avi", ".mkv", ".wmv", ".flv",
    ".webm", ".m4v", ".mpg", ".mpeg", ".3gp", ".ts",
]

# 支持的静帧序列格式（浏览/拖放/路径框三处共用）。.png/.tif 本身是
# 显示色域编码，不走 EXR 的 apply_trc（那是 exr 解码器专属选项，
# 重复套伽马会洗白）——色彩分支只认 .exr
SEQUENCE_EXTENSIONS = [".exr", ".png", ".tif", ".tiff"]

_SEQ_EXT_ALT = "|".join(
    re.escape(e.lstrip(".")) for e in SEQUENCE_EXTENSIONS)
# 具体帧文件名 stem.数字.ext（贪心 stem：shot_010.1001.exr → stem=shot_010）。
# 帧号可为负——Houdini 帧范围允许负帧（2026-12），负号计入位宽：
# stem.-005.exr → 帧号 -5、位数 4（与 $F4 / printf %04d 同一规则）
_FRAME_NUM_RE = re.compile(
    r"^(?P<stem>.+)\.(?P<num>-?\d+)\.(?P<ext>%s)$" % _SEQ_EXT_ALT,
    re.IGNORECASE)
# Houdini 文件选择器 collapse_sequences 折叠返回的模式：name.$F4.exr /
# name.$F.exr（$F 尾数字=帧号位数，裸 $F 无位数声明）
_SEQ_PATTERN_RE = re.compile(
    r"^(?P<stem>.+)\.\$F(?P<pad>\d)?\.(?P<ext>%s)$" % _SEQ_EXT_ALT,
    re.IGNORECASE)


@dataclass
class SequenceSpec:
    """静帧序列解析结果（$F 模式或具体单帧），供探测与转换命令复用"""
    directory: str
    stem: str
    ext: str              # 带点，保留磁盘实际大小写（Linux 下区分）
    padding: int          # %0Nd 帧号位数
    first_frame: int
    frame_numbers: tuple  # 升序帧号（缺口预检用）
    pattern: str          # ffmpeg image2 输入用绝对模式（%0Nd）


def _frame_name_re(stem, ext):
    """stem.<帧号>.ext 的文件名正则（帧号可负，扩展名不分大小写）。"""
    return re.compile(
        r"^%s\.(-?\d+)\.%s$" % (re.escape(stem), re.escape(ext)),
        re.IGNORECASE)


def parse_still_frame(path: str) -> Optional[SequenceSpec]:
    """具体静帧文件 → 单帧序列（不向兄弟帧扩张，2026-11 用户拍板）。

    文件不存在、扩展名不在白名单或无数字后缀返回 None
    （无编号静帧走"具体文件直转"路径，不依赖 %0Nd 模式）。
    """
    directory, basename = os.path.split(path)
    m = _FRAME_NUM_RE.match(basename)
    if not m or not os.path.isfile(path):
        return None
    num_str = m.group("num")
    pad = len(num_str)   # 含负号：-005 → 4，与 %04d / Houdini $F4 同规则
    return SequenceSpec(
        directory=directory,
        stem=m.group("stem"),
        ext=m.group("ext"),
        padding=pad,
        first_frame=int(num_str),
        frame_numbers=(int(num_str),),
        pattern=os.path.join(
            directory, f"{m.group('stem')}.%0{pad}d.{m.group('ext')}"),
    )


def parse_sequence_pattern(path: str) -> Optional[SequenceSpec]:
    """$F 模式路径（Houdini 选择器折叠返回）→ 扫磁盘枚举整条序列。

    帧号=磁盘上 stem.<数字>.ext 的数字集合（可含负帧号）；位数优先取
    $F 声明，未声明且磁盘宽度唯一时取该宽度（同一帧号两种宽度混盘按
    先见者定——病态布局，ffmpeg 侧同样只能按单一宽度生成文件名）。
    枚举不到任何帧返回 None。注意 ffmpeg image2 不做 glob：按
    start_number 逐帧 zfill 生成文件名，缺帧即静默断流（缺口预检在
    _on_convert）；首帧为负的序列 image2 读不到，走 concat 帧列表。
    """
    directory, basename = os.path.split(path)
    m = _SEQ_PATTERN_RE.match(basename)
    if not m:
        return None
    stem, ext, declared_pad = m.group("stem"), m.group("ext"), m.group("pad")
    num_re = _frame_name_re(stem, ext)
    try:
        names = os.listdir(directory)
    except OSError as e:
        logger.warning("扫描序列目录失败 %s: %s", directory, e)
        return None

    widths = {}   # 帧号 -> 数字字符串宽度（先见者优先）
    for name in names:
        nm = num_re.match(name)
        if nm:
            widths.setdefault(int(nm.group(1)), len(nm.group(1)))
    if not widths:
        return None

    if declared_pad:
        pad = int(declared_pad)
    else:
        distinct = set(widths.values())
        pad = distinct.pop() if len(distinct) == 1 else 4

    nums = sorted(widths)
    return SequenceSpec(
        directory=directory,
        stem=stem,
        ext=ext,
        padding=pad,
        first_frame=nums[0],
        frame_numbers=tuple(nums),
        pattern=os.path.join(directory, f"{stem}.%0{pad}d.{ext}"),
    )


def scan_folder_sequences(directory: str) -> list:
    """扫描文件夹第一层中的静帧序列，返回 $F 模式路径列表（stem 名升序）。

    文件夹拖入入口（2026-11 新增）：文件名 stem.<数字>.ext（扩展名不
    区分大小写，帧号可负）按 (stem, ext) 归组，≥2 帧的组才算序列——
    单帧编号文件不是序列，拖文件夹的目标是整条序列，单帧条目只会是
    噪音。帧号位数取组内**最小**宽度：命名规则是 %0Nd（负号计入位宽），
    位数不足的帧自然加宽，所以最窄的名字才代表真实位数——负帧序列跨
    ±10^(N-1)（$F4 下 -1000 是 5 字符、其余 4 字符）取最宽会推出 $F5
    而对不上磁盘。子目录与无编号静帧跳过。

    归组键用小写扩展名（.EXR/.exr 混盘合并），发出模式保留首次见到的
    原始大小写——SequenceSpec.ext 与 ffmpeg 输入模式都按磁盘字面大小写
    生成（Linux 下区分，见 parse_still_frame 的 ext 注释）。

    返回的 stem.$F<pad>.ext 模式路径可直接喂 _load_media：经
    parse_sequence_pattern 以声明位数为准重扫磁盘（两跳之间磁盘变动
    由"枚举不到帧"红字兜住）。目录不可读返回 []。
    """
    groups = {}    # (stem, ext 小写) -> [(帧号, 宽度), ...]
    raw_ext = {}   # 同键 -> 首次见到的原始大小写扩展名
    try:
        with os.scandir(directory) as it:
            entries = list(it)
    except OSError as e:
        logger.warning("扫描拖入文件夹失败 %s: %s", directory, e)
        return []
    for entry in entries:
        if not entry.is_file():
            continue
        m = _FRAME_NUM_RE.match(entry.name)
        if not m:
            continue
        key = (m.group("stem"), m.group("ext").lower())
        groups.setdefault(key, []).append(
            (int(m.group("num")), len(m.group("num"))))
        raw_ext.setdefault(key, m.group("ext"))
    ordered = sorted(groups.items())
    patterns = []
    for (stem, ext_lower), frames in ordered:
        if len(frames) < 2:
            continue
        pad = min(width for _num, width in frames)
        patterns.append(os.path.join(
            directory, f"{stem}.$F{pad}.{raw_ext[(stem, ext_lower)]}"))
    return patterns


# ── 负帧号（2026-12 新增）────────────────────────────────────────────
# Houdini 帧范围允许负帧（$RFSTART 可为负），但 Houdini 自带的 hffmpeg
# 7.1 在 image2 两侧都卡死在 0（本机实测）：
# - muxer：-start_number 负值直接报 "out of range [0 - 2.14748e+09]"；
# - demuxer：-start_number -2 读 -002…0004 的序列只解出从 0000 起的帧。
# 所以负起始帧输出 = ffmpeg 从 0 临时编号写盘 + 收尾改名；负编号输入
# 序列 = concat 显式帧列表。命名规则两端统一为 Houdini $F4 / printf
# %0Nd：负号计入位宽（-5 → "-005"，-1234 不截断，hython 实证），相机
# 背景的 padzero(4, clamp($F4, 首, 末)) 表达式在负帧上逐帧求值正确。

# concat 帧列表的名义帧率：duration 行与 -r 必须成对给（MPlay 导出同款）
_CONCAT_FPS = 25.0


def sequence_files_until_gap(pattern, frame_numbers):
    """首帧起到第一个缺口为止的逐帧文件路径（负编号序列的 concat 清单）。

    到第一个缺口为止——与 image2 模式"缺帧即静默断流"同一语义：缺口
    预检弹窗的"会在第一个缺帧处停止"与完成后的缺帧判定对两条路径都
    成立。pattern 是 ffmpeg 的 %0Nd 绝对模式，负帧号按同一规则格式化。
    """
    wanted = set(frame_numbers)
    files = []
    number = frame_numbers[0]
    while number in wanted:
        files.append(pattern % number)
        number += 1
    return files


def renumber_negative_start(output_dir, prefix, padding, start_frame):
    """负起始帧收尾改名：ffmpeg 以 0 起临时编号写出的帧 → 真实帧号。

    临时编号 i 的帧 = 真实帧号 start_frame + i（start_frame < 0）。按
    临时编号升序改名天然无撞名：目标帧号 = i + start_frame 恒小于 i，
    同名临时文件早已改走。目标已存在（理论上不该发生——同前缀旧序列
    开工前已让位）或任一改名失败时，逆序回滚已改的名并抛 OSError，
    不留"半截临时编号 + 半截真实编号"。只改磁盘上实际存在的临时帧
    ——取消/失败时已写出的帧同样带上真实帧号。返回改名数。
    """
    temp_re = re.compile(re.escape(prefix) + r"\.(\d+)\.jpg$")
    plan = []
    for name in os.listdir(output_dir):
        matched = temp_re.fullmatch(name)
        if matched:
            plan.append((int(matched.group(1)), name))
    plan.sort()
    renamed = []
    try:
        for index, name in plan:
            src = os.path.join(output_dir, name)
            dst = os.path.join(
                output_dir,
                "{}.{}.jpg".format(
                    prefix, str(start_frame + index).zfill(padding)))
            if os.path.exists(dst):
                raise OSError("目标文件已存在：{}".format(dst))
            os.rename(src, dst)
            renamed.append((src, dst))
    except OSError:
        for src, dst in reversed(renamed):
            try:
                os.rename(dst, src)
            except OSError as e:
                logger.warning("负起始帧改名回滚失败 %s -> %s: %s",
                               dst, src, e)
        raise
    return len(renamed)


# 输出前缀禁止的字符：Windows 文件名非法字符（含路径分隔符与盘符冒号），
# 外加 %——ffmpeg image2 把整个输出路径当 printf 模板，前缀里的 % 会与
# 工具自拼的 ".%0Nd.jpg" 模式互相干扰，产出文件名全错且不匹配清理正则。
# 前缀始终拼接 ".%0Nd.jpg" 后缀，单独的 ".." 无害，能把序列写出输出
# 目录的只有分隔符/盘符这类字符
_PREFIX_INVALID_RE = re.compile(r'[<>:"/\\|?*%\x00-\x1f]')


def expand_houdini_path(path: str) -> str:
    """展开路径中的 Houdini 变量（$HIP 等）为真实文件系统路径。

    Houdini 文件选择器与手输都可能返回 $HIP 前缀形态，文件系统操作
    （listdir/isfile/ffprobe）前必须展开。只展开目录部分：文件名里的
    $F/$F4 是序列折叠标记，expandString 会把它展开成当前帧号、把整条
    序列退化成单帧——basename 原样保留。无 hou（无头）回退环境变量
    展开（未知变量原样保留）。
    """
    dirname, basename = os.path.split(path)
    if dirname:
        try:
            import hou
            dirname = hou.text.expandString(dirname)
        except ImportError:
            dirname = os.path.expandvars(dirname)
        except Exception as e:
            logger.debug("expandString 失败，保留原目录 %r: %s", dirname, e)
        return os.path.join(dirname, basename)
    return path


# ── 越界水印帧（2026-12 新增，用户选定风格 B 上下横幅）──────────────
# clamp 表达式让背景在序列范围外停在首/末帧，但用户无法从画面判断是否
# 已出界（痛点）。开启后转换完成时在真帧范围前后各外扩一帧：内容为相邻
# 真帧 + 「序列外」上下横幅水印，clamp 范围随之扩到 [首-1, 末+1]，播放
# 条越界即停在带水印的标记帧上，一眼可见。
#
# 横幅配色说明：烤进图像内容（非 UI chrome），需要压住任意明暗画面并保
# 持警报可读性——暗红底白字（对比 ≈9:1）+ 亮红强调，不用主题 ERROR token
# （亮橙底白字对比不足）。数值 QColor，不含裸 hex（token lint 合规）。
_MARKER_BAND_BG = QColor(120, 12, 12, 218)
_MARKER_BAND_FG = QColor(255, 255, 255, 255)
_MARKER_BAND_ALERT = QColor(255, 82, 82, 255)
_MARKER_FONT_FAMILY = "Microsoft YaHei"
_MARKER_FONT_LOADED = False


def marker_bounds(start_frame, total_frames, markers):
    """越界水印帧开启时的相机背景 clamp 范围 (first, last)。

    markers=True：真帧 [start, start+total-1]，clamp 扩到
    [start-1, start+total]。首帧为 0 时首侧槽位是 -1——负帧号文件名
    与 Houdini 命名一致、可正常读取（2026-12 支持负帧后不再特例）。
    markers=False 即真帧范围本身。
    """
    first = start_frame - 1 if markers else start_frame
    last = start_frame + max(1, total_frames) - 1 + (1 if markers else 0)
    return first, last


def marker_plan(start_frame, total_frames):
    """越界水印帧任务计划（写帧与横幅文字共用，语义在此锁定）。

    返回 (clamp_first, clamp_last, real_first, real_last, jobs)：
    clamp 槽位范围喂相机背景表达式；real 范围喂横幅下条「真实序列」
    文字（两者首尾各差一帧，曾因此写错横幅文案）；jobs 为
    (槽位, 底图槽位, 是否首侧) 列表，首尾各一项。
    """
    clamp_first, clamp_last = marker_bounds(start_frame, total_frames, True)
    real_last = start_frame + max(1, total_frames) - 1
    jobs = [(clamp_first, start_frame, True),
            (clamp_last, clamp_last - 1, False)]
    return clamp_first, clamp_last, start_frame, real_last, jobs


def _marker_font(px):
    global _MARKER_FONT_FAMILY, _MARKER_FONT_LOADED
    if not _MARKER_FONT_LOADED:
        _MARKER_FONT_LOADED = True
        try:
            fid = QFontDatabase.addApplicationFont(
                "C:/Windows/Fonts/msyhbd.ttc")
            fams = QFontDatabase.applicationFontFamilies(fid)
            if fams:
                _MARKER_FONT_FAMILY = fams[0]
        except Exception:
            pass   # 字体缺失走 Qt 回退链，横幅文字仍可读
    f = QFont(_MARKER_FONT_FAMILY, -1)
    f.setPixelSize(max(8, int(px)))
    f.setBold(True)
    return f


def draw_marker_banners(image, base_slot, first, last, is_start):
    """在真帧 QImage 上绘制越界水印（风格 B 上下横幅，2026-12 用户选定）。

    上条：<<< 序列外（首帧之前）· 画面为第 N 帧（末帧侧箭头 >>>）；
    下条：真实序列 first – last ＋ 右侧 OUT OF RANGE 强调。只画上下
    两条横幅、画面主体零遮挡。返回同一 image（便于链式 save）。
    """
    w, h = image.width(), image.height()
    band_h = max(12, int(h * 0.115))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.TextAntialiasing)
    for y0 in (0, h - band_h):
        painter.fillRect(QRectF(0, y0, w, band_h), _MARKER_BAND_BG)
    arrow = "<<<" if is_start else ">>>"
    side = "首帧之前" if is_start else "末帧之后"
    top = "{} 序列外（{}） · 画面为第 {} 帧".format(
        arrow, side, str(base_slot).zfill(4))
    painter.setFont(_marker_font(band_h * 0.52))
    painter.setPen(QPen(_MARKER_BAND_FG, 1))
    painter.drawText(QRectF(w * 0.03, 0, w * 0.94, band_h),
                     Qt.AlignVCenter | Qt.AlignLeft, top)
    painter.setPen(QPen(_MARKER_BAND_FG, 1))
    painter.drawText(QRectF(w * 0.03, h - band_h, w * 0.94, band_h),
                     Qt.AlignVCenter | Qt.AlignLeft, "真实序列 {} – {}".format(
                         str(first).zfill(4), str(last).zfill(4)))
    painter.setPen(QPen(_MARKER_BAND_ALERT, 1))
    painter.drawText(QRectF(w * 0.03, h - band_h, w * 0.94, band_h),
                     Qt.AlignVCenter | Qt.AlignRight, "OUT OF RANGE")
    painter.end()
    return image


def prefix_error(prefix: str) -> str:
    """检查输出文件名前缀合法性。合法返回空串，否则返回中文错误说明。"""
    m = _PREFIX_INVALID_RE.search(prefix)
    if not m:
        return ""
    ch = m.group()
    if ch in "/\\":
        return "前缀不能包含路径分隔符（/ 或 \\），否则序列会写到输出目录之外"
    if ch == ":":
        return "前缀不能包含冒号（Windows 保留字符）"
    if ch == "%":
        return "前缀不能包含 %（ffmpeg 会把输出路径当 printf 模板二次解释）"
    return f"前缀包含 Windows 文件名非法字符：{ch!r}"


# 分辨率数值输入校验：1~5 位数字（宽/高各占一个输入框，逐框校验）
_DIMENSION_RE = re.compile(r"\d{1,5}")


def parse_dimension(text):
    """解析单个分辨率数值文本（宽或高），合法返回正 int，否则返回 None。"""
    if not text:
        return None
    if not _DIMENSION_RE.fullmatch(text.strip()):
        return None
    value = int(text)
    return value if value > 0 else None


# 常规分辨率预设（宽, 高）：相机分辨率行的「预设」下拉按此序展示
RESOLUTION_PRESETS = [
    (1280, 720),
    (1920, 1080),
    (2048, 1080),
    (2048, 1152),
    (2560, 1440),
    (3840, 2160),
    (4096, 2160),
]

# 运行中的探测/提取 worker 的进程级保留引用。必须活过 Reload：关闭路径
# 会把窗口 deleteLater，实例属性随之失去引用根，运行中的 QThread 被 GC
# 析构即 Qt6 qFatal（同 window_manager._closing / automation
# _LIVE_ENGINES 的守卫语义）。worker 的内建 finished 到达后自动移出。
try:
    _LIVE_WORKERS
except NameError:
    _LIVE_WORKERS = set()


# ─── Styles ──────────────────────────────────────────────────────────

from houtools.ui import qss as _ui_qss, theme as _theme

_EXTRA_QSS_TEMPLATE = """
QPushButton#presetBtn {{
    background-color: {INK_850};
    color: {TEXT};
    border: 1px solid {LINE};
    border-radius: 4px;
    padding: 0 10px;
    min-height: 28px;
}}
QPushButton#presetBtn:hover {{
    background-color: {INK_800};
    border-color: {LINE_STRONG};
}}
QPushButton#presetBtn:pressed {{ background-color: {INK_900}; }}
QPushButton#presetBtn:disabled {{
    background-color: {DISABLED};
    color: {TEXT_4};
    border: 1px solid {LINE};
}}
QSlider#qualitySlider::groove:horizontal {{
    height: 3px;
    background: {LINE};
    border-radius: 2px;
}}
QSlider#qualitySlider::sub-page:horizontal {{
    background: {INFO};
    border-radius: 2px;
}}
QSlider#qualitySlider::handle:horizontal {{
    background: {TEXT};
    width: 12px;
    height: 12px;
    margin: -5px 0;
    border-radius: 6px;
}}
QSlider#qualitySlider::handle:horizontal:hover {{ background: {INFO}; }}
QSlider#qualitySlider::handle:horizontal:pressed {{
    background: {INFO_HOVER};
}}
"""


def build_style_sheet():
    """重建窗口 QSS（appearance.refresh_windows 主题重刷的回放入口）。

    _EXTRA_QSS_TEMPLATE 按 str.format 语义书写（CSS 花括号 {{}} 转义），
    必须走 format 而非 qss.render；名字在模块全局解析，Reload 后自动
    取新代码。
    """
    return _ui_qss.window_qss(_EXTRA_QSS_TEMPLATE.format(**_theme.TOKENS))


STYLE_SHEET = build_style_sheet()

# QGroupBox 内联样式，确保覆盖 Houdini 全局样式，消除标题下划线。
# 2026-11 用户定稿：分组不再是圆角卡片——整窗一个表面，分组只用
# 1px 通栏分隔线切分（border-bottom 落在上一组底部，标题在上、正文在
# 下）。标题走 margin 区的普通标签，不再做压边框的底片芯片。
_GROUPBOX_INLINE_STYLE = """
QGroupBox {{
  background: transparent;
  border: 0px;
  border-bottom: 1px solid {LINE};
  border-radius: 0px;
  margin-top: 30px;
  padding: 0px;
  font-size: 11px;
}}
QGroupBox::title {{
  subcontrol-origin: margin;
  subcontrol-position: top left;
  left: 16px;
  top: 8px;
  padding: 0px;
  color: {TEXT_2};
  background: transparent;
  text-decoration: none;
}}
""".format(**_theme.TOKENS)


# ─── Data Classes ────────────────────────────────────────────────────

@dataclass
class VideoInfo:
    """视频信息数据类"""
    filename: str = ""
    filepath: str = ""
    width: int = 0
    height: int = 0
    fps: float = 0.0
    total_frames: int = 0
    duration: float = 0.0
    codec: str = ""
    # 静帧序列（EXR/PNG/TIF）专用：in_pattern 非空走模式输入
    # （in_start_number ≥ 0 为 image2 的输入侧 -start_number；< 0 时
    # image2 读不到负编号帧，改走 concat 帧列表）；单帧无编号静帧
    # in_pattern 为空、直接 -i 具体文件。fps/duration 恒为 0（静帧无
    # 时长元数据，信息面板显示 "-"）
    is_sequence: bool = False
    in_pattern: str = ""
    in_start_number: int = 0
    frame_numbers: tuple = ()   # 升序帧号（缺口预检用）


# ─── Helper Functions（实现在 houtools/videoseq/ffmpeg.py）───────────────

def _mime_path_candidates(mime) -> list:
    """拖放数据里的候选路径（资源管理器 URL 在前、纯文本路径在后，含
    引号剥离与首尾空白清理）。"""
    candidates = []
    if mime.hasUrls():
        candidates.extend(url.toLocalFile() for url in mime.urls())
    if mime.hasText():
        text = mime.text().strip().strip('"').strip()
        if text:
            candidates.append(text)
    return candidates


def _media_path_from_mime(mime) -> str:
    """从拖放数据提取第一个有效的媒体文件路径，无则返回空串。

    视频文件整段转换；静帧（EXR/PNG/TIF）只接收单个具体帧——不向
    兄弟帧扩张（整条序列的入口是浏览按钮的 Houdini 选择器折叠序列，
    2026-11 用户拍板）。兼容资源管理器（URL）与纯文本路径（含引号
    包裹）；扩展名不在白名单或文件不存在返回空串。
    """
    for path in _mime_path_candidates(mime):
        ext = os.path.splitext(path)[1].lower()
        if os.path.isfile(path) and (ext in VIDEO_EXTENSIONS
                                     or ext in SEQUENCE_EXTENSIONS):
            return path
    return ""


def _folder_from_mime(mime) -> str:
    """拖放数据里的第一个文件夹路径（含序列的文件夹拖入入口），无则
    返回空串。文件/文件夹混拖时 URL 列表序决定命中谁——文件夹匹配
    跳过文件候选，文件匹配跳过文件夹候选，互不遮蔽。"""
    for path in _mime_path_candidates(mime):
        if os.path.isdir(path):
            return path
    return ""


class _VideoSourceGroup(QGroupBox):
    """媒体源分组框 —— 支持把视频/静帧文件或含序列的文件夹直接拖入。

    文件识别见模块级 ``_media_path_from_mime``（视频整段转换、静帧只
    收单个具体帧）；文件夹识别见 ``_folder_from_mime``，经 folderDropped
    交窗口扫描序列（scan_folder_sequences）。子控件忽略的拖放事件会沿
    父链传播到这里，拖到组内任意位置都生效。窗口级
    （``_VideoToSequenceWindow``）也接收拖放作为兜底。
    """

    mediaDropped = Signal(str)
    folderDropped = Signal(str)

    def __init__(self, title, parent=None):
        super().__init__(title, parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        if (_folder_from_mime(event.mimeData())
                or _media_path_from_mime(event.mimeData())):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        # dragEnter 接受后，dragMove 也须接受，drop 才会触发
        event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        folder = _folder_from_mime(event.mimeData())
        if folder:
            self.folderDropped.emit(folder)
            event.acceptProposedAction()
            return
        path = _media_path_from_mime(event.mimeData())
        if path:
            self.mediaDropped.emit(path)
            event.acceptProposedAction()


# ─── Worker Threads ──────────────────────────────────────────────────

class _ProbeWorker(QThread):
    """后台线程：获取视频信息（序列模式只补首帧分辨率）"""

    info_ready = Signal(object)   # VideoInfo
    error = Signal(str)

    def __init__(self, video_path: str, ffmpeg_path: str,
                 sequence_info: Optional[VideoInfo] = None):
        super().__init__()
        self.video_path = video_path
        self.ffmpeg_path = ffmpeg_path
        # 静帧序列：窗口主线程已解析的 VideoInfo（模式/帧号列表），探测
        # 只补首帧分辨率，不走视频时长/fps 链；None = 普通视频
        self._sequence_info = sequence_info
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            info = self._probe()
            if not self._cancelled:
                self.info_ready.emit(info)
        except Exception as e:
            if not self._cancelled:
                self.error.emit(str(e))

    def _probe(self) -> VideoInfo:
        startup = _get_startup_kwargs()
        # 序列模式：窗口主线程已解析好模式/帧列表（纯磁盘枚举，零子进程），
        # 这里只补首帧分辨率——EXR/PNG/TIF 无时长/fps/帧数元数据，
        # 不走视频探测链（ffprobe 全量 → ffmpeg 回退 → 逐帧计数）
        if self._sequence_info is not None:
            info = self._sequence_info
            self._probe_first_frame(info, startup)
            return info

        info = VideoInfo(
            filepath=self.video_path,
            filename=os.path.basename(self.video_path),
        )
        ffprobe = _get_ffprobe_path(self.ffmpeg_path)

        if ffprobe:
            self._probe_ffprobe(info, ffprobe, startup)
        else:
            self._probe_ffmpeg(info, startup)

        return info

    def _probe_first_frame(self, info: VideoInfo, startup: dict):
        """序列首帧 ffprobe：只取分辨率与编码名。

        分辨率不是转换必要条件，失败静默（信息面板显示 "-"，转换照常）。
        """
        if info.in_pattern:
            try:
                first_file = info.in_pattern % info.in_start_number
            except (TypeError, ValueError) as e:
                # 展开失败说明模式串里混进了字面 %（输入路径已拦，此处是
                # 兜底诊断）：分辨率静默显示"-"会让人摸不着头脑，warning
                # 留线索
                logger.warning("序列首帧文件名展开失败 %r: %s",
                               info.in_pattern, e)
                return
        else:
            first_file = info.filepath

        ffprobe = _get_ffprobe_path(self.ffmpeg_path)
        if not ffprobe:
            return
        try:
            result = subprocess.run(
                [ffprobe, "-v", "quiet", "-print_format", "json",
                 "-show_streams", first_file],
                capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30, **startup
            )
            if result.returncode != 0:
                return
            data = json.loads(result.stdout)
            for stream in data.get("streams", []):
                if stream.get("codec_type") != "video":
                    continue
                info.width = int(stream.get("width", 0))
                info.height = int(stream.get("height", 0))
                if stream.get("codec_name"):
                    info.codec = stream["codec_name"]
                break
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            logger.debug("序列首帧探测失败 %s: %s", first_file, e)

    def _probe_ffprobe(self, info: VideoInfo, ffprobe: str, startup: dict):
        """使用 ffprobe 获取视频元数据（JSON 格式）"""
        cmd = [
            ffprobe,
            "-v", "quiet",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            self.video_path,
        ]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30, **startup
            )
        except subprocess.TimeoutExpired:
            # 网络盘/大文件探测超时：与探测失败同待遇走 ffmpeg 回退，
            # 不让 TimeoutExpired 冒到 run() 把整条探测链打成"分析失败"
            # 且把含完整路径的英文异常原样上状态栏
            logger.warning("ffprobe 探测超时（30s），回退 ffmpeg 解析: %s",
                           self.video_path)
            self._probe_ffmpeg(info, startup)
            return
        if result.returncode != 0:
            self._probe_ffmpeg(info, startup)
            return

        try:
            data = json.loads(result.stdout)
        except ValueError as e:
            # 退出码 0 但输出不是 JSON（异常构建等）：回退 ffmpeg 解析，
            # 不让整条探测链以"分析失败"收场
            logger.debug("ffprobe 输出非 JSON，回退 ffmpeg 解析: %s", e)
            self._probe_ffmpeg(info, startup)
            return

        # 查找视频流
        for stream in data.get("streams", []):
            if stream.get("codec_type") != "video":
                continue

            # width/height 遇异常元数据（损坏容器的非数值）可能 ValueError：
            # 与下方 fps 同款兜底，别让整条探测链打成"分析失败"
            try:
                info.width = int(stream.get("width", 0))
                info.height = int(stream.get("height", 0))
            except (ValueError, TypeError) as e:
                logger.debug("分辨率解析失败 %r/%r: %s",
                             stream.get("width"), stream.get("height"), e)
            info.codec = stream.get("codec_name", "unknown")

            # FPS
            r_frame_rate = stream.get("r_frame_rate", "0/1")
            try:
                num, den = r_frame_rate.split("/")
                if int(den) > 0:
                    info.fps = int(num) / int(den)
            except (ValueError, ZeroDivisionError) as e:
                logger.debug("fps 解析失败 %r: %s", r_frame_rate, e)

            # 帧数（优先 nb_frames）
            nb = stream.get("nb_frames")
            if nb and nb != "N/A":
                try:
                    info.total_frames = int(nb)
                except ValueError as e:
                    logger.debug("nb_frames 解析失败 %r: %s", nb, e)

            # 时长
            dur = stream.get("duration")
            if dur and dur != "N/A":
                try:
                    info.duration = float(dur)
                except ValueError as e:
                    logger.debug("duration 解析失败 %r: %s", dur, e)
            break

        # format 级别的时长作为回退
        if info.duration == 0:
            fmt_dur = data.get("format", {}).get("duration")
            if fmt_dur:
                try:
                    info.duration = float(fmt_dur)
                except ValueError as e:
                    logger.debug("format.duration 解析失败 %r: %s", fmt_dur, e)

        # 通过时长计算帧数
        if info.total_frames == 0 and info.fps > 0 and info.duration > 0:
            info.total_frames = int(round(info.fps * info.duration))

        # ffprobe 未拿到帧数时用 ffmpeg 计数
        if info.total_frames == 0:
            self._count_frames_ffmpeg(info, startup)

    def _probe_ffmpeg(self, info: VideoInfo, startup: dict):
        """回退方案：用 ffmpeg 解析视频信息"""
        cmd = [
            self.ffmpeg_path,
            "-loglevel", "info",
            "-i", self.video_path,
            "-f", "null", "-",
        ]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=120, **startup
            )
        except subprocess.TimeoutExpired:
            # 回退解析也超时：放弃探测并保留已解析字段，不抛——异常冒到
            # run() 会把错误码路径整个跳过、信息面板回到全 "-"
            logger.warning("ffmpeg 回退解析超时（120s），放弃探测: %s",
                           self.video_path)
            return
        output = result.stderr

        # 解析分辨率（锚定 Video: 流行）：output 是整段 stderr，Input #0
        # 的文件名在流行之前，裸 search 会先命中文件名里的 NxM（如
        # 1080p_1920x1080_src.mov 实际是 4K），信息面板显示错误分辨率
        res_match = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", output)
        if res_match:
            info.width = int(res_match.group(1))
            info.height = int(res_match.group(2))

        # 解析 FPS（同分辨率一样锚定 Video: 流行）：文件名里的 "24fps"
        # （render_24fps.mov）在 Input #0 行、先于流行，裸 search 会先
        # 命中它，nb_frames 缺失时 fps×duration 的帧数估算随之全错
        fps_match = re.search(r"Video:.*?(\d+(?:\.\d+)?)\s*fps", output)
        if fps_match:
            info.fps = float(fps_match.group(1))

        # 解析 codec
        codec_match = re.search(r"Video:\s*(\w+)", output)
        if codec_match:
            info.codec = codec_match.group(1)

        # 解析时长
        dur_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", output)
        if dur_match:
            h, m, s = int(dur_match.group(1)), int(dur_match.group(2)), float(dur_match.group(3))
            info.duration = h * 3600 + m * 60 + s

        # 计算帧数
        if info.total_frames == 0 and info.fps > 0 and info.duration > 0:
            info.total_frames = int(round(info.fps * info.duration))

        if info.total_frames == 0:
            self._count_frames_ffmpeg(info, startup)

    def _count_frames_ffmpeg(self, info: VideoInfo, startup: dict):
        """使用 ffmpeg 逐帧计数获取精确帧数"""
        cmd = [
            self.ffmpeg_path,
            "-loglevel", "info",
            "-i", self.video_path,
            "-map", "0:v:0",
            "-f", "null", "-",
        ]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=300, **startup
            )
        except subprocess.TimeoutExpired:
            # 逐帧计数超时（nb_frames 缺失的大文件/网络盘常见）：只放弃
            # 帧数，已解析的分辨率/fps/时长保留在 info 上
            logger.warning("逐帧计数超时（300s），帧数留空: %s",
                           self.video_path)
            return
        # text=True 已把进度行的 \r 转成 \n：stderr 是几十上百条 frame=
        # 进度行，search 命中的是解码刚起步的第一条（总帧数严重偏小、
        # 进度条到不了 100%），必须取最后一条
        frames = re.findall(r"frame=\s*(\d+)", result.stderr)
        if frames:
            info.total_frames = int(frames[-1])


class _ExtractWorker(QThread):
    """后台线程：使用 ffmpeg 直接批量输出 JPG 序列

    性能优化方案：ffmpeg 单进程完成解码+JPEG编码+写文件，
    通过 -progress pipe:1 实时报告帧级进度。
    """

    progress = Signal(int, int)       # current_frame, total_frames
    # 注意：完成信号不可叫 finished——会覆盖 QThread 内建的 finished
    # （retire 兜底等依赖内建信号区分"线程收尾"与"业务完成"）
    done = Signal(int, str)           # total_frames, output_dir
    error = Signal(str)

    def __init__(self, video_path, output_dir, ffmpeg_path,
                 quality=90, start_frame=1001, padding=4, prefix="cam",
                 video_info=None):
        super().__init__()
        self.video_path = video_path
        self.output_dir = output_dir
        self.ffmpeg_path = ffmpeg_path
        self.quality = quality
        self.start_frame = start_frame
        self.padding = padding
        self.prefix = prefix
        # 窗口在 _load_media 时已探测过媒体信息：直接传入复用，转换前
        # 不再重探一遍（重探最坏多等一次全片解码，且两次结果可能不一
        # 致、进度条 max 对不上）；None 时回退自探（兼容直接构造）
        self._video_info = video_info
        self._cancelled = False
        self._process = None
        self.frames_written = 0   # 已写入帧数快照（取消时供窗口提示用）

    def cancel(self):
        # ffmpeg 未启动时（探测阶段）_process 为 None，terminate 无从谈起，
        # 这里只能置标志——真正的拦截在 _extract 的 Popen 前检查
        self._cancelled = True
        # 局部捕获后再判空调用：worker 线程收尾在 `proc, self._process =
        # self._process, None`，if 判真后 terminate 前 _process 变 None 会
        # AttributeError 穿出主线程 Qt 槽
        proc = self._process
        if proc is not None:
            try:
                proc.terminate()
            except OSError as e:
                logger.debug("terminate ffmpeg on cancel failed: %s", e)

    def run(self):
        try:
            self._extract()
        except Exception as e:
            # 取消途中再出异常也必须给一个收尾信号，否则窗口的
            # 「停止中…」状态永远等不到复位
            if self._cancelled:
                self.error.emit("转换已取消")
            else:
                self.error.emit(str(e))

    def _extract(self):
        # 探测阶段可达数十秒（ffprobe 30s / ffmpeg 回退 120s 超时），期间点过
        # 停止必须就此打住：此刻 _process 还是 None，cancel() 里的 terminate
        # 无从谈起，不在这里拦截 ffmpeg 会被照常启动
        if self._cancelled:
            self.error.emit("转换已取消")
            return

        os.makedirs(self.output_dir, exist_ok=True)
        startup = _get_startup_kwargs()

        # 获取视频信息以确定总帧数（窗口传入的探测结果优先，见构造函数）
        info = self._video_info
        if info is None:
            info = self._get_video_info(startup)
        total_frames = info.total_frames
        if total_frames <= 0:
            self.error.emit("无法确定视频帧数，请检查视频文件。")
            return

        # 计算 qscale：UI quality 100(最好) → qscale 2，quality 1(最差) → qscale 31
        qscale = max(2, min(31, int(round(31 - (self.quality / 100.0) * 29))))

        # 构建输出文件模式：prefix.%0{padding}d.jpg
        output_pattern = os.path.join(
            self.output_dir,
            f"{self.prefix}.%0{self.padding}d.jpg",
        )

        # ffmpeg 直接输出 JPEG 序列（单进程，最高性能）
        # -progress pipe:1 将帧级进度信息输出到 stdout。
        # 序列模式（EXR/PNG/TIF）：image2 输入模式 + 输入侧 -start_number
        # 与输出侧 UI 起始帧号解耦。EXR 是线性编码，经解码器 -apply_trc
        # 转 sRGB——默认直通全片偏暗（实测 0.502 线性灰 YAVG 128→188）；
        # png/tif 本身是显示色域编码，不套 TRC（那是 exr 解码器专属选项，
        # 重复套伽马会洗白）。image2 不做 glob：按 start_number 逐帧生成
        # 文件名，缺帧静默断流（缺口已在 _on_convert 预检过）；首帧为负
        # 的序列 image2 读不到，改走 concat 显式帧列表
        #
        # 负起始帧：image2 muxer 的 -start_number 下限是 0，ffmpeg 只能
        # 从 0 起临时编号写盘，进程收尾后由 renumber_negative_start 改名
        # 成真实帧号（原因与命名规则见模块「负帧号」节）
        renumber = self.start_frame < 0
        cmd = [
            self.ffmpeg_path,
            "-hide_banner",
            "-loglevel", "error",
            "-progress", "pipe:1",
            "-nostats",
        ]
        # 输出侧：负起始帧时让 ffmpeg 从 0 临时编号写盘
        output_args = [
            "-q:v", str(qscale),
            "-start_number", str(0 if renumber else self.start_frame),
            "-an",             # 忽略音频
            "-sn",             # 忽略字幕
            "-map", "0:v:0",   # 只取第一个视频流
            "-y",
            output_pattern,
        ]
        if info.is_sequence:
            ext = os.path.splitext(
                info.in_pattern or self.video_path)[1].lower()
            if ext == ".exr":
                cmd += ["-apply_trc", "iec61966_2_1"]
            if info.in_pattern and info.in_start_number < 0:
                # 帧列表放临时目录，跑完（含启动失败、中途异常）即清
                # （TemporaryDirectory 作上下文时交出的是路径字符串）
                with tempfile.TemporaryDirectory(
                        prefix="houtools_vseq_") as tmp:
                    cmd += self._concat_input_args(info, tmp)
                    self._run_ffmpeg(
                        cmd + output_args, info, total_frames, renumber)
                return
            if info.in_pattern:
                cmd += ["-start_number", str(info.in_start_number)]
                cmd += ["-i", info.in_pattern]
            else:
                cmd += ["-i", self.video_path]
        else:
            cmd += ["-i", self.video_path]
        self._run_ffmpeg(cmd + output_args, info, total_frames, renumber)

    def _concat_input_args(self, info, tmp_dir):
        """负编号输入序列的输入参数：concat 显式帧列表（帧列表放 tmp_dir）。

        image2 demuxer 读不到负编号帧。清单到第一个缺口为止——与 image2
        "缺帧即静默断流"同语义，缺口预检弹窗与收尾判定不变；duration
        行与 -r 必须成对给（MPlay 导出同款配方）。EXR 的 -apply_trc 由
        调用方排在本参数之前，concat 下同样生效（hffmpeg 实测逐帧亮度
        与 image2 路径一致）。utf-8 写入，中文路径实测可读。
        """
        concat_path = os.path.join(tmp_dir, "frames.txt")
        with open(concat_path, "w", encoding="utf-8") as handle:
            handle.write(_concat_text(
                sequence_files_until_gap(info.in_pattern, info.frame_numbers),
                _CONCAT_FPS))
        return ["-r", "%g" % _CONCAT_FPS,
                "-f", "concat", "-safe", "0", "-i", concat_path]

    def _run_ffmpeg(self, cmd, info, total_frames, renumber):
        """启动 ffmpeg、消费 progress 流、收尾判定并发 done/error。

        从 _extract 拆出（2026-12 负帧号支持）：concat 帧列表的临时目录
        由调用方的 with 块管理，ffmpeg 启动失败或中途异常都不留临时文件。
        """
        startup = _get_startup_kwargs()

        # Popen 前最后一道检查，收窄"探测返回后、进程启动前"的竞态窗口
        if self._cancelled:
            self.error.emit("转换已取消")
            return

        # stderr 必须 DEVNULL：本线程只读 stdout 的 progress 流，无人读取
        # 的 stderr 管道写满（缓冲区约 4KB）后 ffmpeg 会卡死在写上，线程
        # 随之永久挂起；失败原因由下方 returncode 给出中文提示
        self._process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            **startup,
        )

        # 解析 stdout 中的 -progress 输出来追踪帧级进度
        # -progress 输出格式：
        #   frame=123
        #   fps=60.5
        #   ...
        #   progress=continue  (或 progress=end)
        frames_done = 0
        returncode = 0

        try:
            try:
                for raw_line in self._process.stdout:
                    if self._cancelled:
                        break

                    line = raw_line.decode("utf-8", errors="replace").strip()

                    if line.startswith("frame="):
                        try:
                            frames_done = int(line.split("=", 1)[1].strip())
                        except (ValueError, IndexError) as e:
                            logger.debug("progress 行解析失败 %r: %s", line, e)
                        self.progress.emit(
                            min(frames_done, total_frames), total_frames)

                    # progress=end 表示 ffmpeg 完成
                    if line == "progress=end":
                        break

            except (OSError, ValueError) as e:
                # stdout 管道关闭（进程已终止）：预期路径，留 debug 痕迹
                logger.debug("stdout progress 读流中断: %s", e)
            self.frames_written = frames_done
        finally:
            # 收尾必须保证 ffmpeg 真正退出、且等待有界：取消若发生在 Popen
            # 之前，cancel() 里那次 terminate 被跳过，进程还活着且已无人读
            # stdout——它很快会卡死在 progress 管道写上（缓冲区填满即停），
            # 裸 wait() 无超时会把线程永久挂起（窗口 closeEvent 靠轮询
            # isRunning 延迟关闭，线程挂起 = 隐藏的窗口永不关闭）。
            # 包 finally：Popen 之后若有意外异常穿出 _extract（progress 槽
            # 抛错等），Popen 析构不杀子进程、ffmpeg 会成孤儿继续写帧——
            # 任何路径都必须把进程收掉
            proc, self._process = self._process, None
            if proc is not None:
                if self._cancelled and proc.poll() is None:
                    try:
                        proc.terminate()
                    except OSError as e:
                        logger.debug("terminate ffmpeg failed: %s", e)
                try:
                    returncode = proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError as e:
                        logger.debug("kill ffmpeg failed: %s", e)
                    returncode = proc.wait(timeout=5)

        # 负起始帧：进程收尾后把临时编号改成真实帧号——成功、取消、失败
        # 都改，已写出的帧无论多少都带着正确帧号留在输出目录（与非负
        # 起始帧"取消后保留已写帧"同语义）；完成回调的水印帧与相机背景
        # 都按真实帧号找文件
        if renumber:
            try:
                renumber_negative_start(
                    self.output_dir, self.prefix, self.padding,
                    self.start_frame)
            except OSError as e:
                logger.warning("负起始帧改名失败 %s: %s", self.output_dir, e)
                # 取消途中改名失败仍按取消收尾（已回滚成临时编号），
                # 否则「停止中…」状态等不到复位
                self.error.emit(
                    "转换已取消" if self._cancelled
                    else f"输出帧改名失败：{e}")
                return

        if self._cancelled:
            self.error.emit("转换已取消")
            return

        if returncode != 0:
            # stderr 已直弃 DEVNULL（无人读取会挂死线程），失败原因只能
            # 按退出码给中文提示
            self.error.emit(
                f"ffmpeg 退出码 {returncode}，"
                "视频可能损坏或参数不受支持。"
            )
            return

        # 序列输入缺帧：image2 不做 glob、在第一个缺口静默断流且 rc=0
        # （dev-notes 已记录；负编号序列的 concat 清单同样到第一个缺口
        # 为止，两条路径同语义）。若当"成功"收尾，完成回调会把全部旧序列
        # .bak 清掉——缺口后的原始帧不可恢复。把提前结束判为失败走
        # error 路径：_on_extract_error 还原旧序列备份，缺口前已写的帧
        # 留在输出目录由提示说明
        if info.is_sequence and info.frame_numbers:
            expected_full = (info.frame_numbers[-1]
                             - info.frame_numbers[0] + 1)
            if frames_done < expected_full:
                self.error.emit(
                    "序列在缺帧处提前结束：仅生成 {} 帧（完整范围 {} 帧）。"
                    "缺口前的帧已写入输出目录；旧序列备份已还原保留"
                    .format(frames_done, expected_full),
                )
                return

        # 完成帧数只报 ffmpeg progress 的 frames_done：目录扫描会把同前缀
        # 的旧序列文件（开工前未删/删除失败）数进去，虚报帧数
        self.done.emit(frames_done, self.output_dir)

    def _get_video_info(self, startup: dict) -> VideoInfo:
        """获取视频信息（供提取帧时使用）"""
        info = VideoInfo(filepath=self.video_path,
                         filename=os.path.basename(self.video_path))

        ffprobe = _get_ffprobe_path(self.ffmpeg_path)
        if ffprobe:
            result = None
            try:
                cmd = [
                    ffprobe, "-v", "quiet",
                    "-print_format", "json",
                    "-show_format", "-show_streams",
                    self.video_path,
                ]
                result = subprocess.run(
                    cmd, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=30, **startup
                )
                if result.returncode == 0:
                    data = json.loads(result.stdout)
                    for stream in data.get("streams", []):
                        if stream.get("codec_type") == "video":
                            info.width = int(stream.get("width", 0))
                            info.height = int(stream.get("height", 0))
                            r_frame_rate = stream.get("r_frame_rate", "0/1")
                            try:
                                num, den = r_frame_rate.split("/")
                                if int(den) > 0:
                                    info.fps = int(num) / int(den)
                            except (ValueError, ZeroDivisionError) as e:
                                logger.debug("fps 解析失败 %r: %s",
                                             r_frame_rate, e)
                            nb = stream.get("nb_frames")
                            if nb and nb != "N/A":
                                info.total_frames = int(nb)
                            dur = stream.get("duration")
                            if dur and dur != "N/A":
                                info.duration = float(dur)
                            break

                    if info.duration == 0:
                        fmt_dur = data.get("format", {}).get("duration")
                        if fmt_dur:
                            info.duration = float(fmt_dur)

                    if info.total_frames == 0 and info.fps > 0 and info.duration > 0:
                        info.total_frames = int(round(info.fps * info.duration))
                    return info
                logger.debug("ffprobe 退出码 %s，回退 ffmpeg 解析",
                             result.returncode)
            except Exception as e:
                logger.warning(
                    "ffprobe 探测失败，回退 ffmpeg 解析: %s"
                    " (returncode=%s, stdout=%r)",
                    e,
                    getattr(result, "returncode", None),
                    str(getattr(result, "stdout", "") or "")[:200],
                )

        # 回退：ffmpeg -i
        cmd = [
            self.ffmpeg_path, "-loglevel", "info",
            "-i", self.video_path, "-f", "null", "-",
        ]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=120, **startup
            )
        except subprocess.TimeoutExpired as e:
            # 网络盘/大文件超时：与 _probe_ffprobe 的超时降级同款——保留
            # 已解析字段返回；TimeoutExpired 裸穿出去只会以英文异常串上 UI
            logger.warning("ffmpeg -i 探测超时，保留已解析字段: %s", e)
            return info
        output = result.stderr

        # 同 _probe_ffmpeg：分辨率锚定 Video: 流行，防文件名里的 NxM 抢先
        res_match = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", output)
        if res_match:
            info.width = int(res_match.group(1))
            info.height = int(res_match.group(2))

        # 同 _probe_ffmpeg：fps 与分辨率一样锚定 Video: 流行，防文件名
        # 里的 "24fps" 抢先
        fps_match = re.search(r"Video:.*?(\d+(?:\.\d+)?)\s*fps", output)
        if fps_match:
            info.fps = float(fps_match.group(1))

        dur_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", output)
        if dur_match:
            h, m, s = int(dur_match.group(1)), int(dur_match.group(2)), float(dur_match.group(3))
            info.duration = h * 3600 + m * 60 + s

        if info.total_frames == 0 and info.fps > 0 and info.duration > 0:
            info.total_frames = int(round(info.fps * info.duration))

        return info


# ─── Main Window ─────────────────────────────────────────────────────

def _make_icon_button(rel_name, tooltip, fallback_text):
    """22×22 无边框图标按钮（Automation flipbook/任务槽图标按钮同款）。

    图标经 tool_icons.svg_icon 离屏渲染；QtSvg 缺失/渲染失败回退文字
    （仅极端环境，正常环境都有 QtSvg）。
    """
    btn = QPushButton()
    btn.setObjectName("iconBtn")
    btn.setFixedSize(22, 22)
    btn.setToolTip(tooltip)
    icon = tool_icons.svg_icon(rel_name)
    if icon is not None:
        btn.setIcon(icon)
        btn.setIconSize(QSize(16, 16))
    else:
        btn.setText(fallback_text)
    btn.setStyleSheet(
        "QPushButton { border: none; padding: 0px; background: transparent; }"
        "QPushButton:hover { background: rgba(255,255,255,0.15); border-radius: 3px; }"
    )
    return btn


def _pick_sequence_dialog(parent, folder, patterns):
    """多条序列选择对话框：列表单选 + 确认/取消（按钮中文化，双击=确认）。

    文件夹拖入扫描到多条序列时让用户挑一条装载；返回所选模式路径，
    取消 / Esc / 关窗返回 None（不装载）。默认选中第一条，Enter=确认。
    """
    dlg = QDialog(parent)
    dlg.setWindowTitle("发现多条序列")
    dlg.setStyleSheet(_ui_qss.dialog_qss("""
QListWidget::item {{ padding: 4px 6px; }}
"""))
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(12, 12, 12, 12)
    lay.setSpacing(8)
    hint = QLabel(
        f"拖入的文件夹中找到 {len(patterns)} 条静帧序列，"
        "请选择要装载的一条：")
    hint.setWordWrap(True)
    lay.addWidget(hint)
    folder_lbl = QLabel(folder)
    folder_lbl.setStyleSheet("color: {}; font-size: 11px;".format(_theme.color("TEXT_3")))
    folder_lbl.setWordWrap(True)
    lay.addWidget(folder_lbl)
    lst = QListWidget()
    for path in patterns:
        lst.addItem(QListWidgetItem(path))
    lst.setCurrentRow(0)
    lst.itemDoubleClicked.connect(lambda _item: dlg.accept())
    lay.addWidget(lst, 1)
    bbox = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bbox.accepted.connect(dlg.accept)
    bbox.rejected.connect(dlg.reject)
    lay.addWidget(bbox)
    dialogs.localize_buttons(dlg)
    dlg.resize(520, 360)
    ok = dlg.exec_() == QDialog.Accepted
    row = lst.currentRow()
    chosen = patterns[row] if ok and 0 <= row < len(patterns) else None
    dlg.deleteLater()
    return chosen


def show_video_to_sequence_window():
    """显示视频转序列图窗口（单例经 houtools.ui.window_manager 登记）"""
    from houtools.ui import window_manager

    parent = None
    try:
        import hou
        parent = hou.qt.mainWindow()
    except (ImportError, AttributeError) as exc:
        logger.debug("hou parent unavailable (headless): %s", exc)
    return window_manager.open_window(
        "video_to_sequence", lambda: _VideoToSequenceWindow(parent)
    )


def create_page_widget(parent=None):
    """创建嵌入形态页面（HouTools Home 控制台路由入口）。

    与独立窗口共用同一个类：embedded=True 剥离窗口壳（无窗口标志/
    任务栏/固定高度），生命周期兜底走 destroyed 信号（pane 子部件
    收不到 closeEvent）。页面实例与窗口实例互不登记、状态不互通。
    """
    return _VideoToSequenceWindow(parent, embedded=True)


class _VideoToSequenceWindow(QWidget):
    """视频转序列图主窗口（窗口模式）/ 工具页（embedded=True 页面模式）"""

    def __init__(self, parent=None, embedded=False):
        if embedded:
            # 页面形态：无窗口标志（QStackedWidget 子部件）
            super().__init__(parent)
        else:
            super().__init__(parent, Qt.Window)
        self._embedded = bool(embedded)
        self.setObjectName("htWindow")
        apply_window_surface(self, qss_builder=build_style_sheet)
        if not embedded:
            self.setWindowTitle("Video to Sequence")
            self.setMinimumSize(500, 560)
            self.resize(540, 600)
        else:
            # 面板可窄于窗口默认值；只设下限防控件挤压不可用
            self.setMinimumSize(360, 320)
        # 点空白取消焦点：Qt 只在点击「可聚焦」控件时转移焦点，纯 QWidget
        # 容器是 NoFocus，点它上面什么都不会发生——输入框会一直保持焦点
        # （2026-11 用户反馈：只有下方空白点了不取消）。窗口与各分组框显式
        # 声明 ClickFocus，空白/容器区域的点击即把焦点从输入框移走；标签
        # 忽略鼠标事件会向父级冒泡，同样落在这里
        self.setFocusPolicy(Qt.ClickFocus)

        self._probe_worker = None
        self._extract_worker = None
        self._pending_close = False
        self._close_poll = None
        self._video_info = None
        self._current_video_path = ""
        # 程序化恢复路径框文本的抑制标志：setText("") 会触发 textChanged
        # → _on_path_text_changed 判空 → _reset_video_state，把刚写的
        # 红字提示同手擦掉（空状态首输无效路径 = 零反馈，见
        # _on_path_editing_finished）
        self._restoring_path = False
        # 旧序列让位记录：(bak 路径, 原路径)。让位（改名 .bak）而非直接
        # 删——转换成功才真正删，取消/失败原样改回（见 _on_convert）
        self._stale_baks: list = []

        self._build_ui()
        self.setStyleSheet(STYLE_SHEET)
        tool_fonts.apply(self)   # 工具统一字体（子树继承）
        # 状态条隐藏时保留占位：sizeHint 把它算进去，高度钉死后转换中
        # 显示状态文字不会挤压布局；空闲时这段预留藏在 stretch 空隙里
        # 看不出来
        _sp = self._status_label.sizePolicy()
        _sp.setRetainSizeWhenHidden(True)
        self._status_label.setSizePolicy(_sp)
        # 高度钉死在内容实际需要值：布局尾部只有 stretch，竖向拉高只会
        # 露出无意义空白（2026-11 用户反馈，禁下拉）；宽度仍可调（长路径
        # 输入框受益）。页面模式不钉高度（面板给定），也不调任务栏
        if not self._embedded:
            self.setFixedHeight(self.sizeHint().height())
            self._apply_window_flags()
        else:
            # 嵌入页面收不到 closeEvent（pane 关闭无否决通道）：销毁时
            # 兜底取消在途 worker（automation 同款协议）。worker 引用在
            # 模块级 _LIVE_WORKERS，这里只请求取消、不等待
            self.destroyed.connect(self._on_destroyed_embedded)
        # 整窗接收视频文件拖放（视频源分组框也单独支持，子控件未命中时兜底）
        self.setAcceptDrops(True)

    def _on_destroyed_embedded(self, *_args):
        """页面销毁（关 pane / 关主窗）兜底：取消在途探测/提取线程。"""
        try:
            if self._probe_worker is not None:
                self._probe_worker.cancel()
                self._retire_worker(self._probe_worker)
            if self._extract_worker is not None:
                self._extract_worker.cancel()
                self._retire_worker(self._extract_worker)
        except RuntimeError:
            pass

    # ── Window flags (Windows) ───────────────────────────────────────

    def _apply_window_flags(self):
        """确保窗口在 Houdini 层级中正确显示（任务栏常驻，失败静默）"""
        from houtools.ui.taskbar import apply_appwindow_flags
        apply_appwindow_flags(self)

    # ── UI Construction ──────────────────────────────────────────────

    def _build_ui(self):
        # 左右 0 边距：分组的分隔线要通栏（内容内边距由各组自己留 16）
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        if self._embedded:
            # 页面形态加页头与主页视觉融合；窗口模式不加（系统标题栏
            # 已有工具名，独立弹窗不新增品牌头）
            from houtools.ui.components import PageHeader
            main_layout.addWidget(PageHeader(
                "Video to Sequence", "视频转序列图", "home_media.svg"))

        self._build_source_section(main_layout)
        self._build_info_section(main_layout)
        self._build_camera_section(main_layout)
        self._build_output_section(main_layout)
        self._build_progress_section(main_layout)
        main_layout.addStretch()

    def _build_source_section(self, parent_layout):
        group = _VideoSourceGroup("视频源")
        group.setStyleSheet(_GROUPBOX_INLINE_STYLE)
        group.setFocusPolicy(Qt.ClickFocus)   # 点分组空白取消输入框焦点
        group.mediaDropped.connect(self._load_media)
        group.folderDropped.connect(self._on_folder_dropped)
        layout = QVBoxLayout(group)
        layout.setContentsMargins(16, 0, 16, 14)
        layout.setSpacing(6)

        file_row = QHBoxLayout()
        self._path_edit = QLineEdit()
        self._path_edit.setPlaceholderText("请选择、拖入或粘贴视频/序列路径...")
        self._path_edit.setToolTip(
            "支持把视频或静帧（EXR/PNG/TIF）文件直接拖进本区域；\n"
            "拖入文件夹会自动扫描其中的序列帧（仅第一层，多条序列弹出"
            "列表选择）；\n"
            "静帧序列请点「浏览」在 Houdini 文件选择器中按折叠序列选择；\n"
            "拖入单个静帧只转换该帧。\n"
            "也可手动编辑路径，按 Enter 或移开焦点后加载，清空则重置"
        )
        # 可编辑后必须关闭自身拖放接收：否则拖文件到框上会被 Qt 当作
        # "插入文本"而非"加载视频"，事件也不再向父级分组框传播
        self._path_edit.setAcceptDrops(False)
        self._path_edit.textChanged.connect(self._on_path_text_changed)
        self._path_edit.editingFinished.connect(self._on_path_editing_finished)
        file_row.addWidget(self._path_edit, 1)
        # 「浏览」按钮文件夹图标化（Automation flipbook 同款 22×22 图标按钮，
        # 2026-11 用户指定）；行为不变：Houdini 文件选择器折叠序列
        self._browse_btn = _make_icon_button(
            "folder.svg",
            "选择视频或序列帧（Houdini 文件选择器，同一序列折叠为一个选项）",
            "浏")
        self._browse_btn.clicked.connect(self._on_browse)
        file_row.addWidget(self._browse_btn)
        layout.addLayout(file_row)

        parent_layout.addWidget(group)

    def _build_info_section(self, parent_layout):
        group = QGroupBox("视频信息")
        group.setStyleSheet(_GROUPBOX_INLINE_STYLE)
        group.setFocusPolicy(Qt.ClickFocus)
        form = QFormLayout(group)
        form.setContentsMargins(16, 2, 16, 14)
        form.setSpacing(4)
        form.setLabelAlignment(Qt.AlignRight)

        label_style = "color: {}; font-weight: normal;".format(_theme.color("TEXT_3"))
        value_style = "color: {}; font-weight: normal;".format(_theme.color("TEXT"))

        self._info_labels = {}
        info_items = [
            ("filename", "文件名:"),
            ("resolution", "分辨率:"),
            ("fps", "帧率 (FPS):"),
            ("frames", "总帧数:"),
            ("duration", "时长:"),
            ("codec", "编码器:"),
        ]
        for key, label_text in info_items:
            lbl = QLabel(label_text)
            lbl.setStyleSheet(label_style)
            val = QLabel("-")
            val.setStyleSheet(value_style)
            val.setTextInteractionFlags(Qt.TextSelectableByMouse)
            if key == "codec":
                # ⓘ 按钮放「编码器」文字前面（2026-11 用户指定）：悬停/
                # 点击查看当前生效的 ffmpeg / ffprobe（查找有降级序，
                # tooltip 在每次探测/转换解析 ffmpeg 后刷新，显示即所用）。
                # stretch 把 按钮+文字 推到标签列右缘，与其他行右对齐一致
                label_cell = QWidget()
                label_lay = QHBoxLayout(label_cell)
                label_lay.setContentsMargins(0, 0, 0, 0)
                label_lay.setSpacing(4)
                label_lay.addStretch()
                self._tools_info_btn = _make_icon_button(
                    "info.svg", self._tools_tooltip_text(), "i")
                self._tools_info_btn.clicked.connect(self._show_tools_tooltip)
                label_lay.addWidget(self._tools_info_btn)
                label_lay.addWidget(lbl)
                form.addRow(label_cell, val)
            else:
                form.addRow(lbl, val)
            self._info_labels[key] = val

        parent_layout.addWidget(group)

    def _build_camera_section(self, parent_layout):
        group = QGroupBox("相机")
        group.setStyleSheet(_GROUPBOX_INLINE_STYLE)
        group.setFocusPolicy(Qt.ClickFocus)
        layout = QVBoxLayout(group)
        layout.setContentsMargins(16, 0, 16, 14)
        layout.setSpacing(6)

        # 相机选择行
        cam_row = QHBoxLayout()
        cam_lbl = QLabel("选择相机:")
        cam_lbl.setStyleSheet("color: {}; min-width: 80px;".format(_theme.color("TEXT_3")))
        self._camera_edit = QLineEdit()
        self._camera_edit.setReadOnly(True)
        self._camera_edit.setPlaceholderText("未选择相机...")
        # 「选择」按钮改 Houdini 原生浮动操作员选择器（chooser_node.svg =
        # 官方 BUTTONS/chooser_node.svg，即参数面板"Open floating operator
        # chooser"图标——浅色节点块+白光标，chooser.svg 红光标是另一颗按钮
        # 的；离屏渲染逐个比对确认），前面带跳转按钮定位所选相机
        self._cam_jump_btn = _make_icon_button(
            "jump.svg", "在网络编辑器中跳转到所选相机", "跳")
        self._cam_jump_btn.clicked.connect(self._on_jump_to_camera)
        self._cam_choose_btn = _make_icon_button(
            "chooser_node.svg", "在 Houdini 浮动操作员选择器中选择相机", "选")
        self._cam_choose_btn.clicked.connect(self._on_choose_camera)
        cam_row.addWidget(cam_lbl)
        cam_row.addWidget(self._camera_edit, 1)
        cam_row.addWidget(self._cam_jump_btn)
        cam_row.addWidget(self._cam_choose_btn)
        # 「匹配素材分辨率」：一键把相机分辨率对齐当前素材——背景图与
        # 相机分辨率不一致时会在相机里拉伸变形，此按钮消除手工对齐
        self._cam_match_btn = QPushButton("匹配素材分辨率")
        self._cam_match_btn.setObjectName("presetBtn")
        self._cam_match_btn.setAutoDefault(False)
        self._cam_match_btn.setToolTip(
            "把所选相机的渲染分辨率（resx/resy）直接设置为当前素材的宽高，"
            "防止背景图在相机里拉伸变形（需已选择相机且素材分辨率就绪后可用）")
        self._cam_match_btn.clicked.connect(self._on_match_source_resolution)
        cam_row.addWidget(self._cam_match_btn)
        layout.addLayout(cam_row)

        # 相机分辨率行：跟随所选相机显示（resx/resy），宽/高各占一个输入框；
        # 「预设」下拉点选只填两框，仍需「确定」写回相机
        res_row = QHBoxLayout()
        res_lbl = QLabel("分辨率:")
        res_lbl.setStyleSheet("color: {}; min-width: 80px;".format(_theme.color("TEXT_3")))
        self._res_w_edit = QLineEdit()
        self._res_w_edit.setPlaceholderText("宽")
        self._res_w_edit.setToolTip("所选相机的渲染分辨率宽（resx）")
        self._res_w_edit.setEnabled(False)
        self._res_h_edit = QLineEdit()
        self._res_h_edit.setPlaceholderText("高")
        self._res_h_edit.setToolTip("所选相机的渲染分辨率高（resy）")
        self._res_h_edit.setEnabled(False)
        self._res_preset_btn = QPushButton("预设")
        self._res_preset_btn.setObjectName("presetBtn")
        self._res_preset_btn.setAutoDefault(False)
        self._res_preset_btn.setEnabled(False)
        self._res_menu = QMenu(self._res_preset_btn)
        for width, height in RESOLUTION_PRESETS:
            act = self._res_menu.addAction(f"{width} × {height}")
            act.triggered.connect(
                lambda checked=False, w=width, h=height:
                self._on_preset_resolution(w, h))
        self._res_preset_btn.setMenu(self._res_menu)
        self._res_apply_btn = QPushButton("确定")
        self._res_apply_btn.setObjectName("confirmBtn")
        self._res_apply_btn.setAutoDefault(False)
        self._res_apply_btn.setEnabled(False)
        self._res_apply_btn.clicked.connect(self._on_apply_camera_res)
        res_row.addWidget(res_lbl)
        res_row.addWidget(self._res_w_edit, 1)
        res_row.addWidget(self._res_h_edit, 1)
        res_row.addWidget(self._res_preset_btn)
        res_row.addWidget(self._res_apply_btn)
        layout.addLayout(res_row)

        parent_layout.addWidget(group)
        self._auto_select_camera()
        self._update_match_btn_state()

    def _build_output_section(self, parent_layout):
        group = QGroupBox("输出设置")
        group.setStyleSheet(_GROUPBOX_INLINE_STYLE)
        group.setFocusPolicy(Qt.ClickFocus)
        layout = QVBoxLayout(group)
        layout.setContentsMargins(16, 0, 16, 14)
        layout.setSpacing(6)

        # 质量
        quality_row = QHBoxLayout()
        quality_lbl = QLabel("JPG 质量:")
        quality_lbl.setStyleSheet("color: {}; min-width: 80px;".format(_theme.color("TEXT_3")))
        self._quality_slider = QSlider(Qt.Horizontal)
        self._quality_slider.setObjectName("qualitySlider")
        self._quality_slider.setRange(1, 100)
        self._quality_slider.setValue(90)
        self._quality_spin = QSpinBox()
        self._quality_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self._quality_spin.setRange(1, 100)
        self._quality_spin.setValue(90)
        self._quality_spin.setSuffix(" %")
        self._quality_slider.valueChanged.connect(self._quality_spin.setValue)
        self._quality_spin.valueChanged.connect(self._quality_slider.setValue)
        quality_row.addWidget(quality_lbl)
        quality_row.addWidget(self._quality_slider, 1)
        quality_row.addWidget(self._quality_spin)
        layout.addLayout(quality_row)

        # 起始帧 + 帧号位数
        frame_row = QHBoxLayout()
        start_lbl = QLabel("起始帧号:")
        start_lbl.setStyleSheet("color: {}; min-width: 80px;".format(_theme.color("TEXT_3")))
        self._start_frame_spin = QSpinBox()
        self._start_frame_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        # 起始帧允许为负：Houdini 帧范围可从负帧起（$RFSTART 为负时默认
        # 值随之保留，此前下限 0 会把它钳成 0）
        self._start_frame_spin.setRange(-999999, 999999)
        self._start_frame_spin.setValue(self._get_rfstart())
        padding_lbl = QLabel("帧号位数:")
        padding_lbl.setStyleSheet("color: {};".format(_theme.color("TEXT_3")))
        self._padding_spin = QSpinBox()
        self._padding_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self._padding_spin.setRange(1, 8)
        self._padding_spin.setValue(4)
        frame_row.addWidget(start_lbl)
        frame_row.addWidget(self._start_frame_spin)
        frame_row.addSpacing(16)
        frame_row.addWidget(padding_lbl)
        frame_row.addWidget(self._padding_spin)
        layout.addLayout(frame_row)

        # 文件名前缀
        prefix_row = QHBoxLayout()
        prefix_lbl = QLabel("文件名前缀:")
        prefix_lbl.setStyleSheet("color: {}; min-width: 80px;".format(_theme.color("TEXT_3")))
        self._prefix_edit = QLineEdit("cam")
        self._prefix_edit.setPlaceholderText("例如: cam, render, plate")
        prefix_row.addWidget(prefix_lbl)
        prefix_row.addWidget(self._prefix_edit, 1)
        layout.addLayout(prefix_row)

        # 输出目录
        dir_row = QHBoxLayout()
        dir_lbl = QLabel("输出目录:")
        dir_lbl.setStyleSheet("color: {}; min-width: 80px;".format(_theme.color("TEXT_3")))
        self._output_dir_edit = QLineEdit()
        self._output_dir_edit.setPlaceholderText(
            "$HIP/images/{视频或序列名}/"
        )
        self._output_dir_btn = _make_icon_button(
            "folder.svg", "选择输出目录", "浏")
        self._output_dir_btn.clicked.connect(self._on_browse_output_dir)
        dir_row.addWidget(dir_lbl)
        dir_row.addWidget(self._output_dir_edit, 1)
        dir_row.addWidget(self._output_dir_btn)
        layout.addLayout(dir_row)

        # 首尾越界水印帧（2026-12 新增，默认开）：clamp 后播放条出界
        # 无感知——外扩帧打「序列外」上下横幅水印作提示
        self._marker_chk = QCheckBox("首尾外扩越界水印帧")
        self._marker_chk.setChecked(True)
        self._marker_chk.setToolTip(
            "转换完成后在首帧前、末帧后各写一帧越界标记：画面为相邻真帧\n"
            "＋「序列外」上下横幅水印。相机背景的 clamp 范围随之扩展，\n"
            "播放条越界时背景停在带水印的标记帧上，一眼可见。\n"
            "注意：这两帧会留在输出目录，同前缀序列扫描会把它们算进去。")
        layout.addWidget(self._marker_chk)

        # 输出路径预览
        self._output_path_label = QLabel(
            "输出路径示例: $HIP/images/{视频或序列名}/cam.1001.jpg"
        )
        self._output_path_label.setStyleSheet(
            "color: {}; font-size: 11px; padding: 2px 0;".format(_theme.color("TEXT_3"))
        )
        self._output_path_label.setWordWrap(True)
        layout.addWidget(self._output_path_label)

        # 更新预览
        self._start_frame_spin.valueChanged.connect(self._update_output_preview)
        self._padding_spin.valueChanged.connect(self._update_output_preview)
        self._prefix_edit.textChanged.connect(self._update_output_preview)
        self._marker_chk.toggled.connect(self._update_output_preview)

        parent_layout.addWidget(group)

    def _build_progress_section(self, parent_layout):
        # 进度区不是分组（无标题），单独容器留 16px 内边距；上方分隔线
        # 来自「输出设置」分组的 border-bottom
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(0)

        self._status_label = QLabel("")
        self._status_label.setStyleSheet("color: {}; font-size: 11px;".format(_theme.color("TEXT_3")))
        self._status_label.setVisible(False)
        lay.addWidget(self._status_label)

        self._progress_bar = QProgressBar()
        self._progress_bar.setValue(0)
        self._progress_bar.setFormat("%v / %m 帧  (%p%)")
        lay.addWidget(self._progress_bar)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 8, 0, 0)
        btn_row.addStretch()
        self._convert_btn = QPushButton("开始转换")
        self._convert_btn.setObjectName("convertBtn")
        self._convert_btn.setAutoDefault(False)
        self._convert_btn.clicked.connect(self._on_convert)
        btn_row.addWidget(self._convert_btn)

        self._cancel_btn = QPushButton("取消")
        self._cancel_btn.setObjectName("cancelBtn")
        self._cancel_btn.setAutoDefault(False)
        self._cancel_btn.clicked.connect(self._on_cancel)
        self._cancel_btn.hide()
        btn_row.addWidget(self._cancel_btn)
        btn_row.addStretch()
        lay.addLayout(btn_row)
        parent_layout.addWidget(box)

    def _tools_tooltip_text(self, ffmpeg_path=None):
        """运行环境详情 tooltip 文案；ffmpeg_path 传探测/转换刚解析的
        结果（None 则自行解析一次），保证显示的就是本次实际使用的那个。"""
        from houtools.videoseq.ffmpeg import find_ffmpeg, find_ffprobe
        if ffmpeg_path is None:
            ffmpeg_path = find_ffmpeg()
        if not ffmpeg_path:
            return ("ffmpeg: 未找到（转换不可用）\n"
                    "可把 ffmpeg.exe 放到 HouTools 配置目录"
                    "（HOUTOOLS_FFMPEG 指向处）或加入系统 PATH")
        # 8.3 短路径形态（部分环境的 HFS 是 PROGRA~1）展开成长路径，纯
        # 展示用——探测/转换仍用原始解析结果
        ffprobe_path = find_ffprobe(ffmpeg_path)
        return "\n".join((
            "ffmpeg: " + os.path.realpath(ffmpeg_path),
            "ffprobe: " + (os.path.realpath(ffprobe_path)
                           if ffprobe_path else "未找到"),
        ))

    def _update_tools_info(self, ffmpeg_path=None):
        """刷新详情按钮的 tooltip（探测/转换解析 ffmpeg 后调用）。"""
        self._tools_info_btn.setToolTip(self._tools_tooltip_text(ffmpeg_path))

    def _show_tools_tooltip(self):
        """点击同样弹出详情（悬停由 Qt 原生 tooltip 覆盖）。"""
        QToolTip.showText(
            self._tools_info_btn.mapToGlobal(self._tools_info_btn.rect().center()),
            self._tools_info_btn.toolTip(),
            self._tools_info_btn)

    # ── Output Preview ───────────────────────────────────────────────

    def _update_output_preview(self):
        prefix = self._prefix_edit.text().strip() or "cam"
        padding = self._padding_spin.value()
        start = self._start_frame_spin.value()
        text = f"输出路径示例: .../{prefix}.{str(start).zfill(padding)}.jpg"
        if self._marker_chk.isChecked():
            text += "（首尾各外扩一帧越界水印）"
        self._output_path_label.setText(text)

    # ── Event Handlers ───────────────────────────────────────────────

    def _show_status_hint(self, text, color=None):
        """底部状态条非阻塞提示（黄字=预期内拒绝，红字=环境不可用）。"""
        self._status_label.setVisible(True)
        self._status_label.setText(text)
        self._status_label.setStyleSheet(
            "color: {}; font-size: 12px;".format(
                color or _theme.color("WARNING_TEXT")))

    def _on_browse(self):
        """浏览按钮：优先 Houdini 文件选择器——collapse_sequences 把同一
        静帧序列折叠成一个 $F 模式选项（2026-11 用户拍板）；环境不可用
        （无头/会话异常）时回退 Qt 对话框。按钮本身已文件夹图标化
        （Automation flipbook 同款），行为不变。"""
        path = self._select_media_via_houdini()
        if path:
            self._load_media(path)
            return
        if not getattr(self, "_houdini_dialog_failed", False):
            return   # 用户取消，不弹 Qt 对话框
        ext_filter = "视频与静帧 ({})".format(" ".join(
            f"*{e}" for e in VIDEO_EXTENSIONS + SEQUENCE_EXTENSIONS))
        filepath, _ = QFileDialog.getOpenFileName(
            self, "选择视频或序列帧", "", ext_filter
        )
        if not filepath:
            return
        self._load_media(filepath)

    def _select_media_via_houdini(self):
        """Houdini 文件选择器选媒体（视频或静帧序列）。

        返回路径或 None；``_houdini_dialog_failed`` 标记环境不可用
        （ImportError/会话异常），与用户取消区分——取消不应再弹 Qt
        对话框。pattern 必须显式传 "*"：文档明确 pattern=None 会复用
        该文件类型上次使用的记忆值。
        """
        self._houdini_dialog_failed = False
        try:
            import hou
            path = hou.ui.selectFile(
                title="选择视频或序列帧",
                collapse_sequences=True,
                pattern="*",
            )
        except ImportError:
            self._houdini_dialog_failed = True
            return None
        except Exception as e:   # hou.Error 等：会话异常也走 Qt 回退
            logger.debug("hou.ui.selectFile failed: %s", e)
            self._houdini_dialog_failed = True
            return None
        return (path or "").strip() or None

    def _load_media(self, media_path: str):
        """加载视频或静帧序列：重置状态、按文件名填充输出目录并启动后台探测。

        浏览按钮、拖放（窗口级与 _VideoSourceGroup）和路径框手动加载
        共用此入口。转换进行中一律拒绝：重置状态会让面板与仍在写盘的
        旧转换互不相认（收尾弹窗/路径框指向不同目录），先完成或取消
        当前转换再换片。
        """
        if self._extract_worker is not None \
                and self._extract_worker.isRunning():
            self._status_label.setVisible(True)
            self._status_label.setText(
                "转换进行中，请先完成或取消当前转换再更换媒体")
            self._status_label.setStyleSheet(
                "color: {}; font-size: 12px;".format(_theme.color("WARNING_TEXT")))
            self._path_edit.setText(self._current_video_path)
            return
        self._reset_video_state()
        # Houdini 选择器/手输可能返回 $HIP 前缀形态：文件系统操作与探测/
        # 转换一律用展开后的真实路径，界面显示保留用户原文（$HIP 在
        # 换机/分享场景更有意义）
        expanded = expand_houdini_path(media_path)
        ext = os.path.splitext(expanded)[1].lower()
        if ext not in VIDEO_EXTENSIONS and ext not in SEQUENCE_EXTENSIONS:
            # 「浏览」的选择器 pattern="*" 允许选任意文件：非视频/序列
            # 一律红字拒绝（拖放与手输路径已有同款白名单），否则 .txt 等
            # 会被当单帧序列静默装载、到转换才报"ffmpeg 退出码非 0"
            self._status_label.setVisible(True)
            self._status_label.setText(
                "不支持的文件类型 {}（支持视频 {}；静帧序列 {}）".format(
                    ext or "（无扩展名）",
                    "、".join(VIDEO_EXTENSIONS),
                    "、".join(SEQUENCE_EXTENSIONS)))
            self._status_label.setStyleSheet(
                "color: {}; font-size: 12px;".format(_theme.color("ERROR_TEXT")))
            return
        if ext not in VIDEO_EXTENSIONS:
            # image2 demuxer 对输入路径同样按 printf 模板展开（与输出侧
            # 同罪，hffmpeg 实测：目录含字面 % 的序列 -i 直接报错，且
            # stderr 已 DEVNULL 用户只会看到误导性退出码文案）——序列/
            # 静帧输入路径禁 %。视频容器 demuxer 不做展开，% 无害不拦
            if "%" in expanded:
                self._status_label.setVisible(True)
                self._status_label.setText(
                    "序列/静帧路径不能包含 %（ffmpeg 会把整条输入路径当 "
                    "printf 模板二次解释），请更换目录或文件名后重试")
                self._status_label.setStyleSheet(
                    "color: {}; font-size: 12px;".format(_theme.color("ERROR_TEXT")))
                return
            self._load_still_sequence(expanded, display_path=media_path)
            return
        self._current_video_path = expanded
        self._video_info = None
        self._update_match_btn_state()
        self._path_edit.setText(media_path)  # textChanged: text==loaded → no-op
        self._set_default_output_dir(
            os.path.splitext(os.path.basename(expanded))[0])
        self._probe_video(expanded)

    def _load_still_sequence(self, path: str, display_path: str = None):
        """解析静帧（$F 模式或具体帧）并装载后台探测。

        ``path`` 是已展开的真实路径（_load_media 统一展开）；``display_path``
        是带 $HIP 等变量的原文，仅用于路径框显示。$F 模式枚举不到磁盘帧
        时状态栏红字反馈，面板保持未装载状态；无编号静帧（无数字后缀）
        走"具体文件直转"（in_pattern 空，单帧）。具体帧不做兄弟帧扩张
        ——整条序列的入口是浏览按钮的 Houdini 选择器折叠序列（2026-11
        用户拍板）。
        """
        basename = os.path.basename(path)
        spec = None
        if "$F" in basename:
            spec = parse_sequence_pattern(path)
            if spec is None:
                self._status_label.setVisible(True)
                self._status_label.setText(
                    "序列模式未匹配到磁盘帧文件（检查前缀与目录后重试）")
                self._status_label.setStyleSheet(
                    "color: {}; font-size: 12px;".format(_theme.color("ERROR_TEXT")))
                return
        info = VideoInfo(
            filepath=path,
            filename=basename,
            is_sequence=True,
            codec=os.path.splitext(path)[1].lstrip(".").lower(),
        )
        if spec is not None:
            info.in_pattern = spec.pattern
            info.in_start_number = spec.first_frame
            info.frame_numbers = spec.frame_numbers
            info.total_frames = len(spec.frame_numbers)
            stem = spec.stem
        else:
            info.total_frames = 1
            stem = os.path.splitext(basename)[0]
        self._current_video_path = path
        self._video_info = info
        self._update_match_btn_state()
        self._path_edit.setText(display_path or path)  # 显示保留 $HIP 原文
        self._set_default_output_dir(stem)
        self._probe_video(path, sequence_info=info)

    def _set_default_output_dir(self, media_name: str):
        """按媒体名填充输出目录默认值并刷新预览。"""
        # 文件名主干滤掉 $ 与 %：目录名随后会被 hou.text.expandString 二次
        # 展开（$F4 → 当前帧号），% 会与输出文件名的 printf 模板互相干扰
        # ——两者都合法于 Windows 文件名，用户视角完全无感知，但落盘目录
        # 与 vm_background 快照路径会永久失配
        media_name = re.sub(r"[$%]", "_", media_name)
        self._output_dir_edit.setText(f"$HIP/images/{media_name}/")
        self._update_output_preview()

    def _reset_video_state(self):
        """清空已加载的视频状态（路径框被手动清空时也走这里）。"""
        if self._extract_worker is not None \
                and self._extract_worker.isRunning():
            # 转换中拒绝重置（与 _load_media 的换片拒绝同语义）：ffmpeg
            # 仍在写盘，清掉 _current_video_path/_video_info、进度归零会
            # 让面板短暂显示与写盘进程互不相认的状态。恢复路径框文本，
            # 等 0.5s 内的下一次进度信号把进度条拉回
            if self._current_video_path:
                self._path_edit.setText(self._current_video_path)
            self._status_label.setVisible(True)
            self._status_label.setText(
                "转换进行中，请先完成或取消当前转换再更改路径")
            self._status_label.setStyleSheet(
                "color: {}; font-size: 12px;".format(_theme.color("WARNING_TEXT")))
            return
        if self._probe_worker is not None and self._probe_worker.isRunning():
            # 不取消会留下孤儿探测（串行跑完最长 450s 的子进程链），期间
            # 关窗还落入线程析构路径——取消并退休，迟到的结果由槽内
            # sender 过滤丢弃
            self._probe_worker.cancel()
            self._retire_worker(self._probe_worker)
            self._probe_worker = None
        self._current_video_path = ""
        self._video_info = None
        self._update_match_btn_state()
        self._status_label.setText("")
        self._status_label.setVisible(False)
        self._progress_bar.setValue(0)
        self._reset_info_labels()

    def _on_path_text_changed(self, text: str):
        """路径框即时编辑响应：手动清空 → 重置已加载状态。

        程序化 setText 在 _load_media 中先设好 _current_video_path，
        因此触发本槽时 text 总等于已加载路径，不会误清；程序化恢复
        （无效路径弹回）经 _restoring_path 抑制，见
        _on_path_editing_finished。
        """
        if self._restoring_path:
            return
        if not text.strip():
            self._reset_video_state()

    def _on_path_editing_finished(self):
        """路径框按 Enter / 失焦：有效媒体路径则加载，无效则恢复原值。

        静帧序列接受 $F 模式（如 $HIP/render/render.$F4.exr）或具体帧
        文件；视频仍要求扩展名与文件都真实存在。$HIP 等变量先展开再
        校验（文件系统判断只认真实路径），与已装载路径的相等守卫同样
        用展开后比对——否则 $HIP 形态每次失焦都会重新探测一遍。
        """
        text = self._path_edit.text().strip()
        if not text:
            return
        expanded = expand_houdini_path(text)
        if expanded == self._current_video_path:
            return
        ext = os.path.splitext(expanded)[1].lower()
        if ext in VIDEO_EXTENSIONS and os.path.isfile(expanded):
            self._load_media(text)
            return
        if ext in SEQUENCE_EXTENSIONS and (
                "$F" in os.path.basename(text) or os.path.isfile(expanded)):
            self._load_media(text)
            return
        # 恢复文本用抑制标志包住：setText("") 触发的 textChanged 会让
        # _on_path_text_changed 判空调 _reset_video_state，把下面这行
        # 红字提示在同一次操作里擦掉（未装载过媒体时 _current_video_path
        # 为空，恰是"空状态首输"这条最常见路径）
        self._restoring_path = True
        try:
            self._path_edit.setText(self._current_video_path)
        finally:
            self._restoring_path = False
        self._status_label.setVisible(True)
        self._status_label.setText(
            "路径无效或不是支持的视频/序列格式，已恢复")
        self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("ERROR_TEXT")))

    # ── 拖放（整窗接收；光标落在视频源分组框内时由分组框优先处理）──

    def dragEnterEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        if (_folder_from_mime(event.mimeData())
                or _media_path_from_mime(event.mimeData())):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        # dragEnter 接受后，dragMove 也须接受，drop 才会触发
        event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        folder = _folder_from_mime(event.mimeData())
        if folder:
            event.acceptProposedAction()
            self._on_folder_dropped(folder)
            return
        path = _media_path_from_mime(event.mimeData())
        if path:
            event.acceptProposedAction()
            self._load_media(path)

    def _on_folder_dropped(self, folder: str):
        """拖入文件夹：扫描第一层静帧序列并装载（2026-11 新增）。

        唯一序列直接装载；多条经 _pick_sequence_dialog 弹列表选择，
        取消不装载；一条都扫不到红字提示（文件夹入口只做序列，视频
        仍走文件拖入）。转换进行中拒绝——与 _load_media 换片拒绝同
        语义（重置会让面板与仍在写盘的旧转换互不相认）。
        """
        if self._extract_worker is not None \
                and self._extract_worker.isRunning():
            self._show_status_hint(
                "转换进行中，请先完成或取消当前转换再拖入文件夹")
            return
        patterns = scan_folder_sequences(folder)
        if not patterns:
            self._show_status_hint(
                "文件夹中未找到静帧序列（仅扫描第一层的 EXR/PNG/TIF "
                "编号序列，单帧文件不算；视频请直接拖入文件）：" + folder,
                _theme.color("ERROR"))
            return
        if len(patterns) == 1:
            self._load_media(patterns[0])
            return
        chosen = _pick_sequence_dialog(self, folder, patterns)
        if chosen:
            self._load_media(chosen)

    def _on_browse_output_dir(self):
        directory = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if directory:
            self._output_dir_edit.setText(directory)

    def _on_convert(self):
        # 防御：停止中按钮已禁用，正常不会走到这里；绝不覆盖仍在运行的
        # worker 引用（运行中的 QThread 失去引用会被 GC 析构，Qt6 下崩溃）
        if self._extract_worker is not None and self._extract_worker.isRunning():
            logger.debug("转换仍在进行，忽略本次开始请求")
            return

        if not self._current_video_path:
            dialogs.warn(self, "提示", "请先选择一个视频或序列文件。")
            return

        if not self._video_info:
            dialogs.warn(self, "提示", "视频信息尚未获取，请稍候。")
            return

        if self._video_info.total_frames <= 0:
            dialogs.warn(self, "提示", "无法获取视频帧数，请检查视频文件。")
            return

        from houtools.videoseq.ffmpeg import find_ffmpeg
        ffmpeg_path = find_ffmpeg()
        self._update_tools_info(ffmpeg_path)
        if not ffmpeg_path:
            dialogs.warn(
                self, "错误",
                "未找到 ffmpeg。\n"
                "可把 ffmpeg.exe 放到 HouTools 配置目录（HOUTOOLS_FFMPEG "
                "指向处，默认 Documents/HouTools）或加入系统 PATH；\n"
                "Houdini 自带的 $HFS/bin/hffmpeg 通常也可用。",
            )
            return

        # 解析输出目录（展开 Houdini 变量）
        raw_output_dir = self._output_dir_edit.text().strip()
        if not raw_output_dir:
            dialogs.warn(self, "提示", "请设置输出目录。")
            return

        try:
            import hou
            output_dir = hou.text.expandString(raw_output_dir)
        except ImportError:
            output_dir = raw_output_dir

        # image2 的 printf 模板作用于整条输出路径：目录里的 % 与前缀同罪
        # （prefix_error 拒前缀 % 的同一理由），ffmpeg 报 Invalid conversion
        # specifier 而 stderr 已弃 DEVNULL，用户只会看到一句退出码——展开
        # 后一次性拦下
        if "%" in output_dir:
            dialogs.warn(
                self, "输出目录不合法",
                f"输出目录不能包含 %（ffmpeg 会把整条输出路径当 printf "
                f"模板二次解释）：\n{output_dir}\n请更换输出目录后重试。",
            )
            return

        try:
            os.makedirs(output_dir, exist_ok=True)
        except OSError as e:
            dialogs.warn(
                self, "错误", f"无法创建输出目录:\n{output_dir}\n\n{e}")
            return

        # 序列缺口预检：ffmpeg image2 不做 glob，按 start_number 逐帧生成
        # 文件名，第一个缺帧处静默断流——提前告知而非事后困惑
        if self._video_info.is_sequence and self._video_info.frame_numbers:
            nums = self._video_info.frame_numbers
            expected = nums[-1] - nums[0] + 1
            missing = expected - len(nums)
            if missing > 0 and not dialogs.question(
                self, "序列存在缺帧",
                f"序列编号范围 {nums[0]}-{nums[-1]}（应有 {expected} 帧），"
                f"实际仅 {len(nums)} 帧，缺 {missing} 帧。\n"
                "转换会在第一个缺帧处停止，是否继续？",
            ):
                return

        quality = self._quality_spin.value()
        start_frame = self._start_frame_spin.value()
        padding = self._padding_spin.value()
        prefix = self._prefix_edit.text().strip() or "cam"

        # 前缀带路径分隔符/非法字符会把序列写出输出目录之外或产生
        # 无效文件名，直接拦截
        err = prefix_error(prefix)
        if err:
            dialogs.warn(self, "前缀不合法", f"{err}。\n请修改文件名前缀后重试。")
            return

        # 帧号位数超过帧号位宽：文件名位数不统一。起始与末帧都查——
        # start=1001、padding=4、总帧 9000+ 时末帧 10001 同样溢出 $F4
        total = self._video_info.total_frames
        end_frame = start_frame + max(1, total) - 1
        overflow = [n for n in (start_frame, end_frame)
                    if len(str(n)) > padding]
        if overflow:
            if not dialogs.question(
                self, "帧号位数不足",
                f"帧号 {overflow[0]} 共 {len(str(overflow[0]))} 位，"
                f"超过帧号位数 {padding}，输出文件名位数将不统一。\n"
                "是否继续？",
            ):
                return

        # 旧序列检查：同前缀+帧号+同扩展名的既有文件，弹窗二选一（2026-12
        # 用户定稿）：「替换」= 整个旧序列全部移除后再写新序列——不论帧号
        # 范围，新序列没覆盖到的旧帧（旧 1–100、新 10–20 的 1–9 与 21–100）
        # 同样清掉；只动同前缀序列文件，输出目录本身与其他序列不碰。
        # 「取消」= 不做任何处理，直接结束。
        # 移除仍走改名 .bak 让位而非直接删：ffmpeg 带 -y 逐帧覆盖，若
        # 转换中途被取消/失败，直接删掉的旧帧不可恢复——成功后才真正删
        # .bak，转换中途取消/失败原样改回（_on_extract_error）
        stale = self._find_stale_sequence_files(output_dir, prefix)
        self._stale_baks = []
        if stale:
            frame_nums = [num for _path, num in stale]
            # 范围分隔用 ~：帧号可为负，"-100–100" 里的负号与连接号难分
            if dialogs.choice(
                self, "输出目录已有旧序列",
                f"输出目录已有同前缀旧序列：帧号 {min(frame_nums)} ~ "
                f"{max(frame_nums)}，共 {len(stale)} 个文件。\n\n"
                "替换：整个旧序列全部移除（不论帧号范围，新序列未覆盖到"
                "的旧帧也一并移除），再写入新序列；目录下的其他序列不受"
                "影响\n"
                "取消：不做任何处理",
                ["替换", "取消"], primary=0,
            ) != 0:
                return
            move_failed = []
            for path, _num in stale:
                bak = path + ".bak"
                if os.path.exists(bak):
                    # 上次进程崩溃遗留的 .bak 是那轮旧序列的唯一副本：
                    # 无条件 os.replace 覆盖会把它永久丢掉。先按时间戳
                    # 改名保底（不进 _stale_baks，不参与还原/清理，留给
                    # 用户手动处置）。保底改名失败必须中止——继续执行
                    # 下面的 os.replace(path, bak) 会把这份唯一副本顶掉
                    # （keep 比 bak 长 15 字符，深层目录逼近 MAX_PATH 时
                    # 正是"保底失败、让位反而成功"的组合）
                    keep = "{}.{}".format(
                        bak, time.strftime("%Y%m%d%H%M%S"))
                    try:
                        os.replace(bak, keep)
                        logger.warning(
                            "发现上次崩溃遗留的旧序列备份，已改名保留: %s",
                            keep)
                    except OSError as e:
                        logger.warning(
                            "旧序列备份保底改名失败: %s -> %s: %s",
                            bak, keep, e)
                        move_failed.append(path)
                        continue
                try:
                    os.replace(path, bak)
                    self._stale_baks.append((bak, path))
                except OSError as e:
                    # 让位失败的文件没有备份：ffmpeg -y 会直接覆盖它。
                    # 旧版只记日志继续开工，取消/失败时这份旧帧不可恢复
                    # ——此处与保底失败同口径，中止整次转换
                    logger.warning("旧序列让位失败 %s: %s", path, e)
                    move_failed.append(path)
            if move_failed:
                self._restore_stale_baks()   # 已让位的文件原样还原
                dialogs.warn(
                    self, "旧序列让位失败",
                    "有 {} 个旧序列文件无法安全移开（无备份，继续转换会"
                    "被直接覆盖），已还原已让位的文件并中止转换：\n{}"
                    .format(len(move_failed),
                            "\n".join(move_failed[:8])
                            + ("\n…" if len(move_failed) > 8 else "")),
                )
                return

        # 保存转换上下文快照，供完成回调使用（完成后不读用户可能已改动
        # 的 UI）——相机一并入快照：转换耗时较长时用户可能已切换相机，
        # 背景路径要落在开工时选的那个上
        self._last_output_dir = raw_output_dir
        self._last_prefix = prefix
        self._last_padding = padding
        self._last_start_frame = start_frame
        self._last_quality = quality
        self._last_markers = self._marker_chk.isChecked()
        self._last_camera = self._camera_edit.text().strip()

        # 切换到转换中状态
        self._convert_btn.hide()
        self._cancel_btn.show()

        self._progress_bar.setMaximum(total)
        self._progress_bar.setValue(0)
        self._status_label.setVisible(True)
        self._status_label.setText(
            f"正在提取 {total} 帧 (质量: {quality}%, 起始帧: {start_frame})..."
        )
        self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("ACCENT")))

        self._extract_worker = _ExtractWorker(
            self._current_video_path, output_dir, ffmpeg_path,
            quality, start_frame, padding, prefix,
            video_info=self._video_info,
        )
        self._extract_worker.progress.connect(self._on_extract_progress)
        self._extract_worker.done.connect(self._on_extract_finished)
        self._extract_worker.error.connect(self._on_extract_error)
        # 模块级保引用（P0）：Reload 关窗路径会把本窗口 deleteLater，实例
        # 属性随之失去引用根，运行中的 QThread 被 GC 析构即 Qt6 qFatal。
        # 探测 worker 一直有这道防线，提取 worker 此前漏登记——Reload 遇上
        # 转换中且用户拒绝关闭时，窗口被删、线程唯一引用消失，Houdini 直接崩
        # 登记必须在 start() 之前：finished 只投递给发射时刻已存在的连接，
        # start 后才连的话，线程秒退（ffmpeg 路径失效等快速失败）会让
        # finished 已发过、后连的 discard lambda 永不触发，worker 永久
        # 滞留 _LIVE_WORKERS
        self._retire_worker(self._extract_worker)
        self._extract_worker.start()

    def _cleanup_stale_baks(self):
        """转换成功后删除 .bak 旧序列（让位时未删，成功才删）。"""
        for bak, _orig in getattr(self, "_stale_baks", []):
            try:
                os.remove(bak)
            except OSError as e:
                logger.warning("删除旧序列备份失败 %s: %s", bak, e)
        self._stale_baks = []

    def _restore_stale_baks(self):
        """转换中途取消/失败后把 .bak 改回原名（旧序列弹窗点「取消」不走
        这里——那是零改动直接结束）：旧帧是原始渲染资产，新帧可重跑
        再生——还原用 os.replace（同盘原子），未被新帧覆盖的旧帧不丢，
        已被覆盖的帧号恢复为旧内容，目录回到"转换前 + 新尾巴"状态。"""
        for bak, orig in getattr(self, "_stale_baks", []):
            try:
                if os.path.exists(bak):
                    os.replace(bak, orig)
            except OSError as e:
                logger.warning("旧序列还原失败 %s -> %s: %s", bak, orig, e)
        self._stale_baks = []

    def _on_cancel(self):
        extract_running = bool(
            self._extract_worker is not None
            and self._extract_worker.isRunning()
        )
        if extract_running:
            self._extract_worker.cancel()
        if self._probe_worker and self._probe_worker.isRunning():
            self._probe_worker.cancel()
        if not extract_running:
            # 无提取在跑（防御路径）：直接复位空闲
            self._reset_convert_ui()
            self._status_label.setVisible(True)
            self._status_label.setText("已取消")
            self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("ERROR_TEXT")))
            return
        # 「停止中」：不立即复位按钮（对齐 Automation 的停止语义）——
        # ffmpeg 收尾（terminate + 有界等待）需要时间，此刻二次 Start 会
        # 被旧 worker 迟到的收尾信号打翻状态；等 done/error 到达再复位
        self._convert_btn.setEnabled(False)
        self._cancel_btn.setText("停止中…")
        self._cancel_btn.setEnabled(False)
        self._status_label.setVisible(True)
        self._status_label.setText("停止中…（正在结束 ffmpeg）")
        self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("ERROR_TEXT")))

    # ── Probe Callbacks ──────────────────────────────────────────────

    def _probe_video(self, filepath, sequence_info=None):
        from houtools.videoseq.ffmpeg import find_ffmpeg
        ffmpeg_path = find_ffmpeg()
        self._update_tools_info(ffmpeg_path)
        if not ffmpeg_path:
            self._status_label.setVisible(True)
            self._status_label.setText("错误: 未找到 ffmpeg")
            self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("ERROR_TEXT")))
            return

        # 取消之前的探测任务：协作式置标志后不等待——探测线程阻塞在不可
        # 中断的子进程上（ffprobe 30s / ffmpeg 120s 超时），wait 白等；
        # 旧 worker 挂入保留列表防运行中被 GC 析构，迟到的信号由槽内
        # sender 过滤丢弃（当前有效 sender 已切换为新 worker）
        old = self._probe_worker
        if old is not None and old.isRunning():
            old.cancel()
            self._retire_worker(old)

        self._status_label.setVisible(True)
        self._status_label.setText("正在分析视频/序列信息...")
        self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("WARNING_TEXT")))

        self._probe_worker = _ProbeWorker(
            filepath, ffmpeg_path, sequence_info=sequence_info)
        self._probe_worker.info_ready.connect(self._on_probe_ready)
        self._probe_worker.error.connect(self._on_probe_error)
        # 创建现场即登记（start 之前）：此前只在取消/关窗路径挂入——若
        # 挂入时线程已结束，finished 已发过，discard lambda 永不触发，
        # worker 永久滞留 _LIVE_WORKERS
        self._retire_worker(self._probe_worker)
        self._probe_worker.start()

    def _on_probe_ready(self, info):
        # 迟到的旧探测（快速换片后）不应用：sender 已不是当前 worker，
        # 或探测结果不属于当前视频
        if self.sender() is not self._probe_worker:
            return
        if info.filepath != self._current_video_path:
            return
        self._video_info = info
        self._update_match_btn_state()

        self._info_labels["filename"].setText(info.filename)
        self._info_labels["resolution"].setText(
            f"{info.width} x {info.height}" if info.width else "-"
        )
        self._info_labels["fps"].setText(
            f"{info.fps:.3f}" if info.fps > 0 else "-"
        )
        self._info_labels["frames"].setText(
            str(info.total_frames) if info.total_frames > 0 else "-"
        )

        if info.duration > 0:
            h = int(info.duration // 3600)
            m = int((info.duration % 3600) // 60)
            s = info.duration % 60
            self._info_labels["duration"].setText(
                f"{h:02d}:{m:02d}:{s:06.3f}"
            )
        else:
            self._info_labels["duration"].setText("-")

        self._info_labels["codec"].setText(info.codec or "-")

        self._status_label.setVisible(True)
        self._status_label.setText("视频信息已获取")
        self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("SUCCESS_TEXT")))

    def _on_probe_error(self, error_msg):
        if self.sender() is not self._probe_worker:
            return  # 迟到的旧探测错误——丢弃
        self._status_label.setVisible(True)
        self._status_label.setText(f"分析失败: {error_msg}")
        self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("ERROR_TEXT")))
        logger.error("Video probe failed: %s", error_msg)

    # ── Extract Callbacks ────────────────────────────────────────────

    def _on_extract_progress(self, current, total):
        if self.sender() is not self._extract_worker:
            return  # 迟到的旧 worker 进度——丢弃
        self._progress_bar.setValue(current)
        self._status_label.setVisible(True)
        self._status_label.setText(
            f"正在提取: {current} / {total} 帧"
        )

    def _on_extract_finished(self, total_frames, output_dir):
        if self.sender() is not self._extract_worker:
            return  # 迟到的旧 worker 完成信号——丢弃
        self._reset_convert_ui()
        self._cleanup_stale_baks()   # 成功才真正删除让位的旧序列
        self._progress_bar.setValue(total_frames)
        self._status_label.setVisible(True)
        self._status_label.setText(
            f"转换完成！共提取 {total_frames} 帧"
        )
        self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("SUCCESS_TEXT")))

        # 若选择了相机，设置其 Background Image 参数（读开工快照：转换
        # 期间用户可能已切换相机，不能把上一轮的背景路径写到新选的相机
        # 上——与目录/前缀快照同一契约）
        # 越界水印帧（勾选时）：真帧范围前后各外扩一帧「序列外」横幅标记
        # ——属于序列产物本身，与是否选择相机无关。首末帧取本次实际写出
        # 帧号（成功路径 frames_done == 计划帧数），不用 UI 当前值——
        # 转换期间用户可能已改起始帧输入框，与目录/前缀快照同一契约
        start = getattr(self, "_last_start_frame", None)
        markers = bool(getattr(self, "_last_markers", False))
        first = last = None
        if start is not None:
            if markers:
                marker_failures = self._write_marker_frames(
                    output_dir, start, total_frames)
                if marker_failures:
                    self._show_status_hint(
                        "转换完成，但越界水印帧写入失败："
                        + "；".join(marker_failures))
                else:
                    self._status_label.setText(
                        "转换完成！共提取 {} 帧（含首尾越界水印帧）".format(
                            total_frames))
            first, last = marker_bounds(start, total_frames, markers)

        # 若选择了相机，设置其 Background Image 参数（读开工快照：转换
        # 期间用户可能已切换相机，不能把上一轮的背景路径写到新选的相机
        # 上——与目录/前缀快照同一契约）；clamp 范围含越界水印帧槽位
        cam_path = getattr(self, "_last_camera", "")
        if cam_path:
            self._set_camera_background(cam_path, output_dir, first, last)

        dialogs.info(
            self, "完成",
            f"成功提取 {total_frames} 帧序列图\n\n输出目录:\n{output_dir}",
        )

    def _write_marker_frames(self, output_dir, start_frame, total_frames):
        """转换成功后写首尾越界水印帧（勾选时，2026-12 用户选定风格 B）。

        槽位 = 真帧范围两端的（首-1 / 末+1，起始帧 0 时首侧不写），
        底图 = 相邻真帧重编码（JPG，质量与输出设置一致）。返回失败说明
        列表（空=全部成功）。装饰性步骤：失败不绑架转换结果，调用方
        黄字提示（与 vm_background 同口径）。
        """
        prefix = getattr(self, "_last_prefix", "cam")
        padding = getattr(self, "_last_padding", 4)
        quality = getattr(self, "_last_quality", 90)
        clamp_first, clamp_last, real_first, real_last, jobs = marker_plan(
            start_frame, total_frames)
        failures = []
        for slot, base_slot, is_start in jobs:
            slot_path = os.path.join(
                output_dir,
                "{}.{}.jpg".format(prefix, str(slot).zfill(padding)))
            try:
                base_path = os.path.join(
                    output_dir,
                    "{}.{}.jpg".format(prefix,
                                       str(base_slot).zfill(padding)))
                base = QImage(base_path)
                if base.isNull():
                    failures.append(
                        "{}（底图缺失或读取失败）".format(base_path))
                    continue
                marked = draw_marker_banners(
                    base.convertToFormat(QImage.Format_RGB32),
                    base_slot, real_first, real_last, is_start)
                if not marked.save(slot_path, "JPG", quality):
                    failures.append("{}（写出失败）".format(slot_path))
            except Exception as exc:   # 权限/盘符等 IO 异常同装饰性口径
                failures.append("{}（{}）".format(slot_path, exc))
        return failures

    def _set_camera_background(self, cam_path, output_dir,
                               first_frame=None, last_frame=None):
        """设置相机的 Background Image 参数并启用背景（vm_bgenable=1）"""
        try:
            import hou
            cam = hou.node(cam_path)
            if not cam:
                return

            prefix = getattr(self, "_last_prefix", "cam")
            padding = getattr(self, "_last_padding", 4)

            # 用开工时快照的原始目录文本构建路径——完成后用户可能已改动
            # UI 里的目录。目录部分经 expand_houdini_path 展开：$HIP 等
            # 变量落成绝对路径再填入（2026-11 用户指定，工程挪动后背景
            # 不悬空）；basename 原样保留，expandString 在这里只会把序列
            # 标记展开成当前帧号、把整条序列退化成单帧
            raw_dir = (getattr(self, "_last_output_dir", "")
                       or self._output_dir_edit.text().strip())
            if not raw_dir:
                return
            if not raw_dir.endswith("/"):
                raw_dir += "/"
            # basename 帧号走 padzero+clamp 表达式（2026-12 用户指定，
            # hython 实证逐帧求值）：`padzero(位数,clamp($F位数,首,末))`
            # ——播放条超出序列范围时背景钳在首/末帧而不是空白；位数沿用
            # 帧号位数，padzero 溢出不截断与 ffmpeg %04d 一致。范围未知
            # （快照缺失的异常路径）回退旧 $F<pad> 形态
            if (first_frame is not None and last_frame is not None
                    and last_frame >= first_frame):
                frame_part = "`padzero({pad},clamp($F{pad},{first},{last}))`".format(
                    pad=padding, first=first_frame, last=last_frame)
            else:
                frame_part = "$F{}".format(padding)
            bg_path = expand_houdini_path(
                f"{raw_dir}{prefix}.{frame_part}.jpg")

            # 设置 background 参数
            bg_parm = cam.parm("vm_background")
            if bg_parm:
                # 显式 follow_parm_reference=False：Parm.set 默认沿 channel
                # reference 链写穿到被引用参数头上（HOM 文档，同
                # hdrlight 赋灯手法）——复制相机带引用等场景必须直改本参数
                bg_parm.set(bg_path, follow_parm_reference=False)

            # 确保 vm_bgenable 为 1（启用背景图）
            use_bg_parm = cam.parm("vm_bgenable")
            if use_bg_parm:
                use_bg_parm.set(1, follow_parm_reference=False)

        except ImportError:
            logger.debug("hou unavailable, skip camera background (headless)")
        except Exception as exc:
            # 锁定参数/节点被删等：帧已经全部写完，装饰性步骤失败不能
            # 掀掉完成回调（异常穿出槽会让"完成"弹窗永远不出现）
            logger.warning("设置相机背景失败 %s: %s", cam_path, exc)
            self._status_label.setVisible(True)
            self._status_label.setText(f"帧已导出，但设置相机背景失败：{exc}")
            self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("WARNING_TEXT")))

    def _on_extract_error(self, error_msg):
        if self.sender() is not self._extract_worker:
            return  # 迟到的旧 worker 错误——丢弃
        self._reset_convert_ui()
        self._restore_stale_baks()   # 转换中途取消/失败：旧序列原样还原
        self._status_label.setVisible(True)
        if error_msg == "转换已取消":
            # 取消收尾：报告已写帧数与保留位置（帧数为 worker 内的快照）
            worker = self.sender()
            frames = getattr(worker, "frames_written", 0)
            if frames > 0:
                self._status_label.setText(
                    f"转换已取消（已写入 {frames} 帧，"
                    f"保留在 {worker.output_dir}）"
                )
            else:
                self._status_label.setText("转换已取消")
        else:
            self._status_label.setText(f"转换失败: {error_msg}")
            dialogs.warn(self, "错误", f"转换失败:\n{error_msg}")
        self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("ERROR_TEXT")))

    # ── Helpers ──────────────────────────────────────────────────────

    def _get_rfstart(self) -> int:
        """从 Houdini 的 $RFSTART 表达式获取默认起始帧号"""
        try:
            import hou
            val = hou.getenv("RFSTART")
            if val is not None and str(val).strip():
                return int(float(str(val)))
            val = hou.text.expandString("$RFSTART")
            if val and val != "$RFSTART":
                return int(float(val))
        except (ImportError, ValueError, TypeError, AttributeError) as exc:
            logger.debug("rfstart lookup failed, default 1001: %s", exc)
        return 1001

    def _find_scene_cameras(self) -> list:
        """查找当前场景中的所有相机节点（类型实例直查，O(相机数)）。

        原实现 allSubChildren() 递归展开 /obj 全部层级（含锁定 HDA、
        DOP 网络内部），大场景是几万到几十万次 HOM 往返，且发生在
        窗口构造期；instances() 与它语义一致（同为 name()=="cam" 的
        精确匹配），代价只随相机数增长。
        """
        try:
            import hou
            cam_type = hou.nodeType(hou.objNodeTypeCategory(), "cam")
            if cam_type is None:
                return []
            return [node.path() for node in cam_type.instances()]
        except Exception as exc:
            logger.debug("find scene cameras failed: %s", exc)
            return []

    def _auto_select_camera(self):
        """根据场景中的相机数量自动选择"""
        cameras = self._find_scene_cameras()
        if len(cameras) == 1:
            self._set_selected_camera(cameras[0])

    def _refresh_camera_selection(self):
        """窗口重开（showEvent）时从场景重读相机（2026-11 用户拍板）。

        单例窗口关闭只是隐藏：隐藏期间所选相机可能已被删除，残留路径
        会让"已选相机"显示失效节点（实测踩过）。规则：所选路径在场景
        中仍存在 → 保留（显式选择优先）并刷新分辨率行；已删除/为空 →
        清掉残留路径与分辨率行，再按"场景恰好一个相机自动选中"规则
        重选（与构建期 _auto_select_camera 同一规则）；0 个或多个相机
        时保持未选状态。
        """
        path = self._camera_edit.text().strip()
        if path:
            try:
                import hou
            except ImportError:
                hou = None
            if hou is not None and hou.node(path) is not None:
                self._refresh_camera_res()
                self._update_match_btn_state()
                return
            # 相机已被删除（或无 hou 会话）：清残留，走重选规则
            self._camera_edit.setText("")
            self._reset_res_row()
        self._auto_select_camera()
        self._update_match_btn_state()

    def _on_jump_to_camera(self):
        """跳转按钮：在网络编辑器中定位所选相机（houtools/ui/networknav
        的 jump_to_node，与 Automation 任务槽跳转同款实现）。"""
        node = self._selected_camera_node()
        if node is None:
            self._show_status_hint("尚未选择相机（点右侧「选」按钮选取）")
            return
        jump_to_node(node.path(), prefix="Video to Sequence")

    def _on_choose_camera(self):
        """选择按钮：Houdini 原生浮动操作员选择器选相机（2026-11 用户
        指定，取代旧 QInputDialog 下拉对话框）。

        过滤走原生 node_type_filter=ObjCamera（C++ 层只列 OBJ cam，
        与 _find_scene_cameras 的 "cam" instances() 同口径，SOP Camera
        等同名类型不放行）。原先的 Python custom_node_filter_callback
        会被选择器对树里的每个节点各调一次（官方文档措辞 "invoked for
        each node in the chooser dialog"），大场景几万次 HOM 往返 =
        打开选择器即卡几秒（2026-11 用户反馈），换原生枚举零回调。
        取消/清空不动任何状态。hou.ui.selectNode 在 multiple_select=
        False 时返回单个路径 str、取消/清空返回 None
        （houpythonportion/ui.py 实证，勿按 tuple 处理）。
        """
        try:
            import hou
        except ImportError:
            hou = None
        if hou is None or not hasattr(hou, "ui"):
            # ImportError=纯 python 无头；无 ui 属性=hython 等无 UI 会话
            # （hou.ui 模块只在 GUI 会话挂载，hasattr(hou, "ui") 才安全）
            self._show_status_hint(
                "Houdini 会话不可用，无法打开节点选择器", _theme.color("ERROR"))
            return
        # 能力探测双层兜底：hou.nodeTypeFilter / ObjCamera 任一缺失
        # （极端环境）退化为不过滤，选择器仍可用
        cam_filter = getattr(
            getattr(hou, "nodeTypeFilter", None), "ObjCamera", None)
        picked = hou.ui.selectNode(
            title="选择相机",
            initial_node=self._selected_camera_node(),
            node_type_filter=cam_filter,
        )
        if not picked:
            return   # 用户取消/清空
        node = hou.node(picked)
        if node is None:
            dialogs.warn(self, "提示", f"所选相机不存在：{picked}")
            return
        self._set_selected_camera(node.path())

    def _set_selected_camera(self, cam_path: str):
        """记录所选相机并同步分辨率显示（选择对话框/自动选择共用入口）。"""
        self._camera_edit.setText(cam_path)
        self._refresh_camera_res()
        self._update_match_btn_state()

    def _selected_camera_node(self):
        """当前所选相机节点；未选、场景中已不存在或无 hou 时返回 None。"""
        path = self._camera_edit.text().strip()
        if not path:
            return None
        try:
            import hou
        except ImportError:
            return None
        return hou.node(path)

    def _update_match_btn_state(self):
        """「匹配素材分辨率」可用态：已选相机且素材宽高就绪才可点。

        未选素材/相机时灰置（用户拍板，与分辨率行无相机灰置同约定）。
        相机路径在但节点已删的情形不做灰置判定（点击走"已不存在"提示
        兜底），刷新时机与分辨率行保持一致（选相机/探测完成/清空素材）。"""
        info = self._video_info
        has_media = info is not None and info.width > 0 and info.height > 0
        self._cam_match_btn.setEnabled(
            bool(self._camera_edit.text().strip()) and has_media)

    def _refresh_camera_res(self):
        """按所选相机刷新分辨率框（resx/resy）；无相机或参数缺失则禁用。"""
        cam = self._selected_camera_node()
        resx = cam.parm("resx") if cam is not None else None
        resy = cam.parm("resy") if cam is not None else None
        if resx is None or resy is None:
            self._reset_res_row()
            return
        self._res_w_edit.setText(str(resx.evalAsInt()))
        self._res_h_edit.setText(str(resy.evalAsInt()))
        self._res_w_edit.setEnabled(True)
        self._res_h_edit.setEnabled(True)
        self._res_preset_btn.setEnabled(True)
        self._res_apply_btn.setEnabled(True)

    def _reset_res_row(self):
        """分辨率行退回禁用空态（无相机/相机已删/参数缺失）。"""
        self._res_w_edit.setText("")
        self._res_h_edit.setText("")
        self._res_w_edit.setEnabled(False)
        self._res_h_edit.setEnabled(False)
        self._res_preset_btn.setEnabled(False)
        self._res_apply_btn.setEnabled(False)

    def _on_preset_resolution(self, width, height):
        """「预设」下拉点选：把常规分辨率填入宽/高两框（写回仍走「确定」）。"""
        self._res_w_edit.setText(str(width))
        self._res_h_edit.setText(str(height))

    def _on_apply_camera_res(self):
        """把两个分辨率框的值写回当前所选相机（resx/resy）。"""
        cam = self._selected_camera_node()
        if cam is None:
            if self._camera_edit.text().strip():
                dialogs.warn(self, "提示", "所选相机已不存在，请重新选择。")
            else:
                dialogs.warn(self, "提示", "请先选择相机。")
            return
        width = parse_dimension(self._res_w_edit.text())
        height = parse_dimension(self._res_h_edit.text())
        if width is None or height is None:
            dialogs.warn(
                self, "分辨率格式错误",
                "分辨率宽、高须为正整数，请检查后重试。",
            )
            return
        resx, resy = cam.parm("resx"), cam.parm("resy")
        if resx is None or resy is None:
            dialogs.warn(self, "错误", "所选相机没有 resx/resy 分辨率参数。")
            return
        import hou
        try:
            resx.set(width)
            resy.set(height)
        except hou.Error as e:
            # 放宽到 hou.Error：锁定参数（手动 Lock 或来自锁定 HDA 实例）
            # 抛的是 PermissionError——与 OperationFailed 是兄弟类，只捕后
            # 者会让异常穿出 Qt 槽、界面零反馈，用户误以为已生效
            logger.warning("设置相机分辨率失败 %s: %s", cam.path(), e)
            dialogs.warn(self, "错误", f"设置相机分辨率失败（参数被锁定？）:\n{e}")
            return
        self._res_w_edit.setText(str(width))
        self._res_h_edit.setText(str(height))
        self._status_label.setVisible(True)
        self._status_label.setText(
            f"已设置 {cam.path()} 分辨率为 {width}x{height}")
        self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("SUCCESS_TEXT")))

    def _on_match_source_resolution(self):
        """「匹配素材分辨率」：把所选相机分辨率直接设为当前素材的宽高。

        写回与分辨率行「确定」同款（resx/resy 直改 + hou.Error 兜住
        锁定参数）；成功后同步宽/高两框与状态栏。素材宽高取当前加载
        媒体的探测结果（信息面板宽/高同源）；未选相机/素材未加载/
        相机已删均走对话框提示，不打断操作。"""
        cam = self._selected_camera_node()
        if cam is None:
            if self._camera_edit.text().strip():
                dialogs.warn(self, "提示", "所选相机已不存在，请重新选择。")
            else:
                dialogs.warn(self, "提示", "请先选择相机。")
            return
        info = self._video_info
        if info is None or info.width <= 0 or info.height <= 0:
            dialogs.warn(
                self, "提示",
                "尚未获取到素材分辨率：请先加载视频/序列素材"
                "（探测完成后信息面板会显示宽高）。",
            )
            return
        resx, resy = cam.parm("resx"), cam.parm("resy")
        if resx is None or resy is None:
            dialogs.warn(self, "错误", "所选相机没有 resx/resy 分辨率参数。")
            return
        width, height = int(info.width), int(info.height)
        import hou
        try:
            resx.set(width)
            resy.set(height)
        except hou.Error as e:
            # 放宽到 hou.Error（同 _on_apply_camera_res）：锁定参数抛的
            # PermissionError 与 OperationFailed 是兄弟类，只捕后者会让
            # 异常穿出 Qt 槽、界面零反馈，用户误以为已生效
            logger.warning("匹配素材分辨率失败 %s: %s", cam.path(), e)
            dialogs.warn(self, "错误", f"设置相机分辨率失败（参数被锁定？）:\n{e}")
            return
        self._res_w_edit.setText(str(width))
        self._res_h_edit.setText(str(height))
        self._status_label.setVisible(True)
        self._status_label.setText(
            f"已把 {cam.path()} 分辨率匹配为素材 {width}x{height}")
        self._status_label.setStyleSheet("color: {}; font-size: 12px;".format(_theme.color("SUCCESS_TEXT")))

    def _reset_info_labels(self):
        for lbl in self._info_labels.values():
            lbl.setText("-")

    def _reset_convert_ui(self):
        """转换相关控件复位为空闲态（完成/失败/取消收尾共用）。"""
        self._convert_btn.setEnabled(True)
        self._convert_btn.show()
        self._cancel_btn.setEnabled(True)
        self._cancel_btn.setText("取消")
        self._cancel_btn.hide()

    @staticmethod
    def _find_stale_sequence_files(output_dir, prefix):
        """列出输出目录中与本次输出同模式的既有序列文件：[(路径, 帧号)]。

        帧号不限位数且可为负——位数设置不同的同前缀序列、负帧起始的
        旧序列同样算旧序列（漏掉负编号旧帧的话，下一次替换时它们既
        不会被让位、还会挡住负起始帧的收尾改名）。帧号只供弹窗展示
        范围；让位/清理不看范围（「替换」= 整个旧序列全清）。"""
        pat = re.compile(re.escape(prefix) + r"\.(-?\d+)\.jpg$")
        try:
            names = os.listdir(output_dir)
        except OSError as e:
            logger.debug("扫描输出目录失败 %s: %s", output_dir, e)
            return []
        found = []
        for n in names:
            m = pat.fullmatch(n)
            if m and os.path.isfile(os.path.join(output_dir, n)):
                found.append((os.path.join(output_dir, n), int(m.group(1))))
        return found

    def _retire_worker(self, worker):
        """给仍在运行的旧 worker 保引用，直到其线程真正退出。

        引用一旦无人持有，Python 回收会析构运行中的 QThread（Qt6 下
        qFatal 崩溃）。保留集合在模块级（_LIVE_WORKERS）：Reload 关闭
        路径会把本窗口 deleteLater，实例属性保不住引用——必须活过
        Reload。worker 的内建 finished 到达后自动移出保留集合。
        """
        if worker is None or worker in _LIVE_WORKERS:
            return
        _LIVE_WORKERS.add(worker)
        worker.finished.connect(
            lambda w=worker: _LIVE_WORKERS.discard(w))

    # ── Lifecycle ────────────────────────────────────────────────────

    def is_close_deferred(self):
        """window_manager.close_all 用：closeEvent 是否被推迟。

        转换进行中一律算延迟关闭——无论用户已确认取消（_pending_close）
        还是刚在 Reload 的 close_all 里被关闭（尚未走确认流程）。close_all
        对返回 True 的窗口移入 _closing 持引用、不做 deleteLater：本窗口
        是提取线程唯一的 Python 引用，删了它运行中的 QThread 会被 GC 析构
        （Qt6 qFatal，Houdini 直接崩）。
        """
        if bool(getattr(self, "_pending_close", False)):
            return True
        worker = getattr(self, "_extract_worker", None)
        return bool(worker is not None and worker.isRunning())

    def showEvent(self, event):  # noqa: N802 — Qt 命名约定
        # 重开窗口即撤销"取消并关闭"的决定（转换在进入 pending 时已请求
        # 取消）：清推迟标记、停轮询，窗口保持打开
        if getattr(self, "_pending_close", False):
            self._pending_close = False
            if self._close_poll is not None:
                self._close_poll.stop()
        # 单例窗口关闭只是隐藏：重开必须从场景重读相机——所选相机在
        # 隐藏期间可能已被删除（残留路径不能带进新会话），分辨率也可能
        # 已在 Houdini 里被改（只在选择相机时刷新会一直显示旧值，实测）
        self._refresh_camera_selection()
        # 上次会话遗留的状态提示（如"已设置 … 分辨率"）不带到重开后的面板
        self._status_label.setVisible(False)
        self._status_label.setText("")
        super().showEvent(event)

    def closeEvent(self, event):  # noqa: N802 — Qt 命名约定
        # Reload 的 close_all 触发的关闭不弹确认（模态框会卡住 reload，
        # 交互上也是错的）：直接取消转换走延迟关闭，is_close_deferred 让
        # close_all 持引用不删窗口
        from houtools.ui import window_manager as _wm
        reload_closing = bool(getattr(_wm, "_closing_all", False))
        if self._probe_worker and self._probe_worker.isRunning():
            # 置取消但不等待：探测线程阻塞在不可中断的子进程上，wait 必然
            # 白等（最长可达 ffprobe 30s + ffmpeg 计数 300s）；其迟到信号
            # 由槽内 sender 过滤或随窗口销毁被 Qt 丢弃。retire 进模块级
            # 集合：窗口随后被 Reload 的 close_all deleteLater，运行中的
            # 探测线程只靠它保引用，漏掉必被 GC 析构（Qt6 qFatal）
            self._probe_worker.cancel()
            self._retire_worker(self._probe_worker)
        if self._extract_worker and self._extract_worker.isRunning():
            if self._pending_close:
                # 已处于延迟关闭中（隐藏窗口再被 close_all 触发）：
                # 不重复弹确认，维持推迟
                event.ignore()
                return
            if not reload_closing and not dialogs.question(
                self, "转换进行中",
                "视频转换仍在进行，取消并关闭窗口？",
            ):
                event.ignore()
                return
            # 非阻塞关闭:取消后先隐藏窗口,QTimer 轮询线程退出再真正关 ——
            # 直接 wait() 会卡 UI,线程对象也不能先于运行中的线程销毁
            self._extract_worker.cancel()
            self._pending_close = True
            self.hide()
            event.ignore()
            if self._close_poll is None:
                self._close_poll = QTimer(self)
                self._close_poll.timeout.connect(self._poll_worker_done)
            self._close_poll.start(200)
            return
        super().closeEvent(event)

    def _poll_worker_done(self):
        """转换线程退出后完成延迟关闭。"""
        if self._extract_worker is not None and self._extract_worker.isRunning():
            return
        if getattr(self, "_pending_close", False):
            self._pending_close = False
            if self._close_poll is not None:
                self._close_poll.stop()
            self.close()
            # 延迟关闭的窗口必须自删：window_manager.close_all 对声明了
            # is_close_deferred 的窗口移入 _closing 持引用、不再兜底
            # deleteLater（防 GC 析构运行中的 QThread），收尾在这里销毁
            self.deleteLater()


# ─── Entry Point ─────────────────────────────────────────────────────

def run(kwargs=None):
    """工具入口函数（由 shelf 调用；kwargs 为 Houdini 传入的上下文，允许无参调用）"""
    show_video_to_sequence_window()
