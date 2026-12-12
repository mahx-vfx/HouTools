"""
Automation — 跨应用子实例启动脚本
==================================
由主工程 A 通过 ``houdini -foreground waitforui <本文件绝对路径>`` 启动，
等 GUI 就绪后执行本脚本。职责单一：

1. 读 ``HOUTOOLS_AUTORUN_TICKET`` 指向的 ticket，回写 ``started_at``
   启动标记（A 在 90 秒启动阶段结束时只读一次，兜住「进程还在但卡在
   许可/恢复弹窗」）；
2. 自己 ``hou.hipFile.load()`` 打开目标工程——不依赖命令行文件参数
   顺序（社区实测 Windows 上 .py 必须绝对路径、hip 顺序在部分版本不稳）；
3. 按 ticket 的绝对路径读取该工程的 Automation 配置，用**同一个**
   ``ExecutionEngine`` 串行执行；
4. 全部任务完成后写 ``result.json`` 回执，然后
   ``hou.exit(0, suppress_save_prompt=True)`` 直接退出。

★ 硬约束（2026-11 用户拍板）：
- **收尾阶段绝不新增 ``hou.hipFile.save()``**：不保存 hip、不写回工程。
  任务项内部的保存（``dl_Submit`` 点击前的强制保存）是必须且不可违背
  的已知边界，由引擎原样执行，本脚本一行都不干预；「不保存」只针对
  全部任务执行完成后的收尾动作。
- ``suppress_save_prompt=True`` 只抑制**退出时**的「是否保存」模态框，
  不拦截任务项内已发生的保存。少了它，任一按钮回调改过场景就会弹框，
  B 的进程句柄不消失，A 会永远等下去。
- ``hou.exit()`` 会抛 ``SystemExit``，而 ``ExecutionEngine.run()`` 有
  ``except BaseException`` 兜底会吞掉它 —— 退出动作必须挂在
  ``all_completed`` 之后、经 ``hdefereval.executeDeferred`` 排到主线程，
  不能在引擎的信号回调里同步直接调。

本文件同时被 H21（Python 3.11）与 H22（Python 3.13）执行，语法只用到
两者共有的子集。

两种运行模式（ticket 的 ``mode``，2026-12-13 用户拍板）——上面四步与全部
硬约束两条路完全相同，只有「谁来跑、怎么退出」不同：

- 界面模式（``houdini -foreground waitforui <本文件>``，默认）：引擎在
  QThread 里跑，收尾经 ``hdefereval`` 排到 GUI 主线程退出；
- 无头模式（``hython <本文件>``）：不打开界面。hython 里 ``hdefereval``
  不可导入（派发自动退化成直接执行），且主线程脚本一返回进程就结束、
  不等后台线程——所以引擎**同步直跑**（``run_sync``），跑完在同一层写
  回执、退出。配置里的 Flipbook 任务需要视口，由引擎单条跳过并在回执
  里记 ``skipped``，其余任务照常执行。hython 没有界面，Houdini 自己的
  渲染进度弹窗没人画——所以无头分支把标准输出直接指向 B 的日志文件，
  再由 ``external_progress`` 把日志尾随到子进程自己的控制台窗口、画
  一条进度条（成功即关，有失败才停留）。
"""

import os
import sys
import time
import traceback
from pathlib import Path


def _ensure_import_path():
    """正常情况下 HOUDINI_PATH 已把 pythonX.Ylibs 加进 sys.path（H21 的
    python3.11libs 入口壳会把 __path__ 指向 python3.13libs 真身）。
    兜底把真身目录插进去，防止某些启动方式下包尚未可见。
    """
    try:
        from houtools.automation import external_run  # noqa: F401
        return
    except ImportError:
        libs = str(Path(__file__).resolve().parents[2])
        if libs not in sys.path:
            sys.path.insert(0, libs)


_ensure_import_path()

from houtools.automation import external_run as ext  # noqa: E402
from houtools.automation import external_progress as extp  # noqa: E402

# 引擎不能被 GC：启动脚本执行完就返回，QThread 靠模块级引用活到收尾
_ENGINE = None


class _Tee:
    """把子实例的 stdout/stderr 同时写进 B 工程的日志（A 侧日志另算）。"""

    def __init__(self, original, stream):
        self._original = original
        self._stream = stream

    def write(self, text):
        for target in (self._original, self._stream):
            try:
                target.write(text)
                target.flush()
            except Exception:
                pass

    def flush(self):
        for target in (self._original, self._stream):
            try:
                target.flush()
            except Exception:
                pass

    def __getattr__(self, name):
        return getattr(self._original, name)


def _install_log(log_path):
    """界面模式：子实例的 stdout/stderr 同时写进 B 工程的日志（A 侧日志另算）。

    无头模式不走这里——它的标准输出直接指向日志文件
    （``extp.ConsoleProgress.install``），C++ 写的进度行也一并落盘。
    """
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    # errors="replace"：日志流不许因为个别不可编码的字符把整行丢掉
    stream = open(log_path, "a", encoding="utf-8", errors="replace")
    sys.stdout = _Tee(sys.stdout, stream)
    sys.stderr = _Tee(sys.stderr, stream)


