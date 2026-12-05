# HouTools — AI Development Guide

本文件是 HouTools 的**全局开发规则与知识索引**：项目事实、跨模块约束、专项笔记入口、验证方式和文档治理。模块实现细节、坑表与调试过程在 `dev-notes/`；变更历史在 Git。

## 1. Project Overview

- **HouTools**：Houdini 插件工具集（菜单集成、PySide6 工具窗口、Python Panel、开发期热加载、配套测试）。
- **Houdini 22.0 为主**（Python 3.13 / PySide6 6.8.3），兼容 Houdini 21.0（Python 3.11）；仅 Windows。
- Houdini Package 机制加载；开发期用 `Reload Modules (Dev)` 热加载，无编译构建。
- 环境事实：开发环境 H22.0.429；`requests` 随 Houdini 可用；`hffmpeg`/`hffprobe` 在 `$HFS/bin`。
- 文档分工：`README.md`（安装/使用）、`docs/index.html`（离线手册）、`docs/brand.md`（品牌规范）、`dev-notes/`（模块机制与坑表）、`.agents/skills/houtools-release/`（发版）、`tests/`（可执行规范）。品牌头图/产品标源稿在 `docs/brand/houtools-banner.svg` 与 `docs/brand/houtools-logo.svg`。
- 不另建 `ARCHITECTURE.md` / `CHANGELOG.md` / `HISTORY.md` / `MEMORY.md`。

## 2. Project Structure

```
root/
├── MainMenuCommon.xml / NetworkViewMenu.xml / OPmenu.xml / MainMenuMPlay.xml  # 菜单
├── HouTools.json                # 包清单副本（生效副本在 packages/，env 两处同步）
├── scripts/externaldragdrop.py  # 官方拖放钩子（两行分发器）
├── python_panels/               # Automation.pypanel / Home.pypanel
├── python3.11libs/              # H21 入口壳（仅 uiready 转发 + __path__ 扩展）
├── python3.13libs/              # 唯一业务源码
│   ├── uiready.py               # UI 启动钩子：键位/主题/recipe 库/路径跟随引导
│   └── houtools/                # dev 热加载 / core 路径日志配置 / ui 主题组件窗口 /
│                                # automation home videoseq mplaytools hdrlight recipelib package /
│                                # tools 菜单入口 / icons fonts 资源
├── tests/                       # smoke / token / about 同步 / fonts / 截图脚本 / HDA 探针
├── docs/                        # 离线手册、品牌资产、窗口截图
├── dev-notes/                   # 模块机制与坑表（不入发行包）
└── .agents/skills/houtools-release/  # 发版流程
```

无头兜底配置落到插件根 `settings/`（运行时创建、gitignored）；GUI 会话使用 `constants.SETTINGS_DIR` 解析出的用户配置目录。

## 3. Global Architecture Rules

