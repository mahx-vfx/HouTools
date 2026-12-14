# Package Project（打包工程）

入口：`HouTools → Package Project`（主菜单 + 网络编辑器菜单各一条）。
代码：`houtools/package/paths.py`（纯逻辑：路径/分类/包名/参数前缀/场景指纹）、
`collect.py`（扫描 + 布局 + 统计 + 日志文本）、`window.py`（界面/等待遮罩）、
`houtools/ui/reveal.py`（资源管理器定位）、`houtools/tools/package_project.py`。

## 解决什么问题

Houdini 自带打包对"贴图散在 D 盘、缓存散在几个盘、绝对路径满地"的工程不够用；
渲染农场（Renderbus 这类）提交要求工程自带依赖、路径可移植。

本工具：**收文件 → 统一放进一个包目录 → 改可移植路径 → 另存到包目录 → 打 zip**。

## 扫描规则

- **候选来源 = `hou.fileReferences()`**（2026-12-07 用户拍板，与业界成熟
  提交工具同源；与旧启发式遍历的 hython 实测对比见工作日志）：
  引用枚举走官方 API——只收「文件引用」类型参数，类型准确、零误报。
  **普通字符串参数**（自定义 HDA 的 spare 路径参数）官方 API 不返回，
  **不再收录**。缓存族节点（File Cache / Labs File Cache / Vellum IO…）的
  `basedir` 是官方 API 恒返回的入口（连同 `descriptivelabel` 标签），据此
  触发 `_gather_filecache_node` 分流：按 basedir → file → sopoutput 顺序试
  `_filecache_action` 的既有分流，与旧全参数遍历等价；`descriptivelabel`
  （回显 `$HIPNAME.$OS_v1.$F4.bgeo.sc` 模板串）按参数名跳过
  （`_SKIP_PARM_NAMES`）。
- **缓存族判定 `_is_cache_family`**（2026-12-08 用户定稿：纯参数族判定）：
  节点同时有 `descriptivelabel` 与
  `filemethod/basedir/sopoutput` 之一。原因：File Cache / Labs File Cache /
  Vellum IO 是同一套缓存模板的家族（hython 实测三者参数族齐全），
  判定漏掉 `labs::filecache` / `vellumio`——其缓存此前被静默漏收
  （basedir 无扩展名被通用过滤丢、sopoutput 被当表达式驱动跳过）。
  `descriptivelabel` 非保留名，第三方 HDA 可能定义同名 spare 参数，所以
  必须与家族参数同时出现才认定；dopio 这类只有 `file` 的节点不受影响。
  判定同时接入 `_gather_ref` 的缓存分支（输出参数补充遍历对 labs/vellumio
  的 sopoutput 也走缓存分流，不再误报「表达式驱动」）。
- **输出参数补充遍历**：官方 API 实测不含 mantra 的 `vm_picture` 等输出
  参数（不是 FileReference 类型），而打包渲染输出是核心职责——仍按参数名
  （`_OUTPUT_PARMS` + `_EXTRA_OUTPUT_PARMS`）遍历启用节点补充收录，与官方
  API 结果按参数路径去重（`gather` 内 `handled` 集合，同一参数只收一次）。
- **官方 API 特有的跳过统计**（窗口 `_SKIP_LABELS` 已配文案，不静默）：
  `bypassed`（已禁用节点——官方 API 会返回 bypass 节点的参数，旧遍历是
  静默跳过）；`locked_hda`（锁定 HDA 内部——官方 API 会返回，参数不可
  改写所以维持不收，但依赖文件丢失这一事实现在可见）；`hda_def`
  （`Parm=None` 条目 = HDA 定义文件本体 `.hda` 安装源，改写不了也复制不
  出可移植引用）。官方 API 不可用（无头测试的假 hou / 异常）时回退旧的
  「全字符串参数遍历」逻辑（`gather` 内 `official is None` 分支）。
- **只扫启用节点**：`isBypassed()` 为真的跳过（**网络容器没有这个方法，必须
  getattr 探测**——`_node_bypassed`/`_node_locked`，否则 `/obj`、`/out`
  一抛异常整棵子树都收不到）；locked HDA 内部跳过。
- **收三类来源**（全部会复制、全部会改写）：
  - 包外绝对路径；
  - `$HIP` 内绝对路径；
  - `$HIP/…` 或相对路径（Houdini 自己写出的 `$HIP/geo/*.bgeo.sc` 属于这类）。
- **只收用户改过的参数**：`parm.isAtDefault()` 为真 → 是 Houdini 内置默认值
  （如 `karma/hoseksolarmap.rat`），跳过。filecache 的 `basedir` 例外——默认值
  也收，因为那代表用户实际写出的缓存目录。
- **输入引用：手动填了就收**（文件不存在也收，标"缺失"、打包时跳过不改写）。
- **filecache 分流收录**（2026-12-07 用户定稿，`_filecache_action`）：
  `sopoutput` 是唯一权威输出路径（求值即终值）。① sopoutput 非官方默认
  （`isAtDefault()` 假 = 用户接管，改值或改表达式都算）→ 只收 sopoutput
  整条路径：静态接管走通用帧模板掩码、照常改写；表达式接管标
  `expr_locked`（收录+复制照常，改写走窗口 `_reclaim_sopoutput` 收回
  通道：恢复默认表达式 → filemethod=1 → 帧模板写进 file，见
  `_gather_filecache_override`）。② 默认表达式仍在 → 按 `filemethod`
  分流：≠0（直接模式 Explicit）收 `file` 整条路径（走通用输出通道，
  `isAtDefault` 默认值跳过仍生效）；=0/缺参数（组合模式 Constructed 或
  老版本变体，能力探测）收 `basedir`：真实路径按 `sopoutput` 求值拿
  首帧 → `_frames_from_path()` glob 整段帧 → 改写目标定为 `basedir`
  （目录改写，basename/版本子目录随复制保真）。下游
  `chs("…/sopoutput")` 引用会跟着新 basedir 自动走。
- **UDIM 贴图**（2026-11-19 修复）：`texture.<UDIM>.exr` 与 `$F` 分开处理——
  按 4 位 Tile 号（1001–1999）严格枚举同目录文件、复制全部 Tile，参数里
  保留 `<UDIM>` 模板（改写只换目录）。
- **glob 正则必须统一正斜杠**（`collect._norm_slash()`）：`$HIP` 展开是正斜杠，而 Windows `glob.glob` 返回的最后一段可能是反斜杠（`os.path.join` 拼 basename 所致）；混合分隔符会让 `_digit_files`/`_udim_files` 一条都不中、全部误判「缺失」。pattern 与 glob 结果都先归一成正斜杠再匹配。
- **两段式扫描**（2026-11-19 修复）：`gather()` 主线程只读 HOM（节点/参数/
  展开），`resolve()` 只做 isfile/glob/isdir 并跑在 `_ScanWorker` QThread——
  大工程/网络盘扫描不再阻塞界面；`collect()` 是两者串联（无窗口调用）。
- **其它输出参数**（`sopoutput` / `vm_picture` / `picture` / `outputimage`，以及
  `dcmfilename` / `productName` / `savepath` / `soho_diskfile` 这类语义输出）
  只收**已落盘**的（未落盘输出不复制也不改写，列出来只是缺失行——「含空输出路径」勾选已移除）。
- **挡住非文件值**（2026-12-08 起）：启发式 `_looks_like_file_path` 已删除，
  由白名单后缀判定天然承担——节点路径（`/obj/...`）、目录值、`shfs:`/`op:`
  协议值、菜单文本都没有白名单后缀，进不了列表。POSIX 形态绝对路径
  （`/mnt/proj/a.jpg`：Windows 上 `os.path.isabs` 返 False、Houdini 视为绝对）
  的兼容语义保留在 `is_absolute_like`/`needs_packaging`
  （同 filecache_abs_path._is_abs）；`_looks_like_node_path` 只保留给
  `resolve` 层 `_is_noise` 用。
- **`$HFS` / `$HH` 引用保留在列表**（2026-11 约定"满足条件的都要出现"）：
  Houdini 安装目录里的贴图/示例文件也会列出，是否打包进包由勾选决定；
  缺失的 `$HFS` 外部路径同样以"缺失"呈现。
- **内置引用标注**（2026-11-20 实测反馈）：`$HH` = `$HFS/houdini`，
  例如 `$HH/geo/defgeo.bgeo` 是 Houdini 自带默认几何体，展开成
  `C:/PROGRA~1/SIDEEF~1/HOUDIN~1.466/...` 短路径名，被 `flatten_dir()` 展平后
  会生成 `C_PROGRA~1_SIDEEF~1_HOU…` 这种目录名。明确选择**保留现状**
  （仍列出、仍可打包），但状态列加「内置 · 」前缀、状态栏显示内置计数、
  tooltip 说明"非工程素材，取消勾选即可不打包"，避免误认成工程文件。
  判定用纯函数 `paths.is_builtin_ref()`（匹配 `$HH/`、`${HFS}` 等前缀），
  经 `Candidate.builtin` → `Ref.builtin` 传递。
