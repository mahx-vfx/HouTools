# 视频转序列图窗口（拖放/路径框/提取）

适用：`houtools/videoseq/window.py`（AGENTS.md「视频拖放/路径框」行的细节展开）。

## 拖放与入口

整窗 + `_VideoSourceGroup` 双层接收拖放；`_load_media` 是浏览/拖放/手输共用入口（视频走原链，静帧走 `_load_still_sequence`）。

## 文件夹拖入（2026-11 新增）

- **双信号并行**：`_VideoSourceGroup` 在 `mediaDropped` 旁新增 `folderDropped`，窗口级 dropEvent 同口径路由；文件/文件夹混拖时 `_folder_from_mime` 与 `_media_path_from_mime` 各自跳过对方候选（共用 `_mime_path_candidates`），互不遮蔽。
- **扫描 = `scan_folder_sequences`**（模块级纯函数，smoke test 直测）：scandir 单趟枚举**第一层**，`_FRAME_NUM_RE` 按 `(stem, ext 小写)` 归组，**≥2 帧才算序列**（单帧编号文件是噪音）；帧号位数取组内最小宽度（2026-12 由 max 改 min，帧号可负，见「负帧号」节）；发出模式**保留首次见到的原始扩展名大小写**——归一成小写会让 `.EXR` 素材的 ffmpeg 输入模式在大小写敏感文件系统上失配（ad-hoc 实测抓到）。jpg 是输出格式不在输入白名单，不参与归组（与 `_load_media` 扩展名拒绝同口径）。
- **产物直接喂 `_load_media`**：`stem.$F<pad>.ext` 经 parse_sequence_pattern 以声明位数重扫磁盘，两跳之间磁盘变动由"枚举不到帧"红字兜住；唯一序列直接装载，多条经 `_pick_sequence_dialog`（QDialog+QListWidget，按钮 localize，双击=确认，Esc/取消不装载）；零命中红字提示（文件夹入口只做序列，视频仍走文件拖入）。转换进行中拒绝（与 `_load_media` 换片拒绝同语义）。仅扫第一层，子目录不递归。

## 品牌主题（2026-11 视觉统一）

- `STYLE_SHEET = qss.window_qss(_EXTRA_QSS)`：午夜石墨工作区 + 深砖动作面 + 品牌橙强调 + 电光蓝焦点/进度；
  不再有蓝 `#0d6399` / 紫 `#8a5cf5`。主按钮仅「开始转换」（`#convertBtn`，
  ACCENT 底 + INK_1000 字）；`#confirmBtn`/`#presetBtn` 为次按钮。
- `_GROUPBOX_INLINE_STYLE` 仍用部件级内联样式（Houdini 全局样式表会压过
  窗口级类型选择器），内容改为 `INK_900` 卡片 + `LINE` 边框 + `TEXT_2` 标题。
- 状态文字统一：提示 `WARNING_TEXT`、错误 `ERROR_TEXT`、成功 `SUCCESS_TEXT`、
  进行中 `ACCENT`；参数标签 `TEXT_3`、值 `TEXT`。面板字体沿用原
  Alimama ShuHeiTi Bold，不改为 mono/雅黑（用户 2026-11 拍板）。
- 不新增 `BrandHeader`/次级品牌顶栏（用户否决）；窗口标题保持英文
  `Video to Sequence`；根 objectName=`htWindow`。
- **`QPushButton#presetBtn:disabled` 规则仍在 `STYLE_SHEET`**（smoke 固化：
  「匹配素材分辨率」灰置外观依赖它）。
- **数值框不显示上下箭头**（2026-11-28 用户统一要求）：质量、起始帧、
  帧号位数三个 `QSpinBox` 均设 `QAbstractSpinBox.NoButtons`；公共 QSS
  另隐藏 `up/down-button` 与箭头，后续数值框也不回退成默认外观。
- 功能/线程/相机/序列逻辑零改动。

## 图标按钮改版（2026-11 用户指定）

