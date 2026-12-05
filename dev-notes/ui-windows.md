# 顶层窗口、对话框与 PySide6 兼容

适用：`houtools/ui/window_manager.py`、`houtools/ui/taskbar.py`、`houtools/ui/dialogs.py`、`houtools/ui/qtcompat.py`，以及所有创建顶层工具窗口/弹窗的模块。

## 窗口单例（window_manager）

- 独立顶层工具窗口一律经 `window_manager.open_window(tool_id, factory)` 创建：同 `tool_id` 复用已存在实例并抬前；底层 C++ 对象已被删除（`RuntimeError`）时重建。绕过它自己存模块级 `_window` 单例，Reload 无法关闭旧窗口，会留下旧代码引用。
- `close_all()` 供 Reload 前调用：
  - 窗口 `close()` 接受 → `deleteLater()` + 摘登记；
  - `close()` 被 ignore 且窗口声明 `is_close_deferred()` 为真（转换/复制线程运行中）→ 不移交 deleteLater，移入 `_closing` 集合持引用，由窗口延迟关闭收尾时自行 `deleteLater`（`destroyed` 自动摘除）。直接销毁会析构仍在运行的 QThread，Qt6 下 qFatal 崩溃；
  - `close()` 被 ignore 且无延迟关闭协议（如文档编辑器拒绝放弃草稿）→ 不销毁、保留登记，`close_all()` 返回 False，`reload_all()` 据此中止本次重载；
  - `docs.py` 在 `_closing_all` 期间直接拒绝关闭，不弹模态（模态会卡住 Reload）。
- **`_closing` 必须活过 Reload**：模块会被 Reload 重执行，用 `try: _closing / except NameError: _closing = set()` 守卫，重载后沿用旧集合。所有模块级「运行中对象登记表」同款守卫（`automation._LIVE_ENGINES`、`videoseq._LIVE_WORKERS`、`hdrlight._LIVE_THREADS`、package `_LIVE_WORKERS`）。
- Python Panel（Automation、Home）由 pane 托管，**不得注册进 window_manager**；其生命周期兜底走 `destroyed` 信号（pane 子部件收不到 closeEvent）。嵌入页面的双入口约定见 [home.md](home.md)。

## 任务栏常驻（taskbar）

独立工具窗口构造时调用 `taskbar.apply_appwindow_flags(self)`：Win32 `GetWindowLongW` 取原扩展样式再 OR `WS_EX_APPWINDOW`，保留其他样式位；失败 debug 日志。**不要**用进程级 `SetCurrentProcessExplicitAppUserModelID`——会连 Houdini 主窗的任务栏分组一起改。适用：Video to Sequence / HDR Library / Recipe Library / Package Project。

## 对话框（dialogs）

全仓弹窗统一走 `houtools.ui.dialogs`：

- `localize_buttons(dialog)`：把 `QDialogButtonBox` 标准按钮改中文（确认/取消/关闭）；Qt 按钮文字跟平台主题走，英文系统默认英文，必须实例化对话框调用——`QInputDialog.getText` / `QMessageBox.question` 等静态便利函数拿不到内部按钮。
- `warn()` / `info()` / `question()`：中文化版 QMessageBox；`choice(parent, title, text, buttons, primary=None)`：N 按钮模态，Esc/关窗映射末项，`primary` 指定下标标主按钮；`prompt_text()`：自建 QInputDialog 实例 + 中文按钮。
- **品牌主题**：`_apply_theme` 设 `qss.dialog_qss()`（与 htWindow 同一张 token 表）；parent 为 Houdini 主窗口/None 的独立弹窗也显式上主题。
- **`htRole` 必须先于 `setStyleSheet` 设置**：QSS 属性选择器在 polish 时解析并缓存，反序会永远落回基础灰底（离屏探针实测：正序 ACCENT_FILL 深砖，反序 INK_850 灰）。需要事后补救时 `style().unpolish/polish` 强制重算。
- 确认类主按钮同时设 `Qt.NoFocus`：QMessageBox 默认按钮生而持焦点，`:focus` 的 2px FOCUS_RING 会常亮，静息态读成「一直被激活」。Enter 走 default button、Esc 走 RejectRole，键盘语义不受影响。
- 弹窗整树 `fonts.apply`：弹窗不在工具窗口子树内，不刷就是 Houdini 应用级 SideFX 字体，品牌脸与加粗全无。
- `QColorDialog` 需 `DontUseNativeDialog` 才能改按钮/内部文案；自定义按钮走 `findChild(QDialogButtonBox).addButton(widget, ActionRole)`（QColorDialog 没有 addButton API）。
- 所有 `exec()` 完的对话框必须 `deleteLater()`；有 parent 的 QDialog 局部变量出作用域不会析构，会往面板挂隐藏对话框。

## H21 包装类型粘连（qtcompat）

H21 自带 PySide6 6.5 的 shiboken 按「首次包装时请求的类型」缓存 C++ 指针的 Python 包装：`QHeaderView*` 若先被包成 `QAbstractScrollArea`，之后 `horizontalHeader()` 一直返回旧包装，派生 API 全不可见（`setSectionResizeMode` AttributeError）。H22 的 6.8 按真实类型解析，不复现。

- 取派生 API 前用 `qtcompat.rewrap(obj, py_type)`：按 `shiboken6.getCppPointer` 重包，已是目标类型则短路，失败告警后返回原对象。
- 适用点：表格 `horizontalHeader()`（package/recipelib/settings 等）、对话框标准按钮 `QDialogButtonBox.button()`（`dialogs._rewrap` 委托共享层）。
- 包窗口类用法用 `hasattr` 能力探测守卫，最坏只少几列自适应策略，窗口仍可打开。
- 版本差异一律在真身里用能力探测消化，禁止往 `python3.11libs` 壳目录复制业务代码。

## 测试入口

- `tests/smoke_test.py`：窗口实例化与 `window_manager` 登记 / 延迟关闭协议 / `close_all` 拒绝中止 / 对话框主题与 `htRole` 顺序（离屏取主色）/ `qtcompat` 降级包装重包。
- `tests/test_fonts.py`：弹窗/动态子控件字体 stamping。