- **多版本单一源码**：`python3.13libs` 是唯一真身；`python3.11libs` 是 H21 入口壳，只含 `uiready.py` 转发与 `houtools/__init__.py` 的 `__path__` 扩展。禁止往壳目录复制业务代码；H21/H22 差异在真身里用能力探测（`getattr`/`hasattr`）消化。
- **`import hou` 只放函数内或 try/except**：模块必须能在 Houdini 外导入（无头 smoke 依赖）。
- **菜单是薄分发器**：`scriptCode` 只写两行（import `houtools.dev.dispatcher` + `run("<tool_id>")`）；业务逻辑在 `tools/` 与模块内。新增工具须同步菜单、README、`docs/index.html`、`test_about_sync.py`。
- **热加载**：`houtools.dev` 自身永不重载；`dev/` 内不得 import `houtools.core/ui/tools`。重载前关闭登记窗口；失败模块弹出 `sys.modules`。发行版闸门与边界见 [dev-notes/reload.md](dev-notes/reload.md)。
- **模块级运行中登记表必须活过 Reload**：用 `try: _X / except NameError: _X = 初始值` 守卫，或挂 `QApplication` 动态属性；否则旧容器失去引用根，运行中 QThread 可被 GC 析构（Qt6 qFatal）。
- **Reload 依赖序**：新增模块间依赖时保持「先被 import 的是依赖」；避免模块级循环依赖。包 `__init__` 保持薄，重活交给 dispatcher 懒加载，避免热加载重放 import 期副作用。
- **不可信路径防护**：喂给 `rmtree` / `os.remove` / `copyfile` 的路径，任一段来自不可信输入（zip 成员名、manifest 字段、节点 userData）必须先校验/收敛；禁止「读不到 = 已空」的宽 except 直接删文件。
- **窗口单例**：独立顶层窗口必须经 `window_manager.open_window()`；Python Panel 由 pane 托管，不得注册进 `window_manager`。延迟关闭须实现 `is_close_deferred()` 并自行 `deleteLater`。见 [ui-windows.md](dev-notes/ui-windows.md)。
- **线程**：QThread + Signal；回改 Houdini 的调用经 `hdefereval.executeDeferred` 派主线程。**GUI 主线程绝不阻塞等待后台 HOM/索引线程**（sleep/processEvents 会让 H21 启动假死）。取消是协作式的，只在任务/文件边界生效。
- **Automation 同步等待禁止加超时**：引擎无超时等待主线程调用是顺序执行语义本身；取消后 UI 保持「停止中…」直到 `all_completed`。
- **HDA 会话改动必须走 `core/hdaindex` 链条**：`installFile` / `uninstallFile` / `HDADefinition.destroy` 一律经链条错开；GUI 用事件循环驱动、每拍一个 HDA 事件，无头才允许有界阻塞 `Pacer.wait()`。直接调用会撞 Houdini Whoosh 索引竞态；smoke 有源码守卫。见 [recipelib.md](dev-notes/recipelib.md)「库加载与扫描」。
- **配置统一入口**：用户配置存 `constants.SETTINGS_DIR`，经 `core.settings.JsonStore`（defaults 合并、原子替换、跨进程 named mutex、损坏 `.bak` 留底）。Automation 应用级配置固定走 `automation/app_settings.py`；禁止手写「读整份→改一键→整份写回」。
- **日志统一入口**：`core.log.get_logger("...")`；禁止无日志的 `except: pass`。但可由用户自行修复的状态按既有约定只走 toast、不刷控制台（日志器 DEBUG 级，`log.debug` 也进控制台）。
- **UI 唯一 token 源**：`ui/theme.py`；QSS 经 `ui/qss.py` 按 token 生成；Python UI 不得写裸 hex；共享组件在 `ui/components.py`，不自造品牌头/主按钮/空状态。完整规范见 [docs/brand.md](docs/brand.md)。
- **工具窗口外观契约**：根 `objectName="htWindow"`、`fonts.apply(self)`、`setStyleSheet(qss.window_qss(...))`；独立弹窗不新增 `BrandHeader`（Home 嵌入式主页例外）。控件高度由 QSS 统一，禁止对输入类/按钮钉更小的 `setFixedHeight`。
- **菜单标签一律英文/ASCII**：H22 顶栏与 OPmenu 实测中文 label 不渲染。菜单结构改动需重启 Houdini；工具代码迭代走 Reload。
- **开源隐私**：代码/注释/测试/文档示例/提交信息不出现真实用户名、用户目录或个人绝对路径；示例用 `C:/Users/<user>/…`、`D:/proj/…`、`$HIP/…`、`$JOB/…`。

## 4. Development Conventions

- **新增工具**：`tools/<tool_id>.py` 暴露 `run()` → 菜单 XML 加 `scriptItem`（两行分发器）→ 重启 Houdini 一次 → 同步 README / `docs/index.html` / 本文件索引 / `test_about_sync.MENU_ITEM_TO_SECTION`，跑 `python tests/test_about_sync.py`。
- **优先复用**：窗口管理、配置、日志、主题/QSS、字体、对话框、通知、网络跳转、图标、reveal 已有共享实现；新增公共能力放 `ui/` 或 `core/`，不在工具内复制。
- **对话框**：统一走 `ui/dialogs.py`（中文化 + 品牌主题 + 字体 + `htRole` 先于 `setStyleSheet`）；`exec()` 完必须 `deleteLater()`；H21 包装类型粘连用 `ui/qtcompat.rewrap`。
- **通知**：统一走 `ui/notify.py`；`dev.status` 只做委托。状态反馈默认 toast，不新增控制台刷屏。
- **设置窗口**：四页统一「保存才生效」闸门；页面实现 `has_changes/apply/reset`。见 [settings.md](dev-notes/settings.md)。
- **新依赖**：不未经评估引入第三方运行时依赖；优先 Houdini 随附库与标准库。
- **版本号**：只改 `python3.13libs/houtools/__init__.py` 的 `__version__`（无 `v`）与 `docs/index.html` 头部横幅（带 `v`）；`test_about_sync.check_version` 校验一致。
- **文档同步**：功能/入口/键位/配置变更时同步 `README.md`（用法）、`docs/index.html`（手册）、本文件索引；跑 `test_about_sync.py`。
- **仓库与提交**：gitcode `mahx-vfx/HouTools`，main 分支；提交/推送只在用户要求时执行。二进制不入库（`*.exe` 已 gitignore）。
- **发版**：走 `.agents/skills/houtools-release`（`$houtools-release vX.Y.Z`），不手工拼流程。

