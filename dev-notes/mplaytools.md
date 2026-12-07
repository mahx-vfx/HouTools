# MPlay 专用工具集（MainMenuMPlay.xml / houtools/mplaytools/）

适用：插件根 `MainMenuMPlay.xml`、`python3.13libs/houtools/mplaytools/`。
这是**独立于 Houdini 主程序工具链**的第二套工具集，不复用
`houtools.tools.*`（那些依赖 .hip 场景、节点树、`hou.ui.paneTab*`）。

## 定位与边界

- 需求是「新增一个专门针对 MPlay 的工具集」，**不是把整个 HouTools 搬进
  MPlay**。菜单是独立顶层 `HouTools`（2026-11 约定，旧名
  `MPlay Tools` 已弃用；id 仍为 `houtools_mplay_tools_menu`），
  `insertBefore>windows_menu`——官方 `MainMenuMPlay.xml` 只有
  `file_menu / view_menu / render_menu / anim_menu / image_menu /
  windows_menu` 六个顶层 id，**没有 help_menu**，照抄主菜单的
  `insertBefore>help_menu` 会落到菜单栏末尾。
- 机制：官方 `Customize menus` 文档把 `MainMenuMPlay.xml` 列为主菜单文件，
  与 `MainMenuCommon.xml` 同一套 `<mainMenu><menuBar><subMenu>` schema；
  `HOUDINI_MENU_PATH` 默认 = `HOUDINI_PATH`（本机 `hconfig` 显示未单独
  定义），所以文件放插件根目录即可，`HouTools.json` 无需改动。
- 社区实证：`jamesrobinsonvfx/mplay_batch` 只放同名 overlay 就加出了
  「Batch」顶层菜单，`scriptItem/scriptCode` 里 `import hou` 可用，
  `kwargs["toolname"]` 区分条目。
- **坑（实机反馈修正）：MPlay 不会把 `HOUDINI_PATH/pythonX.Ylibs`
  加进 `sys.path`**，菜单点击实测报
  `ModuleNotFoundError: No module named 'houtools'`。
  `hython`（非 GUI）会自动扫描、`pythonrc.py` 也不在 MPlay 启动期执行
  （自制探针验证），**不能拿 hython 推断 MPlay**；老插件 mplay_batch
  显式追加 PYTHONPATH 是它的做法，不是本插件的必需项。
- **修复（唯一机制）：菜单脚本自举**：`hou.findFiles("MainMenuMPlay.xml")`
  反查插件根目录 → 按当前 Python 版本取 `pythonX.Ylibs`，不存在时
  回退 `python3.13libs` → `sys.path.insert(0, ...)`。
  `hou.findFiles` 是官方 HOM 函数，实测返回插件根两份 + HFS 一份。
  这样即使 MPlay 是从**已运行的 Houdini** 里拉起、继承的是改包清单
  之前的旧环境，菜单也能直接 import；失败时抛带中文指引的
  RuntimeError，不再给裸 ModuleNotFoundError。
  自举插在 `sys.path` 第 0 位，优先于任何环境路径；MPlay 里目前
  唯一的 HouTools Python 入口就是菜单 `scriptCode`（无 Python 控制台、
  不跑 `pythonrc.py`），菜单自举已覆盖全部实际入口。
- **已移除的包清单兜底（2026-12）**：曾在 `HouTools.json` env 追加
  `PYTHONPATH=<插件根>/python3.13libs` 作环境级后路。实机核查两台
  Houdini 的生效包清单都没有这行、MPlay 仍正常；且它依赖仓库副本与
  `Documents/houdiniXX.X/packages/` 副本手工同步，容易静默漂移，还给
  整个进程环境加全局副作用。没有 import 路径依赖它，故删除；今后若
  MPlay 出现非菜单 Python 入口，应在该入口自身做同样的自举（代码随
  代码走、可测试），不要再靠包清单字符串。
- 改 `HOUDINI_PATH`（包清单）后要**重启进程**：独立 MPlay 重启即可；
  从 Houdini 里 Render to MPlay 拉起的子进程还要重启 Houdini。
  菜单自举只依赖 HOUDINI_PATH 已含插件根，重启 MPlay 就生效。
- `tests/smoke_test.py` 会把 XML 里的自举代码抽出来，注入假 `hou`
  与临时插件根真实 `exec`，断言 `sys.path` 被挂载（不是只查字符串）。