- **反引号表达式**：整值都是表达式的参数（`` `chs("../x")` ``，`raw.startswith("`")`）
  不碰——展开即冻结，改写等于破坏表达式。
- **帧号由内嵌表达式算出**（2026-12-06 用户实测修复）：
  ``cam.`padzero(4,clamp($F4,950,1099))`.jpg``（Video to Sequence 给相机背景写的
  格式）此前被误判「引用缺失」——`mask_frame_tokens` 把表达式里的 `$F4` 也换成了
  MARKER，而 `hou.text.expandString` 对反引号整段求值，
  `padzero(4,clamp(__HTFRAME__,…))` 求值失败、展开成 `cam..jpg`。现行规则：
  - `paths.mask_frame_tokens` 只遮罩**反引号之外**的帧模板（`split_backtick_exprs`
    切分；落单的反引号不构成表达式）；
  - 帧模板只出现在表达式里 → `collect._expand_expr_frame`：不走模板遮罩，按当前帧
    `parm.evalAsString()` 取具体文件，`expr_tail` 记原始值的文件名段
    （`paths.expr_file_tail`）；`resolve()` 用 `_expr_frame_files` 按文件名段结构
    glob 整段帧——最后一个表达式之后的静态尾部 + 末尾数字段，所以
    ``shot_`padzero(4,$F)`_beauty.exr`` 这种帧号后带字符的命名也收全
    （`_frames_from_path` 会把它当成单个文件）；
  - 改写目标 = `<前缀>/<子目录>/<expr_tail>`：表达式原样保留、只换目录
    （`parm.set()` 写回带反引号的值后表达式仍逐帧生效，hython 实证）；
  - 拒绝并计入「表达式驱动」跳过统计：表达式内外都有帧模板；表达式含路径分隔符
    （``chs("sub/a")`` 可能算出目录，保留文件名段会指不到复制落点）；没有
    表达式外的分隔符（无文件名段可保留）。
- **表达式驱动参数拒绝**（2026-11 复审补充）：`parm.keyframes()` 非空 → 跳过
  （对齐 filecache_abs_path 的拒绝语义）——`parm.set()` 不覆盖已有表达式
  （paste_bbox 实测），对表达式参数写静态值只会虚报"改写成功"而表达式继续
  生效。filecache 的 `basedir` 同样检查（`sopoutput` 求值不受影响——那是读
  不是写）。filecache 的 `file`/`basename` 常是表达式驱动属正常形态，不做
  此检查（本来就不改写它们）。**唯一例外**（2026-12-07）：被用户表达式
  接管（非官方默认）的 sopoutput 仍收录（标 `expr_locked`，表格状态列
  「表达式接管 · N 个文件」），改写走**收回标准机制**
  （`_reclaim_sopoutput`）：`revertToDefaults()` 恢复官方默认表达式 →
  `filemethod` 置 1（直接模式）→ 整条包内路径写进 `file`（帧模板由整段
  缓存经 `_frame_template_from_files` 反推：等宽带前导零 → `$F<宽>`、
  无前导零含宽窄不一 → `$F`、结构不自洽 → 冻结首帧）。**负帧号**
  （2026-12-07 用户实测 bug）：数字段必须含可选负号——Houdini `$F4`
  写负帧是 `-001`，负号计入位宽（hython 实证）；`_FRAME_NAME_RE` /
  `_digit_files` / `_frame_template_from_files` 三处正则同步用 `-?\d+`，
  负号归进数字段而不是 stem。此前 `shot.-003/-002/-001` 被反推成 `$F3`
  （宽度少算负号），正负混排还因 stem 不同而直接冻结首帧。revert 后
  `isAtDefault()` 仍为假 = 没恢复成功，按改写失败如实上报，不虚报成功。
  执行日志逐条注明收回动作。
- **扩展名白名单**（2026-12-08 用户定稿：判定改为白名单制，推翻排除列表
  与更早的启发式）：`_gather_ref` 对原始值做
  `paths.is_whitelisted()`（整条路径小写 endswith `WHITELIST_SUFFIXES`，
  **72 项** = 参考清单 52 项 + 用户确认补漏 20 项：`.usdc/.bgeo.gz/
  .geo.sc/.sim/.pc/.dpx/.bmp/.dds/.ptex/.picnc/.mp4/.mov/.avi` +
  脚本配置类 `.py/.pyc/.json/.xml/.yaml/.ini/.cfg`【恢复 12-07「不排
  除」拍板】）→ 不在名单
  `(None, "unlisted")` 计入「未识别后缀」统计。已删除：
  `paths.EXCLUDED_SUFFIXES`/`EXCLUDED_FILENAMES`/`is_excluded_file`、
  `collect._looks_like_file_path`、`collect._SKIP_PARM_NAMES`（参数名名单
  一并推翻——`descriptivelabel` 在缓存族节点上经分流进入现值展示，
  非缓存节点上的它是表达式参数走 `expr` 桶；`rendergallerysource` 的
  `.db` 后缀不在白名单自然被挡）。节点路径/目录/协议值没有白名单后缀，
  天然被挡，`_looks_like_node_path` 只保留给 `resolve` 层 `_is_noise` 用。
  两张表（白名单 + 输出参数名）已写进 About 手册，需维护。
- **深度扫描输出参数（勾选制）**（2026-12-08 用户定稿）：输出参数补充
  遍历默认**关闭**——官方 API + HDA 层已覆盖常规依赖；面板勾「深度扫描
  输出参数」后 `gather(..., deep_output=True)` 才按参数名
  （`sopoutput`/`vm_picture`/`picture`/`outputimage`/`copoutput`/
  `lopoutput`/`outputfile`/`soutputfile` 及 `_EXTRA_OUTPUT_PARMS`）遍历
  启用节点补漏（官方 API 对 `/out` Driver 节点失明——实测连文件引用
  类型的 `sopoutput` 也不返回，全类型注册表 37 个类型带 `sopoutput`）。
- **HDA 层 `_gather_hda_layer`**（2026-12-08 用户定稿）：
  ① **定义文件收录**：非出厂 HDA 类型（`definition().libraryFilePath()`
  不在 `$HFS` 出厂目录、也不是内嵌在当前 hip 里的定义——内嵌用"库路径
  以 `.hip` 结尾"识别）在场景中有实例（`nodeType.instances()`，不遍历
  节点树）→ `.hda` 定义文件作为依赖收录。这类行 `parm_name` 为空——
  无参数可改写（`_rewrite_parms` 跳过，仅复制进 hda/ 分类），`node_path`
  取首个实例（双击可跳转），状态列标「HDA 定义」，打包日志/扫描报告的
  标签为「节点路径（HDA 定义）」。同一库文件被多个类型使用时只出一行。
  **Labs 等 SideFX 官方包整包排除**（2026-12-08 用户拍板）：库路径位于
  `sidefx_packages` 目录下的定义不出文件行、实例不做字符串扫描——Labs
  库是单个大 .hda，跟着任意 Labs 节点整库带上不合理；Labs 节点自身的
  文件引用参数仍由官方 API 覆盖。
  **HDA 定义内嵌**（2026-12-08 用户定稿）：文件复制只解决了"带走"，hip
  里没有加载路径可改写——跨机器打开定义加载不到、资产仍是丢失态。打包
  落写阶段对勾选的 HDA 行执行 `definition.copyToHDAFile("Embedded")` +
  `definitionsInFile("Embedded")` 逐个 `setIsPreferred(True)`（SideFX 官方
  论坛确认的做法），定义随打包 hip 自带；hython 跨会话实测：删除原
  .hda 后新会话打开打包 hip，节点/类型/定义全部正常（来源 Embedded）。
  内嵌与复制相互独立——复制失败仍内嵌（保住工程可打开性优先）；失败
  逐条记入结果面板并计入失败状态。
  ② **实例定向字符串扫描**：官方 API 不返回普通 String 参数，自定义 HDA
  的 spare 路径参数靠这层补回——只扫非出厂 HDA 实例（`nodeType.
  instances()`），FileReference 类型的参数排除（官方 API 已覆盖），
  bypassed/locked 实例跳过（官方层已计数），结果经 `handled` 与官方 API
  去重。**注意**：`_gather_ref` 的缓存分流只拦截族内三个参数名
  （basedir/file/sopoutput）——缓存族实例上的 spare 参数必须落到通用
  处理，不能被分流吞掉（labs::filecache 实测踩过：spare 被吞后改为
  按参数名拦截）。官方 API 的 `Parm=None` 条目（原 `hda_def` 计数桶）
  已由本层文件行取代，桶删除。已知取舍：Labs 库是单个大 .hda，用到
  任意 Labs 节点就会整库列出（由勾选决定是否打包）。
