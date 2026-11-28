"""MPlay 工具集的控制台与错误反馈。

``console`` 立即刷新输出范围诊断，``output_path`` 在成功最后输出纯路径；
``report`` 在无 ``hou.qt`` 时依次退 ``hou.ui.displayMessage`` 与 hscript
``message``，避免不可用链路刷 traceback。普通中间状态保持静默。

* ``report(msg, error=True)`` → 一条 ``logger.error`` + 尽力弹可见框，
  不重复 print；info 调用静默。
* ``output_path(path)`` → 成功时输出纯路径行，无前缀无装饰。

**异常落盘**（2026-11 接手引入）：MPlay 从桌面启动时 stderr 不可见，
``logger.exception`` 的完整栈用户根本看不到——真实 MPlay 的
``Internal C++ object (QLabel) already deleted`` 排障依赖
``log_exception`` 把 traceback + Qt 顶层窗清单写入配置目录的
``mplay_exceptions.log``。``install_excepthook`` 链式兜住事件循环里
的槽异常（PySide6 对槽异常会调 ``sys.excepthook``，实测 6.5/6.8 均
如此），重复安装幂等。

任何一级失败都不能掀翻工具本身。
"""

import os
import sys
import traceback
from datetime import datetime

from houtools.core.log import get_logger

logger = get_logger("mplaytools.feedback")

EXCEPTION_LOG_NAME = "mplay_exceptions.log"
# 单文件体积护栏：超过就轮换成 .old 重新起头，避免异常风暴无限增长
_EXCEPTION_LOG_LIMIT = 512 * 1024


def _has_hou_qt():
    """主程序才有 hou.qt；MPlay 没有。"""
    try:
        import hou
        return getattr(hou, "qt", None) is not None
    except Exception:
        return False


def console(message):
    """同步转码前立即输出诊断，避免 stdout 缓冲让日志延后出现。"""
    print(message, flush=True)


def output_path(path):
    """成功出口：纯路径行，无前缀无装饰。"""
    console(path)


def _exception_log_path():
    """配置目录下的诊断日志路径；constants 不可用时返回 None。"""
    try:
        from houtools.core.constants import SETTINGS_DIR
        return os.path.join(SETTINGS_DIR, EXCEPTION_LOG_NAME)
    except Exception:
        return None


def _safe(fn, default="<n/a>"):
    """清单采集用：C++ 对象已删除的包装调方法会抛 RuntimeError。"""
    try:
        return fn()
    except Exception:
        return default


def _qt_inventory_lines():
    """崩溃时刻的 Qt 顶层窗清单。

    ``shiboken6.isValid`` 直接回答「topLevelWidgets 里有没有失效包装」；
    类名/可见性等按控件独立兜底，单个失效包装不拖垮整份清单。
    """
    try:
        from PySide6 import QtWidgets
        app = QtWidgets.QApplication.instance()
    except Exception as exc:
        return ["  Qt 不可用：%s" % exc]
    if app is None:
        return ["  Qt：无 QApplication"]
    try:
        import shiboken6
        is_valid = shiboken6.isValid
    except Exception:
        is_valid = None
    widgets = _safe(app.topLevelWidgets, [])
    lines = ["  topLevel=%d allWidgets=%d"
             % (len(widgets),
                _safe(lambda: len(app.allWidgets()), -1))]
    for widget in widgets:
        class_name = _safe(lambda: widget.metaObject().className())
        name = _safe(lambda: str(widget.objectName() or "-"))
        title = _safe(lambda: str(widget.windowTitle() or ""))
        visible = _safe(lambda: bool(widget.isVisible()))
        alive = (_safe(lambda: bool(is_valid(widget)), "?")
                 if is_valid is not None else "?")
        lines.append("  %-30s name=%-22s vis=%-5s alive=%-5s title=%r"
                     % (class_name, name, visible, alive, title))
    return lines


def _runtime_versions():
    python_version = "python=%s" % ".".join(str(part) for part
                                            in sys.version_info[:3])
    try:
        from PySide6 import __version__ as pyside_version
        return "%s pyside=%s" % (python_version, pyside_version)
    except Exception:
        return python_version


def _append_log(title, body_lines):
    """往诊断日志追加一节（轮转护栏共用）；返回路径或 None。"""
    path = _exception_log_path()
    if path is None:
        return None
    sections = ["===== %s  %s ====="
                % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), title)]
    sections.extend(body_lines)
    text = "\n".join(sections) + "\n\n"
    try:
        try:
            if os.path.getsize(path) > _EXCEPTION_LOG_LIMIT:
                os.replace(path, path + ".old")
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)
        return path
    except OSError as exc:
        logger.debug("异常日志写入失败：%s", exc)
        return None


def log_exception(title, exc_info=None):
    """把异常栈 + 运行时版本 + Qt 清单追加写入诊断日志。

    返回日志路径；写入失败（配置目录不可写等）返回 None，绝不掀翻
    调用方。``exc_info`` 缺省取当前活动异常。
    """
    info = exc_info if exc_info is not None else sys.exc_info()
    if info is not None and info[0] is not None:
        stack = traceback.format_exception(*info)
    else:
        stack = ["<无活动异常>\n"]
    body = [_runtime_versions()]
    body.extend(stack)
    body.append("Qt 顶层窗清单：")
    body.extend(_qt_inventory_lines())
    return _append_log(title, body)


def log_diagnostic(title, lines):
    """非异常状态的诊断快照（如控件树完整性检查）追加写入同一日志。"""
    body = [_runtime_versions()]
    body.extend(lines)
    return _append_log(title, body)


def install_excepthook():
    """未处理异常（事件循环里的槽/定时器回调）也落盘。

    PySide6 对槽异常调 ``sys.excepthook``（6.5/6.8 实测），链式包住
    原钩子；幂等判定沿 ``_houtools_prev`` 链查找自身标记，feedback
    被热重载出新函数对象也不会叠层。
    """
    hook = sys.excepthook
    while hook is not None:
        if getattr(hook, "_houtools_mplay_hook", False):
            return
        hook = getattr(hook, "_houtools_prev", None)

    def _mplay_hook(kind, value, tb):
        try:
            log_exception("未处理异常（事件循环）", (kind, value, tb))
        except Exception:
            pass
        prev = getattr(_mplay_hook, "_houtools_prev", None)
        if prev is not None:
            prev(kind, value, tb)

    _mplay_hook._houtools_mplay_hook = True
    _mplay_hook._houtools_prev = sys.excepthook
    sys.excepthook = _mplay_hook


def report(message, error=False):
    """错误反馈；info 调用静默。返回是否走了可见 UI 通道。"""
    if not error:
        return False
    logger.error(message)

    if _has_hou_qt():
        try:
            import importlib
            importlib.import_module("houtools.dev").status(
                message, error=True, severity="error")
            return True
        except Exception as exc:
            logger.debug("toast 反馈不可用：%s", exc)

    try:
        import hou
        ui = getattr(hou, "ui", None)
        if ui is not None and hasattr(ui, "displayMessage"):
            ui.displayMessage(message)
            return True
    except Exception as exc:
        logger.debug("hou.ui 反馈不可用：%s", exc)

    # MPlay 的 hscript 命令表里有 message；这是唯一可靠的可见报错通道
    try:
        import hou
        # message 取「本行余下全部文本」；$ 会被 hscript 当变量展开
        safe = (message.replace("\\", " ").replace('"', "'")
                .replace("\n", " ").replace("$", ""))
        hou.hscript("message " + safe)
        return True
    except Exception as exc:
        logger.debug("hscript message 反馈不可用：%s", exc)
    return False
