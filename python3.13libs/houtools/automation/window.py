"""
Automation — 主界面（Python Panel 部件）
==========================================
以 .pypanel 载入 Houdini 面板体系（默认由菜单在浮动面板中打开）。
网络编辑器的节点拖放可直落入参数路径框——Houdini 面板体系内走原生
投递，不会像独立 QDialog 那样把待定工具快捷方式泄漏到 3D 视窗。
提供任务槽列表编辑、持久化保存、ExecutionEngine 集成。
"""

import functools
import os
import re
import subprocess
import sys
import threading
import weakref
from datetime import datetime
from pathlib import Path

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QComboBox,
    QLineEdit, QStackedWidget, QCheckBox, QWidget, QScrollArea, QSizePolicy,
    QGraphicsDropShadowEffect, QApplication, QMenu, QFrame, QFileDialog,
)
from PySide6.QtCore import Qt, Signal, QPoint, QSize, QRect, QRectF, QEvent, QTimer, QObject
from PySide6.QtGui import (
    QColor, QIcon, QKeySequence, QShortcut, QPainter, QPixmap, QPalette,
    QLinearGradient,
)

try:
    from PySide6 import QtSvg
except ImportError:  # QtSvg 缺失时跳转按钮回退文字箭头（正常环境都有）
    QtSvg = None

from houtools.automation.data_manager import (
    AutomationDataManager,
    ConfigConflictError,
)
from houtools.automation import app_settings as aps
from houtools.automation import path_tracker
from houtools.automation import external_run as ext
from houtools.automation.task_types import (
    TaskItem,
    TaskType,
    ButtonClickParams,
    FlipbookParams,
    HomeAssistantParams,
    OpenDWParams,
    ExternalRunParams,
    as_bool,
    normalize_mode,
    mode_label,
    MODE_LABELS,
)
from houtools.automation.execution_engine import (
    ExecutionEngine,
    _mask_webhook_url,
)
from houtools.automation.styles import STYLE_SHEET, build_style_sheet

from houtools.core.constants import PROJECT_ROOT
from houtools.dev import status
from houtools.core.log import get_logger
from houtools.ui import dialogs, qss, theme
from houtools.ui import fonts as tool_fonts
from houtools.ui.components import set_field_invalid
from houtools.ui.icons import svg_icon
from houtools.ui.networknav import (
    frame_node as _networknav_frame,
    jump_to_node as _networknav_jump,
)
logger = get_logger("automation.window")


# ── 配置下拉图标(SVG,绝对路径避开 Houdini CWD 不可靠) ──────────
# 蓝色圆 + 下箭头 SVG,放在 ``python3.13libs/houtools/icons/``。
# 用 ``__file__`` 解析绝对路径后注入到 combo-level stylesheet,
# 不在 styles.py 写死(Houdini 启动 CWD 不固定,相对路径会失效)。
_MA_ICONS_DIR = Path(__file__).resolve().parent.parent / "icons"
_ICON_DROP_DOWN = _MA_ICONS_DIR / "chevron_down.svg"
_CONFIG_COMBO_ICON_STYLE = f"""
QComboBox#configCombo::down-arrow {{
    image: url("{_ICON_DROP_DOWN.as_posix()}");
    width: 16px; height: 16px;
    margin-right: 4px;
}}
"""

_TOOLBAR_BTN_STYLE = (
    "QPushButton {{ background-color: {ink}; color: {text};"
    " border: 1px solid {line}; padding: 6px 16px;"
    " border-radius: 4px; font-size: 13px; }}"
    "QPushButton:hover {{ background-color: {hover};"
    " border-color: {line_strong}; }}"
    "QPushButton:pressed {{ background-color: {pressed}; }}"
).format(ink=theme.color("INK_850"), text=theme.color("TEXT"),
         line=theme.color("LINE"), hover=theme.color("INK_800"),
         line_strong=theme.color("LINE_STRONG"),
         pressed=theme.color("INK_900"))

# 删除配置按钮：破坏性动作走动作面（深砖底 + 冰蓝字；悬停品牌橙描边）
_DELETE_BTN_STYLE = (
    "QPushButton {{ background-color: {ink}; color: {text};"
    " border: 1px solid {line}; padding: 6px 16px;"
    " border-radius: 4px; font-size: 13px; }}"
    "QPushButton:hover {{ background-color: {hover};"
    " border: 1px solid {accent}; }}"
    "QPushButton:pressed {{ background-color: {action};"
    " color: {on_action}; }}"
).format(ink=theme.color("INK_850"), text=theme.color("TEXT"),
         line=theme.color("LINE"), hover=theme.color("INK_800"),
         accent=theme.color("ACCENT"),
         action=theme.color("ACCENT_FILL"),
         on_action=theme.color("ON_ACCENT"))

# 数量行的 + / - 按钮:同工具栏按钮底色但更紧凑(固定 32x26,内容居中)
_SLOT_OP_BTN_STYLE = (
    "QPushButton {{ background-color: {ink}; color: {text};"
    " border: 1px solid {line}; padding: 0;"
    " border-radius: 4px; font-size: 15px; font-weight: 600; }}"
    "QPushButton:hover {{ background-color: {hover}; }}"
    "QPushButton:pressed {{ background-color: {pressed}; }}"
).format(ink=theme.color("INK_850"), text=theme.color("TEXT"),
         line=theme.color("LINE"), hover=theme.color("INK_800"),
         pressed=theme.color("INK_900"))

# 任务槽里的 22×22 图标按钮(文件夹 / 跳转)的内联样式。min-height / min-width
# 必须显式归零:qss.py 给 QPushButton 的 ``min-height: 28px`` 是控件级最小
# 高度,会越过 ``setFixedSize(22, 22)`` 把 minimumSize 抬到 28——min > max
# 时最小值胜出,按钮实际是 22×28、在行内比相邻输入框的中线低 3px
# (2026-12 离屏实测,与跨应用执行两行的裁切同一个根因)。
_SLOT_ICON_BTN_STYLE = (
    "QPushButton { border: none; padding: 0px; background: transparent;"
    " min-height: 0px; min-width: 0px; }"
    "QPushButton:hover { background: rgba(255,255,255,0.15); border-radius: 3px; }"
)


# ── Windows 文件名保留名(用于 _get_save_target_name 拒绝) ─────────
# 含 ``CON`` / ``PRN`` / ``AUX`` / ``NUL`` / ``COM1-9`` / ``LPT1-9``,
# 大小写不敏感(``text.upper() in _WINDOWS_RESERVED`` 比较)。
_WINDOWS_RESERVED = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


# 任务类型下拉里「打开DW」/「跨应用执行」的索引（与 ``_create_slot_widget``
# 的 combo.addItems / stacked 页序同步）。字段级红框只评估这两种类型的槽：
# 打开DW 检测应用级配置里的软件路径，跨应用执行检测三个字段
_OPEN_DW_IDX = 3
_EXTERNAL_RUN_IDX = 4


def _sanitize_config_name(text) -> str | None:
    """净化配置文件名 basename;非法返回 ``None``。

    规则(供"新建配置"对话框与 ``_get_save_target_name`` 共用):
      - 空 / 全空白 → ``None``
      - 末尾 ``.json`` → 剥后缀(容错用户带后缀输入)
      - 含 ``/`` 或 ``\\`` → ``None``(拒绝路径分隔符,避免破坏目录结构)
      - Windows 保留名(``CON``/``PRN``/``AUX``/``NUL``/``COM1-9``/``LPT1-9``,
        大小写不敏感)→ ``None``
      - Windows 文件名非法字符(``<>:"|?*``)与控制符 → ``None``(``:``
        会写成 NTFS 备用数据流,配置"消失";其余报错晚且晦涩)
      - NUL 字节 ``\x00`` → ``None``
      - 纯点号(全部由 ``.`` 组成)→ ``None``
    """
    text = (text or "").strip()
    if not text:
        return None
    if text.endswith(".json"):
        text = text[:-5].strip()
    if not text:
        return None
    # 安全检查:拒绝路径分隔符(防 ``../`` 或 ``C:\evil`` 等)
    if "/" in text or "\\" in text:
        return None
    # 拒绝 Windows 保留名(大小写不敏感)——含"保留名+扩展名"形态
    # (nul.txt 在经典 Win32 命名空间同样解析为 NUL 设备)
    if text.upper() in _WINDOWS_RESERVED:
        return None
    if text.split(".", 1)[0].upper() in _WINDOWS_RESERVED:
        return None
    # 拒绝 Windows 文件名非法字符与控制符(\x00 已含在控制符段里)
    if re.search(r'[<>:"|?*\x00-\x1f]', text):
        return None
    # 拒绝纯点号(全部由 ``.`` 组成)
    if text.replace(".", "") == "":
        return None
    return text


# ── 日志 Tee 流 ─────────────────────────────────────────────

class _LogTee:
    """同时写入原始 stdout/stderr 和日志文件的 tee 流。

    用于执行期间捕获所有 print() 输出到日志文件。``owner`` 记录安装该
    tee 的窗口实例：stdout 重定向是进程级单槽，多面板并存时（复制停靠
    页签等可造出第二个 Automation 面板）没有属主就无法区分"自己的 tee"
    与"别人的 tee"——收尾会互踩（W1 收尾顶掉 W2 的、W2 开工剥掉 W1 的）。
    """

    def __init__(self, original, log_fn, owner=None):
        self._original = original
        self._log_fn = log_fn
        self._owner = owner

    def write(self, text):
        self._original.write(text)
        if text.strip():
            self._log_fn(text.rstrip("\n"))

    def flush(self):
        self._original.flush()

    def __getattr__(self, name):
        # 替换 sys.stdout/stderr 后，第三方库可能访问 fileno/isatty/
        # encoding 等完整流协议成员——全部转发给原始流（write/flush/
        # _original/_log_fn 是实例属性，不会走到这里）
        if name.startswith("__"):
            raise AttributeError(name)
        try:
            original = object.__getattribute__(self, "_original")
        except AttributeError:
            raise AttributeError(name) from None
        return getattr(original, name)


def _strip_owned_tees(stream, owner):
    """从重定向链的**任意位置**摘掉 owner 的（及无属主的遗留）tee 层。

    只剥栈顶的旧写法有个漏网交错：W1、W2 都开着日志同时执行时，W2 的
    tee 叠在 W1 之上，W1 先收尾只能跳过（顶层不是自己的），其 tee 永久
    埋在链里；W2 收尾还原自己捕获的 _original 恰是 W1 的 tee，反而把它
    顶回栈顶——此后全进程 print 都过一层惰性 tee（_log_active 已关，
    无害直通），直到 W1 面板销毁才被 destroyed 钩子摘掉。改为沿
    _original 链 splice：prev._original 跳过被摘层，别的存活面板正在用
    的层原样保留。返回新的流头（顶层非自家层时与入参相同，调用方原样
    赋回 sys.stdout/stderr 即可）。幂等：链上没有可摘层时原样返回。
    """
    head = stream
    prev = None
    cur = stream
    while isinstance(cur, _LogTee):
        nxt = cur._original
        if cur._owner is None or cur._owner is owner:
            if prev is None:
                head = nxt
            else:
                prev._original = nxt
        else:
            prev = cur
        cur = nxt
    return head


def _force_restore_stdout(owner=None):
    """模块级兜底：摘掉还挂在 sys.stdout/stderr 上的本属主 _LogTee
    （沿链任意位置，含无属主的遗留 tee）。

    面板在执行中被销毁时（pane 可关、收不到 closeEvent），实例的
    _restore_stdout 不可达，进程级重定向会一直挂着——此后全 Houdini
    的 print 都写进已销毁面板的日志。挂在面板 destroyed 信号上调用
    （连普通函数按直连处理，销毁时必触发，信号会把濒死的窗口对象作为
    owner 传入）。别的存活面板正在用的 tee 不能动。
    """
    sys.stdout = _strip_owned_tees(sys.stdout, owner)
    sys.stderr = _strip_owned_tees(sys.stderr, owner)


def _cancel_engine_on_destroy(owner=None):
    """模块级兜底：面板被直接销毁（pane 关闭收不到 closeEvent）时请求
    取消执行中的引擎。

    closeEvent 路径已调用 engine.cancel()，但 destroyed 信号此前只恢复
    stdout——引擎由 _LIVE_ENGINES 持引用不会随面板销毁而停止，剩余队列
    （按钮点击/Webhook/DW）会在无界面的情况下继续执行且无法再从 UI 取
    消。这里只碰 owner._engine（destroyed 时 Python 属性仍可读），不触
    摸任何已销毁的控件；取消仍是协作式的（在途任务收尾后才停），但对
    后续任务生效。
    """
    try:
        engine = getattr(owner, "_engine", None)
    except Exception:
        return
    if engine is not None:
        try:
            engine.cancel()
        except RuntimeError:
            logger.debug("cancel engine on destroy failed: engine deleted")


# ── 运行中引擎留痕 ───────────────────────────────────────────

# 执行中的引擎统一在此持有引用，线程 run() 返回(finished 信号)后才释放。
# 引擎无 Qt parent，若窗口销毁/字段置空后成为唯一引用之外的孤儿，GC 可能
# 销毁一个仍在运行的 QThread（"QThread: Destroyed while thread is still
# running"，可致崩溃）。取消后引擎会一直挂在 _run_deferred 的等待里直到
# 主线程空闲，这段时间必须留引用。
#
# NameError 守卫：本模块会被 Reload Modules 重载，模块体重跑会把绑定
# 换成新空列表、让旧列表失去引用根（运行中引擎随之可被 GC 析构）。
# reload 在同一 module dict 里执行、已有名字可见，守卫让重载后沿用旧列表。
try:
    _LIVE_ENGINES
except NameError:
    _LIVE_ENGINES: list["ExecutionEngine"] = []


def _release_engine(engine: "ExecutionEngine"):
    """线程真正结束后移除留痕。挂在 QThread.finished 上，不依赖窗口存活。"""
    try:
        _LIVE_ENGINES.remove(engine)
    except ValueError:
        logger.debug("engine %r not in _LIVE_ENGINES (already released)",
                     engine)


# 任务槽小图标缓存（jump/folder）：每个任务槽重建图标 = 重复读盘 +
# QSvgRenderer 解析 + 光栅化，100 槽配置每次 _load_data/切配置付 100 倍
# 代价。纯渲染缓存，Reload 后重建一次即可，无需 NameError 守卫。
_SLOT_ICON_CACHE: dict = {}


def _jump_icon_cached():
    """跳转按钮图标（构建一次，复用）。"""
    if "jump" not in _SLOT_ICON_CACHE:
        _SLOT_ICON_CACHE["jump"] = _render_jump_icon()
    return _SLOT_ICON_CACHE["jump"]


def _folder_icon_cached() -> QIcon | None:
    """打开文件夹按钮图标（构建一次，复用）。

    经 ui.icons.svg_icon（QSvgRenderer 离屏渲染，**不依赖 Qt 的 svg icon
    插件**）：本文件 _render_jump_icon 的 docstring 已认定该插件不可靠，
    同窗口两枚 SVG 图标必须走同一套机制——QIcon(path) 在插件缺失时无声
    空白，svg_icon 渲染失败返回 None，调用方按 jump 图标同款回退。
    """
    if "folder" not in _SLOT_ICON_CACHE:
        _SLOT_ICON_CACHE["folder"] = svg_icon("folder.svg")
    return _SLOT_ICON_CACHE["folder"]


def _render_jump_icon() -> QIcon | None:
    """任务槽跳转按钮图标：官方 ``BUTTONS/jump.svg``（弧形箭头）。

    素材取自 Houdini 自带 ``$HFS/houdini/config/Icons/icons.zip``，与参数
    面板官方跳转按钮同源。经 QSvgRenderer 离屏渲染成 16/32 两档位图组装
    QIcon（不依赖 Qt 的 svg icon 插件，32 档供 2x DPR 取用）；QtSvg 缺失
    或 SVG 损坏时返回 None，按钮回退文字箭头。
    """
    if QtSvg is None:
        return None
    svg_path = Path(__file__).resolve().parent.parent / "icons" / "jump.svg"
    renderer = QtSvg.QSvgRenderer(str(svg_path))
    if not renderer.isValid():
        logger.warning("jump.svg 无法渲染: %s", svg_path)
        return None
    icon = QIcon()
    for size in (16, 32):
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
        icon.addPixmap(pm)
    return icon


# ── Parm Path 编解码 ──────────────────────────────────────────

def _split_parm_path(parm_path: str) -> tuple[str, str]:
    """把 UI 里的参数路径(如 ``/obj/foo/aa/execute``)拆成 ``(node_path, parm_name)``。

    数据模型 ``ButtonClickParams`` 仍是 ``node_path`` + ``parm_name`` 两个
    字段(向后兼容 JSON),UI 层合并显示为单个 parmPath 输入框。本函数是
    合并显示到持久化的拆分半边。

    拆分规则:按最后一个 ``/`` 切,前面是节点路径,后面是参数名。
    边界:
    - 空字符串 → ``("", "")``
    - 无 ``/``(纯参数名)→ ``(原字符串, "")``
    - 末尾 ``/``(如 ``/obj/foo/``)→ ``("/obj/foo", "")``
    """
    # 先剥掉可能粘贴进来的 ``hou.parm('...')`` wrapper(与拖入路径框的
    # 解析同源),否则表达式里的 ``/`` 会把引号碎片当成节点路径
    parm_path = _extract_parm_path(parm_path)
    parm_path = parm_path.strip()
    if not parm_path:
        return "", ""
    if "/" not in parm_path:
        return parm_path, ""
    node_path, parm_name = parm_path.rsplit("/", 1)
    return node_path, parm_name


def _combine_parm_path(node_path: str, parm_name: str) -> str:
    """把 ``(node_path, parm_name)`` 拼回 UI 用的参数路径。逆运算见 ``_split_parm_path``。

    - 两边都非空 → ``f"{node_path}/{parm_name}"``
    - 一边空 → 直接返回另一边(避免多余 ``/``)
    - 都空 → 空串
    """
    if node_path and parm_name:
        return f"{node_path}/{parm_name}"
    return node_path or parm_name


def _fill_external_configs(cfg_combo, hip_path: str, preferred: str = "") -> None:
    """按**外部工程**路径刷新配置文件下拉（纯读盘、不创建目录）。

    工程路径的值稳定时刷新（回车/失焦/浏览选完/停手 600ms，见
    ``AutomationWindow._settle_external_slot``——不挂在 textChanged 上
    逐键枚举）。默认选中顺序 = 当前仍有效的选择 → 该工程自己的
    「上次使用配置」标记 → 字典序第一项。标记在 ``HouTools_cfg/`` 顶层，
    不会被 ``list_configs`` 枚举进下拉（与本机标记同一套防污染约定）。

    ``blockSignals`` 包住 clear/addItems：程序化重建下拉不是用户编辑，
    不能触发 ``_mark_dirty`` 把「改动即存」提前点燃。
    """
    names = AutomationDataManager.list_configs_for_hip(hip_path)
    last = AutomationDataManager.load_last_config_for_hip(hip_path) or ""
    if preferred and preferred in names:
        target = preferred
    elif last and last in names:
        target = last
    else:
        target = names[0] if names else ""
    cfg_combo.blockSignals(True)
    try:
        cfg_combo.clear()
        cfg_combo.addItems(names)
        if target:
            cfg_combo.setCurrentText(target)
    finally:
        cfg_combo.blockSignals(False)


# 匹配 ``hou.parm('...')`` 表达式(拖到 Python shell 的格式),DOTALL 容许多行。
# 单/双引号都接受,前后空白容错。
_PARM_PATH_RE = re.compile(
    r"""^\s*hou\s*\.\s*parm\s*\(\s*['"](.+?)['"]\s*\)\s*$""",
    re.DOTALL,
)


def _extract_parm_path(text: str) -> str:
    """从拖入的 Houdini 表达式文本里提取 parm 路径。

    Houdini 参数面板拖到 Python shell 会产生 ``hou.parm('/obj/foo/parm')``
    表达式;本函数把这种 wrapper 剥掉,只留纯路径。也接受纯路径输入(节点面板
    拖出可能只有 ``/obj/foo``)和空文本。

    返回:
    - ``hou.parm('/obj/foo/parm')`` → ``/obj/foo/parm``
    - ``hou.parm("/obj/foo/parm")`` → ``/obj/foo/parm``(双引号)
    - ``  hou.parm('/obj/foo/parm')  `` → ``/obj/foo/parm``(前后空白)
    - ``/obj/foo``(纯文本)→ 原样返回
    - ``""`` / 纯空白 → ``""``
    - 解析失败(不匹配且非纯路径)→ 原样返回(让 UI 显示,让用户修正)
    """
    text = text.strip()
    if not text:
        return ""
    m = _PARM_PATH_RE.match(text)
    if m:
        return m.group(1)
    return text


# ── Python Panel 接入 ────────────────────────────────────────

INTERFACE_NAME = "Automation"
"""Automation.pypanel 中 <interface name> 的名字。"""


def create_panel_widget(parent=None):
    """创建 Python Panel 界面部件（.pypanel 的 onCreateInterface 入口）。"""
    widget = AutomationWindow(parent)
    # 登记弱引用供单实例复用:弱引用不延长部件生命周期,面板销毁后自动失效
    _PANEL_REFS.append(weakref.ref(widget))
    return widget


# NameError 守卫：同 _LIVE_ENGINES——reload 重跑模块体会把注册表换成
# 新空列表，旧面板的登记全部失联，_any_panel_running 随之恒 False
# （"有引擎在跑就跳过关闭重复浮动面板"的运行态判断失效）。reload 在
# 同一 module dict 里执行、已有名字可见，守卫让重载后沿用旧列表。
try:
    _PANEL_REFS
except NameError:
    _PANEL_REFS: list = []
"""本会话创建过的 AutomationWindow 弱引用(单实例复用注册表)。

热重载会重建本模块 → 注册表清空,因此桌面接口名扫描作为兜底路径。
"""


def _iter_live_panels():
    """返回注册表中仍存活的 AutomationWindow(顺带清理失效弱引用)。"""
    alive = []
    for ref in _PANEL_REFS:
        widget = ref()
        if widget is None:
            continue
        try:
            widget.window()  # C++ 对象已销毁会抛 RuntimeError
        except RuntimeError:
            continue
        alive.append((ref, widget))
    _PANEL_REFS[:] = [ref for ref, _ in alive]
    return [widget for _, widget in alive]


def find_live_panel():
    """返回本会话存活的 AutomationWindow 实例；无则 None。

    主页控制台用于单实例判定：已有实例时激活复用、不再往页面栈里嵌
    第二份（2026-11 用户拍板的全局单实例不双开）。
    """
    panels = _iter_live_panels()
    return panels[0] if panels else None


def refresh_path_states() -> None:
    """让存活面板强制重测路径类字段的红框（设置窗口保存 Automation 页后调用）。

    DW 路径或版本表刚被改过：面板上因软件/exe 缺失标红的「打开DW」提示
    标签与跨应用执行字段要立即摘红/现红，不用重开面板。只刷新红框状态——
    下拉里的版本选项列表仍在创建槽时读文件，「重开面板后生效」的约定只
    对它成立。全程兜底不向外抛。
    """
    for widget in _iter_live_panels():
        try:
            widget._refresh_missing_states(force=True)
        except Exception as exc:
            # 一行 debug、不带栈：houtools 日志器的 DEBUG 也进控制台，
            # 带栈会把整段 traceback 刷给用户（尽力而为的兜底同款惯例）
            logger.debug("Automation: 路径字段重测失败: %s", exc)


