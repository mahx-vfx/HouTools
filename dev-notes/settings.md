# HouTools Settings 窗口与快捷键

适用：`houtools/tools/houtools_settings.py`、`houtools/core/hotkeys.py`、`houtools/core/settings.py`、`houtools/automation/app_settings.py`。

## 窗口结构

`_HouToolsSettingsDialog`：左 `QListWidget` 分类 + 右 `QStackedWidget` 四页 + 底部全局反馈行 `_hint` + 全局「保存 / 重置」按钮条（窗口模式另有 `QDialogButtonBox.Close`）。

`_PAGES = ("配置目录", "快捷键", "Automation", "外观")`；扩展只追加名称并按同序 `addWidget` 页面。两页实现页面协议：
`has_changes()` / `apply()` / `reset()`。快捷键与 Automation 页的控件信号只改暂存态，`apply` 才写入并生效。

- **窗口尺寸**：980×600 起，`setMaximumSize(1280, 760)`（外观页内容按此区间设计）；嵌入 Home 时最小宽 640。
- **双入口**：窗口模式（菜单入口，`Qt.Window` + 标题 + 底部关闭按钮盒）/ 页面模式（`create_page_widget()`，`embedded=True`，无窗口标志、无关闭按钮盒，加 `PageHeader`），供 Home 控制台路由。
- 窗口经 `window_manager` 单例；**不注册 taskbar**（不是常驻独立工具窗）。
- 根 `objectName=htWindow`，`apply_window_surface(self, qss_builder=build_style_sheet)`，`tool_fonts.apply(self)`。

## 统一「保存才生效」闸门

- 所有页面的修改先暂存；点「保存」逐页 `apply` 写入并生效，单页失败不阻断其余页。
- 「重置」只把**当前选中页**恢复为出厂默认候选，仍需点「保存」才生效：
  - 快捷键：`ASSIGNABLE` 出厂键位；
  - Automation：DW 路径 = `DW_EXE_PATH_DEFAULT`，版本表 = `ext.default_apps()`；
  - 外观：默认主题「墨青橙」+ 清空自定义草稿；用户命名主题列表不动。
- 关窗（窗口是「关闭=隐藏」单例）调用 `_discard_staging()`：三页暂存回读到已保存值 + `_hint` 复位，避免未保存候选跨开关残留。
- `_hint` 是跨页全局反馈行，切分类不丢最近一次操作结果。

## 快捷键页

- 页面按 `hotkeys.ASSIGNABLE` 登记表渲染，新增可改键**无需改本窗口**。
- 新增可改键三处同步：常量（context/symbol/default）→ `DEFAULT_ASSIGNMENTS`（`uiready.install_defaults` 安装）→ `ASSIGNABLE`（设置窗口渲染 + smoke 对齐校验）。
- 菜单 item id 须为 `pane.wsheet.<name>` 前缀，热键符号才是 `h.pane.wsheet.<name>`。
- 键位来源优先级：配置文件 `hotkeys.json` 的用户自定义（每次启动强制应用）→ Houdini Hotkey Manager 已有键位（尊重不覆盖）→ 内置默认值。
- 每行捕获框只暂存；清空捕获框 = 恢复该键默认。全局「保存」执行 `hotkey_apply_key`：
  - 先落盘再改会话：持久化失败直接返回 False，会话不动；
  - `hou.hotkeys.addAssignment` 是**追加**语义，`_sole_assignment` 先加新键、再摘除同符号其余键；查询/摘除失败一律回滚（恢复 previous 自定义键，无 previous 才清记录），不得虚报成功，否则旧键残留双键生效；
  - 会话装失败时尽力摘掉半装上的新键。
- `hotkey_reset_default` 直接应用默认值（不走 `install_defaults` 的「已有键位不覆盖」分支），同样先删持久化记录再改会话。

## Automation 页

- `dw_exe_path` 输入框 + `apps` 两列表格（id / exe），共用 `automation/app_settings.py` 的 JsonStore；两个保存入口各写自己的脏键，禁止「读整份 → 改一键 → 整份写回」。
- 保存走 `set_dw_exe_path` / `set_apps` / `reset_apps`；保存成功后调用 `window.refresh_path_states()` 推送存活 Automation 面板即时重测红框。
- **路径存在性红框**：DW 输入框 / 表格 exe **非空且文件不存在** → 红框。输入框走 `qss.field_invalid_qss("dwExePath")` + `components.set_field_invalid`；单元格由 `components.InvalidCellDelegate` 自绘 2px ERROR 描边（标记写条目数据 `INVALID_ROLE`、原因写 `ToolTipRole`）。
- id/exe 只填一半、id 重复**照旧阻止保存**，红框标在出错格（重复只标后出现的行）；存在性错误**只提示不阻止保存**（保存后提示附「N 处路径不存在，已标红」）。检测只动红框与 tooltip，「保存才生效」闸门不变。
- 检测时机：输入框 `editingFinished`、表格 `itemChanged`（编辑提交才发）立即；切到本页 / 窗口重新可见且停在本页 / 保存成功后 / DW 浏览选完强制。值没变不重测（DW 记 `_dw_check`、表格记条目数据 `_EXE_MEMO_ROLE`）。`_validate_apps_table` 写标记会再触发 `itemChanged`，用 `blockSignals` + 重入护栏双保险。

## 配置目录页

只读展示 `constants.SETTINGS_DIR` 与 `constants.settings_env_override()` 判定是否由 `HOUTOOLS_SETTINGS_DIR` 覆盖；不提供写入口，修改方法写在下文提示。

## 外观页

主题下拉 + 2×2 分组色卡 + 右侧窄预览 mock，暂存模型与全局保存闸门。机制细节（主题合成、派生 token、QSS 重刷登记表、坑表）见 [appearance.md](appearance.md)；品牌色/字体/间距规范见 [../docs/brand.md](../docs/brand.md)。

## 共享存储（JsonStore）

所有用户配置统一存 `constants.SETTINGS_DIR`，用 `core.settings.JsonStore`：

- defaults 合并语义；save 为「磁盘最新内容 + 本会话脏键」合并，临时文件 + `os.replace` 原子替换，临时名带 PID + 线程 id。
- save 全程持按文件路径命名的 Windows named mutex，跨进程读-合并-写原子化；锁创建失败/等待超时 fail-closed 拒写、脏键保留重试。
- load 失败（解析错误/编码损坏/顶层不是对象）把坏文件改存 `.bak` 留底再回退 defaults；留底失败时写入方必须拒绝本次写入；OSError（杀软/同步盘瞬时占用）只告警不挪原文件。
- 需要「失败即回滚」的调用方（如热键应用）在调用侧自行快照恢复；JsonStore 的内存改动不回滚。
- 应用级 Automation 配置固定走后端 `automation/app_settings.py`，不要绕过它直接读写 `Automation_Config.json`。

## 测试入口

- `tests/smoke_test.py`：四页构造 / 保存-重置协议 / 快捷键事务与回滚 / 路径红框两种分支 / 设置窗口外观页三态 / 关窗丢弃暂存。
- `tests/test_about_sync.py`：版本号与手册同步；`tests/test_theme_tokens.py`：`theme.py` 外禁裸 hex。