- 官方文档 `seqls -f`：「带 -f 打印每条已加载序列的**完整路径 + 文件
  模式**，一行一条」。没有「当前序列名」的查询命令，`seqls`/`seqls -f`
  顺序即 Sequence List 顺序 → 取第一条有效行，多条给警告，不擅自全转。
- **坑（2026-11 实机反馈）：拍屏 / ip 渲染是内存序列，`seqls -f`
  只返回序列名**，实机输出 `'Flipbook Images\n'`，磁盘上根本没有源帧，
  「直接读原帧」这条走不通，会报 `seqls -f 未返回有效路径`。
  修复：`current_sequence` 解析不出任何磁盘序列时自动走
  `dump_current_sequence()` —— `imgsave -a <临时目录>/frame.\$\F.png`
  把当前序列落盘，再按同一套 concat 帧列表转码。
  * `\$` 是 hscript 转义：防止 `$F` 在 hscript 解析期被展开成当前帧号
    （官方文档明确要求）；路径必须转正斜杠且不用 `os.path.join`，
    否则 Windows 反斜杠会吃掉转义（mplay_batch 同款写法）。
  * **临时路径含空格必须引号包裹**（2026-12-02 审查修复）：`%TEMP%` 落
    在用户目录下，Windows 本地账户名合法含空格——空格 join 的 hscript
    按空白分词会把 pattern 拆碎，imgsave 收到碎片参数、以「序列为空」
    的误导文案失败。仅当 pattern 含空格时用双引号包成单参数（hscript
    引号语义：引号内是单参数、`\$` 转义照常）；**无空格路径保持原样
    字节不变**——避免 hscript 引号语义假设错误时回归全量正常路径。
  * 临时目录用 `tempfile.mkdtemp(prefix="houtools_mplay_flipbook.")`，
    `current_sequence` 返回第三项 `cleanup`；`tools/sequence_to_mp4.run()`
    用 `try/finally` 保证成功、失败、提前 return 都清理临时帧。
  * `imgsave` 一帧都没写出（空序列 / 渲染未完成）时抛带 hscript stderr
    的明确错误，不再误报「没有序列」。
  * 内存序列静默临时落盘并在 ``finally`` 自动清理，不额外发状态栏通知。
- MPlay 独立进程限制：`hou.ui.paneTab*`、`hou.node()`、`hou.qt.Icon`
  不可用；`uiready.py`（默认热键 / recipe bootstrap）不能假定执行；
  MPlay 的 hscript 命令表里**没有 `menurefresh`**，改 XML 要重启 MPlay。
  因此分发器每次点击自行按依赖序重载 `session → export → tools.<id>`，
  改工具代码免重启；菜单结构改动仍需重启。
- `-F` 全图模式 / Profile 关掉 Menubar 时自定义菜单不可见。
- 标签保持 ASCII（与 OPmenu 中文 label 不渲染的坑同口径）。
- **About 手册收录 MPlay 工具**：`tests/test_about_sync.py` 的
  `MENU_FILES` 包含 `MainMenuMPlay.xml`，`houtools.mplay.sequence_to_mp4`
  映射到 `mplay-sequence-to-mp4` 章节；新增 MPlay 菜单项同样会被覆盖
  断言拦下。该章节按约定**不配截图**：功能无需图片展示，正文说明足够，
  也不加入工具速览轮播。

## 会话读取（session.py）

- `current_sequence()` 返回 **`(spec, warnings, cleanup)` 三元组**：
  磁盘序列时 `cleanup is None`（无副本）；内存序列时 cleanup 必不为 None，
  调用方负责在 `finally` 里执行。`allow_dump=False` 可关闭落盘兜底
  （只想处理磁盘序列时用）。
- 所有函数 import 期不碰 hou / PySide6；`hou_module` 可注入，
  `NO_HOU` 明确禁用自动探测（无头测试用）。`_expand_with_hou` 只接受
  「像目录」的返回值（含 `/` 或 `\`、无 `$`），防假 hou 污染路径。
- `expand_houdini_path` 只展开**目录部分**：整串 `expandString` 会把
  `$F4` 展开成当前帧号，序列退化成单帧（videoseq 同款坑）。
- 模式串没有官方格式承诺，解析器同时认 `$F4` / `$F` / `####` /
  `@@@@` / `%04d` / `*` / `?` / 具体帧号 / 无编号单帧；`N:` 前缀与头部行自动跳过，
  最终以**扫盘得到的真实帧文件**为唯一事实来源，padding 仅作展示。