## 5. Where to Look

> `dev-notes/<topic>.md` 是各领域的完整机制与坑表；标注「改前必读」的模块，修改前必须先读。

| 领域 | 核心源码 | 专项笔记 | 测试/验证 |
|---|---|---|---|
| 热加载与分发 | `dev/reloader.py`, `dev/dispatcher.py` | [reload.md](dev-notes/reload.md) | `smoke_test.py` |
| 菜单集成与菜单工具 | 菜单 XML + `tools/reset_viewport_camera.py`, `tools/open_cache_folder.py`, `tools/paste_*.py`, `tools/copy_output_path.py`, `tools/filecache_abs_path.py` | [menu-tools.md](dev-notes/menu-tools.md), [opmenu.md](dev-notes/opmenu.md)（改前必读） | `smoke_test.py`, `test_about_sync.py` |
| 快捷键与设置窗口 | `core/hotkeys.py`, `tools/houtools_settings.py` | [settings.md](dev-notes/settings.md) | `smoke_test.py` |
| 窗口/对话框/PySide6 | `ui/window_manager.py`, `ui/taskbar.py`, `ui/dialogs.py`, `ui/qtcompat.py` | [ui-windows.md](dev-notes/ui-windows.md) | `smoke_test.py`, `test_fonts.py` |
| 品牌/主题/外观 | `ui/theme.py`, `ui/qss.py`, `ui/components.py`, `ui/appearance.py` | [docs/brand.md](docs/brand.md), [appearance.md](dev-notes/appearance.md) | `test_theme_tokens.py`, `smoke_test.py` |
| 字体 | `ui/fonts.py`, `fonts/` | [fonts.md](dev-notes/fonts.md)（改前必读） | `test_fonts.py` |
| Toast 通知 | `ui/notify.py`, `dev/__init__.py` | [notify.md](dev-notes/notify.md)（改前必读） | `smoke_test.py` |
| 配置存储/路径 | `core/constants.py`, `core/settings.py` | [settings.md](dev-notes/settings.md) | `smoke_test.py` |
| HDA 索引避让 | `core/hdaindex.py`, `recipelib/store.py` | [recipelib.md](dev-notes/recipelib.md)「库加载与扫描」 | `probe_hdaindex.py`, `e2e_hdaindex_chain.py`, `smoke_test.py` |
| Automation | `automation/` | [automation.md](dev-notes/automation.md)（改前必读） | `smoke_test.py` |
| Home | `home/window.py`, `python_panels/Home.pypanel` | [home.md](dev-notes/home.md)（改前必读） | `smoke_test.py` |
| 视频转序列图 | `videoseq/` | [videoseq.md](dev-notes/videoseq.md)（改前必读） | `smoke_test.py` |
| MPlay | `mplaytools/`, `MainMenuMPlay.xml` | [mplaytools.md](dev-notes/mplaytools.md)（改前必读） | `smoke_test.py` |
| HDR Library | `hdrlight/` | [hdrlight.md](dev-notes/hdrlight.md)（改前必读） | `smoke_test.py` |
| Recipe Library | `recipelib/` | [recipelib.md](dev-notes/recipelib.md)（改前必读）, [codeblock.md](dev-notes/codeblock.md), [thumb-crop.md](dev-notes/thumb-crop.md), [thumb-snip.md](dev-notes/thumb-snip.md) | `smoke_test.py` |
| Package Project | `package/` | [package_project.md](dev-notes/package_project.md)（改前必读） | `smoke_test.py` |
| 视窗截图/拖放 | `tools/capture_viewport_embed.py`, `dragdrop.py` | [capture-viewport.md](dev-notes/capture-viewport.md), [dragdrop.md](dev-notes/dragdrop.md)（改前必读） | `smoke_test.py` |
| About 手册 | `docs/index.html`, `tests/gen_about_shots.py` | [about.md](dev-notes/about.md)（改前必读） | `test_about_sync.py` |
| 发版 | `.agents/skills/houtools-release/` | `SKILL.md` | `scripts/` |

## 6. Development & Validation

```bash
# 无头回归：菜单 XML / 全包导入 / reload / 窗口实例化 / 各模块行为
"<Houdini 安装目录>/python313/python.exe" tests/smoke_test.py

# 文档与视觉检查（前两条任意 Python 可跑）
python tests/test_theme_tokens.py     # token lint + 对比度
python tests/test_about_sync.py       # 版本 / :root / 锚点 / 菜单覆盖 / 资源 / 离线 / a11y
"<Houdini 安装目录>/python313/python.exe" tests/test_fonts.py

# 离屏重生成 About 截图 / 品牌字标（hdr.png、automation.png 为固定资产，不重生成）
"$(bash .agents/skills/houtools-release/scripts/find_houdini_python.sh)" tests/gen_about_shots.py
"$(bash .agents/skills/houtools-release/scripts/find_houdini_python.sh)" tests/gen_brand_assets.py
```

