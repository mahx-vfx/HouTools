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

- **只扫启用节点**：`isBypassed()` 为真的跳过（**网络容器没有这个方法，必须
  getattr 探测**，否则 `/obj`、`/out` 一抛异常整棵子树都收不到）；locked HDA 内部跳过。
- **收三类来源**（全部会复制、全部会改写）：
  - 包外绝对路径；
  - `$HIP` 内绝对路径；
  - `$HIP/…` 或相对路径（Houdini 自己写出的 `$HIP/geo/*.bgeo.sc` 属于这类）。
- **只收用户改过的参数**：`parm.isAtDefault()` 为真 → 是 Houdini 内置默认值
  （如 `karma/hoseksolarmap.rat`），跳过。filecache 的 `basedir` 例外——默认值
  也收，因为那代表用户实际写出的缓存目录。
- **输入引用：手动填了就收**（文件不存在也收，标"缺失"、打包时跳过不改写）。
- **filecache 缓存**：`file` 参数（`$HIP/geo/$HIPNAME.$OS.$F.bgeo.sc`）不是真实
  文件，真实路径由 `basedir`+`basename`+版本子目录拼出。用 `sopoutput` 求值拿
  首帧 → `_frames_from_path()` glob 整段帧 → 把**改写目标定为 `basedir`**。
  下游 `chs("…/sopoutput")` 引用会跟着新 basedir 自动走。
- **UDIM 贴图**（2026-11-19 修复）：`texture.<UDIM>.exr` 与 `$F` 分开处理——
  按 4 位 Tile 号（1001–1999）严格枚举同目录文件、复制全部 Tile，参数里
  保留 `<UDIM>` 模板（改写只换目录）。
- **两段式扫描**（2026-11-19 修复）：`gather()` 主线程只读 HOM（节点/参数/
  展开），`resolve()` 只做 isfile/glob/isdir 并跑在 `_ScanWorker` QThread——
  大工程/网络盘扫描不再阻塞界面；`collect()` 是两者串联（无窗口调用）。
- **其它输出参数**（`sopoutput` / `vm_picture` / `picture` / `outputimage`，以及
  `dcmfilename` / `productName` / `savepath` / `soho_diskfile` 这类语义输出）
  只收**已落盘**的（未落盘输出不复制也不改写，列出来只是缺失行——「含空输出路径」勾选已移除）。
- **挡住非文件值**（`_looks_like_file_path`）：空值、带空白/`%`/`*` 的菜单值与
  token、无扩展名的值、节点路径（`/obj/...`）、`shfs:`/`op:` 协议路径、
  目录值、`$HIP/galleries`、`$HIP/backup`。节点路径的判定是"`/` 开头**且末段
  无扩展名**"（`_looks_like_node_path`）——POSIX 形态绝对路径
  （`/mnt/proj/a.jpg`：Windows 上 `os.path.isabs` 返 False、Houdini 视为绝对）
  末段带扩展名，不能误杀（`is_absolute_like`/`needs_packaging` 同步兼容
  POSIX 形态，同 filecache_abs_path._is_abs）。
- **`$HFS` / `$HH` 引用保留在列表**（2026-11 用户要求"满足条件的都要出现"）：
  Houdini 安装目录里的贴图/示例文件也会列出，是否打包进包由用户勾选决定；
  缺失的 `$HFS` 外部路径同样以"缺失"呈现。
- **内置引用标注**（2026-11-20 用户实测反馈）：`$HH` = `$HFS/houdini`，
  例如 `$HH/geo/defgeo.bgeo` 是 Houdini 自带默认几何体，展开成
  `C:/PROGRA~1/SIDEEF~1/HOUDIN~1.466/...` 短路径名，被 `flatten_dir()` 展平后
  会生成 `C_PROGRA~1_SIDEEF~1_HOU…` 这种目录名。用户明确选择**保留现状**
  （仍列出、仍可打包），但状态列加「内置 · 」前缀、状态栏显示内置计数、
  tooltip 说明"非工程素材，取消勾选即可不打包"，避免误认成工程文件。
  判定用纯函数 `paths.is_builtin_ref()`（匹配 `$HH/`、`${HFS}` 等前缀），
  经 `Candidate.builtin` → `Ref.builtin` 传递。
- **反引号表达式不碰**：`` `chs("...")` `` 展开即冻结，改写等于破坏表达式。
- **表达式驱动参数拒绝**（2026-11 复审补充）：`parm.keyframes()` 非空 → 跳过
  （对齐 filecache_abs_path 的拒绝语义）——`parm.set()` 不覆盖已有表达式
  （paste_bbox 实测），对表达式参数写静态值只会虚报"改写成功"而表达式继续
  生效。filecache 的 `basedir` 同样检查（`sopoutput` 求值不受影响——那是读
  不是写）。filecache 的 `file`/`basename` 常是表达式驱动属正常形态，不做
  此检查（本来就不改写它们）。