- **两个「浏览」按钮文件夹图标化**（视频源/输出目录）：Automation flipbook 同款 22×22 无边框图标按钮，`_make_icon_button` 统一构建、`ui/icons.svg_icon` QSvgRenderer 离屏渲染（QtSvg 缺失回退文字）。**行为不变**——视频源仍走 `hou.ui.selectFile(collapse_sequences=True)` 折叠序列（Qt 对话框兜底链保留），输出目录仍走目录选择对话框；原 `QPushButton#browseBtn` 文本按钮样式随之删除。
- **相机行「选择」改 chooser 图标按钮**（官方 `BUTTONS/chooser_node.svg` 提取件 = 参数面板 "Open floating operator chooser" 同款图标：浅色节点块 + 白光标；**不是红光标的 `chooser.svg`**——chooser 家族 7 个变体离屏渲染逐一比对定案，"node" 语义也对得上选节点器）+ 前置跳转按钮：点击 `hou.ui.selectNode(title, initial_node=当前所选, node_type_filter=hou.nodeTypeFilter.ObjCamera)` 原生浮动操作员选择器选相机。**返回值坑**：`multiple_select=False` 返回单个路径 str、取消/清空返回 None——勿按 tuple 处理（`houpythonportion/ui.py` 实证：`_hou` C 层只有 `ui__selectNode`，公开名在该文件以 `@_addMethod(hou.ui)` 绑定）。**过滤必须走原生 `node_type_filter`**（2026-11 用户反馈"选相机卡几秒"）：Python `custom_node_filter_callback` 会被选择器**对树里的每个节点各调一次**（官方文档措辞 "invoked for each node in the chooser dialog"），大场景几万次 HOM 往返 = 打开选择器即卡几秒；`nodeTypeFilter.ObjCamera` 枚举（getattr 容缺省）与回调版同口径只列 OBJ cam（SOP Camera 等同名类型不放行，所选相机要吃 `vm_background`/`resx`/`resy`），C++ 层过滤零回调，逐节点 Python 回调 `_cam_filter_callback` 已删（smoke test 以 `inspect.getsource` 固化"不得以实参回归"）。旧 `_on_pick_camera`（QInputDialog 下拉）已删——原生选择器列完整路径树，"同名相机按 basename 反查永远命中第一个"的问题不复存在。
- **跳转按钮**（jump.svg，Automation 任务槽同款图标）：`ui/networknav.jump_to_node`（与 automation 同源实现，2026-11 迁出共享）定位当前所选相机（`_selected_camera_node()`，未选/已删黄字提示）。

## 静帧序列（EXR/PNG/TIF → JPG，2026-11 新增）

