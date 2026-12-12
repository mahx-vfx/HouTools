"""批量打包：单个 hython 进程循环全部工程（设计文档 §10）。

**为什么单进程**（spike 实测，H22.0.429）：

- 损坏 / 不存在 / 截断 hip **全部抛可捕获** ``OperationFailed``，进程存活，
  后续工程正常加载 —— 单进程循环不会因单个工程失败而整批中断。
- 进程启动 ~6.8s/次。48 个工程若每工程起一个进程，光启动就白等 ~5.4 分钟；
  单进程只付一次。

**与 automation 的差异**：那边用 ``houdini -foreground waitforui``（GUI）且
**明确不保存 hip**；打包必须保存，所以用 ``hython``（无 GUI）跑
``batch_worker.py``。

**无人值守约束**：
- 零文件 / 帧不存在等异常**只写报告不弹窗**（弹窗无人应答）。
- 进度走 stdout 行协议（``HTPROGRESS {json}``）+ 追加式 ``progress.jsonl``
  双通道（实测都可用）。
- 每个工程独立日志与报告；失败记录并继续。

本模块（队列/编排）**无 hou / 无 Qt 依赖**，可无头测试；真正跑 HOM 的部分
在 ``batch_worker.py``（hython 内执行）。
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field

from houtools.core.constants import PROJECT_ROOT
from houtools.core.log import get_logger
from houtools.package import collect as _collect
from houtools.package import profile as _profile

log = get_logger("package.batch")

# 队列状态（设计文档 §10.1）
STATE_PENDING = "pending"
STATE_OPENING = "opening"
STATE_SCANNING = "scanning"
STATE_EVALUATING = "evaluating"
STATE_PREFLIGHT = "preflight"
STATE_COPYING = "copying"
STATE_REWRITING = "rewriting"
STATE_VERIFYING = "verifying"
STATE_COMPLETED = "completed"
STATE_FAILED = "failed"
STATE_SKIPPED = "skipped"
STATE_CANCELLED = "cancelled"

ALL_STATES = (STATE_PENDING, STATE_OPENING, STATE_SCANNING, STATE_EVALUATING,
              STATE_PREFLIGHT, STATE_COPYING, STATE_REWRITING,
              STATE_VERIFYING, STATE_COMPLETED, STATE_FAILED, STATE_SKIPPED,
              STATE_CANCELLED)

TERMINAL_STATES = (STATE_COMPLETED, STATE_FAILED, STATE_SKIPPED,
                   STATE_CANCELLED)

STATE_LABELS = {
    STATE_PENDING: "等待打包",
    STATE_OPENING: "打开工程",
    STATE_SCANNING: "扫描依赖",
    STATE_EVALUATING: "应用方案",
    STATE_PREFLIGHT: "打包前检查",
    STATE_COPYING: "复制资源",
    STATE_REWRITING: "改写路径",
    STATE_VERIFYING: "验证输出",
    STATE_COMPLETED: "已完成",
    STATE_FAILED: "失败",
    STATE_SKIPPED: "已跳过",
    STATE_CANCELLED: "已取消",
}

# 子进程协议
ENV_TICKET = "HOUTOOLS_PACKBATCH_TICKET"
WORKER_REL = os.path.join("houtools", "package", "batch_worker.py")
PROGRESS_PREFIX = "HTPROGRESS "
DONE_MARK = "HTDONE"

STARTUP_TIMEOUT_S = 120.0     # 启动阶段有界（hython 冷启动 ~7s，留足余量）
POLL_INTERVAL_S = 0.5


@dataclass
class Job:
    """队列里的一个工程。"""

    hip_path: str
    index: int = 0
    state: str = STATE_PENDING
    stage: str = ""
    detail: str = ""
    error: str = ""
    scanned: int = -1          # 扫描到的引用数（打开前必须保持 -1）
    included: int = -1
    copied: int = -1
    bytes: int = -1
    report_path: str = ""
    log_path: str = ""
    elapsed: float = 0.0

    @property
    def finished(self):
        return self.state in TERMINAL_STATES

    def to_dict(self):
        return {
            "hip_path": self.hip_path, "index": self.index,
            "state": self.state, "stage": self.stage, "detail": self.detail,
            "error": self.error, "scanned": self.scanned,
            "included": self.included, "copied": self.copied,
            "bytes": self.bytes, "report_path": self.report_path,
            "log_path": self.log_path, "elapsed": self.elapsed,
        }


@dataclass
class BatchResult:
    """整批结果汇总。"""

    jobs: list = field(default_factory=list)
    cancelled: bool = False
    elapsed: float = 0.0
    error: str = ""            # 进程级错误（许可失败/启动卡住等）
    profile_id: str = ""
    profile_fingerprint: str = ""

    def counts(self):
        result = {}
        for job in self.jobs:
            result[job.state] = result.get(job.state, 0) + 1
        return result

    def summary(self):
        counts = self.counts()
        return "成功 {} · 失败 {} · 跳过 {} · 取消 {}".format(
            counts.get(STATE_COMPLETED, 0), counts.get(STATE_FAILED, 0),
            counts.get(STATE_SKIPPED, 0), counts.get(STATE_CANCELLED, 0))


# ----------------------------------------------------------------------
# ticket / result（原子写，与 automation.external_run 同一手法）
# ----------------------------------------------------------------------
def _atomic_write_json(path, data):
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


def read_json(path):
    """读一个 JSON 对象；缺失/损坏/顶层非对象一律返回 None。"""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        log.debug("读取运行文件失败: %s (%s)", path, exc)
        return None
    return data if isinstance(data, dict) else None


def new_ticket(hips, profile_path, output_root, package_name="HT_PackBatch",
               run_dir="", profile_id="", profile_fingerprint=""):
    """构造传给子进程的 ticket。

    ``hips`` 是工程路径列表；``profile_path`` 是方案 JSON 的绝对路径（子进程
    自己读，不通过 ticket 传规则内容——避免大 payload 与版本漂移）。
    """
    return {
        "run_id": uuid.uuid4().hex,
        "hips": list(hips),
        "profile_path": profile_path,
        "output_root": output_root,
        "package_name": package_name,
        "run_dir": run_dir,
        "profile_id": profile_id,
        "profile_fingerprint": profile_fingerprint,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def worker_path():
    """子进程脚本的绝对路径（Windows 上必须绝对路径）。"""
    return str(PROJECT_ROOT / "python3.13libs" / WORKER_REL)


def build_command(exe, worker=None):
    """``hython <worker 绝对路径>``。"""
    return [exe, worker or worker_path()]


def child_env(ticket_path, base_env=None):
    """子进程环境：继承父进程 + ticket 路径。"""
    env = dict(base_env if base_env is not None else os.environ)
    env[ENV_TICKET] = ticket_path
    return env


# ----------------------------------------------------------------------
# 进度解析
# ----------------------------------------------------------------------
def parse_progress_line(line):
    """解析一行 stdout；是进度行返回 dict，否则 None。"""
    if not line or not line.startswith(PROGRESS_PREFIX):
        return None
    try:
        data = json.loads(line[len(PROGRESS_PREFIX):])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def apply_progress(jobs, data):
    """把一条进度应用到队列。返回是否发生了变化。"""
    index = data.get("index")
    if not isinstance(index, int) or not 0 <= index < len(jobs):
        return False
    job = jobs[index]
    changed = False
    state = data.get("state")
    if state in ALL_STATES and state != job.state:
        job.state = state
        changed = True
    for attr in ("stage", "detail", "error"):
        value = data.get(attr)
        if isinstance(value, str) and value != getattr(job, attr):
            setattr(job, attr, value)
            changed = True
    for attr in ("scanned", "included", "copied", "bytes"):
        value = data.get(attr)
        if isinstance(value, int) and value != getattr(job, attr):
            setattr(job, attr, value)
            changed = True
    return changed


# ----------------------------------------------------------------------
# 运行
# ----------------------------------------------------------------------
def run_batch(hips, profile_path, output_root, hython_exe,
              package_name="HT_PackBatch", run_dir="", on_progress=None,
              stop_event=None, startup_timeout=STARTUP_TIMEOUT_S,
              env=None):
    """跑一批工程，返回 :class:`BatchResult`。

    **批量开始前不展示任何依赖数/容量**——每个 ``Job`` 的 ``scanned`` /
    ``included`` / ``copied`` / ``bytes`` 初始为 -1，只有子进程真正打开工程
    并扫描后才填。

    ``stop_event`` 是 ``threading.Event``：置位后终止子进程并标记取消。
    """
    started = time.time()
    result = BatchResult()
    jobs = [Job(hip_path=path, index=i) for i, path in enumerate(hips)]
    result.jobs = jobs
    if not hips:
        result.error = "队列为空"
        return result

    run_dir = run_dir or os.path.join(output_root, "_batch_runs",
                                      time.strftime("%Y%m%d_%H%M%S"))
    try:
        os.makedirs(run_dir, exist_ok=True)
    except OSError as exc:
        result.error = "无法创建运行目录：{}".format(exc)
        return result

    ticket_path = os.path.join(run_dir, "ticket.json")
    result_path = os.path.join(run_dir, "result.json")
    progress_path = os.path.join(run_dir, "progress.jsonl")

    if profile_path == _profile.ALL_PACK_SENTINEL:    # 内置「全部打包」不落盘
        profile = _profile.builtin_all_pack()
    else:
        profile = read_json(profile_path) or {}
    result.profile_id = profile.get("id", "")
    result.profile_fingerprint = profile.get("fingerprint", "")
    ticket = new_ticket(hips, profile_path, output_root, package_name,
                        run_dir, result.profile_id,
                        result.profile_fingerprint)
    try:
        _atomic_write_json(ticket_path, ticket)
    except OSError as exc:
        result.error = "无法写 ticket：{}".format(exc)
        return result

    command = build_command(hython_exe)
    try:
        proc = subprocess.Popen(
            command, env=child_env(ticket_path, env),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1)
    except OSError as exc:
        result.error = "无法启动 hython：{}".format(exc)
        return result

    started_marker = False
    try:
        # 启动阶段有界：只等「子进程写出第一行进度或直接退出」
        deadline = time.time() + startup_timeout
        while True:
            if stop_event is not None and stop_event.is_set():
                _terminate(proc)
                result.cancelled = True
                break
            line = proc.stdout.readline() if proc.stdout else ""
            if not line:
                if proc.poll() is not None:
                    break
                if time.time() > deadline:
                    _terminate(proc)
                    result.error = (
                        "启动阶段超时（{}s）：子进程未产出任何进度，"
                        "可能卡在许可/环境".format(startup_timeout))
                    break
                continue
            line = line.rstrip("\n")
            data = parse_progress_line(line)
            if data is not None:
                started_marker = True
                apply_progress(jobs, data)
                if on_progress is not None:
                    on_progress(jobs, data)
                continue
            if line.strip() == DONE_MARK:
                break
            # 其他行是子进程日志，忽略（子进程自己写进逐工程日志）
        # 读剩余输出直到退出
        if proc.poll() is None:
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
    finally:
        _terminate(proc)

    # 汇总：子进程的 result.json 优先（它知道每个工程的最终状态）
    data = read_json(result_path)
    if data:
        for entry in data.get("jobs") or []:
            index = entry.get("index")
            if not isinstance(index, int) or not 0 <= index < len(jobs):
                continue
            job = jobs[index]
            for attr in ("state", "stage", "detail", "error", "report_path",
                         "log_path"):
                value = entry.get(attr)
                if isinstance(value, str):
                    setattr(job, attr, value)
            for attr in ("scanned", "included", "copied", "bytes"):
                value = entry.get(attr)
                if isinstance(value, int):
                    setattr(job, attr, value)
            elapsed = entry.get("elapsed")
            if isinstance(elapsed, (int, float)):
                job.elapsed = float(elapsed)
        result.error = data.get("error", "") or result.error
    elif not started_marker and not result.error:
        result.error = (
            "子进程未产出任何进度即退出（可能许可失败/启动崩溃），"
            "详见 {}".format(run_dir))
        for job in jobs:
            if not job.finished:
                job.state = STATE_FAILED
                job.error = "子进程未启动成功"

    if result.cancelled:
        for job in jobs:
            if not job.finished:
                job.state = STATE_CANCELLED

    result.elapsed = time.time() - started
    return result


def _terminate(proc):
    """终止子进程（已退出则忽略）。"""
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
    except OSError as exc:
        log.debug("终止子进程失败: %s", exc)


# ----------------------------------------------------------------------
# 报告
# ----------------------------------------------------------------------
def build_batch_report(result, profile_name="", houdini_version=""):
    """生成批量汇总报告文本（无人值守的唯一可观测渠道）。

    头部对齐打包日志（``collect.build_package_log``）：工具标识首行 +
    仓库地址行——接手人拿到报告即知由谁生成、源码在哪。
    """
    lines = ["{} 由开源工具 HouTools · Pack Batch 批量打包生成".format(
        time.strftime("%Y-%m-%d %H:%M:%S"))]
    lines.append("仓库地址 : {}".format(_collect.REPO_URL))
    lines.append("=" * 60)
    lines.append("生成时间 : {}".format(time.strftime("%Y-%m-%d %H:%M:%S")))
    if profile_name:
        lines.append("打包方案 : {}".format(profile_name))
    if result.profile_id:
        lines.append("方案 ID  : {}".format(result.profile_id))
    if result.profile_fingerprint:
        lines.append("方案指纹 : {}".format(result.profile_fingerprint))
    if houdini_version:
        lines.append("Houdini  : {}".format(houdini_version))
    lines.append("总耗时   : {:.1f}s".format(result.elapsed))
    lines.append("汇总     : {}".format(result.summary()))
    if result.error:
        lines.append("进程错误 : {}".format(result.error))
    lines.append("-" * 60)
    lines.append("逐工程结果（共 {} 个）:".format(len(result.jobs)))
    for job in result.jobs:
        label = STATE_LABELS.get(job.state, job.state)
        lines.append("  [{:>3}] {}  {}".format(
            job.index + 1, label, job.hip_path))
        if job.scanned >= 0:
            lines.append("        扫描 {} · 纳入 {} · 复制 {} 个文件".format(
                job.scanned, max(job.included, 0), max(job.copied, 0)))
        elif job.state == STATE_PENDING:
            lines.append("        尚未打开，不存在扫描结果")
        if job.error:
            lines.append("        错误: {}".format(job.error))
        if job.report_path:
            lines.append("        报告: {}".format(job.report_path))
        if job.log_path:
            lines.append("        日志: {}".format(job.log_path))
    lines.append("=" * 60)
    lines.append("说明: 批量开始前不展示未扫描工程的依赖数与容量；")
    lines.append("      每个工程打开后才产生真实扫描结果。")
    lines.append("      失败工程按队列策略记录并继续后续工程；")
    lines.append("      已完成工程不会因单项失败而回滚。")
    return "\n".join(lines) + "\n"
