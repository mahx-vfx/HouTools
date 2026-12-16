![HouTools 品牌头图](docs/brand/houtools-banner.png?v=5)

![Houdini 21/22](https://img.shields.io/badge/Houdini-21.0%20%7C%2022.0-FF4747?logo=sidefx&logoColor=white) ![Python 3.11/3.13](https://img.shields.io/badge/Python-3.11%20%7C%203.13-3776AB?logo=python&logoColor=white) ![PySide6](https://img.shields.io/badge/PySide6-6.8.3-41CD52?logo=qt&logoColor=white) ![Platform Windows](https://img.shields.io/badge/Platform-Windows-0078D6?logo=windows11&logoColor=white) ![License GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue?logo=gnu&logoColor=white)

Houdini 21/22 插件工具集——一份代码两版通用（21.0 走 Python 3.11 入口壳，22.0 走 Python 3.13），开发期支持**手动热加载**：多数工具、核心与 UI 代码修改后无需重启 Houdini。

> 仅支持 Windows：Automation 的窗口置顶用 Win32 API，部分工具的"打开所在文件夹"依赖 explorer。

**项目仓库：** [GitCode 主仓库](https://gitcode.com/mahx-vfx/HouTools)（唯一维护源） · [GitHub 同步镜像](https://github.com/mahx-vfx/HouTools)

## 界面

| Home | Automation |
|---|---|
| ![Home](docs/about_shots/home.png) | ![Automation](docs/about_shots/automation.png) |
| **Video to Sequence** | **HDR Library** |
| ![Video to Sequence](docs/about_shots/videoseq.png) | ![HDR Library](docs/about_shots/hdr.png) |
| **Recipe Library** | **Pack Project** |
| ![Recipe Library](docs/about_shots/recipe.png) | ![Pack Project](docs/about_shots/package.png) |
| **Pack Rules** | **Pack Batch** |
| ![Pack Rules](docs/about_shots/rules.png) | ![Pack Batch](docs/about_shots/batch.png) |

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

改代码后点 `Reload Modules (Dev)` 并重开工具窗口即可验证。该功能仅开发环境可用：插件目录带 `.git`，或在用户配置目录的 `houdini.env` 设 `HOUTOOLS_DEV=1`；发行版安装点击只提示。Automation 引擎运行中 Reload 会让剩余任务误判为未知类型，请在空闲时操作。完整开发规则见仓库根 `AGENTS.md`。

## 工具列表

| 工具 | 入口 | 简介 |
|---|---|---|
| Home | 顶部菜单 / 面板栏 `+` | 控制台主页：工具导航、最近使用、工程状态与节点快捷操作提示。 |
| Automation | 顶部菜单（Python Panel） | 批量执行节点点击、Flipbook、Webhook、打开 DW 与跨应用任务。 |
| Reset Viewport Camera | 主菜单 / 网络编辑器菜单 | 修复 H22 视口相机下拉列表丢失；临时选中相机后自动还原。 |
| Paste as Object Merge | 网络编辑器菜单 / `Ctrl+Shift+V` | 按目标网络与源节点类型创建引用节点。 |
| Copy Output Path | 网络编辑器菜单 / `Ctrl+Shift+C` | 复制选中节点输出文件所在文件夹。 |
| File Cache Paths to Absolute | 网络编辑器菜单 | 当前层级 File Cache 三个路径参数转绝对，帧变量 `$F` 保留。 |
| Drag & Drop Import | 网络编辑器拖放 | 拖入 `.abc` / `.fbx` / `.usd*` 即创建导入节点。 |
| Capture Viewport to Node | 节点右键 | 视窗截图嵌入网络背景图，随节点移动/改名。 |
| Open Cache Folder | 节点右键 | 打开带输出路径参数节点的输出目录（与 Copy Output Path 同规则）。 |
| Paste Bounding Box | 节点右键 | 把源节点包围盒尺寸/中心贴到目标的 `size` / `t`。 |
| Paste Center | 节点右键 | 在目标下方创建 transform，对齐源节点中心。 |
| Video to Sequence | 主菜单 | 视频/静帧序列转 JPG 序列，可写相机背景。 |
| Sequence to MP4 (MPlay) | MPlay 菜单 | MPlay 当前序列（含拍屏/渲染的内存序列）转 H.264 MP4；帧范围/分辨率/输出目录可调，版本化输出；读不到工程路径时面板警示。 |
| Pack Project | 主菜单 / 网络编辑器菜单 | 打包工程依赖、改相对路径、另存并压缩 zip，完成后自动打开包目录；可输出扫描报告（丢失 / 包含两段）。 |
| Pack Rules | 主菜单 | 资产打包规则：筛选规则（哪些资产进包）+ 行为规则（命中资产带多少帧，如序列帧只带 1001）+ 固定样本模拟验证；方案存为可另存的 JSON。 |
| Pack Batch | 主菜单 | 批量工程打包：按方案逐个打开 HIP、扫描真实依赖、打包并出报告；单个 hython 子进程循环，失败记录并继续；勾选队列 + 搜索过滤 + 整体进度条 + 工程边界暂停/继续 + 失败详情；工程发现面板按文件系统元数据筛选 HIP（不打开工程），筛选规则可存为方案（Discovery_Profiles/）。 |
| HDR Library | 主菜单 | HDR 环境贴图浏览与双击赋灯。 |
| Recipe Library | 主菜单 | recipes / HDA / 代码块 / 文档资产库，拖拽或双击应用。 |
| HouTools Settings | 主菜单 | 配置目录、快捷键、Automation 版本与外观主题。 |
| About HouTools | 主菜单 | 在浏览器打开离线使用手册。 |

## 使用手册

完整的功能说明、操作步骤、参数与边界条件见[在线使用手册](https://mahx-vfx.github.io/HouTools/)，也可从菜单 `HouTools → About HouTools` 打开（离线可用，零外部网络资源）。README 只保留功能概览与安装/配置入口。

## 开发与贡献

开发期热加载与发行版闸门见上。新增工具步骤、目录职责、全局架构/线程/配置/UI 约定与文档治理见仓库根 **AGENTS.md**；模块级机制与坑表在 `dev-notes/`（二者均不随发行包分发）。品牌视觉规范见 `docs/brand.md`。

## 测试

```bash
# 无头回归：菜单 XML / 全包导入 / reload / 窗口实例化 / 模块行为
"<Houdini 安装目录>/python313/python.exe" tests/smoke_test.py

# 视觉与文档同步检查（前两条任意 Python 可跑）
python tests/test_theme_tokens.py
python tests/test_about_sync.py
"<Houdini 安装目录>/python313/python.exe" tests/test_fonts.py
```

`smoke_test.py` 需使用 Houdini 自带的 Python 3.13；测试中的 Houdini 安装路径按本机调整。

## 许可

本项目以 [GPL-3.0](LICENSE) 协议开源，Copyright (c) 2026 mahx-vfx。
任何基于本项目的二次分发须同样以 GPL-3.0 开源并保留版权声明。

> 本项目为个人开发的第三方工具，与 SideFX 无关、非官方产品；Houdini 及相关商标归
> SideFX Software 所有。运行本项目需要使用者自行持有合法的 Houdini 授权。