def _hold_on_failure():
    """hython 会话且控制台窗口看得见：失败后停留一会儿，让人来得及读错误。

    用于还没装上控制台进度就失败的两条早退路径（缺 ticket / ticket 损
    坏）——那时 ``sys.stdout`` 就是控制台本身。
    """
    try:
        import hdefereval  # noqa: F401 — 图形界面才有；能导入 = 不是 hython
        return
    except ImportError:
        pass
    if extp.console_is_visible():

        def _write(text):
            sys.stdout.write(text)
            sys.stdout.flush()
            return True

        extp.hold_before_exit(extp.FAILURE_HOLD_S, _write)


def _exit_app(hou, headless=False):
    """在主线程排队执行退出；不在引擎回调里同步调用。

    无头模式没有主线程事件循环可排队（``hdefereval`` 在 hython 里也不可
    导入），直接退出。
    """
    def _do():
        try:
            # 抑制退出时的保存提示；不保存 hip 是收尾的既定语义
            hou.exit(0, suppress_save_prompt=True)
        except SystemExit:
            # 官方语义：hou.exit 抛 SystemExit，由 Houdini 主线程接管退出
            raise
        except Exception as exc:
            print("hou.exit 失败: {}".format(exc))
        # 走到这里说明 hou.exit 既没抛也没真正退出 —— 兜底强制退出，
        # 否则 B 的进程句柄不消失，A 会永远等（无人值守最忌讳的卡死）
        try:
            hou.hscript("quit -f")
        except Exception as exc:
            print("quit -f 兜底失败: {}".format(exc))

    try:
        import hdefereval
    except ImportError:
        hdefereval = None
    if hdefereval is not None and not headless:
        hdefereval.executeDeferred(_do)
    else:
        _do()


def _force_manual_update():
    """更新模式切 Manual（已 Manual 静默；失败记日志、不阻断队列）。

    无人值守队列的唯一目标就是跑任务，Auto / OnMouseUp 模式下 load
    重工程当场重烤、任务回调触碰节点再重烤——启动即切 Manual 斩断。
    setter 是 hou.setUpdateMode（updateModeSetting 是只读 getter，
    见 package/window.py 的坑注）。
    """
    try:
        import hou
        if hou.updateModeSetting() != hou.updateMode.Manual:
            hou.setUpdateMode(hou.updateMode.Manual)
            print("更新模式已切到 Manual（避免载入工程即重烤，恢复需在播放条手动选回）")
    except Exception as exc:
        print("切 Manual 更新模式失败（继续执行）: {}".format(exc))