- **交互形态是用户拍板**：整条序列的唯一入口是「浏览」按钮的 Houdini 文件选择器（`hou.ui.selectFile(collapse_sequences=True, pattern="*")`，同一序列折叠成一个选项、返回 `name.$F4.exr` 形态）；拖入/手输**具体帧只转换该帧，不向兄弟帧扩张**。`pattern` 必须显式传 `"*"`——文档明确 `None` 会复用该文件类型上次使用的记忆值。
- **解析纯函数**（模块级、smoke test 直测）：`parse_still_frame`（具体帧 → 单帧 spec，无编号静帧返回 None 走"具体文件直转"）与 `parse_sequence_pattern`（`$F` 模式 → 扫盘枚举；位数取 `$F` 声明，裸 `$F` 且磁盘宽度唯一取磁盘宽度）。**两个坑都是点号**：`_SEQ_PATTERN_RE` 的 `ext` 捕获组不含前导点（`\.` 被消耗），拼 `%0Nd` 模式与枚举 regex 时都要显式补 `.`——两处漏补各自炸过一次（枚举 regex 少点 = 永远枚举 0 帧）。
- **ffmpeg 侧机制**（SideFX hffmpeg 7.1.0 实测）：image2 demuxer **不做 glob**，按 `-start_number` 逐帧 zfill 生成文件名——**缺帧即静默断流**（零报错、rc=0、只出到缺口前），故 `_on_convert` 有缺口预检（`max-min+1 ≠ 文件数` 弹确认框，告知"会在第一个缺帧处停止"）。输入/输出帧号解耦：demuxer/muxer 两侧各一个 `-start_number`，输入侧=探测出的首帧号，输出侧=UI 起始帧号。
- **色彩管理**：EXR 是线性编码，ffmpeg 默认直通转 JPG 全片偏暗（实测 0.502 线性灰 YAVG≈128）——转换命令对 `.exr` 输入加解码器选项 `-apply_trc iec61966_2_1`（放 `-i` **前**），转出 sRGB（YAVG≈188，与 hoiiotool `--colorconvert linear sRGB` 逐值一致）。**该选项是 exr 解码器专属**：png/tif 本身是显示色域编码，不套 TRC（重复套伽马会洗白），色彩分支只认扩展名 `.exr`。DWAA/DWAB 压缩实测可解（Karma/Arnold 常用）；**multipart EXR / deep data 不支持**（ffmpeg exr 解码器限制）；`>1.0` 高光直接裁切无 tonemap 滚动——视窗背景代理足够，lookdev 精查不是本工具定位。
- **探测**：序列模式跳过整条视频探测链（ffprobe 全量→ffmpeg 回退→逐帧计数），`_ProbeWorker` 收窗口主线程解析好的 `VideoInfo`（`sequence_info` 参数）只跑 `_probe_first_frame`（ffprobe 首帧取分辨率，失败静默——分辨率不是转换必要条件）；帧数=磁盘枚举数，fps/duration 恒 0（信息面板显示 "-"）。
- **输入路径（序列/静帧）禁 `%`**（2026-11 复审修复，hffmpeg 实测）：image2 demuxer 对输入路径同样按 printf 模板展开（此前只拦输出侧），目录/文件名含字面 % 直接失败且 stderr 已 DEVNULL，用户只会看到误导性退出码文案——`_load_media` 对非视频扩展名展开后拦下（视频容器 demuxer 不展开，% 无害不拦）；`_probe_first_frame` 模式串展开失败从 debug 升 warning。
- **`_retire_worker` 必须在 `start()` 之前调**（2026-11 复审修复）：finished 只投递给发射时刻已存在的连接，start 后才连的话线程秒退（ffmpeg 路径失效等快速失败）会让 discard lambda 永不触发、worker 永久滞留 `_LIVE_WORKERS`；探测 worker 创建现场即登记（此前只在取消/关窗路径挂入）。`_retire_worker` 幂等（集合判重），重复调用安全。
- **程序化恢复路径框文本必须过 `_restoring_path` 抑制标志**（2026-11 复审修复）：未装载媒体时_current_video_path 为空，无效路径弹回的 setText("") 会触发 textChanged → 判空 → _reset_video_state 把红字提示同手擦掉（空状态首输零反馈）。
- **$HIP 变量路径必须先展开**（GUI 实测报错修复）：Houdini 文件选择器与手输都可能返回 `$HIP/render/...` 形态，`os.listdir/isfile/ffprobe` 对字面 `$HIP` 直接 WinError 3。`expand_houdini_path`（模块级纯函数）只展开**目录部分**、basename 原样——`hou.text.expandString` 会把 `$F4` 展开成当前帧号、整条序列退化成单帧，所以不能整串展开；无头回退 `os.path.expandvars`（未知变量原样保留，交给 isfile 拒绝）。`_current_video_path` 存展开后的真实路径（探测/转换用），路径框显示保留 `$HIP` 原文（换机/分享更有意义）；`_on_path_editing_finished` 的相等守卫用展开后比对，否则 `$HIP` 形态每次失焦都会重新探测。
- **ffmpeg 查找链 2026-11 改版（env 自定义入口）**：`HOUTOOLS_FFMPEG` **单变量**（包清单 HouTools.json env 提供默认值 `$HOUDINI_USER_PREF_DIR/../HouTools`——设置目录的上级、配置目录根，2026-11 用户指定；值是目录则按 h 名优先在目录内找 exe、也可直接写 exe 路径；**指向不存在=未配置静默跳过**——默认值常驻，"设了没放文件"是多数用户常态，告警只会变噪音）→ PATH（hffmpeg 优先）→ `$HFS/bin` 只查 hffmpeg（SideFX 只发 h 前缀这组名字，`$HFS/bin/ffmpeg` 通用名不存在）。**ffprobe 不设独立变量**（2026-11 用户拍板合并）：`find_ffprobe` 从选中 ffmpeg **同目录推导**（探测读容器元数据、配套版本最准；含 hffmpeg→hffprobe 名字映射），缺失回退 PATH → `$HFS/bin/hffprobe`——ffmpeg/ffprobe 成套分发，"分居两地"的场景不存在，独立变量是冗余。**项目根 ffmpeg.exe 第一优先级删除**：公司网络盘部署实测共享对全部 exe 不授执行权（双击即"无权限"、启动报 WinError 5），客户端无绕过手法（映射盘符/junction 最终同一次 SMB ACL 检查），自定义入口改走每用户本地目录——exe 放配置目录即生效，网络部署不再依赖共享执行权。改清单 env 需重启 Houdini（启动期展开），网络部署要同步各工作站生效的清单副本。
- 相机背景写回、旧序列 .bak 三态、取消语义对序列输入零改动（输出仍是 JPG 序列，`vm_background` 闭环成立：EXR 渲染 → 低质量 JPG 代理 → 相机背景）。