- **跳过统计按原因分桶**：`collect()` 返回 (refs, skip_stats)，只统计"像文件
  路径但被排除"的参数——noise（目录/记账路径）、not_written（未落盘输出）、
  expr（表达式驱动）；不再把 label/comment 这类无关注算进"跳过"（此前数字
  虚大无意义）。结果面板按原因分列。

## 包目录与目标写法

**按文件类型分类（2026-11-19 用户要求）**：包内不再有统一 `assets/` 层，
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
  回落 `ht_package`），可改；**用户输入必须过 `paths.sanitize_pkg_name`**——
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
  包名才指向包目录。两种写法都随包可移植。帧模板 `$F4` 原样保留。

## 打包日志（2026-11-19 新增）

打包完成后（`_on_copy_done`，成功/失败都写）由 `collect.build_package_log()`
生成纯文本明细，写入 `<包根>/<包名>/package_log.txt`（UTF-8），随包目录一起
被 zip 归档。内容：生成时间、包目录/包名/包根前缀/生成方式、逐条引用
（节点:参数 → 源 → 目标）、复制计划、改名说明、失败项、汇总。写日志失败只在
结果面板记一条，不改变打包成功/失败判定。

## 等待动画与场景切换（2026-11-19 新增）

- 扫描的文件系统检查阶段（`_ScanWorker`，后台线程）显示 `_ScanBusyOverlay`
  全窗口半透明遮罩 + marquee 进度条，避免"扫描中…"文字太小让人以为卡死。
  遮罩会吞鼠标事件，底部按钮点不到——2026-11-21 起遮罩上另放「暂停 / 中断」
  两颗按钮，连到窗口同一组槽（`set_paused` / `set_aborting` / `reset`）。
- 窗口经 window_manager 跨工程复用；`_sync_scene()` 用
  `paths.scene_signature()` 比对场景指纹，new/open 不同工程后清空上一工程的
  **表格行**/日志/扫描结果/包名复位，防止残留（2026-11-20 用户反馈：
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
  取消勾选某项后立即减少（用户反馈该项曾不更新）。
- **布局冲突同样按勾选集合重算**（2026-12-02 审查修复，`_selected_conflicts()`）：
  按钮门控与 `_on_apply` 都只认勾选引用产生的冲突——未勾选的问题行
  （缓存文件越出 basedir、同源多目标等）不再阻断其余引用的打包；
  `_refresh_targets` 仍按全量引用算布局，只喂表格「打包后参数值」列
  （展示与门控分离）。详见文末「2026-12-02 外部审查修复」节。
- `flatten_dir()` 只对包外素材使用（按源目录分文件夹，不丢可读性）。
- filecache 改的是**目录参数** `basedir`：`$HIP/geo` → `$HIP/geo/<类型>/…`
  （包根 `$HIP`，不带包名）或 `$JOB/<包名>/geo/<类型>/…`（包根 `$JOB`），
  复制时保持 `geo/<basename>/v1/...` 的相对结构，所以 `sopoutput` 拼接结果
  正好落在新位置。
- **参数现值展示**（2026-11-20 用户反馈）：`Ref.raw` 只用于表格「参数现值」
  列与打包日志「源」，filecache 必须填 `basedir` 的 `unexpandedString()`
  （`$HIP/geo` / `$JOB/...`），不能填 `sopoutput` 展开后的绝对路径——
  用户要能认出自己在 Houdini 里填的写法。扫描/复制一律走 `expanded` /
  `abs_path` / `basedir`，与 `raw` 解耦。打包日志对目录参数额外打一行
  「扫描: <绝对路径>」，保留帧序列 glob 命中的排查信息。
- 同一个文件被多个参数引用时只复制一次（`copy_plan` 以源绝对路径为键）。

## 生成方式（2026-11-21 起固定单一方式）

用户拍板删除「覆盖当前工程」。现在只有 **另存到包目录（原工程不动）**：
改写后另存 `<包名>/<hip>_packed.hip`，**会话切到该文件**，磁盘上的原 hip
不变。UI 上不再给可选项，只留一行静态说明；`_save_scene()` 固定走另存，
`_set_busy()` 不再锁 radio，确认弹窗不再显示「生成方式」行。

**坑：另存 save-as 会改 `hipFile.path()`**，会被 `_scene_poll` 误判成
「用户切换工程」；`_save_scene()` 保存成功后立即同步 `_scene_sig` 抑制。

## 包根与输出目录规则（2026-11-21 定稿，取代此前所有方案）

用户拍板：**删掉「覆盖当前工程」生成方式，去掉靠环境变量指定 $JOB 的整套
机制**。此前若干轮围绕「猜 `$JOB` 是否设置 / 扫 `houdini.env` / 诊断 / 持久
化提示 / 会话首次确认弹窗」的方案全部删除——它们解决的是一个不该存在的
问题：工具不该去猜 Houdini 的环境变量。

### 现行规则

- **包根下拉只有两项**：`$HIP`（默认，当前工程目录）、`$JOB`。
  旧「自定义路径」选项并入共用的「输出目录」输入框。
