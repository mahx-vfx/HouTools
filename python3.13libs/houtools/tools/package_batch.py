"""Package Batch —— 批量工程打包（单个 hython 进程循环全部工程）。

入口：HouTools -> Package Batch（主菜单）。
面板在 :mod:`houtools.package.batch_ui`，编排与子进程协议在
:mod:`houtools.package.batch` / :mod:`houtools.package.batch_worker`。
"""

from houtools.core.log import get_logger
from houtools.ui import window_manager

TOOL_ID = "package_batch"

log = get_logger("tools.package_batch")


def run():
    """菜单入口：打开批量打包面板（window_manager 单例）。"""
    import hou

    from houtools.package.batch_ui import BatchWindow

    parent = None
    try:
        parent = hou.qt.mainWindow()
    except Exception as exc:
        log.debug("主窗口不可用: %s", exc)

    window_manager.open_window(
        TOOL_ID, lambda: BatchWindow(parent=parent))