def activate_existing():
    """前置激活已存在的本工具面板；无实例/无头/激活失败返回 False。

    主页控制台复用已有实例时调用（``_open_automation``）。**只有确认
    用户能立刻看到面板才返回 True**——实例不可见且三条激活通道全部
    落空（如残留浮动面板刚被回收、实例藏在不可达位置）时返回 False，
    调用方须回落嵌入页面、不得弹「已定位」的提示。异常静默返回 False。
    """
    try:
        import hou
        desktop = hou.ui.curDesktop()
    except Exception:
        return False
    return _activate_existing_panel(desktop)


def _activate_existing_panel(desktop) -> bool:
    """前置激活已存在的本工具面板；回收隐藏残留。返回是否发生了激活。

    返回 True 才代表用户能立刻看到面板（调用方据此提示/回落）。激活走
    三条通道,隐藏残留一律回收:
      1. Qt 注册表 —— 本会话经 create_panel_widget 创建的实例,浮动的
         和停靠的都算,不依赖任何 HOM 枚举;只认可见实例(isVisible),
         不可见实例交给通道 2/3;
      2. HOM 浮动面板扫描 —— 兜底热重载后注册表为空的情况,按浮动面板里
         PythonPanel tab 的 activeInterface 名字认领;Qt 窗口包装失败时
         宁可不动作也绝不误关;**抬前 ≠ 看得到**:多页签浮动面板里本工具
         页签可能不是当前页(2026-11 主页定位实测踩过),抬前的同时
         setIsCurrentTab 把页签切过来;
      3. 停靠页签激活 —— 浮动面板被拖进布局后切换到了其他页签,实例
         隐藏且不在浮动面板列表里(Desktop.paneTabs 只含停靠页签,
         FloatingPanel 不从 Desktop 派生):按接口名扫停靠页签,
         setIsCurrentTab 激活,并经注册表验活(激活后实例可见才算数,
         防已回收残留的失效页签虚报成功)。
    """
    import hou  # Houdini-only(paneTabType 枚举);按约定放函数内,保证无头可导入

    activated = False

    for widget in _iter_live_panels():
        try:
            if not widget.isVisible():
                continue
            top = widget.window()
            if not activated:
                if top.isMinimized():
                    top.showNormal()
                top.raise_()
                top.activateWindow()
                activated = True
            # 其余可见重复实例不在此关闭:停靠实例的 window() 可能是
            # Houdini 主窗,误关代价太大,交给 HOM 路径/用户手动处理
        except RuntimeError:
            continue

    for fp in desktop.floatingPanels():
        try:
            tab = fp.paneTabOfType(hou.paneTabType.PythonPanel)
            if tab is None:
                continue
            iface = tab.activeInterface()
            if iface is None or iface.name() != INTERFACE_NAME:
                continue
            win = _qt_floating_window(fp)
            if win is None:
                continue
            if win.isVisible():
                if not activated:
                    if win.isMinimized():
                        win.showNormal()
                    win.raise_()
                    win.activateWindow()
                    activated = True
                elif _any_panel_running():
                    # 重复的浮动实例里有引擎在跑:直接 close 只会协作式
                    # 放弃在途任务(可能数小时),本轮回跳过、空闲后再去重
                    logger.info("skip closing duplicate floating panel: "
                                "an Automation instance is running")
                else:
                    fp.close()  # 重复的浮动实例
                    continue
                # 抬前的同时把本工具页签切为所在浮动面板的当前页
                if not tab.isCurrentTab():
                    tab.setIsCurrentTab()
            else:
                fp.close()  # 关闭后仍挂桌面的隐藏残留
        except RuntimeError:
            continue

    if not activated:
        # 停靠页签通道:实例藏在某个 pane 的非当前页签里(Qt 循环的
        # isVisible 过滤够不着它,浮动面板循环也扫不到)。激活后经注册
        # 表验活——已回收残留的页签对象可能尚未失效,不能只信
        # setIsCurrentTab 的返回
        for tab in desktop.paneTabs():
            try:
                if tab.type() != hou.paneTabType.PythonPanel:
                    continue
                iface = tab.activeInterface()
                if iface is None or iface.name() != INTERFACE_NAME:
                    continue
                if tab.isCurrentTab():
                    continue
                tab.setIsCurrentTab()
                widgets = _iter_live_panels()
                if widgets and not any(w.isVisible() for w in widgets):
                    continue  # 激活后实例仍不可见：虚命中，试下一个页签
                activated = True
                break
            except RuntimeError:
                continue

    return activated


def _any_panel_running() -> bool:
    """任一存活的 Automation 面板正在执行（或处于「停止中」）。"""
    for widget in _iter_live_panels():
        if getattr(widget, "_running", False) \
                or getattr(widget, "_cancel_requested", False):
            return True
    return False


def _qt_floating_window(panel):
    """返回浮动面板的原生窗口 QWidget；拿不到返回 None。

    三路尝试(前两路失败会打 debug 日志留痕,便于排查 pre-hide 不生效):
      1. hou.qt.floatingPanelWindow —— 官方桥;
      2. 未公开的 _qtParentWindow 指针手工包装成 QWidget;
      3. 按窗口标题在顶层部件里扫描 —— 面板已在 open_floating_panel
         中 setName(INTERFACE_NAME),Houdini 标题格式 "Houdini FX - <名>"。
    """
    try:
        import hou
        return hou.qt.floatingPanelWindow(panel)
    except Exception as exc:
        logger.debug("hou.qt.floatingPanelWindow failed: %s", exc)

    try:
        import shiboken6
        from PySide6.QtWidgets import QWidget

        ptr = panel._qtParentWindow()
        if ptr:
            return shiboken6.wrapInstance(int(ptr), QWidget)
    except Exception as exc:
        logger.debug("_qtParentWindow fallback failed: %s", exc)

    try:
        from PySide6.QtWidgets import QApplication

        for w in QApplication.topLevelWidgets():
            if w.windowTitle().endswith(INTERFACE_NAME):
                return w
    except Exception as exc:
        logger.debug("top-level title scan failed: %s", exc)
    return None


def _apply_default_position(panel, main, frame_w, frame_h):
    """把面板写到"主窗口外框正中、整体左移 1.25 个面板宽"。

    2026-11 用户三轮调定：居中位左移半个身位（右缘=主窗中线）→ 再左移
    半个身位（左缘贴屏幕边，过头）→ 回拉四分之一个身位。最终：面板中心
    落在主窗中线左侧 0.75 个面板宽处，右缘在中线左侧约四分之一面板宽。

    setPosition 的坐标语义(H22 实测双轴标定):X 与 Qt 一致(向右);
    **Y 轴向上、原点在屏幕底边** —— 参数是窗口底边距屏幕底部的高度,
    与 Qt 的 y 向下相反。直接传 Qt 的 y 会得到上下镜像的位置
    (历次"偏上 / 右上角"的根因)。frame_w/h 为窗口外框尺寸。
    """
    try:
        screen_h = main.windowHandle().screen().geometry().height()
        c = main.frameGeometry().center()
        panel.setPosition((
            # 居中位累计左移 1.25 个面板宽（半 + 半 - 回拉四分之一）
            c.x() - frame_w * 5 // 4,
            screen_h - c.y() - frame_h // 2,
        ))
        return True
    except Exception as exc:
        logger.debug("default position failed: %s", exc)
        return False


# Panel 居中事件过滤器的进程级引用位：过滤器无 parent，由本集合持引用
# 保活到首次 Show 自摘（自摘时同步 discard，防"一次性任务已完成却永久
# 滞留无 parent QObject + 其持有的 HOM FloatingPanel 包装"）。NameError
# 守卫活过 Reload（同 _LIVE_ENGINES 约定）
try:
    _PANEL_FILTERS
except NameError:
    _PANEL_FILTERS = set()


class _PanelCenterFilter(QObject):
    """一次性过滤器:本工具浮动面板的顶层窗口首次 Show 时,把面板移到
    主窗口正中、整体左移 1.25 个面板宽(2026-11 用户三轮调定;
    定位数学见 _apply_default_position)。

    背景(MCP 现场实测,H22):createFloatingPanel 返回时原生窗口尚未
    创建、不可见,HOM 的 position()/size() 初始为 (-1,-1);Houdini 在
    自动 show 环节才建窗口并摆到"上次关闭的位置" —— 发生在
    open_floating_panel 返回之后,创建期的 setPosition 会被覆盖。在
    Show 事件阶段(paint 尚未发生)同步 setPosition,窗口第一次上屏
    就在目标位置,消除"先旧位置、再跳中间"的闪烁。H21 实测:应用级
    过滤器会收到原生 QWindow 的 Show——非 QWidget 一律穿透,否则
    AttributeError 打崩过滤器(2026-10-28 用户真机)。
    """

    def __init__(self, panel):
        super().__init__()
        self._panel = panel

    def eventFilter(self, obj, event):  # noqa: N802 — Qt 命名约定
        if event.type() != QEvent.Show:
            return False
        try:
            # H21 实测：应用级过滤器会收到原生 QWindow 的 Show（QtGui 层
            # 对象，没有 windowTitle）——必须先认 QWidget 再取标题
            if not isinstance(obj, QWidget) \
                    or not obj.windowTitle().endswith(INTERFACE_NAME):
                return False
        except RuntimeError:
            return False  # C++ 对象已销毁
        try:
            import hou
            main = hou.qt.mainWindow()
            fg = obj.frameGeometry()
            if main is not None and fg.width() > 0 and fg.height() > 0:
                _apply_default_position(
                    self._panel, main, fg.width(), fg.height())
        except Exception as exc:
            # 定位失败:保持 Houdini 摆位,150ms 兜底校正仍在
            logger.debug("panel center filter positioning failed: %s", exc)
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
            # 一次性任务已完成：同步摘掉持引用（集合里滞留无 parent 的
            # QObject + 其持有的 HOM FloatingPanel 包装，随面板新建累积）
            _PANEL_FILTERS.discard(self)
        return False  # 不吞事件,show 流程照常(位置已被改为居中)


def open_floating_panel():
    """在 Houdini 浮动面板中打开 Automation（Python Panel 界面）。

    用 Houdini 管理的浮动面板而非独立 QDialog：网络编辑器的节点拖放
    对 Houdini 面板体系走内部投递，不会像跨入独立原生窗口那样把待定
    的工具快捷方式泄漏到 3D 视窗。

    **单实例**：已存在本工具面板时菜单点击只前置激活，绝不另开新面板
    —— 重复创建会让 panelN 递增，且隐藏面板带着部件树与应用级事件
    过滤器越积越多、打开越来越卡。复用激活时返回 None，新建时返回
    FloatingPanel。新建的面板固定命名为 ``Automation``（显示在窗口
    标题，替代 Houdini 递增的 panelN 编号）。
    """
    import hou

    # .pypanel 定义每个会话只需安装一次(热重载只换 py 模块,不动注册表)
    if hou.pypanel.interfaceByName(INTERFACE_NAME) is None:
        interface_file = PROJECT_ROOT / "python_panels" / "Automation.pypanel"
        hou.pypanel.installFile(str(interface_file))
        if hou.pypanel.interfaceByName(INTERFACE_NAME) is None:
            raise ValueError(
                f"Python Panel 接口注册失败: {INTERFACE_NAME} ({interface_file})"
            )

    desktop = hou.ui.curDesktop()
    if _activate_existing_panel(desktop):
        return None

    panel = desktop.createFloatingPanel(
        hou.paneTabType.PythonPanel,
        size=(620, 540),
        # SWIG 签名为 char const*：这里传接口名而非接口对象
        python_panel_interface=INTERFACE_NAME,
    )
    try:
        panel.setName(INTERFACE_NAME)
    except hou.OperationFailed:
        pass  # 命名失败仅影响标题显示,不阻塞打开

    # 打开位置:主窗口正中(对齐 Video to Sequence 的 QDialog 落点)。
    # 机制见 _PanelCenterFilter docstring(MCP 现场实测):窗口在 Houdini
    # 的 show 环节才创建并摆到上次位置,必须靠 Show 事件拦截定位;
    # 创建后立即写一次状态层(修正 size()=-1 的回落),0ms/150ms 定时器
    # 兜底防 Houdini 更晚的摆位。
    from PySide6.QtCore import QTimer

    def _center_panel():
        """把面板摆到主窗口外框正中再整体左移 1.25 个面板宽;窗口
        未建时按创建尺寸近似（定位数学见 _apply_default_position）。"""
        try:
            main = hou.qt.mainWindow()
            if main is None:
                return
            win = _qt_floating_window(panel)
            if win is not None:
                fg = win.frameGeometry()
                if fg.width() > 0 and fg.height() > 0:
                    _apply_default_position(
                        panel, main, fg.width(), fg.height())
                    return
            w, h = panel.size()
            if int(w) <= 0 or int(h) <= 0:
                w, h = 620, 578  # 显示前 size() 无效:创建尺寸+标题栏近似
            _apply_default_position(panel, main, int(w), int(h))
        except Exception as exc:
            # 面板已销毁或定位失败:保持 Houdini 的摆位
            logger.debug("panel centering failed: %s", exc)

    _center_panel()  # 状态层先写好,供 Houdini show 时采用

    app = QApplication.instance()
    if app is not None:
        # 过滤器无 parent：由 _PANEL_FILTERS 持引用保活到首次 Show 自摘
        # （自摘时同步 discard，见 _PANEL_FILTERS 注释）
        center_filter = _PanelCenterFilter(panel)
        _PANEL_FILTERS.add(center_filter)
        app.installEventFilter(center_filter)

    QTimer.singleShot(0, _center_panel)
    QTimer.singleShot(150, _center_panel)
    return panel


# ── 任务槽手柄 ────────────────────────────────────────────────

class _SlotHandle(QLabel):
    """任务槽"手柄"标签,即序号所在区域。

    设计意图:
    - 序号区不只是显示数字,还是一个**可交互的拖动手柄 + 选中触发器**
    - 左键单击 → 选中该槽(高亮)
    - 左键按住 + 拖动 → 重排任务顺序
    - 拖动时 cursor 切换 OpenHand → ClosedHand

    通过 3 个 Signal 把事件转发给 ``AutomationWindow`` 处理,
    避免在 widget 内部维护复杂状态。

    Signals:
        handlePressed(slot_widget, global_pos): 左键按下
        handleMoved(slot_widget, global_pos): 鼠标移动(无论是否按下都发,接收方按需过滤)
        handleReleased(slot_widget, global_pos): 左键松开
    """

    handlePressed = Signal(object, object)  # slot_widget, QPoint
    handleMoved = Signal(object, object)
    handleReleased = Signal(object, object)

    def __init__(self, slot_widget: QWidget) -> None:
        """``slot_widget`` 同时也是 Qt parent(单参避免调用方传错)。

        设计:手柄的 Qt parent == 任务槽卡片自身,故 ``self.parentWidget()`` 即槽。
        唯一参数 ``slot_widget`` 显式声明这个意图,杜绝把"序号文字"误传成槽引用。
        """
        super().__init__(slot_widget)
        self._slot = slot_widget
        self.setObjectName("taskSlotHandle")
        self.setCursor(Qt.OpenHandCursor)
        self.setMouseTracking(True)
        # 手柄可聚焦：点击选中后 Delete 直达本部件的 keyPressEvent
        self.setFocusPolicy(Qt.ClickFocus)

    def event(self, e) -> bool:  # noqa: N802
        # 焦点部件接受 ShortcutOverride 后，按键会绕过所有全局快捷键
        # （包括 Houdini 的 Delete 拦截）直达 keyPressEvent
        if e.type() == QEvent.ShortcutOverride and e.key() == Qt.Key_Delete:
            e.accept()
            return True
        return super().event(e)

    def keyPressEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        window = getattr(self, "_owner_window", None)
        if event.key() == Qt.Key_Delete and window is not None \
                and window._selected_index is not None:
            window._remove_slot(window._selected_index)
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.grabMouse()  # 捕获所有鼠标事件,确保 drag 过程不出丢 release
            self.setCursor(Qt.ClosedHandCursor)
            self.handlePressed.emit(self._slot, event.globalPos())
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        # 注意:无论是否按下都发,接收方按 _drag_active 过滤
        self.handleMoved.emit(self._slot, event.globalPos())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            if self.mouseGrabber() == self:
                self.releaseMouse()
            self.setCursor(Qt.OpenHandCursor)
            self.handleReleased.emit(self._slot, event.globalPos())
        super().mouseReleaseEvent(event)


class _PageSizedStacked(QStackedWidget):
    """任务参数容器：尺寸提示只认**当前页**。

    QStackedWidget 默认取所有页的最大尺寸提示——两行页（跨应用执行）会把
    单行类型（按钮点击 / Webhook / 打开DW）的槽也撑到同一高度，类型下拉
    上下留出大片空白（2026-12 用户反馈「任务项不应统一过宽」）。这里按
    当前页给 sizeHint / minimumSizeHint：每种类型的槽高 = 自身内容高度 +
    边距，切换类型即时跟随。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        # 切页 = 尺寸提示变了，主动通知父布局重排。QStackedWidget 自己只在
        # 收到 LayoutRequest 时才 updateGeometry，切页不保证走到
        self.currentChanged.connect(self._on_page_changed)

    def _on_page_changed(self, _index):
        self.updateGeometry()

    def sizeHint(self):
        page = self.currentWidget()
        if page is None:
            return super().sizeHint()
        return page.sizeHint().expandedTo(page.minimumSizeHint())

    def minimumSizeHint(self):  # noqa: N802 — Qt 命名约定
        page = self.currentWidget()
        if page is None:
            return super().minimumSizeHint()
        return page.minimumSizeHint()


class _NoWheelComboBox(QComboBox):
    """QComboBox 子类:屏蔽 hover 滚轮改值,让事件穿透到父滚动区。

    默认 QComboBox.wheelEvent 会循环选项,误触率高 —— 用户想滚动
    任务列表时一滚就改了任务类型。直接 ``event.ignore()``(不调 super)
    让 Qt 把事件回传给父 widget,QScrollArea 自然接管滚动。
    """

    def wheelEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        event.ignore()


class _ParmPathLineEdit(QLineEdit):
    """QLineEdit 子类:接受 Houdini 参数拖入,自动填充 parm 路径。

    行为对齐 Houdini Python shell:从参数面板拖按钮到本控件,等价于
    ``hou.parm('/obj/foo/parm')`` 表达式,本控件识别后只填纯路径
    ``/obj/foo/parm``(剥 wrapper)。也接受普通文本拖入(节点面板拖出
    可能只有 ``/obj/foo``,原样填入让用户补 parm)。

    关键:走 ``setAcceptDrops(True)`` + override ``dragEnterEvent`` /
    ``dragMoveEvent`` / ``dropEvent``。文本提取用 ``_extract_parm_path``
    module-level helper(单/双引号 + 空白容错)。

    **dragEnter 全接受策略**:Houdini 参数拖动用自定义 MIME(类似
    ``application/x-houdini-parm``),``hasText()`` / ``hasUrls()`` 都 False,
    严格检查会让鼠标显示禁止图标。改为 dragEnter 一律 acceptProposedAction,
    文本提取下沉到 dropEvent,失败才 ignore —— 用户体验更顺(光标始终是
    "可放下"图标,即使最终 drop 没改文本也不报错)。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        # 全接受:具体能否提取出 parm 路径交给 dropEvent 判断
        event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        # dragEnter 接受后,dragMove 也得 accept,否则 drop 不会触发
        event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        mime = event.mimeData()
        text = _extract_drag_text(mime)
        path = _extract_parm_path(text) if text else ""
        if path:
            self.setText(path)
        else:
            # 提取失败不再静默:记下格式名清单,便于排查 Houdini 自定义 MIME 变化
            logger.info("参数拖放未提取到路径, MIME formats: %s",
                        [str(f) for f in mime.formats()])
        # 无论是否命中路径，都向拖放源上报"取消"而非"成功落地"：实测
        # Houdini 收到"节点拖放成功落入外部窗口"时，会把视窗待定的工具
        # 快捷方式泄漏到 3D 视窗（Houdini 内部面板、拒绝拖放的外部程序
        # 如记事本均无此问题）。数据已读取完毕，上报取消不影响填值。
        event.ignore()


def _plausible_text(raw: bytes) -> bool:
    """判断 MIME 原始字节是否"像文本"（按内容过滤，不看格式名）。

    Windows 上 Houdini 的自定义剪贴板格式经 Qt 暴露为
    ``application/x-qt-windows-mime;value="<原名>"``，原名不可预知，
    无法按前缀白名单筛选；二进制载荷（图片/颜色等）靠内容特征排除：
    含 NUL、过长或可打印率低于 90% 都不算文本。
    """
    if not raw or len(raw) > 65536 or b"\x00" in raw:
        return False
    text = raw.decode("utf-8", errors="replace")
    if not text.strip():
        return False
    sample = text[:512]
    printable = sum(1 for ch in sample if ch.isprintable() or ch in "\t\r\n")
    return printable / len(sample) >= 0.9


def _extract_drag_text(mime) -> str:
    """从 ``QMimeData`` 抽取可读文本,兼容 Houdini 自定义 MIME。

    优先级:
    1. ``text/plain``(普通文本 / 外部文本拖入)
    2. ``text/uri-list``(文件 URL)
    3. 其余任意格式按内容判断(``_plausible_text``):Houdini 拖参数用
       自定义 MIME(格式名经 Qt 的 windows-mime 映射不可预知),内容是
       ``hou.parm('...')`` 这样的 UTF-8 文本 —— 曾按
       ``application/x-houdini-`` 前缀白名单筛选,但 Qt 暴露的格式名
       不带该前缀,参数拖放因此静默失效(d4d8e1e 引入的回归)。
    """
    if mime.hasText():
        return mime.text()
    if mime.hasUrls():
        urls = mime.urls()
        if urls:
            return urls[0].toString()
    for fmt in mime.formats():
        try:
            raw = bytes(mime.data(fmt))
        except Exception:  # noqa: BLE001 — 单格式失败不阻塞其余格式
            continue
        if not _plausible_text(raw):
            continue
        data = raw.decode("utf-8", errors="ignore").strip()
        if data:
            return data
    return ""


def _frame_node_in_editor(editor, node):
    """取景单个节点——实现已迁 houtools/ui/networknav.py（videoseq 复用），
    保留别名防模块内/子类直呼旧名。"""
    _networknav_frame(editor, node)