- **生成方式固定「另存到包目录（原工程不动）」**：改写后另存为
  `<包名>/<hip>_packed.hip`，原 hip 不动。不再有可选项，UI 上只留一行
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
- 确认弹窗按用户图示精简：只写「复制到哪 / 改写几个参数为哪种前缀」，
  不再出现「生成方式」「$JOB 当前 = …」「环境变量 / 持久化」等文字；
  实际 `$JOB` 值仍写入结果面板日志备查。

### 删除的实现（避免有人再按旧文档找）

`paths.py`：`job_is_default()`、`default_job_roots()`、`resolve_job_root()`、
`houdini_env_candidates()`、`job_entry_in_env_file()`、`job_env_diagnosis()`、
`_path_key()` 全部删除；`target_prefix(root, package_name)` 去掉 `save_copy`
与 `custom_base` 参数，只返回 `$HIP`（HIP）或 `$JOB/<包名>`（JOB）。

`window.py`：模块级 `_JOB_OVERRIDE` / `_JOB_CONFIRMED` / `_job_env_candidates()`
/ `_job_pref_env_file()` / `_job_persist_hint()`，实例字段 `_job_override`，
以及 `_job_state()` / `_job_needs_setup()` / `_check_job()` / `_job_value()` /
`_job_env_diagnosis()` / `_ensure_job_root()` 全部删除；新增
`_root_path_value()` / `_hip_value()` / `_root_dir()` / `_set_session_job()`；2026-11-21 二次反馈起 `$HIP` / `$JOB` 共用 `_root_path_edit` / `_root_path_btn`（`_on_browse_root()`），输入框恒启用。
生成方式两个 `QRadioButton` 与 `_EXTRA_QSS` 里的 `QRadioButton` 样式删除。

### 为什么要这样改（历史教训）

`$JOB` 展开值随 Houdini 启动方式变（GUI / hython / 是否带外部 HOME），
比较 `$HOME` / CWD / `os.environ["JOB"]` 来猜「有没有设置」连续多轮不可靠；
写进用户配置 `houdini.env` 又可能因 GUI 与无头读取的不是同一份而无效。
**结论：不猜、不读配置，由工具在打包时直接指定会话变量**，把不确定性
收敛到一个用户可见、可改的输入框里。

**坑：包根下拉项的 userData 不能被提示文字覆盖。** `setItemData(index, text)`
默认写 `Qt.UserRole`，会把 `addItem("$JOB", "JOB")` 存的 `"JOB"` 换成提示文字，
之后 `currentData()` 返回它、拼出 `$$JOB = D:/…` 这种假变量，`_base_dir()`
就判"不可用"（用户实测踩过）。提示一律写
`setItemData(index, text, Qt.ToolTipRole)`。

**坑：另存后 `$HIP` 会变成包目录。** 如果之后再用 `$HIP` 推包目录，会得到
`<包>/<包>` 这种嵌套路径。窗口在打包时把 `(base, pkg, package_dir)` 记进
`_last_base/_last_pkg/_last_package_dir`，zip 用这份快照，不重新展开。

## 线程模型（2026-11 复审改版）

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
copy_output_path 的用户拍板）。collect 的 log.debug 是扫描诊断，保留。

**样式**：品牌 token 体系——`qss.window_qss(_EXTRA_QSS)`，根
objectName=`htWindow`，主按钮走 components.PrimaryButton（htRole=primary）；
表格/表头等基础表没有的控件在 `_EXTRA_QSS` 里按 token 补（`.format`
双花括号写法同 automation/styles）；行状态色走 `QColor(theme.color(...))`，
提示/状态标签用 `htTextRole` 动态属性 + repolish（不要用裸 hex 内联样式）。

## 行操作

- **双击行** → `ui.networknav.jump_to_node(node_path, prefix="Package Project")`。
- **跳转前无条件切 Manual 更新模式**（2026-11-20 用户要求，二版收紧）：
  Auto Update / OnMouseUp 下跳到 filecache/sim/karma 等重节点都会当场重烤
  卡死（用户实测 OnMouseUp 也卡，一版只切 AutoUpdate 不够）；`_jump_to_node`
  里 `updateModeSetting() != Manual` 即用 **`hou.setUpdateMode()`** 切并在
  结果面板记一条（已 Manual 不重复记；切失败显式记 [失败]，不再静默吞错），
  恢复由用户在播放条手动选回。
  **坑：`hou.updateModeSetting()` 是只读 getter，传参会 TypeError——一版
  误当 setter 且被 try/except 吞掉，真机才暴露**；hython 实测
  `setUpdateMode` 设 Manual 读回正确。
- **右键**只有两项：跳转节点 / 在资源管理器中打开原路径（复制路径两项已按用户
  要求移除）。
- 原路径取 `ref.files[0]`（序列取第一帧），不是 `abs_path`——序列的 `abs_path`
  是带 `$F4` 的模板，磁盘上不存在这个文件；缺失引用会走 `reveal` 的 OSError 分支提示。

## 资源管理器定位（`ui/reveal.py`）

