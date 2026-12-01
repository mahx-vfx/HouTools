# Home 控制台（侧边栏导航 + 工具页面路由）

> 2026-11 控制台化改造（参考 Studio Console 布局，用户拍板四项决策：左侧边栏导航 /
> Automation 也嵌入且全局单实例 / 旧独立窗口双入口并存 / 主页一并重设计）。
> 改本模块前必读；入口与用法见 README「Home」节。

## 结构总览

```
HomeWindow(QWidget)                     # 根：htWindow + apply_window_surface + paintEvent 对角渐变
├─ BrandHeader("Home", version)
├─ QSplitter（horizontal, handleWidth 4）# 侧栏与内容区之间的可拖动分界线
│   └─ _SidebarNav                      # 左侧栏（sizeHint 176 / 收起 44px 图标列）
│   ├─ 工作空间: 总览(HOME_KEY)
│   ├─ 按 CATEGORIES 分组的 6 个可嵌入工具（about 不进侧栏）
│   ├─ 最近使用（JsonStore home.json / recent，上限 4）
│   └─ 底部：分割线 + StatusDot + 环境状态两行
└─ QStackedWidget
    ├─ _HomePage（index 0）              # 原 Home 内容整体搬入：标题搜索 + hero 状态条（只放 $HIP 可点击段）+
    │                                   # 分类 chips + 卡片网格 + 节点快捷操作
    └─ 工具页面（navigate 时懒创建缓存）
```

- 原页脚（环境信息 + 手册按钮）上移为 hero 状态条 + 侧栏底部状态行。
- **hero 的 $HIP 段可点击复制**（2026-11 用户拍板）：`_CopyPathLabel`（htHomeHip）
  三段拆分 env/hip/py；有有效路径 = 链接态（INFO 电光蓝 + hover 提亮 + 手型光标
  + Enter/Space 键触发），点击 `QGuiApplication.clipboard().setText(path)` +
  `notify.success`；未保存（hip 空 / `untitled.hip` 归一为空）= TEXT_4 置灰、
  箭头光标、NoFocus，点击 `notify.warning`、剪贴板不动。
- **单行 + 中段省略**（2026-11 用户反馈折行难看）：`_CopyPathLabel` 不开
  wordWrap；超长路径 paintEvent `elidedText(ElideMiddle)`，完整路径在
  tooltip；颜色 token 直绘（自绘 paintEvent 里 QSS 颜色不可靠，htHomeHip
  QSS 规则已删）。
- **body 最小宽四连坑（窄面板内容区被滚动区裁掉右缘的完整根因链，逐个
  实测）**：① wordWrap 标签的 minimumSizeHint 仍是全文单行宽（换行不改
  最小宽，note/sub 的 wordWrap 救不了）；② sizePolicy 用 **Expanding 没
  收缩**——Expanding 不带 ShrinkFlag，qSmartMinSize 直接取 sizeHint，布局
  禁收缩，必须 Preferred；③ 显式 minimumWidth 必须 **> 0** 才被登记
  （qSmartMinSize 对 0 视为未设置、回落 sizeHint）；④ minimumSizeHint 的
  Python 虚函数 override 在布局收缩计算里不可靠，用显式 setMinimumWidth。
  结论：可收缩标签 = `_ElidedLabel`（paintEvent 右侧省略 + token 直绘 +
  setMinimumWidth(24)），`_CopyPathLabel` 中段省略 + setMinimumWidth(100)。
  修完 620px 仍溢出的最后一环是快捷操作瓦片行（三列 ~666px），同款处理。
- **窄面板响应**（`_sync_narrow`，viewport < 500px 触发）：隐藏工具计数、
  快捷操作瓦片 3 列→2 列
  （`_fill_shortcuts`，tile 引用保留在 `self._shortcut_tiles`，takeAt 后
  立即重挂、无事件循环间隙）。520px 极限下 chips 行仍可能裁最后一枚
  （chips min ~366px 是 body 下限），可接受。
