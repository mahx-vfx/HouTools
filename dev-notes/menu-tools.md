# 菜单集成与菜单工具（主菜单 / 网络菜单 / OPmenu）

适用：仓库根 `MainMenuCommon.xml`、`NetworkViewMenu.xml`、`OPmenu.xml`，以及由菜单/热键直接调用的工具入口：
`reset_viewport_camera`、`paste_as_object_merge`、`paste_bbox`、`copy_output_path`、`filecache_abs_path`、`open_cache_folder`、`capture_viewport_embed` / `delete_viewport_capture`。

## 菜单文件与注入机制

- `MainMenuCommon.xml`：Houdini 顶部菜单；HouTools 顶层子菜单 id `houtools_tools_menu`，插在 `help_menu` 前。
- `NetworkViewMenu.xml`：网络编辑器面板菜单栏；顶层 id `houtools_network_view_menu`，注入机制同主菜单。
- `OPmenu.xml`：节点右键菜单；沿 `HOUDINI_PATH` 与官方同名文件合并（包清单已把仓库根挂进 `HOUDINI_PATH`）。
- `MainMenuMPlay.xml`：MPlay 独立进程菜单，独立链路见 [mplaytools.md](mplaytools.md)。
- 菜单项 `scriptCode` 只写两行分发器：

```xml
<scriptItem id="houtools.<tool_id>">
  <label>English Label</label>
  <scriptCode><![CDATA[
import houtools.dev.dispatcher as _houtools_dispatcher
_houtools_dispatcher.run("<tool_id>")
  ]]></scriptCode>
</scriptItem>
```

- 菜单结构改动（增删条目/顶层子菜单）必须重启 Houdini；`menurefresh` 实测刷不出 OPmenu。条目背后的工具代码仍走 Reload 热加载。
- **菜单栏标签一律英文/ASCII**：H22 实测中文 `<label>` 条目行会出现但文字不渲染；工具窗口内部 UI 可用中文。
- OPmenu 自有条目约定：条目块以 `<separatorItem/>` 起头与系统项隔开（悬空分割线由菜单系统自动收起），标签尾部加 `[HT]` 后缀。
- **OPmenu context `<expression>` 只用最保守的 Python 子集**：属性调用、比较、`and/or`；禁止 walrus、推导式、内建函数调用。H22 求值器语法面无官方承诺，smoke test 的 eval 对照才有意义。
- 需要「菜单可见条件」与「工具内判定」一致时（如 Paste BBox、Paste Center），XML 表达式与工具函数双处同步，并由 smoke test 用假节点直测两边一致。

## 新增工具接入

1. 新建 `houtools/tools/<tool_id>.py`，暴露 `run()`；
2. 在 `MainMenuCommon.xml` / `NetworkViewMenu.xml` 各加 `scriptItem`（全局工具只进主菜单；网络编辑器工具两份都加）；
3. 重启 Houdini 一次让菜单出现，此后代码迭代走 Reload；
4. 同步 README（简短功能概览）、`docs/index.html`（完整说明）与 `tests/test_about_sync.py` 的 `MENU_ITEM_TO_SECTION`；只有项目结构/核心入口/笔记入口/测试入口变化时才更新 AGENTS.md 索引。跑 `python tests/test_about_sync.py`。

## Reset Viewport Camera

修 H22 偶发 bug「三维视口相机下拉列表丢失」。手动点选/框选相机即可恢复，工具把这一动作脚本化：

1. 收集 `/obj` 子树相机：类型名基段为 `cam`（兼容 `cam::2.0` 等 namespace 形态），`allSubChildren(recurse_in_locked_nodes=False)` 排除锁定 HDA 内部不可选节点；
2. 记录原始选区、各网络的 current 节点、全部网络编辑器（`desktop.paneTabs()` + `floatingPanels()`）的 `pwd`；
3. `setSelected(True, clear_all_selected=False, show_asset_if_selected=False)` 临时叠加选中相机，不动既有选区、不跳层级；
4. `hou.ui.postRedrawFence()` 强制重绘——相机列表在重绘中重建；
5. `hou.ui.postEventCallback` **两拍恢复**：第一拍取消临时相机选中 + 恢复 original currents；第二拍把被「跟随选择」跳走层级的网络编辑器 `setPwd` 送回原处（跳层可能发生在重绘阶段、晚于第一拍）。回调引用登记 `hou.session` 防 GC，完成自清。
6. 恢复时按路径比较 pwd，没变不写；节点可能已删除——`Node` 没有 `isValid()`，只能对 `setSelected`/`setCurrent` 操作 `try/except hou.ObjectWasDeleted`。选区保存与恢复隔一轮事件循环，失效判定不能依赖包装对象存活。

反馈只走 toast；无相机黄色提示；节点选区变更不产生 undo 记录。

## Paste as Object Merge（Ctrl+Shift+V）

按「目标上下文 × 源节点类别」创建引用节点，源名 `XXX` 进节点名、颜色随源：