**不要**用 `subprocess.Popen(["explorer", "/select,<path>"])`：explorer 不按标准
argv 解析，Python 给整段加引号后它看到的是 `"/select,C:\x y\a.jpg"` 一个整体，
结果什么都不选中（用户反馈"跳转失败"就是这个）。正确顺序：

1. Shell API `SHOpenFolderAndSelectItems`（给文件路径，shell 自己打开父目录并选中，
   空格/中文都稳）——ctypes 里指针参数一律 `c_void_p`，否则 64 位句柄会被截断；
2. 退路：命令行字符串 `explorer /select,"<path>"`（引号自己拼，不走 argv 列表）；
3. 再退：`os.startfile(dirname)`。

## 执行结果面板

（扫描指示灯 √/! 已按用户要求移除，结果只走文本。）打包按顺序做三件事，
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
- 有任一失败 → 状态显示 **失败**（红），并 `notify.error`；全成功显示 **完成**（绿）；
  打包/压缩进行中显示「打包中…/压缩中…」并锁界面，取消显示「已取消」。
- 保存失败单独记一条，不影响已复制的文件与已改写的参数（undo 组仍可整体撤销）。
- 扫描排除统计按原因分列（目录/记账路径、未落盘输出、表达式驱动）。

## 打包 / 打包+zip

两个平级按钮（2026-11-21 三次反馈）：**「打包」**只做复制 + 改写 + 另存；
**「打包+zip」**走同一套打包链路，成功后自动压缩，无需再点一次。后者不再是
独立的「生成 zip」按钮：`_zip_btn` 仍叫这个名字，但启用条件与「打包」相同
（有勾选引用且布局无冲突），点击连 `_on_apply(True)`（lambda 固定实参，防
`clicked` 的 checked 误传）。确认后 `_zip_after_apply=True`；`_on_copy_done()`
在 `package_log.txt` 落盘之后调 `_maybe_auto_zip(ok)`，只在整条链路成功且
`_pack_session` 有效时自动 `_on_zip()`，失败 / 取消 / 普通打包都清标志。

`<包根>/<包名>.zip`，内容 = 包目录整体（按类型分类的 `geo/ tex/ render/ …`
+ 另存的 `<hip>_packed.hip`）。若当前 hip 不在包目录内（用户打包后又手动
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
- 不解析表达式依赖（`chs()` / Python 表达式）——表达式驱动参数直接跳过
  （见扫描规则）；不处理 `op:` 协议路径。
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

- 2026-11-21 四次反馈新增回归：`package pause abort OK`——`_WorkerGate`
  暂停阻塞 / `resume` 放行 / `cancel` 唤醒暂停中的等待（线程 + 超时保护）、
  `collect.resolve` 的 gate 钩子、三个 worker 的 gate 与 `cancel()`、
  窗口底部与遮罩按钮文案、`_on_pause` / `_on_abort` 的状态联动与按钮禁用。

- `tests/smoke_test.py`：`paths` 纯函数（帧模板 / needs_packaging / POSIX
  绝对形态 / flatten_dir / 包名净化）、分类 `category_for` / `_ext_chain` /
  `category_subdir_for`、默认包名 `default_package_name`、`target_prefix`、
  `scene_signature`、`selection_summary`（取消勾选联动）、`build_package_log`、
  分类布局 `build_layout(by_category=True)`；`target_for` 的 $HIP/$JOB 两种写法、
  `copy_plan` 去重、`_is_noise` 节点路径 vs POSIX 文件、菜单接线、窗口可
  实例化（htWindow / is_close_deferred / worker 可构造）、`reveal` 缺失路径
  必须抛 OSError；另跑 `test_theme_tokens.py`（窗口不得写裸 hex）。
- 2026-11-21 定稿新增回归：包根下拉只有 HIP/JOB 两项、不存在生成方式
  radio 与 `_ensure_job_root` 等旧入口；两个包根共用输出目录输入框（`package
  root output dir OK`）——`$HIP` / `$JOB` 下输入框都启用、留空 = 当前工程目录、
  `$HIP` 自定义目录只改 `_package_dir()` 落点而前缀仍 `$HIP` 且不 `putenv`、
  `$JOB` 自定义目录与 `putenv` 同源；相对路径在两种包根下都判不可用；
  确认弹窗分别核对 `$HIP` / `$JOB` 文案且不含「生成方式 / $JOB 当前 /
  环境变量 / houdini.env」；`paths` 里 7 个环境变量检测函数已删除。
- 2026-11-21 三次反馈新增回归：`package reset button OK`（重置清空列表 /
  勾选 / 计划 / 会话且按钮复位）、`package auto zip OK`（成功才自动压缩、
  失败 / 无会话跳过、标志一律清掉）、窗口注释与两个按钮文案、确认弹窗
  「自动生成」文案。
- 2026-11-20 用户反馈新增：缓存目录行按 `in_hip` 弱化（`TEXT_3`）并标
  「$HIP 内 · 」前缀，两种分支的文案与前景色都有断言。
