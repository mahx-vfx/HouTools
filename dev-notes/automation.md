# Automation 执行引擎与面板接入

适用：`houtools/automation/execution_engine.py`、`houtools/automation/window.py`、`houtools/automation/path_tracker.py`（本笔记是该模块的完整机制与坑表）。

## 执行引擎（execution_engine.py）

- QThread；Houdini API 经 `hdefereval.executeDeferred` + Event 同步派发主线程。**无超时同步等待是有意设计、禁止加超时**（原因与取消语义见本笔记「执行引擎」与「界面接入」；引擎侧禁止加超时）。
- **主循环单点 `_run_tasks`**，`run()`（QThread 入口）与 `run_sync()`（无头子实例入口）共用。`headless=True` 时只做一件事：Flipbook 任务在派发前**单条跳过**（记进 `_skipped`，不计成功也不计失败，其余任务照常），见「无头模式」。派发不特判——hython 里 `hdefereval` 不可导入，`_run_deferred` 自动直接执行。
- **任务循环包在 try/except BaseException/finally 里**（2026-10 审查修复）：按钮回调脚本抛 SystemExit 等非 Exception 的 BaseException 会穿透逐任务的 except Exception，漏了 finally 会让 `all_completed` 永不发——UI 永久停在「停止中…」、stdout 重定向挂到面板销毁。现在记账（fail+1）+ log.error 后吞掉，finally 必发 `all_completed`；在途任务按 cur_idx/cur_start **补发一条失败的 `task_completed`**（逐任务 except 接不住它，日志该任务有始有终），任务收账后 cur_idx 置 None 防重复补发。
- `dl_Submit` 特例：工程从未保存过直接报错跳过（否则 hipFile.save 弹"保存工程"对话框阻塞无人值守队列），点击前强制 `hipFile.save()`，失败则跳过点击。**"从未保存"判据必须走 `_hip_never_saved` 能力探测链（hasNeverSaved > isNewFile > untitled 基名）**——`hou.hipFile.hasNeverSaved` 在 H22.0.429 不存在（2026-11 真机 AttributeError，`isNull` 也没有；该版本实际 API 是 `isNewFile`，未保存过为 True），写死任何单个 API 都会在别的版本翻车。
- Flipbook 帧范围解析失败 warning 后沿用场景原范围。
- **flipbook 设置必须 `flipbookSettings().stash()` 复制后再改**（与 capture_viewport_embed 同一手法——直接改活对象会把用户的输出路径/帧范围永久留脏，save_to_disk=False 还会把用户输出路径抹成空串）。
- 失败任务的 task_completed 耗时上报真实耗时（曾硬编码 0）。
- `_execute_open_dw` 的 Popen 带 CREATE_NO_WINDOW（防配置成控制台程序弹黑框）。

## 界面接入（window.py，Python Panel）

- `create_panel_widget` / `open_floating_panel`（`hou.pypanel.installFile` + `createFloatingPanel`）；节点拖放为 Houdini 原生投递（MIME text 是逗号分隔的节点路径）。
- **运行态收尾单点归 `_on_all_completed`**：closeEvent 不复位 `_running`（面板是 pane 子部件收不到 close，复位会造成"假空闲"）。
- **「新建配置」入口与下拉切换同款运行中守卫**（2026-10 审查修复）：运行中/停止中新建同样会重建全部槽 + `_load_settings` 覆写运行设置（日志中途静默停写），此前唯独这个入口漏了。
- **stdout tee 带属主 + 收尾沿链 splice（`_strip_owned_tees`）**（2026-10 审查修复）：重定向是进程级单槽，复制停靠页签可造出第二个 Automation 面板——无属主时 W1 收尾会把 W2 的 tee 顶掉、W2 开工会剥掉 W1 的。摘除不要求自家层在栈顶：沿 `_original` 链把属主是自己（含无属主遗留）的层 splice 掉（prev._original 跳过），别的存活面板的层不动——只剥栈顶的旧写法在"W1、W2 同时执行、W1 先收尾"时会把自己的 tee 永久埋在链里、再被 W2 收尾用捕获值顶回栈顶。Start 时不再另存 `_orig_stdout`（嵌套时捕获值可能是别人的 tee，用它还原反而互踩）。
- **去重浮动面板 close 前查 `_any_panel_running`**：重复实例里有引擎在跑时本轮跳过去重（close = 协作式放弃数小时任务），空闲后再收。
- 任务槽小图标（jump/folder）模块级缓存：每槽重建 = 重复读盘 + QSvgRenderer 解析，100 槽配置每次载入付 100 倍代价。
- **跳转/取景实现已迁 `houtools/ui/networknav.py`**（2026-11，Video to Sequence 的媒体来源跳转按钮复用同款）：`_jump_to_node` 方法是委托薄壳（空路径文案经 `empty_message` 参数保持原文"该任务未填写参数路径"），模块级 `_frame_node_in_editor` 保留别名防旧引用；图标缓存仍在本模块未迁。
- stdout 重定向恢复不看日志开关现值（开关可能运行中被改），Start 前预还原防 `_LogTee` 嵌套。
- 未知任务类型**与缺失 type 字段**都渲染为禁用占位槽并**原样透传保存**（不落默认 BUTTON_CLICK——缺 type 走默认会在首次 Start 保存时把原始 params 形状永久改坏，2026-10 复审补齐）。
- **stdout 重定向的生命周期必须不依赖面板存活**：tee 是进程级替换，面板执行中被销毁时（pane 可关、收不到 closeEvent）实例的 `_restore_stdout` 不可达——`destroyed` 连模块级 `_force_restore_stdout`（沿链 splice 本属主层）+ `_close_log_file` 兜底。
- `_LogTee` 实现 `__getattr__` 转发原始流（fileno/isatty/encoding 等被第三方库访问时不炸）。
- 执行日志句柄在 Start 时惰性打开、`_write_log` 全程持 `threading.Lock`（tee 挂在 sys.stdout 上任意线程的 print 都会进来，无锁时两线程同首调 `_get_log_path` 会拿到不同文件、日志分裂）。**Start 在主线程先预热 `_get_log_path` 缓存再置 `_log_active`**（2026-10 复审补）：置位后到首次 `_write_log` 缓存路径前的窗口期里，任意线程的 print 会代调 `_get_log_path`——其内含 `hou.getenv`，HOM 跨线程无官方承诺（对齐引擎"预读后传入"约定）。
- 面板居中过滤器 `_PanelCenterFilter` 由 `_PANEL_FILTERS` 持引用保活到首次 Show 自摘，**自摘时同步 `discard(self)`**（2026-10 复审补，防无 parent QObject 连同其持有的 HOM FloatingPanel 包装滞留累积）。**默认位=主窗口正中再左移 1.25 个面板宽**（约定：半→一个半过头左缘贴屏→回拉四分之一身位；定位数学单点在 `_apply_default_position`，Show 过滤器/0ms/150ms 兜底三条路径共用；主窗较窄时面板左缘可能越出屏幕，属用户自担的可拖回状态）。
- **应用级过滤器的 obj 类型守卫（2026-10-28 H21 真机实测）**：Houdini 21 会把原生 `QWindow` 的 Show 投进应用级事件过滤器（QtGui 层对象，没有 `windowTitle`；H22 未投过此类事件）——`_PanelCenterFilter` 曾直接 `obj.windowTitle()` 被 AttributeError 打崩。凡应用级过滤器的回调：先 `isinstance(obj, QWidget)` 再调部件方法，或只用 QObject/身份比对 API（Automation 的 Delete 过滤器拿 obj 比 `windowHandle()` 同一性、fonts 的 ChildAdded 走 `property()/parent()` 均属安全写法，已逐一核查）。

## 杂项防护

- **「设置」对话框 exec 后必须 deleteLater**（全仓 exec 站点成文约定的最后一处漏网）：`QDialog(self)` 有 C++ parent，Python 局部变量出作用域不析构——每开一次往面板挂一个隐藏对话框。复选框值先取到局部变量再删，不挂 self 属性。
- **`_write_log` 的 `_log_active` 检查必须在 `_ensure_log_lock()` 之内**：它防的正是与 `_restore_stdout`（持同锁清 `_log_active`/`_current_log_path`）的竞争——检查放锁外会在竞争窗口"检查通过后路径被清空"，惰性创建重算路径、同分钟撞出 `.2` 分裂日志文件。

## 自动保存（window.py）

- **语义**（约定，翻掉原"仅 Start 落盘/关窗不保存"）：任务 JSON **改动即存**。编辑入口统一汇 `_mark_dirty`（置脏 + 600ms 单发 QTimer 防抖——连续打字每秒至多 1-2 次写，几十 KB 的原子写本地/SMB 均无感，性能不是该改动的约束）。
- **装载守卫是第一设计点**：`_dirty_loading` 计数器（可嵌套）在程序化填充期间抑制脏标记——`_load_data` 重建槽、`_create_slot_widget` 内 populate 恢复值/类型都会触发 textChanged/currentIndexChanged，不守卫就会"打开面板即写盘"甚至把空槽覆盖回配置文件。叶子控件（parmPath/webhookUrl/flipbook 三框/saveToDisk/slotEnabled）的接线放在 populate **之后**，装载期信号天然不进脏标记；combo 的 `_on_type_changed` 走守卫（populate 恢复类型会触发它）。
- **flush 四点**：Start（取消挂起防抖后 `_save_data` 全量写）、`_on_config_changed`/`_on_new_config` 切走前、`closeEvent` 开头。**自动保存只写 `_current_config_name`，绝不走 `_save_data`**——那会按下拉当前文本决定落盘名（可能创建新文件），输入到一半的名字会被当文件名。失败只记 warning 不弹窗（后台动作不打断编辑，下次改动再试）。
- **容器级编辑显式标记**：增/删槽（非批量分支）、右键插入、数量调整、拖动实际换位（`_on_handle_released` 里 mark——仅点击/原地放下不写盘）；批量重建由调用方统一标记。槽参数值编辑走创建期接线，无需逐点调用。
- **拖动重排 = 拖动期冻结、松手一次提交**（约定）：拖动过程中**不移动任何槽、不刷新序号**，只按 handle 中心 Y 更新"插入缺口" `_drop_gap` 并画一条 `_drop_indicator`（`_slot_container` 的子控件绝对定位、不参与布局——若用布局内控件占位，指示线自己会把 handle 中心推偏、索引计算抖动）；松手时才 `_move_slot(gap>source ? gap-1 : gap)` + `_renumber_slots`。旧实现边拖边实时换位，序号标签跟着卡片走，拖动期各位置上的序号会不断变化（实测反馈为"实时改变序号"）。缺口语义为"插到第 i 槽之前"（0..N），原位放下对应 gap==source 或 source+1（换算后相等，no-op）。删除/清空/切配置重建时统一 `_reset_drag_state()` 复位状态并隐藏指示线。
- **运行中编辑照常落盘**：引擎持有的是 Start 时的 TaskItem 列表，运行中的编辑不影响当前 run，落盘内容即下一轮草稿。运行中切配置/新建配置仍被既有守卫拒绝（与自动保存无关）。
- **destroyed 兜底取消引擎（2026-11 复审修复）**：pane 直接销毁收不到 closeEvent，旧版 destroyed 只恢复 stdout——引擎被 `_LIVE_ENGINES` 持引用继续跑剩余队列且无法再取消。新增模块级 `_cancel_engine_on_destroy` 连接 destroyed（只碰 `owner._engine`，不触摸已销毁控件）；取消仍协作式（在途任务收尾后停，后续任务不再启动）。
- **flush 返回 bool（同批）**：`_flush_dirty_tasks` 失败时脏标记保持置位；`_on_config_changed`/`_on_new_config` 检查返回值，失败阻止切换/新建（下拉回弹+提示）——旧版失败仍继续重建槽，编辑既未保存又从界面消失。
- **Webhook URL 脱敏（同批）**：`_mask_webhook_url` 只留 scheme://host；日志头与 Timeout/Connection/HTTP 异常全部走脱敏版（HA 的 `/api/webhook/<id>` 路径即凭证，requests.HTTPError 的 str 带完整 URL 必须重抛）。
- **留底失败拒绝写入（同批）**：`AutomationDataManager._backup_corrupt` 返回 bool；留底失败（权限/占用）时 save/save_settings/ensure_dw_config 拒绝写入——原件还在原位，继续覆盖会把唯一可抢救副本冲掉。
- **上次使用配置按机器随工程持久化**（约定，原共享单文件翻案）：`{HIP}/HouTools_cfg/Automation_last.<主机名>.json`（`load_last_config/save_last_config`，tmp+os.replace 原子写；主机名经 `config_hostname` 净化）。标记放 `HouTools_cfg/` **顶层**而非 `Automation_json/` 内——后者 `*.json` 会被 `list_configs` 枚举进下拉，标记混进去污染下拉。窗口打开恢复（标记指向的配置须仍在 `list_configs`，被删回落默认=本机计算机名配置）；`_on_config_changed`/`_on_new_config`/`_save_data`（Start 改名）三处赋值点回写 `_persist_last_config`（失败只 debug——可再生缓存，失败不影响切换本身）。损坏标记只告警按未持久化处理，不做 .bak 迁移（每次切换重写）。**旧共享标记 `Automation_last.json` 只读兼容**：本机标记缺失时回读、永不回写（升级用户的上次选择不丢）。smoke 用 patch 类方法 `_hip_base` + `config_hostname`（打桩 `WS-TEST`）把配置根与机器名隔离验证。