def main():
    import hou
    from houtools.automation.data_manager import AutomationDataManager
    from houtools.automation.task_types import TaskItem
    from houtools.automation.execution_engine import ExecutionEngine

    ticket_path = (os.environ.get(ext.ENV_TICKET) or "").strip()
    if not ticket_path:
        print("缺少 ticket 环境变量，直接退出")
        _hold_on_failure()
        _exit_app(hou)
        return

    ticket = ext.read_ticket(ticket_path)
    if not ticket:
        print("ticket 不存在或已损坏，直接退出: {}".format(ticket_path))
        _hold_on_failure()
        _exit_app(hou)
        return

    result_path = str(ticket.get("result_path") or "")
    run_id = str(ticket.get("run_id") or "unknown")
    hip_path = str(ticket.get("hip_path") or "")
    config_name = str(ticket.get("config_name") or "")
    # 运行模式由 A 写进 ticket（旧版 A 不写 = 界面模式）
    headless = ext.is_headless(ticket.get("mode"))
    mode_text = "headless" if headless else "gui"
    started = time.time()

    # 启动标记：A 只在启动阶段结束时读一次，不是轮询
    try:
        marked = dict(ticket)
        marked["started_at"] = started
        ext.write_ticket(ticket_path, marked)
    except Exception as exc:
        print("回写启动标记失败: {}".format(exc))

    log_path = ""
    progress = None
    try:
        log_dir = os.path.join(os.path.dirname(os.path.abspath(hip_path)),
                               "HouTools_cfg", "Automation_logs")
        # 命名 = 主程序配置名_日期_哈希.log，由 A 侧算好放进 ticket；
        # 缺字段时按同一规则本地兜底
        log_name = (str(ticket.get("log_name") or "")
                    or ext.log_basename(
                        str(ticket.get("host_config") or ""), run_id))
        log_path = os.path.join(log_dir, log_name)
        if headless:
            # 无头：标准输出直接指向日志文件，控制台是日志的尾随视图
            # （已用时从启动标记算起，与回执的 elapsed_s 同一个起点）
            progress = extp.ConsoleProgress.install(
                log_path,
                run_started=time.monotonic() - (time.time() - started))
            print(extp.CONSOLE_TITLE)
            print("关闭本窗口会中断任务；需要中止请在主程序里停止。")
        else:
            _install_log(log_path)
        # 完整运行信息照旧全写：子实例的输出从不进 A 的控制台（界面模式
        # stdout 已 DEVNULL；无头模式 stdout 就是这份日志）——控制台视图
        # 自然会显示它，日志内容一律不缩减
        print("运行信息: run_id={} app_id={} mode={} hip_path={} config_name={} "
              "host_config={} log_name={}\n"
              "  ticket={}\n  result={}\n  日志完整路径={}".format(
                  run_id, ticket.get("app_id"), mode_text, hip_path,
                  config_name,
                  ticket.get("host_config"), log_name,
                  ticket_path, result_path, log_path))
    except Exception as exc:
        print("日志安装失败（继续执行）: {}".format(exc))
        log_path = ""
        progress = None

    # hou API 在主线程预读，避免引擎线程的信号回调里碰 HOM
    try:
        hou_version = ".".join(str(v) for v in hou.applicationVersion())
    except Exception:
        hou_version = "?"

    def _finish(status, message, success=0, fail=0, cancelled=0, skipped=0):
        """写回执 + 退出。A 只认这张回执判定完成，进程句柄只用于唤醒。"""
        try:
            ext.write_result(result_path, {
                "run_id": run_id,
                "status": status,
                "message": message,
                "success": success,
                "fail": fail,
                "cancelled": cancelled,
                "skipped": skipped,
                "started_at": started,
                "finished_at": time.time(),
                "elapsed_s": round(time.time() - started, 2),
                "hou_version": hou_version,
                "config_name": config_name,
                "hip_path": hip_path,
                "log_path": log_path,
            })
        except Exception as exc:
            # 回执写不出来 = A 会按「崩溃」记失败并继续队列，不会卡住
            print("回执写入失败: {}".format(exc))
        if progress is not None:
            # 先搬完日志尾部、擦掉状态行，再退出；回执已在上面写好，
            # 停留期间 A 只是多等这一会儿（无人值守时有上限）
            progress.close()
            if status != "completed" or fail > 0:
                progress.hold()
        elif headless:
            _hold_on_failure()
        _exit_app(hou, headless=headless)

    try:
        if not hip_path or not os.path.isfile(hip_path):
            raise RuntimeError("目标工程不存在: {}".format(hip_path or "(空)"))
        if (not config_name or os.path.basename(config_name) != config_name
                or config_name in (".", "..")):
            raise RuntimeError("非法配置名: {!r}".format(config_name))

        # 只在打开工程**之前**切一次 Manual（2026-12-09 用户拍板，取消
        # load 后兜底）：目标 hip 以 Auto/OnMouseUp 保存时 load 当场重烤
        # 显示节点，必须在载入前斩断；load 后再切就失去意义了。留单一路径
        # 便于真机验证「load 是否还原更新模式」——若验证发现 load 会还原，
        # 再讨论对策，不预设兜底。
        _force_manual_update()
        try:
            hou.hipFile.load(hip_path, suppress_save_prompt=True)
        except TypeError:
            # 老版本 hipFile.load 没有 suppress_save_prompt 形参
            hou.hipFile.load(hip_path)

        config_path = ext.config_path_for_hip(hip_path, config_name)
        tasks_data = AutomationDataManager.load_file(config_path)
        task_items = []
        for data in tasks_data:
            try:
                task_items.append(TaskItem.from_dict(data))
            except (ValueError, KeyError, TypeError) as exc:
                # 与主面板 _start_execution 同款：坏任务跳过，不拖垮整轮
                print("跳过不可执行任务 type={}: {}".format(
                    data.get("type"), exc))

        print("开始执行 {} 个任务：{} / {}".format(
            len(task_items), hip_path, config_name))

        global _ENGINE
        _ENGINE = ExecutionEngine(task_items, headless=headless)

        if headless:
            # 无头：同步跑完整条队列再回到这里写回执、退出（见模块文档）。
            # Flipbook 由引擎单条跳过，不计成功也不计失败。
            if progress is not None:
                # 每条任务在日志里有始有终（失败原因也落日志），状态行跟着报序号
                progress.bind(_ENGINE, task_items)
            _ENGINE.run_sync()
            print("执行结束：成功 {} / 失败 {} / 跳过 {}".format(
                _ENGINE.success_count, _ENGINE.fail_count,
                _ENGINE.skipped_count))
            _finish("completed", "", _ENGINE.success_count,
                    _ENGINE.fail_count, 0, _ENGINE.skipped_count)
            return

        def _on_all(success, fail, _timestamp, _total):
            # 普通函数直连：回调运行在引擎线程。只写文件 + 排主线程退出，
            # 不在这里碰任何 hou API、不在这里调 hipFile.save()。
            _finish("completed", "", success, fail, 0)

        _ENGINE.all_completed.connect(_on_all)
        _ENGINE.start()
    except Exception as exc:
        print("启动阶段异常: {}".format(exc))
        traceback.print_exc()
        _finish("failed", str(exc))


# 不以 __name__ == "__main__" 为闸门：Houdini 命令行执行 .py 的全局环境
# 不保证按标准脚本设 __name__；只认父进程传入的 ticket env —— 被别的
# 模块 import 时该变量不存在，不会误触发任何执行。
if os.environ.get(ext.ENV_TICKET):
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        traceback.print_exc()
        try:
            import hou
            _exit_app(hou)
        except Exception:
            pass