- **`$HIP` / `$HIPNAME` 必须读 MPlay 自己的 hscript 变量表** `hou.hscript("echo $HIP")`：`os.environ['HIP']` 只是 MPlay 启动时继承的旧快照（未保存工程常指向 HOME），`hou.text` 在 MPlay 可能不存在。`hip_sources()` 来源顺序 = `HOUTOOLS_MPLAY_HIP` 显式覆盖 → hscript `$HIP` → `hou.getenv` → HOM `expandString` → 已保存 `$HIPFILE` 的目录（跳过 untitled）→ OS env `HIP`；优先非 HOME 的真实工程目录，全是 HOME 也返回可写目录（不硬报错）。`hip_name_sources()` 同法读 `$HIPNAME`，剥掉 `.hip/.hiplc/.hipnc` 并过滤非法字符，优先跳过 `untitled`。**工程名兜底（2026-12 终局，用户拍板的最简方案）**：MPlay 里 HIPNAME/HIPFILE 的所有来源都是启动初值（实机诊断 + web 调研确认官方无 API；曾做过 hipenv 环境回写/状态文件/目录扫 .hip 等方案，均被用户以「增加复杂度」撤销，只保留本条）——`resolve_hip_name` 在全部来源拿不到真名时，直接用 **`$HIP` 的最后一级文件夹名**替代（`C:/myspace/Houdini/test tools` → `test tools`，`_safe_name` 收敛）；`$HIP` 落 HOME 时不用用户名冒充，文件夹名本身叫 untitled 也不采用，两种情况维持 untitled。**2026-12 实机**：Houdini 会把 `$HIP` 同步进进程环境（MPlay 启动快照是对的），`$HIPNAME` 却只在 Houdini 启动时写一次——「先开工程再拍屏」读到的仍是 untitled。曾实现过「扫 `$HIP` 目录顶层唯一工程文件找回名字」的兜底，用户拍板**撤销**（复杂且大概率猜错方向），维持如实提示。`HOUTOOLS_MPLAY_DEBUG_PATH=1` 打印各来源实际值，用于定位变量表。两者缺一即报可操作错误，**不猜输出位置**。
- **内存序列落盘（`dump_current_sequence`）**：`seqls -f` 对拍屏/ip 渲染只返回名字（`Flipbook Images`），必须走 `imgsave -g auto -p C -f start end ...\$F.jpg` 临时落盘并在 `finally` 清理。`-p C` 只写颜色平面、`-g auto` 做显示空间转换（裸 `imgsave` 会白底 + 粗黑网格，与 MPlay 所见不符）；格式优先 8-bit jpg，png 回退；参数不被接受自动降级到裸 `-a/-f`，最多 4 种组合，任一组合写出帧即采用；`-f` 只写 MPlay 时间线范围，失败回退 `-a` 后仍按请求范围裁剪。临时路径含空格时 pattern 用引号包成单参数（hscript 按空白分词）。
- **负帧号解析（2026-12 实机修复）**：`imgsave` 会按真实帧号写出
  `frame.-20.png`；`parse_sequence_line` 的帧号正则必须接受 `-?\d+`。
  旧正则只认 `\d+`，导致已写出的负帧被当成「没写出」：单帧分辨率探测
  反复重试（窗口明显延迟）并最终落「原始」，磁盘序列的负帧也会漏收。
  H22 实测复现（-20–50 的 flipbook）；H21 用户用例正常，未做根因推断。
  另：imgsave pattern 统一写官方形式 `\$F`（单个反斜杠），不再写
  `\$\F`；H21/H22 的 hscript 目前都能吃掉多余反斜杠，规范写法避免
  未来版本收紧转义。
- 帧率取 `hou.fps()`，异常/越界落 24。

## 转码（export.py）

- ffmpeg 查找完全复用 `houtools.videoseq.ffmpeg.find_ffmpeg` +
  `get_startup_kwargs()`（`HOUTOOLS_FFMPEG` → PATH(hffmpeg 优先) →
  `$HFS/bin/hffmpeg`；stdin=DEVNULL、Windows 隐藏控制台）；沿用
  `text=True` 一律 `encoding="utf-8", errors="replace"`（cp936 会炸）。
