# Home 控制台（侧边栏导航 + 工具页面路由）

> 2026-11 控制台化改造（参考 Studio Console 布局，用户拍板四项决策：左侧边栏导航 /
> Automation 也嵌入且全局单实例 / 旧独立窗口双入口并存 / 主页一并重设计）。
> 改本模块前必读；入口与用法见 README「Home」节。

## 结构总览

```
HomeWindow(QWidget)                     # 根：htWindow + apply_window_surface + paintEvent 对角渐变
├─ BrandHeader("Home", version, right_widgets=[收起钮「‹」])
├─ _SidebarNav                          # 左侧栏（176px / 收起 44px）
│   ├─ 工作空间: 总览(HOME_KEY)
│   ├─ 按 CATEGORIES 分组的 6 个可嵌入工具（about 不进侧栏）
│   ├─ 最近使用（JsonStore home.json / recent，上限 4）
│   └─ 底部：分割线 + StatusDot + 环境状态两行
└─ QStackedWidget
    ├─ _HomePage（index 0）              # 原 Home 内容整体搬入：标题搜索 + hero 状态条 +
    │                                   # 分类 chips + 卡片网格 + 节点快捷操作
    └─ 工具页面（navigate 时懒创建缓存）
```

- 原页脚（环境信息 + 手册按钮）上移为 hero 状态条 + 侧栏底部状态行。
- `_PANEL_REFS`（weakref + NameError 守卫）登记 `create_panel_widget` 产物，
  供测试/调试枚举；**面板部件禁入 window_manager**（AGENTS 约定不变）。
- paintEvent 直绘渐变的实测结论不变：QSS qlineargradient 在实机 Python Panel
  根 QWidget 上不渲染。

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
