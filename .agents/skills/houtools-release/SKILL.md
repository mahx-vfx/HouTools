---
name: houtools-release
description: HouTools 发版流程（版本号更新、README/About 手册同步、截图重生成、提交打标签推送、打包 HouTools.zip 到系统下载文件夹、自动创建 gitcode 发行版并上传附件、产出发行说明）。当用户要求打包发布、发新版本、创建发行版/release、更新版本号、打 git 标签、打 zip 包或写发行说明时使用——即使用户只要了其中一步（如仅打包、仅改版本号、仅要发行说明、仅上传发行附件）。版本号从调用参数读取（如 $houtools-release vX.Y.Z）；参数缺版本号时先弹选项卡向用户要，不得自行猜测。
---

# HouTools 发版流程

调用方式：`$houtools-release vX.Y.Z`——版本号取自调用参数（如 `vX.Y.Z`）。
对外一律带 `v` 前缀，代码内不带。

## 硬约束：版本号必须先确定，否则流程不得开始

- 参数带了版本号 → 直接采用，进入下方流程。
- 参数没带版本号（如只写了 `$houtools-release`）→ **禁止猜测或默认版本号，
  不得执行任何后续步骤**，必须先用 AskUserQuestion 弹选项卡让用户定版本：
  1. 先 `git describe --tags --abbrev=0` 取最新 tag（仓库还没有 tag 时从 v0.1.0 起步）；
  2. 推荐版本 = 最新 tag 次版本号 +1（如最新 v1.4.0 → 推荐 v1.5.0），作为选项卡
     第一个选项并在 label 标注「推荐」；再列补丁位（v1.4.1）与大版本（v2.0.0）两个备选；
  3. 用户要自定义版本号时，走选项卡自带的「Other」自由输入。
- 用户选定/输入之前，不读文件、不跑命令（取最新 tag 除外）。

## 机器无关：一切路径动态解析，禁止写死

换机器（安装盘符、Houdini 小版本、用户目录）都会变，本 skill 及手敲命令一律不含绝对路径：

- **Houdini 自带 python**：每条命令内联解析（shell 状态不跨调用存续）：
  `"$(bash .agents/skills/houtools-release/scripts/find_houdini_python.sh)" <脚本>`
  解析脚本按 `$HFS` → 各盘符 `Program Files/Side Effects Software/Houdini 22.*`
  （取最高版本）探测；失败时如实报告并请用户确认安装位置，禁止硬编码盘符或版本号。
- **gitcode 的 owner/repo**：从 `git remote get-url origin` 解析——SSH 形态
  `git@gitcode.com:<owner>/<repo>.git`、https 形态 `.../gitcode.com/<owner>/<repo>.git`，
  取 `.git` 前的 `<owner>/<repo>` 两段（本仓库当前为 `mahx-vfx`/`HouTools`）。
- **gitcode 访问令牌**（第 6 步 create_release.py 用）：按顺序读取
  ① 配置文件 `~/.gitcode_api_token`（单行纯文本；兼容 UTF-8-sig/UTF-16，
  PowerShell 重定向写出也能读）② 注册表用户环境变量 `GITCODE_TOKEN`
  （HKCU\Environment 持久值，setx 后即时生效）——脚本故意不读进程环境快照
  （那是启动时的一次性拷贝，可能过时；手法同 zhuque-ai-detector 的 key 处理）。
  未配置或 401/403 时按脚本输出引导用户更新令牌
  （https://gitcode.com/setting/token-classic，需授予仓库 releases 相关权限）。
- **系统下载文件夹**：用户目录可能被重定向（Documents、Downloads 不一定在 C: 默认位置）——一律走 pack_zip.py 内置的 SHGetKnownFolderPath 解析，
  勿假设 `C:\Users\<名>\Downloads`。

## 流程步骤

按以下步骤顺序执行；用户只要了其中一部分时只做对应步骤，但保持顺序语义
（如打包前版本号必须已更新——打包脚本会断言）。

## 1. 更新版本号（改完 grep 验证）

| 位置 | 写法 |
|------|------|
| `python3.13libs/houtools/__init__.py` | `__version__ = "X.Y.Z"`（无 v） |
| `docs/index.html` 头部横幅 | `<h1>…<span class="v">vX.Y.Z</span></h1>`（带 v） |
| `docs/index.html` 页脚 GPL 行 | `…wordmark-sm… vX.Y.Z · <a href=…>GPL-3.0</a>`（带 v） |