- **SideFX hffmpeg 7.1.0 实测三条硬事实**：
  1. **没有 libx264**，只有 `libopenh264` / `h264_nvenc` / `h264_amf`
     （`-encoders` 输出实测）。故按 `-encoders` 实测挑
     `libx264 → libopenh264 → h264_nvenc → h264_amf`，探测失败落
     `libopenh264`；`-crf` 只给 libx264，其余走 `-b:v 10M`（实测
     libopenh264 收到 `-crf` 会报 "AVOption has not been used"）。
  2. **`-pattern_type glob` 不可用**：报 "globbing is not supported by
     this libavformat build"。
  3. image2 `-start_number` 序列模式**缺帧静默断流**：4 帧缺 1003
     只写出 2 帧且 rc=0（与 videoseq 笔记一致）。
- 因此统一走 **concat demuxer 显式帧列表**（`file '绝对路径' +
  duration 行`），缺帧、混合 padding、路径含字面 `%` 全部免疫；
  路径统一转正斜杠、单引号按 `'\''` 转义、`-safe 0`。
  **配方函数 `concat_text` / `concat_quote` 2026-12 下沉到 `videoseq/ffmpeg.py`**
  （与 videoseq 首帧为负的输入序列共用），本模块同名导入，调用点与
  smoke 的 `export.concat_text` 断言不变。
- **concat 默认 25fps**：只给 `duration` 行实测 `avg_frame_rate=25/1`；
  必须同时给 `-r <fps>`（放在 `-i` 前）才是 `24/1`。两个都给。
- EXR 输入在 `-i` 前加 `-apply_trc iec61966_2_1`（线性转 sRGB，
  videoseq 同款规则）；实测 concat + EXR 时该解码器选项生效，非 EXR
  不加（否则会刷 "AVOption has not been used" 警告）。
- `crop=trunc(iw/2)*2:trunc(ih/2)*2` 保证 H.264 偶数宽高（321×181
  实测输出 320×180）；`-pix_fmt yuv420p` + `-movflags +faststart`。
- 输出路径 `$HIP/Flipbook/YYYY-MM-DD/$HIPNAME.vNNN.mp4`：只扫目标
  日期目录里同名 `.vNNN.mp4`，取最大 +1，`v001→v002`、`v009→v010`
  自然进位，绝不覆盖已有成片；目录由 `run_export` 创建。
  **2026-12**：`versioned_output_path` 新增 `folder` 参数显式指定输出
  目录（设置面板「输出目录」行可改），给了 folder 就不再按 hip 拼
  `Flipbook/<日期>`。
- 完成后打开成片**所在目录**：`os.startfile(dirname)`（ShellExecute，结果确定）；**不用 `explorer /select,<file>`**——它不按 argv 解析、在 MPlay 拉起的子进程里常打开默认位置且不报错。失败退 `subprocess.Popen(["explorer", dirname])`；macOS `open -R`、Linux `xdg-open` 目录。
- **v1 同步执行**：MPlay 的 `hou.ui` / `hdefereval` 没有官方线程承诺，
  后台线程回调 Qt 对话框有崩溃风险；所有 hou 调用留在菜单点击主线程，
  纯数据交给 export，转码期间 MPlay 短暂无响应。需要进度/取消时再引入
  线程 + 主线程派发（先确认 MPlay 是否有 `hdefereval`）。

## 反馈通道（feedback.py）

- **实机（H21 21.0.512 MPlay）确认：MPlay 的 ``hou`` 既没有 ``hou.qt``
  也没有可用的 ``hou.ui``**。旧版 ``report()`` 的降级链仍会调
  ``houtools.dev.status`` → ``ui.notify._main_window()`` →
  ``hou.qt.mainWindow()`` → AttributeError；notify 自己 catch 了不崩，
  但**每条状态都往日志刷一整段 traceback**（实机日志三条 WARNING）。
- 现按 ``_has_hou_qt()`` **分流**：有 ``hou.qt``（Houdini 主程序）才走
  项目统一 toast；没有（MPlay）绝不碰 toast，走
  ``hou.ui``（若有）→ 错误用 hscript ``message`` 弹可见框。
  MPlay 的成功反馈本来就是自动打开的成片文件夹，不需要弹框。
