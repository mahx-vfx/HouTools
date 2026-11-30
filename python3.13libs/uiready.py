# HouTools UI 启动钩子
# ======================
# Houdini 官方机制（docs: Python script locations）：Houdini 会执行 Houdini
# 路径上**所有** pythonX.Ylibs/uiready.py（UI 就绪后，仅交互会话）——各包
# 同名钩子互不遮蔽，HFS 自带那份（窗口预热 + prefs 刷新）会自己运行，
# 本文件无需也无法代劳，也不要在这里补执行其他 uiready.py。
#
# 这里只做 HouTools 自己的两件事。装默认键位必须等菜单 XML 注册完热键
# 符号，所以放 uiready 而不是 ready.py / 123.py。


def _log_failure(what, exc):
    """启动期失败走 logger（进日志、可检索），logger 本身坏了退回 print。"""
    try:
        from houtools.core.log import get_logger
        get_logger("uiready").warning("uiready %s: %s", what, exc)
    except Exception:
        print(f"[HouTools] uiready {what}: {exc}")


try:
    import houtools.core.hotkeys
    houtools.core.hotkeys.install_defaults()
except Exception as e:
    _log_failure("安装默认键位失败", e)

# 外观主题：启动即按磁盘配置（appearance.json）提交 theme.TOKENS 并重绑
# 固化常量——必须先于任何工具窗口构建（窗口构造期读 token），否则首开
# 的窗口会用源码默认色。幂等；失败回落品牌默认色，只记录不阻塞启动。
try:
    from houtools.ui import appearance as _ht_appearance
    _ht_appearance.ensure_applied()
except Exception as e:
    _log_failure("应用外观主题失败", e)

# Recipe Library 的用户库（settings/recipelib.json 的 lib_dirs）在 UI 启动
# 时即挂入装库链条：面板打开前 Tab 菜单里就能出现这些 recipe 的 session
# tool。链条由事件循环驱动、主线程零阻塞——装一个库就把控制权还给主循环，
# 等 Houdini 帮助系统的资产索引线程跑完再装下一个（GUI 主线程任何阻塞等
# 待都会让 H21 启动假死，机制见 houtools/core/hdaindex.py）。未配置库文件
# 夹时静默跳过；失败只记录不阻塞启动。
try:
    from houtools.recipelib import metadata as _rl_meta
    from houtools.recipelib import store as _rl_store
    if _rl_meta.get_lib_dirs():
        _rl_store.install_libraries_when_idle(_rl_meta.get_lib_dirs)
except Exception as e:
    _log_failure("安装 recipe 库失败", e)

# Automation 任务节点路径跟随改名（path_tracker）：会话启动挂 hipFile
# 订阅并对当前工程注册监听，此后节点改名时配置 JSON 里的任务路径实时
# 跟随（像原生参数引用一样）。bootstrap 内部挂 isUIAvailable 闸门——
# uiready 本身仅交互会话执行（Houdini 机制），闸门是第二道防线，农场
# 的 hython/hbatch 会话零足迹；hip 文件零写入。失败只记录不阻塞启动。
try:
    from houtools.automation import path_tracker as _pt
    _pt.bootstrap()
except Exception as e:
    _log_failure("安装 Automation 路径跟随失败", e)

# Home 主页的 Python Panel 界面：入口是面板栏 `+` → Python Panel 列表里
# 的 `HouTools Home`（嵌进布局的标签页，不是菜单弹窗），所以界面必须在
# 会话启动时就注册好——等菜单点击才装的话 `+` 列表里看不到。注册幂等；
# 装失败只记录（主页不可用不影响其他工具）。
try:
    from houtools.home import window as _home_window
    _home_window.ensure_installed()
except Exception as e:
    _log_failure("注册 Home 面板界面失败", e)
