# Automation 执行引擎与面板接入

适用：`houtools/automation/execution_engine.py`、`houtools/automation/window.py`、`houtools/automation/path_tracker.py`（AGENTS.md「自动化执行引擎」「界面接入（Python Panel）」「节点路径跟随」三行的细节展开）。

## 执行引擎（execution_engine.py）

- QThread；Houdini API 经 `hdefereval.executeDeferred` + Event 同步派发主线程。**无超时同步等待是有意设计、禁止加超时**（原因与取消语义见 AGENTS.md Conventions「Automation 的同步等待」）。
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
- 面板居中过滤器 `_PanelCenterFilter` 由 `_PANEL_FILTERS` 持引用保活到首次 Show 自摘，**自摘时同步 `discard(self)`**（2026-10 复审补，防无 parent QObject 连同其持有的 HOM FloatingPanel 包装滞留累积）。**默认位=主窗口正中再左移 1.25 个面板宽**（2026-11 用户三轮调定：半→一个半过头左缘贴屏→回拉四分之一身位；定位数学单点在 `_apply_default_position`，Show 过滤器/0ms/150ms 兜底三条路径共用；主窗较窄时面板左缘可能越出屏幕，属用户自担的可拖回状态）。
- **应用级过滤器的 obj 类型守卫（2026-10-28 H21 真机实测）**：Houdini 21 会把原生 `QWindow` 的 Show 投进应用级事件过滤器（QtGui 层对象，没有 `windowTitle`；H22 未投过此类事件）——`_PanelCenterFilter` 曾直接 `obj.windowTitle()` 被 AttributeError 打崩。凡应用级过滤器的回调：先 `isinstance(obj, QWidget)` 再调部件方法，或只用 QObject/身份比对 API（Automation 的 Delete 过滤器拿 obj 比 `windowHandle()` 同一性、fonts 的 ChildAdded 走 `property()/parent()` 均属安全写法，已逐一核查）。

## 杂项（2026-11 复审修复）

- **「设置」对话框 exec 后必须 deleteLater**（全仓 exec 站点成文约定的最后一处漏网）：`QDialog(self)` 有 C++ parent，Python 局部变量出作用域不析构——每开一次往面板挂一个隐藏对话框。复选框值先取到局部变量再删，不挂 self 属性。
- **`_write_log` 的 `_log_active` 检查必须在 `_ensure_log_lock()` 之内**：它防的正是与 `_restore_stdout`（持同锁清 `_log_active`/`_current_log_path`）的竞争——检查放锁外会在竞争窗口"检查通过后路径被清空"，惰性创建重算路径、同分钟撞出 `.2` 分裂日志文件。

## 自动保存（window.py，2026-11）