- **loadfromdisk 过滤**（2026-12-08 用户定稿）：缓存族节点只有
  `loadfromdisk == 1`（Load from Disk 勾选，读盘模式）才收录——读盘模式
  的文件才是工程依赖；写模式节点 cook 时会重新生成缓存，磁盘上的现成
  文件不是依赖。跳过计入 `cache_write`（窗口文案「未开启读取缓存」），
  每个节点只计一次（官方 API 对同一节点返回多条入口）。参数缺失的老
  变体按收录处理（保守不丢依赖）。落点：`_gather_filecache_node` 入口
  （官方路由）+ `_gather_ref` 缓存分支（输出遍历/HDA 层，静默跳过）。
- **跳过统计按原因分桶**：`collect()` 返回 (refs, skip_stats)，只统计"像文件
  路径但被排除"的参数——noise（目录/记账路径）、not_written（未落盘输出）、
  expr（表达式驱动）、unlisted（未识别后缀）、cache_write（未开启读取缓存）；
  不再把 label/comment 这类
  无关注算进"跳过"（此前数字虚大无意义）。结果面板按原因分列。

## 包目录与目标写法

**按文件类型分类（约定）**：包内不再有统一 `assets/` 层，
顶层直接是 Houdini 官方 New Project 目录，解压后即可当工程用：

```
<包根>/<包名>/<类型>/<原始目录或展平目录>/<文件名>
类型 ∈ geo / hda / sim / abc / tex / render / flip / scripts / other
```

- `paths.category_for(path, kind)` 按扩展名 + 引用语义归类：几何 `.bgeo[.sc]`/
  `.vdb`/`.obj`/`.usd` → `geo`；`.abc` → `abc`；`.sim` → `sim`；HDA → `hda`；
  图片/序列按引用语义——输入贴图 → `tex`，渲染输出 → `render`；视频 → `flip`；
  脚本 → `scripts`；其余 → `other`。`.bgeo.sc` 双扩展名整链匹配，不误判成 `.sc`。
- `paths.category_subdir_for()` 生成 `<类型>[/<原始目录>]`：素材在 `$HIP` 内
  保留相对目录（`$HIP/geo/shot.bgeo.sc` → `geo/shot.bgeo.sc`，类型与首段同名
  不重复）；包外素材展平（`D:\proj\tex\x.jpg` → `tex/D_proj_tex/x.jpg`）。
- **兼容模式**：`collect.build_layout(..., by_category=False)` 保留旧的
  `assets/<展平目录>/` 布局供无窗口调用/测试；窗口固定用 `by_category=True`。
- **目标唯一性**（2026-11-19 修复）：`collect.build_layout()` 统一生成
  「每条引用的改写目标 + 复制计划」。不同源目录展平后重名（如
  `D:\proj\foo\bar` 与 `D:\proj_foo\bar` 都得到 `D_proj_foo_bar`）时，后来
  的自动加 `_2/_3`，复制目标和参数改写目标共用这份映射——不会再静默覆盖。

- **包根**：`$HIP` / `$JOB`，默认都输出到当前工程目录，都可在界面共用
  的「输出目录」输入框自定义任意绝对目录。详见下节《包根与输出目录规则》。
- **包名**：默认取 **工程名 + `-pack`**（如 `shot_v001-pack`，无 hou/未保存时
  回落 `ht_package`），可改；**输入必须过 `paths.sanitize_pkg_name`**——
  包名直接进 `os.path.join(base, pkg, ...)`，不净化的话 `..`、含 `/` 的输入会
  写出包根之外，Windows 禁用符与保留设备名让复制/zip 报错。非法字符换 `_`、
  剥首尾点、避开 CON/NUL/COM1…，空值回落默认名。
- **参数改写按「包根选项」区分**（纯函数在 `paths.target_prefix(root, pkg)`，
  窗口 `_target_prefix()` 调它；2026-11-21 起生成方式固定另存）：

  | 包根选项 | 打包后参数前缀 |
  |---|---|
  | `$HIP` | `$HIP/<类型>/…`（**不带包名**） |
  | `$JOB` | `$JOB/<包名>/<类型>/…` |

  `$HIP` 省略包名是因为 hip 另存进 `<原 $HIP>/<包名>/` 后会话的 `$HIP`
  变成包目录，再带一层包名会得到 `<包目录>/<包名>/…`（多一级、读取不到）。
  `$JOB` 是工具在打包时用 `putenv` 固定的会话变量，不随另存变化，必须带
  包名才指向包目录。两种写法都随包可移植。帧模板 `$F4` 原样保留；帧号由内嵌
  表达式算出的序列保留原始文件名段（含反引号表达式，见扫描规则），只换目录。

## 打包日志

打包完成后（`_on_copy_done`，成功/失败都写）由 `collect.build_package_log()`
生成纯文本明细，写入 `<包根>/<包名>/H<版本>_<工程名>_pack_log.txt`（UTF-8），随包目录一起
被 zip 归档。首部：时间戳行「…由开源工具 HouTools · Package Project 打包生成」
（window 拼时间戳）+ 仓库地址行（`collect.REPO_URL` 常量，标明打包来源）；
其后包目录/包名/Houdini 版本（`hou.applicationVersionString()`，window 注入，
标记打包所用版本）/包根前缀、逐条引用
（节点:参数 → 源 → 目标）、复制计划、改名说明、失败项、汇总。复制计划经
`collect.compact_copy_plan(plan)` 聚合：同一对（源目录 → 目标目录）合并成
一行 + 文件数（`D:\...\v1 -> <包>\geo\...\v1（50 个文件）`），散文件保持
逐条，150 帧序列不再刷几百行。写日志失败只在结果面板记一条，不改变打包
成功/失败判定。

## 等待动画与场景切换

- 扫描的文件系统检查阶段（`_ScanWorker`，后台线程）显示 `_ScanBusyOverlay`
  全窗口半透明遮罩 + marquee 进度条，避免"扫描中…"文字太小让人以为卡死。
  遮罩会吞鼠标事件，底部按钮点不到——2026-11-21 起遮罩上另放「暂停 / 中断」
  两颗按钮，连到窗口同一组槽（`set_paused` / `set_aborting` / `reset`）。
- 窗口经 window_manager 跨工程复用；`_sync_scene()` 用
  `paths.scene_signature()` 比对场景指纹，new/open 不同工程后清空上一工程的
  **表格行**/日志/扫描结果/包名复位，防止残留（实测反馈：
  切换工程后窗口仍保留原工程路径）。
- **触发时机**（旧版只在「点扫描 / 窗口显示」检查，切工程时窗口开着就漏了）：
  显示时、点扫描时、以及窗口内 `_scene_poll`（`QTimer`，1.2s）空闲轮询。
  用窗口内 QTimer 而非 `hou.hipFile.addEventCallback` 全局回调——后者在
  Reload / 窗口销毁后会残留对已删除 Qt 对象的引用（RuntimeError 崩溃），
  QTimer 的 parent 是本窗口、随之销毁，零生命周期风险。
- **坑：另存到包目录的 save-as 会改 hipFile.path()**，会被误判成"用户切换
  工程"，导致刚打包完列表被清空、`_pack_session` 作废、「打包+zip」自动压缩不可用。
  `_save_scene()` 保存成功后立即把 `_scene_sig` 同步到新指纹来抑制。
- 切换后日志打印两条：旧工程 → 新工程路径、清空了多少条引用 + zip 已失效提示。
- **「重置」按钮（2026-11-21 三次反馈）**：扫描完成后也能手动清空列表。
  `_on_reset()` 调 `_clear_results()`，与 `_sync_scene()` 换工程清理**共用**同一套
  状态复位（refs/targets/plan/notes/checked/pack_session/
  zip_after_apply/hip_dir + `setRowCount(0)` + 清日志 + 复位包名/状态/hint），
  但**不动 `_scene_sig`**（不是换工程）；worker 运行中拒绝清空并给提示。
  扫描按钮旁的 muted 注释「未启用节点将不被扫描」是同一轮加的提示。
- 待复制文件数/体积由 `collect.selection_summary()` 按当前勾选实时重算，
  取消勾选某项后立即减少（实测反馈该项曾不更新）。
- **行颜色**（2026-12-07 两轮改版，现行规则以第二轮为准）：成功色
  `SUCCESS_TEXT`（墨青橙 = 浅电光蓝、曜黑橙 = 薄荷绿，随主题走，不新建
  色卡）判定 = **参数写法可移植（`paths.is_portable_ref`：`$HIP`/`$JOB`
  相对形式或纯相对路径）且文件存在**——2026-12-07 用户拍板，不再看物理
  位置 `in_hip`：文件在 `$HIP` 内但参数写绝对路径的行用正文色 TEXT（写法
  本身不可移植）；`$HIP 内`/`包外` 前缀仍按 `in_hip`（物理位置）显示。
  缺失行 ERROR_TEXT 红；表达式接管行统一 WARNING_TEXT（写法是表达式
  源码、可移植性无法静态判定，且打包会替换用户表达式——不再按 `in_hip`
  给成功色）；「内置 · 」前缀不变。