## 取消与子进程（踩坑重灾区）

- 提取取消为协作式：探测阶段（ffprobe 30s/ffmpeg 回退 120s 超时，期间点停止 ffmpeg 不得启动）与 Popen 前各查一次 `_cancelled`，收尾 terminate+`wait(15s)`+kill 兜底。
- **无人读 stdout 时 ffmpeg 会卡死在 progress 管道写上（缓冲区约 4KB 填满即停），裸 `wait()` 会永久挂起线程，而窗口 closeEvent 靠轮询 `isRunning()` 延迟关闭，线程挂起=隐藏的窗口永不关闭。**
- **stderr 用 DEVNULL**（stderr 管道无人读是同款挂死、换了个管道）。
- 所有子进程 `text=True` 一律 `encoding="utf-8", errors="replace"`（中文 Windows 默认 cp936 会解码失败）。
- **取消语义对齐 Automation「停止中…」**：点停止后按钮禁用直到该 worker 的 done/error 到达（按 sender 过滤迟到信号）才复位；`_on_convert` 不覆盖运行中的 worker；换片取消旧探测 worker 后挂 `_retired_workers` 集合保引用（内建 finished 自动摘除）防 GC 析构运行中 QThread。

## 转换流程

- 开工前扫描输出目录同前缀旧序列，命中即弹「替换 / 取消」二选一（2026-12 用户定稿，语义与坑表见本节末条），完成帧数只报 ffmpeg progress 的 frames_done；取消时提示已写入帧数。**改名 .bak 前若 .bak 已存在（上次进程崩溃的遗留、那轮旧序列的唯一副本），先按时间戳改名保底**（`.bak.<YYYYmmddHHMMSS>`，不进还原/清理名单、留用户手动处置）——无条件覆盖会把原始帧永久丢掉（2026-10 审查修复）。**保底改名失败必须 `continue` 跳过该 path**（2026-10 复审修复）：keep 比 bak 长 15 字符，深层目录逼近 MAX_PATH 时正是"保底失败、让位反而成功"的组合，继续 replace 会把唯一副本顶掉。
- **ffprobe 回退解析时 fps 与分辨率同款锚定 `Video:` 行**（2026-10 复审修复）：文件名里的 "24fps"（render_24fps.mov）先于流行出现，裸 search 命中它后 fps×duration 的帧数估算全错。
- **提取 worker 的 stdout 循环 + 进程收尾包在 try/finally 里**（2026-10 复审修复）：Popen 之后若有意外异常穿出 `_extract`，Popen 析构不杀子进程、ffmpeg 成孤儿继续写帧；finally 保证任何路径都 terminate/有界 wait 收掉。`cancel()` 读 `self._process` 先局部捕获再判空（worker 收尾置 None 与主线程读侧的竞态窗口）。**`_reset_video_state` 对转换中同样拒绝**（与 `_load_video` 换片拒绝同语义）：路径框被手动清空不再半重置面板、与仍在写盘的 ffmpeg 互不相认。
- closeEvent 对探测线程只 cancel 不 wait（子进程不可中断，wait 必然白等）；实现 `is_close_deferred()` 配合 window_manager（见 AGENTS.md「窗口单例」行），延迟关闭收尾自删；showEvent 撤销未决的延迟关闭。
- **转换不再重新探测**（窗口 `_video_info` 作为构造参数传入 `_ExtractWorker`，原 worker 从零重探最坏多等一次全片解码、且两次帧数可能不一致致进度条对不上）。

## 相机区