- **语义**（2026-11 用户拍板，翻掉原"仅 Start 落盘/关窗不保存"）：任务 JSON **改动即存**。编辑入口统一汇 `_mark_dirty`（置脏 + 600ms 单发 QTimer 防抖——连续打字每秒至多 1-2 次写，几十 KB 的原子写本地/SMB 均无感，性能不是该改动的约束）。
- **装载守卫是第一设计点**：`_dirty_loading` 计数器（可嵌套）在程序化填充期间抑制脏标记——`_load_data` 重建槽、`_create_slot_widget` 内 populate 恢复值/类型都会触发 textChanged/currentIndexChanged，不守卫就会"打开面板即写盘"甚至把空槽覆盖回配置文件。叶子控件（parmPath/webhookUrl/flipbook 三框/saveToDisk/slotEnabled）的接线放在 populate **之后**，装载期信号天然不进脏标记；combo 的 `_on_type_changed` 走守卫（populate 恢复类型会触发它）。
- **flush 四点**：Start（取消挂起防抖后 `_save_data` 全量写）、`_on_config_changed`/`_on_new_config` 切走前、`closeEvent` 开头。**自动保存只写 `_current_config_name`，绝不走 `_save_data`**——那会按下拉当前文本决定落盘名（可能创建新文件），输入到一半的名字会被当文件名。失败只记 warning 不弹窗（后台动作不打断编辑，下次改动再试）。
- **容器级编辑显式标记**：增/删槽（非批量分支）、右键插入、数量调整、拖动实际换位（`_on_handle_released` 里 mark——仅点击/原地放下不写盘）；批量重建由调用方统一标记。槽参数值编辑走创建期接线，无需逐点调用。
- **拖动重排 = 拖动期冻结、松手一次提交**（2026-11 用户指定）：拖动过程中**不移动任何槽、不刷新序号**，只按 handle 中心 Y 更新"插入缺口" `_drop_gap` 并画一条 `_drop_indicator`（`_slot_container` 的子控件绝对定位、不参与布局——若用布局内控件占位，指示线自己会把 handle 中心推偏、索引计算抖动）；松手时才 `_move_slot(gap>source ? gap-1 : gap)` + `_renumber_slots`。旧实现边拖边实时换位，序号标签跟着卡片走，拖动期各位置上的序号会不断变化（用户反馈为"实时改变序号"）。缺口语义为"插到第 i 槽之前"（0..N），原位放下对应 gap==source 或 source+1（换算后相等，no-op）。删除/清空/切配置重建时统一 `_reset_drag_state()` 复位状态并隐藏指示线。
- **运行中编辑照常落盘**：引擎持有的是 Start 时的 TaskItem 列表，运行中的编辑不影响当前 run，落盘内容即下一轮草稿。运行中切配置/新建配置仍被既有守卫拒绝（与自动保存无关）。
- **destroyed 兜底取消引擎（2026-11 复审修复）**：pane 直接销毁收不到 closeEvent，旧版 destroyed 只恢复 stdout——引擎被 `_LIVE_ENGINES` 持引用继续跑剩余队列且无法再取消。新增模块级 `_cancel_engine_on_destroy` 连接 destroyed（只碰 `owner._engine`，不触摸已销毁控件）；取消仍协作式（在途任务收尾后停，后续任务不再启动）。
- **flush 返回 bool（同批）**：`_flush_dirty_tasks` 失败时脏标记保持置位；`_on_config_changed`/`_on_new_config` 检查返回值，失败阻止切换/新建（下拉回弹+提示）——旧版失败仍继续重建槽，编辑既未保存又从界面消失。
- **Webhook URL 脱敏（同批）**：`_mask_webhook_url` 只留 scheme://host；日志头与 Timeout/Connection/HTTP 异常全部走脱敏版（HA 的 `/api/webhook/<id>` 路径即凭证，requests.HTTPError 的 str 带完整 URL 必须重抛）。
- **留底失败拒绝写入（同批）**：`AutomationDataManager._backup_corrupt` 返回 bool；留底失败（权限/占用）时 save/save_settings/ensure_dw_config 拒绝写入——原件还在原位，继续覆盖会把唯一可抢救副本冲掉。
- **上次使用配置按机器随工程持久化**（2026-11 用户拍板，原共享单文件翻案）：`{HIP}/HouTools_cfg/Automation_last.<主机名>.json`（`load_last_config/save_last_config`，tmp+os.replace 原子写；主机名经 `config_hostname` 净化）。标记放 `HouTools_cfg/` **顶层**而非 `Automation_json/` 内——后者 `*.json` 会被 `list_configs` 枚举进下拉，标记混进去污染下拉。窗口打开恢复（标记指向的配置须仍在 `list_configs`，被删回落默认=本机计算机名配置）；`_on_config_changed`/`_on_new_config`/`_save_data`（Start 改名）三处赋值点回写 `_persist_last_config`（失败只 debug——可再生缓存，失败不影响切换本身）。损坏标记只告警按未持久化处理，不做 .bak 迁移（每次切换重写）。**旧共享标记 `Automation_last.json` 只读兼容**：本机标记缺失时回读、永不回写（升级用户的上次选择不丢）。smoke 用 patch 类方法 `_hip_base` + `config_hostname`（打桩 `WS-TEST`）把配置根与机器名隔离验证。

