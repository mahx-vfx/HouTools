"""HouTools Home：顶部菜单入口，把主页嵌进当前三维视窗所在 pane。

MainMenuCommon.xml 的 scriptItem 经 dev.dispatcher 分发到本模块
run()；接口注册 / 单例激活 / 视窗 pane 定位 / 浮动兜底全在
houtools.home.window.open_pane_tab()（该模块拥有 INTERFACE_NAME /
ensure_installed / _PANEL_REFS），这里懒 import 薄转发——reloader
按插入序重载（先被 import 的是依赖），薄入口防依赖序颠倒，同
delete_viewport_capture 手法。
"""


def run(**kwargs):
    """主菜单入口；kwargs 为菜单脚本上下文（本工具不使用）。"""
    from houtools.home import window as home_window
    home_window.open_pane_tab()