- 单相机自动选中、多相机走选择对话框，两条路都经 `_set_selected_camera` → `_refresh_camera_res` 同步分辨率行。
- **分辨率是宽/高两个独立输入框**（用户指定，不用"宽x高"合并框），显示所选相机 `resx`/`resy`（标准 cam 的分辨率就是这一对参数、无单独 `res` 参数，hython 实测），「确定」经 `parse_dimension` 逐框校验（1~5 位正整数）后写回。**写回捕 `hou.Error` 而非仅 OperationFailed**（2026-10 复审修复）：锁定参数（手动 Lock/锁定 HDA 实例）抛的 PermissionError 是兄弟类，漏捕会让异常穿出 Qt 槽、界面零反馈。
- **「预设」下拉按钮在「确定」前**（QPushButton 挂 QMenu，`RESOLUTION_PRESETS` 常量表：1280×720~4096×2160 共 7 档），点选只把值填进宽/高两框、写回仍走「确定」。
- **`showEvent` 里必须重读相机（2026-11 用户拍板，实测修复"隐藏期删掉的相机重开还显示"）**：走 `_refresh_camera_selection`——所选路径在场景中仍存在 → 保留显式选择并刷新分辨率行（隐藏期间分辨率可能已在 Houdini 里被改，只在选择相机时刷新会一直显示旧值）；**已删除/为空 → 清残留路径 + `_reset_res_row`，再按"场景恰好一个相机自动选中"规则重选**（与构建期 `_auto_select_camera` 同一规则），0 个或多个相机保持未选。无 hou（无头）按"无场景"处理清残留（smoke 假 hou 打桩固化三相位：保留/改选/清空）。showEvent 同时清掉上次会话遗留的状态栏提示（如"已设置 … 分辨率"，用户指定不带到重开后的面板）。
- 无相机/相机已删/参数缺失时输入框与按钮禁用，写回成功后状态栏绿色反馈。
- **相机查找走 `nodeType(objNodeTypeCategory, "cam").instances()`**（原 allSubChildren() 递归全场景且在窗口构造期调用，大场景卡顿数秒）。
- **相机选择对话框下拉直接列完整路径**（按 basename 反查 index 在重名相机下永远命中第一个、分辨率写错相机）。

## 完成后写相机背景