## 多机器隔离与写盘冲突（2026-11 用户拍板）

- **背景**：多台机器共用同一工程目录时，原默认配置 `Automation.json` 是所有人共写的单一文件，「改动即存」会静默覆盖对方任务（`save()` 整文件替换 tasks、跨进程无合并基检查）。执行本身安全（引擎持 Start 内存快照，运行中外部改文件不影响本次 run），风险在写盘侧。
- **身份选材**：**计算机名（hostname）**，不是用户名（公司内网重名常见）也不是 IP（DHCP 会漂移、多网卡多 IP、无外网内网取不准）。`config_hostname()` 在 data_manager（window 不能反向 import data_manager 的下游——`_sanitize_config_name` 在 window.py，hostname 净化必须自含在 data_manager）。
- **rev 乐观并发**（不用 mtime——NAS 跨机器时钟偏差不可靠，hdrlight 有教训）：配置 JSON 顶层 `rev` 每次写盘递增（`save`/`save_settings` 都推进）；`save(..., expect_rev=)` 与盘上不符抛 `ConfigConflictError`（**不写盘、不留底**）；损坏文件留底恢复后按调用方期望放行（内容已保底 .bak，不属于"他人修改"）；`read_config_rev` 对损坏文件按 0 只 debug——留底流程那边已有 warning，rev 读点高频不刷屏。**save 的 except 链必须先 `except ConfigConflictError: raise`**——否则冲突落进通用失败分支被伪装成"写盘失败 return False"。
- **窗口侧冲突三选 `_resolve_conflict`**：`dialogs.choice`（ui/dialogs 新增的 N 按钮模态，Esc/关闭映射最后一键）弹 覆盖/另存/取消——覆盖=不检查 rev 强制写（rev 按盘上现状递增）；另存=`_prompt_save_as_name` 输入循环（sanitize 校验 + 已存在确认覆盖）落新配置并切换+回写标记+`_load_settings`；取消=清脏恢复磁盘镜像（`_load_data` 刷新 rev 基线，**不会再触发弹窗**直到对方下次改动——比"编辑留在面板下次再试"好：不留每次写盘再撞冲突的尾巴）。三结局都算 flush 已解决返回 True；False=弹窗异常/另存被放弃。`_save_data`（Start 路径）冲突解决后统一返回磁盘现状——取消结局不能拿面板旧内容起跑，那正是被放弃的草稿。弹窗触发时点在自动保存（600ms 防抖写盘）上——计算机名隔离后只剩故意共用配置才走到，频率极低可接受。**执行中/停止中不弹窗不重建**（2026-12-02 审查修复）：`_resolve_conflict` 可达自运行期必然活跃的自动保存通道（防抖 flush / hideEvent / closeEvent——flush 在引擎取消之前），而取消分支的 `_load_data()` 重建全部槽、`_load_settings()` 覆写 `_log_to_disk_enabled`（被盘上值翻 False 后剩余日志静默停写）——正是三个配置入口「执行中拒绝」守卫防的失效模式。运行态（`_running/_cancel_requested`）下入口直接返回 False、脏标记保留，按 IO 失败同款语义由下次编辑/收尾重试（收尾 toast 走 `_warn_flush_failed`）；运行结束后的下一次 flush 正常弹三选。
- **rev 基线跟踪**：`_config_rev` 在 `_load_data` 加载后统一刷新（切配置/新建/删除回落都经它，单一刷新点）；每次成功写盘（flush/`_save_data`/`_save_settings`/冲突覆盖/另存）后从盘上重读。同机复制页签造出的第二面板编辑同一配置 → 对方写盘后本面板下次 flush 撞冲突弹窗——属"故意并发"，三选可解。
- **「删除配置」`_on_delete_config`**（`configDeleteBtn`，新增入口——此前无删除）：目标=下拉所选（sanitize）；**确认前置覆盖幽灵项分支**（2026-11 用户反馈：删除回落后的默认配置与当前同名=幻影项、盘上无文件，恰逢防抖窗口内二次点击曾走幽灵分支**无确认直接重置面板内容**——用户刚编辑的任务瞬间消失；现任何删除路径一律先确认，幽灵项确认文案=「尚未落盘，将清空面板并切回本机默认配置」）；**确认后停防抖清脏**（删除意图优先于自动保存，防 flush 把文件原样重建；幽灵分支同样需要——挂起的定时器会把回落前的旧草稿写进默认配置文件）；`_switch_to_default_config` 入口也停防抖清脏（双保险）；文件存在的确认亮**配置名/任务数/文件路径**；`delete_config` 失败（占用）warn 保文件；标记指向被删名 → `remove_last_config`；删当前配置 → 回落本机计算机名配置（标记随后重指向默认——终态标记=WS-TEST 类，不是 None）；运行中/停止中守卫（删掉的是下一轮草稿）。**按钮点击态走动作面**（`_DELETE_BTN_STYLE`：常态 `INK_850` 底 + `TEXT` 字、pressed 换深砖底 `ACCENT_FILL #c93b23` + 冰蓝字 `ON_ACCENT #e6f7ff`；hover 底色 `INK_800` + 边框 `ACCENT #ff5c38`——破坏性操作颜色语义，2026-11 option A 拍板）。
- **关闭/隐藏收尾 flush 失败 toast `_warn_flush_failed`**：closeEvent 与 hideEvent 都检查 flush 返回值，失败 toast「配置 X 保存失败，未落盘的修改可能丢失」。**不拦关窗**——停靠页签关闭无否决通道（收不到可否决的 closeEvent），且盘满/权限坏掉时把用户锁在关不掉的窗口里更糟；提示作用是让用户明白"为什么改动没了"。**去重 `_flush_warned`**：closeEvent 后紧随 hideEvent 双触发，一次可见周期只告警一次，showEvent 重置。编辑期 flush 失败维持只记日志不打断（会随下次编辑自动重试）。
- **工具栏两排布局**（2026-11 用户指定）：第一排=配置下拉/新建/删除/设置（右对齐），第二排=数量控件 + 〈20px 固定间距〉+ **执行/自动填充/清空**（单排过挤；间距作呼吸感——紧贴加减号太挤，用户指定）。**窄面板防挤压**：工具栏总最小宽超出面板宽时 QBoxLayout 会把各项压到**最小提示以下**（此前 combo 的 `setMinimumWidth(160)` 也守不住，实测被压到 143，文字与相邻按钮挤在一起视觉重叠）。修法：六个工具栏按钮 `setMinimumWidth(sizeHint().width())` 锁定文字宽度，下拉框改为唯一让位项（minW=36 仅箭头，自身文字超宽在自己框内裁剪）；注意 `sizeHint` 要在字体应用后取（`tool_fonts.apply` 在 `_build_ui` 前）。
- smoke 新增：按机器标记断言/旧标记兼容/rev 递增与冲突不写盘/损坏放行/窗口级三选（patch `dialogs.choice`/`prompt_text`，**注意 `_flush_dirty_tasks` 前必须 `_mark_dirty`**——无脏标记 flush 空跑返回 True 根本不进冲突路径，曾漏）/删除三态/关闭 toast 去重（`call_count == 1`）。gen_about_shots 的 `shot_automation` 补 patch `config_hostname → "Automation"`（默认配置名才能对上演示数据文件）。
- **日志默认保存**：`log_to_disk` 缺省翻为 True（`__init__` 初值 + `_load_settings` 双处），配置文件显式 false 才关闭——用户既有配置里已写 false 的保持关闭（持久化语义优先于默认值）。设置对话框复选框、tooltip 不变。
- **完成摘要固定四段**（2026-11 用户拍板）：`... — 总共 N，成功 X，失败 Y，取消 Z`，总共 = 成功+失败+取消（本次运行的启用任务数，禁用任务不计），取消 0 也显示。引擎协作式取消生效点（循环顶部 `_cancelled` 分支）统计 `sum(enabled for tasks[idx:])` 记入 `_cancelled_count`（在途任务已完成收尾、计入各自结果，不计入取消数）；`_on_all_completed` 在 `finally` 复位 `_engine` **之前**读取——print 经 tee 同落日志与控制台（两条通道同一条输出，无需单独 logger 行）。