（「仅两处」系旧版描述——页脚第三处由 `test_about_sync.check_version` 兜底
拦截，漏改必挂。）

改完用旧版本号 grep 确认无残留。**只查两个目标文件**——全仓库 grep 会
命中 skill 自带文件的示例版本（create_release.py docstring 的 v1.6.0、
本文件的 v1.4.0 举例、dev-notes 历史记录），全是噪音：
`grep -nE "v?旧版本号" python3.13libs/houtools/__init__.py docs/index.html`

## 2. 文档同步（自上一个 tag 以来的改动决定改什么）

- `git describe --tags --abbrev=0` 取上一版 tag，`git log <tag>..HEAD --oneline` 列出改动。
- 新增用户可见功能 → **README.md 只写简短功能概览**（工具列表一行/一段），完整操作步骤、
  参数与边界条件写入 docs/index.html（工具目录 nav + section 小节；网络编辑器类功能加
  轮播 SVG 示意卡——离屏截不了网络编辑器，参照现有 slide 风格：880×320、#241d1c 底、
  标题栏三色点、#2d2d2d 网格线、左下角操作提示文字）。两处不重复维护大段相同内容。
- 工具窗口 UI 有改动 → 用 Houdini 自带 python 重生成七张离屏截图（home /
  videoseq / recipe / package / rules / batch / automation；offscreen，脚本
  自带打桩演示数据，改的是哪个
  窗口就全量重跑）；`docs/about_shots/hdr.png` 是用户提供的
  固定资产，只校验在位、不重生成——**对应窗口 UI 有改动时不得照旧发版**：
  curated 图不会自动重生成，照字面流程会带旧图上线（实例：2026-12-13
  Automation 加无头模式下拉后 automation.png 过时，2026-12-14 已把该图
  改为离屏生成）。届时提醒用户在真机
  截新图替换同名文件（尺寸可非标准，轮播 contain 兜底）：
  `"$(bash .agents/skills/houtools-release/scripts/find_houdini_python.sh)" tests/gen_about_shots.py`
- **AGENTS.md 只在项目目录结构、核心源码入口、专项笔记入口或重要测试入口发生结构性变化时更新**；普通功能迭代不改。
- 文档/页面改动后跑 `python tests/test_about_sync.py`；改主题 token 时再跑 `python tests/test_theme_tokens.py`。
- 跑无头回归，必须全绿再继续：
  `"$(bash .agents/skills/houtools-release/scripts/find_houdini_python.sh)" tests/smoke_test.py`

## 3. 提交 + 推送 main

提交拆两个（与仓库历史一致）：docs 改动一个 commit（`docs: ...`），版本号一个
（`chore: 更新版本号至X.Y.Z`），推送 main：`git push origin main`。

附注标签不在这一步创建——第 6 步经用户确认发行说明后才创建。

## 4. 打包 HouTools.zip（文件名硬性要求）

用本 skill 附带的脚本（清单/排除/验证都在脚本里，勿手搓命令）：

```
"$(bash .agents/skills/houtools-release/scripts/find_houdini_python.sh)" .agents/skills/houtools-release/scripts/pack_zip.py vX.Y.Z   # 使用用户传入的版本号
```

脚本行为与原因：

- 只打运行必需文件：README.md（进包，供用户对照安装/用法）+ LICENSE（GPL 第 4 条
  要求随副本分发许可证文本；README 的 GPL-3.0 链接在 zip 安装里也才能点开）+
  四份菜单 XML（`MainMenuCommon.xml` / `NetworkViewMenu.xml` / `OPmenu.xml` /
  `MainMenuMPlay.xml`）+ `python3.11libs/`（H21 入口壳，与真身同级随包分发）+
  `python3.13libs/` + `python_panels/` + `scripts/` + `docs/`（About 页面用）；
  排除 tests、AGENTS.md、settings/、`__pycache__`。
- zip 顶层恰好两项：`HouTools.json`（包清单，顶层）+ `HouTools/` 文件夹
  （其余全部文件都在里面）。整个 zip 直接解压进 `Documents/houdiniXX.X/packages/`
  即完成安装——清单引用 `$HOUDINI_PACKAGE_PATH/HouTools`，清单与包目录一次落位，
  与 `HouTools.json` 的路径配置一致。
- 输出到**系统真实下载文件夹**。用户目录可能被重定向（Documents、Downloads 不一定在
  C: 默认位置）——脚本经 SHGetKnownFolderPath 解析，勿假设
  `C:\Users\<名>\Downloads`。