- 转换完成后写所选相机 `vm_background`（用开工快照的原始目录文本构建路径，**目录部分经 `expand_houdini_path` 展开成绝对路径再填入**——2026-11 用户指定，工程挪动后背景不悬空；basename 原样保留，`expandString` 在这里会把序列标记展开成当前帧号、背景退化成单帧）**并确保 `vm_bgenable`=1**（启用背景，用户指定）。
- **basename 帧号走 padzero+clamp 表达式（2026-12 用户指定，H21/H22 hython 双版实证）**：`` `padzero(位数,clamp($F位数,首,末))` ``（如 `` cam.`padzero(4,clamp($F4,12,53))`.jpg ``）——播放条超出序列范围时背景钳在首/末帧而不是空白（旧 `$F4` 形态在范围外找不到文件、背景消失）。首末帧 = **本次实际写出帧号范围**（`_last_start_frame` 快照 + `done` 信号的 frames_done 推导，转换期间用户改 UI 不影响——与目录/前缀快照同一契约）；位数沿用帧号位数（clamp 内 `$F<pad>` 取数值帧号）。padzero 溢出不截断（`padzero(4,12000)`→"12000"）与 ffmpeg `%04d` 一致，起始帧+总帧数超位时背景仍与文件名对得上（「帧号位数不足」弹窗里旧"背景路径会失配"的说法随此删除）。范围快照缺失的异常路径回退旧 `$F<pad>` 形态（smoke 两条分支都锁）。
- **首尾越界水印帧（2026-12 新增，默认开，用户痛点：clamp 后出界无感知）**：输出设置勾选项，转换成功后 `_write_marker_frames` 在真帧范围前后各外扩一帧——相邻真帧打底 + 风格 B 上下横幅水印（2026-12 用户从三风格样张中选定；上条「<<< 序列外（首帧之前）· 画面为第 N 帧」/「>>> 序列外（末帧之后）…」，下条「真实序列 … – …」+ 右侧 OUT OF RANGE；只画两条横幅、画面主体零遮挡）。机制要点：
  - **clamp 范围由纯函数 `marker_bounds()` 统一给出**（完成回调与写帧共用）：markers=True 时 [首-1, 末+1]，首尾两侧恒各外扩一帧——**2026-12 起始帧 0 也外扩到 -1**：旧「起始帧 0 首侧不外扩」特例的理由"负帧号文件名无意义"随负帧号支持失效，`marker_plan` 恒排两项。
  - **与相机选择无关**：marker 属于序列产物本身，`_on_extract_finished` 里在相机背景写回之前执行；底图 = 相邻真帧（`QImage` 读 → `draw_marker_banners` → JPG 重编码，质量用 `_last_quality` 快照，与输出设置一致）；底图缺失/写出失败计入失败列表 → `_show_status_hint` 黄字（vm_background 同口径，不绑架主流程），全部成功时状态文案追加「（含首尾越界水印帧）」。
  - **横幅配色为数值 QColor（无裸 hex，token lint 合规）**：暗红底 `(120,12,12,218)` 白字 + 亮红 `(255,82,82)` 强调——烤进图像内容非 UI chrome，暗红底白字对比 ≈9:1 压得住任意明暗画面，不用 ERROR token（亮橙底白字对比不足）；218 alpha 是用户选定样张的微透观感，勿改纯色。字体 Microsoft YaHei（`addApplicationFont(C:/Windows/Fonts/msyhbd.ttc)` 失败走 Qt 回退链，`_MARKER_FONT_LOADED` 幂等）。
  - **marker 与真帧同前缀同模式**：旧序列 `.bak` 让位/取消还原机制天然覆盖上一轮 marker；本工具「文件夹拖入」、MPlay `seqls` 等按序号扫描的下游会把它们当真帧（勾选项 tooltip 已说明，用户知情接受）。marker 槽位文件名 `str(n).zfill(padding)` 与 ffmpeg `%0Nd` 同为"不足补零、超位自然宽度"，溢出场景不失配；负帧号同样一致（`str(-5).zfill(4)` 与 `"%04d" % -5` 同为 `-005`）。
  - **测试**：smoke 固化 `marker_bounds` 七例（含起始帧 0、负起始帧与单帧序列）+ 横幅四角特征断言（218 alpha 叠底非纯色，按红高绿蓝低判定）+ 画面主体中心像素不被改写 + 底图缺失失败路径（无头必走）+ IO 成功路径按 qjpeg 能力分流（裸环境无 qjpeg 跳过，GUI 会话完整）。