## 节点路径跟随改名（path_tracker.py，2026-11）

BUTTON_CLICK 任务的 `params.node_path` 存工程外部 JSON，节点改名后按旧路径解析失败（引擎报「节点不存在」）。path_tracker 用 `hou.Node.addEventCallback` 让路径像原生参数引用一样实时跟随。**方案对比结论（用户拍板）**：锚点表达式方案（借 `chs()` 原生重写）虽零簿记，但实测祖先改名不触发 `ParmTupleChanged`（实时 UI 通道在父级改名上失灵）+ 锚点进 hip 污染 + task↔parm 双真值协调，弃用。

### 机制（全部经 H22.0.429 / H21.0.440 hython 无头探针实测）

- **只跟随改名，删除不订阅（2026-11-22 用户拍板）**：原节点被删 → 链接变死链保留（与原生 `chs()` 死链行为一致——「删除掉链接就掉了」）。`BeingDeleted` 全面移除——**删除场景零 Python 介入，批量删除与纯净 Houdini 逐比特一致**（此前 BeingDeleted 回调内做重活曾致删 30 节点卡顿数秒/崩溃，收窄后该场景构造上不存在）。事件面 = 每被引用节点 + 祖先链的 `NameChanged`。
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
- **写盘成功后通知面板刷新 `_config_rev`**：tracker 写盘推进盘上 rev，面板不重读基线的话下次 flush 撞 `ConfigConflictError` 弹窗（用户面前凭空弹冲突=体验灾难）。
- **面板观察者 `_on_paths_changed` 只做展示层**：命中槽 `parmPath` 程序化 setText **必须 `blockSignals`**——否则程序化 setText 触发 textChanged → `_mark_dirty` → 防抖全量写盘（内容与 tracker 刚写相同，冗余且在装载期会与基线错配）。装载期（`_dirty_loading > 0`）setText 照常执行（槽文本对齐盘上新值，信号被屏蔽零写盘）。
- **面板编辑挂起的 600ms 窗口内发生改名**：tracker surgical 写盘（只动 node_path）+ 面板槽文本同步 + rev 刷新——面板 flush 全量写时槽文本已含新路径，无冲突无丢失。多机器真并发（A 机改名 B 机编辑）仍走既有 rev 三选弹窗，属既定行为。
- **观察者协议**：`{"kind": "renamed", "changes": ((old,new),), "configs": (受影响配置名), "revs": {配置名: rev 或 None}}`（只有 renamed 一种——删除不订阅）。多面板共存各自注册，destroyed 摘除（pane 收不到 closeEvent，观察者摘除挂 destroyed，与 stdout/日志/引擎取消同一兜底模式）。