热加载验证：改 `houtools/` 代码 → 菜单 `Reload Modules (Dev)` → 重开工具窗口。`houtools/dev`、菜单 XML 结构、`python_panels` 结构改动需重启 Houdini。

## 7. AI Workflow

1. 定位任务涉及的模块，读取源码与第 5 节索引；标注「改前必读」的先读对应 `dev-notes`。
2. 不理解现有架构时不要另起一套实现；优先复用共享层。
3. 修改公共模块（core/ui/window_manager/hdaindex 等）时检查全部调用方与热加载依赖序。
4. 涉及 Houdini API / PySide6 生命周期 / 线程 / 热加载时严格遵守第 3 节；H21/H22 差异用能力探测。
5. 不未经评估引入依赖；不因单个任务擅自改变全局架构或规则。
6. 完成后按影响范围跑第 6 节测试；涉及 GUI/事件循环的改动须真机验证。不得宣称未执行的测试已通过。
7. 使用 Houdini MCP/GUI 会话前，先说明本次要在 Houdini 里做什么并等用户手动打开；探针先无头（hython + 隔离 `HOUDINI_USER_PREF_DIR`），HDA destroy、全量 rescan 等重操作放无头；隔离值必须带 `__HVER__` 占位符（缺失会静默回落到真实偏好目录）。测试节点/配置用完即清。
8. **默认不更新 `AGENTS.md`**：开发完成、修复 Bug、用户提出新需求都不构成更新理由；只有产生真正长期有效、可复用的跨模块新约束才修改。模块经验写入对应 `dev-notes`；单次过程不持久化。

## 8. 文档维护与规则管理（Documentation Governance）

### 8.1 AGENTS.md 不是开发日志

禁止添加：任务完成记录、Bug 修复过程、代码修改记录、临时调试信息、一次性方案、当前进度、待办、功能更新历史、用户反馈原文、与全局规则无关的模块实现细节。项目历史由 Git 承载。

### 8.2 新增规则的条件

必须同时满足：对后续开发仍有效、可复用、不易从源码/测试获得、忽略会造成重复错误或严重回归。单模块经验 → 对应 `dev-notes`；跨模块通用约束才考虑本文件；一次性但高风险的问题留在模块笔记，不升级为全局规则。

### 8.3 先修改，后新增

改文档前：搜索已有规则 → 判断是否仍有效 → 改原内容 → 合并重复 → 替换/删除过时内容 → 确属独立新知识才新增。禁止用追加段落扩张文档。

### 8.4 规则与事实分开

「新顶层窗口必须接入 `window_manager`」是规则，可放本文件；「Automation 当前用某个类创建窗口」是实现事实，应在 `dev-notes` 或源码 docstring。不要把项目事实都升级为规范。

### 8.5 优先让测试保证规范

能由单元测试、smoke、静态检查、token lint、源码结构断言保证的约束，优先加到 `tests/`；本文件只留简短指引与测试入口，不抄测试细节。

### 8.6 默认行为：没有新规则，不修改 AGENTS.md

AI Agent 完成任何任务后的默认动作是**不修改本文件**：

- 开发完成 ≠ 需要更新文档；
- 修复 Bug ≠ 需要增加规则；
- 用户提出新需求 ≠ 需要写入 `AGENTS.md`。

只有确实产生**长期有效、可复用、跨模块**的新约束，才修改对应文档；模块经验写入 `dev-notes`，单次过程不持久化。没有新长期规则，就保持 `AGENTS.md` 原样。不得为体现工作成果、记录完整性或让文档看起来更详细而增加内容。

### 8.7 内容归属

| 信息类型 | 位置 |
|---|---|
| 跨模块长期开发约束 | `AGENTS.md` |
| 单个工具的技术实现细节 | `dev-notes/<module>.md` |
| Houdini / PySide6 特殊技术坑 | `dev-notes/<module>.md` |
| 安装与功能使用说明 | `README.md` |
| 离线使用手册 | `docs/index.html` |
| 品牌视觉与 UI 规范 | `docs/brand.md` |
| 发版流程 | `.agents/skills/houtools-release/SKILL.md` |
| 可自动验证的规则 | `tests/` |
| 单次开发记录 / 临时调试 | 不持久化 |
| 历史代码改动 | Git Commit |

优先复用已有文档；不为一个小问题新建 Markdown；不重复记录代码/README/测试已能获得的信息。无法确认的技术结论标注「待验证」，不要写成确定事实。