class AutomationWindow(QWidget):
    """Automation 主界面（Python Panel 部件）。

    包含可动态增删的任务槽列表、工具栏（Start / Auto Fill / Clear / + / -）、
    数据持久化加载/保存以及 ExecutionEngine 后台执行集成。
    """

    # 日志目录创建失败（可从引擎线程的首次 _write_log 触发）→ 主线程弹窗。
    # 跨线程直接构造 QMessageBox 是 Qt 明令禁止的崩溃面，一律经信号投递
    logDirWriteFailed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("htWindow")
        # Python Panel 内 Houdini 的 pane 底色会从透明区域透出；根部件
        # 必须自己填满品牌暗色。QSS 渐变在实机根 QWidget 上不可靠
        # （见 paintEvent——实机只出 palette 平铺），palette 兜底保证
        # 未写样式的子控件也暗，真正的品牌渐变由 paintEvent 直绘
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.Window, QColor(theme.color("INK_950")))
        pal.setColor(QPalette.ColorRole.Base, QColor(theme.color("INK_950")))
        pal.setColor(QPalette.ColorRole.AlternateBase, QColor(theme.color("INK_900")))
        pal.setColor(QPalette.ColorRole.WindowText, QColor(theme.color("TEXT")))
        pal.setColor(QPalette.ColorRole.Text, QColor(theme.color("TEXT")))
        pal.setColor(QPalette.ColorRole.Button, QColor(theme.color("INK_850")))
        pal.setColor(QPalette.ColorRole.ButtonText, QColor(theme.color("TEXT")))
        pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(theme.color("TEXT_4")))
        pal.setColor(QPalette.ColorRole.Highlight, QColor(theme.color("ACCENT")))
        pal.setColor(QPalette.ColorRole.HighlightedText, QColor(theme.color("INK_1000")))
        self.setPalette(pal)
        self.setWindowTitle("Automation")
        self.setMinimumSize(600, 450)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setStyleSheet(STYLE_SHEET)
        # 登记主题重刷（appearance.refresh_windows 回放 build_style_sheet；
        # 面板不经 apply_window_surface，palette 在上方手工设置）
        from houtools.ui import appearance as _appearance
        _appearance.register_qss_source(self, build_style_sheet)
        tool_fonts.apply(self)   # 工具统一字体（子树继承，Panel/浮窗共用本类）
        self.logDirWriteFailed.connect(self._on_log_dir_failed)
        # 日志锁在构造期单线程创建：原惰性创建是 check-then-act，两线程
        # 首次并发会各建一把、互斥失效（日志分裂成两份）——不在多线程
        # 路径上赌时序
        self._log_lock = threading.RLock()
        # stdout 重定向兜底与日志句柄释放（进程级重定向不依赖面板存活）：
        # destroyed 销毁时必触发，只连一次——原先每次 Start 追加两条连接，
        # N 次执行挂 2N 条（幂等但连接表持续增长）。第三条兜底：引擎
        # 运行中面板被直接销毁时请求取消（closeEvent 之外的销毁路径）
        self.destroyed.connect(_force_restore_stdout)
        self.destroyed.connect(self._close_log_file)
        self.destroyed.connect(_cancel_engine_on_destroy)

        # 节点路径跟随（path_tracker）：面板作为观察者接收改名/删除通知，
        # 同步槽位文本与 rev 基线。盘上改写由 tracker 直接完成（单写者，
        # 见 path_tracker 模块头），面板防抖写盘通道不因改名事件触发；
        # 观察者摘除挂 destroyed（pane 子部件大概率收不到 closeEvent）
        path_tracker.add_observer(self._on_paths_changed)
        self.destroyed.connect(self._detach_path_tracker)

        # Delete 用 QShortcut 认领（WidgetWithChildren 上下文优先于
        # Houdini 的全局快捷键）；焦点在输入框内时 QLineEdit 自己会
        # 接受 ShortcutOverride，快捷键自动让路给文本编辑
        delete_sc = QShortcut(QKeySequence.StandardKey.Delete, self)
        delete_sc.setContext(Qt.WidgetWithChildrenShortcut)
        delete_sc.activated.connect(self._on_delete_shortcut)

        # ── 状态 ──
        self._slot_widgets: list[QWidget] = []
        # 平行于 _slot_widgets 的 handle 引用列表,在 _create_slot_widget 时
        # 一次性存到 slot._handle,之后 _add_slot 同步 append。替掉原来 3 处
        # (renumber / insertion_gap_at_global_y) 的 findChild 热路径,O(N×M) → O(N)
        self._slot_handles: list[QLabel] = []
        self._running = False
        self._cancel_requested = False  # 已请求停止、引擎尚未真正退出
        self._engine: ExecutionEngine | None = None

        # ── 自动保存（2026-11 用户拍板：改动即存，打开/装载不写盘） ──
        # _mark_dirty 置脏 + 600ms 防抖；_dirty_loading 计数器在程序化
        # 填充控件期间抑制脏标记（setText/setCurrentIndex 触发的信号不算
        # 用户改动——否则打开面板/切配置就会写盘）
        self._dirty_pending = False
        self._dirty_loading = 0
        self._dirty_timer = QTimer(self)
        self._dirty_timer.setSingleShot(True)
        self._dirty_timer.setInterval(600)
        self._dirty_timer.timeout.connect(self._flush_dirty_tasks)

        # 选中 + 拖动状态
        self._selected_index: int | None = None  # 单选,None=无选中
        self._last_selected_index: int | None = None  # 差量更新 _update_selection_style 用
        self._drag_active: bool = False  # 拖动是否已激活(超过阈值)
        self._drag_source_index: int | None = None  # 拖动起点槽索引
        self._drag_press_pos = None  # type: QPoint | None  # 拖动按下时的全局坐标
        self._drag_threshold: int = 5  # 像素,超过才认作拖动
        # 拖动期预测的插入缺口(0..N,N=末尾)。拖动全程只更新这个值和
        # 指示线,不移动任何槽 —— release 时才一次换位并刷新序号
        self._drop_gap: int | None = None

        # 配置下拉相关状态:当前加载的配置文件 basename(无 .json 后缀)。
        # 初始默认为本机计算机名(2026-11 用户拍板:多机器共用工程目录,
        # "改动即存"的自动保存各写各的配置文件,不再共写 Automation.json
        # 互相覆盖)。**随工程按机器持久化的上次使用配置**
        # ({HIP}/HouTools_cfg/Automation_last.<主机名>.json,旧版共享
        # 标记 Automation_last.json 只读兼容)存在且该配置仍在配置目录
        # 时优先恢复——重开同一工程接着用上次的配置。之后从下拉选其它
        # 配置/新建配置/Start 保存改名都会更新此值并回写标记文件
        # (_persist_last_config)。
        self._current_config_name: str = \
            AutomationDataManager.config_hostname()
        _last_cfg = AutomationDataManager.load_last_config()
        if _last_cfg and _last_cfg in AutomationDataManager.list_configs():
            self._current_config_name = _last_cfg
        # 配置文件 rev 基线(乐观并发冲突检测):装载后由 _load_data 与盘上
        # 对齐,每次成功写盘后刷新;盘上 rev 不一致 = 他人已修改 → 弹窗三选
        self._config_rev: int = 0
        # 关窗/隐藏收尾点的落盘失败 toast 去重位(closeEvent 与紧随的
        # hideEvent 都会 flush,一次可见周期只告警一次,showEvent 重置)
        self._flush_warned: bool = False

        # 设置项:日志输出到磁盘（默认开启，2026-11 用户拍板；配置文件
        # 里显式 false 才关闭）
        self._log_to_disk_enabled: bool = True

        self._build_ui()
        self._load_data()
        self._load_settings()
        self._install_app_event_filter()

        # 打开DW 的应用级配置(settings/Automation_Config.json)——
        # gitignored 运行时数据,意外缺失时在此按默认值兜底补建
        AutomationDataManager.ensure_dw_config()

    def _install_app_event_filter(self):
        """把本窗口挂为 QApplication 级事件过滤器（Delete 修复的实现）。

        过滤器用于消费"Houdini 清空部件焦点后直接投递到原生 QWindow 的
        Delete 键"；装卸随 show/hide 生命周期绑定（见 showEvent/hideEvent），
        隐藏/残留面板不参与全应用事件过滤。
        """
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def paintEvent(self, event):
        """根背景直绘品牌对角渐变（WINDOW_TOP → INK_950）。

        实机 Python Panel 里 QSS 的 qlineargradient 在根 QWidget 上不渲染，
        autoFillBackground 的 palette 兜底只会平铺 INK_950——整面板比
        示意图（同样一条对角渐变）深一档。这里在样式绘制之后用同一对端点
        直绘，实机/离屏/无头三态一致；子控件在 paintEvent 之后才画，
        不会被盖住。
        """
        super().paintEvent(event)
        grad = QLinearGradient(0.0, 0.0, float(self.width()), float(self.height()))
        grad.setColorAt(0.0, QColor(theme.color("WINDOW_TOP")))
        grad.setColorAt(1.0, QColor(theme.color("INK_950")))
        painter = QPainter(self)
        try:
            painter.fillRect(event.rect(), grad)
        finally:
            painter.end()

    def showEvent(self, event):
        # 过滤器生命周期绑定到可见性:隐藏/残留面板(关闭后仍挂桌面的
        # 浮动面板)绝不参与全应用事件过滤,避免逐次累积拖慢整个界面
        super().showEvent(event)
        # 重新可见 = 新的可见周期,收尾落盘失败 toast 的去重位复位
        self._flush_warned = False
        # 切回面板即评估丢失态：删除导致的断链没有事件（path_tracker
        # 不订阅删除——用户拍板对齐原生死链），这里是零成本现形时机
        # （O(任务数) hou.node 查找，交互间隙毫秒级）
        self._refresh_missing_states()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def hideEvent(self, event):
        super().hideEvent(event)
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        # pane 子部件收不到 closeEvent（dev-notes/automation.md）：面板被
        # 关闭/切走时把防抖窗口内的编辑强制落盘——destroyed 期子控件已
        # 析构，_collect_data 不能留到那时补。仅 _dirty_pending 时才写，
        # 无编辑零开销
        try:
            flushed = self._flush_dirty_tasks()
        except Exception as exc:
            logger.debug("Automation: hideEvent flush failed: %s", exc)
            flushed = False
        if not flushed:
            self._warn_flush_failed()

    # ── 节点路径跟随（path_tracker 观察者） ──────────────────

    def _on_paths_changed(self, event: dict) -> None:
        """path_tracker 通知（主线程同步）：同步槽位文本与 rev 基线。

        renamed：命中槽的 parmPath 程序化更新——blockSignals 抑制
        textChanged，否则程序化 setText 会被当用户编辑汇入防抖写盘，
        产生与 tracker 刚落盘内容相同的冗余写盘；装载期同样安全（盘上
        已是 tracker 写的新值，槽文本对齐即可，信号被屏蔽零写盘）。
        当前配置被 tracker 改写时重读 rev 基线——tracker 写盘推进了盘
        上 rev，不重读的话面板下次 flush 会撞 ConfigConflictError 弹窗。
        deleted：路径保留（undo/同名重建可复现），v1 仅 debug 留痕
        （丢失状态可视化属二期）。
        """
        kind = event.get("kind")
        if kind == "renamed":
            changes = event.get("changes") or ()
            for slot in self._slot_widgets:
                if getattr(slot, "_raw_data", None) is not None:
                    continue  # 未知类型槽原样透传，不参与路径跟随
                pp_le = slot.findChild(QLineEdit, "parmPath")
                if pp_le is None:
                    continue
                node_path, parm_name = _split_parm_path(pp_le.text())
                new_path = path_tracker.apply_rename_to_path(
                    node_path, changes)
                if new_path == node_path:
                    continue
                pp_le.blockSignals(True)
                try:
                    pp_le.setText(_combine_parm_path(new_path, parm_name))
                finally:
                    pp_le.blockSignals(False)
            if self._current_config_name in (event.get("revs") or {}):
                self._config_rev = AutomationDataManager.read_config_rev(
                    self._current_config_name)
            # 文本已对齐新路径 → 重评估丢失态（新路径有效则摘红）；
            # 当前配置没被改写时 rev 基线不动。force=False：改名只关乎
            # 按钮点击路径，跨应用字段按值去重
            self._refresh_missing_states(force=False)

    def _detach_path_tracker(self) -> None:
        """destroyed 兜底：面板销毁时摘除 path_tracker 观察者。

        pane 子部件收不到 closeEvent（dev-notes/automation.md），观察者
        摘除与 stdout 恢复/日志句柄/引擎取消同属 destroyed 兜底模式。"""
        try:
            path_tracker.remove_observer(self._on_paths_changed)
        except Exception as exc:
            logger.debug("Automation: 摘除路径观察者失败: %s", exc)

    # ── 丢失视觉态（红边框 + 「丢失」标签，2026-11 用户拍板） ──

    def _set_slot_missing(self, slot: QWidget, missing: bool) -> None:
        """切换单槽的丢失视觉态（红边框 + 「丢失」标签替换启用勾选框）。

        幂等：状态未变化时零操作（unpolish/polish 不白做）。丢失只是
        视觉态——enabled 勾选框隐藏不销毁，``_collect_data`` 照常读取，
        用户的启用勾选不丢；路径恢复（重新创建/改回有效路径）时勾选框
        原样回来。配合 styles.py 的 ``QWidget#taskSlot[missing="true"]``
        选择器（红边框 ERROR token），动态属性需 unpolish/polish 重评估
        （与 selected 同一机制）。"""
        if getattr(slot, "_ht_missing", False) == missing:
            return
        slot._ht_missing = missing
        cb = slot.findChild(QCheckBox, "slotEnabled")
        if cb is not None:
            cb.setVisible(not missing)
        lb = slot.findChild(QLabel, "slotMissing")
        if lb is not None:
            lb.setVisible(missing)
        slot.setProperty("missing", missing)
        slot.style().unpolish(slot)
        slot.style().polish(slot)

    def _refresh_missing_states(self, force: bool = True) -> None:
        """逐槽同步丢失视觉态：按钮点击的节点断链 + 跨应用执行的字段级红框。

        按钮点击（槽级「丢失」）：解析是 ``hou.node`` O(任务数) 哈希查找
        （无扫描）；无头（smoke）静默跳过。空路径不算丢失（空槽是待填
        状态，不是断链）；非按钮类型不评估（Flipbook 输出路径是文件路径、
        Webhook 是 URL）。时机：落盘后（与 reconcile 同点）+ tracker 改名
        通知后——用户输入无效路径时红色在停手 600ms（防抖）后出现，
        输入过程不闪红。

        跨应用执行（字段级 ``htInvalid``）：走 ``_settle_external_slot``，
        不依赖 hou、无头也可评估。打开DW（提示标签 ``openDWHint`` 红框）：
        走 ``_settle_dw_slot``，同样无头可评估。``force`` 只作用于这两类
        的磁盘重测——True = 无条件重测（装载后 / showEvent / 设置窗口保存
        Automation 页后），False = 值没变不重测（落盘后、tracker 通知后）。
        """
        try:
            import hou
        except ImportError:
            hou = None
        apps = None  # 版本表一轮只读一次，各跨应用槽共用
        dw_path = None  # DW 软件路径一轮只读一次（与版本表同文件，各读各的键）
        for slot in self._slot_widgets:
            if getattr(slot, "_raw_data", None) is not None:
                if hou is not None:
                    self._set_slot_missing(slot, False)  # 未知类型槽不评估
                continue
            slot_type = self._slot_type_index(slot)
            if slot_type == _EXTERNAL_RUN_IDX:
                if hou is not None:
                    self._set_slot_missing(slot, False)
                if apps is None:
                    apps = ext.discover_apps()
                self._settle_external_slot(slot, apps, force=force)
                continue
            if slot_type == _OPEN_DW_IDX:
                if hou is not None:
                    self._set_slot_missing(slot, False)
                if dw_path is None:
                    dw_path = AutomationDataManager.load_dw_exe_path()
                self._settle_dw_slot(slot, dw_path, force=force)
                continue
            if hou is None:
                continue  # 无头：按钮点击丢失态静默跳过
            combo = slot.findChild(QComboBox, "taskType")
            if combo is None or combo.currentIndex() != 0:  # 0=BUTTON_CLICK
                self._set_slot_missing(slot, False)
                continue
            node_path = ""
            pp_le = slot.findChild(QLineEdit, "parmPath")
            if pp_le is not None:
                node_path = _split_parm_path(pp_le.text())[0]
            missing = False
            if node_path:
                try:
                    missing = hou.node(node_path) is None
                except Exception:
                    missing = False
            self._set_slot_missing(slot, missing)

    @staticmethod
    def _slot_type_index(slot: QWidget) -> int:
        """槽当前的任务类型下拉索引；未知类型占位槽 / 没有下拉返回 -1。

        字段级红框只认这个索引——别的类型里隐藏的参数页控件不碰。
        """
        if getattr(slot, "_raw_data", None) is not None:
            return -1
        combo = slot.findChild(QComboBox, "taskType")
        return combo.currentIndex() if combo is not None else -1

    def _is_external_slot(self, slot: QWidget) -> bool:
        """槽当前是否为「跨应用执行」类型。"""
        return self._slot_type_index(slot) == _EXTERNAL_RUN_IDX

    def _settle_dw_slot(self, slot: QWidget, dw_path: str,
                        force: bool = False) -> None:
        """「打开DW」槽的软件路径检测：路径不存在时提示标签红框红字。

        路径来自应用级配置（``AutomationDataManager.load_dw_exe_path``，
        空值回退出厂默认），面板里改不了它——所以没有「用户改了值」这个
        触发，时机只有：用户切到本类型（立即）/ 装载后 / showEvent /
        设置窗口保存 Automation 页后（``refresh_path_states``，强制）。
        判定与引擎 ``_execute_open_dw`` 同源：同一取值函数 + 同一个
        ``os.path.isfile``，引擎报「DW 软件路径不存在」的任务面板里一定
        标红。去重同跨应用字段：路径没变不重测，``force`` 才重测。
        是未配置时的内置默认路径时提示里特别说明（引擎报错同款口径）。
        """
        hint = slot.findChild(QLabel, "openDWHint")
        if hint is None:
            return
        memo = getattr(slot, "_ht_dw", None)
        if force or memo is None or memo[0] != dw_path:
            memo = (dw_path, bool(dw_path) and os.path.isfile(dw_path))
            slot._ht_dw = memo
        path, exists = memo
        bad = bool(path) and not exists
        tip = ""
        if bad:
            note = ("（这是未配置时的内置默认路径）\n"
                    if path == aps.DW_EXE_PATH_DEFAULT else "")
            tip = ("DW 软件路径不存在：\n{}\n{}\n"
                   "请在「HouTools Settings → Automation」页修改：\n"
                   "{}").format(path, note, ext.apps_config_path())
        set_field_invalid(hint, bad, tip)

    def _settle_external_slot(self, slot: QWidget, apps=None, force: bool = False,
                              refresh_configs: bool = False) -> None:
        """跨应用执行槽的「值稳定」处理：配置下拉刷新 + 三个字段的红框
        （红框规则受执行模式影响：无头模式检查 hython 而不是 exe）。

        面板侧跨应用执行存在性检测的**唯一入口**。时机（2026-12 用户拍板
        ——不逐键、不定时、不监听文件）：
          立即   用户切到本类型 / 工程路径回车或失焦（editingFinished）/
                 换选版本 / 换选执行模式 / 浏览选完（force + refresh_configs）
          兜底   焦点还在输入框里时停手 600ms——防抖落盘前的
                 ``_collect_data`` 统一经 ``_settle_external_fields`` 调这里
          强制   装载后 / showEvent / 设置窗口保存版本表后（force=True）

        检测在主线程同步做：本地盘微秒级；路径指向连不上的网络位置时
        会等系统超时（用户拍板暂不做后台线程保护）。

        去重 = **值没变不重测**：版本的判定键 ``(app_id, 登记的 exe,
        是否无头)``、工程路径的判定键（文本）与上次检测一致时不再 stat、
        沿用上次结果，``force`` 才无条件重测。所以失焦检测过后 600ms 的
        落盘不会再测一遍，来回切任务类型也不反复访问磁盘。检测不写盘——
        自动保存仍是停手 600ms。

        红框规则（空值不标红：待填不是错误；只提示、不拦截 Start——引擎
        对该任务报错并继续队列的既有行为不变）：
          工程路径   非空且文件不存在
          版本       界面模式：登记的 exe 不存在；无头模式：exe 同目录没有
                     hython.exe；两种模式下，该版本已不在版本表里都标红
          配置文件   工程路径有效，但该工程下没有任何 Automation 配置
        工程路径自身无效时配置文件不标——一个原因不两处红。
        红框画在版本下拉上（不画在模式下拉上）：缺的文件属于版本表登记的
        那个安装，修复入口在版本表或换回界面模式。
        """
        if not self._is_external_slot(slot):
            return
        hip_le = slot.findChild(QLineEdit, "externalHipPath")
        app_cb = slot.findChild(QComboBox, "externalApp")
        cfg_cb = slot.findChild(QComboBox, "externalConfig")
        if hip_le is None or app_cb is None or cfg_cb is None:
            return

        memo = getattr(slot, "_ht_ext", None)
        if memo is None:
            memo = {}
            slot._ht_ext = memo

        # ── 配置文件下拉：工程路径文本变了（或浏览重选）才重新枚举 ──
        # 枚举可能把选中项换成回落项（选中的配置已被删时）——非用户动作
        # 不悄悄改选择。强制点只在下拉为空时补一次枚举：该工程的配置是
        # 后来才建好的，切回面板要能自愈
        hip_text = hip_le.text().strip()
        if memo.get("hip") != hip_text or refresh_configs:
            _fill_external_configs(cfg_cb, hip_le.text(), cfg_cb.currentText())
            memo["hip"] = hip_text
        elif force and hip_text and cfg_cb.count() == 0:
            _fill_external_configs(cfg_cb, hip_le.text(), cfg_cb.currentText())

        if apps is None:
            apps = ext.discover_apps()

        # ── Houdini 版本 ──
        # 执行模式决定检查哪个文件：界面模式看登记的 exe，无头模式看它同
        # 目录的 hython——模式进判定键，换选模式 = 键变 = 立即重测
        mode_cb = slot.findChild(QComboBox, "externalMode")
        headless = mode_cb is not None and ext.is_headless(mode_cb.currentData())
        app_id = str(app_cb.currentData() or "")
        app_key = (app_id, ext.app_exe_path(app_id, apps), headless)
        app_res = memo.get("app")
        if force or app_res is None or app_res[0] != app_key:
            app_res = (app_key,) + ext.check_app(
                app_id, apps, headless=headless)
            memo["app"] = app_res
        app_state, app_path = app_res[1], app_res[2]
        app_tip = ""
        if app_state == ext.APP_MISSING_EXE:
            app_tip = (
                "未找到 {} 的 Houdini 可执行文件：\n{}\n\n"
                "请在「HouTools Settings → Automation」页修改版本表：\n"
                "{}").format(app_id, app_path, ext.apps_config_path())
        elif app_state == ext.APP_MISSING_HYTHON:
            app_tip = (
                "无头模式找不到 {} 的 hython：\n{}\n\n"
                "hython 必须与该版本登记的可执行文件在同一个 bin 目录下。\n"
                "请在「HouTools Settings → Automation」页修改版本表，"
                "或改用界面模式：\n{}").format(
                    app_id, app_path, ext.apps_config_path())
        elif app_state == ext.APP_UNKNOWN_ID:
            app_tip = (
                "版本「{}」已不在版本表里（任务里还存着这个版本）。\n\n"
                "请在「HouTools Settings → Automation」页添加该版本，"
                "或改选其它版本：\n{}").format(app_id, ext.apps_config_path())

        # ── 工程路径 ──
        hip_res = memo.get("hip_exists")
        if force or hip_res is None or hip_res[0] != hip_text:
            hip_res = (hip_text, bool(hip_text) and os.path.isfile(hip_text))
            memo["hip_exists"] = hip_res
        hip_exists = hip_res[1]
        hip_bad = bool(hip_text) and not hip_exists

        # ── 配置文件：工程有效但该工程下没有任何配置 ──
        cfg_bad = hip_exists and cfg_cb.count() == 0

        set_field_invalid(
            hip_le, hip_bad,
            "工程文件不存在：\n{}".format(hip_text) if hip_bad else "")
        set_field_invalid(app_cb, bool(app_tip), app_tip)
        set_field_invalid(
            cfg_cb, cfg_bad,
            "该工程下没有找到 Automation 配置：\n{}".format(
                ext.config_dir_for_hip(hip_text)) if cfg_bad else "")

    def _settle_external_fields(self, force: bool = False) -> None:
        """全部跨应用执行槽的值稳定处理（``_collect_data`` 读取前兜底）。

        焦点还留在工程路径框里就停手/Start/隐藏收尾时，防抖落盘前的
        ``_collect_data`` 会走到这里：先把工程路径变了却还没枚举的槽补上
        配置下拉，保证收集到的 config_name 与该工程磁盘上的配置一致。
        ``force=False`` 按值去重——没改动的槽零 stat（只共用读一次版本表）。
        """
        ext_slots = [s for s in self._slot_widgets if self._is_external_slot(s)]
        if not ext_slots:
            return
        apps = ext.discover_apps()
        for slot in ext_slots:
            self._settle_external_slot(slot, apps, force=force)

    def _is_own_native_window(self, obj) -> bool:
        """判断事件源 ``obj``(QWindow) 是否为本面板专属的原生窗口。

        旧实现 ``obj is self.window().windowHandle()`` 在停靠形态下失效:
        ``self.window()`` 是 Houdini 主窗,导致主窗收到的 Delete(部件焦点
        被 Houdini 清空时)被误认领成"删除本面板选中任务"。现改为在顶层
        部件里找 windowHandle 与 obj 相同者,要求:
          - 其部件树包含本面板(``isAncestorOf``,跨窗口返回 False);
          - 窗口标题以本工具接口名结尾(浮动面板标题格式
            "Houdini FX - <接口名>",与 _PanelCenterFilter 同款判定)——
            主窗等其他共享窗口一律不认领(Delete 归属不明,宁可不动作)。
        """
        app = QApplication.instance()
        if app is None:
            return False
        for w in app.topLevelWidgets():
            if w.windowHandle() is not obj or not w.isAncestorOf(self):
                continue
            try:
                return w.windowTitle().endswith(INTERFACE_NAME)
            except RuntimeError:
                continue
        return False

    def eventFilter(self, obj, event):
        # 过滤器挂在 QApplication 上会收到所有对象的事件；面板开关过程
        # 中部分 QWindow 的 C++ 对象已销毁，透传时 PySide 抛 RuntimeError
        # ——过滤器自身绝不能向外抛异常
        try:
            etype = event.type()
            # 非 Delete 相关事件早退:过滤器挂在 QApplication 上,全应用
            # 每个事件都会进来,别为无关事件创建 lambda / 走后续判断
            if etype not in (QEvent.KeyPress, QEvent.ShortcutOverride):
                return super().eventFilter(obj, event)
            if getattr(event, "key", lambda: None)() == Qt.Key_Delete \
                    and self._selected_index is not None \
                    and self._is_own_native_window(obj):
                # Houdini 浮动面板会在鼠标释放后清空部件焦点（focus=None），
                # 此时 Delete 直接投递给原生 QWindow，任何部件处理器都收
                # 不到。若该原生窗口是本面板专属的浮动窗口，视为"删除选定
                # 任务"并在源头消费；停靠形态下事件源是 Houdini 主窗，
                # 归属不明，不认领（见 _is_own_native_window）。
                if etype == QEvent.KeyPress:
                    self._remove_slot(self._selected_index)
                    return True
                if etype == QEvent.ShortcutOverride:
                    return True  # 阻止 Houdini 全局快捷键先吃掉 Delete
            return super().eventFilter(obj, event)
        except RuntimeError:
            return False

    # ── UI 构建 ────────────────────────────────────────────

    def _build_ui(self):
        """构建完整 UI：工具栏 + 滚动槽列表（功能优先，不额外加品牌栏）。"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # ── 工具栏第一行：配置、新建、删除、设置 ──
        toolbar1 = QHBoxLayout()
        toolbar1.setSpacing(4)

        # 配置下拉:放在 start 按钮**前方**,对齐用户"先选配置
        # 再点 Start"的工作流。下拉**只读**列出配置目录下所有现存
        # .json basename(无后缀) —— 不支持在框内键入:Houdini 浮动面板
        # 会在鼠标释放后清空部件焦点,内联编辑不可靠;新建配置统一走
        # 旁边"新建"按钮的输入对话框(独立模态,键盘行为可靠)。
        #
        # 前缀标签 "配置:" 显式标识控件用途(暗色主题下避免与裸 QComboBox
        # 混淆),标签和 combo 配套使用,不可拆分。
        self._config_label = QLabel("配置:")
        self._config_label.setObjectName("configLabel")
        self._config_label.setStyleSheet(
            "color: {}; font-weight: 600; background: transparent;"
            .format(theme.color("TEXT_2"))
        )

        # 用 _NoWheelComboBox：配置切换会重建全部槽（未保存编辑丢失），
        # "鼠标扫过滚轮就换配置"比任务类型下拉的后果更重
        self._config_combo = _NoWheelComboBox()
        self._config_combo.setObjectName("configCombo")
        # 最小宽让位给按钮（窄面板下唯一可压缩项）：工具栏总最小宽超出
        # 面板宽时 QBoxLayout 会把所有项压到最小提示以下，此前 minW=160
        # 也守不住（实测被压到 143），下拉框文字与相邻按钮文字挤在一起
        # 视觉重叠——现在按钮锁定文字宽度（见下方循环），下拉框放到底线
        # 36（仅箭头），自身文字超宽在自己框内裁剪
        self._config_combo.setMinimumWidth(36)
        self._config_combo.setToolTip(
            "选择配置;新建配置用旁边的\"新建\"按钮"
        )
        self._config_combo.currentIndexChanged.connect(self._on_config_changed)
        # 注入 SVG 下拉图标(combo-level stylesheet 覆盖全局,
        # 路径用绝对 URL 避开 Houdini CWD 不可靠)
        self._config_combo.setStyleSheet(_CONFIG_COMBO_ICON_STYLE)

        # "新建"配置:输入名字即切换为当前配置,点"执行"时落盘创建
        new_config_btn = QPushButton("新建")
        new_config_btn.setObjectName("configNewBtn")
        new_config_btn.setToolTip(
            "新建配置:输入名称并确认后,当前配置切换为新名,\n"
            "点\"执行\"时任务保存到该新配置(文件不存在则创建)"
        )
        new_config_btn.setStyleSheet(_TOOLBAR_BTN_STYLE)
        new_config_btn.clicked.connect(lambda: self._on_new_config())

        # "删除"配置:删除下拉当前所选配置(二级确认;物理删除不可恢复)。
        # 删除当前配置后回落本机默认;标记指向被删配置时一并清理
        delete_config_btn = QPushButton("删除")
        delete_config_btn.setObjectName("configDeleteBtn")
        delete_config_btn.setToolTip(
            "删除配置:删除下拉当前所选的配置文件(二级确认,\n"
            "物理删除不可恢复);删除当前配置后回落到本机默认配置"
        )
        delete_config_btn.setStyleSheet(_DELETE_BTN_STYLE)
        delete_config_btn.clicked.connect(self._on_delete_config)

        self._start_btn = QPushButton("执行")
        self._start_btn.setObjectName("startBtn")
        # 关闭 autoDefault / default:避免按 Enter 被转成 Start 触发,
        # 要求 Start 只能**手动鼠标点击**
        self._start_btn.setAutoDefault(False)
        self._start_btn.setDefault(False)
        # 用 lambda 包装避免 Qt clicked(bool) 信号把 False 当作 data 参数传入
        self._start_btn.clicked.connect(lambda: self._on_start())

        auto_fill_btn = QPushButton("自动填充")
        auto_fill_btn.setObjectName("autoFillBtn")
        auto_fill_btn.clicked.connect(lambda: self._on_auto_fill())

        clear_btn = QPushButton("清空")
        clear_btn.setObjectName("clearBtn")
        clear_btn.clicked.connect(lambda: self._on_clear())

        settings_btn = QPushButton("设置")
        settings_btn.setObjectName("settingsBtn")
        settings_btn.clicked.connect(lambda: self._open_settings())
        settings_btn.setStyleSheet(_TOOLBAR_BTN_STYLE)

        # 工具按钮用部件级内联样式（Qt 中优先级最高）保证底色可见
        for btn in (auto_fill_btn, clear_btn):
            btn.setStyleSheet(_TOOLBAR_BTN_STYLE)
        # 按钮锁定文字宽度：窄面板下工具栏溢出时 QBoxLayout 把各项压到
        # 最小提示以下，按钮文字被压缩裁剪、与相邻控件挤在一起——锁定后
        # 第一排的宽度压力由下拉框承担（见 _config_combo 的
        # setMinimumWidth），第二排溢出时由尾部 stretch 与最右按钮裁剪兜底
        for btn in (new_config_btn, delete_config_btn, self._start_btn,
                    auto_fill_btn, clear_btn, settings_btn):
            btn.setMinimumWidth(btn.sizeHint().width())

        # 顺序:配置 → 新建 → 删除   <stretch>   设置
        # （执行/自动填充/清空在第二排数量行——2026-11 用户指定）
        toolbar1.addWidget(self._config_label)
        toolbar1.addWidget(self._config_combo)
        toolbar1.addWidget(new_config_btn)
        toolbar1.addWidget(delete_config_btn)
        toolbar1.addStretch()
        toolbar1.addWidget(settings_btn)

        layout.addLayout(toolbar1)

        # ── 工具栏第二行：任务数量、+、- ──
        toolbar2 = QHBoxLayout()
        toolbar2.setSpacing(4)

        # 任务数量输入框
        self._task_count_label = QLabel("数量:")
        self._task_count_label.setObjectName("taskCountLabel")
        self._task_count_label.setStyleSheet(
            "color: {}; background: transparent;".format(
                theme.color("TEXT_2"))
        )
        self._task_count_input = QLineEdit()
        self._task_count_input.setObjectName("taskCountInput")
        self._task_count_input.setFixedWidth(50)
        self._task_count_input.setAlignment(Qt.AlignCenter)
        self._task_count_input.setToolTip("输入任务数量后按 Enter 或点击空白处确认")
        # 只连 editingFinished：QLineEdit 里按 Enter 会同时触发
        # returnPressed 与 editingFinished，双连同一槽是潜伏的双执行
        # （现槽幂等无害，但后续加入非幂等逻辑就会双份）
        self._task_count_input.editingFinished.connect(self._on_task_count_changed)
        # 让内部编辑器只有点击时才激活，防止自动聚焦导致误输入
        self._task_count_input.setFocusPolicy(Qt.ClickFocus)

        # pane 内 Houdini 全局样式表会压过窗口级 #addBtn/#removeBtn 规则,
        # 同样用部件级内联样式保证底色可见
        add_btn = QPushButton("+")
        add_btn.setObjectName("addBtn")
        add_btn.setFixedSize(32, 26)
        add_btn.setStyleSheet(_SLOT_OP_BTN_STYLE)
        add_btn.clicked.connect(lambda: self._add_slot())

        remove_btn = QPushButton("-")
        remove_btn.setObjectName("removeBtn")
        remove_btn.setFixedSize(32, 26)
        remove_btn.setStyleSheet(_SLOT_OP_BTN_STYLE)
        remove_btn.clicked.connect(lambda: self._remove_slot())

        # 顺序:数量标签 → 数量输入框 → + → - → 〈间距〉→ 执行 → 自动填充
        #   → 清空 <stretch>（三个动作按钮 2026-11 用户指定从第一排移入，
        #   与数量控件之间留固定间距作呼吸感——紧贴加减号太挤）
        toolbar2.addWidget(self._task_count_label)
        toolbar2.addWidget(self._task_count_input)
        toolbar2.addWidget(add_btn)
        toolbar2.addWidget(remove_btn)
        toolbar2.addSpacing(20)
        toolbar2.addWidget(self._start_btn)
        toolbar2.addWidget(auto_fill_btn)
        toolbar2.addWidget(clear_btn)
        toolbar2.addStretch()

        layout.addLayout(toolbar2)

        # ── 槽列表滚动区域 ──
        self._scroll_area = QScrollArea()
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        self._slot_container = QWidget()
        self._slot_layout = QVBoxLayout(self._slot_container)
        self._slot_layout.setContentsMargins(0, 0, 0, 0)
        self._slot_layout.setSpacing(6)
        self._slot_layout.addStretch()  # 将槽推至顶部

        # ── 拖动插入位置指示线 ──
        # 拖动期列表顺序/序号保持不动,只有这条线随光标移动;松手才换位。
        # 作为 _slot_container 的子控件做绝对定位(不参与布局,不挤动任何槽,
        # 否则指示线自己会让 handle 中心漂移、索引计算抖动)。
        self._drop_indicator = QFrame(self._slot_container)
        self._drop_indicator.setObjectName("dropIndicator")
        self._drop_indicator.setFixedHeight(2)
        self._drop_indicator.setStyleSheet(
            "QFrame#dropIndicator {{ background-color: {}; border: none; }}"
            .format(theme.color("ACCENT")))
        self._drop_indicator.hide()

        self._scroll_area.setWidget(self._slot_container)
        # 滚动视口默认 autoFillBackground 会用 palette Base 平铺整片
        # INK_950，把根部的对角渐变在卡片间隙处全部盖平（实机实测）；
        # 关掉它让根 paintEvent 的渐变透出来
        self._scroll_area.viewport().setAutoFillBackground(False)
        layout.addWidget(self._scroll_area)

    def _create_slot_widget(self, index: int, data: dict | None = None) -> QWidget:
        """创建一个任务槽控件。"""
        slot = QWidget()
        slot.setObjectName("taskSlot")
        slot.setAutoFillBackground(True)
        # 锁高：滚动区 setWidgetResizable(True) 会把容器拉到视口大小，
        # 默认 Preferred 会让 slot 在槽数少时撑满空间。Fixed 强制 sizeHint (~42px)
        slot.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

        hbox = QHBoxLayout(slot)
        hbox.setContentsMargins(8, 6, 8, 6)
        hbox.setSpacing(8)

        # ── 序号手柄(可点击选中 + 拖动重排)──
        # 关键:第一个位置参数是"任务槽"本身(同时也是 Qt parent),不是序号文字。
        # 之前误传 str(index+1) 导致 handlePressed 发出的 slot 是字符串,
        # handler 里 list.index(str) 抛 ValueError 提前返回,选中/拖动全失效。
        idx_label = _SlotHandle(slot)
        idx_label._owner_window = self
        idx_label.setText(str(index + 1))
        idx_label.setFixedWidth(32)
        idx_label.setStyleSheet("font-weight: 600; font-size: 14px;")
        idx_label.handlePressed.connect(self._on_handle_pressed)
        idx_label.handleMoved.connect(self._on_handle_moved)
        idx_label.handleReleased.connect(self._on_handle_released)
        # 把 handle 引用存到 slot 上,让 _add_slot 能 append 到 _slot_handles
        # 替掉 findChild 热路径;handle 生命周期 = slot 生命周期,无泄漏
        slot._handle = idx_label

        # ── 类型下拉框 ──
        # 收短(160→120),让 node_path 获得更多横向空间
        # 用 _NoWheelComboBox 替 QComboBox,屏蔽 hover 滚轮循环选项
        combo = _NoWheelComboBox()
        combo.setObjectName("taskType")
        # 顺序即任务类型索引: 0按钮点击 1Flipbook 2Webhook 3打开DW
        # 4跨应用执行，与 stacked 页序号一一对应(Flipbook 除外,见下方
        # 占位页)。新增类型必须同步 _collect_data / _populate_slot_from_data
        # / task_types / data_manager.deserialize_params / 引擎派发五处。
        combo.addItems(["按钮点击", "Flipbook", "Webhook", "打开DW",
                        "跨应用执行"])
        combo.setFixedWidth(120)

        # ── 参数区域（QStackedWidget）── 尺寸提示只认当前页：槽高随类型 ──
        stacked = _PageSizedStacked()
        stacked.setObjectName("paramsStacked")

        # Page 0: 按钮点击
        page0 = QWidget()
        p0_layout = QHBoxLayout(page0)
        p0_layout.setContentsMargins(0, 0, 0, 0)
        p0_layout.setSpacing(4)
        parm_path_le = _ParmPathLineEdit()
        parm_path_le.setObjectName("parmPath")
        parm_path_le.setPlaceholderText("参数路径")
        p0_layout.addWidget(parm_path_le)
        stacked.addWidget(page0)

        # Page 1: 占位页 —— Flipbook 的参数控件在 stacked 之外
        # (flipbook_widget),占位保证 stacked 页序号与任务类型 combo
        # 索引对齐,_on_type_changed 才能直接 setCurrentIndex(idx)
        stacked.addWidget(QWidget())

        # Page 2: HomeAssistant Webhook（放入 stacked，与按钮点击宽度相近）
        page2 = QWidget()
        p2_layout = QHBoxLayout(page2)
        p2_layout.setContentsMargins(0, 0, 0, 0)
        p2_layout.setSpacing(4)
        webhook_url_le = QLineEdit()
        webhook_url_le.setObjectName("webhookUrl")
        webhook_url_le.setPlaceholderText("Webhook URL")
        p2_layout.addWidget(webhook_url_le)
        stacked.addWidget(page2)

        # Page 3: 打开DW —— 无任务参数,软件路径在应用级配置文件中设置。
        # 提示标签兼作软件路径检测的红框载体（2026-12 用户要求 DW 也要
        # 检测路径）：颜色/边框走 styles.py 的 ID 选择器,不能用内联样式
        # ——内联会盖住红框规则。常态透明边框 + 与输入框同几何的 padding,
        # 文字左缘和其它页的输入框文字对齐,标红时零位移（页高仍由两行
        # 的 page4 决定,不改变槽高）
        page3 = QWidget()
        p3_layout = QHBoxLayout(page3)
        p3_layout.setContentsMargins(0, 0, 0, 0)
        p3_layout.setSpacing(4)
        dw_hint = QLabel("启动 Deadline Worker")
        dw_hint.setObjectName("openDWHint")
        dw_hint.setToolTip(
            "软件路径在配置文件中设置:\n"
            + AutomationDataManager.get_app_config_path()
        )
        p3_layout.addWidget(dw_hint)
        stacked.addWidget(page3)

        # Page 4: 跨应用执行 —— 工程路径 / Houdini 版本 / 配置文件
        # （2026-11 用户逐轮拍板：参数栏严格三个选项，两行布局；第二行两个
        # 下拉等宽，窄面板里不互相挤）
        #
        # 控件高度不钉：输入类控件的高度由样式表统一（qss.py 的
        # min-height 28px + 内边距 + 边框 = 38px）。**不要对它们
        # setFixedHeight(小于这个值)**——样式表的 min-height 会把控件的
        # 最小高度抬回 38、而 setFixedHeight 只把最大高度压到 22，min > max
        # 时布局按 38 排行高、摆放时却按 22 在行内垂直居中（下沉 8px）、
        # 最后又被最小高度撑回 38：两行整体下移，第二行底部被页边界裁掉
        # （2026-12 用户截图「边框重叠、下面没显示完」；22px 紧凑两行是
        # 品牌统一之前的旧设计，min-height 进来之后就没真正生效过）。
        page4 = QWidget()
        p4_layout = QVBoxLayout(page4)
        p4_layout.setContentsMargins(0, 0, 0, 0)
        # 行间留 4px 缝：行距 0 时上下两行的红框（字段级 htInvalid，各 2px）
        # 会贴成一条 4px 粗线（2026-12 用户反馈「边框重叠」）
        p4_layout.setSpacing(4)

        ext_row1 = QHBoxLayout()
        ext_row1.setContentsMargins(0, 0, 0, 0)
        ext_row1.setSpacing(3)
        ext_hip_le = QLineEdit()
        ext_hip_le.setObjectName("externalHipPath")
        ext_hip_le.setPlaceholderText("工程路径 (.hip)")
        # 复用 Flipbook 的文件夹图标按钮（22×22）。不再用「浏览…」文字
        # 按钮：窄面板里文字被裁切，且图标按钮给路径框让出宽度。
        ext_browse_btn = QPushButton()
        ext_browse_btn.setObjectName("externalBrowseBtn")
        ext_browse_btn.setFixedSize(22, 22)
        ext_browse_btn.setToolTip("选择要用哪个 .hip 工程执行（绝对路径）")
        _folder = _folder_icon_cached()
        if _folder is not None:
            ext_browse_btn.setIcon(_folder)
        ext_browse_btn.setIconSize(QSize(18, 18))
        ext_browse_btn.setStyleSheet(_SLOT_ICON_BTN_STYLE)
        ext_row1.addWidget(ext_hip_le, 1)
        ext_row1.addWidget(ext_browse_btn)

        ext_row2 = QHBoxLayout()
        ext_row2.setContentsMargins(0, 0, 0, 0)
        ext_row2.setSpacing(3)
        ext_app_combo = _NoWheelComboBox()
        ext_app_combo.setObjectName("externalApp")
        # 版本列表由应用级配置 Automation_Config.json 的 apps 键驱动
        # （与 dw_exe_path 同一文件、同一 JsonStore）：
        # itemText = 显示名，itemData = 存进任务 JSON 的 app_id
        for _app in ext.discover_apps():
            ext_app_combo.addItem(_app["id"], _app["id"])
        ext_app_combo.setPlaceholderText("请在 Automation_Config.json 配置版本")
        # 横向尺寸提示设为 Ignored：宽度只由拉伸因子决定，不按内容算（见下方
        # 第二行的布局说明）；纵向策略原样保留，控件高度仍由样式表统一
        _app_policy = ext_app_combo.sizePolicy()
        _app_policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        ext_app_combo.setSizePolicy(_app_policy)
        ext_app_combo.setMinimumWidth(96)
        ext_app_combo.setToolTip(
            "版本列表来自 {} 的 apps 键（可自行增删改）".format(
                ext.apps_config_path()))
        ext_cfg_combo = _NoWheelComboBox()
        ext_cfg_combo.setObjectName("externalConfig")
        ext_cfg_combo.setMinimumWidth(36)  # 唯一让位项，窄面板防挤压
        # 第二行 = 版本 / 配置两个弹性下拉（各占一份拉伸）+ 执行模式固定下拉。
        # 两个弹性下拉的横向尺寸提示都是 Ignored，由拉伸因子**平分**执行模式
        # 之外的剩余宽度。不这样做时 Qt 6 会把内容宽度当「本分」：版本下拉
        # 的占位文字约 300px、配置下拉的提示随最长的配置名变长——挤进执行
        # 模式下拉之后，让不出宽度的只剩最小 36px 的配置下拉（实测面板最窄
        # 时它只剩一个箭头）。Ignored 之后结果不随占位文字 / 配置名长短变。
        _cfg_policy = ext_cfg_combo.sizePolicy()
        _cfg_policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        ext_cfg_combo.setSizePolicy(_cfg_policy)
        ext_cfg_combo.setPlaceholderText("无配置文件")
        ext_cfg_combo.setToolTip("该工程 $HIP/HouTools_cfg/Automation_json/ 下的配置")
        # 执行模式（2026-12-13 用户拍板）：界面模式照旧打开 Houdini 窗口；
        # 无头模式用该版本同目录的 hython 跑，不打开 Houdini 界面，进度画在
        # 它自己的控制台窗口里——配置里的 Flipbook 任务会被跳过（没有
        # 视口），其余任务照常执行
        ext_mode_combo = _NoWheelComboBox()
        ext_mode_combo.setObjectName("externalMode")
        for _mode_value, _mode_label in MODE_LABELS:
            ext_mode_combo.addItem(_mode_label, _mode_value)
        ext_mode_combo.setToolTip(
            "运行方式：\n"
            "界面模式 — 打开该版本的 Houdini 窗口执行，所有任务可用；\n"
            "无头模式 — 用同目录的 hython 执行，不打开 Houdini 界面，进度\n"
            "显示在一个控制台窗口里；配置里的 Flipbook 任务会被跳过（没有\n"
            "视口），其余任务照常执行。")
        ext_row2.addWidget(ext_app_combo, 1)
        ext_row2.addWidget(ext_cfg_combo, 1)
        ext_row2.addWidget(ext_mode_combo)
        p4_layout.addLayout(ext_row1)
        p4_layout.addLayout(ext_row2)
        stacked.addWidget(page4)

        # ── 值稳定点：配置下拉刷新 + 三个字段的红框评估 ──
        # 检测时机（2026-12 用户拍板）：工程路径回车/失焦（editingFinished）、
        # 换选版本、浏览选完、用户切到本类型 → 立即；焦点还留在输入框里 →
        # 停手 600ms（_collect_data 读取前兜底）。绝不挂在 textChanged 上
        # ——逐键访问磁盘既闪红又拖慢打字。全表见 _settle_external_slot
        def _on_ext_settled(*_args, force: bool = False,
                            refresh_configs: bool = False):
            try:
                self._settle_external_slot(
                    slot, force=force, refresh_configs=refresh_configs)
            except RuntimeError as exc:
                # 正常情况下走不到（信号派发间隙槽不会被销毁），走到了
                # 就是真异常——留痕不静默
                logger.warning("Automation: 跨应用字段稳定处理失败: %s", exc)

        def _on_ext_browse():
            # 只用系统原生文件对话框。旧实现先开 Houdini chooser、用户点
            # 关闭后又弹一次系统对话框，是明确的双重弹窗 bug（2026-11 反馈）。
            try:
                path, _ = QFileDialog.getOpenFileName(
                    slot, "选择 Houdini 工程", "",
                    "Houdini 工程 (*.hip *.hipnc *.hiplc);;所有文件 (*)")
            except Exception as exc:
                logger.debug("系统文件对话框失败: %s", exc)
                return
            if path:
                ext_hip_le.setText(os.path.normpath(path))
                # 用户显式重选工程 = 无条件重测该槽、重新枚举配置下拉。
                # 重选同一个文件同样刷新：目标工程的配置是后来才建好时，
                # 这里是手工刷新入口
                _on_ext_settled(force=True, refresh_configs=True)

        ext_browse_btn.clicked.connect(lambda: _on_ext_browse())

        # 打开DW：用户切到本类型时立即检测软件路径（路径在应用级配置里，
        # 面板改不了——其余时机都是强制点，见 _settle_dw_slot）
        def _on_dw_settled():
            try:
                self._settle_dw_slot(
                    slot, AutomationDataManager.load_dw_exe_path())
            except RuntimeError as exc:
                # 正常情况下走不到，走到了就是真异常——留痕不静默
                logger.warning("Automation: 打开DW 路径检测失败: %s", exc)

        # Flipbook — 独立 widget，不放入 stacked（避免宽度被拉大）
        flipbook_widget = QWidget()
        p1_main_layout = QVBoxLayout(flipbook_widget)
        p1_main_layout.setContentsMargins(0, 0, 0, 0)
        p1_main_layout.setSpacing(2)

        # 第一行：帧范围
        fr_row = QHBoxLayout()
        fr_row.setSpacing(4)
        fr_label = QLabel("帧:")
        fr_label.setStyleSheet(
            "color: {}; background: transparent;".format(
                theme.color("TEXT_2")))
        start_frame_le = QLineEdit("$RFSTART")
        start_frame_le.setObjectName("flipbookStartFrame")
        start_frame_le.setPlaceholderText("起始帧")
        start_frame_le.setFixedWidth(80)
        tilde_label = QLabel("~")
        tilde_label.setStyleSheet(
            "color: {}; background: transparent;".format(
                theme.color("TEXT_2")))
        end_frame_le = QLineEdit("$RFEND")
        end_frame_le.setObjectName("flipbookEndFrame")
        end_frame_le.setPlaceholderText("结束帧")
        end_frame_le.setFixedWidth(80)
        save_to_disk_cb = QCheckBox("保存到磁盘")
        save_to_disk_cb.setObjectName("flipbookSaveToDisk")
        save_to_disk_cb.setChecked(True)
        fr_row.addWidget(fr_label)
        fr_row.addWidget(start_frame_le)
        fr_row.addWidget(tilde_label)
        fr_row.addWidget(end_frame_le)
        fr_row.addWidget(save_to_disk_cb)
        fr_row.addStretch()

        # 第二行：输出路径
        out_row = QHBoxLayout()
        out_row.setSpacing(4)
        out_label = QLabel("输出:")
        out_label.setStyleSheet(
            "color: {}; background: transparent;".format(
                theme.color("TEXT_2")))
        output_path_le = QLineEdit("$HIP/FlipBook/$HIPNAME/$HIPNAME.$F4.jpg")
        output_path_le.setObjectName("flipbookOutputPath")
        output_path_le.setPlaceholderText("输出路径")
        open_folder_btn = QPushButton()
        open_folder_btn.setObjectName("flipbookOpenFolder")
        open_folder_btn.setFixedSize(22, 22)
        open_folder_btn.setToolTip("打开输出路径文件夹")
        folder_icon = _folder_icon_cached()
        if folder_icon is not None:
            open_folder_btn.setIcon(folder_icon)
        open_folder_btn.setIconSize(QSize(18, 18))
        open_folder_btn.setStyleSheet(_SLOT_ICON_BTN_STYLE)
        out_row.addWidget(out_label)
        out_row.addWidget(output_path_le, 1)
        out_row.addWidget(open_folder_btn)

        p1_main_layout.addLayout(fr_row)
        p1_main_layout.addLayout(out_row)
        flipbook_widget.hide()  # 默认隐藏

        # ── 跳转按钮（仅按钮点击任务显示）──
        def _on_jump():
            node_path = _split_parm_path(parm_path_le.text())[0]
            self._jump_to_node(node_path)

        jump_btn = QPushButton()
        jump_btn.setObjectName("slotJumpBtn")
        jump_btn.setFixedSize(22, 22)
        jump_btn.setToolTip("在网络编辑器中跳转到该任务的目标节点")
        jump_icon = _jump_icon_cached()
        if jump_icon is not None:
            jump_btn.setIcon(jump_icon)
            jump_btn.setIconSize(QSize(16, 16))
        else:  # QtSvg 缺失/渲染失败：回退旧文字箭头
            jump_btn.setText("→")
        jump_btn.setStyleSheet(_SLOT_ICON_BTN_STYLE)
        jump_btn.clicked.connect(lambda: _on_jump())

        # ── 启用勾选框 / 丢失标签 ──
        # 引用节点丢失时勾选框换成红色「丢失」二字（2026-11 用户拍板）：
        # 丢失只是视觉态，不动数据——勾选框隐藏不销毁，_collect_data 照常
        # 读取，用户的启用勾选不丢；路径恢复后勾选框原样回来
        enabled_cb = QCheckBox("启用")
        enabled_cb.setObjectName("slotEnabled")
        enabled_cb.setChecked(True)
        missing_label = QLabel("丢失")
        missing_label.setObjectName("slotMissing")
        missing_label.setStyleSheet(
            "QLabel#slotMissing {{ color: {error}; background: transparent;"
            " font-weight: 600; }}".format(error=theme.color("ERROR")))
        missing_label.setToolTip(
            "引用的节点不存在（可能已被删除，或改名后工程未保存）")
        missing_label.hide()

        # ── 组装 ──
        hbox.addWidget(idx_label)
        hbox.addWidget(combo)
        # 参数区吸收剩余宽度：否则类型 combo 只有自身 sizeHint，
        # 路径框右侧留出一大片空白（视觉上像断开的黑条）
        hbox.addWidget(stacked, 1)
        hbox.addWidget(flipbook_widget, 1)
        hbox.addWidget(jump_btn)
        hbox.addWidget(enabled_cb)
        hbox.addWidget(missing_label)

        # ── 信号：切换类型时 show/hide ──
        def _on_type_changed(idx):
            jump_btn.setVisible(idx == 0)  # 仅按钮点击任务可跳转
            self._mark_dirty()  # 类型切换=编辑；装载期由 _dirty_loading 抑制
            if idx == 1:  # Flipbook
                stacked.hide()
                flipbook_widget.show()
            else:  # 按钮点击 / Webhook / 打开DW / 跨应用执行 / 未知类型占位
                flipbook_widget.hide()
                stacked.show()
                stacked.setCurrentIndex(idx)
            if idx == _EXTERNAL_RUN_IDX and not self._dirty_loading:
                # 用户切到跨应用执行：该选项一打开就检测（版本下拉当前选中
                # 项的 exe、已填的工程路径）。装载期的程序化切换不走这里——
                # 由 _load_data 末尾的强制评估覆盖
                _on_ext_settled()
            elif idx == _OPEN_DW_IDX and not self._dirty_loading:
                _on_dw_settled()  # 同上：切到打开DW 即检测软件路径

        combo.currentIndexChanged.connect(_on_type_changed)

        # ── 信号：打开输出路径文件夹 ──
        def _on_open_folder():
            raw_path = output_path_le.text().strip()
            if not raw_path:
                return
            # 展开 $HIP 等表达式
            resolved = raw_path
            try:
                import hou
                resolved = hou.text.expandString(raw_path)
            except Exception as exc:
                # 展开失败保留原字面量（无头/变量未定义），isdir 会如实
                # 报"文件夹不存在"
                logger.debug("expandString failed for %r: %s", raw_path, exc)
            # 取父目录（文件路径 → 所在文件夹）
            if os.path.splitext(resolved)[1]:
                folder = os.path.dirname(resolved)
            else:
                folder = resolved
            if not folder or not os.path.isdir(folder):
                dialogs.warn(
                    slot, "路径不存在",
                    f"输出路径的文件夹不存在：\n{folder}"
                )
                return
            try:
                subprocess.Popen(["explorer", os.path.normpath(folder)])
            except OSError as exc:
                logger.warning("explorer 启动失败: %s", exc)
                dialogs.warn(slot, "打开文件夹失败",
                             f"无法启动文件资源管理器:\n{exc}")

        open_folder_btn.clicked.connect(lambda: _on_open_folder())

        # ── 填充数据（加载时）──
        if data is not None:
            self._dirty_loading += 1
            try:
                self._populate_slot_from_data(
                    slot, data,
                    combo, stacked, flipbook_widget,
                    parm_path_le,
                    start_frame_le, end_frame_le, output_path_le, save_to_disk_cb,
                    webhook_url_le,
                    ext_hip_le, ext_app_combo, ext_cfg_combo,
                    enabled_cb,
                )
            finally:
                self._dirty_loading -= 1

        # 自动保存接线：值编辑入口汇入 _mark_dirty。接线在 populate 之后
        # ——装载期 setText/setChecked 的信号天然不进脏标记
        for _name in ("parmPath", "webhookUrl", "flipbookStartFrame",
                      "flipbookEndFrame", "flipbookOutputPath",
                      "externalHipPath"):
            _le = slot.findChild(QLineEdit, _name)
            if _le is not None:
                _le.textChanged.connect(self._mark_dirty)
        for _name in ("slotEnabled", "flipbookSaveToDisk"):
            _cb = slot.findChild(QCheckBox, _name)
            if _cb is not None:
                _cb.toggled.connect(self._mark_dirty)
        # 跨应用执行：版本/配置/模式下拉改动也算编辑。配置下拉的枚举与三个
        # 字段的红框评估不再挂 textChanged（原先逐键枚举外部工程的配置），
        # 统一走值稳定点 _settle_external_slot：工程路径回车/失焦立即，
        # 焦点留在框里则停手 600ms 由 _collect_data 读取前兜底
        for _name in ("externalApp", "externalConfig", "externalMode"):
            _cb = slot.findChild(QComboBox, _name)
            if _cb is not None:
                _cb.currentIndexChanged.connect(self._mark_dirty)
        # editingFinished = 回车，或失焦且内容确实变过（内容没变不发——
        # 失焦不会多检测）。只连 editingFinished：QLineEdit 里按 Enter 会
        # 同时触发 returnPressed 与 editingFinished，双连同一槽是潜伏的
        # 双执行（任务数量框同款约定）。activated 只响应用户换选版本 /
        # 模式（模式决定检查 exe 还是 hython），程序化 setCurrentIndex 不触发
        ext_hip_le.editingFinished.connect(_on_ext_settled)
        ext_app_combo.activated.connect(_on_ext_settled)
        ext_mode_combo.activated.connect(_on_ext_settled)

        return slot

    @staticmethod
    def _populate_slot_from_data(
        slot, data, combo, stacked, flipbook_widget,
        parm_path_le,
        start_frame_le, end_frame_le, output_path_le, save_to_disk_cb,
        webhook_url_le,
        ext_hip_le, ext_app_combo, ext_cfg_combo,
        enabled_cb,
    ):
        """根据 dict 数据填充一个已创建的槽控件。"""
        # 缺 type 字段与未知类型同路：静默默认 BUTTON_CLICK 会在首次 Start
        # 保存时把原始 params 形状永久改坏（TaskItem.from_dict 对缺 type
        # 也是报错跳过，行为闭环一致）
        type_str = data.get("type")
        params = data.get("params", {})
        if not isinstance(params, dict):
            # load() 已就地归一，这里兜直喂脏数据的路径：truthy 非 dict
            # 的 .get() 会 AttributeError 沿 _add_slot → _load_data →
            # __init__ 逃逸，面板创建不出来
            logger.warning("任务 %r 的 params 不是对象，按空参数处理: %r",
                           data.get("type"), params)
            params = {}
        # 布尔/字符串经 as_bool/str() 归一：不归一会让 "false" 这类
        # truthy 字符串把复选框勾上（下次保存把"禁用"反转回"启用"）、
        # 数字喂 setText 抛 TypeError
        enabled = as_bool(data.get("enabled", True), True)

        # setCurrentIndex 会触发 _on_type_changed 信号，自动处理 show/hide
        if type_str == "BUTTON_CLICK":
            combo.setCurrentIndex(0)
            parm_path_le.setText(_combine_parm_path(
                str(params.get("node_path") or ""),
                str(params.get("parm_name") or ""),
            ))
        elif type_str == "FLIPBOOK":
            combo.setCurrentIndex(1)
            start_frame_le.setText(str(params.get("start_frame") or "$RFSTART"))
            end_frame_le.setText(str(params.get("end_frame") or "$RFEND"))
            output_path_le.setText(str(params.get("output_path")
                                       or "$HIP/FlipBook/$HIPNAME/$HIPNAME.$F4.jpg"))
            save_to_disk_cb.setChecked(
                as_bool(params.get("save_to_disk", True), True))
        elif type_str == "HOME_ASSISTANT":
            combo.setCurrentIndex(2)
            webhook_url_le.setText(str(params.get("webhook_url") or ""))
        elif type_str == "OPEN_DW":
            combo.setCurrentIndex(3)  # 无参数页,占位提示见 page3
        elif type_str == "EXTERNAL_RUN":
            combo.setCurrentIndex(4)  # page4：工程路径/版本/配置文件
            hip_path = str(params.get("hip_path") or "")
            ext_hip_le.setText(hip_path)
            app_id = str(params.get("app_id") or "")
            if app_id:
                idx = ext_app_combo.findData(app_id)
                if idx < 0:
                    # 版本配置里已删掉该 id：仍显示出来，别悄悄丢数据；
                    # 执行时会由 resolve_exe 给出明确报错
                    ext_app_combo.addItem(app_id, app_id)
                    idx = ext_app_combo.count() - 1
                ext_app_combo.setCurrentIndex(idx)
            # 执行模式：旧任务没有 mode 字段 → 界面模式（与旧行为零变化）
            mode_cb = slot.findChild(QComboBox, "externalMode")
            if mode_cb is not None:
                mode_cb.setCurrentIndex(
                    max(mode_cb.findData(
                        normalize_mode(params.get("mode", ""))), 0))
            # 装载期显式刷一次：值稳定点的接线在 populate 之后，此刻还没有
            # 信号可用；外部工程的配置不来自当前 $HIP
            _fill_external_configs(
                ext_cfg_combo, hip_path,
                str(params.get("config_name") or ""))
            # 装载期已枚举过该工程的配置：记进槽的稳定态缓存，_load_data
            # 末尾的强制评估不再重复枚举（强制只重测版本与工程路径）
            _memo = getattr(slot, "_ht_ext", None)
            slot._ht_ext = dict(_memo or {}, hip=ext_hip_le.text().strip())
        else:
            # 未知任务类型(新版数据被旧版面板打开/手工编辑)或缺失 type
            # 字段：绝不静默落到默认 BUTTON_CLICK —— 那会把原始数据悄悄
            # 改坏。渲染为禁用占位,原始 dict 挂在槽上由 _collect_data 原样
            # 透传,Start 落盘不破坏数据。
            logger.warning("未知或缺失任务类型: %r(原始数据已保留,该槽只读)",
                           type_str)
            slot._raw_data = dict(data)
            # 本槽的 combo 独立追加占位项并切过去:setCurrentIndex 触发
            # _on_type_changed(5) 自动隐藏跳转按钮、切到追加的占位页
            # （stacked 也同步 addWidget，索引自动对齐）,随后禁用下拉,
            # 杜绝用户改类型把原始数据弄丢
            combo.addItem("未知类型")
            hint_page = QWidget()
            hint_layout = QHBoxLayout(hint_page)
            hint_layout.setContentsMargins(0, 0, 0, 0)
            hint_label = QLabel("未知类型（原始数据已保留）")
            hint_label.setStyleSheet(
                "color: {}; background: transparent;".format(
                    theme.color("TEXT_3")))
            hint_layout.addWidget(hint_label)
            stacked.addWidget(hint_page)
            combo.setCurrentIndex(combo.count() - 1)
            combo.setEnabled(False)

        enabled_cb.setChecked(enabled)

    # ── 槽管理 ─────────────────────────────────────────────

    def _on_task_count_changed(self):
        """用户在数量输入框输入新数值后按 Enter，调整任务槽数量。"""
        text = self._task_count_input.text().strip()
        if not text:
            return
        try:
            new_count = int(text)
        except ValueError:
            # 输入无效，恢复为当前数量
            self._update_task_count_input()
            return
        # 夹到 1..500:界面语义上始终保底 1 个空槽(0 个槽无法操作),
        # 上限防手滑输入超大数一次性创建海量控件把界面卡死
        new_count = max(1, min(500, new_count))
        current_count = len(self._slot_widgets)
        if new_count == current_count:
            return
        # 批量操作时跳过 _add_slot/_remove_slot 中的单次更新，最后统一刷新
        self._skip_count_update = True
        try:
            if new_count > current_count:
                for _ in range(new_count - current_count):
                    self._add_slot()
            else:
                for _ in range(current_count - new_count):
                    self._remove_slot()
        finally:
            self._skip_count_update = False
        self._update_task_count_input()
        self._mark_dirty()  # 数量调整=用户编辑（含增删后的净变化）

    def _update_task_count_input(self):
        """更新数量输入框显示当前任务槽数量。"""
        self._task_count_input.setText(str(len(self._slot_widgets)))

    def _add_slot(self, data: dict | None = None):
        """追加一个新槽。"""
        index = len(self._slot_widgets)
        slot = self._create_slot_widget(index, data)
        self._slot_widgets.append(slot)
        # 同步 append handle(平行列表,_renumber / _insertion_gap_at_global_y 用)
        self._slot_handles.append(slot._handle)
        # 插入到 stretch 之前
        self._slot_layout.insertWidget(self._slot_layout.count() - 1, slot)
        self._renumber_slots()
        # 批量操作时跳过，最后由调用方统一刷新
        if not getattr(self, '_skip_count_update', False):
            self._update_task_count_input()
            self._mark_dirty()  # 单个新增=用户编辑；批量由调用方统一标记

    def _remove_slot(self, index: int | None = None) -> None:
        """移除指定索引的槽(默认末尾,兼容工具栏 - 按钮)。

        Args:
            index: 要移除的槽索引;``None`` 表示末尾(工具栏 - 按钮的行为)。

        边界:
        - 列表为空:no-op
        - 索引越界:no-op
        - 删除后自动调整 ``_selected_index``(被删则清空,大于被删索引则 -1)
        """
        if not self._slot_widgets:
            return
        if index is None:
            index = len(self._slot_widgets) - 1
        if not (0 <= index < len(self._slot_widgets)):
            return

        # 拖动中删除:先复位拖拽状态(等效 _on_handle_released 的清理段),
        # 否则手柄上的鼠标捕获和悬空的 _drag_source_index 会在删除后继续
        # 响应 move/release,造成幽灵重排。删的是拖动源槽时整体复位;
        # 删的是源槽之前的槽时源索引前移一格,后续 move 才不会错位。
        # 插入缺口是按下标算的,删除后必然过期,一并隐藏指示线。
        if self._drag_source_index is not None:
            self._hide_drop_indicator()
            if index == self._drag_source_index:
                handle = self._slot_handles[index]
                try:
                    if QApplication.mouseGrabber() is handle:
                        handle.releaseMouse()
                except RuntimeError:
                    pass  # C++ 对象已销毁,捕获随析构自动释放
                handle.setCursor(Qt.OpenHandCursor)
                self._reset_drag_state()
            elif index < self._drag_source_index:
                self._drag_source_index -= 1

        slot = self._slot_widgets.pop(index)
        self._slot_handles.pop(index)  # 同步 pop handle
        self._slot_layout.removeWidget(slot)
        slot.deleteLater()

        # 调整选中索引
        if self._selected_index is not None:
            if self._selected_index == index:
                self._selected_index = None
            elif self._selected_index > index:
                self._selected_index -= 1

        # _last_selected_index 也要跟着挪(否则下次更新会用错槽)
        if self._last_selected_index is not None:
            if self._last_selected_index == index:
                self._last_selected_index = None
            elif self._last_selected_index > index:
                self._last_selected_index -= 1

        self._renumber_slots()
        self._update_selection_style()
        # 批量操作时跳过，最后由调用方统一刷新
        if not getattr(self, '_skip_count_update', False):
            self._update_task_count_input()
            self._mark_dirty()  # 单个删除=用户编辑；批量由调用方统一标记

    def _insert_slot_at(self, index: int) -> None:
        """在指定位置插入一个空任务槽（右键菜单"上方/下方插入"用）。"""
        index = max(0, min(index, len(self._slot_widgets)))
        slot = self._create_slot_widget(index)
        self._slot_widgets.insert(index, slot)
        self._slot_handles.insert(index, slot._handle)
        self._slot_layout.insertWidget(index, slot)
        self._renumber_slots()
        self._select_slot(index)
        self._update_task_count_input()
        self._mark_dirty()  # 右键插入=用户编辑

    def _renumber_slots(self):
        """更新所有槽的序号(序号手柄的文字)。

        用 ``_slot_handles`` 平行列表替原来 ``findChild`` 树走 ——
        ``_renumber_slots`` 会在增/删/拖动结束时调,O(N×M) → O(N)。
        """
        for i, handle in enumerate(self._slot_handles):
            handle.setText(str(i + 1))

    # ── 节点跳转 ───────────────────────────────────────────

    def _jump_to_node(self, node_path: str) -> None:
        """在网络编辑器中跳转到节点（与 Houdini 自带跳转行为一致）。

        实现已迁 houtools/ui/networknav.py（Video to Sequence 的媒体来源
        跳转按钮复用同款）；空路径文案是任务语境的，经 empty_message
        保持原文。
        """
        _networknav_jump(
            node_path, prefix="Automation", empty_message="Automation: 该任务未填写参数路径")

    # ── 选中(单击手柄) ─────────────────────────────────────

    def _select_slot(self, index: int) -> None:
        """选中指定索引的槽(单选)。

        已选中同一索引则 no-op。索引越界忽略。选中后通过
        ``_update_selection_style`` 刷新视觉。
        """
        if not (0 <= index < len(self._slot_widgets)):
            return
        if self._selected_index == index:
            return
        self._selected_index = index
        self._update_selection_style()

    def _update_selection_style(self) -> None:
        """根据 ``_selected_index`` **差量更新**槽的 ``selected`` 动态属性。

        拖动期 N 次 unpolish/polish → 2 次:仅重绘 prev 槽(False) + curr 槽(True)。
        prev/curr 索引相同时完全 no-op(连 setProperty 都不调)。

        配合 ``styles.py`` 的 ``QWidget#taskSlot[selected="true"]`` 选择器
        实现选中视觉。Qt 不会自动检测动态属性变化,所以需要 unpolish + polish
        强制重评估。
        """
        prev = self._last_selected_index
        curr = self._selected_index
        if prev == curr:
            return
        if prev is not None and 0 <= prev < len(self._slot_widgets):
            s = self._slot_widgets[prev]
            s.setProperty("selected", False)
            s.style().unpolish(s)
            s.style().polish(s)
        if curr is not None and 0 <= curr < len(self._slot_widgets):
            s = self._slot_widgets[curr]
            s.setProperty("selected", True)
            s.style().unpolish(s)
            s.style().polish(s)
        self._last_selected_index = curr

    # ── 拖动重排(按住手柄拖动) ──────────────────────────────

    def _on_handle_pressed(self, slot: QWidget, global_pos: QPoint) -> None:
        """手柄被按下:选中该槽 + 准备拖动(尚未激活,等超过阈值) + 应用"抬起"样式。"""
        # 用 ``is`` 身份比较(不依赖 QWidget.__eq__,QWidget 的 __eq__ 语义不一定身份比较)
        index = None
        for i, s in enumerate(self._slot_widgets):
            if s is slot:
                index = i
                break
        if index is None:
            return
        self._select_slot(index)
        self._drag_source_index = index
        self._drag_press_pos = global_pos
        self._drag_active = False
        # 新一次拖动开始:清掉上一次可能残留的插入缺口/指示线
        self._hide_drop_indicator()
        # 加阴影 + CSS dragging 状态,视觉上"浮起来"
        self._apply_drag_effect(slot, True)

    def _on_handle_moved(self, slot: QWidget, global_pos: QPoint) -> None:
        """手柄被拖动:超过阈值后只更新插入位置指示线。

        **拖动期不移动任何槽**——列表顺序与序号保持原样,只有指示线随
        光标移动;真正换位在 release 时一次完成(2026-11 用户指定:
        拖动时不改变序号,松手后才改变序号)。
        """
        if self._drag_source_index is None or self._drag_press_pos is None:
            return
        if not self._drag_active:
            # 距离按下点 < 阈值 → 仍认作点击,不算拖动
            if (global_pos - self._drag_press_pos).manhattanLength() < self._drag_threshold:
                return
            self._drag_active = True
        # 只记录缺口 + 画线;_drag_source_index 全程不变
        gap = self._insertion_gap_at_global_y(global_pos.y())
        self._drop_gap = gap
        self._show_drop_indicator(gap)

    def _on_handle_released(self, slot: QWidget, global_pos: QPoint) -> None:
        """手柄松开:应用最终换位 + 统一刷新序号。

        拖动期列表没动过,这里把 release 时记录的插入缺口换算成目标索引
        一次完成 ``_move_slot``;实际发生换位才算编辑(``_mark_dirty``)。
        """
        if self._drag_source_index is None:
            return
        # 移除阴影 + dragging 状态
        self._apply_drag_effect(slot, False)
        source = self._drag_source_index
        gap = self._drop_gap
        self._hide_drop_indicator()

        moved = False
        if self._drag_active and gap is not None:
            # 缺口 → 目标槽索引:从缺口之后移除,落点整体前移一格
            to_index = gap - 1 if gap > source else gap
            if 0 <= to_index < len(self._slot_widgets) and to_index != source:
                self._move_slot(source, to_index)
                moved = True
        # 拖动结束后统一刷一次序号(拖动期不刷新);原地放下时是等值重写,
        # 顺带兜住拖动期间删除/插入造成的过期标签
        self._renumber_slots()
        if moved:
            self._mark_dirty()  # 实际换位=编辑(仅点击/原地放下不写盘)

        self._reset_drag_state()

    def _apply_drag_effect(self, slot: QWidget, enabled: bool) -> None:
        """应用 / 移除"抬起"拖动视觉效果。

        视觉组合:
        - ``QGraphicsDropShadowEffect``:真实阴影,槽在视觉上"浮"在布局上方
        - ``setProperty("dragging", ...)`` + CSS:让 Qt 样式表可以单独定制
          dragging 状态(目前用于蓝色边框 + 更亮的背景)
        """
        if enabled:
            effect = QGraphicsDropShadowEffect(slot)
            effect.setBlurRadius(24)
            effect.setColor(QColor(0, 0, 0, 200))
            effect.setOffset(0, 6)
            slot.setGraphicsEffect(effect)
            slot.setProperty("dragging", True)
        else:
            slot.setGraphicsEffect(None)
            slot.setProperty("dragging", False)
        # Qt 不会自动检测动态属性变化 → 强制重评估
        slot.style().unpolish(slot)
        slot.style().polish(slot)

    def _move_slot(self, from_index: int, to_index: int) -> None:
        """把槽从 ``from_index`` 移到 ``to_index``(同时更新 list + 布局 + 选中索引)。

        ``_slot_layout.insertWidget(to_index, slot)`` 会把 slot 插到布局的
        ``to_index`` 位置(布局末尾的 stretch 自动推后,不需要手动 +1)。

        **只在 release 时调用一次**(拖动期不换位、不刷新序号);序号由
        调用方 ``_on_handle_released`` 统一刷新,与"拖动时不改变序号、
        松手后才改变序号"的交互一致。
        """
        if not (0 <= from_index < len(self._slot_widgets)):
            return
        if not (0 <= to_index < len(self._slot_widgets)):
            return
        if from_index == to_index:
            return

        slot = self._slot_widgets.pop(from_index)
        handle = self._slot_handles.pop(from_index)  # 同步 pop handle
        self._slot_widgets.insert(to_index, slot)
        self._slot_handles.insert(to_index, handle)  # 同步 insert handle
        self._slot_layout.removeWidget(slot)
        self._slot_layout.insertWidget(to_index, slot)

        # 调整 _selected_index(槽在 list 中的位置变了,选中指针要跟着挪)。
        # 被拖槽自身也必须跟随——_on_handle_pressed 按下即选中它,故
        # sel == from_index 是每次真实拖动的常态;漏了它指针停在旧索引、
        # 指向换位后占据旧位置的另一个槽,Delete 会删错任务
        if self._selected_index is not None:
            if self._selected_index == from_index:
                self._selected_index = to_index
            elif from_index < to_index:
                # 向下挪:[from, to] 之间的索引都 -1
                if from_index < self._selected_index <= to_index:
                    self._selected_index -= 1
            else:  # from_index > to_index
                # 向上挪:[to, from) 之间的索引都 +1
                if to_index <= self._selected_index < from_index:
                    self._selected_index += 1

        # _last_selected_index 同理挪(否则 _update_selection_style 会用错槽)
        if self._last_selected_index is not None:
            if self._last_selected_index == from_index:
                self._last_selected_index = to_index
            elif from_index < to_index:
                if from_index < self._last_selected_index <= to_index:
                    self._last_selected_index -= 1
            else:
                if to_index <= self._last_selected_index < from_index:
                    self._last_selected_index += 1

        self._update_selection_style()

    def _insertion_gap_at_global_y(self, global_y: int) -> int:
        """根据全局 Y 坐标返回插入缺口(0..N,``N``=末尾)。

        算法:取每个 handle 的**中心 Y** 作为分界。
        - cursor Y < handle[0] 中心 → 缺口 0(最前)
        - handle[i] 中心 <= cursor Y < handle[i+1] 中心 → 缺口 i+1
        - cursor Y >= 末位 handle 中心 → 缺口 N(末尾)

        与旧「目标槽索引」不同:缺口是"插到第 i 个槽之前"的语义,
        换位只在 release 时按 ``gap > source ? gap-1 : gap`` 换算一次。

        用 ``_slot_handles`` 平行列表替 findChild,拖动期每次 move 调,
        O(N×M) → O(N)。
        """
        for i, handle in enumerate(self._slot_handles):
            top_y = handle.mapToGlobal(QPoint(0, 0)).y()
            center_y = top_y + (handle.height() >> 1)
            if global_y < center_y:
                return i
        return len(self._slot_handles)

    def _show_drop_indicator(self, gap: int) -> None:
        """把插入指示线画在缺口 ``gap`` 处(子控件绝对定位,不参与布局)。"""
        n = len(self._slot_widgets)
        if n == 0 or not (0 <= gap <= n):
            self._hide_drop_indicator()
            return
        container = self._slot_container
        if gap <= 0:
            y = self._slot_widgets[0].mapTo(container, QPoint(0, 0)).y() - 3
        elif gap >= n:
            last = self._slot_widgets[n - 1]
            y = last.mapTo(container, QPoint(0, 0)).y() + last.height()
        else:
            prev_slot = self._slot_widgets[gap - 1]
            next_slot = self._slot_widgets[gap]
            bottom_prev = prev_slot.mapTo(container, QPoint(0, 0)).y() + prev_slot.height()
            top_next = next_slot.mapTo(container, QPoint(0, 0)).y()
            y = (bottom_prev + top_next) // 2 - 1
        h = self._drop_indicator.height()
        y = max(0, min(y, container.height() - h))
        # 横向对齐任务卡:用首槽的 x/宽度(即列表可视宽度),两端不留内缩
        base = self._slot_widgets[0]
        self._drop_indicator.setGeometry(base.x(), y, base.width(), h)
        self._drop_indicator.show()
        self._drop_indicator.raise_()

    def _hide_drop_indicator(self) -> None:
        """隐藏插入指示线并清掉预测缺口。"""
        self._drop_gap = None
        self._drop_indicator.hide()

    def _reset_drag_state(self) -> None:
        """复位拖动状态 + 隐藏指示线(release/删除/重建共用)。"""
        self._hide_drop_indicator()
        self._drag_source_index = None
        self._drag_press_pos = None
        self._drag_active = False

    # ── 键盘事件(Delete 删除选中) ──────────────────────────

    def keyPressEvent(self, event) -> None:
        """Delete 键:删除当前选中槽。无选中则交给父类处理。"""
        if event.key() == Qt.Key_Delete and self._selected_index is not None:
            self._remove_slot(self._selected_index)
            event.accept()
            return
        super().keyPressEvent(event)

    def _on_delete_shortcut(self):
        """QShortcut 版删除：在 Houdini 全局快捷键拦截前认领 Delete。

        焦点在输入框内时 QLineEdit 会接受 ShortcutOverride，本快捷键
        不触发，Delete 保持正常的文本编辑行为。
        """
        if self._selected_index is not None:
            self._remove_slot(self._selected_index)

    # ── 鼠标事件(空白处取消选中) ───────────────────────────────

    def _is_widget_on_slot(self, widget) -> bool:
        """检查 ``widget`` 是否在某个任务槽上(widget 自身或父链上是 slot)。

        用于"点空白 deselect"判定的核心 walk-up 逻辑:
        - 点 handle / combo / line edit → widgetAt 返回最深层子 widget,
          沿 ``.parent()`` 链向上走到 slot → True(不 deselect)
        - 点 slot 卡片内部空隙(槽 widget 的 background 区域)→ widgetAt
          返回 slot 自身 → True
        - 点 slot_container 的 stretch 区域(最后一个 slot 下面那条
          "推上去"的留白)→ widgetAt 返回 slot_container,沿父链走到
          viewport → scroll_area → dialog,都**不是 slot** → False(deselect)
        - 点 dialog 自身 margin / spacing → widgetAt 返回 dialog → False

        之前的 ``self.childAt(event.pos()) is None`` 判定不靠谱,因为
        ``childAt`` 只识别**直接子**:点滚动区里 slot_container 的 stretch
        时,``childAt`` 返回 ``QScrollArea``(直接子)而非 None,所以误判
        "在子 widget 上"不 deselect。``QApplication.widgetAt`` 拿最顶层
        widget + walk-up 父链才正确。
        """
        while widget is not None:
            for slot in self._slot_widgets:
                if widget is slot:
                    return True
            widget = widget.parent()
        return False

    def mousePressEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        """点击 dialog 任意空白处 → 取消任务槽选中 + 取消输入框焦点。

        行为对齐 Houdini 主窗口风格:点空白取消选中,方便用 Delete
        键连删多个任务时,先 deselect 再选下一个。

        ``QApplication.widgetAt(global_pos)`` 拿全局坐标最顶层 widget,
        ``_is_widget_on_slot`` 沿父链 walk-up 判定:
        - 在某 slot 上(handle / combo / line edit / 卡片空隙)→ 不 deselect
        - 不在任何 slot 上(dialog margin / 滚动区 stretch / 工具栏按钮
          / 任意非 slot 区域)→ deselect

        只响应左键 + 有选中态;无选中 / 右键都 no-op。
        """
        if event.button() == Qt.LeftButton:
            # 取消输入框焦点
            self._config_combo.clearFocus()
            self._task_count_input.clearFocus()
            # 取消任务槽选中
            if (
                self._selected_index is not None
                and not self._is_widget_on_slot(QApplication.widgetAt(event.globalPos()))
            ):
                self._selected_index = None
                self._update_selection_style()
        super().mousePressEvent(event)

    # ── 右键菜单(任务槽操作) ───────────────────────────────

    def contextMenuEvent(self, event) -> None:  # noqa: N802 — Qt 命名约定
        """右键任务槽：删除选定任务 / 在上方插入任务 / 在下方插入任务。

        右键时先选中所在槽再弹菜单，动作始终作用于该槽。输入框等子控件
        有自己的标准右键菜单（复制/粘贴），不会传播到这里。
        """
        pos_global = event.globalPos()
        target = None
        for i, slot in enumerate(self._slot_widgets):
            rect = QRect(slot.mapToGlobal(QPoint(0, 0)), slot.size())
            if rect.contains(pos_global):
                target = i
                break
        if target is None:
            return  # 空白处右键不给菜单

        self._select_slot(target)
        menu = QMenu(self)
        act_delete = menu.addAction("删除选定任务")
        act_above = menu.addAction("在上方插入任务")
        act_below = menu.addAction("在下方插入任务")
        chosen = menu.exec(pos_global)
        menu.deleteLater()   # exec_ 的模态菜单用完即释放，防积存
                             # （同 recipelib/hdrlight 右键菜单写法）

        if chosen is act_delete:
            self._remove_slot(target)
        elif chosen is act_above:
            self._insert_slot_at(target)
        elif chosen is act_below:
            self._insert_slot_at(target + 1)

    # ── 设置面板 ───────────────────────────────────────────

    def _open_settings(self):
        """打开设置面板。"""
        from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QCheckBox, QPushButton

        dialog = QDialog(self)
        dialog.setWindowTitle("设置")
        dialog.setMinimumWidth(300)
        dialog.setStyleSheet(qss.dialog_qss())

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        # 日志输出到磁盘选项
        log_to_disk_cb = QCheckBox("将日志输出到磁盘")
        log_to_disk_cb.setChecked(self._log_to_disk_enabled)
        log_to_disk_cb.setToolTip("勾选后，执行日志将保存到 $HIP/HouTools_cfg/Automation_logs/")
        # 引擎运行中禁用:stdout 重定向与该开关耦合(开始执行时按它包
        # _LogTee),运行中切换会留下"包了没人还原"的缺口;_on_all_completed
        # 复位 _running 后,下次打开设置自然恢复可勾
        log_to_disk_cb.setEnabled(not self._running)
        layout.addWidget(log_to_disk_cb)

        # 按钮
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        cancel_btn = QPushButton("取消")
        ok_btn = QPushButton("确定")
        ok_btn.setProperty("htRole", "primary")
        cancel_btn.clicked.connect(dialog.reject)
        ok_btn.clicked.connect(dialog.accept)
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(ok_btn)
        layout.addLayout(btn_layout)

        accepted = dialog.exec() == QDialog.Accepted
        checked = log_to_disk_cb.isChecked()
        # 取值后再删：exec 的模态框用完即释放，防积存（QDialog(self) 有
        # C++ parent，Python 局部变量出作用域不析构——每次打开都往面板
        # 挂一个隐藏对话框；全仓其余 exec 站点均有同款 deleteLater）
        dialog.deleteLater()
        if accepted:
            self._log_to_disk_enabled = checked
            self._save_settings()

    def _persist_last_config(self):
        """把当前配置名写入随工程的"上次使用"标记（失败只记 debug）。

        持久化是可再生缓存：标记写失败不影响本次切换/保存本身，下次
        操作会重写（data_manager.save_last_config 同语义）。"""
        if AutomationDataManager.save_last_config(self._current_config_name):
            return
        logger.debug("Automation: 上次使用配置标记写入失败 name=%s",
                     self._current_config_name)

    def _load_settings(self):
        """从配置文件加载设置。"""
        settings = AutomationDataManager.load_settings(self._current_config_name)
        # as_bool 归一：手改配置 "log_to_disk": "false" 是 truthy，裸取
        # 会反向启用磁盘日志（同模块其余布尔读点的约定）。缺省 **True**
        # ——日志默认保存（2026-11 用户拍板），配置里显式 false 才关闭
        self._log_to_disk_enabled = as_bool(
            settings.get("log_to_disk", True), True)

    def _save_settings(self):
        """保存设置到配置文件(失败弹窗提示,不静默)。"""
        ok = AutomationDataManager.save_settings(
            {"log_to_disk": self._log_to_disk_enabled},
            self._current_config_name,
        )
        if ok:
            # settings 写盘同样递增 rev,刷新基线（settings 不做冲突检查,
            # 低风险 last-writer-wins）
            self._config_rev = AutomationDataManager.read_config_rev(
                self._current_config_name)
            return
        logger.warning(
            "Automation: 设置保存失败 filename=%s", self._current_config_name
        )
        dialogs.warn(
            self, "保存失败",
            "设置写入配置文件失败:\n"
            + AutomationDataManager.get_data_path(self._current_config_name),
        )

    def _warn_flush_failed(self):
        """关窗/隐藏收尾点的落盘失败 toast（不拦关窗）。

        编辑期的 flush 失败只记日志不弹——自动保存是后台动作，失败会
        随下次编辑自动重试；关闭/隐藏收尾的失败没有重试机会，必须让
        用户知道改动没保住。closeEvent 与紧随的 hideEvent 都会触发
        flush，去重：一次可见周期只告警一次（showEvent 重置）。"""
        if self._flush_warned:
            return
        self._flush_warned = True
        status(f"Automation: 配置 {self._current_config_name} 保存失败，"
               "未落盘的修改可能丢失", severity="warning")

    def _get_log_path(self) -> str:
        """获取日志文件路径（基于当前时间，防覆盖）。

        同一分钟内多次执行时自动加后缀 .2, .3, ... 防止覆盖已有日志。
        """
        try:
            import hou
            hip = hou.getenv("HIP")
            if hip:
                base = hip
            else:
                import tempfile
                base = tempfile.gettempdir()
        except ImportError:
            import tempfile
            base = tempfile.gettempdir()

        log_dir = os.path.join(base, "HouTools_cfg", "Automation_logs")
        try:
            os.makedirs(log_dir, exist_ok=True)
        except OSError as e:
            # 目录建不出来(权限/磁盘满等):禁用磁盘日志并明确告知,否则
            # 每次 _write_log 都在同一个失败点上反复抛错。弹窗经信号投递
            # 回主线程——本函数可能在引擎线程的首次 _write_log 里被调
            logger.warning("无法创建日志目录，已停用磁盘日志: %s (%s)", log_dir, e)
            self._log_to_disk_enabled = False
            self.logDirWriteFailed.emit(log_dir)
            return ""

        base_name = datetime.now().strftime("%Y%m%d%H%M")
        log_path = os.path.join(log_dir, base_name + ".log")
        if not os.path.exists(log_path):
            return log_path

        # 同一分钟已有文件，从 .2 开始递增
        counter = 2
        while True:
            log_path = os.path.join(log_dir, f"{base_name}.{counter}.log")
            if not os.path.exists(log_path):
                return log_path
            counter += 1

    def _on_log_dir_failed(self, log_dir: str):
        """日志目录创建失败的主线程槽（logDirWriteFailed 信号）。"""
        dialogs.warn(
            self, "日志目录创建失败",
            f"无法创建日志目录:\n{log_dir}\n\n本次执行已停用日志输出到磁盘。",
        )

    def _ensure_log_lock(self) -> threading.RLock:
        """日志锁（RLock）：_restore_stdout 持锁时会再进 _close_log_file。

        锁在 __init__ 构造期创建（单线程），这里只取不建。
        """
        return self._log_lock

    def _write_log(self, message: str):
        """写入日志（如果启用了日志输出到磁盘）。

        文件句柄缓存到本次执行结束（_restore_stdout 关闭），不再每行
        open/close 一轮。tee 挂在进程级 sys.stdout 上，任意线程的 print
        都会进来——句柄的惰性创建与写入都经 _log_lock 串行化，防止两个
        线程同时首调 _get_log_path 拿到不同文件、日志分裂成两份。
        """
        if not self._log_to_disk_enabled:
            return

        with self._ensure_log_lock():
            # _log_active 检查必须在锁内：它与 _restore_stdout 持同锁改
            # _log_active/_current_log_path——检查放锁外（旧写法）会在
            # 竞争窗口"检查通过后收尾清空 _current_log_path"，下方惰性
            # 创建重算路径，同分钟撞出 .2 分裂日志文件
            if not getattr(self, "_log_active", False):
                # 收尾已把本次执行标记为结束：迟到的引擎线程 print 不再
                # 新建日志文件
                return
            # 首次调用时确定路径并缓存("" = 目录创建失败,本次已停用)
            if not getattr(self, "_current_log_path", None):
                self._current_log_path = self._get_log_path()
            if not self._current_log_path:
                return
            fileobj = getattr(self, "_log_file", None)
            if fileobj is None:
                try:
                    self._log_file = fileobj = open(
                        self._current_log_path, "a", encoding="utf-8")
                except OSError as exc:
                    # 打不开不影响主流程，本次执行停写（路径已缓存，
                    # 不反复重试同一个失败点）
                    logger.debug("打开执行日志失败 %s: %s",
                                 self._current_log_path, exc)
                    self._log_file = False
                    return
            if fileobj is False:
                return
            try:
                fileobj.write(message + "\n")
                fileobj.flush()
            except Exception as exc:
                # 日志写入失败不影响主流程，但留一条诊断记录
                logger.debug("写执行日志失败 %s: %s",
                             self._current_log_path, exc)

    def _close_log_file(self):
        """关闭缓存中的执行日志句柄（幂等；destroyed 兜底也调它）。

        _log_file 与 _write_log 共享且由引擎线程在途读写，必须持锁：
        无锁收尾会关掉正在写的句柄、或让迟到写入重算路径拆出新文件。
        """
        with self._ensure_log_lock():
            fileobj = getattr(self, "_log_file", None)
            self._log_file = None
            if fileobj:   # None/False 哨兵都无需关闭
                try:
                    fileobj.close()
                except Exception as exc:
                    logger.debug("关闭执行日志失败: %s", exc)

    def _write_log_header(self):
        """写入日志头部（当前任务列表信息）。"""
        print("=" * 80)
        print(f"📝 {self._current_config_name} 执行日志")
        if not self._log_to_disk_enabled:
            return

        lines = [f"{self._current_config_name} 执行日志", ""]

        # 收集当前任务列表信息
        tasks_data = self._collect_data()
        if tasks_data:
            lines.append("任务列表:")
            for i, task in enumerate(tasks_data, 1):
                task_type = task.get("type", "UNKNOWN")
                enabled = "启用" if task.get("enabled", True) else "禁用"
                params = task.get("params", {})

                lines.append(f"任务 {i}: {task_type} [{enabled}]")
                if task_type == "BUTTON_CLICK":
                    node_path = params.get("node_path", "")
                    parm_name = params.get("parm_name", "")
                    lines.append(f"  节点: {node_path}")
                    lines.append(f"  参数: {parm_name}")
                elif task_type == "FLIPBOOK":
                    sf = params.get("start_frame", "$RFSTART")
                    ef = params.get("end_frame", "$RFEND")
                    op = params.get("output_path", "")
                    sd = params.get("save_to_disk", True)
                    lines.append(f"  帧范围: {sf} ~ {ef}")
                    lines.append(f"  输出路径: {op}")
                    lines.append(f"  保存到磁盘: {'是' if sd else '否'}")
                elif task_type == "HOME_ASSISTANT":
                    webhook_url = params.get("webhook_url", "")
                    lines.append("  Webhook: {}".format(
                        _mask_webhook_url(webhook_url)))
                elif task_type == "OPEN_DW":
                    lines.append(f"  DW 软件路径: {AutomationDataManager.load_dw_exe_path()}")
                elif task_type == "EXTERNAL_RUN":
                    lines.append(f"  工程: {params.get('hip_path', '')}")
                    lines.append(f"  版本: {params.get('app_id', '')}")
                    lines.append(f"  配置: {params.get('config_name', '')}")
                    lines.append("  模式: {}".format(
                        mode_label(params.get("mode", ""))))
                lines.append("")
        else:
            lines.append("任务列表: (空)")
            lines.append("")

        lines.append("=" * 80)
        self._write_log("\n".join(lines))

    # ── 数据持久化 ─────────────────────────────────────────

    def _load_data(self):
        """从 DataManager 加载数据并重建 UI 槽。

        首次打开(无数据)时自动添加一个空任务槽,方便用户直接开始操作。

        流程:
          1. ``_refresh_config_dropdown()`` — 列出配置目录下所有现存 .json
             并恢复当前选中(``_current_config_name``)
          2. ``AutomationDataManager.load(self._current_config_name)`` —
             加载该配置文件
          3. 清空现有槽 + 重建;若为空则添加1个空槽
        """
        # 1. 先刷新下拉(列表 + 恢复当前选中),让 UI 与状态同步
        self._refresh_config_dropdown()
        # 装载期抑制脏标记：重建槽的全部信号（含 populate 恢复类型触发的
        # combo 信号）都不算用户改动——打开面板/切配置零写盘
        self._dirty_loading += 1
        try:
            # 2. 加载当前选中的配置
            raw_list = AutomationDataManager.load(self._current_config_name)
            # rev 基线与盘上对齐（冲突检测的读侧；切配置/新建/删除回落
            # 都经此处刷新）
            self._config_rev = AutomationDataManager.read_config_rev(
                self._current_config_name)

            # 清空现有槽
            for slot in self._slot_widgets:
                self._slot_layout.removeWidget(slot)
                slot.deleteLater()
            self._slot_widgets.clear()
            self._slot_handles.clear()  # 同步清空 handle 平行列表
            self._reset_drag_state()  # 槽全删了,拖动状态/指示线一并复位
            self._selected_index = None  # 选中指针随槽一起清空(同 _remove_slot 契约)
            self._last_selected_index = None  # 重置差量状态

            for item_data in raw_list:
                self._add_slot(item_data)

            # 首次打开(无数据)时添加1个空任务槽
            if not raw_list:
                self._add_slot()
        finally:
            self._dirty_loading -= 1
        # 装载完成后对账路径监听：堵「打开面板立即改名」的空窗（读全部
        # 配置 → 增量注册/摘除）。tracker 内部全兜底（无头/异常静默
        # 返回），绝不阻塞装载
        try:
            path_tracker.reconcile()
        except Exception as exc:
            logger.debug("Automation: 装载后路径对账失败: %s", exc)
        # 装载后评估丢失态：重开工程时「改名未保存」的断裂在这里现形
        # （JSON 领先于盘上 hip → hou.node 解析失败 → 红边框+丢失标签）
        self._refresh_missing_states()

    # ── 配置下拉 helper ────────────────────────────────────

    def _refresh_config_dropdown(self):
        """刷新配置下拉,列出配置目录下所有 .json 文件 basename(无后缀)。

        关键:用 ``blockSignals(True)`` 防止 ``clear()`` / ``addItems()`` /
        ``setCurrentIndex()`` 触发 ``currentIndexChanged`` →
        ``_on_config_changed`` → ``_load_data`` 死循环。

        当前配置名不在列表时(首次打开 / 刚新建尚未落盘)直接插入为列表项,
        保证下拉始终显示用户正在使用的配置名。
        """
        configs = AutomationDataManager.list_configs()
        self._config_combo.blockSignals(True)
        try:
            self._config_combo.clear()
            self._config_combo.addItems(configs)
            if self._current_config_name:
                idx = self._config_combo.findText(self._current_config_name)
                if idx < 0:
                    # 不在列表中(首次打开 / 新建未落盘):插入为列表项
                    self._config_combo.addItem(self._current_config_name)
                    idx = self._config_combo.findText(self._current_config_name)
                self._config_combo.setCurrentIndex(idx)
        finally:
            self._config_combo.blockSignals(False)

    def _on_config_changed(self, index: int):
        """用户从下拉选了不同配置 → 重新加载该文件覆盖面板。

        注意:``currentIndexChanged`` 在 ``clear()`` / ``addItems()`` 期间
        也会触发,已用 ``_refresh_config_dropdown`` 的 ``blockSignals``
        屏蔽。只有用户**主动**选择时才会进这里。``index < 0``(被清空后)
        直接返回,避免误清空面板。
        """
        if index < 0:
            return
        # 运行中/停止中拒绝切换：切换会重建全部槽（未保存编辑丢失）并经
        # _load_settings 覆写运行设置（绕过设置对话框的运行中禁用防线，
        # 日志会中途静默停写）——回弹到当前配置并提示
        if getattr(self, "_running", False) \
                or getattr(self, "_cancel_requested", False):
            self._refresh_config_dropdown()   # blockSignals 内回弹当前名
            status("Automation: 执行中不能切换配置，请先停止",
                   severity="warning")
            return
        name = self._config_combo.itemText(index)
        if not name:
            return
        # 切走前把防抖窗口内未落盘的编辑写进旧配置（自动保存语义：
        # 草稿不因切换丢失；运行中已在上方守卫拦下，不会走到这）。
        # 保存失败必须中止切换：继续会重建槽清掉编辑——既没保存又从
        # 界面消失
        if not self._flush_dirty_tasks():
            self._refresh_config_dropdown()   # blockSignals 内回弹当前名
            status("Automation: 当前配置保存失败，已取消切换",
                   severity="warning")
            return
        self._current_config_name = name
        self._load_data()  # 重新加载,内部会再 refresh 一次(无副作用)
        self._load_settings()  # 同步加载新配置的设置项
        self._persist_last_config()  # 上次使用配置随工程持久化

    def _on_new_config(self):
        """新建配置:输入名字确认后**立即**落盘一份空配置文件,并把面板
        刷新为该配置的内容(空配置 → 清空任务槽,补 1 个空槽)。

        独立 QInputDialog 而非在 combo 里键入 —— Houdini 浮动面板会
        清空部件焦点,内联编辑不可靠。同名配置已存在时**不覆盖**(否则
        会把用户任务清成空),仅切换并加载其已有内容。
        """
        # 运行中/停止中拒绝(与 _on_config_changed 同款守卫):新建同样会
        # 重建全部槽(未保存编辑丢失)并经 _load_settings 覆写运行设置
        # (日志会中途静默停写)——此前唯独这个入口漏了守卫
        if getattr(self, "_running", False) \
                or getattr(self, "_cancel_requested", False):
            status("Automation: 执行中不能新建配置，请先停止",
                   severity="warning")
            return
        name, ok = dialogs.prompt_text(self, "新建配置", "配置名称:")
        if not ok:
            return
        sanitized = _sanitize_config_name(name)
        if not sanitized:
            dialogs.warn(
                self, "无效名称",
                "配置名不能为空,不能包含路径分隔符,\n"
                "也不能使用 Windows 保留名(CON/PRN/AUX/NUL/COM1-9/LPT1-9)。",
            )
            return

        # 切走前先落盘当前配置的防抖内容（同 _on_config_changed；运行中
        # 已在上方守卫拦下）。保存失败中止新建：继续会清空旧槽丢编辑
        if not self._flush_dirty_tasks():
            dialogs.warn(self, "保存失败",
                         "当前配置的未保存编辑落盘失败，已取消新建配置。")
            return
        path = AutomationDataManager.get_data_path(sanitized)
        if os.path.exists(path):
            dialogs.info(
                self, "配置已存在",
                f"配置 {sanitized} 已存在,已切换到该配置(内容未改动)。",
            )
        elif not AutomationDataManager.save([], filename=sanitized):
            logger.warning(
                "Automation: 新建配置落盘失败 filename=%s", sanitized
            )
            dialogs.warn(self, "创建失败", f"无法创建配置文件:\n{path}")
            return
        self._current_config_name = sanitized
        # 与下拉切换配置同款行为:加载新配置的内容到面板
        # (空配置 → 清空任务槽并补 1 个空槽)。_load_data 内部的
        # _refresh_config_dropdown 带 blockSignals,不会误触发切换。
        self._load_data()
        self._load_settings()
        self._persist_last_config()  # 上次使用配置随工程持久化

    def _on_delete_config(self):
        """删除下拉当前所选配置（二级确认；物理删除不可恢复）。

        删除当前配置 → 回落本机默认（计算机名配置）；「上次使用」标记
        指向被删配置时一并清理（防幽灵恢复）。运行中拒绝（与切配置/
        新建同款守卫——删掉的是下一轮草稿）。

        **确认必须覆盖幽灵项分支**：删除回落后的默认配置与当前配置同名
        （幻影项，盘上无文件），若恰逢自动保存的防抖窗口内（文件尚未
        重建）再次点击会走幽灵分支——该分支曾无确认直接重置面板内容，
        用户刚编辑的任务瞬间消失（2026-11 用户反馈），故任何删除路径
        一律先确认。"""
        if getattr(self, "_running", False) \
                or getattr(self, "_cancel_requested", False):
            status("Automation: 执行中不能删除配置，请先停止",
                   severity="warning")
            return
        name = _sanitize_config_name(self._config_combo.currentText())
        if not name:
            return
        path = AutomationDataManager.get_data_path(name)
        phantom = not os.path.exists(path)
        if phantom and name != self._current_config_name:
            # 幽灵项只可能是当前名（下拉只对当前名做幽灵插入）；防御
            # 分支：静默刷新下拉恢复一致，无破坏性动作无需确认
            self._refresh_config_dropdown()
            return
        if phantom:
            text = (f"配置 {name} 尚未落盘（无对应文件）。\n"
                    "将清空面板内容并切回本机默认配置，确定继续？")
        else:
            task_count = len(AutomationDataManager.load(name))
            text = (f"将永久删除配置 {name}（{task_count} 个任务）\n"
                    f"文件: {path}\n\n此操作不可恢复，确定删除？")
        if not dialogs.question(self, "删除配置", text):
            return
        # 确认后停防抖清脏（删除意图优先于自动保存）：防删除后 flush 把
        # 文件原样重建；幽灵分支同样需要——否则挂起的定时器会把回落前
        # 的旧草稿写进默认配置文件
        self._dirty_timer.stop()
        self._dirty_pending = False
        if phantom:
            self._switch_to_default_config()
            return
        if not AutomationDataManager.delete_config(name):
            dialogs.warn(
                self, "删除失败",
                f"无法删除配置文件（可能被其他程序占用）:\n{path}")
            return
        if AutomationDataManager.load_last_config() == name:
            AutomationDataManager.remove_last_config()
        if name == self._current_config_name:
            self._switch_to_default_config()
        else:
            self._refresh_config_dropdown()
        status(f"Automation: 已删除配置 {name}", severity="success")

    def _switch_to_default_config(self):
        """当前配置被删除后回落本机默认（计算机名配置）。

        入口先停防抖清脏（双保险）：旧配置的未落盘草稿属于被放弃的
        配置，不能随切换写进默认配置文件。"""
        self._dirty_timer.stop()
        self._dirty_pending = False
        self._current_config_name = AutomationDataManager.config_hostname()
        self._load_data()
        self._load_settings()
        self._persist_last_config()

    def _get_save_target_name(self) -> str | None:
        """从下拉当前文本提取保存文件名(经 ``_sanitize_config_name`` 净化)。

        下拉文本的来源(列表项 / "新建"对话框)在上游已净化,此处再跑一遍
        纯属防御;非法名返回 ``None``(fall back 到默认 ``Automation.json``)。
        """
        return _sanitize_config_name(self._config_combo.currentText())

    def _collect_data(self) -> list[dict]:
        """读取 UI 槽，构建 list[dict]（与 TaskItem.to_dict() 格式一致）。

        参数控件一律在槽层级 ``slot.findChild`` 查找（objectName 唯一），
        不依赖 stacked 当前页 —— Flipbook 的控件在 stacked 之外，且
        stacked 页序号会随类型切换而变化。
        """
        # 跨应用执行的配置下拉在值稳定点枚举（不逐键）：读取前兜底一次，
        # 焦点还留在工程路径框里就 Start/落盘时 config_name 也不缺。
        # 全程兜底——稳定处理失败不能连累收集与保存
        try:
            self._settle_external_fields()
        except Exception as exc:
            logger.debug("Automation: 跨应用字段稳定处理失败: %s", exc)
        tasks: list[dict] = []
        for slot in self._slot_widgets:
            # 未知类型槽:原样透传创建时挂上的原始 dict(仅 enabled 跟随
            # 勾选框),避免按 UI 控件重建把未知类型数据改坏 —— 见
            # _populate_slot_from_data 的未知类型分支
            raw = getattr(slot, "_raw_data", None)
            if raw is not None:
                passthrough = dict(raw)
                enabled_cb = slot.findChild(QCheckBox, "slotEnabled")
                passthrough["enabled"] = (
                    enabled_cb.isChecked() if enabled_cb
                    else raw.get("enabled", True)
                )
                tasks.append(passthrough)
                continue

            combo = slot.findChild(QComboBox, "taskType")
            if combo is None:
                continue
            type_idx = combo.currentIndex()

            enabled_cb = slot.findChild(QCheckBox, "slotEnabled")
            enabled = enabled_cb.isChecked() if enabled_cb else True

            if type_idx == 0:  # 按钮点击
                node_path = ""
                parm_name = ""
                pp_le = slot.findChild(QLineEdit, "parmPath")
                if pp_le is not None:
                    node_path, parm_name = _split_parm_path(pp_le.text())
                params = ButtonClickParams(node_path=node_path, parm_name=parm_name)
                item = TaskItem(
                    task_type=TaskType.BUTTON_CLICK,
                    params=params,
                    enabled=enabled,
                )

            elif type_idx == 1:  # Flipbook
                start_frame = "$RFSTART"
                end_frame = "$RFEND"
                output_path = "$HIP/FlipBook/$HIPNAME/$HIPNAME.$F4.jpg"
                save_to_disk = True
                sf_le = slot.findChild(QLineEdit, "flipbookStartFrame")
                ef_le = slot.findChild(QLineEdit, "flipbookEndFrame")
                op_le = slot.findChild(QLineEdit, "flipbookOutputPath")
                sd_cb = slot.findChild(QCheckBox, "flipbookSaveToDisk")
                if sf_le is not None:
                    start_frame = sf_le.text()
                if ef_le is not None:
                    end_frame = ef_le.text()
                if op_le is not None:
                    output_path = op_le.text()
                if sd_cb is not None:
                    save_to_disk = sd_cb.isChecked()
                params = FlipbookParams(
                    start_frame=start_frame,
                    end_frame=end_frame,
                    output_path=output_path,
                    save_to_disk=save_to_disk,
                )
                item = TaskItem(
                    task_type=TaskType.FLIPBOOK,
                    params=params,
                    enabled=enabled,
                )

            elif type_idx == 2:  # HomeAssistant Webhook
                webhook_url = ""
                wh_le = slot.findChild(QLineEdit, "webhookUrl")
                if wh_le is not None:
                    webhook_url = wh_le.text()
                params = HomeAssistantParams(webhook_url=webhook_url)
                item = TaskItem(
                    task_type=TaskType.HOME_ASSISTANT,
                    params=params,
                    enabled=enabled,
                )

            elif type_idx == 3:  # 打开DW —— 软件路径在应用级配置文件中
                item = TaskItem(
                    task_type=TaskType.OPEN_DW,
                    params=OpenDWParams(),
                    enabled=enabled,
                )

            elif type_idx == 4:  # 跨应用执行 —— 工程 / 版本 / 配置 / 模式
                hip_le = slot.findChild(QLineEdit, "externalHipPath")
                app_cb = slot.findChild(QComboBox, "externalApp")
                cfg_cb = slot.findChild(QComboBox, "externalConfig")
                mode_cb = slot.findChild(QComboBox, "externalMode")
                item = TaskItem(
                    task_type=TaskType.EXTERNAL_RUN,
                    params=ExternalRunParams(
                        hip_path=hip_le.text() if hip_le else "",
                        app_id=(app_cb.currentData() if app_cb else "") or "",
                        config_name=cfg_cb.currentText() if cfg_cb else "",
                        mode=normalize_mode(
                            mode_cb.currentData() if mode_cb else ""),
                    ),
                    enabled=enabled,
                )

            else:  # 未知类型(理论不可达),跳过避免写坏配置
                logger.warning("未知任务类型索引: %s", type_idx)
                continue

            tasks.append(item.to_dict())

        return tasks

    def _save_data(self) -> list[dict]:
        """收集并持久化任务数据,返回收集到的 ``list[dict]`` 供调用方使用。

        保存目标由 ``_get_save_target_name()`` 决定(从下拉当前文本提取):
          - 空 / 全空白 / 含路径分隔符 → fall back 到默认 ``Automation.json``
          - 其它 → 写到该名 .json(**不存在则创建**)。新配置的空文件由
            "新建配置"对话框立即落盘;此处负责把当前任务写进当前配置

        **失败处理**:``AutomationDataManager.save()`` 返回 ``False``(写盘
        异常:磁盘满 / 权限 / 只读 / OS 拒绝保留名)时,``logger.warning``
        记录 + **不**更新 ``_current_config_name`` / **不** refresh 下拉,
        让用户重试。否则 UI 会"假装成功",后续 ``_load_data`` 加载错误的旧
        数据,看起来"丢失未保存修改"。

        保存成功完成后:
          1. 更新 ``_current_config_name`` 为刚保存的文件名(状态同步,
             让后续操作基于新保存的文件)
          2. 刷新下拉(让新建文件出现在列表中,用户能看到自己刚保存的配置)

        **冲突处理**:写盘带 ``expect_rev`` 乐观并发检查,盘上已被其他
        机器修改时抛 ``ConfigConflictError`` → ``_resolve_conflict``
        弹窗三选（覆盖/另存/取消）。三个结局统一返回磁盘现状供调用方
        使用——取消结局尤其不能拿面板旧内容起跑,那正是被放弃的草稿。
        """
        tasks_data = self._collect_data()
        save_name = self._get_save_target_name()  # 可能为 None
        try:
            ok = AutomationDataManager.save(
                tasks_data, filename=save_name,
                expect_rev=(self._config_rev
                            if save_name == self._current_config_name
                            else None))
        except ConfigConflictError:
            if self._resolve_conflict():
                return AutomationDataManager.load(self._current_config_name)
            return tasks_data
        if not ok:
            # 写盘失败:不更新状态,让用户重试 + 看到日志提示
            logger.warning(
                "Automation: 保存失败 filename=%s", save_name
            )
            return tasks_data
        # 状态同步:更新当前配置名(只有显式保存到某名时才更新)
        if save_name:
            self._current_config_name = save_name
            self._config_rev = AutomationDataManager.read_config_rev(
                save_name)
            self._persist_last_config()  # 上次使用配置随工程持久化
        # 刷新下拉让新文件出现在列表中 + 恢复选中
        self._refresh_config_dropdown()
        # 落盘内容=界面内容，对账路径监听（同 _flush_dirty_tasks 尾部）
        try:
            path_tracker.reconcile()
        except Exception as exc:
            logger.debug("Automation: 保存后路径对账失败: %s", exc)
        self._refresh_missing_states(force=False)
        return tasks_data

    # ── 自动保存（改动即存，2026-11 用户拍板） ───────────────

    def _mark_dirty(self, *_args) -> None:
        """任务编辑入口统一汇入：置脏 + 重启 600ms 防抖。

        装载期（_dirty_loading 计数 > 0）为 no-op——程序化
        setText/setCurrentIndex 触发的信号不算用户改动，否则打开面板/
        切配置就会写盘（用户明确要求"没有改动就不保存"）。信号带值，
        ``*_args`` 兜住各种签名。防抖 600ms：连续打字每秒至多落盘
        1-2 次，单次几十 KB（SMB 亦毫秒级），无感。
        """
        if self._dirty_loading:
            return
        self._dirty_pending = True
        self._dirty_timer.start()

    def _flush_dirty_tasks(self) -> bool:
        """防抖到点/强制收尾：把当前任务写进当前配置。

        落盘目标只认 ``_current_config_name`` —— 自动保存绝不走
        ``_save_data``（那会按下拉当前文本创建新文件，输入到一半的
        名字会被当文件名）。写盘带 ``expect_rev`` 乐观并发检查：盘上
        已被其他机器修改时弹窗三选（覆盖/另存/取消），三个结局都算
        flush 已解决返回 True。IO 失败只记日志不弹窗：自动保存是后台
        动作，打断编辑反而糟糕，下次改动会再试（关闭/隐藏收尾点另有
        toast 提示，见 _warn_flush_failed）。

        返回 True = 无未落盘改动、保存成功或冲突已解决；False = 有
        改动但未落盘（脏标记保持置位，下次编辑/收尾重试）。切配置/
        新建配置等破坏性重建入口必须检查返回值——失败仍继续会清空
        旧槽，编辑既没保存又从界面消失。"""
        self._dirty_timer.stop()
        if not self._dirty_pending:
            return True
        try:
            saved = AutomationDataManager.save(
                self._collect_data(),
                filename=self._current_config_name,
                expect_rev=self._config_rev)
        except ConfigConflictError:
            return self._resolve_conflict()
        if saved:
            self._dirty_pending = False
            self._config_rev = AutomationDataManager.read_config_rev(
                self._current_config_name)
            # 落盘内容=界面内容，对账监听登记（新填/改过的路径在岗、
            # 删掉的任务路径摘除）。tracker 内部全兜底不阻塞自动保存
            try:
                path_tracker.reconcile()
            except Exception as exc:
                logger.debug("Automation: 保存后路径对账失败: %s", exc)
            # 落盘后重评估丢失态：手输无效路径停手 600ms 后现红，
            # 改成有效路径自动摘红。force=False：跨应用字段在 _collect_data
            # 里刚按值测过，这里不重复访问磁盘（值没变不重测）
            self._refresh_missing_states(force=False)
            return True
        self._dirty_pending = True
        logger.warning("Automation: 自动保存失败 filename=%s",
                       self._current_config_name)
        return False

    # ── 写盘冲突三选（2026-11 多用户拍板） ─────────────────

    def _resolve_conflict(self) -> bool:
        """配置写盘冲突的三选处理（ConfigConflictError 触发）。

        覆盖：以面板内容为准强制写（不检查 rev，rev 按盘上现状递增）。
        另存：把面板内容落成新配置并切换过去（含标记回写）。
        取消：放弃本次草稿，恢复为磁盘内容（_load_data 重载）。

        三个结局都算 flush 已解决（返回 True），调用方（切配置/新建/
        Start/关窗收尾）照常继续；False = 未解决（弹窗异常/另存被放弃），
        脏标记保持、由调用方按保存失败处理。

        **执行中/停止中不弹窗不重建**：本方法可达自运行期必然活跃的自动
        保存通道（防抖 flush / hideEvent / closeEvent——flush 在引擎取消
        之前），而取消分支的 `_load_data()` 重建全部槽、`_load_settings()`
        覆写运行设置（`_log_to_disk_enabled` 被盘上值翻 False 后剩余日志
        静默停写）——正是三个配置入口「执行中拒绝」守卫要防的失效模式。
        冲突期间保留编辑（脏标记不动），按 IO 失败同款语义返回 False：
        下次编辑或收尾重试；运行结束后的下一次 flush 正常弹三选。收尾
        点的告警 toast 由 `_warn_flush_failed` 负责。
        """
        if getattr(self, "_running", False) \
                or getattr(self, "_cancel_requested", False):
            logger.warning(
                "Automation: 执行中写盘冲突 name=%s——保留编辑，"
                "任务结束后再处理", self._current_config_name)
            return False
        name = self._current_config_name
        try:
            pick = dialogs.choice(
                self, "配置冲突",
                f"配置 {name} 已被其他机器修改，本次编辑如何处理？\n\n"
                "覆盖：以当前面板内容为准，覆盖盘上的修改\n"
                "另存：把当前内容保存为新配置\n"
                "取消：放弃本次修改，恢复为磁盘上的内容",
                ["覆盖", "另存", "取消"],
            )
        except Exception as exc:
            logger.warning(
                "Automation: 冲突弹窗失败 filename=%s (%s)", name, exc)
            return False
        if pick == 0:  # 覆盖
            if AutomationDataManager.save(self._collect_data(),
                                          filename=name):
                self._dirty_pending = False
                self._config_rev = AutomationDataManager.read_config_rev(name)
                self._refresh_config_dropdown()
                return True
            self._dirty_pending = True
            logger.warning("Automation: 冲突覆盖保存失败 filename=%s", name)
            return False
        if pick == 1:  # 另存
            new_name = self._prompt_save_as_name()
            if not new_name:
                return False  # 用户放弃另存 → 未解决,脏标记保持
            if AutomationDataManager.save(self._collect_data(),
                                          filename=new_name):
                self._dirty_pending = False
                self._current_config_name = new_name
                self._config_rev = AutomationDataManager.read_config_rev(
                    new_name)
                self._persist_last_config()
                self._refresh_config_dropdown()
                self._load_settings()
                return True
            self._dirty_pending = True
            logger.warning("Automation: 冲突另存失败 filename=%s", new_name)
            return False
        # 取消：放弃草稿，恢复磁盘镜像（_load_data 刷新 rev 基线）
        self._dirty_timer.stop()
        self._dirty_pending = False
        self._load_data()
        self._load_settings()
        return True

    def _prompt_save_as_name(self) -> str | None:
        """冲突「另存」的目标名输入循环；取消/放弃返回 None。"""
        while True:
            raw, ok = dialogs.prompt_text(self, "另存为配置", "配置名称:")
            if not ok:
                return None
            sanitized = _sanitize_config_name(raw)
            if not sanitized:
                dialogs.warn(
                    self, "无效名称",
                    "配置名不能为空,不能包含路径分隔符,\n"
                    "也不能使用 Windows 保留名(CON/PRN/AUX/NUL/COM1-9/LPT1-9)。",
                )
                continue
            if os.path.exists(AutomationDataManager.get_data_path(sanitized)):
                if not dialogs.question(
                        self, "配置已存在",
                        f"配置 {sanitized} 已存在,覆盖其内容?"):
                    continue
            return sanitized

    # ── 执行集成 ───────────────────────────────────────────

    def _on_start(self):
        """Start / Cancel 切换按钮。"""
        if self._cancel_requested:
            # 已请求停止但引擎还挂在在途任务上（可能数小时），此时绝不能再
            # Start：旧引擎退出的 all_completed 会把新引擎的状态打翻
            return
        if self._running:
            self._cancel_execution()
            return
        self._start_execution()

    def _start_execution(self):
        """收集任务 → 落盘 JSON → 创建 ExecutionEngine → 启动后台执行。

        2026-11 起任务 JSON 改为自动保存（改动即存，600ms 防抖；Start/
        切配置/新建配置/关窗时强制落盘），盘上是当前草稿而非"仅 Start
        快照"——Start 时防抖窗口内的编辑也已写盘，执行的就是所见内容。
        """
        # 取消挂起的防抖：_save_data 马上全量落盘，防止 Start 后计时器
        # 到点再重复写一次
        self._dirty_pending = False
        self._dirty_timer.stop()
        tasks_data = self._save_data()  # 收集 + 落盘（与自动保存同一写路径）
        # 未知类型/字段缺损的任务原样留在落盘数据里,但不参与本次执行
        # (TaskItem.from_dict 对它们抛 ValueError/KeyError/TypeError)
        task_items = []
        for d in tasks_data:
            try:
                task_items.append(TaskItem.from_dict(d))
            except (ValueError, KeyError, TypeError) as e:
                logger.warning(
                    "任务无法执行，已从本次运行跳过: type=%s (%s)", d.get("type"), e
                )

        # 先还原可能残留的旧重定向(上次执行异常收尾/重复 Start),杜绝
        # _LogTee 嵌套;必须在写日志头之前做 —— 还原会清日志路径缓存
        self._restore_stdout()

        # 清除上次日志路径缓存，本次执行重新计算
        self._current_log_path = None
        # 主线程先把日志路径算好（预热缓存）：置 _log_active 后、首次
        # _write_log 缓存路径前有一个窗口期，任意线程的 print 都会进
        # _write_log——窗口期里第一个进入的线程会代调 _get_log_path，
        # 其内含 hou.getenv（HOM 跨线程无官方承诺，对齐 execution_engine
        # 的"预读后传入"线程约定）
        if self._log_to_disk_enabled:
            self._current_log_path = self._get_log_path()
        # 标记本次执行为活动：tee 安装前 _write_log_header 也要能落盘
        self._log_active = True

        # 写入日志头部（任务列表信息）
        self._write_log_header()

        # 重定向 stdout/stderr 到日志文件（不另存 _orig_stdout：收尾走
        # _strip_owned_tees 按属主沿链摘除，不依赖捕获值——多面板嵌套时
        # 捕获值可能是别人的 tee，用它还原反而把别人的层顶掉）
        if self._log_to_disk_enabled:
            sys.stdout = _LogTee(sys.stdout, self._write_log, owner=self)
            sys.stderr = _LogTee(sys.stderr, self._write_log, owner=self)
            # 面板在执行中被销毁时的进程级重定向兜底（destroyed → 模块级
            # _force_restore_stdout / _close_log_file）在 __init__ 已连接，
            # 这里不重复连——每次 Start 追加连接会让连接表随执行次数增长

        # 只写日志文件的通道 + 主程序配置名：控制台保持安静，完整信息
        # （绝对路径 / run_id / 子日志全路径）仍全部留在日志正文里
        self._engine = ExecutionEngine(
            task_items, log_sink=self._write_log,
            host_config_name=self._current_config_name)
        _LIVE_ENGINES.append(self._engine)
        # QThread.finished 无参发射，而 PySide6 在发射时才检查槽的参数个数
        # （连接时不查），直连单参普通函数会在每次线程收尾时报 TypeError 且
        # _release_engine 从不执行——用 partial 在连接时绑死 engine。
        # 显式 DirectConnection：finished 连普通函数（无 QObject 接收者）时
        # AutoConnection 在 PySide6 下不会触发；Direct 则在线程收尾时直接执行，
        # _release_engine 只做 list.remove，跨线程安全，且不依赖窗口存活
        self._engine.finished.connect(
            functools.partial(_release_engine, self._engine), Qt.DirectConnection
        )
        self._engine.task_started.connect(self._on_task_started)
        self._engine.task_completed.connect(self._on_task_completed)
        self._engine.all_completed.connect(self._on_all_completed)

        self._cancel_requested = False
        self._running = True
        self._start_btn.setText("取消")
        try:
            self._engine.start()
        except Exception as exc:
            # 引擎没跑起来（线程创建失败等极端情形）：此时 tee 已装、
            # _running 已置——不兜底会让 stdout 挂到面板销毁、按钮停在
            # 「取消」。整组还原到 Start 前状态，面板保持可用可重试。
            logger.error("Automation: 启动执行引擎失败: %s", exc, exc_info=True)
            engine = self._engine
            self._engine = None
            if engine is not None and engine in _LIVE_ENGINES:
                _LIVE_ENGINES.remove(engine)
            self._running = False
            self._cancel_requested = False
            try:
                self._start_btn.setEnabled(True)
                self._start_btn.setText("执行")
            except RuntimeError:
                logger.debug("Automation: start button already destroyed")
            self._restore_stdout()
            dialogs.warn(self, "Automation",
                         "执行引擎启动失败：{}".format(exc))

    def _cancel_execution(self):
        """请求取消：协作式，引擎在当前任务完成后才真正停止。

        引擎对主线程的同步等待是有意设计（见 execution_engine 模块文档），
        在途任务无法被打断，cancel 只在任务边界生效。因此这里不得立即把
        UI 复位成空闲——按钮保持「停止中」并禁用，直到引擎真正发出
        all_completed 由 _on_all_completed 复位；否则会留下"看似已取消、
        实际引擎还在跑"的窗口，期间再次 Start 会造成双引擎状态串扰。
        stdout 也不在此处恢复，让在途任务的收尾输出继续落进日志。
        """
        if self._engine is not None:
            self._engine.cancel()
        self._cancel_requested = True
        self._start_btn.setEnabled(False)
        self._start_btn.setText("停止中…")
        print("Automation: 已请求停止，将在当前任务完成后退出")

    def _on_task_started(self, idx: int, task_type: str, timestamp: str):
        """单个任务开始时的回调。"""
        print(f"任务 {idx + 1} ({task_type}) {timestamp}")

    def _on_task_completed(self, idx: int, ok: bool, msg: str, elapsed: float):
        """单个任务完成时的回调。"""
        if ok:
            hours = int(elapsed // 3600)
            minutes = int((elapsed % 3600) // 60)
            seconds = int(elapsed % 60)
            print(f"✓ - 执行成功 耗时: {hours:02d}时{minutes:02d}分{seconds:02d}秒")
        else:
            print(f"✗ - {msg}")

    def _on_all_completed(self, success: int, failed: int, timestamp: str, total_elapsed: float):
        """全部任务执行完毕的回调。"""
        hours = int(total_elapsed // 3600)
        minutes = int((total_elapsed % 3600) // 60)
        seconds = int(total_elapsed % 60)
        try:
            # 完成摘要固定四段（总共/成功/失败/取消，2026-11 用户拍板）：
            # 总共 = 本次运行的启用任务数（成功+失败+取消，禁用任务不计）；
            # 取消数读引擎 _cancelled_count（协作式取消生效点统计，在途
            # 任务已计入各自结果）。print 经 tee 同落日志与控制台
            cancelled = 0
            if self._engine is not None:
                cancelled = int(
                    getattr(self._engine, "_cancelled_count", 0) or 0)
            summary = (
                f"{timestamp} 执行完成 总耗时: {hours:02d}时{minutes:02d}分"
                f"{seconds:02d}秒 — 总共 {success + failed + cancelled}，"
                f"成功 {success}，失败 {failed}，取消 {cancelled}"
            )
            print(summary)
            print("=" * 80)  # 通过 tee 同时写入控制台和日志文件
        except Exception:
            # 底层 stdout 流被关闭等：输出失败不阻断收尾——状态复位与
            # stdout 还原必须执行，否则 tee 永久挂着、面板卡在执行态
            logger.warning("Automation: 收尾输出写入失败（已跳过）",
                           exc_info=True)
        finally:
            self._running = False
            self._cancel_requested = False
            try:
                self._start_btn.setEnabled(True)
                self._start_btn.setText("执行")
            except RuntimeError:
                logger.debug("Automation: start button already destroyed")
            self._engine = None
            self._restore_stdout()

    def _restore_stdout(self):
        """恢复被重定向的 stdout/stderr（幂等，可安全重复调用）。

        不看 ``_log_to_disk_enabled`` 现值 —— 开关可能在运行期间被改
        （换配置重载设置等），只要还有挂着的重定向就一律还原，否则开关
        关掉后 tee 永远卸不下来。共享状态清理持 _log_lock：引擎线程可能
        正持锁在途 _write_log，无锁收尾会关掉在写句柄、或让迟到写入重算
        路径拆出新文件。沿 _original 链 splice 摘掉**自己属主**（含无属主
        遗留）的层——不要求自家层在栈顶：多面板并存时自己的 tee 可能埋
        在别人下面（W1、W2 同时执行、W1 先收尾），只剥栈顶会让它漏摘并
        在对方收尾时被顶回栈顶；splice 对别人的存活层不动。
        """
        with self._ensure_log_lock():
            self._log_active = False
            sys.stdout = _strip_owned_tees(sys.stdout, self)
            sys.stderr = _strip_owned_tees(sys.stderr, self)
            self._current_log_path = None  # 清除日志路径缓存
            self._close_log_file()   # 重定向解除后日志句柄一并释放

    # ── 工具栏动作 ──────────────────────────────────────────

    # ── Auto Fill ───────────────────────────────────────────────────

    def _is_slot_empty_at(self, index: int) -> bool:
        """检查指定索引的槽是否为空（仅对 BUTTON_CLICK 类型判断）。

        判定条件：BUTTON_CLICK 类型 + parmPath 为空字符串。
        索引越界 或 非 BUTTON_CLICK → 返回 False（避免误覆盖其他类型任务）。
        """
        pp_le = self._get_button_click_widgets(index)
        if pp_le is None:
            return False
        return not pp_le.text().strip()

    def _get_button_click_widgets(self, index: int) -> QLineEdit | None:
        """定位指定槽的 BUTTON_CLICK 参数路径 LineEdit。

        返回 ``parmPath_le``(单字段,UI 层把 ``node_path`` + ``parm_name`` 合并
        显示,数据收集时再拆分 —— 见 ``_split_parm_path`` / ``_combine_parm_path``);
        任一前置条件不满足返回 ``None``:
          - 索引越界
          - 槽内缺少 ``taskType`` combo / 当前不是 BUTTON_CLICK
          - 缺少 ``paramsStacked`` / 当前 page 为空
          - 缺少 ``parmPath`` LineEdit

        统一 ``_is_slot_empty_at`` 和 ``_fill_slot_at`` 的 widget 查找逻辑,
        避免两处镜像的 findChild + None 守卫代码。
        """
        if not (0 <= index < len(self._slot_widgets)):
            return None
        slot = self._slot_widgets[index]

        combo = slot.findChild(QComboBox, "taskType")
        if combo is None or combo.currentIndex() != 0:  # 0 = BUTTON_CLICK
            return None

        stacked = slot.findChild(QStackedWidget, "paramsStacked")
        current_page = stacked.currentWidget() if stacked is not None else None
        if current_page is None:
            return None

        pp_le = current_page.findChild(QLineEdit, "parmPath")
        if pp_le is None:
            return None
        return pp_le

    def _fill_slot_at(self, index: int, data: dict) -> None:
        """用 data 填充指定索引的槽的输入控件（不创建新槽）。

        仅处理 BUTTON_CLICK 类型；其他类型直接 noop（防御性）。
        数据模型 ``node_path`` + ``parm_name`` 在 UI 层合并为单个
        ``parmPath`` 字段(见 ``_combine_parm_path``)。
        """
        if data.get("type") != "BUTTON_CLICK":
            return

        pp_le = self._get_button_click_widgets(index)
        if pp_le is None:
            return
        params = data.get("params", {})
        if not isinstance(params, dict):
            logger.warning("任务 %r 的 params 不是对象，跳过填充: %r",
                           data.get("type"), params)
            return
        pp_le.setText(_combine_parm_path(
            str(params.get("node_path") or ""),
            str(params.get("parm_name") or ""),
        ))

    def _find_trailing_empty_slots(self) -> list[int]:
        """从后往前扫描连续空槽（BUTTON_CLICK），返回索引列表（从小到大）。

        "连续"：从末尾往前，遇到第一个非空槽时停止扫描。
        返回从小到大：填充时从前往后顺序消费，**末尾保留空槽**
        （用户可继续手动填，而非末尾被填掉）。

        例：列表 [填, 填, 空, 空, 空] → 返回 [2, 3, 4]。
        """
        result = []
        for i in range(len(self._slot_widgets) - 1, -1, -1):
            if self._is_slot_empty_at(i):
                result.append(i)
            else:
                break
        result.reverse()
        return result

    def _on_auto_fill(self):
        """从当前选中的节点中提取 execute 按钮路径，填入任务列表。

        遍历 hou.selectedNodes()，对每个有 'execute' 参数的节点，
        构造 BUTTON_CLICK 任务：
          - 预扫描连续空槽队列（从后往前），逐个填入（不新增）
          - 空槽用完后仍有节点剩余 → 追加新槽

        **静默执行**：无选中节点 / 无有效节点 / 正常完成都**不打印、不弹窗、
        不写日志**(用户不要任何提醒)。失败由调用方(选中无效节点)默默处理。

        注意：``_find_trailing_empty_slots`` 只在循环开始前调用一次，
        维护索引队列逐个消费。否则 fill 后 widget text 立即更新，
        循环内重新扫描会把"刚填的槽"误判为非空，导致后续节点走新增分支。
        """
        import hou  # Houdini-only, 放入方法内部

        selected = hou.selectedNodes()
        if not selected:
            return

        # 预扫描一次，连续空槽索引队列（从小到大：填充时从前往后消费，
        # **末尾保留** 空槽给用户手动填，详见 _find_trailing_empty_slots 注释）
        empty_iter = iter(self._find_trailing_empty_slots())

        processed = 0
        for node in selected:
            parm = node.parm("execute")
            if parm is None:
                continue
            data = {
                "type": "BUTTON_CLICK",
                "params": {
                    "node_path": node.path(),
                    "parm_name": "execute",
                },
                "enabled": True,
            }
            try:
                idx = next(empty_iter)
                self._fill_slot_at(idx, data)
            except StopIteration:
                # 连续空槽已用完，新增
                self._add_slot(data)
            processed += 1

    def _slots_have_content(self) -> bool:
        """任务槽里是否有任何已填内容（清空确认用）。

        粗粒度判断：任一输入框非空、任一槽类型非默认、或槽数大于 1 即算
        有内容——确认场景宁多勿漏，不逐类型判默认值。
        """
        if len(self._slot_widgets) > 1:
            return True
        for slot in self._slot_widgets:
            combo = slot.findChild(QComboBox, "taskType")
            if combo is not None and combo.currentIndex() != 0:
                return True
            for le in slot.findChildren(QLineEdit):
                if le.text().strip():
                    return True
        return False

    def _on_clear(self):
        """清空所有槽,保留 1 个空槽。

        **必须同步清空 ``_slot_handles`` 平行列表** —— 漏掉会导致下次
        ``_renumber_slots``(在 ``_add_slot`` 里调)拿一堆已经被
        ``deleteLater()`` 的 handle 调 ``setText``,触发
        ``RuntimeError: Internal C++ object (_SlotHandle) already deleted``。
        与 ``_remove_slot``(双 pop)同款契约。
        """
        # 有内容先确认：清空不可逆——自动保存改版后磁盘配置在防抖窗口
        # （600ms）内即被覆盖，这个确认弹窗是唯一防线（误点后重填成本高）
        if self._slots_have_content() and not dialogs.question(
            self, "清空任务",
            f"当前有 {len(self._slot_widgets)} 个任务槽，确定全部清空？",
        ):
            return
        for slot in self._slot_widgets:
            self._slot_layout.removeWidget(slot)
            slot.deleteLater()
        self._slot_widgets.clear()
        self._slot_handles.clear()  # 平行列表必须同步 —— 见 docstring
        self._reset_drag_state()  # 槽全删了,拖动状态/指示线一并复位
        self._selected_index = None  # 选中指针随槽一起清空(同 _remove_slot 契约)
        self._last_selected_index = None  # 差量样式状态同步归零
        self._add_slot()

    # ── 窗口关闭 ───────────────────────────────────────────

    def closeEvent(self, event):
        """关闭时先落盘防抖窗口内的编辑（自动保存收尾），再取消执行中的
        任务并恢复 stdout 重定向。

        引擎线程无法被打断（有意设计，见 execution_engine）：关窗只请求取消，
        线程会继续挂在在途任务的同步等待上，等主线程空闲后在后台自然退出并
        完成收尾——期间由模块级 _LIVE_ENGINES 持有引用，防止运行中的 QThread
        被 GC 销毁。其信号随面板销毁自动断开，不会再回调本窗口。
        """
        # 自动保存收尾：任务列表草稿与引擎状态无关，先写后取消。
        # 失败 toast 告警（不拦关窗——停靠页签关闭没有否决通道，且盘满/
        # 权限坏掉时把用户锁在关不掉的窗口里更糟）
        if not self._flush_dirty_tasks():
            self._warn_flush_failed()
        if self._engine is not None:
            self._engine.cancel()
        # _running/_cancel_requested 不在此复位:状态收尾只能由
        # _on_all_completed/引擎负责 —— 面板子部件大概率收不到 closeEvent,
        # 这里被调用不代表窗口真正销毁,贸然复位会制造"假空闲"(按钮恢复
        # 可点,旧引擎迟到的 all_completed 又把新引擎状态打翻)。
        # stdout/日志句柄同样不在此还原:取消是协作式的,在途任务还要继续
        # 打印进日志直到引擎收尾,此处还原会把日志尾部截断——还原由
        # _on_all_completed 与 destroyed 兜底两条既有路径负责。
        super().closeEvent(event)