- **hero 只放 $HIP 路径**（2026-11 用户拍板）：Houdini/Python 版本不再
  在 hero 重复展示——侧栏底部状态行已有；hero = StatusDot + `_CopyPathLabel`
  + 「打开使用手册」ghost 按钮，`set_hip(hip)` 单参数。
- **$HIP 跟随场景刷新**（2026-11 用户反馈开新工程不刷新）：构造记录
  `_env_hip` 基线，`showEvent` + `navigate(home)` + 可见期 2s 轮询
  （`_poll_env` 不可见即 return）三处触发 `_refresh_env`，hip 变了才重写
  hero。**不用全局 hipFile 事件回调**——Reload 后回调会引用已删 Qt 对象
  （package 的 `_scene_poll` 同款决策）。
- `_PANEL_REFS`（weakref + NameError 守卫）登记 `create_panel_widget` 产物，
  供测试/调试枚举；**面板部件禁入 window_manager**（AGENTS 约定不变）。
- paintEvent 直绘渐变的实测结论不变：QSS qlineargradient 在实机 Python Panel
  根 QWidget 上不渲染。

## 侧栏收拢/展开（两段式连续翻态：停滞 → 推越滞后带 → 翻态，一次按住可往复）

- 2026-11 用户拍板：**删除原 BrandHeader 右侧手动收起钮「‹」**，改为侧栏与
  内容区之间的 `QSplitter` 分界线（handleWidth 4；QSS 手柄 LINE_SOFT、
  hover ACCENT_LINE）；**收起后保留 44px 简略版图标列**。
- **最终机制（连续翻态状态机，2026-11-30 三次拍板「同一次按住中反复
  收拢↔展开」；停滞参照 Recipe 侧栏原生 min 钳制）**：
  - 展开态：`_SidebarNav.set_width_mode(False)` → min 160 / max 200 自由
    拖、原生 1:1 跟手；拖到 160 被 min 钳制**停滞**（2026-11-30 四次拍板，
    用户参考面板截图绿线「不希望有太宽的活动感觉」提高下限——176 过头
    回退 160，只保留 160~200 少量收窄余量）；带内松手原样停留，
    **无松手吸附**；
    收拢态：`set_width_mode(True)` min=max=44 钉死（右拉同样停滞在 44）；
    `setChildrenCollapsible(False)` 禁拖到 0；
  - **desired 与 QSplitterHandle.moveSplitter 同源**：`光标全局 x −
    splitter.mapToGlobal(0,0).x()`（绝对映射、无按下锚点偏移）——自由段
    两者相等、钳制停滞时 desired 仍随光标走，与基准线的差值即停滞过冲量；
  - **相对滞后带（连续翻态的核心）**：手势开始（手柄 press）基准
    `_split_fire_desired` = 当前钳制线（展开 160 / 收拢 44）；desired 过
    基准 ±`SIDEBAR_BREAK_PX(40)` 即翻态，**基准重置为翻态点**——反方向须
    再推满 40px 才回翻。必须相对、不能绝对：绝对阈值（110/84）在收拢后
    光标已在 84~110 区间，下一拍即误回翻（瞬间抖动）；相对滞后让往复的
    每一段都是"再推一下"，`tests/probe_sidebar_pull.py` D 场景实测一次
    按住 收拢(98)→展开(140)→跟手(160)→再收拢(100)→松手→再展开(170)；
  - **翻态落点**：收拢=44；展开=`max(160, 光标位)`——落点与光标同源，
    翻态后 setSizes 跟手不会与原生旧锚点互拽（固定落 176 会在下一拍被
    原生 moveSplitter 的旧目标拽回 min）；
  - **首次翻态后接管跟手（`_split_tracking`）**：此后该手势的 MouseMove
    全部吞掉（返回 True），由状态机自绘——展开态随光标 160~200、收拢态
    钉 44（`_split_track` 每次 setSizes，pos==当前宽时零开销 no-op）。
    必须吞：原生 moveSplitter 持按下旧锚点，放行会用旧目标把栏宽拽回；
    翻态前不吞（原生自由跟手段保留，Move 不达过滤器时兜底不受影响）；
  - **松手兜底补完（2026-11-30「合拢后拉不开」修复）**：拖动流里没翻过态
    （`_split_tracking` False）时，MouseButtonRelease 的松手位推越阈值即
    补翻态。背景：无头探针（忠实链序=过滤器先行→未消费才交 handle.event）
    全周期正确，但真机展开方向拖动流翻态曾不触发且无法远程定位；探针同时
    实证 **QApplication.sendEvent 的 MouseMove 不走对象过滤器而
    Press/Release 走**（合成投递失真），而 release 在最坏情形下必达手柄
    过滤器——兜底选在松手点即最稳完成点。带内松手是 no-op（自由拖日常
    路径不受影响）；smoke 用合成事件直喂 eventFilter 固化连续往复五段/
    兜底收拢/带内松手不翻/自由宽松手不翻；
  - 手柄过滤器 showEvent 懒安装（手柄首次布局后才存在）；**MouseMove 必须
    `buttons() & LeftButton` 过滤**——光标悬停手柄也会来 MouseMove；
  - 形态仍由 `_SidebarNav.resizeEvent` 按栏宽驱动（`width() < 160` →
    `_apply_form(True)` 简略版图标列：条目 `set_compact`：`setFixedWidth(44)`
    + 边距 14/14 居中 16px 图标 + body 边距归零 + `setAlignment(AlignHCenter)`
    + 文字/分组/最近使用/状态行隐藏）——栏宽只驻留 44 与 160~200，中间态
    不驻留（翻态是一次原子 relayout，resizeEvent 只落在终宽上）；44 图标列
    原生不可达（展开 min 钉 160），只能经翻态到达。
