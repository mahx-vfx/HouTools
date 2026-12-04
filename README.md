![HouTools 品牌头图](docs/brand/houtools-banner.png?v=4)

![Houdini 21/22](https://img.shields.io/badge/Houdini-21.0%20%7C%2022.0-FF4747?logo=sidefx&logoColor=white) ![Python 3.11/3.13](https://img.shields.io/badge/Python-3.11%20%7C%203.13-3776AB?logo=python&logoColor=white) ![PySide6](https://img.shields.io/badge/PySide6-6.8.3-41CD52?logo=qt&logoColor=white) ![Platform Windows](https://img.shields.io/badge/Platform-Windows-0078D6?logo=windows11&logoColor=white) ![License GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue?logo=gnu&logoColor=white)

Houdini 21/22 插件工具集——一份代码两版通用（21.0 走 Python 3.11 入口壳，22.0 走 Python 3.13），开发期支持**手动热加载**：改完代码无需重启 Houdini。

> 仅支持 Windows：Automation 的窗口置顶用 Win32 API，部分工具的"打开所在文件夹"依赖 explorer。

## 界面

| Home | Automation |
|---|---|
| ![Home](docs/about_shots/home.png) | ![Automation](docs/about_shots/automation.png) |
| **Video to Sequence** | **HDR Library** |
| ![Video to Sequence](docs/about_shots/videoseq.png) | ![HDR Library](docs/about_shots/hdr.png) |
| **Recipe Library** | **Package Project** |
| ![Recipe Library](docs/about_shots/recipe.png) | ![Package Project](docs/about_shots/package.png) |

## 安装

**[下载 HouTools.zip](https://gitcode.com/mahx-vfx/HouTools/releases/download/latest/HouTools.zip)**（GitCode Releases）

1. 点击上方按钮下载 HouTools.zip，整个解压到 `Documents/houdiniXX.X/packages/`（Houdini 21.0 / 22.0 同一个包直装两版）——解压后该目录下即有 `HouTools` 文件夹与 `HouTools.json`；
2. 启动 Houdini，顶部菜单即出现 **HouTools**。

若需将 HouTools 文件夹放置到其他位置，修改 `packages/HouTools.json` 里 `$HOUDINI_PACKAGE_PATH/HouTools` 的路径即可。

## 配置目录

全部用户配置（快捷键、Recipe Library 元数据与缩略图/文档/代码块、HDR 库设置、Automation
应用级配置等）存放在**配置目录**，默认 `Documents\HouTools\settings`（Houdini 21/22 共用
一份）。要改位置：编辑 `HouTools.json` 包清单，把 env 里的 `HOUTOOLS_SETTINGS_DIR` 改为
目标目录的**绝对路径**（默认值 `$HOUDINI_USER_PREF_DIR/../HouTools/settings`），重启
Houdini 生效。当前生效位置可随时在 `HouTools → HouTools Settings...` 窗口查看。

> 团队共享部署：把 `HouTools` 文件夹放到网络盘，每人自己的 `HouTools.json` 用 `path`
> 指向它即可；配置目录保持各自本机默认——配置永不落共享盘，互不干扰。

## 开发工作流

| 改动 | 生效方式 |
|------|----------|
| `houtools/` 下任意工具/核心/UI 代码 | 菜单 `HouTools → Reload Modules (Dev)`，立即生效 |
| 已打开的工具窗口 | Reload 时自动关闭，重新打开即新代码 |
| `python_panels/*.pypanel`（如新增） | 面板自带 Reload 按钮 |
| `MainMenuCommon.xml` / `NetworkViewMenu.xml` 菜单结构 | **重启 Houdini**（H22 硬约束，无法运行时重载） |
| `houtools/dev/` 热加载框架自身 | 重启 Houdini（刻意不参与重载） |

验收闭环：修改任意 `houtools/` 模块 → 保存 → 菜单点 Reload → 重新打开对应工具，改动即生效
（已打开的工具窗口会在 Reload 时自动关闭）。

### Reload 仅限开发环境

`Reload Modules (Dev)` 是开发期功能，**发行版安装点击只会提示、不执行任何操作**。是否可用自动判定：

- 插件目录带 `.git`（git 仓库安装）→ 自动可用；
- 仓库目录被拷贝安装（丢失 `.git`）时需手动开启：编辑**用户配置目录**的 `Documents\houdiniXX.X\houdini.env`，加一行 `HOUTOOLS_DEV = 1`，**重启 Houdini 生效**（该文件仅启动时读取；H21/H22 各有一份，按需分别设置；实际目录以 `$HOUDINI_USER_PREF_DIR` 为准，GUI 与 hython 可能不同）。若写入后重启仍未生效，把同一行也写进 `$HOME\houdiniXX.X\houdini.env` 再重启（GUI 与 hython 的查找目录可能不一致）。删除该行或设 `0` 即恢复按 `.git` 判定；
- 开关唯一入口是用户配置的 `houdini.env`：不支持 Windows 用户环境变量，也**不要**写进随包分发的 `HouTools.json`（那样所有用户都会被判定为开发环境，闸门失效）。**项目根目录的 `.env` 不会被 Houdini 读取**，别写错文件；插件/项目级变量请用 Houdini Package `.json` 的 `env` 块。

已知开发期边界：Automation 任务执行中 Reload 会使剩余任务误判为"未知类型"（日志可见、重跑即可），请在引擎空闲时 Reload。Reload 的结果反馈只走左下角通知（不在控制台打印），显示时长略加长（成功 3 秒 / 失败或取消 5 秒）；单模块加载失败的错误栈仍进控制台——通知只有一行摘要，栈是唯一诊断现场。

## 工具列表

| 工具 | 菜单项 / 键位 | 说明 |
|------|--------|------|
| Home | 顶部菜单 `HouTools → HouTools Home`（嵌进当前三维视窗所在面板）+ 面板栏 `+`（New Pane Tab Type）菜单底部的 `HouTools Home`（嵌入标签页） | 控制台主页：左侧边栏导航（总览 + 按分类分组的 6 个工具 + 最近使用 + 环境状态，拖动侧栏分界线可收成图标列），右侧工具图谱卡片（Automation / HDR / Recipe / Package / Video / Settings / 使用手册），搜索框 + 分类胶囊过滤；**点卡片在当前面板内切入工具页**，侧栏「总览」随时返回；节点快捷操作区列出网络编辑器/右键操作与键位（只做提示）；也可作为 `HouTools Home` Python Panel 标签停靠进任意布局 |
| Automation | `HouTools → Automation`（Python Panel） | 自动化批处理：节点按钮点击 / Flipbook 拍屏 / HomeAssistant Webhook / 打开DW / 跨应用执行（用指定版本 Houdini 打开别的工程跑它的配置，多个工程可排队顺序执行；版本在 `Documents/HouTools/settings/Automation_Config.json` 的 `apps` 键自定义；工程路径 / 版本 / 配置文件三项自动做存在性检测——版本的可执行文件或工程文件不存在、工程下没有配置时对应控件显示红框，悬停可看原因与修复位置，检测在回车、点击别处让输入框失焦或停手片刻后进行，不随打字逐字进行；「打开DW」的软件路径不存在时，该任务的提示文字显示红框，悬停可看缺失的路径） |
| 重置视口相机 | `HouTools → Reset Viewport Camera`（主菜单与网络编辑器菜单，均置顶） | 修复 H22 偶发 bug：三维视口的相机下拉列表丢失。临时选中 `/obj` 子树全部相机触发视口重绘（列表随之重建），随后两拍自动还原：先恢复原选区，再把因"跟随选择"跳走层级的网络编辑器送回原处——等效于手动在视口里点选一下相机，选区不留痕、不改参数；场景无相机时黄色提示 |
| 粘贴为 Object Merge | 网络编辑器 `HouTools` 菜单 / `Ctrl+Shift+V` | 复制节点后，按"目标上下文 × 源类别"在鼠标位置粘贴引用节点；键位在 `HouTools → HouTools Settings...` 修改 |
| 复制输出路径 | 网络编辑器 `HouTools` 菜单 / `Ctrl+Shift+C` | 选中带输出路径参数的节点（与右键 Open Cache Folder 同规则：filecache / mantra / karma / usdrender / rop geometry 等，第三方 Arnold 节点亦支持），把输出文件**所在的文件夹**（展开后的绝对路径，不含文件名）复制到系统剪贴板；目录未落盘时不复制并红色报错；多选时去重逐行合并 |
| File Cache 路径转绝对 | 网络编辑器 `HouTools` 菜单 → `File Cache Paths to Absolute` | 一键把当前层级所有 File Cache 节点的三个路径参数（basedir/basename/file）展开成绝对路径（`$HIP`/`$HIPNAME`/`$OS` 等变量冻结成字面值、相对路径按工程目录拼接），**帧变量 `$F`/`$FF` 原样保留**（帧号不冻结）；已绝对/表达式驱动/锁定参数等自动跳过；整批单个 undo 槽 |
| 拖放导入 Alembic / FBX / USD | 拖 `.abc`/`.fbx`/`.usd` 等文件到网络编辑器 | 松手即在鼠标位置创建导入节点：obj 层级 = Alembic Archive（自动构建层级）/ FBX 子网（官方导入器），SOP 层级 = alembic / file 节点，LOP 层级（`.usd`/`.usda`/`.usdc`/`.usdz`）= sublayer 节点；支持多文件混拖（基于 Houdini 官方 externaldragdrop 钩子） |
| 视窗截图嵌入 | 节点右键 `Capture Viewport to Node [HT]` | 截取当前 3D 视窗存为 JPG（`$HIP/HouTools_cfg/captures/`），作为网络编辑器背景图钉在节点旁，随节点移动/改名跟随；只存路径引用不进 hip；右键 `Delete Viewport Capture [HT]` 删除截图 |
| 粘贴边界框 | 节点右键 `Paste Bounding Box [HT]` | Ctrl+C 复制源节点后，右键带三分量 `size`/`t` 参数的目标节点（如 box），把源节点包围盒尺寸/中心粘贴到其 `size`/`t`——绝对值或 `bbox()`/`centroid()` 表达式（同网络相对路径、跨层级绝对路径）两种模式 |
| 粘贴中心 | 节点右键 `Paste Center [HT]` | Ctrl+C 复制源节点后右键任意目标节点，在其下方创建 transform 并启用（接管显示/渲染）：枢轴=目标中心、平移=源中心−目标中心（目标内容对齐到源中心）——绝对值或 `centroid()` 表达式两种模式 |
| 视频转序列图 | `HouTools → Video to Sequence` | ffmpeg 提取视频为 JPG 序列（帧级进度，质量/起始帧/位数/前缀可调，**起始帧可为负**——Houdini 帧范围从负帧起时直接填负数，输出文件名与 Houdini 负帧命名一致，如 `cam.-005.jpg`），EXR/PNG/TIF 静帧序列同样支持（浏览时同一序列折叠为一个选项，EXR 自动转 sRGB，首帧为负的负编号序列同样可读），相机支持在 Houdini 节点选择器中直接选取 + 一键跳转定位，相机行「匹配素材分辨率」一键把相机分辨率对齐素材（防背景拉伸），分辨率可读取/编辑（宽/高双框 + 预设），「编码器」行 ⓘ 按钮悬停/点击查看实际生效的 ffmpeg/ffprobe，可选自动设置相机 Background Image（padzero+clamp 表达式：播放条超出序列范围时停在首/末帧不空白），可选首尾外扩越界水印帧（默认开：首帧前/末帧后各写一帧相邻真帧＋「序列外」上下横幅水印，越界时背景停在带水印的标记帧上，一眼可见）；输出目录有同前缀旧序列时弹窗二选一：「替换」= 整个旧序列全部移除后写入新序列（不论帧号范围，新序列未覆盖到的旧帧也一并移除；目录本身与其他序列不受影响），「取消」= 不做任何处理直接结束（替换先改名 `.bak` 让位，转换成功才真正删除，转换中途取消/失败原样还原） |
| Package Project | `HouTools → Package Project`（主菜单与网络编辑器菜单） | 打包工程：只扫**启用节点**上用户填过的路径（默认值不收），filecache 按 `sopoutput` 求值整段收帧、改写目标为 `basedir`；素材按文件类型归入 Houdini 官方 New Project 目录 `geo/hda/sim/abc/tex/render/flip/scripts/other`（不再有统一 `assets/` 层），参数按包根写成 `$HIP/<类型>/…` 或 `$JOB/<包名>/<类型>/…`；**包根只 `$HIP` / `$JOB` 两项**，两者都可在共用的「输出目录」输入框指定任意绝对目录（留空 = 当前工程目录），只改变打包产物落点、不改参数写法；选 `$JOB` 时额外用 `hou.putenv` 把本次会话 `$JOB` 指向该目录，不读也不改任何环境变量配置；帧模板 `$F4` 原样保留、表达式驱动参数跳过不改写；**生成方式固定「另存到包目录」**：生成 `<包名>/<hip>_packed.hip`（原工程不动，包名默认「工程名 + `-pack`」）；底部「打包」只做复制/改写/另存，「打包+zip」在打包成功后自动压缩成 `<包根>/<包名>.zip`（包内附 `package_log.txt` 明细）上传渲染农场；扫描旁的「重置」可随时清空列表；运行中可暂停/继续或中断（扫描遮罩上也有同款按钮） |
| HDR Library | `HouTools → HDR Library` | HDR 环境贴图库浏览器：缩略图网格（后台生成）、子文件夹分类 + 收藏，选中灯光后双击即贴图 |
| Recipe Library | `HouTools → Recipe Library` | recipes 资产库浏览器：官方 recipes 卡片网格浏览（缩略图/标签/主题色），树形侧栏过滤，双击/拖拽应用到网络，**自有 HDA 卡片**（库目录里的普通 .hda 直接浏览：收藏/标签/缩略图，拖拽/双击即用——临时安装不写用户配置，重启会话自动卸载），VEX/Python 代码块卡片（双击追加到选中节点），Markdown 文档，数据导入/导出 |
| HouTools Settings | `HouTools → HouTools Settings...` | 设置窗口（与 Recipe Library 设置同构：**左侧分类 + 右侧内容**，底部全局反馈行）：「配置目录」展示生效路径与修改方法；「快捷键」捕获式改键（Paste as Object Merge / Copy Output Path，会话即时生效）；「Automation」编辑打开DW 软件路径 + 跨应用执行版本列表（id / exe 两列，可视化增删改保存；填了路径但文件不存在时，对应输入框 / 表格单元格显示红框，悬停可看原因——只提示、不阻止保存） |
| About HouTools | `HouTools → About HouTools` | 用默认浏览器打开离线使用手册（`docs/index.html` + 本地截图，零外部网络资源）：全部工具的功能与用法 |

### Home

- 入口：Houdini 面板栏的 `+`（**New Pane Tab Type**）菜单底部的 **HouTools Home**，以及面板标签下拉菜单（Toolbar Menu）里的同名项——点它就在当前面板嵌入一个控制台标签页（不是菜单弹窗）；标签可拖到任意布局停靠、随布局保存。界面定义随包放在 `python_panels/`（在 `$HOUDINI_PATH` 上，启动自动加载），文件内的 `includeInPaneTabMenu` / `includeInToolbarMenu` 菜单提示负责让它出现在这两个菜单里。
- **顶部菜单入口（2026-12 新增）**：`HouTools → HouTools Home`（About 上方）直接把主页嵌进**当前三维视窗所在面板**——单例语义：已有 Home 页签（停靠/浮动）只定位激活、不重复开；场景里没有三维视窗（如 Tech 桌面）或视窗在精简浮动面板里时，退回浮动面板打开并黄色提示。
- 控制台导航（2026-11 改版）：左侧边栏按分类分组列出 6 个工具（Automation / HDR Library / Recipe Library / Package Project / Video to Sequence / HouTools Settings）+ **最近使用**（最多 4 条，随打开自动记录）+ 底部环境状态行；拖动侧栏与内容区之间的分界线可收拢/展开侧栏：拖到最窄会停滞，再推一下整列收成 44px 图标列，从图标列向右推一下即展开（展开宽度 160~200）。
- 页面跳转：点卡片或侧栏项，工具**在当前面板内**切入自己的页面（不是弹窗），页面带与主页同语言的页头；侧栏「总览」随时返回主页。使用手册保持浏览器打开。
- **双入口并存**：顶部菜单 `HouTools → …` 仍打开独立窗口（HDR/Recipe 的「全局置顶」等窗口能力保留），与主页页面是两个独立实例、状态不互通。Automation 全局单实例：主页点它时若已有面板（停靠/浮动）就只激活定位、不重复开。
- 卡片：工具图谱卡片（Automation / HDR Library / Recipe Library / Package Project / Video to Sequence / HouTools Settings / 使用手册），搜索框按名称/副标题/标签过滤（多词 AND）；分类胶囊切换 全部 / 自动化 / 资源库 / 工程 / 媒体 / 系统，右侧实时显示命中数量。
- 节点快捷操作：列出网络编辑器 / 节点右键里的操作与键位（Paste as Object Merge、Copy Output Path、Capture Viewport、File Cache 转绝对、Paste Bounding Box、Paste Center）——主页只做提示，不替代节点上下文。
- 环境信息：**hero 状态条只放 `$HIP` 工程路径**（可点击，一键复制到剪贴板并左下角通知；工程未保存时置灰不可点；开新工程后自动跟随刷新）+「打开使用手册」入口；Houdini / Python 版本在侧栏底部状态行（2026-11 用户拍板：hero 不重复展示）

### Automation

以 Python Panel 在 Houdini 浮动面板中打开。

- QThread 后台执行；配置 JSON 存 `$HIP/HouTools_cfg/Automation_json/`，执行日志存
  `$HIP/HouTools_cfg/Automation_logs/`（**默认保存**，可在面板设置中关闭）；
  上次使用的配置**按机器**随工程记忆——多台机器共用同一工程目录互不挤占，
  重开同一工程自动切回，完成摘要固定显示 总共/成功/失败/取消四段计数
- 任务列表**改动即存**（编辑后 600ms 自动落盘；切配置/关窗/Start 时强制保存），
  崩溃不丢配置；配置切换、面板重建不会丢编辑；**默认配置为本机计算机名**
  （多台机器各写各的配置文件，互不覆盖）；配置被其他机器修改过时写盘会弹窗
  三选——**覆盖 / 另存 / 取消**（取消 = 放弃本次修改、恢复磁盘内容）；
  「删除」按钮可删除废弃配置（二级确认，物理删除）
- Automation **应用级配置统一存配置目录的 `Automation_Config.json`**（随机器保存、缺失时打开面板自动按默认值补建、H21/H22 共享一份）：`dw_exe_path` 是「打开DW」软件路径，`apps` 是跨应用执行的版本列表（数组，每条 `{"id": "H21.0.596", "exe": ".../houdinifx.exe"}`）。两者都在 `HouTools → HouTools Settings...` 里可视化编辑（DW 路径输入框 + 版本两列表格，各带浏览/保存/恢复默认），也可直接手改文件；读写统一走 `JsonStore`（脏键合并 + 跨进程锁），两个保存入口不会互相覆盖，改完重开或刷新面板即生效、不必重启 Houdini。代码不写死版本，任务里只存版本标识，换小版本不用改已有配置（缺失时自动补建 H21/H22 两条默认）
- 节点可直接拖入参数路径框（原生投递、无视窗泄漏）
- BUTTON_CLICK 任务里的**节点路径跟随改名**：节点或父级改名时，配置 JSON 与面板槽位
  里的路径实时同步改写（像原生参数引用一样）；改名/删除反馈走左下角 toast，控制台零提示
- 节点被删除只摘监听、路径保留：槽位显示红色「丢失」标签（不自动改配置），撤销删除或
  同名重建后自动恢复；无头/农场会话不挂监听、hip 零写入
- `Reload Modules (Dev)` 不会自动重建已打开的面板（避免丢弃未 Start 保存的编辑），
  需点面板工具条自带的刷新按钮重建界面

### 粘贴为 Object Merge

网络编辑器里 Ctrl+C 复制节点后，切到目标网络按 `Ctrl+Shift+V`（或点网络
编辑器的 `HouTools` 菜单），在鼠标位置创建引用节点，颜色随源节点。键位在
主菜单 `HouTools → HouTools Settings...` 的「快捷键」页修改（捕获式输入，保存到
配置目录的 `hotkeys.json`，每次启动自动应用）；也可在 Houdini 自带
Hotkey Manager 中修改，符号为 `h.pane.wsheet.houtools_paste_as_object_merge`。

| 复制的源 → 粘贴目标 | 创建的节点（XXX = 源节点名） |
|------|------|
| SOP → SOP | object_merge `Merge_XXX` |
| SOP → OBJ | geo `XXX`，内含 object_merge `Merge_XXX` |
| SOP → LOP | sopimport `SOP_XXX` |
| SOP → COP | sopimport `SOP_XXX`（仅新 COP，需置 usesoppath=1） |
| SOP → DOP | staticobject `Object_XXX` |
| SOP → ROP | fetch `SOP_XXX`（源为 File Cache 时路径追加 `/render`） |
| OBJ → SOP | object_merge `Merge_XXX` |
| OBJ → LOP | sopimport `SOP_XXX` |
| LOP → SOP | lopimport `LOP_XXX` |
| LOP → LOP | fetch `LOP_XXX` |
| LOP → ROP | usdrender `XXX` |

未列出的组合一律跳过；路径参数细则见 `houtools/tools/paste_as_object_merge.py` 模块 docstring。
源路径取 OS 剪贴板文本（引用语义必须有"原件路径"），文本失效时直接拒绝并通过左下角
Toast 按原因提示重新复制（不粘贴副本，避免目标网络多出副本节点）。整次操作占用单个 undo 槽。

### 复制输出路径

网络编辑器里选中节点按 `Ctrl+Shift+C`（或点网络编辑器的 `HouTools` 菜单），把该节点输出文件**所在的文件夹**复制到系统剪贴板（如 `C:\...\render\TTT`，不含文件名），直接粘进文件对话框或其他软件。对与右键 `Open Cache Folder [HT]` **同一批节点**生效（按输出参数命中：filecache / mantra / karma / usdrender / rop geometry 等，第三方 Arnold 节点带相应参数即支持），取值与节点右键 `Open Cache Folder [HT]` 同源——`$HIP`/`$OS` 等变量展开后的绝对路径。目录尚未写出（缓存未落盘）时**不复制**，左下角红色错误通知；各类失败反馈只走通知模块、不刷控制台。多选时把命中节点的目录去重后逐行合并复制；键位在 `HouTools → HouTools Settings...` 修改（捕获式输入，保存到配置目录的 `hotkeys.json`，每次启动自动应用），也可在 Houdini 自带 Hotkey Manager 中修改，符号为 `h.pane.wsheet.houtools_copy_output_path`。

ffmpeg 说明：优先使用 Houdini 自带的 `$HFS/bin/hffmpeg`，**无需单独安装**；如需指定版本，
把 `ffmpeg.exe` 放到 `Documents/HouTools/`（配置目录 `Documents/HouTools/settings` 的
上级，即包清单 `HouTools.json` 里 `HOUTOOLS_FFMPEG` 的默认值
`$HOUDINI_USER_PREF_DIR/../HouTools`）即可优先使用；该变量也可改成 ffmpeg.exe 完整
路径或其他目录。ffprobe 无需单独配置：视频信息探测优先借用 ffmpeg 同目录配套的
ffprobe，缺失时自动回退 PATH / Houdini 自带的 `hffprobe`。

### File Cache 路径转绝对

网络编辑器 `HouTools` 菜单 → `File Cache Paths to Absolute`：一键把**当前层级**所有 File Cache 节点的三个路径参数——`basedir`（Base Folder）/ `basename`（Base Name）/ `file`（Geometry File）——展开成绝对路径。`$HIP`/`$HIPNAME`/`$OS`/`$JOB` 等变量全部冻结成字面值（`$OS` 按节点名替换），相对路径按工程目录（`$HIP`）拼接，工程挪走/换机打开时缓存不再依赖 hip 位置。**帧变量原样保留**：`$F`/`$F1-9`/`$FF`/`$FF1-9`（含 `${F4}` 花括号形态）不展开，帧编号仍随播放推进；`$FPS` 等以 F 开头的其他变量不受保护、正常展开。三个参数相互独立（File Path 的「组合模式 basedir+basename」与「直接模式 file」两种界面形态都覆盖）。

- `basename` 是名称段：只展开变量成字面名（`$HIPNAME.$OS` → `untitled.filecache1`），不按工程目录拼接；`basedir`/`file` 按完整路径处理，目录尾斜杠按原文保留。
- 已是绝对路径、路径为空、表达式驱动（关键帧/chs 链接）、含反引号内联表达式、`op:` 等协议路径、参数锁定的参数**自动跳过**并计入汇总通知——表达式类写静态值会冻结表达式结果，属破坏性改写，直接拒绝；旧版 filecache 没有 basedir/basename 参数时静默忽略。
- 写回值为正斜杠归一（如 `file` → `D:/shots/SA01/geo/untitled.filecache1.$F.bgeo.sc`），即最终落盘形态。
- 整批操作单个 undo 槽（Ctrl+Z 一次全还原）；单参数写入失败只跳过该参数，不影响其余参数。

### 拖放导入 Alembic / FBX / USD

从资源管理器把 `.abc` / `.fbx` / `.usd` 等文件拖到网络编辑器，松手即在鼠标位置创建导入节点
（基于 Houdini 官方 `externaldragdrop` 钩子；obj 层级分别等价
File > Import > Alembic Scene... / File > Import > Filmbox FBX...）：

| 拖放落点 | `.abc` 创建的节点 | `.fbx` 创建的节点（名称取文件名主干） | `.usd`/`.usda`/`.usdc`/`.usdz` 创建的节点 |
|------|------|------|------|
| Object 层级（`/obj`） | Alembic Archive，自动构建层级 | FBX 子网（官方导入器，自动命名/重名加后缀） | — |
| SOP 层级（geo 内部） | alembic SOP 节点 | file SOP 节点 | — |
| LOP 层级（`/stage`） | — | — | sublayer 节点，路径填入 `filepath1` |

- 支持一次拖入多个文件（`.abc`/`.fbx`/`.usd*` 可混拖），纵向排开；各类整批各占一个 undo 槽
- 节点名取文件名主干，中文等非法字符自动替换为 `_`，同名自动加数字后缀
- 导入的 FBX 节点不冻结：按官方导入对话框的 Unlock 选项直接导入（官方 File > Import 默认锁定 file 节点、参数只读），落网即可编辑
- 非 `.abc`/`.fbx`/`.usd*` 文件，以及拖到参数框、视口等其他面板的行为与原生完全一致，不受影响
- 拖放钩子文件是 `scripts/externaldragdrop.py`（两行分发器），逻辑在
  `houtools/dragdrop.py`，改代码走 `Reload Modules (Dev)` 热加载，无需重启

### 视窗截图嵌入节点

右键任意节点 → `Capture Viewport to Node [HT]`：截取当前 3D 视窗，JPG 存到
`$HIP/HouTools_cfg/captures/`（文件名即节点路径），并作为网络编辑器背景图
钉在节点旁，给关键节点留一张"做出来长什么样"的速览图。

- 单帧 flipbook 拍屏：beauty pass（无网格/gizmo 覆盖层）、视口原始分辨率；
  落盘后按质量 60 重编码 JPG（约为默认档 1/4 体积）
- 背景图只存路径引用、不进 hip：工程挪动/换机打开仍有效，hip 不膨胀
- 图片锚定节点随移动跟随；节点改名后磁盘文件与背景图自动跟随重命名
  （改名撤销会原路改回）
- 重截同节点自动覆盖旧图；删除节点只清背景图条目，磁盘文件保留
  （文件名自说明，可手动清理）
- 右键 `Delete Viewport Capture [HT]`（仅带截图的节点显示）：
  一次删除背景图条目、磁盘文件与标记
- 已知局限：父级网络（geo 容器等）改名不跟随，需重截

### 粘贴边界框

网络编辑器里 Ctrl+C 复制源节点 A，右键目标节点 B（须同时带三分量 `size`
与 `t` 向量参数，如 box；grid 的 `size` 是二向量，不显示菜单）→
`Paste Bounding Box [HT]` 子菜单，把 A 的包围盒尺寸/中心贴到 B 的
`size` / `t`（`sizex/y/z ← bbox(A, ...)`、`tx/y/z ← centroid(A, ...)`）：

- **Paste Absolute Values [HT]**：求值后直接写入；B 参数已有的表达式/
  关键帧清除替换，锁定参数跳过并通过左下角 Toast 提示
- **Paste Expressions [HT]**：写入 `bbox()` / `centroid()` 表达式，A 变动
  时 B 实时跟随；A 与 B 同网络用相对路径（`../A`），跨层级用绝对路径
- 绝对值与表达式走同一套表达式函数求值，两种模式结果一致；整次操作单个
  undo 槽；源节点有 cook 错误时不写入；源与目标是同一节点时跳过

### 粘贴中心

网络编辑器里 Ctrl+C 复制源节点 A，右键目标节点 B（任意节点）→
`Paste Center [HT]` 子菜单，在 B 正下方创建 transform 节点并接管显示/
渲染输出（启用），把 B 的内容平移到 A 的中心位置（`px/y/z ← centroid(B)`、
`tx/y/z ← centroid(A) − centroid(B)`，枢轴落在 B 原中心，后续旋转/缩放
绕自身中心）：

- **Paste Absolute Values [HT]**：求值后直接写入
- **Paste Expressions [HT]**：写入 `centroid()` 链接表达式，A 或 B 变动时
  transform 实时跟随；A 与 B 同网络用相对路径（`../A`），跨层级用绝对路径
- transform 按 B 所在网络类别创建（SOP/LOP/COP；其余上下文通过左下角 Toast 提示）；
  整次操作单个 undo 槽；源或目标有 cook 错误时不创建；源与目标是同一
  节点时跳过

### Package Project

把当前工程收成"可搬走"的一包（独立窗口，进任务栏），对应渲染农场提交前的整理：

- **只收启用的节点**：bypass 掉的节点、locked HDA 内部都不扫
  （窗口扫描按钮旁标有「未启用节点将不被扫描」；扫描后的列表可用旁边的
  「重置」按钮随时清空，等同切换新工程时的自动清理）。
- **只收用户填过的路径**：`file` / `fileName` / 贴图路径这类输入参数，只要**你改过**
  （不是参数默认值）就进列表；文件不存在时标「缺失」并写进执行结果（打包时跳过，
  不复制不改写）。Houdini 自带默认值（如 `karma/hoseksolarmap.rat`）不会被列出。
  **`$HFS` / `$HH` 里你手动指定的引用也照列**（是否打进去由勾选决定）。
  仍然过滤的只有真正不是文件的：空值、节点路径、目录值、`shfs:`/`op:` 协议
  路径、`$HIP/galleries`、`$HIP/backup`。
- **filecache 缓存按真实路径整段收**：filecache 的 `file` 参数（如
  `$HIP/geo/$HIPNAME.$OS.$F.bgeo.sc`）不是实际文件，真实路径由
  `basedir` + `basename` + 版本子目录拼出来。工具按 `sopoutput` 求值拿首帧、
  glob 出整段帧，并把改写目标定为 **`basedir`**——下游用
  `chs("…/sopoutput")` 引用的节点会自动跟着走。
- **其它输出参数只收已落盘的**：`sopoutput` / `vm_picture` / `picture` /
  `outputimage` 等有文件才收；未落盘的只作「缺失」行列出，不复制不改写
  （顶部「含空输出路径」勾选已移除）。
- **表达式驱动的参数不改写**：`chs()` 链接 / 表达式 / 关键帧驱动的参数自动跳过
  ——对它写静态值等于把表达式冻成常数（同 File Cache 转绝对的拒绝语义），
  计入执行结果的跳过统计；filecache 的 `basedir` 同查（其 `file`/`basename`
  只是拼路径的片段，本就不单独收）。
- **按文件类型归入官方工程目录**：包内不再有统一 `assets/` 层，顶层直接是 Houdini
  官方 New Project 目录 `geo / hda / sim / abc / tex / render / flip / scripts / other`，
  解压后即可当工程用。`$HIP` 内素材保留相对目录（`$HIP/geo/x.bgeo.sc` →
  `geo/x.bgeo.sc`，类型与首段同名不重复前缀），包外才用展平目录
  （`D:\proj\tex` → `tex/D_proj_tex`）避免同名覆盖；帧模板 `$F4` 原样保留，现有帧整段收。
- **参数写法按包根区分**：
  - 包根 `$HIP`（默认）→ **`$HIP/<类型>/…`**（hip 就住在包目录里，`$HIP` = 包目录）；
  - 包根 `$JOB` → **`$JOB/<包名>/<类型>/…`**。
- **包根只两项：`$HIP` / `$JOB`，共用「输出目录」输入框**（2026-11-21 定稿）：
  两者都启用输入框，**留空 = 默认输出到当前工程目录**，也可手输或「浏览…」
  指定任意绝对目录 = 只改变打包产物的落点，参数写法不变。
  - `$HIP`：参数仍写 `$HIP/<类型>/…`（不带包名）；hip 另存进
    `<输出目录>/<包名>/` 后会话 `$HIP` 自动变成包目录，所以前缀无需改动，
    也不需要设置任何会话变量。确认弹窗会注明这一点。
  - `$JOB`：用户确认打包后，工具用 `hou.putenv("JOB", 目录)` 把
    **本次 Houdini 会话**的 `$JOB` 指向该目录（仅本次会话有效，取消打包不留副作用），
    参数 `$JOB/<包名>/<类型>/…` 与包根同源。
  工具**不读取、不诊断、不修改** `houdini.env` / Package `.json` / 项目根 `.env` / 进程环境变量，
  也不再弹「指定 / 确认 $JOB」的会话首次弹窗。
- **生成方式固定「另存到包目录（原工程不动）」**：另存 `<包名>/<hip>_packed.hip`；
  「覆盖当前工程」已删除。
  包名默认「工程名 + `-pack`」（如 `shot_v001-pack`，未保存工程回落 `ht_package`），
  可在窗口里改（输入会净化，Windows 禁用符、保留设备名与 `..` 被收敛，防止写出包目录之外）。
- **表格 6 列**：勾选 / 节点 / 参数 / **参数现值** / **打包后参数值** / 状态
  （类型信息并入状态列，原「原路径/目标」表头已改名）；数据列列宽可拖，
  `Ctrl+滚轮` 缩放表格字号（7–24pt，右键字号菜单已移除）。扫描期有全窗口 marquee
  等待遮罩，取消勾选实时联动待复制数/体积，切换工程自动清空上一工程的扫描结果。
- **一次 undo 可整体撤销**参数改写；复制失败只跳过相关条目、不牵连其他文件。
- **复制/zip 在后台线程执行，可暂停 / 可打断**：底部「暂停 / 中断」对扫描、
  打包、压缩都可用——「暂停」在当前工作项完成后停住，再点「继续」恢复；
  「中断」原地取消且**窗口保持打开**。扫描阶段全窗口遮罩会吞鼠标事件，
  所以遮罩上也有同款两颗按钮。关闭窗口仍会协作取消（已请求中断后不再重复
  确认）——复制停在当前文件边界（取消后不进行参数改写与保存），zip 半成品
  （`.part`）不落盘。没有真正的百分比进度条：扫描是 marquee 遮罩、复制是
  「复制 x/y」文字计数；参数改写 + 保存 hip 在主线程，这段很短、不可暂停。
- **执行结果面板**：完成 / 失败两态，逐条列出复制失败（源路径 + 原因）、
  改写失败（节点:参数 + 原因）、保存失败与跳过计数，并显示扫描统计。
- **两个打包按钮**：
  - 「打包」：复制 + 改写参数 + 另存 hip，不压缩；
  - 「打包+zip」：执行同一套打包，成功后**自动**把包目录压成
    `<包根>/<包名>.zip`（若当前 hip 不在包目录内，另附一份 hip），无需再点一次；
    确认弹窗会注明「完成后自动生成 <包名>.zip」。
  压缩在后台线程、先写 `.part` 再原子替换；打包明细
  `<包根>/<包名>/package_log.txt` 先落盘，因此也会随 zip 归档。
  打包失败或取消时不会压缩。
- **行操作**：**双击某行跳转到该节点**（网络编辑器定位并居中；跳转前自动把会话切到
  Manual 更新模式，避免 Auto Update / OnMouseUp 下跳到重节点当场重烤卡死，恢复在播放条
  手动选回）；**右键**只有两项——「跳转到节点」「在资源管理器中打开原路径」
  （Shell API 定位并选中文件，序列取第一帧）。

### HDR Library

HDR 环境贴图库浏览器（独立窗口，进任务栏）。库按"总目录 / 一级分类子文件夹"组织，
第一级子文件夹即分类，左侧栏切换 全部 / ★ 收藏 / 各分类（侧栏右键可新建/打开分类文件夹，
空分类也列出，嵌套子文件夹归入第一级）。

- **库目录**：窗口内"更换目录"指定——**无默认目录，必须显式设置**（HDR 库动辄数 GB；
  未配置时顶部路径为空、列表空置，文件对话框起始位置建议配置目录同级的 `HouTools/hdri`）；
  目录、缩略图大小、全局置顶、收藏都存配置目录的 `hdr_library.json`（随机器各自保存）
- **缩略图**：后台线程池调 Houdini 自带 `$HFS/bin/hoiiotool` 按需生成（无需安装），
  缓存在库目录 `.thumb_cache/`；窗口显示时自动扫描补缺失缩略图（可暂停/停止）。
  打开秒开：扫描结果落本地快照，下次打开先比对目录修改时间——库没动就直接出网格
  不重扫，库有增删才重扫跟上；HDR 被同名覆盖更新时用「刷新」按钮强制重扫兜底
- **贴图**：选中一个或多个灯光后**双击缩略图**，把 HDR 路径批量写入灯光环境贴图参数——
  支持 OBJ `envlight`（Karma，自动关 skymap 程序化天空）、RenderMan dome 灯、
  LOP `domelight` 全家族（Solaris）；其余灯型在状态栏给出友好提示；
  赋值成功/失败有状态栏闪烁反馈，同一贴图 1.2 秒内的重复赋值自动去重（防双击连发重复写参）
- **右键缩略图**：收藏 / 复制路径 / 打开所在文件夹；收藏项缩略图右上角带角标并计入侧栏计数
- 窗口可全局置顶；大小滑条决定缩略图尺寸，网格固定尺寸不随面板宽拉伸，面板宽窄只改变每列数量

### Recipe Library

Houdini 22 官方 recipes 资产库面板（独立窗口，进任务栏）。**只加载用户库**：在「设置 ▸ 库目录」
配置若干文件夹（递归扫描 `.hda`），出厂库 / Labs / 其他偏好目录一律不显示；库启动时自动安装，
Tab 菜单里的 session tool 从会话开始可用。recipe 的创建走 Houdini 官方保存流程，面板纯展示。

- **浏览**：卡片网格显示缩略图、标签、版本、节点数，卡片支持自定义主题色与收藏角标；
  标签可自定义颜色（侧栏、卡片、预览三处生效）；树形侧栏按 全部 / 收藏 / 代码块 /
  节点参数 / 子菜单 / 标签 / 网络层级 过滤（代码块、节点参数两行恒显，空段计 0）；
  侧栏顶部 工具 / 代码块 / 参数 三个显示开关控制对应类型卡片的显隐
  （全局过滤所有分组视图，状态记忆、默认全开）；搜索框支持 `#` 前缀只搜标签、多词 AND
  匹配；预览缩略图右键可设置/截取/清除缩略图，点击放大查看（滚轮缩放、中键平移）
- **版本过滤**：「设置 ▸ 显示」开关（默认开）——不显示保存版本高于当前 Houdini 的 recipe
  （只比大版本段，如 H22 的 recipe 在 H21 隐藏；高版本可能引用低版本不存在的节点）；
  取消勾选则全部显示，来自更高版本的卡片左上角带感叹号角标提醒（应用层不做拦截，
  高版本 recipe 未必不可用，取决于节点是否被动过）
- **代码块**：VEX / Python 代码片段卡片，一卡一文件存配置目录的 `vex_python_lib/`
  （`vex/*.h`、`python/*.py`，文件即数据源），卡片缩略图即代码高亮渲染、第二行显示
  代码行数；空白网格区右键「新建代码块」创建；卡片右键可设标签（与 recipe 卡片同套
  标签/颜色体系）；双击卡片把代码追加到全部选中节点的代码参数
  （VEX→snippet、Python→python）；拖入 VEX/Python 编辑框即插入到光标处
  （自动修复内建编辑器的多行显示），拖到网络编辑器 = 落点并入代码节点，
  空白处创建对应节点并填码；语言不匹配的拖入自动拒绝（编辑器通路在拖放层
  拦截、写入不执行，网络通路不并入也不凭空创建异语言节点）；搜索含代码全文
- **应用**：双击卡片 = 官方工具架体验（参数照抄，视角不拉远），拖拽到网络 = 在落点对齐创建；
  应用前做网络层级匹配检查（如 SOP recipe 进 LOP 网络会通过项目统一的左下角 Toast
  给出中文提示）；拖拽过程不显示面板内文字通知，也不发 Toast，布局保持不变；
  应用成功发绿色 Toast、失败发红色 Toast；同一配方 1.2 秒内的重复应用自动去重（防双击/拖拽连发
  重复创建，失败不占去重窗口、可立即重试）
- **元数据**：自定义显示名（支持中文）、标签（可自定义颜色）、颜色、收藏存
  配置目录的 `recipelib.json`，缩略图存配置目录 `recipe_thumbs/`（相对路径存储，配置目录挪动不失效）；
  无文档时预览回退官方备注，文档/备注区右键「编辑文档」
- **文档**：每条 recipe 可配 Markdown 文档（存配置目录 `recipe_docs/`），确认/取消模式编辑，
  编辑器回车自动延续列表/勾选框/引用（Obsidian 式）；渲染支持 GIF 动图与视频播放、
  图片可带尺寸参数、`<br>` 换行（超大 GIF 自动降级为静态首帧，防全帧缓存耗尽内存）；中键点击文档区弹出独立详情面板（可钉住/拖拽/缩放/最大化）
- **数据交换**：「设置 ▸ 数据」导出/导入 zip 交换包（元数据 + 缩略图 + 文档 + HDA + 代码块），
  打包带走、分享；导入按内部名合并，与本地同名定义的 HDA 整文件跳过

## 新增一个工具

1. 新建 `python3.13libs/houtools/tools/<tool_id>.py`，暴露 `run()` 入口；
2. 在两份菜单 XML 里各加一个 `scriptItem`（`MainMenuCommon.xml` 顶部菜单 /
   `NetworkViewMenu.xml` 网络编辑器菜单，按需取舍，惯例两份都加），
   `scriptCode` 只写两行薄分发器：

```xml
<scriptItem id="houtools.<tool_id>">
  <label>Tool Label</label>
  <scriptCode><![CDATA[
import houtools.dev.dispatcher as _houtools_dispatcher
_houtools_dispatcher.run("<tool_id>")
  ]]></scriptCode>
</scriptItem>
```

3. 重启 Houdini 让菜单项出现（仅此一次），之后该工具的代码迭代全部走热加载；
4. 同步文档：更新本 README 的「工具列表」与「结构」、`docs/index.html` 的对应章节、
   左侧栏目录与轮播卡（窗口类优先用 `tests/gen_about_shots.py` 生成真实截图，否则 880×320 内联 SVG、
   色值取 theme.TOKENS）、`AGENTS.md` 的 Where to Look 表；
   菜单新增 `scriptItem` 时还要在
   `tests/test_about_sync.py` 的 `MENU_ITEM_TO_SECTION` 登记（页面专有章节登记
   `PAGE_ONLY_SECTIONS`）。右栏小节导航由正文 `h3[id]` 运行时派生，不要手写第三份清单。
   改完跑 `python tests/test_about_sync.py` 与 `python tests/test_theme_tokens.py`。

## 约定

- **窗口**：所有 PySide6 顶层窗口必须经 `houtools.ui.window_manager.open_window(tool_id, factory)`
  创建（单例 + 登记），否则 Reload 无法自动关闭旧窗口，会残留旧代码引用。
- **任务栏常驻**：独立工具窗口（Video to Sequence / HDR Library / Recipe Library /
  Package Project）构造时调 `houtools.ui.taskbar.apply_appwindow_flags(self)`；不要用进程级 AppUserModelID
  （会连 Houdini 主窗的任务栏分组一起改）。
- **日志**：`from houtools.core.log import get_logger`，`get_logger("tools.xxx")`。
- **设置**：`houtools.core.settings.JsonStore("xxx.json", defaults={...})`，存到配置目录
  （默认 `Documents\HouTools\settings`，`core/constants.py` 解析，见「配置目录」一节）。
- **线程**：QThread + Signal；回改 Houdini 的调用经 `hdefereval.executeDeferred` 派发主线程。
- **`import hou` 只放函数内**（或 try/except 包裹）：保证模块在 Houdini 外可导入，
  无头冒烟测试依赖这一点。
- **菜单栏标签一律英文/ASCII**：H22 菜单栏对中文字符渲染不可靠；工具窗口内部的中文 UI 不受影响。
- **二进制不入库**：`*.exe` 已被 `.gitignore` 排除。
- **三处文档同步**：功能、入口、键位、命令或配置变更后，同时更新本 README（用法与结构）、
  `docs/index.html`（About 离线手册章节）与 `AGENTS.md`（机制/坑表指针/命令）；版本号只改
  `python3.13libs/houtools/__init__.py`（无 `v`）与 index.html 里全部 `vX.Y.Z`（顶栏/首屏/
  页脚共 3 处）。改完跑 `python tests/test_about_sync.py`（校验版本/锚点/菜单覆盖/资源/
  离线与无障碍）；发版走 `.agents/skills/houtools-release`（`$houtools-release vX.Y.Z`）。

## 测试

```
"<安装盘>:\Program Files\Side Effects Software\Houdini <版本>\python313\python.exe" tests/smoke_test.py
```

（按本机 Houdini 安装位置调整路径，须用 Houdini 自带的 Python 3.13。）
无头验证菜单 XML、全包导入、`reload_all()`、各窗口实例化（Automation / 视频转序列图 /
HDR Library / Recipe Library / Package Project / 设置窗口）、拖放导入的 .abc/.fbx/.usd* 过滤
与节点名清洗、打包路径与 6 列表格、Automation 改动即存与路径跟随改名、热键事务、
对话框主题、Toast 槽位、qtcompat 重包、settings 解析链与版本过滤等。

文档与视觉另有独立检查（前两条任意 Python 可跑；其余三条把 `python` 换成上面的 Houdini 自带解释器）：

```
python tests/test_theme_tokens.py          # token lint + 对比度
python tests/test_about_sync.py            # About 页版本/锚点/菜单覆盖/资源/离线与无障碍同步断言
python tests/test_fonts.py                 # 字体角色 / 逐控件 stamping / ChildAdded enforcer
python tests/gen_about_shots.py            # 离屏重生成 4 张 About 截图（hdr.png 固定保留）
python tests/gen_brand_assets.py           # 离屏重生成 docs/brand/ 字标（README 头图为固定资产，不生成）
```

## 结构

```
HouTools/
├── MainMenuCommon.xml             # 顶部菜单（Houdini 规定文件名）
├── NetworkViewMenu.xml            # 网络编辑器面板菜单栏（HouTools 顶层菜单，注入机制同上）
├── OPmenu.xml                     # 节点右键菜单（自有条目带 [HT] 后缀）
├── HouTools.json                # 包清单副本（生效的一份在 packages/ 下；env 含 HOUTOOLS_SETTINGS_DIR / HOUTOOLS_FFMPEG）
├── scripts/externaldragdrop.py  # 官方拖放钩子分发器（拖 .abc/.fbx/.usd* 导入，逻辑在 houtools/dragdrop.py）
├── docs/                         # 离线使用手册（About HouTools 菜单用默认浏览器打开，零外部网络资源）
│   ├── index.html                # 手册页面（资源全部内联或本地；右栏小节导航由正文 h3 派生）
│   ├── brand.md                  # 品牌手册
│   ├── assets/                   # hero.jpg（AI 主视觉）+ donate.png（赞赏码）
│   ├── brand/                    # README 头图（1600×600 固定资产 + SVG 源稿）+ 字标（gen_brand_assets.py 生成）
│   ├── fonts/                    # 离线字体文件
│   └── about_shots/              # 窗口截图（4 张离屏生成 + hdr.png 用户精修图固定保留）
├── python_panels/                  # Python Panel 界面定义：Automation.pypanel / Home.pypanel
├── python3.11libs/               # H21 (Python 3.11) 入口壳：uiready 转发 + __path__ 扩展，真身唯一在 python3.13libs
├── python3.13libs/
│   ├── uiready.py                 # UI 启动钩子：装默认键位 + 启动即装 recipe 库 + Automation 路径跟随（bootstrap）
│   └── houtools/
│       ├── dev/                   # 热加载框架（reloader / dispatcher，不参与重载）
│       ├── core/                  # 路径常量 / 日志 / JSON 设置 / 默认热键
│       ├── ui/                    # theme / qss / components / fonts / qtcompat + window_manager / taskbar
│       │                          # + dialogs / notify / reveal / networknav / sidebar / badge / status_flash
│       ├── automation/            # Automation（任务类型/持久化/执行引擎/路径跟随/样式/窗口 + 应用级设置 JsonStore/跨应用执行逻辑/子实例启动脚本）
│       ├── home/                  # Home 控制台主页（侧边栏导航 + 工具页面路由 + 工具图谱卡片，Python Panel 界面）
│       ├── dragdrop.py            # 外部拖放导入 .abc / .fbx / .usd*
│       ├── videoseq/              # 视频转序列图（ffmpeg 查找 + 窗口）
│       ├── hdrlight/              # HDR Library（HDR 库浏览 + 缩略图 + 灯光赋值）
│       ├── recipelib/             # Recipe Library（资产库浏览/元数据/文档/数据导入导出/缩略图裁剪）
│       ├── package/               # Package Project（引用扫描 + 按类型归入官方工程目录 + 改相对路径 + zip + package_log.txt）
│       ├── icons/                 # UI 图标（SVG）
│       ├── fonts/                 # 字体文件
│       └── tools/                 # 工具入口（<tool_id>.py 暴露 run()）
├── dev-notes/                    # 各功能实现细节与坑表（改对应模块前必读，不入发行包）
├── tests/
│   ├── smoke_test.py             # 无头回归（菜单/导入/窗口实例化/行为断言）
│   ├── test_theme_tokens.py      # token lint + 对比度
│   ├── test_about_sync.py        # About 页版本/锚点/菜单覆盖/资源/离线与无障碍同步断言
│   ├── test_fonts.py             # 字体角色 / 逐控件 stamping / ChildAdded enforcer
│   ├── gen_about_shots.py        # 离屏重生成 3 张 About 截图（hdr.png 不重生成）
│   └── gen_brand_assets.py       # 离屏重生成 docs/brand/ 字标（README 头图与徽章不由脚本生成）
└── .agents/skills/houtools-release/  # 发版流程（版本号 / 文档同步 / 截图 / zip / gitcode 发行版）
```

配置目录（默认 `Documents\HouTools\settings`，不在仓库内；开发机旧版在插件根 `settings/`，
可自行迁移）：

```
settings/
├── Automation_Config.json     # Automation 应用级配置：dw_exe_path + apps（缺失时自动补建）
├── hotkeys.json               # HouTools Settings 自定义键位
├── hdr_library.json           # HDR Library 的库目录/缩略图大小/收藏
├── hdr_scan_index.json        # HDR 扫描快照（可再生缓存，库未改动时打开免重扫）
├── recipelib.json             # Recipe Library 的库目录与元数据（标签/收藏/颜色/显示名）
├── recipe_thumbs/             # Recipe Library 缩略图
├── recipe_docs/               # Recipe Library Markdown 文档
└── vex_python_lib/            # Recipe Library 代码块（vex/*.h、python/*.py，一卡一文件）
```

## 许可

本项目以 [GPL-3.0](LICENSE) 协议开源，Copyright (c) 2026 mahx_vfx。
任何基于本项目的二次分发须同样以 GPL-3.0 开源并保留版权声明。

> 本项目为个人开发的第三方工具，与 SideFX 无关、非官方产品；Houdini 及相关商标归
> SideFX Software 所有。运行本项目需要使用者自行持有合法的 Houdini 授权。