- 2026-11-19 审查修复新增回归：目标唯一性（build_layout 碰撞加 `_2`）、
  UDIM 枚举（只收 1001/1002，不收 backup）、严格帧 glob（不收
  `sim.backup.bgeo.sc`）、Windows 保留包名（CON → pkg_CON）、非法 UTF-8
  配置留底 `.bak` 并回退默认。
- hython 探针（开发时用）：
  - 真实工程（`D:\VFX\HoutoolsTest\packagrTerst\untitled.hip`）：扫描出 6 个引用
    （3 张贴图含 1 张 `$HFS` 内置 hdri、filecache 缓存 50 帧、2 个缺失路径），
    缓存目标是 `$HIP/assets/geo`，复制计划 53 个文件；
  - 合成工程：filecache 缓存 3 帧，另存到包目录（basedir →
    `$HIP/geo/<类型>/…`、`sopoutput` 保存后能解析到包内文件、zip 含缓存）、
    失败路径（模拟复制抛错 → 状态"失败"、日志含源路径与原因）。

## 2026-11-19 代码审查修复记录

针对第三方审查报告（9 项）的处理，全部有代码 + 冒烟/hython 验证：

| 编号 | 问题 | 处理 |
|---|---|---|
| P1-01 | 包外目录展平碰撞、静默覆盖 | `collect.build_layout()` 统一目标/复制映射，重名目录自动 `_2/_3`；窗口表格、预览、打包共用 |
| P1-02 | 换 hip 后沿用旧打包快照 | 改为“打包会话”记录（base/pkg/package_dir/源 hip/保存 hip），只有复制+改写+保存全成功才登记；`_on_scan` 清理不匹配会话，`_on_zip` 二次校验并拒绝 |
| P2-01 | 不支持 UDIM | `paths.has_udim_token` + `collect._udim_files`（严格 4 位 Tile），目标保留 `<UDIM>` 模板 |
| P2-02 | ZIP 未过滤符号链接/junction | `_ZipWorker` 用 realpath 判边界，包外链接跳过并计数 |
| P2-03 | 非法 UTF-8 绕过 `.bak` 恢复 | `JsonStore.load()` / `_read_disk_locked()` 捕获 `UnicodeError`：留底 `.bak` 后回退默认；留底失败拒绝写入 |
| P2-04 | 扫描阻塞 GUI | 拆 `gather()`（主线程 HOM）+ `resolve()`（`_ScanWorker` QThread 文件系统）；关闭窗口沿用协作式取消 |
| P3-01 | filecache glob 过宽 | `_digit_files()` 严格 `^前缀\d+后缀$` 二次过滤 |
| P3-02 | 保留设备名未处理 | `sanitize_pkg_name()` 检测 CON/PRN/AUX/NUL/COM1-9/LPT1-9，加 `pkg_` 前缀 |
| P3-03 | COM 初始化未释放 | `reveal._shell_select()` 用 try/finally 配对 `CoUninitialize`（S_OK/S_FALSE 都算成功） |

## 2026-11-19 合并后复审修复（PR #6 已合并，另起本地修复）

PR #6 合并进 `main`（`5417fec`）后按第三方审核结论继续收紧，改动只落在
package 模块与其冒烟测试：

| 级别 | 问题 | 处理 |
|---|---|---|
| 高 | `collect()` 串联入口把**未展开**的 `hip_dir` 交给 `resolve()`，`gather()` 内展开的 `$HIP` 是死变量——无窗口调用时 `$HIP/galleries` 排除失效、`in_hip` 全 False、`$HIP` 内素材被展平 | `collect()` 先展开 `$HIP` 再同时传给 `gather`/`resolve`；`gather()` 去掉死代码，`hip_dir` 仅保留签名兼容 |
| 高 | `_session_matches` 第三条「当前 hip 在包目录内即放行」过宽，包目录里另存/打开别的 hip 仍会把旧工程打进 zip | 抽纯函数 `collect.session_matches_hip()`，只认 `source_hip`/`saved_hip` 精确匹配；窗口包装它，删掉宽松分支 |
| 中 | `build_layout` 把 `relpath` 结果直接拼进 `file_sub`，`sopoutput` 指到 `basedir` 之外时 `normpath` 会把复制目标写出包目录 | 显式拒绝带 `..` 的 `rel_dir`，并对每个目标做 `is_within(target, <包根>/<包名>)` 兜底 |
| 中 | `plan` 字典对「同一源文件被映射到两个不同目标」静默覆盖 | 冲突不再覆盖，统一收进 `conflicts`；`build_layout()` 改返回 4 元组，窗口发现冲突即中止打包并在结果面板逐条列出 |
| 中 | UDIM 只校验 `\d{4}`，`0001/2001/9999` 会被当 Tile；`<UDIM>` 与 `$F` 同现会把 `__HTFRAME__` 写进目标 | `_udim_files()` 补 1001–1999 数值判定；`_expand()` 对混合模板返回 None（拒绝） |
| 中 | zip 只统计文件链接、目录链接不计数；空包仍报「完成」 | 抽纯函数 `collect.archivable()` 供文件/目录共用；目录链接计数并从 `dirs` 摘掉；`count==0` 改「空包」告警态 |
| 低 | 重名 note 对同目录每条引用重复计数；UNC `//` 路径被 gather 提前判 noise；`_drop_stale_session(hip_dir)` 死参数 | note 按源目录去重、node-path 判定补 `not startswith("//")`、去掉死参数 |

