"""
Automation — 无头子实例的控制台进度（external_progress.py）
=============================================================
跨应用执行无头模式的「看得见」部分：hython 没有界面，Houdini 自己的渲染
进度弹窗没人画，缓存 / 渲染跑到哪完全不可见。本模块给子实例补两样东西——
一个带进度条的控制台窗口，和一份带进度行的日志。

机制（H22.0.429 hython 实测；H21.0.440 经端到端探针确认整条链路行为
一致。详见 dev-notes/automation.md）：

1. **进度来源**：ROP 类节点（File Cache 内部的 render 节点也在内）带一个
   「Alfred Style Progress」开关（参数 ``alfprogress``，默认关）。打开后渲染
   循环**每帧**向标准输出打印一行 ``ALF_PROGRESS 42%``。环境变量
   ``ALF_PROGRESS`` 对这条链路不起作用，只有节点开关算数——所以引擎在
   按下按钮前临时打开全场景的开关、按完立刻恢复（``enable_alf_progress``）。
2. **日志即标准输出**：``ConsoleProgress.install`` 把 fd 1/2 直接指向 B 的
   日志文件。C++ 写的进度行与 Python 的 print 落进同一个文件、顺序天然
   一致；渲染过程从此**不写控制台**——不需要管道（不存在「管道没人读就
   写满卡死」），用户在窗口里选中文字也卡不住任务。
3. **控制台是日志的尾随视图**：一个守护线程每 0.25 秒读日志新增内容，
   普通行照打，``ALF_PROGRESS`` 行换算成单行刷新的状态行（进度条 + 百分比
   + 已用时 + 预计剩余）。``ProgressRenderer`` 是纯逻辑（不碰文件、不碰
   控制台、不起线程），无 hou、无 Qt，可离线测试。
4. **失败停留**：成功即关；有失败时窗口停留 ``FAILURE_HOLD_S`` 秒、按任意
   键提前关闭。只有**看得见的**控制台窗口才停——测试 / 探针用的隐藏启动
   不停，不给无人值守的队列平白加延迟。

本文件同时被 H21（Python 3.11）与 H22（Python 3.13）执行，只用标准库；
``import hou`` 只在函数内。
"""

import os
import re
import sys
import threading
import time
import unicodedata
from typing import Callable, Optional

from houtools.core.log import get_logger
from .task_types import ButtonClickParams, ExternalRunParams, mode_label

logger = get_logger("automation.progress")

# ROP 类节点上「Alfred Style Progress」开关的参数名（File Cache 顶层节点
# 也有同名参数，传给内部 render 节点）
ALF_PARM = "alfprogress"

# 进度行：渲染循环每帧一行，形如 ``ALF_PROGRESS 42%``
_ALF_LINE = re.compile(r"^\s*ALF_PROGRESS\s+(\d+(?:\.\d+)?)\s*%", re.IGNORECASE)

BAR_WIDTH = 20
POLL_INTERVAL_S = 0.25        # 控制台视图读日志的间隔（纯展示，不参与完成判定）
ETA_MIN_PERCENT = 10.0        # 进度过了一成之后才给「预计剩余」，之前样本太少
FAILURE_HOLD_S = 60.0         # 失败停留上限：按键提前结束；到点自动关
CONSOLE_TITLE = "HouTools · 跨应用执行（无头）"
_HOLD_LINE = "执行失败：窗口将在 {} 秒后关闭，按任意键立即关闭"

# 开关参数「关」的普通取值（H21/H22 的 toggle 存 on/off）。只翻这种参数：
# 表达式参数对 ``set`` 不生效，关键帧参数 ``set`` 会新增关键帧（均实测，
# 见 ``_is_plain_toggle``）
_PLAIN_OFF = ("0", "off", "false")

# 控制台 / 日志里的一行任务描述；Webhook 只写类型名——URL 本身是调用凭证
TASK_LABELS = {
    "BUTTON_CLICK": "按钮点击",
    "FLIPBOOK": "Flipbook",
    "HOME_ASSISTANT": "Webhook",
    "OPEN_DW": "打开DW",
    "EXTERNAL_RUN": "跨应用执行",
}


