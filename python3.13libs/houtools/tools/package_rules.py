"""Package Rules —— 资产打包规则编辑器（筛选规则 + 行为规则 + 模拟验证）。

入口：HouTools -> Package Rules（主菜单）。
窗口在 :mod:`houtools.package.rules_ui`，规则引擎在
:mod:`houtools.package.rules` / :mod:`houtools.package.behavior`，
方案存储在 :mod:`houtools.package.profile`，模拟验证在
:mod:`houtools.package.simulate`。
"""

from houtools.core.log import get_logger
from houtools.ui import window_manager

TOOL_ID = "package_rules"

log = get_logger("tools.package_rules")


def run():
    """菜单入口：打开资产规则编辑器（window_manager 单例）。"""
    import hou

    from houtools.package.rules_ui import RulesEditorWindow

    parent = None
    try:
        parent = hou.qt.mainWindow()
    except Exception as exc:
        log.debug("主窗口不可用: %s", exc)

    window_manager.open_window(
        TOOL_ID, lambda: RulesEditorWindow(parent=parent))