- **控制台契约**：普通 ``report(msg)``（info）**完全静默**；
  ``report(msg, error=True)`` 一条 ``logger.error`` + 可见框；
  ``output_path(path)`` 在成功最后输出一行**纯路径**。
  2026-11-28 约定收紧：**成功流程控制台只输出这一行纯路径**——原
  「[MPlay 输出帧范围] 请求/实际帧号」诊断行已删（``format_sequence_range``
  随之移除），普通中间状态全静默；``export.run_export`` 不打印完整
  ffmpeg 命令。``HOUTOOLS_MPLAY_DEBUG_PATH=1`` 的 HIP 来源诊断仍是
  显式调试开关、默认关闭。
  ``core/log.py`` 的 StreamHandler 未设 level（DEBUG 也会进控制台），
  所以其它中间状态必须真静默，不能靠 ``logger.debug`` 假装隐藏。
- smoke 注入「无 qt / 无 ui」的假 hou，断言 info 无 stdout、无 toast、
  无弹框；error 恰好一条 ERROR + 走 ``message``；
  ``output_path`` 的 stdout 恰好等于 ``路径 + "\n"``；
  「有 qt」时主程序分支仍走 toast。
  另按 H21 实机形态完整 exec 菜单脚本，日志只剩 4 行 INFO，零
  ``ui.notify`` / ``AttributeError`` / ``toast 创建失败``。

## 实机验收与环境事实

- H21 21.0.512 实机：`python3.11libs` 入口壳把 `__path__` 扩展到 `python3.13libs` 后整套代码正常；菜单 scriptCode 用 `hou.findFiles("MainMenuMPlay.xml")` 自举挂 `sys.path` 生效（H21 的 packages 副本没有加 `PYTHONPATH` 仍可运行）；`imgsave -a ...\$\F.png` 转义写法有效；hffmpeg 编码器探测选中 `libopenh264`，concat + `-r` 成功产出 mp4。
- 工程未保存时 Houdini 把 `$HIP` 指到 HOME，成片落到 `HOME/Flipbook/YYYY-MM-DD/untitled.vNNN.mp4`；这是 Houdini 自身语义，不是路径 bug。**MPlay 是独立进程，`$HIP` 是启动那一刻的环境快照**：MPlay 先启动、工程后保存（或独立启动的 MPlay）时，即便工程后来已保存，MPlay 里也读不到工程路径。
- **设置面板输出目录行（2026-12 用户反馈「成片落进用户目录」）**：面板显示实际输出目录（QLineEdit `htOutputDirEdit`，默认 `$HIP/Flipbook/<日期>`，可直接改）；信息不全时确认导出**前**给可见警示（WARNING_TEXT token 着色）。**警示分两种**（同日实机截图二迭代：HIP 正确却误报「未读到工程路径」——MPlay 里 `$HIPNAME` 常只有启动快照、读到的仍是 untitled，与 `$HIP` 无关）：`$HIP` 取不到/落 HOME → 「未能读到工程路径」；`$HIP` 正确但名字 untitled → 「未能读到工程名」，只说明文件名将用 `untitled.vNNN.mp4`。此前约定「给可见提示」在弹窗重构中丢失，本次补回并升级为「显示目录 + 警示 + 可改」。settings dict 新增 `hip/hipname/output_dir` 三键，`_run_export` 优先用它们（旧调用只给 frame_range/resolution 时走原解析链，兼容）。
- 自动范围探测（自定义 range 字段 / `rangeSlider.subRange` / 可见时间线四帧号框 / `$RFSTART/$RFEND` / `frange` / `hou.playbar`）在真实 MPlay 均无法可靠取得用户内层范围，已弃用；诊断函数保留供排查。当前入口是手动范围弹窗（见下节）。

## 手动范围弹窗与后台进度

自动范围探测已放弃：实机日志始终是 `RFSTART/RFEND=1/240`、`frange=1–50`，
而实机截图内层范围为 `1–10`。`SI_PlaybackMPlay.ui` 的 `rangeStartField` /
`rangeEndField` / `subRange` 绑定与 `libSI.dll` 的 `SI_Playback::getRangeStart` /
`getRangeEnd` 只说明状态存在 C++ 内部，Python 可达的 Qt 树和 HOM 均拿不到；
`hou.playbar` 是 Houdini 动画播放栏，也不能作为 MPlay 来源。

当前按钮流程：