| 目标 | 源 | 节点 |
|---|---|---|
| SOP | SOP | `object_merge` `Merge_XXX`（同网络相对路径） |
| SOP | OBJ | `object_merge` `Merge_XXX`（引用整个物体） |
| SOP | LOP | `lopimport` `LOP_XXX` |
| OBJ | SOP | `geo(XXX)` 内含 `object_merge(Merge_XXX)` |
| LOP | SOP | `sopimport` `SOP_XXX` |
| LOP | OBJ 相机 | `sceneimport::2.0` `CAM_XXX`（`objects`=相机路径，`filter`=`!!OBJ/CAMERA!!`） |
| LOP | OBJ 非相机 | `sopimport` `SOP_XXX` |
| LOP | LOP | `fetch` `LOP_XXX` |
| ROP | LOP | `usdrender` `XXX` |
| ROP | SOP | `fetch` `SOP_XXX`（源为 File Cache 时路径追加 `/render`） |
| DOP | SOP | `staticobject` `Object_XXX` |
| COP（新 COP） | SOP | `sopimport` `SOP_XXX`，`usesoppath=1` |

未列组合跳过；每个引用节点横向偏移 `n*2`；首个新节点带 `clear_all_selected`；整次操作一个 `hou.undos.group`（单 undo 槽）。

**源解析只信 OS 剪贴板文本**：内部节点剪贴板无法反查原件路径。文本失效按原因区分文案（原件已不存在 / 剪贴板被其他复制覆盖 / 从未复制），**不粘贴副本兜底**——副本污染目标网络且引用冻结快照。

**OBJ 相机 → LOP 走 Scene Import (Cameras)**（H22.0.466 无头 cook 实测）：`sopimport` 指向 `/obj/cam1` 只会把相机视锥曲线导成 `Xform` + `BasisCurves`，舞台里没有 Camera prim；`sceneimport::2.0` 设 `objects=/obj/cam1`、`filter='!!OBJ/CAMERA!!'` 则产出 `/cam1:Camera`。`sceneimportcameras` 是 shelf 工具创建的**节点名**（`sceneimportcameras1`），H22 的 LOP 类别里没有这个节点类型；shelf `lop_sceneimportcams`（「Scene Import (Cameras)」）用的就是 `sceneimport::2.0` + `objects='*'` + `!!OBJ/CAMERA!!`，本工具把 `objects` 收窄成被复制的相机路径，`filter` 菜单值只有 `!!OBJ!!` / `!!OBJ/LIGHT!!` / `!!OBJ/CAMERA!!` / `!!OBJ/GEOMETRY!!` 四种。相机判定与 `reset_viewport_camera.scene_cameras()` 同口径（OBJ 类别 + 类型名基段 `cam`，兼容 `cam::2.0`）；非 LOP 上下文、SOP 源与 OBJ 几何源一律沿用查表规则。H21 侧未实测，类型名用 `nodeTypes()` 能力探测回退。

## Paste Bounding Box（节点右键子菜单）

把剪贴板源节点 A 的包围盒尺寸/中心写到目标 B：`sizex/y/z ← bbox(A)`、`tx/y/z ← centroid(A)`。两种模式：绝对值（`hou.hscriptExpression` 求值后 `set`）/ 表达式（`bbox()`/`centroid()`，同网络 `relativePathTo`、跨层级绝对路径、显式 Hscript）。

- **写入前必须 `deleteAllKeyframes()`**：`parm.set()` 不覆盖已有表达式/关键帧，表达式会继续生效；`setExpression` 以单表达式键帧整体替换；对干净参数 `deleteAllKeyframes` 是无害 no-op。
- cook 出错源上 `hscriptExpression` 不抛异常、静默返 0，先 `src.errors()` 预检；`/obj` 与目标两侧都要拦（Paste Center 同款）。
- 锁定参数：分量级 `isLocked()` 预检 + 逐分量 `try/except PermissionError` 兜底（节点级/定义级锁只在 set 时才抛）。不逐分量兜住会留下「size 写了一半、t 没写」的半应用状态。
- 目标判定 = 同时存在三分量 `size` 与 `t`（HOM 分量名统一 `x|y|z` 后缀）。OPmenu context 与 `is_bbox_target` 双处同步，必须 `all()` 两个元组各三分量；grid 的 `size` 是二向量，`any()` 会凭 `t` 误命中。

## Paste Center

在目标节点正下方创建 `xform` 并启用（接管显示/渲染输出）：`p` = 目标中心，`t` = 源中心 − 目标中心（目标内容平移到源中心、枢轴落在原中心）。

- 仅 SOP 节点显示（`node.type().category().name() == "Sop"`，与 `paste_center.is_sop_target` 双处同步）；LOP/COP 的映射在工具侧保留，防非 SOP 程序化调用。
- 源解析复用 Paste as Object Merge 的剪贴板读取；新建节点参数干净，无需 `deleteAllKeyframes` / PermissionError 兜底（与 Paste BBox 的关键差异）。
- 表达式模式 `p = centroid(目标)`、`t = centroid(源) − centroid(目标)`；`src.errors()` / `target.errors()` 双预检。
- 摆位 gap 与拖放导入一致（0.5），单 undo 槽。