### 簿记与 reload

- **登记表 `_REGISTERED`（路径 → (壳函数, 注册时 sessionId)）NameError 守卫活过 reload**（项目惯例）。**向 hou 注册的回调是"桥接壳"**：壳体只 `from houtools.automation import path_tracker as _current; _current._impl(...)`——reload 重跑模块体后旧壳依旧按属性转发到最新实现，功能恒新；reconcile 对账时统一摘旧壳挂当前壳（removeEventCallback 需要注册时的同一对象，登记表存引用）。
- **reconcile 是唯一对账点**（bootstrap/AfterLoad/AfterMerge/面板装载/flush 成功/`_save_data` 成功后调用）：期望集=**全部**配置文件（不只面板当前配置）的 BUTTON_CLICK node_path；清理=**按「节点存活」判定而非「路径是否在期望集」**（`hou.node(key)` None → 死条目直接清——配置仍引用死路径时 `key in want` 挡不住死条目，e2e 抓过；活节点不在期望集且非祖先条目 → 摘除）；新增=注册节点+祖先链。
- **sid 校验盲重绑防漏挂**：登记条目带注册时的 sessionId——`_register_path` 发现 sid 与当前节点不一致（**删除+同名重建**，旧回调已随旧节点消亡而登记仍在）或壳换代 → 摘旧（容错）挂新；sid 一致且壳相同 = 同一节点回调必然在岗，零操作。**无删除事件后这是「重建节点恢复跟随」的唯一通道**（触发点=各 reconcile）。
- **控制台零 tracker 提示，反馈走左下角 toast（2026-11 用户拍板）**：改名命中=info「任务路径已跟随改名：旧 → 新」（未命中任务的改名零反馈）**、启动零提示**；`_toast` 带 `isUIAvailable` 闸门仅 GUI 会话发（无头静默——notify 的无头降级 logger 也进控制台，不能裸调，否则 smoke/e2e 输出重新出现 tracker 行）；通知失败静默吞（显式用户指令覆盖「异常至少 log.warning」反模式——toast 渲染失败无后果）；失败路径（订阅/注册/落盘失败等）保留 logger.warning（罕见且是真实故障）。
- `_handle_rename`/纯函数**无 hou 依赖**，smoke 用 FakeNode 直喂整链（并断言 `_handle_delete` 不存在防回归）；`reconcile`/注册无头 `import hou` ImportError 直返（smoke 实例化窗口安全）。
- **`compute_old_path` 的 `rpartition` 头段坑**：`"/geo2".rpartition("/")` 头段是**空串**不是 `"/"`——根直挂节点旧路径拼回要按空串分支（smoke 抓过）。以 `/` 开头校验放最前。