**已知边界补充**：`gather()` 仍在主线程全量遍历 HOM 并逐参数 `expandString`，
两段式扫描只把文件系统 IO 移出主线程，超大场景仍可能有可感知停顿；
`<UDIM>` 与 `$F` 同时出现的路径模板不支持（直接跳过，不再写坏参数）；
`<UVTILE>` 仍不支持。

**回归**：`tests/smoke_test.py` 新增 `collect()` hip_dir 串联、会话精确匹配、
UDIM 范围/混合模板、布局越界与重复目标冲突、zip 归档边界纯函数等断言；
非法 UTF-8 用例补 `try/finally` 清理，不再在配置目录累积 `.bak`。

## 2026-11-19 H21 窗口构造崩溃（PySide6 6.5 包装类型粘连）

**现象**：H21 上打开 Package Project 直接崩，`_build_ui()` 里
`header.setSectionResizeMode(...)` 报
`AttributeError: 'PySide6.QtWidgets.QAbstractScrollArea' object has no
attribute 'setSectionResizeMode'`。traceback 显示 `python3.13libs/...`
是假象——`python3.11libs` 只是入口壳，`__path__` 指向真身，H21 加载的
业务模块 `__file__` 同样落在 `python3.13libs`，不能据此判断 H22。

**根因**：H21 自带 PySide6 **6.5.3** 的 shiboken 按「首次包装时请求的
类型」缓存 C++ 指针的 Python 包装；`QHeaderView*` 若先被包成祖先类
`QAbstractScrollArea`，之后 `horizontalHeader()` 一直返回该旧包装，
派生 API 全不可见。H22 的 **6.8.3** 按 C++ 真实类型解析（连显式
`wrapInstance(ptr, QAbstractScrollArea)` 都返回 QHeaderView），故不复现。
本机双版本无头探针已验证：6.5.3 降级后报的正是上面那条
AttributeError，重包后 `setSectionResizeMode` 恢复可用。

**处理**：新增 `houtools/ui/qtcompat.py` 提供 `rewrap(obj, py_type)`
（按 `shiboken6.getCppPointer` 重包，已是目标类型则短路；失败告警后
返回原对象）。`package/window.py` 与 `recipelib/browser.py` 取表头后
统一重包成 `QHeaderView`，并用 `hasattr` 能力探测守卫——最坏情况只是
少几列自适应策略，窗口仍可打开。`ui/dialogs._rewrap` 改为委托共享层
（对话框标准按钮的同款坑），名字保留。

**回归**：`tests/smoke_test.py` 固化降级包装→重包恢复派生 API、
H22 短路零开销、重包分支指针传递，以及窗口实例化后列 0 Fixed/34px、
列 4 Stretch 确实生效。H21 6.5.3 端到端实测窗口构造通过
（`col0=Fixed / col4=Stretch / width0=34`）。
## 2026-11-19 接手审查（ZCode，b7dda05 复核）

WorkBuddy 的「类型分类 + 8 项体验改进」提交整体复核通过：

- refs/targets 索引对齐正确（`_on_package` 里 `targets = [all_targets[i] for i in selected]`
  与所选 refs 一一对应，日志逐条目标不串行）；
- `package_log.txt` 在 `_on_copy_done` 落盘，自动压缩在其之后由
  `_maybe_auto_zip()` 触发并走 `_pack_session` 校验，日志必然先于归档写入、
  随 zip 带走；
- 分类去重（raw 首段 == category 不重复前缀）、UDIM 与 `$F` 混合模板拒绝、
  `selection_summary` normcase 匹配等均与既有回归断言一致。

**修正一处**：打包确认弹窗此前对「覆盖模式 + 自定义包根」也说「改写为
相对路径」，实际该组合只能写绝对路径（不随包移植）——当时按
生成方式 × 包根区分措辞。2026-11-21 起覆盖模式与「自定义包根」下拉项均已删除，
两种现存包根都是变量写法，统一写「改写 N 个参数为 $HIP / $JOB 下的相对路径」；
自定义绝对目录改由共用的「输出目录」输入框承担，它只改变产物落点、不改变
参数写法（`$HIP` 仍写 `$HIP/…`）。

## 2026-11-20 用户实测反馈（H22 真机，pkg-enh 首轮）

### ① `$HIP/...` 正斜杠序列全部误判「缺失」（高，已修）

**现象**：karma `picture` = `$HIP/render/thrusterfx/thrusterfx.$F4.exr`，磁盘
18 帧都在，扫描却标缺失（旧截图里同参数还只显示过 1 帧）。