## Copy Output Path（Ctrl+Shift+C）

复制选中节点输出文件**所在文件夹**（dirname，不含文件名）到系统剪贴板。

- **命中规则与 Open Cache Folder 完全同步**：直接复用 `open_cache_folder._OUTPUT_PARMS`——节点携带 `sopoutput` / `vm_picture` / `picture` / `outputimage` 之一即命中，类型名不参与判定。右键能出 Open Cache Folder 就能复制；karma、rop geometry/fbx、带相应参数的第三方节点随之纳入；旧 filecache 的 `file` 参数两边都不认。
- 取值复用 `open_cache_folder.expanded_output_path`（候选序 + expandString 兜底 + 相对路径按 `$HIP` 拼接 + normpath），**不在工具侧重写展开逻辑**。
- **不做 `resolve_folder` 的上溯兜底**：目录未落盘 = 红色 error、不复制（复制一个还没写出来的目录没有意义）；取值失败（参数为空等）= 黄色 warning。两类失败都带节点路径。
- 选区 = 全局 `hou.selectedNodes()` 按「父级路径 == pwd 路径」过滤（H22 节点包装类没有 `selectedNodes()`，直接调即 AttributeError）；多选去重逐行合并复制，未命中节点忽略。
- 编辑器定位复用 `paste_as_object_merge._target_editor`（懒 import，防热加载旧引用）；失败反馈只走 toast，不打控制台日志（日志器 DEBUG 级，`log.debug` 也会进控制台）。

## File Cache Paths to Absolute

把**当前层级**类型名含 `filecache` 段（`filecache` / `filecache::2.0` / `labs::filecache` 等）的节点三路径参数逐个转绝对：

- `basedir`（Base Folder）/ `basename`（Base Name）/ `file`（Geometry File）**相互独立**（H22.0.429 hython 实测：`file` 不由 basedir/basename 通道驱动，手工 set 后 keyframes 仍空）；`filemethod` 只切换界面显示模式，三个都转才两种模式全覆盖；内部缓存 ROP 的 `sopoutput` 是表达式驱动，不在此列。
- **`$F` 家族先摘出再展开**：`$F` / `$F1-9` / `$FF` / `$FF1-9`（含 `${F4}` 花括号形态）换成无 `$` 占位符，`expandString` 后还原——直接展开会按当前帧把帧号冻成常数。负向环视防 `$FPS` / `$FILE` 误保护。
- **`$OS` 必须先按 `node.name()` 替换**：全局 `expandString` 对节点局部 `$OS` 展开出无关值（实测 `"Director"`），直接展开会写坏路径；负向边界防 `$OSNAME` 误换。`$HIPNAME` 等全局变量正常全局展开。
- `basedir` / `file` 展开后非绝对按 `$HIP` 拼接（与 Houdini 相对路径语义一致），normpath 后强制正斜杠、**尾斜杠按原文保留**（目录段与 basename/version 拼接时充当分隔符）。`basename` 是名称段，只展开成字面名，不拼 `$HIP`。
- **绝对判定兼容 POSIX 形态**：Python 3.13 起 `os.path.isabs` 在 Windows 对 `/foo` 单斜杠开头返回 False，而 Houdini 把 `/proj/...` 视为绝对——用 `_is_abs`。
- 变化判定对比**替换 `$OS` 前的原值**；跳过类：空路径 / 表达式驱动（keyframes 非空）/ 反引号内联表达式（expandString 当场求值 = 冻结结果）/ `op:` 协议路径 / 锁定参数（PermissionError 逐参数捕）/ 参数不存在（旧 filecache 无 basedir/basename，静默不计）。表达式驱动与反引号是「写静态值破坏表达式」的破坏性改写，必须拒绝。
- 落写前 `_plan` 预演（与落写共用同一计算路径），有改动才弹 `dialogs.question` 确认（父窗口 = Houdini 主窗口 `_main_window`，品牌主题，确认按钮 primary；文案写明节点/参数量、`$F` 保留、变量写死、Ctrl+Z、跳过数）。取消零写入。
- 整批单 undo 槽；单参数失败循环内消化，异常不穿出 undo 组（穿出会整组回滚）。
- 反馈只走 toast（汇总按参数计数、首条跳过原因含节点路径与参数名），不打控制台日志。

## 测试入口

- `tests/smoke_test.py`：菜单 XML 结构 / 分发器 / context 表达式与工具判定对照 / Paste BBox 与 Paste Center 映射 / Copy Output Path 命中与选区过滤 / File Cache 三参数转换与 `$F` 保护 / Reset Viewport Camera 恢复回调（打桩）。
- `tests/test_about_sync.py`：四份菜单（含 `MainMenuMPlay.xml`）scriptItem ↔ 手册章节覆盖。