- **废弃方案（教训保留，勿复活）**：①吸附挂 splitterMoved——与手上拖拽互抢
  setSizes 来回闪烁；②「松手吸附 + 拖动预览」——收起方向需拖拽锁才稳，
  展开方向 setSizes 弹 176 与光标互抢 →「合拢后拉不开」，两方向不对称补丁
  治标不治本；③「松手定宽」（MouseButtonRelease → `_snap_after_drag`：
  <150 吸附 44）——松手跳变破坏连续手感，2026-11-30 用户否决，smoke 断言
  `not hasattr(_snap_after_drag)` 防复活；④「纯落哪算哪（无停滞无翻态）」
  ——44~149 尴尬中间态可驻留、没有决定性收拢手势，同日被两段式取代；
  ⑤「一次手势单翻态锁（`_split_swallow` 吞到松手）」——用户要连续往复，
  锁死导致「只能松开鼠标再次拖动才能翻回」（2026-11-30 三次拍板废弃），
  由相对滞后带状态机取代（smoke 断言 `not hasattr(_split_swallow)` 防复活）；
  展开翻态落 176 也一并废弃（会被原生旧锚点拽回，落点改与光标同源）。
- **布局四连坑（教训保留）**：可收缩标签必须「Preferred 策略 + 显式
  setMinimumWidth(>0)」——Expanding 无 ShrinkFlag 禁收缩、minimumWidth
  0 视为未设置、wordWrap 标签 minimumSizeHint 仍是全文宽、minimumSizeHint
  的 Python override 在布局收缩计算里不可靠；compact 态 body 边距必须归零
  （展开态左 12px 会把条目推出 44 视口）+ QSS `compact` 态去激活橙左条。

## 路由协议 `HomeWindow.navigate(key)`

| key | 行为 | 记 recent |
|---|---|---|
| `home` / 空 | stack 切回 `_HomePage`，侧栏激活「总览」 | 否 |
| `about_houtools` | `importlib` → `tools.about_houtools.run()`（浏览器），不切页 | 否 |
| `automation` | 单实例特例，见下节 | 嵌入成功时记 |
| 其余 5 个 | `PAGE_FACTORIES[key]` 懒 import 模块的 `create_page_widget()`；实例缓存在 `self._pages`，复用前 `page.objectName()` 验活（C++ 已删则重建） | 是 |