## 多机器隔离与写盘冲突

- **背景**：多台机器共用同一工程目录时，原默认配置 `Automation.json` 是所有人共写的单一文件，「改动即存」会静默覆盖对方任务（`save()` 整文件替换 tasks、跨进程无合并基检查）。执行本身安全（引擎持 Start 内存快照，运行中外部改文件不影响本次 run），风险在写盘侧。
- **身份选材**：**计算机名（hostname）**，不是用户名（公司内网重名常见）也不是 IP（DHCP 会漂移、多网卡多 IP、无外网内网取不准）。`config_hostname()` 在 data_manager（window 不能反向 import data_manager 的下游——`_sanitize_config_name` 在 window.py，hostname 净化必须自含在 data_manager）。
- **rev 乐观并发**（不用 mtime——NAS 跨机器时钟偏差不可靠，hdrlight 有教训）：配置 JSON 顶层 `rev` 每次写盘递增（`save`/`save_settings` 都推进）；`save(..., expect_rev=)` 与盘上不符抛 `ConfigConflictError`（**不写盘、不留底**）；损坏文件留底恢复后按调用方期望放行（内容已保底 .bak，不属于"他人修改"）；`read_config_rev` 对损坏文件按 0 只 debug——留底流程那边已有 warning，rev 读点高频不刷屏。**save 的 except 链必须先 `except ConfigConflictError: raise`**——否则冲突落进通用失败分支被伪装成"写盘失败 return False"。
- **窗口侧冲突三选 `_resolve_conflict`**：`dialogs.choice`（ui/dialogs 新增的 N 按钮模态，Esc/关闭映射最后一键）弹 覆盖/另存/取消——覆盖=不检查 rev 强制写（rev 按盘上现状递增）；另存=`_prompt_save_as_name` 输入循环（sanitize 校验 + 已存在确认覆盖）落新配置并切换+回写标记+`_load_settings`；取消=清脏恢复磁盘镜像（`_load_data` 刷新 rev 基线，**不会再触发弹窗**直到对方下次改动——比"编辑留在面板下次再试"好：不留每次写盘再撞冲突的尾巴）。三结局都算 flush 已解决返回 True；False=弹窗异常/另存被放弃。`_save_data`（Start 路径）冲突解决后统一返回磁盘现状——取消结局不能拿面板旧内容起跑，那正是被放弃的草稿。弹窗触发时点在自动保存（600ms 防抖写盘）上——计算机名隔离后只剩故意共用配置才走到，频率极低可接受。**执行中/停止中不弹窗不重建**（2026-12-02 审查修复）：`_resolve_conflict` 可达自运行期必然活跃的自动保存通道（防抖 flush / hideEvent / closeEvent——flush 在引擎取消之前），而取消分支的 `_load_data()` 重建全部槽、`_load_settings()` 覆写 `_log_to_disk_enabled`（被盘上值翻 False 后剩余日志静默停写）——正是三个配置入口「执行中拒绝」守卫防的失效模式。运行态（`_running/_cancel_requested`）下入口直接返回 False、脏标记保留，按 IO 失败同款语义由下次编辑/收尾重试（收尾 toast 走 `_warn_flush_failed`）；运行结束后的下一次 flush 正常弹三选。
- **rev 基线跟踪**：`_config_rev` 在 `_load_data` 加载后统一刷新（切配置/新建/删除回落都经它，单一刷新点）；每次成功写盘（flush/`_save_data`/`_save_settings`/冲突覆盖/另存）后从盘上重读。同机复制页签造出的第二面板编辑同一配置 → 对方写盘后本面板下次 flush 撞冲突弹窗——属"故意并发"，三选可解。
- **「删除配置」`_on_delete_config`**（`configDeleteBtn`，新增入口——此前无删除）：目标=下拉所选（sanitize）；**确认前置覆盖幽灵项分支**（实测反馈：删除回落后的默认配置与当前同名=幻影项、盘上无文件，恰逢防抖窗口内二次点击曾走幽灵分支**无确认直接重置面板内容**——刚编辑的任务瞬间消失；现任何删除路径一律先确认，幽灵项确认文案=「尚未落盘，将清空面板并切回本机默认配置」）；**确认后停防抖清脏**（删除意图优先于自动保存，防 flush 把文件原样重建；幽灵分支同样需要——挂起的定时器会把回落前的旧草稿写进默认配置文件）；`_switch_to_default_config` 入口也停防抖清脏（双保险）；文件存在的确认亮**配置名/任务数/文件路径**；`delete_config` 失败（占用）warn 保文件；标记指向被删名 → `remove_last_config`；删当前配置 → 回落本机计算机名配置（标记随后重指向默认——终态标记=WS-TEST 类，不是 None）；运行中/停止中守卫（删掉的是下一轮草稿）。**按钮点击态走动作面**（`_DELETE_BTN_STYLE`：常态 `INK_850` 底 + `TEXT` 字、pressed 换深砖底 `ACCENT_FILL #c93b23` + 冰蓝字 `ON_ACCENT #e6f7ff`；hover 底色 `INK_800` + 边框 `ACCENT #ff5c38`——破坏性操作颜色语义，option A 约定）。
- **关闭/隐藏收尾 flush 失败 toast `_warn_flush_failed`**：closeEvent 与 hideEvent 都检查 flush 返回值，失败 toast「配置 X 保存失败，未落盘的修改可能丢失」。**不拦关窗**——停靠页签关闭无否决通道（收不到可否决的 closeEvent），且盘满/权限坏掉时把使用者锁在关不掉的窗口里更糟；提示作用是让使用者明白"为什么改动没了"。**去重 `_flush_warned`**：closeEvent 后紧随 hideEvent 双触发，一次可见周期只告警一次，showEvent 重置。编辑期 flush 失败维持只记日志不打断（会随下次编辑自动重试）。
- **工具栏两排布局**（约定）：第一排=配置下拉/新建/删除/设置（右对齐），第二排=数量控件 + 〈20px 固定间距〉+ **执行/自动填充/清空**（单排过挤；间距作呼吸感——紧贴加减号太挤，约定）。**窄面板防挤压**：工具栏总最小宽超出面板宽时 QBoxLayout 会把各项压到**最小提示以下**（此前 combo 的 `setMinimumWidth(160)` 也守不住，实测被压到 143，文字与相邻按钮挤在一起视觉重叠）。修法：六个工具栏按钮 `setMinimumWidth(sizeHint().width())` 锁定文字宽度，下拉框改为唯一让位项（minW=36 仅箭头，自身文字超宽在自己框内裁剪）；注意 `sizeHint` 要在字体应用后取（`tool_fonts.apply` 在 `_build_ui` 前）。
- smoke 新增：按机器标记断言/旧标记兼容/rev 递增与冲突不写盘/损坏放行/窗口级三选（patch `dialogs.choice`/`prompt_text`，**注意 `_flush_dirty_tasks` 前必须 `_mark_dirty`**——无脏标记 flush 空跑返回 True 根本不进冲突路径，曾漏）/删除三态/关闭 toast 去重（`call_count == 1`）。gen_about_shots 的 `shot_automation` 补 patch `config_hostname → "Automation"`（默认配置名才能对上演示数据文件）。
- **日志默认保存**：`log_to_disk` 缺省翻为 True（`__init__` 初值 + `_load_settings` 双处），配置文件显式 false 才关闭——既有配置里已写 false 的保持关闭（持久化语义优先于默认值）。设置对话框复选框、tooltip 不变。
- **完成摘要固定四段**（约定）：`... — 总共 N，成功 X，失败 Y，取消 Z`，总共 = 成功+失败+取消（本次运行的启用任务数，禁用任务不计），取消 0 也显示。引擎协作式取消生效点（循环顶部 `_cancelled` 分支）统计 `sum(enabled for tasks[idx:])` 记入 `_cancelled_count`（在途任务已完成收尾、计入各自结果，不计入取消数）；`_on_all_completed` 在 `finally` 复位 `_engine` **之前**读取——print 经 tee 同落日志与控制台（两条通道同一条输出，无需单独 logger 行）。

## 节点路径跟随改名（path_tracker.py）

BUTTON_CLICK 任务的 `params.node_path` 存工程外部 JSON，节点改名后按旧路径解析失败（引擎报「节点不存在」）。path_tracker 用 `hou.Node.addEventCallback` 让路径像原生参数引用一样实时跟随。**方案对比结论（约定）**：锚点表达式方案（借 `chs()` 原生重写）虽零簿记，但实测祖先改名不触发 `ParmTupleChanged`（实时 UI 通道在父级改名上失灵）+ 锚点进 hip 污染 + task↔parm 双真值协调，弃用。

