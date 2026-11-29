"""Reset Viewport Camera: 重置三维视口相机（修相机列表丢失）
================================================================
H22 已知 bug（用户实测）：某些时候三维视口的相机下拉列表会丢失。
偶然发现用鼠标在视口里点选/框选一下相机后列表立即恢复——据此把
「选择一轮相机」固化成菜单动作：临时选中场景里的全部相机触发视口
重绘，随后在下一轮事件循环把选区恢复原样，全程不留痕（不改参数、
不进 undo 队列，用户只看到一次轻微闪烁）。

流程与用户实测脚本逐机制对应：
1. 收集 /obj 子树全部相机（含子网内；类型基名匹配 ``cam``，兼容
   ``cam::2.0`` 等 namespace 版本形态；锁定 HDA 内部节点不入列——
   它们不可选中、也不是视口相机列表的候选）；
2. 保存原始选区与各网络的 current 节点；
3. ``setSelected(True, clear_all_selected=False)`` 临时叠加选中
   相机（不动既有选区、不跳转网络层级）；
4. ``hou.ui.postRedrawFence()`` 强制视口重绘——相机列表在这一轮
   重绘里重建；
5. ``hou.ui.postEventCallback`` 把恢复函数排到下一轮事件循环：
   取消临时相机的选中、恢复 current 标记，回调引用登记在
   ``hou.session`` 防 GC（恢复完成后自清）；
6. **网络编辑器层级两拍恢复**（2026-11-29 用户反馈"有时没有回到
   当前层级"）：选中相机可能触发编辑器"跟随选择"跳进相机所在
   层级，且导航可能发生在重绘阶段、晚于第一拍恢复——所以运行前
   记录全部网络编辑器（主桌面 + 浮动面板）的 pwd，第一拍还原选区
   后再排第二拍把跳走的编辑器 ``setPwd`` 送回原处。

反馈只走通知模块（dev.status → toast），不打控制台日志；无相机时
黄色提示。``import hou`` 全在函数内（模块无头可导入，冒烟测试依赖）。
菜单点击异常由 dispatcher 统一兜底转 toast，run() 内不再层层包裹。
入口 run() 由 MainMenuCommon.xml / NetworkViewMenu.xml 的 scriptItem
经 ``houtools.dev.dispatcher`` 调用（菜单结构改动需重启 Houdini）。
"""

from houtools.core.log import get_logger
from houtools.dev import status

log = get_logger("tools.reset_viewport_camera")


def scene_cameras():
    """/obj 子树的全部相机节点（含子网内；锁定 HDA 内容不入列）。

    相机判定按**类型名基段**：``cam`` 与 ``cam::2.0`` 等 namespace
    版本形态都算；比的是类型名不是节点名，``camera_rig`` 这类派生
    类型不命中。/obj 取不到时返回空列表（防御性，正常会话不会发生）。
    """
    import hou

    obj = hou.node("/obj")
    if obj is None:
        return []
    obj_category = hou.nodeTypeCategories()["Object"]
    return [
        node for node in obj.allSubChildren(recurse_in_locked_nodes=False)
        if node.type().category() == obj_category
        and node.type().name().split("::")[0] == "cam"
    ]


def network_editors():
    """当前 desktop 的全部网络编辑器 pane tab（含浮动面板里的）。

    浮动面板用 ``getattr`` 探测（老版本桌面对象缺该方法时静默跳过）；
    单个 tab 求类型失败（面板正在被关闭等 UI 竞态）跳过不掀翻遍历。
    """
    import hou

    editors = []
    try:
        desktop = hou.ui.curDesktop()
    except Exception:
        return editors
    tabs = list(desktop.paneTabs())
    floating = getattr(desktop, "floatingPanels", None)
    if callable(floating):
        try:
            for panel in floating():
                tabs.extend(panel.paneTabs())
        except Exception:
            pass
    for tab in tabs:
        try:
            if tab.type() == hou.paneTabType.NetworkEditor:
                editors.append(tab)
        except Exception:
            pass
    return editors


def run(**kwargs):
    """菜单入口：临时全选相机重置视口，两拍恢复选区与编辑器层级。"""
    import hou

    cameras = scene_cameras()
    if not cameras:
        status("HouTools: 场景中没有相机（/obj 子树），无需重置视口相机",
               severity="warning")
        return

    # 0) 记录各网络编辑器的当前层级——必须在改选区之前取，恢复以它为准
    editor_pwds = []
    for editor in network_editors():
        try:
            editor_pwds.append((editor, editor.pwd()))
        except Exception:
            pass  # 面板正在关闭等竞态：记录不到就不为它还原

    # 1) 保存原始选区与 current 节点（current 与 selected 是两个独立
    #    标记，脚本选一轮相机可能顺手改掉 current，恢复时一并还原）
    original_selection = tuple(hou.selectedNodes())
    original_selection_set = set(original_selection)
    original_currents = tuple(
        node for node in original_selection if node.isCurrent())

    # 只恢复「原本没被选中」的相机——原本就选中的保持选中不动
    temporary_cameras = tuple(
        cam for cam in cameras if cam not in original_selection_set)

    # 2) 临时全选相机：不清既有选区、不把网络编辑器跳到相机所在层级
    for cam in cameras:
        cam.setSelected(True,
                        clear_all_selected=False,
                        show_asset_if_selected=False)

    # 3) 强制视口重绘：相机列表在下一次渲染时重建（bug 修复的关键一步）
    hou.ui.postRedrawFence()

    def restore_editors():
        # 第二拍：把被"跟随选择"带走的网络编辑器送回原层级。按路径
        # 比较而非包装对象等值（同 copy_output_path._selected_nodes
        # 手法）；层级没变的不写 setPwd（避免无谓的重绘）。编辑器/
        # 节点中途被删等 UI 竞态静默跳过——恢复失败不值得打扰用户
        for editor, pwd_node in editor_pwds:
            if pwd_node is None:
                continue
            try:
                current = editor.pwd()
                if current is None or current.path() != pwd_node.path():
                    editor.setPwd(pwd_node)
            except Exception:
                pass
        hou.session._camera_pwd_restore_callback = None

    def restore_selection():
        # Node 没有 isValid()（参考脚本写法实测 AttributeError）：失效
        # 判定只能对操作本身 try/except——选区保存与恢复之间隔着一轮
        # 事件循环，期间节点可能被删，吞掉 ObjectWasDeleted 跳过即可
        for cam in temporary_cameras:
            try:
                cam.setSelected(False)
            except hou.ObjectWasDeleted:
                pass
        for node in original_currents:
            try:
                node.setCurrent(True)
            except hou.ObjectWasDeleted:
                pass
        hou.session._camera_restore_callback = None
        # 第二拍再排一轮事件循环：编辑器跳层可能发生在重绘阶段
        # （晚于本回调），立即 setPwd 会被随后的导航改回去
        hou.ui.postEventCallback(restore_editors)

    # 保留回调引用防 GC（各恢复函数内部自清）；事件循环空转时执行恢复
    hou.session._camera_restore_callback = restore_selection
    hou.session._camera_pwd_restore_callback = restore_editors
    hou.ui.postEventCallback(restore_selection)

    status("HouTools: 已临时选中 {} 个相机重置视口，选区即将自动恢复"
           .format(len(cameras)), severity="success")