### 丢失视觉态（2026-11 用户拍板：断链不自动修，只做可视化）

- 用户场景：改名跟随让 JSON 实时领先于场景，「不保存」关闭后 hip 回滚旧名、JSON 留在新名 → 重开断裂（盘上节点还是旧名）。用户拍板**「断掉就断掉，不自动修」**——丢失态只做可视化（本节）。
- 视觉态：丢失槽 = **红边框**（styles.py `QWidget#taskSlot[missing="true"]`，ERROR token；规则必须放在 selected/dragging **之后**——同特异性级联后者胜，红边框才压得住选中橙边，背景仍随选中）+ 「启用」勾选框换成红色**「丢失」二字**（`QLabel#slotMissing`）。
- **勾选框隐藏不销毁**：`_collect_data` 照常读取（findChild 不受可见性影响），用户的启用勾选不丢；路径恢复（重新创建/改回有效路径）自动换回勾选框。
- 机制：`_set_slot_missing`（幂等：状态未变零操作；unpolish/polish 与 selected 同款动态属性机制）+ `_refresh_missing_states`（逐槽 `hou.node` O(任务数) 解析，无扫描；无头静默跳过）。
- 评估口径：仅 BUTTON_CLICK（`combo.currentIndex() == 0`——防 Flipbook 槽 stacked 里隐藏的 parmPath 旧文本误评）；**空路径不算丢失**（空槽是待填状态不是断链）；未知类型槽不评估。
- 时机：装载后（**重开工程时「改名未保存」的断裂在这里现形**——JSON 领先于盘上 hip，`hou.node` 解析失败即红）/ flush 与 `_save_data` 成功后（手输无效路径停手 600ms 防抖后现红、改成有效路径自动摘红，输入过程不闪红）/ tracker renamed 通知后 / **面板 showEvent**（切回面板即评估——删除导致的断链无事件，这里是零成本现形时机）。
- smoke：headless 无 hou，评估层走不到——视觉机制用 `_set_slot_missing` 直驱验证（互换显示/幂等/恢复）+ styles 断言带 `missing="true"` 选择器。