- **首次打开无初始焦点**（2026-12-07，三次迭代）：Qt 在窗口**激活**时若未
  指定焦点控件，自动抓 tab 序第一个可聚焦控件（顶部的包根下拉）——焦点
  分派晚于 showEvent，事后清只能"焦点闪现后被清掉"。现行做法两层：
  ① 构造末尾对顶层窗口 `self.setFocus()`——Qt 语义是"窗口激活时把焦点给
  调 setFocus 的控件"，窗口自己占住焦点位，任何子控件从第一帧都没有焦点
  （PySide6 offscreen 双 case 实测：不设 → 焦点落 combo；设 → 落窗口自身）；
  ② `showEvent` 起 `_clear_initial_focus` 有界重试（100 拍）作保险丝：
  每拍查 `QApplication.focusWidget()`，焦点在窗口自身/无焦点直接收尾，
  落在本窗口子控件（自占失效的环境兜底）就 `clearFocus()`，未激活则下一拍
  再试。不能在 showEvent 里直接清——焦点分派发生在其后，直接清会被覆盖。
- **布局冲突同样按勾选集合重算**（2026-12-02 审查修复，`_selected_conflicts()`）：
  按钮门控与 `_on_apply` 都只认勾选引用产生的冲突——未勾选的问题行
  （缓存文件越出 basedir、同源多目标等）不再阻断其余引用的打包；
  `_refresh_targets` 仍按全量引用算布局，只喂表格「打包后参数值」列
  （展示与门控分离）。详见「等待动画与场景切换」与「线程模型」节。
- `flatten_dir()` 只对包外素材使用（按源目录分文件夹，不丢可读性）。
- filecache **组合模式（filemethod=0）**改的是**目录参数** `basedir`：
  `$HIP/geo` → `$HIP/geo/<类型>/…`
  （包根 `$HIP`，不带包名）或 `$JOB/<包名>/geo/<类型>/…`（包根 `$JOB`），
  复制时保持 `geo/<basename>/v1/...` 的相对结构，所以 `sopoutput` 拼接结果
  正好落在新位置。直接模式（filemethod≠0）与 sopoutput 被接管的场景改的是
  整条路径参数（`file`/`sopoutput`），走通用输出通道。
- **参数现值展示**（2026-12-08 用户定稿，取代 2026-11-20 的「纯 basedir
  原文」）：`Ref.raw` 只用于表格「参数现值」列与打包日志「源」，扫描/复制
  一律走 `expanded` / `abs_path` / `basedir`，与 `raw` 解耦。filecache 各
  通道的 raw：**组合模式** = `basedir` 原文 + `descriptivelabel` 求值拼出
  完整缓存路径模式（`$HIP/geo/$HIPNAME.$OS_v1.$F4.bgeo.sc`，两个都是节点
  真实参数值；descriptivelabel 是表达式参数，unexpandedString 抛
  OperationFailed，走 evalAsString；求值结果已含分隔符就单独用；老版本
  变体没有该参数回落 basedir 原文）；**直接模式** = `file` 原文（本来就是
  完整路径）；**sopoutput 接管** = override 通道自有的展示（不动）。
  打包日志对目录参数额外打一行「扫描: <绝对路径>」，保留帧序列 glob 命中
  的排查信息。
- 同一个文件被多个参数引用时只复制一次（`copy_plan` 以源绝对路径为键）。

## 生成方式（固定单一方式）

约定删除「覆盖当前工程」。现在只有 **另存到包目录（原工程不动）**：
改写后另存 `<包名>/<原文件名>`（**保留原文件名与扩展名**——2026-12-07
用户拍板：包目录本身已把副本与原工程隔开，文件名不再加 `_packed` 后缀，
`.hiplc`/`.hipnc` 不被改写成 `.hip`），**会话切到该文件**，磁盘上的原 hip
不变。UI 不再给可选项；2026-12-12 用户拍板连唯一方式的说明行也一并移除、
打包日志不再写「生成方式」行——单一方式作为隐含默认（`_save_scene()`
固定走另存，`_set_busy()` 不再锁 radio，确认弹窗不显示该行）。

**坑：另存 save-as 会改 `hipFile.path()`**，会被 `_scene_poll` 误判成
「切换工程」；`_save_scene()` 保存成功后立即同步 `_scene_sig` 抑制。

## 包根与输出目录规则

约定：**删掉「覆盖当前工程」生成方式，去掉靠环境变量指定 $JOB 的整套
机制**。此前若干轮围绕「猜 `$JOB` 是否设置 / 扫 `houdini.env` / 诊断 / 持久
化提示 / 会话首次确认弹窗」的方案全部删除——它们解决的是一个不该存在的
问题：工具不该去猜 Houdini 的环境变量。

### 现行规则

- **包根下拉只有两项**：`$HIP`（默认，当前工程目录）、`$JOB`。
  旧「自定义路径」选项并入共用的「输出目录」输入框。
- **生成方式固定「另存到包目录（原工程不动）」**：改写后另存为
  `<包名>/<原文件名>`（保留原文件名与扩展名，2026-12-07 更新），原 hip
  不动。不再有可选项，UI 上只留一行
  静态说明；`_save_scene()`、`_set_busy()`、确认弹窗、打包日志都按此固定。
- **「输出目录」输入框对两个包根都启用**（2026-11-21 二次反馈）：
  - **留空 = 默认输出到当前工程目录**（`hou.text.expandString("$HIP")`）；
  - 手输或「浏览…」选任意绝对目录 = **只改变打包产物的落点**，参数写法不变。
    `_root_dir()` / `_root_var_value()` / `_base_dir()` 共用它，`_on_apply`
    校验绝对性（相对路径直接判包根不可用），`_set_busy` 两个选项都锁。
- **`$HIP` 自定义输出目录**：参数仍写 `$HIP/<类型>/…`（不带包名）。hip 另存进
  `<输出目录>/<包名>/` 后会话 `$HIP` 自动变成包目录，所以前缀无需改动、
  也不需要 `putenv`；确认弹窗补一句「另存 hip 后 $HIP 会指向该包目录」，
  结果面板打 `[信息] $HIP 输出目录 = …`。**这是「$HIP 打包完，只是产物输出
  地址改变」**，不是新增一种包根写法。
- **`$JOB` 自定义输出目录**：`_set_session_job()` 用
  `hou.putenv("JOB", 目录)` 把**本次 Houdini 会话**的 $JOB 指向该目录，
  参数前缀 `$JOB/<包名>/…` 与包根因此同源。只在用户点了确认之后才设置：
  取消打包不留任何副作用。
- 工具**不读取也不修改**任何配置文件（`houdini.env` / Package `.json` /
  项目根 `.env`），也不弹任何 $JOB 确认窗。$JOB 是会话级设置，重启后由
  Houdini 自行决定；若打包出的工程要长期依赖 `$JOB/…`，由使用者按自己的
  环境配置方式自行保证。
- 确认弹窗按图示精简：只写「复制到哪 / 改写几个参数为哪种前缀」，
  不再出现「生成方式」「$JOB 当前 = …」「环境变量 / 持久化」等文字；
  实际 `$JOB` 值仍写入结果面板日志备查。

### 环境变量边界与历史教训

- 工具**不读取、不修改**任何环境变量配置文件（`houdini.env` / Package `.json` / 项目根 `.env`），也不猜 `$JOB` 是否已设置；`$JOB` 只在用户确认打包后用 `hou.putenv` 指向本次会话的输出目录。
- 旧的「自动诊断 `$JOB` / 扫描 `houdini.env` / 会话首次确认弹窗」整套流程已删除，不要恢复：`$JOB` 的展开值随 Houdini 启动方式（GUI / hython / 外部 HOME）变化，猜环境变量连续多轮不可靠，且 GUI 与无头可能读到不同配置文件。
- 包根下拉项的 userData 不能写提示文字：`setItemData(index, text)` 默认写 `Qt.UserRole`，会覆盖 `"JOB"` 值、拼出假变量；提示必须用 `Qt.ToolTipRole`。
- 另存到包目录会改变 `hipFile.path()` 与 `$HIP`；zip 必须使用打包时记录的 `(base, pkg, package_dir)` 快照，不能重新展开。

## 线程模型

复制/压缩是纯文件 IO、可能 GB 级，主线程同步执行会让 UI 冻结数分钟——
拆成两个 QThread worker：

- `_CopyWorker`：按 copy_plan 逐文件复制；**每文件先写唯一临时名
  `<目标>.~htpart<PID>_<线程id>`、成功后 `os.replace` 原子落位**（2026-12-02
  审查修复）——并发打包同一包目录时 copy2 直写会交错写坏文件，原子替换
  保证目标时刻是一份完整拷贝；`progress`（已复制/总数）每文件一发
  （窗口刷提示行），`done(已复制, [(源, 原因)…])` 收尾。