- 新工具接入三步：`TOOLS` 加元组 → `PAGE_FACTORIES` 登记工厂 → 工具模块实现
  `create_page_widget(parent=None, embedded=True 语义)`；smoke 的侧栏断言
  （总览+6=7 项）与卡片计数（7 张）随之同步改。
- about 卡片/hero 按钮仍走浏览器（用户拍板不嵌入）。

## Automation 单实例去重

- 主页点 Automation：先查 `self._pages["automation"]`（验活）→ 命中直接切页；
  未命中再查 `automation.window.find_live_panel()`（公开助手，`_iter_live_panels`
  的薄包装）→ 有实例则 `automation.window.activate_existing()`；都没有才
  `aw.create_panel_widget()` 嵌入为页面（自动登记 automation 自己的
  `_PANEL_REFS`）。
- **激活契约（2026-11 用户实测「toast 弹了、面板没出现」修复）**：
  `activate_existing()` 只有**确认用户能立刻看到面板**才返回 True
  （Qt 抬前 / 浮动面板抬前 / 停靠页签 `setIsCurrentTab` 后经注册表验活
  实例可见）。True → toast「已在其他面板打开，已为您定位」+ 不切页不记
  recent；**False → 静默回落 `create_panel_widget()` 嵌入为页面**，绝不弹
  「已定位」的误导提示。`_activate_existing_panel` 三条激活通道：
  ① Qt 注册表（只认可见实例）；② HOM 浮动面板扫描（**抬前 ≠ 看得到**：
  多页签浮动面板里本工具页签可能不是当前页，抬前同时 `setIsCurrentTab`
  切页）；③ 停靠页签（浮动面板被拖进布局后切到别的页签 → 实例隐藏且
  不在 floatingPanels 列表；`Desktop.paneTabs()` 按接口名扫——
  `FloatingPanel` 不从 `Desktop` 派生、主桌面 paneTabs 不含浮动页签；
  激活后经 `_iter_live_panels()` 验活防已回收残留虚报）。隐藏残留
  （关闭后仍挂桌面的浮动面板）一律 close 回收。
- **行为外溢（有意）**：主页嵌过 Automation 后，菜单 `HouTools → Automation`
  的 `open_floating_panel` 会经 `_activate_existing_panel` 抬前主页所在窗口，
  不再新开浮动面板——这是用户拍板「全局单实例不双开」的直接结果。
- 已知边界：Automation 页面嵌在**另一个** Home 面板实例里且非当前页时，
  三条通道都够不着（它的 pane 页签接口名是 HouToolsHome）→ 回落嵌入
  第二份实例；多 Home 面板共存属罕见布局，接受。

## 工具类双入口（窗口模式零改动 + embedded 模式）