### 已知边界（如实声明）

- 引擎持 Start 时内存快照（既定设计）：运行中改名只影响 JSON/面板，不影响本次 run。
- 打开时**已**断的路径（上个会话遗留）没有节点可注册——非本次改名造成，执行时按既有「节点不存在」暴露；丢失状态可视化属二期。
- **删除零即时反馈**（不订阅删除的既定语义）：删除被引用节点后面板红边框要等交互间隙评估（切回面板/编辑落盘/重开工程）才现形；节点删除+同名重建后，跟随要等下次 reconcile（面板交互点）恢复。
- GUI 会话待验证（hython 无 undo 栈 API 探不了）：交互式改名（网络编辑器回车提交）的事件时序、undo 改名的事件流（预期 NameChanged 对称触发）。

## 跨应用执行（EXTERNAL_RUN，2026-11 用户逐轮拍板）

用另一个**指定版本**的 Houdini 打开指定 .hip 工程、执行该工程自己的
Automation 配置，跑完直接退出；主工程 A 的队列因此可以 A → B → C → D
顺序编排不同版本/不同工程的任务。

### ★ 三条不可违背的硬约束

1. **任务项内部的保存零改动**：``execution_engine.py`` 的
   ``_execute_button_click`` 里 ``dl_Submit`` 点击前 ``hou.hipFile.save()``
   是 Deadline 提交的必要前置条件（不保存会弹「保存工程」对话框或提交
   失效），``_hip_never_saved`` 能力探测链同样一行不动。子实例复用同一个
   ``ExecutionEngine``，该行为天然照常执行。
2. **收尾阶段绝不新增任何 ``hipFile.save()``**：「不保存」针对的是**全部
   任务执行完成后**的收尾动作，不是禁止任务项内部的保存命令。用户原话：
   「这些动作实际上应该在用户设置自动化配置文件的时候就应该完成了，
   自动化开始执行的时候就不应该再保存」。收尾只有
   ``写 result.json → hou.exit(0, suppress_save_prompt=True)``。
3. ``suppress_save_prompt=True`` 只抑制**退出时**的「是否保存」模态框，
   不拦截任务项内已发生的保存。少了它，任一按钮回调改过场景就会弹框、
   B 的进程句柄不消失，A 会永远等（无人值守死等）。

### 参数栏（严格三个选项，两行布局）