# ── 纯函数（无 hou / 无控制台 / 无线程）────────────────────────────

def parse_alf_progress(line: str) -> Optional[float]:
    """``ALF_PROGRESS 42%`` → ``42.0``；不是进度行返回 None。"""
    match = _ALF_LINE.match(line or "")
    return float(match.group(1)) if match else None


def format_duration(seconds) -> str:
    """秒 → ``HH:MM:SS``（小时不封顶：40 小时任务就是 ``40:00:00``）。"""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return "{:02d}:{:02d}:{:02d}".format(hours, minutes, secs)


def display_width(text: str) -> int:
    """控制台列宽：全角 / 宽字符算 2 列，其余算 1 列。

    状态行靠「回车 + 空格覆盖」擦除，必须知道上一行占了多少列。只对
    **无歧义**的宽度成立——``█`` ``·`` ``…`` 这类 East Asian Ambiguous
    字符在中文控制台里按 2 列渲染、在别的字体下按 1 列，所以状态行里
    一律不用（进度条用 ASCII）。
    """
    return sum(2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
               for char in text)


def render_bar(percent: Optional[float], width: int = BAR_WIDTH) -> str:
    """ASCII 进度条：``[########------------]``；``None`` = 还没有进度。"""
    if percent is None:
        return "[" + "-" * width + "]"
    filled = int(round(min(max(percent, 0.0), 100.0) / 100.0 * width))
    return "[" + "#" * filled + "-" * (width - filled) + "]"


def estimate_remaining(stage_elapsed: float, percent: float) -> Optional[float]:
    """当前阶段的预计剩余秒数：已耗时 × 剩余比例。

    只是个估算——它假设每帧耗时相同。进度不足一成时样本太少，返回
    None，状态行不显示「预计剩余」；长帧任务（单帧跑几分钟）第一帧
    结束前连百分比都没有，状态行显示「--%」。
    """
    if percent < ETA_MIN_PERCENT:
        return None
    return stage_elapsed * (100.0 - percent) / percent


def task_label(type_value: str, params=None) -> str:
    """控制台 / 日志里的一行任务描述（类型名 + 关键参数）。"""
    label = TASK_LABELS.get(str(type_value or ""), str(type_value or "未知任务"))
    if isinstance(params, ButtonClickParams):
        return "{} {} {}".format(label, params.node_path, params.parm_name)
    if isinstance(params, ExternalRunParams):
        return "{} {} / {}（{}）".format(
            label, os.path.basename(params.hip_path),
            params.config_name, mode_label(params.mode))
    return label


# ── 状态行渲染（纯逻辑）──────────────────────────────────────────