### 机制（全部经 H22.0.429 / H21.0.440 hython 无头探针实测）

- **只跟随改名，删除不订阅（约定）**：原节点被删 → 链接变死链保留（与原生 `chs()` 死链行为一致——「删除掉链接就掉了」）。`BeingDeleted` 全面移除——**删除场景零 Python 介入，批量删除与纯净 Houdini 逐比特一致**（此前 BeingDeleted 回调内做重活曾致删 30 节点卡顿数秒/崩溃，收窄后该场景构造上不存在）。事件面 = 每被引用节点 + 祖先链的 `NameChanged`。
- **事件事实**：`NameChanged` 在 `setName` **同一同步调用栈内**触发（无事件循环依赖、无头可用）；kwargs 只给 `node`（新路径）+ `old_name`，旧绝对路径由 `compute_old_path` 反推。**父级改名只在父节点上发事件，子节点零事件**——祖先链（`parent()` 上溯，`/` 根除外）必须一并注册。
- **注册元组必须全是 EnumValue**：SWIG 对象 `dir()` 带 `thisown` 等非枚举属性，动态拼 `nodeEventType` 元组会 TypeError（实测）——`_event_types()` 写死单个成员（NameChanged）。
- **hipFile 订阅签名与 Node 版不同**：`hou.hipFile.addEventCallback(callback)` 只收**一个**参数（Node 版是 `(types, callback)`），事件类型在回调参数里过滤；`AfterLoad` 每次开工程触发。`AfterLoad`/`AfterMerge` → `reset_all()` + `reconcile()`；`AfterClear` → 只清登记。
- **回调不进 hip**：实测保存前改名触发、重载后改名零触发、hip 二进制无任何回调/插件痕迹——工程可移植性零污染（无插件机器打开完全干净，行为与从未装过一致）。
- **复制节点不带回调**（实测）——回调是节点对象上的会话状态。语义正确：任务引用原节点，复制件不该接管引用；`copyTo` 会在父网络发 `ChildCreated`（二期重绑可用）。
- **sessionId 无资格当持久身份**：跨改名稳定（10→新路径）但**删除后重建复用**（10→10，`nodeBySessionId(旧)` 解析到新节点=冒名顶替）、**跨存档失效**（10→None）——登记键用路径字符串 + 事件簿记维护。
- **农场零足迹三层防线**：① uiready 本身仅交互会话执行（Houdini 机制，实测无头会话 HOUDINI_PATH 上的 uiready 不跑）；② `bootstrap()` 挂 `hou.isUIAvailable()` 闸门；③ 事件处理器全程 try 兜底，Houdini 自身对回调异常也是打日志不崩会话。**456.py 不可用作引导**：H22 实测它在无头会话也跑（带不带 hip 启动都执行）、且**同一会话每次 load 都重跑**——用它等于农场每个渲染任务都执行一遍引导。
- **启动双保险**：uiready 引导时 `AfterLoad` 订阅 + 立即 `reconcile()`——GUI 启动 hip 可能先于 uiready 加载完成，兜住这个时序缝隙。

### 单写者写盘协议（最关键设计点）

- **改名引发的配置写盘只由 tracker 完成**：读盘上最新内容 → 只改命中 `node_path`（**整段匹配**：相等或 `old + "/"` 前缀，`/obj/geo1` 不得误命中 `/obj/geo10`）→ `save(expect_rev)` 原子写，`ConfigConflictError` 重读重试（有限次，重试必须重新 load——盘上已被他人改过）。
- **写盘成功后通知面板刷新 `_config_rev`**：tracker 写盘推进盘上 rev，面板不重读基线的话下次 flush 撞 `ConfigConflictError` 弹窗（界面上凭空弹冲突=体验灾难）。
- **面板观察者 `_on_paths_changed` 只做展示层**：命中槽 `parmPath` 程序化 setText **必须 `blockSignals`**——否则程序化 setText 触发 textChanged → `_mark_dirty` → 防抖全量写盘（内容与 tracker 刚写相同，冗余且在装载期会与基线错配）。装载期（`_dirty_loading > 0`）setText 照常执行（槽文本对齐盘上新值，信号被屏蔽零写盘）。
- **面板编辑挂起的 600ms 窗口内发生改名**：tracker surgical 写盘（只动 node_path）+ 面板槽文本同步 + rev 刷新——面板 flush 全量写时槽文本已含新路径，无冲突无丢失。多机器真并发（A 机改名 B 机编辑）仍走既有 rev 三选弹窗，属既定行为。
- **观察者协议**：`{"kind": "renamed", "changes": ((old,new),), "configs": (受影响配置名), "revs": {配置名: rev 或 None}}`（只有 renamed 一种——删除不订阅）。多面板共存各自注册，destroyed 摘除（pane 收不到 closeEvent，观察者摘除挂 destroyed，与 stdout/日志/引擎取消同一兜底模式）。

### 簿记与 reload

- **登记表 `_REGISTERED`（路径 → (壳函数, 注册时 sessionId)）NameError 守卫活过 reload**（项目惯例）。**向 hou 注册的回调是"桥接壳"**：壳体只 `from houtools.automation import path_tracker as _current; _current._impl(...)`——reload 重跑模块体后旧壳依旧按属性转发到最新实现，功能恒新；reconcile 对账时统一摘旧壳挂当前壳（removeEventCallback 需要注册时的同一对象，登记表存引用）。
- **reconcile 是唯一对账点**（bootstrap/AfterLoad/AfterMerge/面板装载/flush 成功/`_save_data` 成功后调用）：期望集=**全部**配置文件（不只面板当前配置）的 BUTTON_CLICK node_path；清理=**按「节点存活」判定而非「路径是否在期望集」**（`hou.node(key)` None → 死条目直接清——配置仍引用死路径时 `key in want` 挡不住死条目，e2e 抓过；活节点不在期望集且非祖先条目 → 摘除）；新增=注册节点+祖先链。
- **sid 校验盲重绑防漏挂**：登记条目带注册时的 sessionId——`_register_path` 发现 sid 与当前节点不一致（**删除+同名重建**，旧回调已随旧节点消亡而登记仍在）或壳换代 → 摘旧（容错）挂新；sid 一致且壳相同 = 同一节点回调必然在岗，零操作。**无删除事件后这是「重建节点恢复跟随」的唯一通道**（触发点=各 reconcile）。
- **控制台零 tracker 提示，反馈走左下角 toast（约定）**：改名命中=info「任务路径已跟随改名：旧 → 新」（未命中任务的改名零反馈）**、启动零提示**；`_toast` 带 `isUIAvailable` 闸门仅 GUI 会话发（无头静默——notify 的无头降级 logger 也进控制台，不能裸调，否则 smoke/e2e 输出重新出现 tracker 行）；通知失败静默吞（显式约定覆盖「异常至少 log.warning」反模式——toast 渲染失败无后果）；失败路径（订阅/注册/落盘失败等）保留 logger.warning（罕见且是真实故障）。
- `_handle_rename`/纯函数**无 hou 依赖**，smoke 用 FakeNode 直喂整链（并断言 `_handle_delete` 不存在防回归）；`reconcile`/注册无头 `import hou` ImportError 直返（smoke 实例化窗口安全）。
- **`compute_old_path` 的 `rpartition` 头段坑**：`"/geo2".rpartition("/")` 头段是**空串**不是 `"/"`——根直挂节点旧路径拼回要按空串分支（smoke 抓过）。以 `/` 开头校验放最前。

### 丢失视觉态（约定：断链不自动修，只做可视化）

- 典型场景：改名跟随让 JSON 实时领先于场景，「不保存」关闭后 hip 回滚旧名、JSON 留在新名 → 重开断裂（盘上节点还是旧名）。约定**「断掉就断掉，不自动修」**——丢失态只做可视化（本节）。
- 视觉态：丢失槽 = **红边框**（styles.py `QWidget#taskSlot[missing="true"]`，ERROR token；规则必须放在 selected/dragging **之后**——同特异性级联后者胜，红边框才压得住选中橙边，背景仍随选中）+ 「启用」勾选框换成红色**「丢失」二字**（`QLabel#slotMissing`）。
- **勾选框隐藏不销毁**：`_collect_data` 照常读取（findChild 不受可见性影响），用户的启用勾选不丢；路径恢复（重新创建/改回有效路径）自动换回勾选框。
- 机制：`_set_slot_missing`（幂等：状态未变零操作；unpolish/polish 与 selected 同款动态属性机制）+ `_refresh_missing_states`（逐槽 `hou.node` O(任务数) 解析，无扫描；无头静默跳过）。
- 评估口径：仅 BUTTON_CLICK（`combo.currentIndex() == 0`——防 Flipbook 槽 stacked 里隐藏的 parmPath 旧文本误评）；**空路径不算丢失**（空槽是待填状态不是断链）；未知类型槽不评估。
- 时机：装载后（**重开工程时「改名未保存」的断裂在这里现形**——JSON 领先于盘上 hip，`hou.node` 解析失败即红）/ flush 与 `_save_data` 成功后（手输无效路径停手 600ms 防抖后现红、改成有效路径自动摘红，输入过程不闪红）/ tracker renamed 通知后 / **面板 showEvent**（切回面板即评估——删除导致的断链无事件，这里是零成本现形时机）。
- smoke：headless 无 hou，评估层走不到——视觉机制用 `_set_slot_missing` 直驱验证（互换显示/幂等/恢复）+ styles 断言带 `missing="true"` 选择器。

### 已知边界（如实声明）

- 引擎持 Start 时内存快照（既定设计）：运行中改名只影响 JSON/面板，不影响本次 run。
- 打开时**已**断的路径（上个会话遗留）没有节点可注册——非本次改名造成，执行时按既有「节点不存在」暴露；丢失态由面板交互间隙评估现形（见上节）。
- **删除零即时反馈**（不订阅删除的既定语义）：删除被引用节点后面板红边框要等交互间隙评估（切回面板/编辑落盘/重开工程）才现形；节点删除+同名重建后，跟随要等下次 reconcile（面板交互点）恢复。
- GUI 会话待验证（hython 无 undo 栈 API 探不了）：交互式改名（网络编辑器回车提交）的事件时序、undo 改名的事件流（预期 NameChanged 对称触发）。

## 跨应用执行（EXTERNAL_RUN）

用另一个**指定版本**的 Houdini 打开指定 .hip 工程、执行该工程自己的
Automation 配置，跑完直接退出；主工程 A 的队列因此可以 A → B → C → D
顺序编排不同版本/不同工程的任务。

两种运行模式（任务参数 `mode`，2026-12-13 用户拍板）：**界面模式**（默认，
打开该版本的 Houdini 窗口）与**无头模式**（同目录 hython 执行、不开 Houdini
界面，进度显示在子进程自己的控制台窗口里，只跳过 Flipbook 一条）——机制、
实测事实与已知边界见下文「无头模式」「无头控制台进度」。