| 字段 | 控件 | 数据源 | 存进 JSON |
|---|---|---|---|
| 工程路径 | QLineEdit + 22×22 文件夹图标按钮（复用 Flipbook `_folder_icon_cached()`） | **只用系统原生 `QFileDialog.getOpenFileName`**：旧实现先开 Houdini chooser、用户点关闭后又弹一次系统对话框（双重弹窗 bug，2026-11 反馈已修）；返回路径 normpath | ``hip_path``（绝对路径） |
| Houdini 版本 | 只读下拉，**完全由配置文件驱动** | ``external_run.discover_apps()`` 读 ``{SETTINGS_DIR}/Automation_Config.json`` 的 ``apps`` 键（与 ``dw_exe_path`` 同文件，经 ``app_settings`` 的 JsonStore）；itemText=显示名、itemData=``app_id`` | ``app_id``（**不存路径**） |
| 配置文件 | 只读下拉，选完工程路径自动刷新 | ``AutomationDataManager.list_configs_for_hip(hip_path)`` 扫外部工程 ``<dirname(hip)>/HouTools_cfg/Automation_json/*.json``；默认选中该工程按机器的「上次使用配置」标记，回落第一项 | ``config_name``（无后缀 basename） |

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
  ``_write_log_header``、``smoke_test`` 的 count 断言。未知类型占位槽
  追加 combo 项 + ``stacked.addWidget`` 后索引自动对齐（现为 5）。

### 应用级配置（Automation_Config.json，2026-11-25 用户拍板 A+B）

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
  **不校验 exe 存在**（用户可能先写好还没装的版本）。
- 旧包清单 env ``HOUTOOLS_H21_EXE`` / ``HOUTOOLS_H22_EXE`` 只作兼容
  fallback，三份 HouTools.json 模板已移除这两个变量。
- 任务 JSON 只存 ``app_id``，换小版本不动任何已存配置；下拉里已删掉的
  id 回填时仍显示出来（不悄悄丢数据），执行时给明确报错。

### 设置窗口可视化编辑（2026-11-25，A+B 合并后）

设置窗口布局照 ``recipelib/browser.py::_SettingsDialog`` 改成
**左分类列表 + 右内容页**（2026-11-25 用户指定）：``_PAGES`` 三类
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
- 保存/删除只改表格与文件，**不自动刷新已打开的 Automation 面板**
  （下拉在创建槽时读文件），提示文案明确「重开或刷新面板后生效」。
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
  C（用户拍板「崩溃不卡住」，不自动重试）。进程退出码只用于报错文案。
- 子实例启动命令 ``houdini -foreground waitforui <bootstrap 绝对路径>``；
  hip 由 bootstrap 自己 ``hou.hipFile.load()`` 打开，不依赖命令行文件
  参数顺序（社区实测 Windows 上 .py 必须绝对路径、hip 顺序部分版本不稳）。
  GUI 可执行文件不向管道写 stdout（本机实测 ``houdinifx.exe -h`` 零输出、
  20 秒未返回），所以 stdio 全 DEVNULL、结果只走文件。
- ``hou.exit()`` 抛 ``SystemExit`` 会被引擎 ``except BaseException`` 吞掉
  —— 退出必须挂 ``all_completed`` 之后、经 ``hdefereval.executeDeferred``
  排到主线程，不能在引擎信号回调里同步调用。
- **控制台精简 / 日志完整（2026-11 用户二次拍板）**：
  - print 一律不带 ``[跨应用执行]`` 标签；每个外部任务控制台只有两行
    ——启动短摘要（版本 + hip 文件名 + 配置名）、完成短摘要（统计 +
    耗时 + 日志文件名）。等待进度**不进控制台**。
  - 完整信息（绝对路径、run_id、exe、ticket/result 路径、hou_version、
    子日志完整路径、每 30 分钟等待进度、各种失败原因）全部经
    ``ExecutionEngine._log_detail`` **只写 A 的日志文件**（window 构造
    引擎时传 ``log_sink=self._write_log``，持锁跨线程安全，不 print）；
    子实例日志文件开头另写一行完整运行信息。**缩减的是控制台噪音，
    不是日志内容** —— 用户明确「日志中不能缩减」。
  - ``result.json`` 仍保留 ``log_path`` 完整绝对路径，控制台只显示
    ``os.path.basename``。
  - 子日志名 = ``主程序配置名_日期_哈希.log``（用户指定，例如
    ``WS-TEST_20261125_31a3f5.log``），由 A 侧
    ``external_run.log_basename(host_config, run_id)`` 算好写进 ticket，
    子实例照用；配置名经 ``_safe_log_name`` 净化。完整 run_id 仍在
    目录名、ticket、result 与日志正文里，排障可追溯。
- 已知边界：A 崩溃/重开不自动接管队列（本期 L1，句柄在内存里会丢）；
  PID 还在但死锁只给手动终止；崩溃时许可未必立即释放，C 启动拿到
  退出码 3 要识别；跨版本打开低/高版本 hip 本身可能不兼容。

### GUI 实测（P0，2026-11-25 真机实证通过）

用户已用真实 H21/H22 队列跑通 A→B→C→D：A 控制台打印出子日志文件名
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
   后续若改启动/退出链路，按 AGENTS.md:111 先用 hython + 隔离
   HOUDINI_USER_PREF_DIR 探针回归，再开 GUI 会话验证。