class ProgressRenderer:
    """状态行的纯逻辑：吃任务起止 / 日志行 / 计时，吐「该往控制台写的文本」。

    控制台最后一行永远是状态行；来一条日志就先把状态行擦掉、打印日志、
    再把状态行画回去。擦除靠回车 + 空格覆盖，所以状态行总宽必须小于
    控制台宽度（80 列）——一旦换行，回车就回不到行首了。

    所有公开方法自带锁：任务起止来自主线程（引擎信号的槽），日志行与
    计时来自尾随线程。返回 ``None`` = 这次不需要写任何东西。
    """

    def __init__(self, total_tasks: int = 0, run_started: Optional[float] = None):
        self._lock = threading.Lock()
        self._total = max(0, int(total_tasks))
        self._current = 0            # 已开始的任务序号（1 起；0 = 还没开始）
        self._run_started = (time.monotonic() if run_started is None
                             else run_started)
        self._percent = None         # 当前阶段百分比；None = 没有进度可报
        self._stage_started = None   # 当前阶段第一行进度到达的时刻
        self._shown_cols = 0         # 屏幕上状态行占的列数（0 = 当前没有）
        self._last_status = ""

    def set_total(self, total_tasks: int) -> None:
        with self._lock:
            self._total = max(0, int(total_tasks))

    def task_started(self, index: int) -> None:
        """第 ``index``（0 起）个任务开始：序号前移，进度归零。"""
        with self._lock:
            self._current = index + 1
            self._clear_stage()

    def task_finished(self) -> None:
        """当前任务结束：保留序号，进度归零（下一任务的进度另起一阶段）。"""
        with self._lock:
            self._clear_stage()

    def feed_line(self, line: str, now: Optional[float] = None) -> Optional[str]:
        """喂一行日志：进度行刷新状态行，其余行打印后重画状态行。"""
        now = time.monotonic() if now is None else now
        percent = parse_alf_progress(line)
        with self._lock:
            if percent is None:
                return self._print(line, now)
            if (self._percent is None or percent < self._percent):
                # 新阶段（或第一行）：一个按钮里先后存两个缓存时会从 0% 重新开始
                self._stage_started = now
            self._percent = percent
            return self._draw(now)

    def tick(self, now: Optional[float] = None) -> Optional[str]:
        """计时刷新：状态行在屏幕上且文字变了才重画（已用时每秒变一次）。"""
        now = time.monotonic() if now is None else now
        with self._lock:
            if not self._shown_cols:
                return None
            return None if self._status(now) == self._last_status else self._draw(now)

    def finish(self) -> Optional[str]:
        """收尾：擦掉状态行，光标留在空行行首；屏幕上本来就没有则返回 None。"""
        with self._lock:
            return self._wipe() or None

    def _clear_stage(self) -> None:
        self._percent = None
        self._stage_started = None

    def _status(self, now: float) -> str:
        elapsed = format_duration(now - self._run_started)
        head = "{}/{} ".format(self._current, self._total)
        if self._percent is None:
            return "{}{}   --%   已用时 {}".format(head, render_bar(None), elapsed)
        text = "{}{}{:3.0f}%   已用时 {}".format(
            head, render_bar(self._percent), self._percent, elapsed)
        eta = estimate_remaining(now - self._stage_started, self._percent)
        if eta is not None:
            text += "   预计剩余 {}".format(format_duration(eta))
        return text

    def _wipe(self) -> str:
        if not self._shown_cols:
            return ""
        text = "\r" + " " * self._shown_cols + "\r"
        self._shown_cols = 0
        return text

    def _draw(self, now: float) -> str:
        text = self._status(now)
        cols = display_width(text)
        # 新行比上一行短时补空格，盖掉上一行多出来的尾巴
        out = ("\r" + text + " " * max(self._shown_cols - cols, 0)
               if self._shown_cols else text)
        self._shown_cols = max(self._shown_cols, cols)
        self._last_status = text
        return out

    def _print(self, line: str, now: float) -> str:
        out = self._wipe() + line + "\n"
        text = self._status(now)
        out += text
        self._shown_cols = display_width(text)
        self._last_status = text
        return out


# ── 控制台窗口（Win32，全部尽力而为）─────────────────────────────

def _fd_is_console(fd: int) -> bool:
    """fd 指向的是不是控制台屏幕缓冲（``GetConsoleMode`` 只对控制台句柄成功）。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        mode = wintypes.DWORD()
        return bool(ctypes.windll.kernel32.GetConsoleMode(
            wintypes.HANDLE(msvcrt.get_osfhandle(fd)), ctypes.byref(mode)))
    except Exception as exc:
        logger.debug("控制台判定失败（按非控制台处理）: %s", exc)
        return False


def console_is_visible() -> bool:
    """当前进程有没有一个**看得见的**控制台窗口（= 可能有人在看）。

    ``CREATE_NO_WINDOW`` 启动的隐藏控制台 ``GetConsoleWindow`` 返回空；
    管道 / 重定向的会话没有窗口。两者都不该做「失败停留」。
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.GetConsoleWindow.restype = wintypes.HWND
        user32 = ctypes.windll.user32
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        window = kernel32.GetConsoleWindow()
        return bool(window and user32.IsWindowVisible(window))
    except Exception as exc:
        logger.debug("控制台窗口判定失败（按不可见处理）: %s", exc)
        return False