### ★ 四条不可违背的硬约束

1. **任务项内部的保存零改动**：``execution_engine.py`` 的
   ``_execute_button_click`` 里 ``dl_Submit`` 点击前 ``hou.hipFile.save()``
   是 Deadline 提交的必要前置条件（不保存会弹「保存工程」对话框或提交
   失效），``_hip_never_saved`` 能力探测链同样一行不动。子实例复用同一个
   ``ExecutionEngine``，该行为天然照常执行。
2. **收尾阶段绝不新增任何 ``hipFile.save()``**：「不保存」针对的是**全部
   任务执行完成后**的收尾动作，不是禁止任务项内部的保存命令。配置文件里的保存动作应在配置阶段完成，执行期间不再保存。收尾只有
   ``写 result.json → hou.exit(0, suppress_save_prompt=True)``。
3. ``suppress_save_prompt=True`` 只抑制**退出时**的「是否保存」模态框，
   不拦截任务项内已发生的保存。少了它，任一按钮回调改过场景就会弹框、
   B 的进程句柄不消失，A 会永远等（无人值守死等）。
4. **B 侧更新模式启动即 Manual，只在 ``hipFile.load`` 之前切一次**
   （2026-12-09 用户拍板并**真机实测通过**，不需要任何兜底）：启动序 =
   空会话 → 切 Manual → load → 执行配置。在无工程会话里切 Manual 后
   load **不会还原**更新模式（真机验证：载入零重烤），方案即最终形态。
   已 Manual 静默不刷日志；切失败记日志继续、不阻断队列。恢复需用户
   在播放条手动选回（与跳转前切 Manual 同一约定）。

### 参数栏（两行布局：三个路径字段 + 执行模式）