- **该步骤只捕 ImportError 曾让锁定参数的 PermissionError 掀翻 `_on_extract_finished`、"完成"弹窗永不出现**——现补 except Exception + 状态栏黄字（帧已导出，装饰性步骤失败不绑架主流程）。
- **缺帧序列提前结束判为失败（2026-11 复审修复）**：image2 在缺口断流且 rc=0（既有记录），旧版当"成功"收尾会把全部旧序列 `.bak` 清掉——缺口后的原始帧不可恢复。现 `_ExtractWorker` 检测 `frames_done < 帧号完整范围` 走 error 路径，`_on_extract_error` 还原备份；缺口前已写帧留在输出目录由提示说明。
- **让位失败即中止转换（同批复审）**：任一旧文件 `.bak` 让位/崩溃备份保底改名失败时，旧版只记日志继续带 `-y` 开工——失败文件无备份、取消时不可恢复。现中止整次转换、还原已让位文件并弹窗列出失败路径。
- **相机行「匹配素材分辨率」**（2026-11 新增）：一键把所选相机 resx/resy 直设为当前素材探测宽高（信息面板同源），消除"背景图与相机分辨率不一致被拉伸"的手工对齐。写回与分辨率行「确定」同款（直改 + hou.Error 兜住锁定参数 PermissionError）——两个按钮行为一致，均**未用** `follow_parm_reference=False`（与 vm_background 的写法有意不同：resx/resy 写回沿用「确定」既有语义）；素材未加载/未选相机/相机已删走 dialogs.warn 提示；成功同步分辨率两框与状态栏。**按钮可用态由 `_update_match_btn_state` 管理**（用户拍板）：未选相机或素材宽高未就绪灰置，接线点 = 选相机/探测完成（_on_probe_ready）/清空素材（_reset_video_state）/装载换片（_load_media 与 _load_still_sequence）+ 构建末尾；相机路径在但节点已删不做灰置判定（点击走"已不存在"提示兜底）。灰置**外观**靠 `QPushButton#presetBtn:disabled` QSS 规则（曾缺失：setEnabled 只断交互，QSS 未指定 disabled 外观时沿用正常配色，按钮看起来没灰——smoke 固化规则存在）。smoke 假 hou 注入（hou.Error 类 + node/parm 打桩）固化写回、灰置翻转与四分支提示。
- **旧序列弹窗「替换 / 取消」（2026-12 用户定稿）**：`_on_convert` 扫到同前缀旧序列（`_find_stale_sequence_files` 返回 `[(路径, 帧号)]`，帧号不限位数、只供弹窗展示范围）即弹 `dialogs.choice(["替换", "取消"], primary=0)`，替换旧版「确认 = 让位 / 取消 = 不让位、ffmpeg `-y` 逐帧覆盖」语义。帧号不限位数且可为负、只供弹窗展示范围；范围分隔用 `~`（`-100–100` 里负号与连接号难分）。
  - **「替换」= 整个旧序列全部移除后再写新序列，不论帧号范围**：旧 1–100、新 10–20 时，新序列没覆盖到的 1–9 与 21–100 也一并清掉——`_cleanup_stale_baks` 删的是 `_stale_baks` 全量、从不与新序列帧范围比对，这是用户明确要求的行为，勿"优化"成只删重叠帧。只动同前缀序列文件（`前缀.数字.jpg`），输出目录本身与目录下其他序列不碰。
  - **「取消」= 不做任何处理直接 return**：不开工、不改名、无状态提示。
  - **"移除"的实现仍是改名 `.bak` 让位**（成功才真删、转换中途取消/失败原样还原），不是开工前硬删——终态与硬删一致（目录里旧序列一个不留），但保留了失败可回滚。
  - 弹窗标题「输出目录已有旧序列」，正文带旧序列帧号范围与文件数；Enter 走默认按钮「替换」，Esc/关窗映射「取消」。
  - `dialogs.choice` 的 `primary` 参数为此新增：下标按钮标 `htRole=primary` + NoFocus（与 `question` 的「确认」同语言——不标的话默认按钮持焦、焦点环从打开就常亮）；默认 None 全部普通按钮，Automation 冲突三选不变。
  - smoke：替身 worker（QObject + 同名信号，不跑 ffmpeg）直驱 `_on_convert`——取消零改动 / 替换成功后范围外旧帧删净 / 中途失败逐字节还原 / 无旧序列不弹窗。

## 负帧号（2026-12 新增）

Houdini 帧范围允许负帧（`$RFSTART` 可为负），此前起始帧数值框下限是 0（负的 `$RFSTART` 默认值被钳成 0）且各处帧号正则只认 `\d+`。用户要求跟上（如 -100 到 +100 的镜头）。

- **Houdini 侧事实（H22.0.429 hython 实证）**：`$F4` 对负帧的命名 = printf `%04d` 规则，**负号计入位宽**——`-5 → "-005"`、`-100 → "-100"`、`-1234 → "-1234"`（不截断）；`padzero(4, -5) → "-005"`，`padzero(4, clamp($F4,-106,-53))` 在负帧上逐帧求值正确，真实参数里的反引号表达式同样正确。所以相机背景表达式零改动，工具只要按同一规则产出文件名就对得上。Python 侧 `str(n).zfill(pad)` 与 `"%0*d" % (pad, n)` 对负数结果一致。
- **hffmpeg 7.1 的 image2 两侧都卡死在 0（本机实测）**：
  - muxer：`-start_number -5` 报 `Value -5.000000 for parameter 'start_number' out of range [0 - 2.14748e+09]`，零产出；
  - demuxer：`-start_number -2` 读 -002…0004 的序列只解出 5 帧（= 从 0000 起），负编号帧读不到；
  - 另：hffmpeg 没有 `lavfi` 与 `pipe` 协议（写探针要用磁盘上的 rawvideo 文件喂）；image2 的 `-start_number` **默认值是 1 不是 0**（探针造数时踩过）。