def _set_console_title(text: str) -> None:
    """给控制台窗口起名（默认标题是 hython.exe 的完整路径）。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetConsoleTitleW(text)
    except Exception as exc:
        logger.debug("设置控制台标题失败（忽略）: %s", exc)


def _write_console(handle, text: str) -> bool:
    """``WriteConsoleW``：按 Unicode 直写，不受控制台代码页影响（中文不乱码）。"""
    try:
        import ctypes
        from ctypes import wintypes

        written = wintypes.DWORD()
        return bool(ctypes.windll.kernel32.WriteConsoleW(
            wintypes.HANDLE(handle), text, len(text), ctypes.byref(written), None))
    except Exception as exc:
        logger.debug("控制台写入失败（忽略）: %s", exc)
        return False


def _key_pressed() -> bool:
    """有没有按键待取（取走一个）。标准输入不是控制台时恒为 False。"""
    try:
        import msvcrt

        if msvcrt.kbhit():
            msvcrt.getwch()
            return True
    except Exception as exc:
        logger.debug("按键检测失败（忽略）: %s", exc)
    return False


def hold_before_exit(seconds: float, write: Callable[[str], bool]) -> None:
    """失败停留：倒计时 ``seconds`` 秒，按任意键提前结束。

    ``write`` 往控制台写一段文本并返回是否写得出去；写不出去（窗口已被
    关掉）就不再停。上限保证无人值守的队列不会被一个失败卡住。
    """
    deadline = time.monotonic() + max(0.0, float(seconds))
    shown_left = None
    cols = 0
    while True:
        left = max(0, int(round(deadline - time.monotonic())))
        if left != shown_left:
            text = _HOLD_LINE.format(left)
            out = ("\r" + " " * cols + "\r") if cols else ""
            if not write(out + text):
                return
            cols = display_width(text)
            shown_left = left
        if left <= 0 or _key_pressed():
            break
        time.sleep(0.2)
    write("\n")


# ── 运行期对象：日志尾随 + 控制台视图 ────────────────────────────

class ConsoleProgress:
    """无头子实例的控制台视图：把日志的新增内容搬到控制台，并画状态行。

    用法（``external_bootstrap`` 的无头分支）::

        progress = ConsoleProgress.install(log_path)
        print("任何输出")              # 落进日志，也出现在控制台
        progress.bind(engine, tasks)   # 任务起止行 + 状态行序号
        engine.run_sync()
        progress.close()               # 清状态行、停线程
        progress.hold()                # 失败时调用：停留 / 按键即关

    控制台只由尾随线程写（``close`` 之后归主线程），不存在两个线程抢
    同一行的问题。写不出去（管道断开、NUL）时静默丢弃：日志文件才是
    完整记录，控制台只是视图。
    """

    def __init__(self, log_path: str, console_fd: int, console_handle,
                 visible: bool, stream, start_pos: int,
                 renderer: ProgressRenderer):
        self._log_path = log_path
        self._console_fd = console_fd        # 重定向之前留下的原标准输出
        self._handle = console_handle        # 控制台句柄；None = 不是控制台
        self._visible = visible
        self._stream = stream                 # 持有日志文件对象（fd 1/2 的真身）
        self._start_pos = start_pos
        self._renderer = renderer
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._pos = start_pos                 # 尾随线程已读到的文件位置
        # 待生效的状态变更 ``[(日志位置, 回调)]``：见 ``_defer``
        self._events = []
        self._events_lock = threading.Lock()

    @classmethod
    def install(cls, log_path: str,
                run_started: Optional[float] = None) -> "ConsoleProgress":
        """标准输出改指日志文件，接上控制台视图并启动尾随线程。

        只在日志文件打不开时抛 ``OSError``（调用方按「没有日志」继续，
        与界面模式同一口径）；其余环节都是尽力而为。
        """
        os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
        console_fd = os.dup(1)
        try:
            stream = open(log_path, "a", encoding="utf-8", newline="\n")
        except OSError:
            os.close(console_fd)
            raise
        start_pos = stream.tell()
        os.dup2(stream.fileno(), 1)
        os.dup2(stream.fileno(), 2)
        # 重建行缓冲的 UTF-8 流：启动时标准输出若不是控制台，Python 的
        # stdout 是整块缓冲，print 会攒在缓冲里——日志与控制台都会滞后
        sys.stdout = open(1, "w", encoding="utf-8", errors="replace",
                          buffering=1, newline="\n", closefd=False)
        sys.stderr = open(2, "w", encoding="utf-8", errors="replace",
                          buffering=1, newline="\n", closefd=False)

        is_console = _fd_is_console(console_fd)
        handle = None
        visible = False
        if is_console:
            import msvcrt
            handle = msvcrt.get_osfhandle(console_fd)
            visible = console_is_visible()
            _set_console_title(CONSOLE_TITLE)

        progress = cls(log_path, console_fd, handle, visible, stream, start_pos,
                       ProgressRenderer(run_started=run_started))
        progress._start()
        return progress

    def bind(self, engine, tasks) -> None:
        """接引擎的任务起止信号：日志里每条任务有始有终，状态行跟着报序号。

        无头下信号在 ``run_sync`` 的调用线程里直连直跑，槽里的 print
        落进日志，由尾随线程搬到控制台。
        """
        total = len(tasks)
        self._renderer.set_total(total)

        def _started(index, type_value, _timestamp):
            params = tasks[index].params if 0 <= index < total else None
            print("[{}] 任务 {}/{} 开始：{}".format(
                time.strftime("%H:%M:%S"), index + 1, total,
                task_label(type_value, params)))
            self._defer(lambda index=index: self._renderer.task_started(index))

        def _completed(index, ok, message, elapsed):
            stamp = time.strftime("%H:%M:%S")
            if ok:
                print("[{}] 任务 {}/{} 完成，用时 {:.1f} 秒".format(
                    stamp, index + 1, total, elapsed))
            else:
                print("[{}] 任务 {}/{} 失败：{}".format(
                    stamp, index + 1, total, str(message).strip()))
            self._defer(self._renderer.task_finished)

        engine.task_started.connect(_started)
        engine.task_completed.connect(_completed)

    def _defer(self, change: Callable[[], None]) -> None:
        """把一次状态变更排到**此刻的日志位置之后**，由尾随线程按序生效。

        主线程不能直接改渲染状态：尾随线程每 0.25 秒读一次日志，上一个
        任务留下的最后一行进度（``100%``）可能被读到下一个任务开始之后，
        刚归零的进度条又会被这行旧数据点亮。记下「打印这行时日志写到
        哪了」，等尾随线程读过这个位置再生效，状态变化就和日志行严格
        同序。
        """
        try:
            sys.stdout.flush()
        except Exception as exc:
            logger.debug("标准输出 flush 失败（忽略）: %s", exc)
        with self._events_lock:
            self._events.append((self._stream.tell(), change))

    def _apply_events(self, upto: int) -> bool:
        """生效日志位置不超过 ``upto`` 的状态变更；返回是否有变更。

        尾随线程在喂一行日志**之前**调用：排在某一行上的变更（任务
        开始 / 结束都紧跟自己那行打印）先于该行生效，这一行之后重画的
        状态行就是新状态。
        """
        applied = False
        with self._events_lock:
            while self._events and self._events[0][0] <= upto:
                self._events.pop(0)[1]()
                applied = True
        return applied

    def write(self, text: str) -> bool:
        """往控制台写一段已渲染好的文本；返回是否写得出去。"""
        if not text:
            return True
        try:
            if self._handle is not None:
                return _write_console(self._handle, text)
            os.write(self._console_fd, text.encode("utf-8", "replace"))
            return True
        except OSError as exc:
            # 管道断开 / 句柄失效：控制台没了，日志不受影响
            logger.debug("控制台进度输出中断（忽略）: %s", exc)
            return False

    def drain(self, timeout: float = 2.0) -> None:
        """等尾随线程把日志里已有的内容搬到控制台（最多 ``timeout`` 秒）。"""
        if self._stop.is_set():
            return
        try:
            sys.stdout.flush()
        except Exception as exc:
            logger.debug("标准输出 flush 失败（忽略）: %s", exc)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not self._stop.is_set():
            try:
                if self._pos >= os.path.getsize(self._log_path):
                    return
            except OSError as exc:
                logger.debug("读取日志大小失败（忽略）: %s", exc)
                return
            time.sleep(0.05)

    def close(self) -> None:
        """收尾：搬完日志尾部、停线程、擦掉状态行。之后 print 仍进日志。"""
        self.drain()
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self.write(self._renderer.finish() or "")

    def hold(self, seconds: float = FAILURE_HOLD_S) -> None:
        """失败停留：只在控制台窗口看得见时生效（见 ``hold_before_exit``）。"""
        if self._visible:
            hold_before_exit(seconds, self.write)

    def _start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="ht-ext-progress", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        """尾随线程：读日志新增内容 → 渲染 → 写控制台，直到被停。"""
        pending = b""                       # 还没遇到换行的尾巴
        pending_pos = self._start_pos       # ``pending`` 第一个字节的文件位置
        pos = self._start_pos
        try:
            reader = open(self._log_path, "rb")
        except OSError as exc:
            logger.debug("打开日志失败，控制台不再显示进度: %s", exc)
            return
        with reader:
            while not self._stop.is_set():
                try:
                    reader.seek(pos)
                    data = reader.read()
                    pos = reader.tell()
                except OSError as exc:
                    logger.debug("读取日志尾部失败（忽略）: %s", exc)
                    data = b""
                self._pos = pos
                pending += data
                # 只解完整的行：多字节字符不会被从中间切开
                while b"\n" in pending:
                    raw, pending = pending.split(b"\n", 1)
                    pending_pos += len(raw) + 1
                    # 排到这一行的状态变更先于这一行生效：紧随其后重画
                    # 的状态行直接就是新状态，不用再补一次重画
                    self._apply_events(pending_pos)
                    text = raw.decode("utf-8", "replace").rstrip("\r")
                    if not self.write(self._renderer.feed_line(text) or ""):
                        self._stop.set()      # 控制台没了；drain 不必再等
                        return
                if not self.write(self._renderer.tick() or ""):
                    self._stop.set()
                    return
                self._stop.wait(POLL_INTERVAL_S)


# ── 进度开关（需要 hou）──────────────────────────────────────────

def _is_plain_toggle(parm) -> bool:
    """开关参数的取值是不是普通的关（可以安全地 set）。

    带表达式 / 通道引用的参数 ``rawValue`` 返回表达式本身，不在普通
    取值之内。带关键帧的参数当前值可能恰好是「关」，但对它 ``set``
    会**新增一个关键帧**（H21 / H22 实测：2 个关键帧变 3 个），所以
    关键帧一律排除。判断按能力探测：H21 / H22 实测都没有
    ``isAnimated``，实际走 ``keyframes``。
    """
    if parm.rawValue().strip().lower() not in _PLAIN_OFF:
        return False
    is_animated = getattr(parm, "isAnimated", None)
    if is_animated is not None:
        return not is_animated()
    return not parm.keyframes()


def enable_alf_progress(hou) -> Callable[[], None]:
    """临时打开场景里所有「Alfred Style Progress」开关，返回恢复函数。

    只动取值是普通「关」、且不带关键帧的参数（见 ``_is_plain_toggle``）。
    带表达式的不碰——File Cache 内部 render 节点的值是
    ``ch("../alfprogress")``，本来就跟随上层。恢复时节点可能已被按钮
    回调删掉，逐个容错、不抛。

    调用方必须 ``try/finally`` 恢复：开关只该在按下按钮的这一小段
    时间内是开的。任务中途的保存（``dl_Submit`` 点击前的强制保存发生在
    这段之外）不会把它写进工程。
    """
    flipped = []
    untouched = 0
    try:
        nodes = hou.node("/").allNodes()
    except Exception as exc:
        logger.debug("枚举场景节点失败，进度开关保持原样: %s", exc)
        return lambda: None
    for node in nodes:
        parm = None
        try:
            parm = node.parm(ALF_PARM)
            if parm is not None and _is_plain_toggle(parm):
                parm.set(1)
                flipped.append(parm)
        except Exception:
            # 单个节点改不动（锁定的 HDA 等）不影响其余节点
            untouched += 1
    if untouched:
        logger.debug("%d 个节点的进度开关改不动（锁定 / 只读），跳过", untouched)

    def _restore():
        gone = 0
        while flipped:
            parm = flipped.pop()
            try:
                parm.set(0)
            except Exception:
                # 节点已被回调删除：内存里的值随节点一起没了，无需恢复
                gone += 1
        if gone:
            logger.debug("%d 个节点的进度开关随节点删除，未恢复", gone)

    return _restore