| 字段 | 控件 | 数据源 | 存进 JSON |
|---|---|---|---|
| 工程路径 | QLineEdit + 22×22 文件夹图标按钮（复用 Flipbook `_folder_icon_cached()`） | **只用系统原生 `QFileDialog.getOpenFileName`**：旧实现先开 Houdini chooser、关闭选择器后又弹一次系统对话框（双重弹窗 bug，2026-11 反馈已修）；返回路径 normpath | ``hip_path``（绝对路径） |
| Houdini 版本 | 只读下拉，**完全由配置文件驱动** | ``external_run.discover_apps()`` 读 ``{SETTINGS_DIR}/Automation_Config.json`` 的 ``apps`` 键（与 ``dw_exe_path`` 同文件，经 ``app_settings`` 的 JsonStore）；itemText=显示名、itemData=``app_id`` | ``app_id``（**不存路径**） |
| 配置文件 | 只读下拉，工程路径**值稳定时**刷新（见下节「字段级红框与检测时机」） | ``AutomationDataManager.list_configs_for_hip(hip_path)`` 扫外部工程 ``<dirname(hip)>/HouTools_cfg/Automation_json/*.json``；默认选中该工程按机器的「上次使用配置」标记，回落第一项 | ``config_name``（无后缀 basename） |
| 执行模式 | 只读下拉，固定两项（界面模式 / 无头模式），默认界面模式 | `task_types.MODE_LABELS` | ``mode``（``gui`` / ``headless``；旧任务无此字段 = ``gui``，行为不变） |

三个路径字段（以及「打开DW」任务的软件路径）都有存在性检测与红框提示，
机制与检测时机见下节「字段级红框与检测时机」。执行模式下拉自身不标红：
它决定「Houdini 版本」字段检查的是登记的 exe（界面模式）还是 exe 同目录
的 hython.exe（无头模式），红框画在版本下拉上。原「严格三个选项」是
2026-11 的约定；2026-12-13 用户要求可自行切换运行模式后扩为四项，仍两行。

- **两行布局的高度规则（实测修复）**：行距 4px，三个控件
  高度不钉、由样式表统一（``qss.py`` 输入类 ``min-height: 28px`` + 内边距
  ``4px`` + 边框 ``1px`` = 38px）。旧设计的「行距 0 + 控件
  ``setFixedHeight(22)``」（按「空白太多」实测反馈定的紧凑两行）在
  品牌统一提交给输入类加 ``min-height`` 之后就失效了：样式表的 ``min-height``
  是**控件级最小尺寸**，把最小高度抬回 38，而 ``setFixedHeight(22)`` 只把
  最大高度压到 22——布局按 38px 的尺寸提示排行高、摆放时却把控件压到最大
  值 22 并在行内垂直居中（下沉 8px）、最后控件又被自己的最小高度撑回 38：
  两行整体下移，第二行底部被页边界裁掉 8px；叠加行距 0，上下两行的红框
  贴成一条线（实测反馈「边框重叠、下面没显示完」）。**规则：不要对输入类
  / 按钮控件 ``setFixedHeight`` / ``setFixedSize`` 钉小于样式表最小高度的
  值**；要紧凑就给该控件写专门的 QSS（``min-height: 0`` + 更小内边距），
  别在 Python 侧压高度。**槽高随类型（2026-12 约定「任务项不应统一
  过宽」）**：参数容器是 ``_PageSizedStacked``（``QStackedWidget`` 子类），
  ``sizeHint`` / ``minimumSizeHint`` 只认**当前页**并在切页时主动
  ``updateGeometry``——单行类型（按钮点击 / Webhook / 打开DW）槽高 50，
  Flipbook 90，跨应用执行 92；已显示的面板上切类型即时重排。翻回
  ``QStackedWidget`` 会让所有槽取各页最大高度（单行槽被两行页撑高、上下
  留大块空白），smoke 源码守卫拦着。
- **22×22 图标按钮同理**：``qss.py`` 给 ``QPushButton`` 的 ``min-height:
  28px`` 会越过 ``setFixedSize(22, 22)``（按钮实际 22×28、在行内比相邻
  输入框中线低 3px，Flipbook 与跨应用执行两处文件夹按钮 + 跳转按钮同款）。
  三枚按钮共用 ``_SLOT_ICON_BTN_STYLE``，内联样式显式 ``min-height: 0px;
  min-width: 0px;`` 才让固定尺寸成立。
- smoke ⑪：行距 4 / 第二行两个下拉等高对齐 / 页高正好容纳两行 / 红框态
  与常态同几何 / 图标按钮 22×22 且在行中线 / 三枚图标按钮 min ≤ max；⑫
  槽高随类型（单行 50 = 类型下拉 38 + 边距 12，切类型即时重排）；⑬ 错误
  红框 ≠ 品牌橙、拖选底色 = INFO（只数边框以内像素——聚焦态 2px 焦点环
  本身就是 INFO，不能拿来充数）；源码守卫 ``setFixedHeight(22)`` 不得回归
  + ``_PageSizedStacked`` 不得退回 ``QStackedWidget``。离屏探针注意：在
  **已显示**的面板上动态改布局行距，纵向 ``Fixed`` 策略的槽不会按新尺寸
  提示重排（量到的「裁切」是探针假象）——每个候选值各建一个全新面板再量。
  H21（PySide6 6.5.3）几何与 H22 逐项一致。执行模式下拉（2026-12-13
  加入第二行）同批覆盖：与第二行其它下拉等高同基线、排在配置下拉右侧
  且完整落在页内；配置下拉不被挤压（宽 ≥ 100 且与版本下拉相差 ≤ 40）。
- **第二行宽度规则（2026-12-13 挤进执行模式下拉时实测修复）**：第二行 =
  版本 / 配置两个弹性下拉（各一份拉伸）+ 执行模式固定下拉。两个弹性下拉
  的横向 sizePolicy 设 `Ignored`，宽度只由拉伸因子决定、两者**平分**执行
  模式之外的剩余宽度。不设时 Qt 6 把内容宽度当「本分」——版本下拉的占位
  文字约 300px、配置下拉的提示随最长配置名变长，挤进第三个下拉后让不出
  宽度的只剩最小 36px 的配置下拉：面板最窄（600）时它只剩一个箭头（改前
  同宽度是 版本 296 / 配置 150）。实测 H21 / H22 逐项一致：面板 600 →
  115 / 115 / 111，面板 900 → 265 / 265 / 111；版本下拉另钉
  `setMinimumWidth(96)`。**`setSizeAdjustPolicy(AdjustToMinimumContents
  LengthWithIcon)` 不管用**——Qt 6 的 `QComboBox.sizeHint()` 在任何策略下
  都计入 `placeholderText` 的宽度。

- ``list_configs()`` 走 ``get_data_path()`` → ``hou.getenv("HIP")``，**只能列
  当前会话工程**；列外部工程必须走 ``list_configs_for_hip()``。两者共用
  ``_list_configs_in_dir()``，行为（不创建目录/不校验 JSON/字典序）一致。
- ``Automation_runs/`` 必须在 ``HouTools_cfg/`` **顶层**，不能放进
  ``Automation_json/`` —— 后者 ``*.json`` 会被配置下拉枚举（与
  ``Automation_last.<host>.json`` 放顶层同一套防污染约定）。
- 回执目录跟**发起编排的主工程 A** 走：
  ``{A $HIP}/HouTools_cfg/Automation_runs/<run_id>/``。B 只读 ticket、
  只往 A 指定的绝对路径写一次回执；B 自己的日志仍在 B 的
  ``$HIP/HouTools_cfg/Automation_logs/``。多个主工程（A / Q）天然隔离。
- 类型索引 0..4 硬编码同步点：``task_types`` 枚举/``to_dict``/``from_dict``、
  ``data_manager.deserialize_params``、``execution_engine.run`` 派发、
  ``window`` 的 combo/stacked/``_populate_slot_from_data``/``_collect_data``/
  ``_write_log_header``/``_EXTERNAL_RUN_IDX``（字段级红框只评估这个索引）、
  ``smoke_test`` 的 count 断言。未知类型占位槽
  追加 combo 项 + ``stacked.addWidget`` 后索引自动对齐（现为 5）。

### 字段级红框与检测时机（约定）

路径类字段的**存在性检测 + 红框**覆盖两处界面：Automation 面板（跨应用
执行的三个字段 + 「打开DW」的软件路径，2026-12 同日追加）与
`HouTools Settings → Automation` 页（打开DW 软件路径输入框 + 跨应用执行
版本表格的 exe 单元格，2026-12 约定）。红框画在出问题的那个控件上
（ERROR token），三处共用同一组实现件（见下「共享红框件」）。与槽级
「丢失」互不占用——槽级红框 + 丢失标签仍只表示按钮点击任务的节点断链。

**跨应用执行的三个字段：**

| 字段 | 标红条件 | 悬停说明 |
|---|---|---|
| 工程路径 | 非空且文件不存在 | 工程文件不存在 + 路径 |
| Houdini 版本 | 界面模式：登记的 exe 不存在；无头模式：exe 同目录没有 hython.exe；两种模式下该版本已不在版本表里都标红 | 缺失的 exe / hython 路径 / 版本名 + 修复入口（HouTools Settings → Automation 页 + 配置文件路径；缺 hython 时另提示可改用界面模式） |
| 配置文件 | 工程路径有效，但该工程下没有任何 Automation 配置 | 配置目录路径 |

- **判定与引擎同源**：``external_run.check_app(app_id, apps, headless=)``
  与 ``resolve_exe``（界面模式）/ ``resolve_hython``（无头模式）共用
  ``_find_app`` / ``_legacy_env_exe`` 查表——两个 resolve 返回非 None ⟺ 状态
  ``APP_OK``，执行时会报「未找到可执行文件」
  的任务面板里一定标红；工程路径与引擎同用 ``os.path.isfile``（strip 后
  的文本，不展开 ``$HIP`` 等变量——引擎也不展开）。空值不标红（待填不是
  错误）；只提示、**不拦截 Start**（引擎对该任务报错并继续队列的既有
  行为不变）。
- **检测时机**（明确「不希望频繁检测」：不逐键、不定时、不监听文件、
  不在悬停/绘制时检测）。面板侧唯一入口是
  ``AutomationWindow._settle_external_slot``：

  | 类别 | 触发 | 入口 |
  |---|---|---|
  | 立即 | 用户切到跨应用执行 | ``_on_type_changed``（装载期 ``_dirty_loading`` 不走，由装载后的强制评估覆盖） |
  | 立即 | 工程路径回车 / 失焦 | ``ext_hip_le.editingFinished`` |
  | 立即 | 换选版本 | ``ext_app_combo.activated``（只响应用户换选） |
  | 立即 | 换选执行模式 | ``ext_mode_combo.activated``（决定检查 exe 还是 hython） |
  | 立即 | 浏览选完 | ``_on_ext_browse`` → ``force=True, refresh_configs=True`` |
  | 兜底 | 焦点留在输入框里停手 600ms | 防抖落盘前的 ``_collect_data`` → ``_settle_external_fields`` |
  | 强制 | 装载后 / showEvent / 设置窗口保存 Automation 页 | ``_refresh_missing_states(force=True)`` / ``window.refresh_path_states()`` |

- **配置文件下拉的枚举跟着同一组时机走**：原先挂在 ``textChanged`` 上
  逐键枚举外部工程的配置目录（每敲一个字符一次 ``isdir`` + ``listdir``
  + 读标记文件，路径指向连不上的网络位置时打字会卡），现在只在值稳定
  点枚举。兜底点必须在 ``_collect_data`` **读之前**——``_start_execution``
  会先清脏标记再直接 ``_collect_data``，只挂在 ``_flush_dirty_tasks`` 上
  覆盖不到「输入后立刻点执行」。
- **去重 = 值没变不重测**：槽上的 ``_ht_ext`` 字典缓存三样——已枚举的
  工程路径文本、版本的判定键 ``(app_id, 登记的 exe, 是否无头)`` 与检测结果、
  工程路径的检测结果。非强制点（失焦/换选/类型来回切/落盘后/tracker
  通知）键没变就不 stat、沿用上次结果；``force=True``（装载后 /
  showEvent / 设置保存）才无条件重测。每轮只读一次版本表
  （``ext.discover_apps()``，各槽共用）。**检测不写盘**：自动保存仍是
  停手 600ms，失焦只是把检测提前。
- **枚举不悄悄改选择**：重新枚举可能把选中项换成回落项（选中的配置已
  被删时），所以强制点只在下拉为空时补一次枚举（该工程的配置是后来才
  建好的，切回面板要能自愈）；非空列表不重枚举。手工刷新入口 = 重选
  工程（浏览按钮，选同一个文件也算——``force + refresh_configs``）。
- **``editingFinished`` 的语义**：回车，或失焦且内容确实变过才发——内容
  没变的失焦零检测。只连 ``editingFinished`` 不连 ``returnPressed``（任务
  数量框同款约定：Enter 同时触发两者，双连是潜伏的双执行）。中途失焦
  （打到一半切去资源管理器复制路径）时半截路径也会被检测一次、可能先
  红，继续输入停手后自动恢复——只是视觉提示。
- **QSS 特异度**：字段级选择器用 objectName + 动态属性，特异度高于
  ``qss.py`` 里窗口级的 ``:hover`` / ``:focus`` 规则——聚焦蓝环、悬停描边
  都压不住红框（smoke 离屏渲染取边框像素固化）。边框 2px + padding
  ``3px 7px`` 与聚焦态几何一致，红框出现/消失时框内文字不位移。
- **网络路径（约定暂不处理）**：检测在主线程同步做。本地盘微秒级；
  exe 或工程指向连不上的网络位置（掉线的共享盘）时 Windows 要等系统
  超时，期间界面卡住。现有代码在同批路径上本就同步访问磁盘（装载时
  枚举配置），不是新增的一类风险。要保护就得放后台线程（回调返回时槽
  可能已删、热重载、红框晚一拍），实测认为麻烦，先不做。
- **待实机验证**：Houdini 面板里「点空白让输入框失焦」是否触发
  ``editingFinished``——面板 ``mousePressEvent`` 已是点空白清焦，但这条
  路径没在 GUI 会话实测过。不触发的话退路是在点空白处理里补一句
  ``QApplication.focusWidget().clearFocus()``。
- 设置窗口保存 Automation 页后调 ``window.refresh_path_states()`` 强制
  重测存活面板的路径类字段（跨应用三字段 + 「打开DW」槽；懒 import，全程
  兜底，单个面板抛异常只记一行 debug 不外抛）；**下拉里的版本选项列表
  仍在创建槽时读文件**，「重开面板后生效」的约定只对它成立。
- smoke：判定函数四态 + 与 ``resolve_exe`` 同源（含旧 env 兜底）；窗口级
  十条（首次打开即检测 / 换选摘红并还原 tooltip / 去重 / ``_collect_data``
  兜底 / 红框像素为 ERROR 且聚焦态不被 INFO 盖住 / 外部修复后强制点摘红
  / 无配置标红与自愈 / 幽灵版本 / 非跨应用槽零 stat / 设置推送）；源码
  守卫 ``textChanged`` 上不得再挂 ``_refresh_ext_configs``。**测试里新建
  的 Automation 面板必须打桩 ``_hip_base`` 隔离数据目录**：它的防抖落盘
  若写进 %TEMP% 的共享配置，会让别的面板挂起的 flush 撞 rev 冲突 → 无
  dialogs 打桩的真模态挂死。**切任务类型会 ``_mark_dirty`` 重新武装 600ms
  防抖计时器**——创建后停一次不够，切换后要再停，否则计时器在打桩退出
  后才触发、落盘写进共享配置目录。H21（Python 3.11 / PySide6 6.5.3）另
  做过离屏探针（经真实 `python3.11libs` 入口壳加载）：跨应用三字段 +
  打开DW 标签 + 设置页（表格委托 / 保存语义）共 30 项通过，两版行为一致
  （`Qt.UserRole` 上的 tuple 备忘在 6.5.3 同样原样往返，去重成立）。

#### 共享红框件（`ui/qss.py` / `ui/components.py`）

三处界面同一种「字段级红框」，实现下沉成共享件，面板与设置窗口不再各
写一份、也不再在各自的样式模板里手敲 ``[htInvalid="true"]`` 选择器：

- ``qss.field_invalid_qss(*object_names, tokens=None)``：按 objectName 拼
  ``#id[htInvalid="true"] { border: 2px solid ERROR; padding: 3px 7px }``
  片段，接在各自的样式表后面（面板 ``styles.build_style_sheet`` 传三个
  跨应用控件，设置窗口 ``build_style_sheet`` 传 ``dwExePath``）。ID +
  属性选择器的特异度高于 ``qss.py`` 窗口级的 ``:hover`` / ``:focus``，
  所以聚焦蓝环、悬停描边都压不住红框；边框 2px + padding 与聚焦态同
  几何，红框出现/消失时框内文字不位移。
- ``components.set_field_invalid(widget, invalid, tooltip="")``：切换
  ``htInvalid`` 动态属性 + unpolish/polish 重算样式（状态没变不动）；
  tooltip 首次调用时记下控件原本的说明（``_ht_base_tip``），标红期间换成
  原因、摘红还原——各处控件自己的悬停说明不用调用方再管。
- ``components.InvalidCellDelegate``：表格单元格没有边框属性可设，由
  ``QStyledItemDelegate.paint`` 在原绘制之后叠一圈 2px ERROR 描边（矩形
  ``rect.adjusted(1, 1, -2, -2)``，线落在本格**最内侧的两列像素**上）；
  标记走条目数据 ``INVALID_ROLE``（``UserRole + 1``），原因走
  ``ToolTipRole``（视图自动显示）。
- 用法约束：**objectName 必须唯一且稳定**（选择器按 id 命中；面板里
  ``externalHipPath`` / ``externalApp`` / ``externalConfig`` / ``openDWHint``
  各槽一份，面板样式表挂在共同的祖先上、按 id 后代命中）；红框片段一律
  在窗口 ``build_style_sheet()`` 里按 token 生成，主题切换自然跟随、
  token lint 不破；需要「正常态也占边框」的控件（``openDWHint`` 标签）
  把 ``border: 2px solid transparent`` 写进自己的 ID 规则，保证红框出现/
  消失不跳版。

#### 「打开DW」的软件路径检测

「打开DW」槽里没有可编辑的路径——软件路径是应用级配置
（``AutomationDataManager.load_dw_exe_path()``，空值回退出厂默认
``aps.DW_EXE_PATH_DEFAULT``），面板里改不了。所以红框不画输入框，画在
该页的提示标签 ``QLabel#openDWHint`` 上（红框 + ``ERROR_TEXT`` 红字，
文字仍是「启动 Deadline Worker」），悬停给出缺失路径与修复入口（
「HouTools Settings → Automation」页 + 配置文件路径）：

- **时机**（没有「值被改动」这个触发，比跨应用字段少两类）：用户切到
  本类型（``_on_type_changed`` → ``_on_dw_settled``，立即；装载期
  ``_dirty_loading`` 不走，由装载后的强制评估覆盖）/ 装载后 / showEvent /
  设置窗口保存 Automation 页后（``refresh_path_states``，强制）。类型
  来回切不重测（值没变不重测，``slot._ht_dw = (路径, 是否存在)``）。
  没有失焦检测与 600ms 兜底——该页没有可编辑控件。
- **与引擎同源**：``_execute_open_dw`` 用同一个取值函数 + 同一个
  ``os.path.isfile``，引擎报「DW 软件路径不存在」的任务面板里一定标红
  （smoke 守卫引擎源码里的这两处，改引擎判定要同步 ``_settle_dw_slot``）。
  是未配置时的内置默认路径时，悬停说明里带一句「（这是未配置时的内置
  默认路径）」（引擎报错同款口径）。
- **标签不能写内联样式**：``openDWHint`` 的颜色/边框由 ``styles.py`` 的
  ID 选择器给（内联样式会盖住红框规则），正常态 ``2px solid transparent``
  与红框同几何、文字左缘与其它页输入框对齐。
- 入口 ``AutomationWindow._settle_dw_slot(slot, dw_path, force=False)``，
  由 ``_refresh_missing_states`` 逐槽分发（``_slot_type_index`` == 3）；路径
  每轮只读一次，各打开DW 槽共用。无头（smoke）可评估、不依赖 hou。

#### 设置窗口 Automation 页的路径检测（约定）

设置页与面板同一套时机规则——不逐键、不定时、不监听文件、不悬停检测：

| 类别 | 触发 | 入口 |
|---|---|---|
| 立即 | DW 输入框回车 / 失焦（内容没变不发） | ``_dw_path_le.editingFinished`` → ``_validate_dw_path`` |
| 立即 | 表格单元格编辑提交（``itemChanged``）、增删行、浏览回填 | ``_validate_apps_table``（非强制：值没变不重测） |
| 立即 | DW「浏览」选完 | ``_on_browse_dw`` → ``_validate_dw_path(force=True)`` |
| 强制 | 切到 Automation 页 | ``_on_cat_changed`` → ``_validate_automation(force=True)`` |
| 强制 | 窗口重新可见且停在本页（关闭=隐藏的单例） | ``showEvent`` → ``_validate_automation(force=True)`` |
| 强制 | 保存成功后（回填后的 DW 实际生效值、外部装好/删掉的软件在此现形） | ``_automation_apply`` → ``_validate_automation(force=True)`` |
| — | 「重置」/ 关闭丢弃暂存（``setText`` 不发 ``editingFinished``） | 显式 ``_validate_dw_path()``（非强制）；表格由 ``_load_apps_table`` 的 ``itemChanged`` 评估 |

- **规则**：DW 路径 / exe **非空且文件不存在 → 红框**。空值不标红——DW
  空值保存时回落出厂默认并回填显示，按回填后的实际值评估；表格空行保存
  时跳过。结构性错误——id / exe 只填一半、id 重复——**红框标在出错的
  格子上**（重复只标后出现的行，与 ``_apps_from_table`` 的报错口径一致），
  且**照旧阻止保存**。
- **存在性错误只提示、不阻止保存**（可能在软件还没装好的机器上先把
  版本表填好）：保存成功后提示「Automation 页已保存（面板上的红框已
  刷新；版本下拉的选项列表重开面板后生效）；N 处路径不存在，已标红
  （不影响保存）」，N 取 ``automation_error_count()``（结构性错误在更早
  的 ``_apps_from_table`` 处已拦下，到不了这一步，所以 N 只数得到存在性
  错误）。
- **去重**：DW 记 ``(文本, 是否存在)``（``_dw_check``）；表格的记录写在
  exe 条目数据 ``_EXE_MEMO_ROLE``（``Qt.UserRole``）上——随条目走，行增删
  不错位。改 id 不重测 exe、值没变不重测，``force`` 才无条件重测。
- ``itemChanged`` **在编辑提交时发**（``setText`` / ``setItem`` 也发，按键
  输入过程中不发）——所以不逐键。``_validate_apps_table`` 写标记本身会
  再触发 ``itemChanged``：``blockSignals`` + 重入护栏（``_apps_validation_guard``）
  双保险。
- **暂存协议不变**：检测只动红框与 tooltip，不写盘；「保存才生效」闸门
  照旧（``_automation_has_changes`` / ``_automation_apply`` / 重置）。
- **测试**：校验测试另起独立实例并给 ``Automation_Config.json`` 做字节
  快照（前一段设置窗口测试共用同一份临时配置）；离屏取像素时委托红框
  落在单元格**最内侧两列**（``visualItemRect`` 的 ``left`` 与 ``left+1``），
  采 ``left+2`` 取到的是格内底色。同类坑（输入类控件）：红框 2px 占
  ``x=0、1``，**常态边框只有 1px、在 ``x=0``**——常态取 ``x=1`` 是框内
  底色，H21 探针因此误报过一次。标签类（透明背景）别用单点采样判断
  文字颜色（容易落在透明处），扫全图找目标色像素。
- **patcher 用法坑（2026-12 smoke 实测，Python 3.13）**：
  ``p = patch.object(Cls, "m", return_value=a)`` 之后 ``p.return_value = b``
  改不到替身——``_patch`` 对象上设属性只落在它自己身上，替身永远返回 a。
  要中途改返回值必须 ``with patch.object(...) as mock:`` 用 ``as`` 拿到的
  mock 改；顺带断言 ``Cls.m is mock`` 确认调用路径确实落在替身上。

### 应用级配置（Automation_Config.json）

**单一文件 + 单一写入通道 + 单一可视化入口**。原来 DW 软件路径放
``Automation_Config.json``、版本列表放 ``Automation_apps.json``，两者
都是逐机、跨 H21/H22 共享、不随 ``$HIP`` 走的应用级设置，但**写入方
和时机不同**：``dw_exe_path`` 由设置窗口保存、面板每次打开还会
``ensure_dw_config()`` 兜底补建；``apps`` 由设置窗口表格保存。分两个
文件时物理隔离天然无冲突，**合并后若两边仍各自「读整份 → 改自己
那个键 → 整份写回」，就会互相覆盖**（双开 Houdini / 面板与设置窗口
同时开着都能触发）。因此合并的前提是统一走 ``core.settings.JsonStore``：
脏键合并 + 跨进程 named mutex + 坏文件 ``.bak`` 留底 +
tmp/``os.replace`` 原子写，与 hotkeys / hdrlight / recipelib 对齐。

**不放 ``HouTools.json``**：Houdini 只把包清单的 ``env`` 注入进程环境，
自定义顶层键它根本不读（hconfig 隔离实测 H21/H22 会忽略未知键、包仍
正常加载），放那里等于借壳，且改完必须重启。改放个人设置目录
``{SETTINGS_DIR}/Automation_Config.json``（``constants.SETTINGS_DIR``
折叠版本目录，H21/H22 共享一份），插件运行时读，改完重开或刷新面板
即生效。

```json
{
  "dw_exe_path": "C:/.../deadlineworker.exe",
  "apps": [
    {"id": "H21.0.512", "exe": "C:/.../Houdini 21.0.512/bin/houdinifx.exe"},
    {"id": "H21.0.596", "exe": "C:/.../Houdini 21.0.596/bin/houdinifx.exe"},
    {"id": "H22.0.429", "exe": "C:/.../Houdini 22.0.429/bin/houdinifx.exe"}
  ]
}
```

- 唯一 IO 入口是 ``automation/app_settings.py``：模块级单例
  ``JsonStore(CONFIG_FILE, defaults={dw_exe_path, apps})``。
  ``data_manager.get_app_config_path/ensure_dw_config/load_dw_exe_path``
  与 ``external_run.load_apps/save_apps/reset_apps/apps_config_path``
  都只剩薄封装，**两个模块里原来的手写原子写全部删除**；
  ``external_run._atomic_write_json`` 仍保留给 ticket / result 用
  （运行回执不是应用级配置，不要误删）。
- 读取（``get_apps`` / ``get_dw_exe_path``）每次 ``store().load()``
  重读磁盘：手改 JSON、另一个进程写入后重开/刷新面板即生效；所有
  写入都是 ``set(save=True)`` 立即落盘，正常路径无未保存脏键。
- 旧 ``Automation_apps.json`` 是开发期新增、**未随发行版发布**的过渡
  文件：``_migrate_legacy_apps()`` 在 Store 首次构造时读一次，把
  ``apps`` 并入主配置（JsonStore 会保留已有的 ``dw_exe_path``），
  成功后改名 ``.migrated`` 留底、不删除；写入失败则保留原文件下次
  重试。主配置里已有 ``apps`` 键时只做留底改名、不重复读取。
- **代码里没有任何版本枚举**：下拉 = ``discover_apps()`` 读 ``apps``
  数组，按 id 排序；用户任意增删改动 ``{"id","exe"}`` 即可新增小版本
  （id 可直接带点号）。首次访问按 ``DEFAULT_APPS`` 补建 H21 / H22。
- ``discover_apps()`` **不做 isfile 过滤**：写进配置的条目就该在下拉里
  看得见；路径写错由 ``resolve_exe()`` 明确报错。
  ``set_apps()`` 跳过非对象 / 缺 id 或 exe / 重复 id 的条目，同样
  **不校验 exe 存在**（可能先写好还没装的版本）。
- 旧包清单 env ``HOUTOOLS_H21_EXE`` / ``HOUTOOLS_H22_EXE`` 只作兼容
  fallback，三份 HouTools.json 模板已移除这两个变量。
- 任务 JSON 只存 ``app_id``，换小版本不动任何已存配置；下拉里已删掉的
  id 回填时仍显示出来（不悄悄丢数据），执行时给明确报错。

### 设置窗口可视化编辑

设置窗口布局照 ``recipelib/browser.py::_SettingsDialog`` 改成
**左分类列表 + 右内容页**（约定）：``_PAGES`` 三类
「配置目录 / 快捷键 / Automation」，右侧 ``QStackedWidget`` 按同序
放三页，底部 ``QDialogButtonBox.Close`` + 跨页共用的全局 ``_hint``。
Automation 页同时编辑两个键：``dw_exe_path`` 一行（输入框 + 系统
``QFileDialog`` 浏览 + 保存）、``apps`` 两列表格（版本标识 / 可执行
文件，添加 / 删除 / 浏览 / 保存 / 恢复默认）。两段共用同一个 Store，
**各自只写自己的脏键**——这正是 JsonStore 脏合并要解决的问题，
smoke 有专门的「另一实例写 dw、本实例写 apps、dw 不被冲掉」断言。

- ``dw_exe_path`` 浏览只走系统 ``QFileDialog``，不用 ``hou.ui.selectFile``
  （避免点关闭后又弹第二次）；空值保存时回落出厂默认并回填显示。
- 表格样式只在 ``ui/qss.py::table_qss()`` 用 token 拼，设置窗口
  ``qss.dialog_qss(qss.table_qss())`` 追加，窗口模块不写裸 hex；
  新增控件仍由 ``tool_fonts.apply(self)`` 逐控件刷字体。
- 保存/删除只改表格与文件，**不自动刷新已打开的 Automation 面板下拉里
  的版本选项列表**（下拉在创建槽时读文件）。保存成功后会调
  ``window.refresh_path_states()`` 让存活面板**强制重测路径类字段的红框**
  （跨应用执行三字段 + 「打开DW」槽；exe 缺失的现红 / 修好后摘红，不用
  重开面板），提示文案相应改为「面板上的红框已刷新；版本下拉的选项列表
  重开面板后生效」。保存后本页自身也强制重测一次，存在性红框折成「N 处
  路径不存在，已标红（不影响保存）」附在提示里——机制见上「设置窗口
  Automation 页的路径检测」。
- 反馈沿用窗口共享的 ``_hint``（错误走 ERROR_TEXT）与 ``status`` toast；
  「恢复默认」走 ``dialogs.question`` 二次确认。
- smoke：设置窗口实例化断言左分类三项 / stacked 三页联动 / Close
  中文化 / 全局 hint + 两列默认两行 + DW 行往返 + 增改删保存往返 +
  ``save_apps`` 去重过滤；smoke 在首个 houtools import 前把
  ``HOUTOOLS_SETTINGS_DIR`` 指到临时目录，JsonStore 天然落进去，
  零接触真实配置。

### 等待与判定（40 小时场景）

- 父进程 ``_execute_external_run`` 在后台线程跑，不派发主线程（与
  Webhook / 打开DW 同类），**不改** ``_run_deferred`` 的无超时约定。
  ``external_run.wait_for_exit()`` 启动阶段 ``proc.wait(timeout=90)``
  有界（抓许可失败/闪退/启动弹窗），之后 ``stop_event.wait(1)`` 可中断
  无界等待 —— 内核在进程退出时唤醒，期间零 CPU、**不读状态文件、不写
  心跳**。取消由 ``ExecutionEngine.cancel()`` 置位 ``_stop_event``。
- 启动阶段结束时只读**一次** ticket 的 ``started_at`` 标记（bootstrap
  第一行回写）：没有标记 = ``no_bootstrap``，终止子进程并记失败，兜住
  「进程还在但卡在弹窗」这一 PID 方案覆盖不到的情形。
- 完成只认 ``result.json``：有 = 正常完成（取成功/失败/取消计数、耗时、
  版本、子日志路径）；无 = 崩溃/被杀/许可失败/手动关窗，记失败并继续
  C（约定「崩溃不卡住」，不自动重试）。进程退出码只用于报错文案。
- 子实例启动命令按模式二选一（``external_run.build_command(exe,
  bootstrap, headless=)``）：界面模式 ``houdini -foreground waitforui
  <bootstrap 绝对路径>``，无头模式 ``hython <bootstrap 绝对路径>``；
  hip 由 bootstrap 自己 ``hou.hipFile.load()`` 打开，不依赖命令行文件
  参数顺序（社区实测 Windows 上 .py 必须绝对路径、hip 顺序部分版本不稳）。
  GUI 可执行文件不向管道写 stdout（本机实测 ``houdinifx.exe -h`` 零输出、
  20 秒未返回），所以 stdio 全 DEVNULL、结果只走文件。（无头模式的 stdio
  不重定向、子进程带控制台窗口，但 A 同样**不读它的输出**，见「无头
  模式」。）
- ``hou.exit()`` 抛 ``SystemExit`` 会被引擎 ``except BaseException`` 吞掉
  —— 退出必须挂 ``all_completed`` 之后、经 ``hdefereval.executeDeferred``
  排到主线程，不能在引擎信号回调里同步调用。
- **控制台精简 / 日志完整（约定）**：
  - print 一律不带 ``[跨应用执行]`` 标签；每个外部任务控制台只有两行
    ——启动短摘要（版本 + hip 文件名 + 配置名）、完成短摘要（统计 +
    耗时 + 日志文件名）。等待进度**不进控制台**。
  - 完整信息（绝对路径、run_id、exe、ticket/result 路径、hou_version、
    子日志完整路径、每 30 分钟等待进度、各种失败原因）全部经
    ``ExecutionEngine._log_detail`` **只写 A 的日志文件**（window 构造
    引擎时传 ``log_sink=self._write_log``，持锁跨线程安全，不 print）；
    子实例日志文件开头另写一行完整运行信息。**缩减的是控制台噪音，
    不是日志内容** —— 明确「日志中不能缩减」。
  - ``result.json`` 仍保留 ``log_path`` 完整绝对路径，控制台只显示
    ``os.path.basename``。
  - 子日志名 = ``主程序配置名_日期_哈希.log``（约定，例如
    ``WS-TEST_20261125_31a3f5.log``），由 A 侧
    ``external_run.log_basename(host_config, run_id)`` 算好写进 ticket，
    子实例照用；配置名经 ``_safe_log_name`` 净化。完整 run_id 仍在
    目录名、ticket、result 与日志正文里，排障可追溯。
- 已知边界：A 崩溃/重开不自动接管队列（本期 L1，句柄在内存里会丢）；
  PID 还在但死锁只给手动终止；崩溃时许可未必立即释放，C 启动拿到
  退出码 3 要识别；跨版本打开低/高版本 hip 本身可能不兼容。

### 无头模式（headless，2026-12-13 用户拍板）

跨应用执行的第二种运行模式：**不打开 Houdini 界面**，用版本表登记的 exe
**同目录的 hython** 跑同一份 bootstrap。用户拍板的范围——只跳过 Flipbook
**这一条**任务（不是拒绝整张任务表），按钮点击 / 保存与提交农场 / Webhook /
打开DW 等照常执行；一轮对齐、不分阶段；按钮回调的弹窗不在考虑范围内
（现有配置里只有提交农场会弹，已由「先保存再提交」解决）。

**链路**（任务参数 `mode`，旧任务无此字段 = `gui`，行为不变）：
`resolve_hython(app_id)` 取同目录 hython（**不扫盘、不猜路径**，没有就明确
报错）→ `build_command(exe, bootstrap, headless=True)` = `hython <bootstrap>`
→ ticket 写 `mode` → bootstrap 按 ticket 走无头分支：
`ExecutionEngine(task_items, headless=True).run_sync()` → 回执多一个
`skipped` 计数 → `hou.exit`。等待、回执判定、取消、崩溃处理与界面模式
**同一条路**；四条硬约束原样适用（任务内保存零改动、收尾不保存、抑制保存
提示、载入前切 Manual）。

**hython 会话实测事实**（隔离偏好目录，H22.0.429 / Python 3.13 与
H21.0.440 / Python 3.11 结果一致）：

| 能力 | 结果 | 对设计的影响 |
|---|---|---|
| `import hdefereval` | ImportError（只在图形界面 Houdini 可用） | `_run_deferred` / `_exit_app` 自动退化为直接执行，不会卡死 |
| `hou.ui` | 不存在（AttributeError） | Flipbook 无从执行 → 引擎单条跳过 |
| `parm.pressButton()` | 可用，回调正常执行 | 按钮点击照常 |
| `hou.hipFile.save()` | 可用、无弹窗 | `dl_Submit` 前置保存照常（探针里工程被重存） |
| `setUpdateMode(Manual)` | 可用；hython 默认 AutoUpdate | 引导脚本载入前切 Manual 那步照旧必要 |
| QThread | 能 start，但主线程脚本返回后进程即结束、不等后台线程 | 引擎必须**同步直跑**，不能照搬 GUI 的 `start()` + 信号回调 |
| `hou.exit(0, suppress_save_prompt=True)` | 正常退出 | 收尾不变 |

- **同步直跑的原因**：GUI 那套「`start()` + `all_completed` 回调里写回执、
  排主线程退出」依赖事件循环一直转；hython 主线程从 `main()` 返回后进程
  就收尾，在跑的引擎线程会连人带任务一起被带走。无头分支跑完
  `run_sync()` 在同一层写回执、退出。
- **子实例带控制台窗口**（2026-12-13 用户拍板「看得见进度」，取代首版
  的不弹黑框）：hython 没有界面，Houdini 自己的渲染进度弹窗没人画——
  窗口里由 `external_progress` 画进度条，见下一小节。启动参数统一在
  `external_run.headless_launch_kwargs`：stdio 不重定向（新控制台就是它
  的标准输出 / 输入），不加 `CREATE_NO_WINDOW`。**嵌套的无头（无头子
  实例里再排无头）保持隐藏 + DEVNULL**：它的输出会灌进外层子实例的控制
  台视图，没有自己的读者。测试 / 探针经环境变量
  `HOUTOOLS_EXT_HEADLESS_HIDDEN` 关窗口。
- **回执与日志**：`result.json` 多 `skipped`；A 的控制台完成行在有跳过时
  追加「/ 跳过 N」，详细日志恒带 `skipped=`。B 的日志里每个被跳过的
  Flipbook 有一行「任务 N 已跳过 Flipbook：无头模式没有视口」。
- **面板**：第二行的执行模式下拉（见「参数栏」）；选无头后版本下拉改查
  hython.exe，缺则在**版本下拉**上标红。

### 离屏/无头测试的配置隔离（2026-12-14 教训）

`AutomationDataManager` 的配置根 = `$HIP`，**无 hou 时 fallback 到真实
`%TEMP%`**（`HOUTOOLS_SETTINGS_DIR` 管不到它——那是 settings 层的目录，
Automation 配置随工程走是另一套）。后果链：`gen_about_shots.py` 首版没
接管配置根 → 截图期自动保存（600ms 防抖）把含 `mode: headless` 的演示
任务写进 `%TEMP%\HouTools_cfg\Automation_json\<主机名>.json` → 下一次
smoke 的 AutomationWindow 启动自动加载「上次使用配置」→ 槽位被还原成
无头模式，「默认必须是界面模式」断言假失败。**已清理泄露文件**。

规则：
1. 任何离屏实例化 `AutomationWindow` 并触发编辑的脚本（截图 / 一次性
   演示）必须 `patch.object(AutomationDataManager, "_hip_base")` 到临时
   目录，并把 `config_hostname` 换成中性名（主机名/用户目录进公开文档
   是隐私红线）——gen_about_shots.shot_automation 已内置；
2. smoke 若再现「默认模式/配置下拉」类假失败，先查
   `%TEMP%\HouTools_cfg\` 有无工具残留（内容含 `about_shots` / 演示
   路径即工具产物，可删）；
3. 演示 hip 文件放 `%PUBLIC%`（真实存在 → 路径存在性检测不挂红框，
   路径文本不含用户名），用完即删。

### 无头控制台进度（external_progress.py，2026-12-13 用户拍板）

用户反馈：无头模式「连黑框都不弹，跑解算缓存时看不到任何进度」。三个
方案里取中——**控制台里的字符进度条**：子进程自己恢复控制台窗口、在里
面画单行刷新的进度条，进度行同时进日志。没选品牌 Qt 窗口：hython 主
线程在渲染期间被阻塞，窗口无法刷新；主程序读管道又把子进程与主程序
的生命周期绑死。截获层是通用的，日后要做品牌窗口可直接复用。

**hython 会话实测事实**（隔离偏好目录；**除标「H21 同」的两行外，只在
H22.0.429 测过**——H21.0.440 由端到端探针确认整条链路行为一致，但下表
其余各行没有逐条在 H21 复测）：

| 事实 | 证据 | 对设计的影响 |
|---|---|---|
| File Cache「Save to Disk」在 hython 可用（H21 同） | 逐帧写出缓存文件；Solver（DOP）驱动的链路同样逐帧步进 | 「跑解算缓存」在无头下照常 |
| ROP 类节点有开关「Alfred Style Progress」（`alfprogress`，默认关）；打开后渲染循环**每帧**向 fd 1 打印 `ALF_PROGRESS 42%`（H21 同） | 开关开 → 10 行，关 → 0 行 | 进度的唯一来源；粒度是帧，帧内没有进度 |
| 带该开关的 Driver 类型共 8/90：`geometry` `dop` `karma` `image` `usd` `usdrender` `geometryraw` `ml_exampleraw`；File Cache 顶层节点有同名参数，内部 `render` 节点用 `ch("../alfprogress")` 跟随 | `parmTemplateGroup().find("alfprogress")` | 只需翻顶层节点的普通开关 |
| 环境变量 `ALF_PROGRESS` 对 File Cache / ROP Geometry **不起作用** | 环境变量开 / 关 × 节点开关开 / 关四组对照，只有节点开关决定 | 不设环境变量，改翻节点开关 |
| 进度行由 C++ 直接写 fd 1，不经过 Python 的 `sys.stdout` | Python 层计数恒为 0 | 界面模式的 `_Tee` 抓不到；要进日志必须在 fd 层接 |
| fd 1/2 改指日志文件后，C++ 行与 Python 行都及时落盘（C++ 每行即刷） | 日志 12 行含 10 行进度，尾随线程 ≤0.25 秒读到 | 用「日志即标准输出」，不用管道 |
| `hou.updateProgressAndCheckForInterrupt` 换成自定义函数后，6 帧渲染期间调用 0 次 | 计数 0 | 渲染期间没有 Python 回调可用 |
| PySide6 6.8.3 在 hython 可导入、可建 QApplication 与窗口（H22 离屏） | `widget.visible=True` | 能建窗口，但主线程阻塞时刷不了 |
| `CREATE_NO_WINDOW` 启动的进程 `GetConsoleWindow()` 返回空；管道会话的窗口不可见 | 探针自报 `hwnd=False visible=False` | 「失败停留」只对看得见的窗口生效 |

**机制**（`external_progress.py`，纯标准库，`import hou` 只在函数内）：

- **日志即标准输出**：`ConsoleProgress.install(log_path)` 先 `os.dup(1)`
  留住原标准输出（控制台），再把 fd 1/2 `dup2` 到 B 的日志文件，
  `sys.stdout/stderr` 换成行缓冲的 UTF-8 流（推断：启动时标准输出若不是
  控制台，Python 的 stdout 是整块缓冲，print 会攒在缓冲里、日志与控制台
  都滞后；未单独实测）。C++ 进度行与 Python 输出落进同一个文件、
  顺序天然一致；**渲染过程从不写控制台**——不需要管道（不存在「管道
  没人读就写满卡死」），用户在窗口里选中文字也卡不住任务。日志统一
  LF（界面模式的 `_Tee` 仍是 CRLF）。
- **控制台是日志的尾随视图**：守护线程每 0.25 秒读日志新增内容 →
  `ProgressRenderer`（纯逻辑，无 hou / 无文件 / 无线程）→ 写回留住的
  句柄。控制台句柄用 `WriteConsoleW`（Unicode 直写，不受代码页影响），
  否则（管道 / 文件）`os.write` UTF-8。写不出去（管道断开）即停，日志
  不受影响。
- **状态行**：控制台最后一行永远是状态行；来一条日志先擦（回车 + 等宽
  空格 + 回车）、打印、再画回去。`ALF_PROGRESS` 行不照打，换算成
  `3/7 [########------------] 42%   已用时 00:12:03   预计剩余 00:16:40`。
  宽度靠 `unicodedata.east_asian_width` 算，所以**状态行只用 ASCII 与
  无歧义的全角字符**（`█` `·` `…` 属 Ambiguous，中文控制台按 2 列渲染，
  宽度算不准就擦不干净），总宽必须 < 80 列（换行后回车回不到行首）。
  「预计剩余」= 阶段已耗时 × 剩余比例，进度过一成才显示。
- **状态变更与日志行严格同序**：任务起止不能由主线程直接改渲染状态。
  尾随线程 0.25 秒才读一次，上一个任务留下的最后一行 `100%` 可能被读
  到下一个任务开始之后，刚归零的进度条又会被旧数据点亮（实测复现：
  缓存后紧跟提交农场，提交期间挂着假 100%）。`ConsoleProgress._defer`
  记下「打印这行时日志写到哪了」（`stream.tell()`——fd 是同一句柄的
  dup，文件指针共享），尾随线程读到该位置才生效。
- **进度开关**：引擎 `_execute_button_click` 在无头下、`pressButton()`
  之前调 `extp.enable_alf_progress(hou)`，`finally` 里恢复。只翻「普通
  关」且不带关键帧的参数：对关键帧参数 `set` 会**新增关键帧**（H21 / H22
  实测：2 个变 3 个），改坏动画；表达式参数 `set` 不生效（H22 实测，内部
  render 节点原样不动）。H21 / H22 都没有 `Parm.isAnimated`，关键帧判定
  实际走 `keyframes()`。场景
  里本来就开着的不碰。开关只在按下按钮的这一小段内是开的，
  `dl_Submit` 点击前的强制保存发生在这段之外——**存盘时开关已是原值**。
  唯一漏网：按钮回调自己在执行中途保存工程，会把这个勾选存进场景
  （无害，只影响是否打印进度行）。
- **任务起止行**：bootstrap 把引擎的 `task_started` / `task_completed`
  接到 `ConsoleProgress.bind`，每条任务在日志里有始有终、失败原因落
  日志（此前无头只能从 A 的计数看出「失败 N」）。Webhook 只记类型名，
  URL 不进日志。
- **失败停留**：成功即关；`status != completed` 或有失败时
  `hold_before_exit` 让窗口停留 60 秒（`FAILURE_HOLD_S`），按任意键提前
  结束；只对**看得见的**控制台窗口生效（隐藏启动直接跳过，无人值守的
  队列不平白加延迟）。回执在停留之前写好。启动阶段就失败的两条早退
  路径（缺 / 损坏 ticket）走 `_hold_on_failure()`——那时还没重定向，
  `sys.stdout` 就是控制台。

**已知边界（如实声明）**：

- **界面模式的子实例日志不记录单条任务的失败原因**——GUI 历来如此
  （`task_completed` 在子实例没有接收者）。无头已由 `ConsoleProgress.bind`
  落日志；界面模式要补的话是同一处多接一个信号。
- **关闭控制台窗口 = 任务被中断**：Windows 在窗口关闭时结束进程，A 记
  「无回执」失败并继续队列（与界面模式手动关窗同一条规则）。窗口表头下
  有一行提示；取消仍应回主程序操作。
- **进度粒度是帧**：单帧跑几分钟时这一帧内没有更新（已用时仍在走）。
  只覆盖带 `alfprogress` 的 ROP 类节点；Mantra（`ifd`）等没有该开关的
  类型未测。
- **真机验证范围**（2026-12-13 用户在 Houdini 里做了一次简单验证）：
  GUI 会话的 A → hython 子进程跑通，控制台窗口弹出、进度条推进。主程序
  是 GUI 进程、没有控制台可继承，子进程按 Windows 规则得到新窗口（标题
  由 `SetConsoleTitleW` 设为「HouTools · 跨应用执行（无头）」）。**仍未
  真机验证**：失败停留（倒计时 / 按任意键提前关闭）、关窗即中断后 A 的
  记账、本次改动后界面模式的回归。
- **控制台里的 Ctrl+C（待验证）**：窗口可见后键盘事件会送进 hython。
  按代码路径推断，中断会被引擎的 `except BaseException` 接住、记一条
  失败后收尾；没有实测，也没有选中文字时按 Ctrl+C 是否只复制不中断的
  结论。
- 探针里的「提交农场」是**只打印的替身按钮**：真实 Deadline `dl_Submit`
  回调在 hython 下是否可用**未实测**（不能在探针里向农场提交）。
- 嵌套 EXTERNAL_RUN（无头子实例里再排跨应用任务）**未实测**：代码路径只是
  subprocess，不依赖界面。
- 探针的主工程 A 也是 hython；**GUI 会话里的 A → hython 子进程**已由用户
  真机确认基本路径可用（见上「真机验证范围」），其余项仍待验证。

**回归**：`tests/probe_external_run.py`（用法见其模块文档）在隔离 hython
里调用真实的 `ExecutionEngine._execute_external_run`，由真实代码启动真实
bootstrap，核对回执、B 的日志、控制台视图与按钮顺序；H22 / H21 实测均通过
（成功 4 / 失败 1 / 跳过 1；日志顺序 = 按钮 → 跳过 Flipbook → 缓存 →
提交按钮 → 按钮，Webhook 失败后队列继续）。探针把 `HOUTOOLS_EXT_HEADLESS_HIDDEN`
置位让子进程不弹窗，并把探针自己的标准输出临时指向文件——子进程继承它，
于是控制台视图可断言：进度条到 100%、原始 `ALF_PROGRESS` 行不进视图、
缓存之后的任务不继承 100%、失败原因在日志、隐藏启动不停留；另在探针进程
里直接跑无头引擎，核对开关「翻过的恢复、原本开着的仍在」。
改启动 / 等待 / 退出链路、进度模块或派发规则后先跑它，再开 GUI 会话。
smoke 另有无 hou 的覆盖：模式往返与非法值归一、`build_command` 两种命令、
`check_app` / `resolve_hython` 五态、引擎只跳过 Flipbook（界面模式不跳）、
缺 hython 明确报错、面板红框与第二行几何；进度模块的启动参数两态、解析 /
时长 / 列宽 / 进度条 / 预估、任务描述不泄露 Webhook URL、状态行渲染与
擦除、最宽状态行 < 80 列且无歧义宽度字符、进度开关的假 hou（表达式 /
已开 / 关键帧 / 锁定 / 被删）、失败停留的两种出口、真实的日志尾随与
同序（测试进程的标准输出临时指向文件）、源码守卫（启动参数同源、开关
窗口不含 `dl_Submit` 保存、界面模式不停留）。

### GUI 实测（P0 真机验证）

已用真实 H21/H22 队列跑通 A→B→C→D：A 控制台打印出子日志文件名
（说明读到 ``result.json`` 回执），并按队列继续启动了后续工程。下列
三项同时得到验证 —— 不再是未决风险，后续改动按此清单回归即可：

1. 三个版本（本项目只 H21/H22）是否继承 ``Popen(env=...)`` 的
   ``HOUTOOLS_AUTORUN_TICKET``、是否被包清单同名 env 覆盖；
2. ``waitforui + .py`` 在 H21 / H22 的实际执行顺序，以及 Houdini 执行
   .py 时是否把 ``__name__`` 设成 ``__main__``（bootstrap 用 ticket
   env 而不是 ``__name__`` 作闸门，正是为了绕开这个不确定）；
3. 子实例里不建面板直接跑 ``ExecutionEngine`` 时
   ``hdefereval.executeDeferred(...)`` → ``hou.exit()`` 是否真的退出进程
   （不退出会让 A 永远等）—— **已实证退出，A 被唤醒并继续队列**。
   后续若改启动/退出链路，先用 hython + 隔离
   HOUDINI_USER_PREF_DIR 探针回归，再开 GUI 会话验证。