同一工具类两种形态：**窗口模式代码路径零改动**（菜单 → tools/*.run() →
window_manager 独立窗口，pin / taskbar / 延迟关闭协议全保留）；页面模式 =
`embedded=True` 构造，只做壳剥离 + destroyed 兜底。

| 工具 | embedded 处理要点 |
|---|---|
| videoseq | 基类 QDialog→QWidget（原本就没用 exec_/reject；窗口模式仍显式传 `Qt.Window`，装饰不变）；不钉高度、min 360×320；closeEvent/is_close_deferred/`_closing` 协议保留（窗口模式才触发）；destroyed 兜底 cancel 探测/提取 worker + `_retire_worker` |
| hdrlight | ctor flags 参数默认仍 Qt.Window；embedded 跳 taskbar/resize；`pin_chk` 隐藏（`_toggle_pin` 的 setWindowFlag 在页面无意义）；destroyed 兜底 = closeEvent 的无损收尾（存 thumb_size、停两定时器、摘 selection callback、`thread.resume()+requestInterruption()` **不 wait**——线程无 parent 自灭） |
| recipelib | 同 hdrlight 套路；destroyed 兜底 = closeEvent 尽力收尾（停 GIF/收 MediaDialog/拆拖拽与截图遮罩）；**文档编辑器未保存草稿随页面销毁丢失**——切页不销毁、草稿保留，只有关整个 pane 才丢（automation 同款边界） |
| package | 基类 QDialog→QWidget；**补上了原本缺失的 `apply_window_surface`**（窗口模式同样受益）；destroyed 兜底 cancel scan/copy/zip 三 worker；`_ScanBusyOverlay` 覆盖页面（resizeEvent 本就是 QWidget API） |
| settings | 基类 QDialog→QWidget；`reject` 改 `self.close()`（QWidget 无 reject）；embedded 不建底部 QDialogButtonBox（页面无「关闭」语义），`localize_buttons` 随之跳过 |

通用规则（改任何工具页面前先看）：

1. **页头只在 embedded 加**：`components.PageHeader(title, subtitle, icon)`
   加进各自 `_build_ui` 布局顶部（窗口模式不加——系统标题栏已有名字，遵守
   「独立弹窗不新增品牌头」约定）。
2. **pane 子部件收不到 closeEvent**：嵌入形态的生命周期兜底一律 `destroyed`
   信号（automation 三连兜底同款）；destroyed 触发点在 `~QObject` 开头、
   子控件尚存活，可安全读控件状态。
3. **切页 = hide/show**：QStackedWidget 切页会触发 showEvent/hideEvent——
   各工具的 `_need_reload`/相机重读/`_sync_scene` 等自动装卸逻辑原样生效。
4. **双实例不互通**：菜单窗口与主页页面是两个独立实例（各自扫描/各自轮询），
   状态不共享；HDR 两实例会各挂一份 selection callback（各自更新自己的
   target label，无冲突）；videoseq 两实例可同时各跑各的转换（用户自担）。
5. **Reload 语义**：Reload 不重建 Python Panel（既有约定），控制台与页面
   存活并持有旧模块引用，功能照常；要新代码，用户点面板工具条刷新按钮
   重建整个 pane。`_pages` 缓存验活兜底了页面被销毁后的重建路径。

## 最近使用

- `JsonStore("home.json", {"recent": []})`（settings 解析链目录）；`_record_recent`
  去重置顶、截断 4 条、`set(save=True)` 即时落盘。
- HomeWindow 构造时读回并过滤 `EMBEDDABLE_KEYS`（旧数据里残留 about 等
  不可嵌入 key 会被静默剔除）。
- smoke 用隔离 `HOUTOOLS_SETTINGS_DIR`（文件头统一处理），断言跨实例往返。

## 顶部菜单嵌入（open_pane_tab，2026-12）

顶部菜单 `HouTools → HouTools Home`（About 上方，`houtools.home` 条目）→
`tools/houtools_home.py` 薄壳 → `home.window.open_pane_tab()`，把主页
**嵌进当前三维视窗所在 pane**（不是弹窗）。核心是 HOM 一条调用：

```python
pane.createTab(hou.paneTabType.PythonPanel, python_panel_interface="HouToolsHome")
```

一步完成「新建页签 + 装载接口 + 隐藏 Python Panel 工具条 + 置为当前页签」，
**H21.0.512 / H22.0.429 签名一致**（hython 反射核对过，发版前勿需再验）。

### 定位与激活

- **单例激活**：扫描停靠页签（`Desktop.paneTabs()` 只含停靠）+ 浮动面板
  （`floatingPanels()` 逐个 `paneTabs()`）+ 精简浮动页签
  （`floatingPaneTabs()`），按 `tab.activeInterface().name() == INTERFACE_NAME`
  认领——**automation 单实例同款**。不能用页签名认领：H22 的 HOM 没有
  `PythonPanelPaneTab` 类（`dir(hou)` 只有枚举与 `PythonPanelInterface`），
  `+` 菜单/浮动兜底创建的页签名各异。
- **停靠激活** = `setIsCurrentTab()`；**浮动激活** = 页签切换之外还要把
  原生窗口抬前（`FloatingPanel.qtParentWindow()`，H21/H22 均有；官方桥
  `hou.qt.floatingPanelWindow` 兜底）——**抬前 ≠ 看得到**的教训沿用
  automation：最小化先 `showNormal()` 再 `raise_()/activateWindow()`。
- **隐藏残留**：关闭后仍挂桌面的浮动面板（automation「关闭后仍挂桌面的
  隐藏残留」同款事实）——窗口不可见时 `panel.close()` 回收、按未激活处理
  照常新开，绝不抬前一个看不见的窗口。
- **停靠虚命中验活**（automation 通道③同款）：激活后经 `_PANEL_REFS`
  判定——**有存活实例且全部不可见才算虚命中**照常新开；实例一个都没有
  （界面尚未构建/弱引用已死）信任页签切换。全弱引用清空属正常态（
  Home 页签被用户关闭后 `_PANEL_REFS` 里只剩死弱引用），不能按「列表
  非空」判定。
- **目标 pane**（`_viewport_pane`）：扫描 SceneViewer 页签，偏好级 =
  聚焦页签是视口（**按 (type, name) 比较，包装对象 `is` 不可信**，同
  节点包装手法）> 可见（所在 pane 当前页）> 先扫到（停靠先于浮动，
  保序）。**不能用 `paneTabUnderCursor()`**——点顶部菜单的瞬间光标在
  菜单栏上，不在任何视口里。
- **兜底**：无视窗（Tech 桌面等）或视窗在精简浮动面板里
  （`PaneTab.pane()` 对 `createFloatingPaneTab` 产物返回 None，官方文档
  明示这类面板无 pane 结构放不进新页签）→ `createFloatingPaneTab`
  浮动兜底 + 黄色提示（OD Asset Library 同款；本插件仓库里 H20.5 的
  ODHoudiniShelfTools2021/MainMenuCommon.xml 是该写法的实机参考）。
- 反馈走模块内 `notify` 直用（同 navigate 的 Automation 定位提示），
  不打控制台日志；`ensure_installed()` 失败红色错误提示、零创建。

### 已知边界

- `.pypanel` 接口未注册时 `createTab(python_panel_interface=...)` 会落成
  **空白默认 Python Panel**——所以入口第一步永远 `ensure_installed()`，
  失败即中止（错误提示），绝不裸调 createTab。
- smoke `_hth_*` 打桩段（`tests/smoke_test.py`）固化全部分支：单例停靠/
  浮动激活、隐藏残留回收、虚命中新开、聚焦视口优先、精简浮动排除、
  注册失败中止、薄入口转发。**weakref 桩必须持强引用**——
  `weakref.ref(_Hth_Widget())` 的临时对象即时 GC、`ref()` 返 None，
  验活门槛被静默跳过（首版踩过）。
- 真机验证项（无头测不了）：`createTab` 建出的页签在页签栏的显示名、
  `+` 菜单建出的 Home 页签 `activeInterface()` 返回值形态。若真机发现
  `+` 菜单页签认领失效，按 (type, activeInterface().name()) 之外加
  `_PANEL_REFS` 实例数比对兜底。

## 测试接缝（smoke）

- 侧栏结构：`home_win._sidebar._items`（`_NavItem.key` / `.property("active")` /
  `._label`）；最近使用条目 `._sidebar._recent_items`。
- 路由：`navigate()` 真实页工厂无头可实例化（无需打桩页面）；about 打桩
  `houtools.tools.about_houtools.run`；automation 两分支打桩
  `houtools.automation.window.find_live_panel / activate_existing / create_panel_widget`。
- 嵌入形态断言：videoseq `maximumHeight()==16777215`（未钉高）+ min 360；
  hdr/recipelib show 后 `pin_chk.isVisible() is False`；settings
  `findChild(QDialogButtonBox) is None`。
- 窗口模式既有段（含 videoseq/package 的 `is_close_deferred` P0 回归）全部保留。