1. 点击弹**全中文**品牌设置面板：起始/结束、分辨率、编码器。范围默认由
   `session.global_frame_range()` 提供（**优先 `frange`**，缺失回退
   `$FSTART/$FEND`）；分辨率默认显示**当前导出内容的真实数值**（2026-11-28
   约定「不要写『原始』，原始背后的数值是多少就写多少」）：磁盘序列读
   首帧 QImage；读不出（EXR 等 QImage 不认的格式）或内存序列（拍屏/ip，
   `seqls -f` 拿不到路径）时用**单帧 imgsave 临时落盘探测**（`dump_current_
   sequence(frame_range=(首帧, 首帧))`，png 优先——探测只读尺寸与画质无关；
   `-f N N` 通常只写一帧，最快），用完即清理；彻底失败才落 0=「原始」
   specialValueText 兜底（探测不出时数值仍不可知），导出时 0/原始照旧
   回填实际尺寸；编码器文案固定 `H.264`，其前 `info.svg` 图标
   悬停/点击显示实际 FFmpeg 路径。数值框统一 `QAbstractSpinBox.NoButtons`，
   不显示上下箭头；点击面板空白区域清除当前输入框焦点；取消不建临时
   文件、不调 ffmpeg。**打开无焦点（2026-11-28 约定「面板打开不要
   有任何焦点，由使用者自行点击」）**：QDialog 显示/首次激活会把首控件
   焦点分给「首个 Tab 序可聚焦子控件」，`_SettingsDialog.__init__` 放进
   一个 1x1 不可见占位首控件（objectName `htFocusPlaceholder`，不进布局），
   自动焦点落在它上面、任何可见控件零焦点；曾试过 showEvent+
   singleShot(0) 清焦——焦点分配实际发生在 show 之后的首轮激活期且
   前序对话框延迟销毁的激活转移会在 timer 之后重新分配（离屏实测），
   单发清焦不成立；占位方案让「激活恢复的也是占位」，零竞态。用户点击
   任意控件时焦点正常移交，空白点击清焦点的 `mousePressEvent` 语义
   保持不变。弹窗父窗只从有效、可见的普通顶层窗口里选面积最大
   者，排除 `QLabel`/`QToolTip` 与已删除包装，避免提示气泡生命周期竞态
   导致 `Internal C++ object (QLabel) already deleted`；空白点击识别也吞掉
   `childAt` 返回失效包装的 `RuntimeError`，按空白落点清焦点。
2. 确认后主线程完成 HIP/HIPNAME/FPS/ffmpeg 解析与
   `current_sequence(frame_range=...)` 准备（`hou`/hscript 不进入工作线程）。
3. `_ExportWorker(QThread)` 后台调
   `export.run_export(..., progress=..., resolution=..., cancel_event=...)`；
   指定分辨率时 FFmpeg 先 `scale=...:flags=lanczos` 再裁成 H.264 偶数尺寸。
   FFmpeg 加 `-progress pipe:1`，优先按 `frame/总帧数`、回退按
   `out_time_us/总时长` 推进中文 `QProgressDialog`。stderr 落临时文件，
   避免管道写满死锁。
4. 进度取消：按钮置 `threading.Event`，worker 在下一个进度边界 terminate
   FFmpeg（5 秒未退则 kill），抛 `MPlayExportCancelled` 并回滚半成品；
   用户取消不弹错误。准备阶段取消在 `current_sequence` 返回后立即收尾。
5. 成功后关闭进度、打开成片所在目录，最后 `feedback.output_path()` 打印
   纯路径；临时内存序列在成功/失败/取消收尾均 cleanup。
6. **开始通知已删除**：弹窗与进度条已全程可感知，不再发 toast。

线程生命周期：`_LIVE_WORKERS` 与 `_LIVE_CONTROLLERS` 都用
`try/except NameError` 守卫活过 Reload；`_ExportController(QObject)` 在
主线程接收 worker 信号并操作 Qt 窗口（禁止后台线程直接 close/reveal），
worker `finished` 后摘除两表并 `deleteLater`。
诊断函数保留供排查，但不再是导出入口。

## QLabel already deleted 调查与修复

交接事项最终由**实机异常落盘**闭环：用户在真实 MPlay 复现后，
`mplay_exceptions.log` 给出完整栈——

```
_run_export → fonts.apply(progress_dialog) → _stamp_tree
  → _stamp_tree(child) → _effective_role → w.property(_ROLE_PROP)
RuntimeError: Internal C++ object (PySide6.QtWidgets.QLabel) already deleted
```