**根因**：`$HIP` 展开成 `D:/...` **正斜杠**，Windows 上 `glob.glob` 返回的
最后一层分隔符是 **反斜杠**（`os.path.join` 拼 basename 所致）——
`_digit_files`/`_udim_files` 的严格正则按原样用 prefix 拼，混合分隔符
一条都不中 → files 空 → `Ref.missing`。filecache 没中招是因为 basedir
过了 `os.path.normpath`（统一反斜杠）。冒烟此前全用 `os.path.join`
（反斜杠）造数据，测不出正斜杠形态。

**修复**：`collect._norm_slash()` 把 pattern 与 glob 结果统一成正斜杠再
匹配；`_digit_files`、`_udim_files`（UDIM + 正斜杠参数同样会 0 Tile）
都走它。hython 对真实工程复现：修复前 0 帧，修复后 18 帧。
冒烟新增「mixed separator glob」组（正斜杠 prefix + 磁盘反斜杠文件）。

### ② 打包日志瘦身（复制计划按目录聚合）

`collect.compact_copy_plan(plan)`：同一对（源目录 → 目标目录）的搬运合并
成一行 + 文件数（`D:\...\v1 -> <包>\geo\pyro_thruster_plasma\v1（50 个文件）`），
散文件保持逐条；`build_package_log` 的复制计划段改用它。150 帧序列不再
刷几百行。纯函数，冒烟断言「序列帧不逐文件列」。

### ③ 表格字号可调（Ctrl+滚轮；右键菜单按用户要求已去掉）

- **Ctrl+滚轮** 在表格上缩放字号（7–24pt 夹紧），行高
  `resizeRowsToContents()` 跟随；`_fill_table` 末尾也调一次，重扫后
  新行保持当前字号。
- 右键「表格字号」菜单 2026-11-20 按用户要求移除——缩放只留 Ctrl+滚轮。
  右键菜单后来又加了批量勾选项（见 ⑦），现在是「勾选 / 取消 / 反选所选」
  + 「跳转节点 / 打开原路径」。
- 基线字号 `_table_default_pt` 在 tool_fonts.apply 之后取一次；只影响
  本窗口会话，不持久化（窗口复用重建即回默认）。

### ④ 列宽直接拖动（2026-11-20 用户要求）

- 数据列（节点/参数/参数现值/打包后参数值/状态，2026-11-20 表头由 原路径/目标 改名）全部 `Interactive`——之前
  `ResizeToContents`/`Stretch` 模式 Qt 不响应拖动，用户拖不动；勾选列
  仍 `Fixed` 34px；`setStretchLastSection(True)` 让状态列吸收余宽，
  其余列宽保持用户拖过的值。
- 初始宽度 200/90/300/300，用户可自行调整；冒烟断言已同步
  （6 列、0=Fixed/34px、1–5=Interactive、stretchLastSection、col4=300）。

### ⑤ 「含空输出路径」勾选移除（2026-11-20 用户拍板）

- 未落盘的输出既不会被复制也不会被改写（缺失引用打包时跳过），勾了
  只多一行「缺失」、无可操作价值——移除，扫描固定只收已落盘输出。
- `collect.gather/resolve/_ScanWorker` 的 `include_output` 参数保留
  （无窗口调用/测试用），窗口固定传 False；跳过统计 not_written
  照常记，结果面板仍会显示「未落盘输出 N 个」。

### ⑥ 「类型」列并入「状态」列（2026-11-20 用户拍板）

- 表格 7 列 → 6 列：`_COL_KIND` 删除、后续列号前移（节点/参数/参数现值/
  目标/状态），`Ref.label` 属性保留（日志/调试用）但表格不再展示。
- 合并后的状态文案吸收两列信息：缺失 → 「缓存缺失/引用缺失」（kind
  前缀保留）；filecache → 「缓存目录 · N 帧」；UDIM → 「`$HIP` 内|包外 ·
  UDIM N 块」（此前状态列把 UDIM 误写成「序列 N 帧」，顺手修正）；
  序列 → 「`$HIP` 内|包外 · 序列 N 帧」；散文件 → 「`$HIP` 内|包外 ·
  N 个文件」。
- 行色：缺失红；普通行 `$HIP` 内弱化（TEXT_3）、包外用 TEXT。**缓存目录行
  （rewrite_dir）此前恒亮，2026-11-20 二次反馈后同样按 in_hip 弱化 + 状态列
  加「$HIP 内 · 」前缀**——`$HIP/geo` 的 basedir 与序列行一样本就可移植。

### ⑦ 勾选改为 Windows 文件夹式多选（2026-11-20 用户拍板）

用户反馈「多选后不可能一起勾选」。调研结论：**全库没有可复用的同类实现**
（唯一带复选框的表格就是本工具自己；其它列表都是默认 `SingleSelection`，
Automation 甚至是手写单选），因此按用户要求参考 Windows 资源管理器交互：

- `QAbstractItemView.ExtendedSelection` + `SelectRows`：Ctrl 加选 /
  Shift 连选 / 拖拽框选；`Ctrl+A` 全选行。