- `_ZipWorker`：包目录整体压 zip；**先写唯一临时名 `<zip>.part<PID>_<线程id>`、
  成功后 `os.replace` 原子替换**（2026-12-02 审查修复，固定 `.part` 会被
  并发压缩同一目标的另一实例/进程截断或误删）——取消/失败不在正式路径留
  半截 zip 被下次误当成品；并发提交语义 = 最后完成者整体覆盖。
- 参数改写（`hou.undos.group` + `parm.set`）与 `hipFile.save` 必须主线程
  （HOM 非线程安全）：由 worker 的 `done` 信号（Qt 队列连接自动回主线程）
  触发，不进 worker。
- **业务完成信号不可叫 `finished`**——会覆盖 QThread 内建的 finished
  （`_retire_worker` 依赖内建信号区分"线程收尾"与"业务完成"，同 videoseq）。

**取消是协作式**（对齐 Automation）：单个 copy2/zip 条目不可打断，只在文件
边界检查 `cancel()` 置的标志；取消后不再改写参数、不保存 hip（已复制的文件
留在包目录，属无害残留）。worker 引用挂模块级 `_LIVE_WORKERS`（NameError
守卫活过 Reload，同 videoseq/_LIVE_ENGINES）：Reload 关窗路径会 deleteLater
窗口，实例属性保不住引用，运行中的 QThread 被 GC 析构即 Qt6 qFatal。

**暂停 / 打断（2026-11-21 四次反馈）**：`_WorkerGate`（`threading.Condition`）
由 `_ScanWorker` / `_CopyWorker` / `_ZipWorker` 共用，`wait_if_paused()` 在工作项
边界阻塞（单个 copy2 / zip 条目 / glob 不可打断），`resume()` 放行、`cancel()`
清暂停并 `notify_all` 唤醒等待——**这是关键约束**：暂停中关窗或点「中断」若
不唤醒，线程永远等下去，延迟关闭协议轮询不到 done、窗口关不掉。
`collect.resolve(..., gate=None)` 每个候选前调 `wait_if_paused()`（不传则旧行为
不变，纯函数测试不受影响）。窗口 `_on_pause()` 切换按钮文案/状态（继续时恢复
`_run_label`），`_on_abort()` 调 `worker.cancel()` 后**原地**等 done、窗口保持
打开；复制被中断不改写参数/不保存 hip/不自动 zip，压缩被中断丢弃 `.part`。
`_set_busy` 对这两颗按钮**反着来**：busy 时启用、空闲禁用并复位；`closeEvent`
对已 `cancelled` 的 worker 不再重复弹确认。
已知边界：参数改写 + `hipFile.save` 仍在主线程、很短且不可暂停；单个文件
复制与单个 zip 条目内部不可打断。