同日志的 Qt 顶层窗清单：`topLevel=4 allWidgets=12`、RE_Window
（MPlay 主窗，普通 QWidget）可见、**无 alive=False 条目**。

### 关键事实（全部离屏可复现）

1. **销毁发生在 walk 间隙**：`_is_exempt`（同样调 `w.property`）没抛、
   紧随其后的 `_effective_role` 抛——两行纯 Python 之间无事件处理，
   说明 QLabel 的 C++ 对象在 walk 内部被同步销毁；宿主侧删除源无法
   离屏定论，构造期子树快照已接入 `mplay_exceptions.log` 供下次取证。
2. **children() 不可能列出已销毁控件**（Qt 销毁即摘除）——失效包装
   只可能来自「遍历中/间隙被删」。
3. **QProgressDialog 会因内部 label 被销毁而毒化**：`shiboken6.delete`
   掉内部 label 后，该对象连**加一个新子控件**都段错误（PySide6 6.5
   实测）；`setLabel` 原位换新同样段错误。**所以只能整只丢弃重建，
   绝不原位修复。**
4. **DeferredDelete 在直接 processEvents 里不完成**：deleteLater 后
   连泵 9 轮 processEvents 对象仍有效——毒化残留的 0ms forceTimer
   会在后续事件循环 `forceShow` → **毒化对象 show 即段错误**。拆卸
   必须用 `shiboken6.delete` 立即销毁（实测安全、即刻失效）。
5. **孤儿进度框的成因**（现象「进度条出现了但没用」）：旧代码
   `fonts.apply` 在 `try` 块之前，崩溃后无人关闭进度框，0ms
   forceTimer 把它自动弹了出来。

### 修复（三层）

1. **fonts.py `_stamp_tree` 失效包装跳枝**（全工具受益的兜底，见
   `dev-notes/fonts.md`）——不再让字体刷新掀翻任何工具。
2. **mplay 层子树完整性对比**（`_build_progress_dialog`）：构造后与
   `fonts.apply` 后各取一次 QWidget 子类名集合，**只减不增即被删**
   → 整只丢弃重建一次；第二次仍失败返回 None 走**无进度框模式**
   （导出与控制台输出照常，只少进度 UI、无法取消）。`_teardown_
   progress` 用 `shiboken6.delete` 立即销毁（见事实 4）。快照与消失
   清单经 `feedback.log_diagnostic` 落盘。
3. **controller 槽全对 None/失效进度框设防**（`_dismiss_dialog`），
   `_run_export` 失败路径必经 `_teardown_progress`，孤儿进度框不再
   存在。

### 探针手法备忘（重建时用）

* 假 hou **必须带 ``__name__`` 属性**——PySide6 的 shiboken 签名
  加载器装了全局 import 钩子，每次 ``import hou`` 都访问模块对象
  ``__name__``，缺了会静默吞掉全部 hou 解析（``_hou`` except 返
  None），表现为 hip/hipname 全空。
* dispatcher 每次点击 reload export/session/tools——**模块属性桩
  会被冲掉**，探针要么用模块级桩（如 ``os.startfile``），要么每击
  重打。
* 用 ``$HFS/bin/hffmpeg.exe``（设 ``HOUTOOLS_FFMPEG`` 指到 bin）
  端到端跑真编码，比桩 export 更接近真实时序。
* 测试桩**不要**用真 QWidget 子类重写 ``width()``：Qt6 的 width 是
  C++ 虚函数，show/layout 期 Python 重载抛异常返回垃圾值，未定义
  行为会段错误（smoke 实测）——面积失效候选用纯 Mock 桩。

## 临时文件与残留

两处都在系统临时目录 `tempfile.gettempdir()`（Windows 实测为
`C:/Users/<user>/AppData/Local/Temp`），**都不是** `$HIP` 里的产物：

| 目录 | 内容 | 生命周期 |
|---|---|---|
| `houtools_mplay_flipbook.XXXXXXXX/` | 内存序列经 `imgsave -a` 落盘的 `frame.N.png`（或 `.jpg`） | `dump_current_sequence` 用 `mkdtemp` 建；返回 `cleanup`，由 `tools/sequence_to_mp4.run()` 的 **`try/finally`** 调 `shutil.rmtree(ignore_errors=True)`。成功/失败/提前 return 全走到；dump 自身失败时内部先 cleanup 再抛 |
| `houtools_mplay_XXXXXXXX/` | concat demuxer 的 `frames.txt` | `tempfile.TemporaryDirectory` 的 `with` 块，异常也自动清理 |