- 用 Python zipfile 打包，条目名保证正斜杠；勿用 PowerShell 5.1 的
  Compress-Archive（条目名写反斜杠，部分解压工具打不开）。
- 自带验证：zip 完整性、`v<版本号>` 已带入 index.html、`__init__.py` 版本已更新、
  无缓存/开发文件混入。dry-run 加 `--out <路径>`，避免覆盖真包。

## 5. 读上一版发行信息（gitcode MCP）

调 `mcp__gitcode__list_tags`，owner/repo 从 `git remote get-url origin` 解析
（见「机器无关」节）。MCP 没有
release 端点——**附注 tag 的 message 就是上一版发行说明**，列表最新一条即上一版；
可对照本地 `git tag -l -n99 <上一版tag>` 核实。

## 6. 确认发行说明 → 打附注标签推送 → 创建发行版并上传附件

按模板产出发行说明，放进 markdown 代码块展示后，**必须停下弹选项卡
（AskUserQuestion）等用户确认，不得未经确认直接发布**。弹卡要点：

- 问题 header 用「发行说明」；选项一「可以」→ 按此文本直接发布。
- 选项二「用户输入」→ 用户要改措辞：按其补充的修改意见修订发行说明
  （用户也可直接走选项卡自带的自由输入 Other 填意见，等效且少一步）。

用户确认（或按意见修订完）后，把定稿文本写临时文件，创建附注标签（附注 =
发行说明，单一来源）并与 main 一起推送：

```
git tag -a vX.Y.Z -F <定稿文本文件>
git push origin main vX.Y.Z
```

模板（与 tag 附注一致）：

```markdown
HouTools vX.Y.Z

<一句话概括本版主题>。

- <模块/工具>: <要点>；<要点>
```

要点从第 2 步 `git log <tag>..HEAD` 的提交提炼，用用户视角措辞（功能效果而非
实现细节），3~6 条；首行概括 + 空行 + 条目列表的骨架不可变。

定稿 tag 推送到远端后，用 skill 附带脚本创建发行版并上传附件
（脚本已实测跑通，取代早期"MCP 无 release 端点、用户自行在网页创建"的流程）：

```
"$(bash .agents/skills/houtools-release/scripts/find_houdini_python.sh)" .agents/skills/houtools-release/scripts/create_release.py vX.Y.Z
```

脚本行为与原因（细节见脚本 docstring，勿手搓 curl 复刻）：

- **零参数即完整流程**：发行说明默认读本地附注 tag 的 message
  （`git tag -l --format=%(contents)`，第 6 步确认后已写入），附件默认取下载文件夹
  的 HouTools.zip（SHGetKnownFolderPath 解析，与 pack_zip.py 同源；缺文件先跑
  第 4 步）；`--notes <文件>` / `--zip <路径>` / `--root <仓库>` 可覆盖。
  owner/repo 从 `git remote get-url origin` 解析（见「机器无关」节）。
- **流程**：校验令牌 → 查重（已有发行版不重建；body 为空才 PATCH 补写发行
  说明，非空但不一致视为用户手改、保留原样）→ POST 创建（tag 已推送到远端，
  无需 target_commitish）→ 取 OBS 临时签名地址 → PUT 上传 zip（**此步不带**
  gitcode 令牌、**不跟随重定向**、返回的 headers 原样透传一个不能少——
  `x-obs-callback` 是 OBS 上传完成后回调 gitcode 把附件挂到发行版的关键）→
  轮询确认 assets 出现 HouTools.zip（OBS 回调有几秒延迟）。OBS 签名地址
  有效期短，脚本拿到立即用；手工复刻同样不要"先取地址稍后传"。
- **幂等**：重复运行安全——已存在的发行版不重建、已上传的附件不重传。
- 汇报成功时给发行页 URL（`https://gitcode.com/<owner>/<repo>/releases/vX.Y.Z`；
  注意 gitcode 网页路径没有 GitHub 风格的 `/tag/` 段）；
  assets 里 `vX.Y.Z.zip/.tar.gz/.tar.bz2/.tar` 是平台按 tag 自动生成的源码
  归档，不是上传的附件，汇报时不必当作异常。
- **令牌安全**：令牌是明文落盘的密钥；若用户在对话里明文发过令牌，跑完提醒
  到 https://gitcode.com/setting/token-classic 吊销轮换，并同步更新
  `~/.gitcode_api_token`。