- **输出侧 = ffmpeg 从 0 临时编号写盘 + 收尾改名**：`_run_ffmpeg` 在进程收尾后（成功/取消/失败都走）调纯函数 `renumber_negative_start(output_dir, prefix, padding, start_frame)`，把 `前缀.\d+.jpg` 的临时帧按临时编号升序改名成真实帧号（临时编号 i = 真实帧号 start+i）。
  - **升序改名天然无撞名**：目标帧号 = i + start 恒小于 i，同名临时文件早已改走（-3 起时 0000→-003 先发生，之后 0003→0000 才轮到）。
  - **撞名或任一失败即逆序回滚并抛 OSError**，不留"半截临时编号 + 半截真实编号"；worker 捕后取消途中仍发「转换已取消」（否则「停止中…」等不到复位），其余报「输出帧改名失败」。目标已存在理论上不该发生——同前缀旧序列开工前已让位，所以 `_find_stale_sequence_files` 的正则必须认负编号（漏掉的旧负帧会挡住改名）。
  - 只改磁盘上实际存在的临时帧：取消/失败时已写出的帧同样带上真实帧号（与非负起始帧「取消后保留已写帧」同语义）；完成回调的水印帧、相机背景都按真实帧号找文件。
  - **「临时帧」的判定前提**：负起始帧运行期间目录里所有 `前缀.\d+.jpg` 都是本次的临时帧（开工前同前缀序列已全部让位、ffmpeg 是唯一写者、非负的真实帧名只在改名时产生）。
- **输入侧（首帧为负的序列）= concat 显式帧列表**：`_concat_input_args` 往临时目录 `houtools_vseq_*/frames.txt`（`TemporaryDirectory` with 块跑完即清，含启动失败/中途异常）写清单 → `-r 25 -f concat -safe 0 -i frames.txt`。
  - 配方与 MPlay 导出共用：`concat_text` / `concat_quote` **2026-12 从 `mplaytools/export.py` 下沉到 `videoseq/ffmpeg.py`**（共享模块、两边同名导入，热加载顺序安全）；`duration` 行与 `-r` 必须成对给，名义帧率 `_CONCAT_FPS = 25.0`。
  - **清单到第一个缺口为止**（纯函数 `sequence_files_until_gap`）——与 image2「缺帧即静默断流」同语义，缺口预检弹窗与收尾的缺帧判定对两条路径不变。
  - EXR 的 `-apply_trc` 排在 concat 输入之前同样生效：实测逐帧亮度与 image2 路径完全一致；PNG 逐帧等于输入；中文目录 + utf-8 列表实测可读。
  - 非负首帧的序列仍走原 image2 路径，零改动。
- **连带改动**：
  - 数值框范围 `-999999~999999`；
  - `_FRAME_NUM_RE` / `_frame_name_re`（`parse_sequence_pattern` 用）的帧号正则认 `-?\d+`；`parse_still_frame` 的位数含负号（`-002` → 4）；旧序列检测认 `-?\d+`；
  - **文件夹拖入的位数推断 max→min**：命名规则是 `%0Nd`（负号计入位宽），位数不足的帧自然加宽，最窄的名字才代表真实位数——`$F4` 下跨 ±1000 的负帧序列（`-1000` 5 字符、其余 4）取最宽会推出 `$F5`、对不上磁盘；
  - **水印帧取消「起始帧 0 首侧不外扩」特例**（理由"负帧号文件名无意义"已不成立，起始帧 0 现在也写 `-001` 槽位）；
  - 旧序列弹窗的范围分隔改 `~`；
  - 帧号位数不足的预检 `len(str(n)) > padding` 本就含负号，与实际文件名宽度一致，不用改。
- **测试**：smoke「videoseq negative frames OK」——改名纯函数（全量/部分/撞名回滚）+ concat 清单到缺口 + 三处解析认负编号 + 位数 min 推断 + 数值框 + 负编号旧帧进「替换」+ 假 Popen 顶替 ffmpeg 直驱 `_extract`（负起始帧从 0 写盘后改名 / 非负路径不变 / 中途停止已写帧带真实帧号 / concat 命令与清单内容、临时目录即清 / EXR 的 TRC 在输入之前 / 缺口按缺帧判失败）。
- **未在真实 Houdini GUI 里点过**（无头 + hffmpeg/hython 实测）。真机首次使用请留意：Houdini 文件选择器的折叠序列对负编号文件是否折叠成 `$F4`——折叠不了就拖文件夹或手输 `stem.$F4.ext` 模式，解析两条路都认负帧。