- **选中多行后点任一行的勾选框 → 整批一起切换**（Windows 语义）。
  坑：Qt 在点勾选框时会把 selection 收到当前行，等 `itemChanged` 触发时
  选区已经没了——所以在 `eventFilter` 的 `MouseButtonPress` 里先把选区
  快照存进 `_check_batch_rows`，`_on_item_changed` 再用它做批量。
- **空格键**切换选区：全勾则整批取消，否则整批勾选。
- **右键菜单**：勾选 / 取消勾选 / 反选所选（N 项）+ 原有跳转节点 /
  资源管理器打开原路径；右键点在未选中的行时先选中该行。
- **点表头勾选列** = 全选/全不选（对应 Windows 详细信息视图表头复选框）。
- 批量改 `setCheckState` 一律用 `_filling` 标志包住，避免 `itemChanged`
  逐行回灌；复用 `_set_rows_checked()` / `_invert_rows()`。
- 原有「全选 / 清空」按钮保留（作用于**勾选状态**，与表头等价）；
  顶部新增的「重置」是清**整个列表与结果**，两者语义不同，不要合并。
- 表格级 tooltip 仍不设（用户反馈空白区弹 tooltip 干扰视线），交互说明
  挂在「全选」按钮 tooltip 上。

## 2026-12-02 外部审查修复（勾选语义 + 并发临时文件）

第三方代码审查报告（2026-12-02）确认三项 P2，本模块占两项，均已修复。

### P2-01 布局冲突改按勾选集合判定（中，确定）

**旧行为**：`_on_apply` 在按勾选筛选**之前**对全量 `self._refs` 调
`collect.build_layout()`，任何一条引用（哪怕用户已取消勾选）产生的冲突
（filecache 文件越出 basedir、同源多目标、目标越出包根）都会中止整次打包；
`_update_status` 的按钮门控用的也是这份全量冲突（`self._conflicts`）——
取消勾选问题行后「打包/打包+zip」依然灰着，勾选形同虚设。而待复制数/体积
（`selection_summary`）一直是按勾选算的，语义劈叉。

**修复**：

- 新增 `_selected_conflicts()`：只对勾选引用重算 `build_layout` 的冲突。
  纯路径计算无文件系统 IO，勾选每次变更重算成本可忽略。
- `_update_status` 门控（按钮禁用 + 「布局冲突 N 处」提示）改用它；
  `_on_apply` 改为先按勾选筛选、再对同一集合算布局——`targets` 与
  `refs` 天然同序对应（`_rewrite_parms` 按 `zip(refs, targets)` 消费）、
  复制计划只含勾选引用的文件，不再按原始索引回捞。
- `self._conflicts` 属性删除（无读者）；`_refresh_targets` 仍按全量引用
  算布局，只喂表格「打包后参数值」列——**展示与门控分离**：未勾选行的
  落点照常显示，但不参与冲突判定。

**回归**：`package selection-scoped conflicts OK`——勾选含冲突行时报冲突、
按钮禁用；只勾正常行时冲突消失、按钮解锁；`build_layout(勾选集合)` 的
targets 与 refs 数量一致、plan 只含勾选文件。

### P2-03 复制/压缩临时文件唯一化（中，确定）

**旧行为**：`_ZipWorker` 写固定 `<zip>.part`——菜单窗口与 Home 内嵌页面
是文档化允许并存的双实例（`dev-notes/home.md`「双实例不互通」），跨进程
同理；两实例并发压缩同一目标会互相截断/误删对方的临时文件、最后 `os.replace`
由竞争时序决定内容。`_CopyWorker` 直写目标，并发打包同一包目录时两个
`copy2` 交错写入会写坏文件。

**修复**（对齐全仓既有约定：`core/settings.py` JsonStore、
`recipelib/transfer.py` 导出临时名都带 PID+线程 id）：

- `_ZipWorker` 临时名 `<zip>.part<PID>_<线程id>`，各写各的互不干扰；
  正式 zip 的并发提交语义 = **最后完成者整体覆盖**（`os.replace` 原子提交
  的都是完整归档），不引入跨实例锁。
- `_CopyWorker` 每文件先写唯一临时名 `<目标>.~htpart<PID>_<线程id>`、
  成功后 `os.replace` 原子落位（finally 清残留）——目标路径任何时刻都是
  一份完整拷贝，取消/失败不在正式名上留半个文件。
- 崩溃残留的临时文件**不主动清扫**（清扫会误删另一实例的在写文件）；
  `_discard` 只清自己那份。

**回归**：源码守卫断言两个 `run()` 的临时名都含 `os.getpid()` +
`threading.get_ident()`；`run()` 同步直跑端到端——复制原子落位、缺失源
记失败、无 `~htpart` 残留；zip 归档完整可开、无 `.part` 残留。

**顺手修正**：`_hip_value()` 的 `import hou` 此前在 try 外，与「失败返回
空串」的契约矛盾，无头环境（smoke 复用 `_update_status`）即抛
`ModuleNotFoundError`——挪进 try。