- 复查方式：跑完整链路后扫 `TEMP` 下 `houtools_mplay_*`，应为 0 个
  （2026-11-25 实测为 0）。`tests/smoke_test.py` 另断言内存序列
  `cleanup()` 后临时目录确实消失。
- **不是临时文件、会长期保留**：正式成片
  `$HIP/Flipbook/YYYY-MM-DD/$HIPNAME.vNNN.mp4` 及其日期目录。
- **失败回滚**（2026-11 补）：`run_export` 开工前 `os.makedirs` 会先建
  日期目录，ffmpeg 失败可能留下半成品 mp4；旧行为会让下次
  `versioned_output_path` 把这个半成品当成已有版本而**跳号**。
  现用 `try/except` + `_rollback()`：删除本次新建的 output（`versioned_
  output_path` 保证它是全新名字，删它不会碰别人成片），并且**只在本次
  新建且为空时** `os.rmdir(folder)`（非空时 rmdir 自然失败，静默保留）。
  smoke 用假 runner 固化「失败后无半成品、无空目录、目录里既有文件存活」。
- 边界：MPlay 被强杀 / 进程崩溃 / 断电时 `finally` 不会执行，可能留下
  一个 `houtools_mplay_flipbook.*` 目录。这类目录可以安全手动删除，
  Windows 磁盘清理也会回收 Temp；插件不主动扫描清理历史目录（避免
  误删别的进程正在写的同名前缀目录）。

## 验证

- `tests/smoke_test.py`：菜单 XML 结构/ASCII 标签/标签为 `HouTools`/
  sys.path 自举、`parse_sequence_line` 六种模式 + 缺帧 + 单帧、
  HIP/HIPNAME 解析链、版本升级、concat 转义、编码器挑选、命令拼装，
  **输出目录行与 HOME 警示**（弹窗显示实际目录、落 HOME/untitled 时
  确认前警示、改目录透传 `folder`、清空回落默认、settings 带 hip 时
  不重复解析）、
  **内存序列兜底**（假 hou 收到 `imgsave -a` 后写真帧，断言落盘 3 帧
  且 `cleanup()` 后临时目录消失）、  **失败回滚**（半成品 mp4 / 空日期
  目录不残留、既有文件存活）、**中文设置、缩放与取消**（离屏面板文案/
  默认尺寸、缩放命令、取消终止子进程、成功 reveal + 纯路径；开始通知
  API 已移除）、**异常落盘**（`log_exception` 写 traceback + Qt 清单、
  失效包装按 `alive=False` 记录不炸快照、excepthook 幂等 + 链式）、
  **`_largest_window` 加固**（候选取面积瞬间失效被丢弃、活窗胜出；
  纯 Mock 桩——真 QWidget 子类重写 width() 会段错误）、
  **进度框毒化重建**（内部 label 在 fonts.apply 间隙被销毁 → 整只
  丢弃重建、第二次仍失败返回 None、`_teardown_progress` 立即销毁）、
  **无进度框模式**（controller 槽全对 None 设防、worker 照常完成）、
  **失败不留孤儿**（prep 失败后进度框已立即销毁，0ms forceTimer 无
  从自动弹出）、以及**真实 ffmpeg 端到端**
  （生成 PNG 帧 → 编码 → hffprobe 断言 nb_frames / 24fps / 偶数分辨率；
  找不到 ffmpeg 时跳过）。
- 打包：`.agents/skills/houtools-release/scripts/pack_zip.py` 的
  `FILES` 必须含 `MainMenuMPlay.xml`；`python3.13libs` 整目录已收，
  新模块自动进包，但**所有新文件须 git 已跟踪**（`git ls-files`
  白名单会拒绝未跟踪文件）。
- 从 Git Bash 启 MPlay 做手工验证前要 `env -u HOME`：Git Bash 的
  `HOME=/c/Users/<user>` 会让 Houdini 把 `HOUDINI_USER_PREF_DIR` 解析成
  `C:/Users/<user>/houdini22.0`，读不到 `Documents/houdini22.0/packages`
  下的 `HouTools.json`，菜单与 ffmpeg env 都不会生效。