**延迟关闭协议**（window_manager）：worker 运行中 `is_close_deferred()` 返回
True——closeEvent 先确认（Reload 触发的 close_all 不弹模态，直接取消），然后
`cancel()` + `hide()` + QTimer 轮询线程退出，最后窗口自行 close + deleteLater
（close_all 对延迟窗口只持引用不删，收尾必须自删，同 videoseq）。忙态锁界面
`（`_set_busy`）：计划已固定，中途改勾选/包根/输出目录会与在跑的复制错位；
「暂停 / 中断」两颗按钮例外——busy 时才启用。

**失败反馈不打控制台**：复制/改写/保存失败只走结果面板 + notify（面板已含
节点路径与原因；houtools 日志器 DEBUG 级、任何 log 都刷控制台——同
copy_output_path 的约定）。collect 的 log.debug 是扫描诊断，保留。

**样式**：品牌 token 体系——`qss.window_qss(_EXTRA_QSS)`，根
objectName=`htWindow`，主按钮走 components.PrimaryButton（htRole=primary）；
表格/表头等基础表没有的控件在 `_EXTRA_QSS` 里按 token 补（`.format`
双花括号写法同 automation/styles）；行状态色走 `QColor(theme.color(...))`，
提示/状态标签用 `htTextRole` 动态属性 + repolish（不要用裸 hex 内联样式）。

## 行操作

- **表格 6 列**：勾选 / 节点 / 参数 / 参数现值 / 打包后参数值 / 状态（类型列已并入状态文案）；勾选列 Fixed 34px，数据列 `Interactive` 可拖宽，`setStretchLastSection(True)` 让状态列吸收余宽。**字号 Ctrl+滚轮**：在表格上缩放 7–24pt（夹紧），行高 `resizeRowsToContents()` 跟随；`_fill_table` 末尾也调用一次，重扫后新行保持当前字号。基线字号 `_table_default_pt` 在 `tool_fonts.apply` 之后取一次；只影响本窗口会话，不持久化。
- **勾选 = Windows 文件夹式多选**：`QAbstractItemView.ExtendedSelection` + `SelectRows`（Ctrl 加选 / Shift 连选 / 拖拽框选 / Ctrl+A）；选中多行后点任一行勾选框 → 整批切换（点勾选框会让 selection 收窄，选区快照必须在 `eventFilter` 的 `MouseButtonPress` 里存进 `_check_batch_rows`，`_on_item_changed` 再用）；空格切换选区；点表头勾选列 = 全选/全不选。批量 `setCheckState` 用 `_filling` 标志包住，避免 `itemChanged` 逐行回灌。
- **表头三态全选框**（2026-12-06 用户实测反馈：表头勾选列此前一片空白，点击能
  全选/全不选却没有任何可见提示）：`_CheckHeader(QHeaderView)` 经
  `setHorizontalHeader()` 装到表格上，勾选列分节里画复选框（未勾 / 全勾 / 部分
  勾选），点击仍走 `sectionClicked` → `_on_header_clicked`；状态是勾选集合的派生态：
  `_update_status()`（各交互路径都会走到）和 `_fill_table()` 末尾都调
  `_sync_header_check()`——后者不能省，只重建表格、不刷状态栏的调用方（离屏截图
  脚本直接灌演示数据）否则会看到上一次的表头状态。三个坑：
  - **基类 `paintSection()` 画完后 painter 的裁剪区被留成空矩形**（`hasClipping()`
    为真、范围 0×0）——补画前必须用 `painter.save()` / `restore()` 包住基类调用，
    否则后画的指示器整块被裁掉、三种状态表头都是空白；
  - `subElementRect(SE_ItemViewItemCheckIndicator)` 的 option **缺
    `HasCheckIndicator` feature 时直接返回空矩形**（行内的 option 是 delegate 填好的）。
    补上 feature 后表头指示器与行内勾选框走同一套 style 几何，自然对齐，不要手工居中。
  - **自建表头默认「分节不可点击、按下不高亮」**（`sectionsClickable` /
    `highlightSections` 都是 False）。这两项 `QTableView` 只给它自己初始化时建的那只
    表头打开，`setHorizontalHeader()` 换上来的表头不会被补——构造函数里必须显式
    `setSectionsClickable(True)`，否则鼠标按下 / 抬起都送到了表头，却始终不发
    `sectionClicked`，框画出来了但点不动（用户在真实 Houdini 里点出来才知道）。回归
    测试要用 `QTest.mouseClick` 往表头 viewport 发真实鼠标事件；手动
    `sectionClicked.emit()` 只验证了槽函数，测不出这一层。
- **双击行** → `ui.networknav.jump_to_node(node_path, prefix="Package Project")`。
- **跳转前无条件切 Manual 更新模式**（2026-11-20 约定，二版收紧）：
  Auto Update / OnMouseUp 下跳到 filecache/sim/karma 等重节点都会当场重烤
  卡死（实测 OnMouseUp 也卡，一版只切 AutoUpdate 不够）；`_jump_to_node`
  里 `updateModeSetting() != Manual` 即用 **`hou.setUpdateMode()`** 切并在
  结果面板记一条（已 Manual 不重复记；切失败显式记 [失败]，不再静默吞错），
  恢复由使用者在播放条手动选回。
  **坑：`hou.updateModeSetting()` 是只读 getter，传参会 TypeError——一版
  误当 setter 且被 try/except 吞掉，真机才暴露**；hython 实测
  `setUpdateMode` 设 Manual 读回正确。
- **右键**只有两项：跳转节点 / 在资源管理器中打开原路径（复制路径两项已按
  要求移除）。
- 原路径取 `ref.files[0]`（序列取第一帧），不是 `abs_path`——序列的 `abs_path`
  是带 `$F4` 的模板，磁盘上不存在这个文件；缺失引用会走 `reveal` 的 OSError 分支提示。

## 资源管理器定位（`ui/reveal.py`）

**不要**用 `subprocess.Popen(["explorer", "/select,<path>"])`：explorer 不按标准
argv 解析，Python 给整段加引号后它看到的是 `"/select,C:\x y\a.jpg"` 一个整体，
结果什么都不选中（实测反馈"跳转失败"就是这个）。正确顺序：

1. Shell API `SHOpenFolderAndSelectItems`（给文件路径，shell 自己打开父目录并选中，
   空格/中文都稳）——ctypes 里指针参数一律 `c_void_p`，否则 64 位句柄会被截断；
2. 退路：命令行字符串 `explorer /select,"<path>"`（引号自己拼，不走 argv 列表）；
3. 再退：`os.startfile(dirname)`。

## 执行结果面板

（扫描指示灯 √/! 已按约定移除，结果只走文本。）打包按顺序做三件事，
每一步单独收集失败，最后汇总：

```
[完成] 扫描到 12 个引用（输入 + 已落盘输出），15 个文件   ← 扫描阶段
[开始] 包目录：...
[信息] 复制完成 3/4
[失败] 复制 <源路径>：<原因>
[失败] 改写 <节点>:<参数>（<原因>）
[完成/失败] 复制 a/b 个文件，改写 c/d 个参数，跳过 e 个
```

- 复制失败的源文件 → 引用它的参数**跳过不改写**（避免"路径改了但文件没到"）。
- 「执行结果」行的**单一状态徽章**（2026-12-12 用户反馈：去掉占位横杠
  「—」，原状态标签 + 扫描徽章合并为一处；**15px / 600 加粗加大**——
  section 档，用户要求状态一眼可见）：未扫描 / 扫描中 / 扫描完成 /
  扫描不完整 / 扫描失败 / 打包中 / 成功打包 / 已取消 / 打包失败
  （`window.STATE_BADGES`），语义色走 `htTextRole`（muted/info/success/
  warning/error，qss 按 token 出色随主题外观）。映射决策：打包/压缩被取消
  → 打包已视为完成前回「已取消」（黄），zip 取消回「成功打包」（包已打好）；
  空包 → 打包失败（红，日志解释）；暂停 / 中断等待期间徽章保持进行中态，
  细节由 hint 行与遮罩表达。
- 保存失败单独记一条，不影响已复制的文件与已改写的参数（undo 组仍可整体撤销）。
- 扫描排除统计按原因分列（目录/记账路径、未落盘输出、表达式驱动）。

## 打包 / 打包+zip

**输出扫描报告**（2026-12-07 新增；2026-12-11 更名，原「输出文件链接报告」）：底部按钮行
「打包+zip」右侧新增「输出扫描报告」。点击把**当前扫描列表**（全部
引用，不看勾选/冲突）写成 `<工程名>_扫描报告.txt` 落到包目录
`<包根>/<包名>/`——与 H<版本>_<工程名>_pack_log.txt 同目录，随包一起归档；**只输出
报告**，不改文件不写参数，重复点击覆盖。报告纯函数
`collect.build_file_report(refs, title, meta_lines)`（无 hou/Qt）：首部
风格与打包日志一致（`<时间> 由开源工具 HouTools · Package Project 生成`
→ 仓库地址 → 分隔线 → meta：工程目录/包根/包名/包目录）；上段 = 缺失
文件（`files` 为空，标「预期路径」；段名「丢失文件」），下段 = 包含文件（标「实际路径」+
单文件/序列 N 帧/UDIM N 块/缓存目录 N 帧，序列不逐帧罗列）。工程名取
`hou.hipFile.path()` 主干（`_project_name()`，untitled/无 hou 回落工程
目录名、再回落 `ht_package`）。写完后：① **路径打印到控制台**（用户点名
的格式 = `扫描报告：` + 换行 + 4 空格缩进路径，`print` 直出——这是
该功能唯一的控制台输出）；② `ui/reveal.reveal()` 打开所在文件夹并选中
该文件（OSError 只记面板不打断）。门控：有扫描结果即可用
（`_update_status` 里 `bool(self._refs)`，不看勾选/冲突）；busy 由
`_set_busy` 锁；包根不是绝对路径/写盘失败在结果面板与提示行报错。

两个平级按钮（2026-11-21 三次反馈）：**「打包」**只做复制 + 改写 + 另存；
**「打包+zip」**走同一套打包链路，成功后自动压缩，无需再点一次。后者不再是
独立的「生成 zip」按钮：`_zip_btn` 仍叫这个名字，但启用条件与「打包」相同
（有勾选引用且布局无冲突），点击连 `_on_apply(True)`（lambda 固定实参，防
`clicked` 的 checked 误传）。确认后 `_zip_after_apply=True`；`_on_copy_done()`
在 `H<版本>_<工程名>_pack_log.txt` 落盘之后调 `_maybe_auto_zip(ok)`，只在整条链路成功且
`_pack_session` 有效时自动 `_on_zip()`，失败 / 取消 / 普通打包都清标志。

**打包完成后自动打开包目录（2026-12-07 用户反馈）**：两条成功路径都在资源
管理器打开 `<包根>/<包名>/`——普通「打包」由 `_maybe_auto_zip(ok)` 在未置
zip 标志时直接打开；「打包+zip」等 `_on_zip_done()` 压缩成功后再打开（失败
/ 取消不打扰）。两条路径统一收口到 `_open_package_folder()`：复用
`ui/reveal.reveal()`（目录走 `os.startfile`），路径不存在静默跳过，`OSError`
只记结果面板，不改打包成功/失败判定——与「输出扫描报告」的定位约定
一致。注意 zip 文件本身在包目录的**上一层** `<包根>/<包名>.zip`，结果面板
有完整路径；自动打开的是包目录（工程文件 + 分类素材），不是 zip 所在目录。

`<包根>/<包名>.zip`，内容 = 包目录整体（按类型分类的 `geo/ tex/ render/ …`
+ 另存的 `<原文件名>`，2026-12-07 起保留原工程文件名）。若当前 hip 不在包目录内（用户打包后又手动
另存到别处），`_ZipWorker` 额外按文件名附上一份。
**先写唯一临时名再原子替换**：zip 在 `_ZipWorker` 后台线程写
`<zip>.part<PID>_<线程id>`，成功后 `os.replace` 到正式名——中断（取消/失败）
不留半截 zip（见线程模型）；临时名唯一，双实例/跨进程并发压缩互不踩。

**边界检查**（2026-11-19 修复）：归档前对每个文件做 realpath 判断，落在
包目录之外（包内符号链接/junction 指向外面）的直接跳过并计数，结果面板写
「跳过 N 个指向包外的链接」——不会把本机私有文件卷进提交农场的 zip。

**会话校验**（2026-11-19 修复）：zip 只认「上一次完整成功打包」的会话
（base/pkg/package_dir/源 hip/保存后 hip）；换 hip 后 `_on_scan` 清掉旧会话，
`_on_zip` 再校验当前 hip 是否属于该会话，不属于就拒绝并提示重新打包。
「打包+zip」的自动压缩走的是同一个 `_on_zip()`，因此同样受这份校验保护。

## 已知边界

- 只收被场景**引用**的文件；`$HIP` 里没被引用的散落缓存不会自动带上。
- 不解析表达式依赖（`chs()` / Python 表达式）——整值是表达式 / 关键帧驱动的参数
  直接跳过（见扫描规则）；路径中段不含帧变量的 `` `chs("…")` `` 经
  `hou.text.expandString` 展开为空（该函数没有节点上下文），按缺失列出。帧号由
  表达式算出的序列已支持。不处理 `op:` 协议路径。
- 不做贴图转码/降分辨率；不处理 unlocked HDA 内部参数的导出问题。
- `$F` 之外的帧写法（`%04d`）不识别；UDIM 只识别 `<UDIM>`（4 位 Tile），
  `<UVTILE>`（u1_v1）暂不支持。
- 选 `$JOB` 时工具用 `hou.putenv` 设置的 `$JOB` **只对当前 Houdini 会话
  有效**。若打包出的工程需要长期依赖 `$JOB/…` 参数，由使用者按自己的环境
  配置方式保证 `$JOB` 指向正确目录；工具不读写任何配置文件。
- 暂停只在工作项边界生效：单个 `shutil.copy2`、单个 zip 条目、单次 glob
  内部不可打断；**参数改写 + 保存 hip 在主线程，这段不可暂停**。
- 仍无真正的百分比进度条：扫描是 marquee 无限滚动遮罩、复制是
  「复制 x/y」文字计数、压缩只有「压缩中…」状态（见线程模型）。

## 测试

- `tests/smoke_test.py`：
  - `paths` 纯函数：帧模板 / `needs_packaging` / POSIX 绝对形态 / `flatten_dir` / 包名净化 / `category_for` / `category_subdir_for` / `default_package_name` / `target_prefix` / `scene_signature` / `selection_summary` / `build_package_log` / `compact_copy_plan`；反引号切分与「只遮罩表达式外」（`split_backtick_exprs` / `frame_token_in_expr` / `expr_file_tail` / `expr_has_separator`）。
  - 官方 API 扫描来源（假 hou `fileReferences`，2026-12-07）：普通输入引用 +
    `hda_def`/`bypassed`/`locked_hda`/`expr`/`unlisted` 统计；filecache 以
    `basedir` 入口触发分流（`descriptivelabel` 不产生重复候选）；`vm_picture`
    补充遍历收录与官方 API 重复返回时的按参数去重；无 `fileReferences` 属性
    回退旧遍历；缓存族判定（labs/vellumio 分流 + dopio 防误判）。
  - 扩展名白名单（2026-12-08）：`paths.is_whitelisted` 纯函数（大小写、
    `.bgeo.sc` 双扩展名整链、帧模板/UDIM/反引号结尾、`.usdc/.json/.py` 未
    识别）；`_gather_ref` 层不在名单 → `(None, "unlisted")`、命中正常收录、
    窗口文案「未识别后缀」、旧 `excluded` 桶退役。
  - 布局与目标：`build_layout(by_category=True)`、`target_for` 的 `$HIP`/$JOB 写法、`copy_plan` 去重、`is_within` 越界、重复目标冲突、`_norm_slash` 混合分隔符；表达式帧序列 `_gather_ref` → `resolve` → `build_layout`（整段帧收全、目标保留表达式、两种拒绝写法、普通模板对照）。
  - 窗口：6 列 / 勾选列 Fixed 34px / 数据列 Interactive / 包根下拉只两项 / 输出目录输入框 / 暂停-继续-中断按钮联动 / 自动 zip 标志 / 重置清空 / 缓存目录行 `in_hip` 成功色（2026-12-07 由弱化灰改 `SUCCESS_TEXT`，与主题绑定） / `reveal` 缺失路径抛 OSError。
  - 线程：`_WorkerGate` 暂停阻塞与 cancel 唤醒、worker 生命周期与延迟关闭协议、复制/压缩临时名带 PID + 线程 id、无 `~htpart` / `.part` 残留。
  - 表头三态复选框：状态随勾选集合同步（含只重建表格的路径）、`QTest` 真实鼠标点击切换（含点别的列不触发）、指示器矩形与行内勾选框同一套几何。
- `tests/test_theme_tokens.py`：窗口不得写裸 hex。
- 页面/手册同步：`tests/test_about_sync.py`。

## 规则引擎与批量模式（2026-12-09 重构升级）

设计文档：`C:/Users/mahx_/Downloads/打包工具规划/HouTools_Package重构_规则引擎与批量模式设计.md`
（14 节，冲突时以该文档为准，覆盖原规划稿的规则模型与批量路线）。

### 新增模块

| 模块 | 职责 | 依赖 |
|---|---|---|
| `package/form.py` | 形态派生 / 帧号提取 / 体积 | 零 hou、零 Qt |
| `package/engine.py` | 打包执行阶段函数 | 无 Qt，`import hou` 全在函数内 |
| `package/rules.py` | 字段注册表 + 条件组判定 | 纯函数 |
| `package/behavior.py` | 行为规则层 | 纯函数 |
| `package/profile.py` | 方案库（一个方案一个 JSON） | 无 hou、无 Qt |
| `package/discovery.py` | 工程发现（**不打开 HIP**） | 纯文件系统 |
| `package/batch.py` | 批量编排（队列/ticket/报告） | 无 hou、无 Qt |
| `package/batch_worker.py` | hython 子进程 | 在 hython 内执行 |
| `package/simulate.py` | 固定样本集模拟验证 | 纯函数 |
| `package/rules_ui.py` | 规则编辑器窗口 | PySide6 |

### 形态派生：不能用 `Ref.is_sequence`

`is_sequence` 只读 `token`。实测 5 种场景：

| 场景 | token | files | is_sequence | 正确形态 |
|---|---|---|---|---|
| 多帧 filecache | `$F` | 10 | True | sequence |
| UDIM 贴图 | `<UDIM>` | 3 | True | **udim**（误报序列） |
| 单帧无帧号 | `''` | 1 | False | single |
| **序列模板但磁盘仅 1 帧** | `$F` | 1 | True | **sequence**（不能判 single） |
| `hero_v1.bgeo.sc` 版本号 | `''` | 1 | False | single（未误判） |

`form_of` 判定顺序：UDIM token → 多文件（**即使 token 为空**，缓存目录行 token 是按首帧名猜的）→ 单文件+token → 单文件 → missing。

### 帧号提取

用与 `collect._digit_files` **相同的 stem/ext 切分**（`_FRAME_NAME_RE` 取首文件 stem+ext，再 `^stem(-?[0-9]+)ext$` 逐文件匹配）。**任一文件匹配不上整体返回 `None`**——半套帧号会让「只打包 1001」静默漏文件。负帧号已被 `-?` 覆盖。

`form.py` 独立编译正则而非 import `collect._FRAME_NAME_RE`（collect 顶层依赖 `tools.open_cache_folder`，form 要零依赖可无头测试）——**两处口径必须同步，改一处要改另一处**。

### 体积：必须 scandir

实测 2000 帧：`getsize` 逐个 0.132s / `os.stat` 逐个 0.132s / **`os.scandir` 一次遍历 0.005s**（差 26 倍，三者结果一致）。实现按目录分组 scandir，读不到目录不抛异常（网络盘断开不该让规则判定炸掉）。不缓存——scandir 已够快，缓存要处理文件改动失效。

### 行为层三条硬规则

1. **只作用在复制侧**——产出独立的「选中文件集」，`targets` 不变。**绝不改 `ref.files`**：`_rewrite_parms` 用 `ref.missing`（= `not self.files`）判跳过改写，改它会让参数反而不改写，包变成「参数指向原路径 + 包内无文件」，比现状更糟。
2. **多条行为取并集，不排他**——重复文件按路径去重（`build_layout` 的 `add_plan` 靠 `plan[source]` 字典天然去重）。
3. **异常不静默**——帧不存在 / 零文件都产出报告行。批量无人值守时日志是唯一可观测渠道。

**参数改写的前置条件 = 最终复制文件集非空**（不是 `ref.missing`）。行为把 10 帧过滤成 0 帧时参数不改写。

**默认行为必须登记进结果**：`apply_behaviors` 早期版本对未命中任何规则的资产 `continue` 掉，导致 `selected_map` 缺项、`engine.preflight` 当零文件处理、参数反而不改写——默认「全部打包」变成「不打包」。已修。

### 批量：单 hython 进程循环（spike 实测 H22.0.429）

- 损坏 / 不存在 / 截断 hip **全部抛可捕获 `OperationFailed`，进程存活**，后续工程正常加载。
- 进程启动 **~6.8s/次**。48 工程若每工程一进程，光启动白等 ~5.4 分钟。
- 真实扫描器 `gather`→`resolve`→`build_layout` 无头全链路跑通。
- HDA 内嵌 + 跨会话：全新进程打开、原 `.hda` 已删，定义 `src: Embedded` 存活。
- 进度回传 stdout 行协议（`HTPROGRESS {json}`）+ 追加式 `progress.jsonl` 双通道都可用。
- `hou.undos.group` 在 hython 可用。

**每个工程独立包目录**：`output_root` 共用会让后一个工程覆盖前一个的包（实测 proj_b 覆盖了 proj_a 的 `H<版本>_<工程名>_pack_log.txt`）。同名 hip（不同目录的 `shot_v001.hip`）同样会撞，所以用 `{序号}_{工程名}` 前缀保证唯一。

**GUI / hython 行为分歧（必须处理）**：表达式驱动参数 `parm.set()` 在 hython **不抛异常**、`eval` 立刻返回新值、另存重开后值仍是静态值，但 `keyframes()` 仍为 1、`unexpandedString()` 仍抛。**「改写成功」不能只看 set 没抛异常**——必须保留 `keyframes()` 检查与 `_reclaim_sopoutput` 收回通道。

**无头验证的边界**（`recipelib.md` 教训）：spike 结论只对批量路线有效，不能反推单工程窗口的 GUI 行为。

### 模拟验证

固定内置样本集（19 个，覆盖全部 11 个分类 + 形态边界），**同一判定引擎**。样本的 `category` / `form` 声明值必须与 `group_key_for` / `form_of` 派生一致——`check_samples()` 自检，不一致会让「示例数据」误导用户（早期版本 4 个样本声明与派生劈叉）。

**模拟必须传 `values_map`**：否则行为条件里的体积字段会对虚拟路径 scandir（读不到 → 0），体积条件永远不命中。

**降级数只算纳入行**：排除/异常行的 `selected` 恒为 0，计入降级会把「被排除」误报成「被行为降级」。

### 方案存储

**不走 `core.settings.JsonStore`**：它路径硬编码 `SETTINGS_DIR / filename`（`core/settings.py:72`）且是「单文件多键 + 脏键合并」模型；方案库是「一个方案一个文件」的集合。自建目录 + 原子写（临时文件 + `os.replace`）。损坏文件**不自动覆盖**（方案可能含大量规则劳动），让用户自己看到原文件。

指纹 `fingerprint()` 只取影响判定的字段（默认策略 + 三类规则），`sort_keys` 保证同内容同指纹；**列表不排序**（行为按顺序执行）。

### 枚举键与显示标签分离（2026-12-10）

枚举字段（`category` / `form`）**存储与校验只认键**（`cache`/`single`…），UI 显示走 `rules.FIELDS[*]["choice_labels"]`（category ← `collect.DISPLAY_GROUPS`，form ← `form.FORM_LABELS`）。改显示标签不动判定；新增枚举值必须同时登记 choices 与 choice_labels。「属于/不属于」多值输入支持中文标签，UI `collect` 时归一化回键（`by_label` 反查）。

### 条件值异型防御（2026-12-10）

条件值可能来自**字段切换的残留**（字符串条件切到数字字段）或**手改的方案 JSON**（between 写成字符串对）——曾经直接进 `int(... / scale)` 崩编辑器（真机 TypeError 'str'/'int'）。现行两层防线：

1. `rules_ui._coerce_num`：数字分支（单值/介于）一律先收敛成 int，转不动落 0；
2. `rules.validate_profile` 按字段类型校验值（enum 键 / 数值 / bool / between 数值对 / 属于需要值列表），坏值报校验问题（「介于需要 [低, 高] 两个数值」），保存与模拟前都会拦。

### 测试

`tests/smoke_test.py` 新增段落：`Package form/frames/size OK` / `Package engine phases OK` / `Package rules/behavior/profile OK` / `Package discovery OK` / `Package batch orchestration OK` / `Package simulate + rules UI OK`。现有 109 处 package 断言全程全绿——新增字段全部带默认值（smoke 直接构造 `Ref`）。

### 主面板方案接入（2026-12-09 续）

**工作模式语义（2026-12-11 方案 A 拍板）**：「工作模式」下拉已删除，「打包方案」下拉是唯一模式驱动源——选首项「手动模式」（2026-12-14 文案定稿，原「（不套方案）」易误解）= 手动模式；选方案 = 条件规则模式；**手动改勾选（单项 / 表头全选 / 分类全选清空 / 空格批切）即脱离方案**（`_detach_profile_manual`：方案下拉回落首项、勾选集合保持当前显示不变、判定与行为选中集清空，打包按勾选全带走）。模式只读展示在 `_mode_pill`（「手动模式」/「条件规则 · 方案名」）。重新扫描后：无方案按默认勾选，有方案自动重应用（`_on_scan_done` 既有行为）。注意：钩子挂在**用户路径**（`_on_item_changed` / `_set_rows_checked` / `_set_all_checked` / `_set_group_checked` 开头），`_apply_profile` 程序化设勾选不触发（`_filling` 守卫）。

`window.py` 已改用 `engine`（删除 `_reclaim_sopoutput` / `_rewrite_parms` /
`_embed_hda_definitions` / `_save_scene` 四个方法，共 146 行——它们逐字迁进了
`engine.py`，保留两份必然分叉）。新增：

- 顶部「打包方案」下拉 + 「规则…」按钮；首项「手动模式」= 旧行为，零变化。
  下拉是 `_ProfileCombo`：**弹开时重枚举方案库**（窗口常驻单例，方案可从
  菜单入口的编辑器、手动拷文件等任意途径新增，构建期只枚举一次会读旧列表
  ——2026-12-12 用户反馈「方案文件已存在但下拉选不到」）；`_refresh_profile_items`
  只重建条目、按路径保持选中、全程 blockSignals 不发切换信号，切换重算仍由
  `_reload_profiles` / `_on_profile_changed` 负责。「保存为方案」（从勾选归纳
  草案）已移除（2026-12-12 用户拍板）：泛化偏差不可控，方案一律在编辑器手动配。
- `_apply_profile()`：筛选判定驱动 `_checked`，行为结果进 `_selections`。
- `_selected_map()` → `(refs, selected)`：**无方案时 selected 为 None**（引擎
  沿用 `ref.files`）；手动勾选了方案排除的资产时无行为结果 → 回退全带
  （勾选是 session 级覆盖）。
- `_refresh_targets` / `_selected_conflicts` / `_on_apply` 全部改用
  `engine.preflight`；`_on_copy_done` 改用 `engine.rewrite` / `embed_hda` /
  `save_scene` / `build_report`。
- `_behavior_report_lines(ctx)`：按节点路径 + 参数名从 `_selections` 反查
  （`_selections` 按数据行号索引，`ctx["refs"]` 是勾选子集，不能直接按序号取）。

**参数改写前置条件**已按设计落地：`engine.rewrite` 看「最终复制文件集非空」，
零文件资产进 `no_files` 列表并在面板记「参数未改写」。

### 批量 / 工程发现面板（2026-12-09 续）

`batch_ui.py` / `discovery_ui.py`。批量面板只管方案、队列、状态、开始；
工程筛选在独立窗口。菜单：`Package Rules...` / `Package Batch...`（主菜单，
标签英文）。

**backup/ 目录永远排除（2026-12-12 用户反馈）**：Houdini 保存备份会在工程
旁自动创建 backup/ 存历史版本 HIP。`discovery` 遍历中对目录名 `backup`
**剪枝**（`EXCLUDED_DIR_NAMES`，大小写不敏感；放在 os.walk 循环内才真正
阻止下探），任何扫描方案 / 任意根目录层级都不纳入；根目录本身指向
backup 不在此列（显式指定 = 显式意图）。

**批量落点结构（2026-12-12 用户拍板）**：`<输出目录>/<包名>/<序号_工程名>/`
——包名提到最外层、全队列共用（默认 `HT_PackBatch`，与菜单工具名
Pack Batch 对应，如 `HT_PackBatch/001_shot_v001/`），序号防同名 HIP 与先后工程互相覆盖。
实现：worker 把包名并入 output_root 后以**空包名**调引擎（`package_dir ==
output_root`，越界检测 `is_within` 会 normpath 所以尾部斜杠无害）；报告里
「包名」行仍写真实值。单工程窗口的 `工程名-pack` 默认不受影响。

**worker 会话切 Manual（2026-12-12 用户确认）**：`hou.hipFile.load()` 后
`setUpdateMode(Manual)`（已 Manual 跳过）——改写路径参数避免 Automatic
触发重算（模拟/缓存类节点被标 dirty 的副作用）；与单工程窗口
`_ensure_manual_update`、Automation 跨应用引导（external_bootstrap）同款
防御。子进程用完即弃，无需恢复原模式。

**入队回流与报告头（2026-12-12 用户反馈）**：工程筛选结果「加入批量队列」
→ 入队 + 批量面板弹到前台（`BatchWindow._queue_from_discovery`）+ 工程
筛选规则窗口关闭（结果窗口 `_on_queue` 里 `close_window(TOOL_ID)`）+ 结果
窗口自关——筛选使命完成即回到打包。批量汇总报告
（`<run_dir>/batch_report.txt`）头部对齐打包日志：首行
「<时间> 由开源工具 HouTools · Pack Batch 批量打包生成」+ 仓库地址行
（`collect.REPO_URL`）；逐工程 pack_log 头部本就有（worker 拼）。

**内置方案「全部打包」（2026-12-12 用户拍板）**：批量下拉首项，占位项
「（不套方案）」移除（它会被开始校验拦下，纯困惑源）。`profile.builtin_all_pack()`
= 空规则集 + 未匹配默认纳入（全命中）+ 无行为规则（行为层默认全量选中），
**不落盘**——下拉 data 是哨兵路径 `builtin:all-pack`，`batch.run_batch`
按哨兵取 id/指纹写 ticket，`batch_worker` 按哨兵走构造而非读盘；用户
方案照常读 JSON。开始前的「必须选方案」校验随之删除（首项永远有效）。

**批量面板线程模型**：`threading.Thread` 跑 `batch.run_batch`，`queue.Queue`
+ `QTimer(200ms)` 回主线程更新表格——**不阻塞 GUI 主线程**（AGENTS 铁律）。
`stop_event` 协作式取消；`is_close_deferred()` + `closeEvent` 实现延迟关闭。

**hython 下拉（2026-12-12 用户拍板，原单行输入框）**：首项「当前 Houdini
（$HFS）」走 `$HFS/bin/hython.exe`（**扫盘兜底已取消**——隐式猜版本不可控，
$HFS 拿不到就只剩 Automation 项）；其余项读
`{SETTINGS_DIR}/Automation_Config.json` 的 `apps` 键——
id 作显示名、**应用 exe 同目录**找 hython.exe，只收文件名 houdini* 开头的
应用，配置缺失/损坏静默降级只剩 $HFS 项。下拉固定 220px；右侧 ⓘ 按钮
（`icons/info.svg`，视频转序列编码器同款 22×22）悬停 tooltip / 点击强弹，
显示当前 hython 路径与存在状态，随换选/重扫刷新。下拉是 `_HythonCombo`：
**弹开重扫**（Automation_Config.json 随时可被编辑，同 _ProfileCombo 模式），
换选即检存在性——缺失走字段级 `htInvalid` 警示
（`qss.field_invalid_qss("pkgHythonCombo")`，
`set_field_invalid` 与 Automation 路径校验同表现）；开始打包仍有 isfile 终检。
直读 JSON 不 import automation 模块——避免 reload 依赖序把 automation 排到
package 之前。
