# 热加载（houtools/dev）— 机制与边界

适用：`python3.13libs/houtools/dev/reloader.py`、`dev/dispatcher.py`、`dev/__init__.py`，以及三份菜单里调用 `Reload Modules (Dev)` 的条目。这是开发期功能，不进入发行版使用路径。

## 重载顺序与失败处理

- `reload_all()` 按 **`sys.modules` 插入序**执行 `importlib.reload`。插入序即依赖序：被 import 的模块先注册，重载时先刷新依赖，再刷新使用方。
- 跳过 `houtools.dev` 及 `houtools.dev.*`：重载框架自身永不参与重载，改它必须重启 Houdini。
- 单个模块重载失败不阻塞其余模块；失败模块从 `sys.modules` 弹出，下一次 Reload 或下一次菜单点击重新从磁盘导入。
- 重载前先 `window_manager.close_all()`；有窗口拒绝关闭且未声明延迟关闭协议时整体中止，避免旧窗口持旧类引用、新窗口跑新代码的双版本并存（详见 [ui-windows.md](ui-windows.md)）。
- 重载末尾重放外观主题（`appearance.ensure_applied()`）：`theme.py` 被 `reload` 重执行后 `TOKENS` 回到源码默认，不重放会让已设置主题丢失。

## 发行版闸门

`_is_dev_install()` 任一成立即允许 Reload：

- 插件根目录存在 `.git`（git 工作树；发行 zip 的打包白名单不包含 `.git`）；
- 环境变量 `HOUTOOLS_DEV` 为真值：`1` / `true` / `on` / `yes`，大小写不敏感。

`HOUTOOLS_DEV` 的**唯一设置入口是用户配置目录的 `houdini.env`**（`Documents/houdiniXX.X/houdini.env`，每用户文件，仅启动时读取，改后重启 Houdini）。不支持 Windows 用户环境变量；禁止写进随包分发的 `HouTools.json` env 块（否则所有用户都被判定为开发环境，闸门失效）。项目根目录的 `.env` 不会被 Houdini 读取；插件级变量应使用 Houdini Package `.json` 的 `env` 块。三者不要混用。

非开发环境点击 Reload 只弹提示、不关闭任何窗口——闸门判定在 `_close_windows()` 之前，发行版点击零副作用。

## 反馈通道

- 成功 / 跳过 / 取消 / 失败摘要一律走左下角 toast（`dev.status` → `ui.notify`），不在控制台打印汇总。
- 显示时长：成功 `_TOAST_MS_OK=3000`，失败/取消 `_TOAST_MS_FAIL=5000`（`notify.show` 的 `duration` 总时长参数）。首版 5s/8s 过长，已收紧。
- 唯一保留的控制台输出是**单模块重载失败的 `log.error` 带栈**：toast 只有一行摘要，控制台栈是唯一诊断现场。
- `dev.status` 通过 `import_module` 委托到当前 `houtools.ui.notify`，并透传 `duration`（None 走等级默认），避免 dev 持旧 notify 类引用。

## 开发期已知边界

- **Automation 引擎运行中 Reload**：剩余任务会被误判为未知任务类型（日志可见，重跑即可恢复）。引擎对主线程调用是无超时等待、取消只在任务边界，卡死状态下「禁止运行中 Reload」的守卫会把排障手段一起堵死，因此不加守卫，由开发者自行在引擎空闲时 Reload。
- 已打开的 Python Panel 不随 Reload 重建（避免丢弃未保存的编辑），由面板自带刷新按钮重建界面。
- 模块级「运行中对象登记表」必须用 `try: _X / except NameError: _X = ...` 守卫活过 Reload；否则模块体重跑会把绑定换成新空容器，旧容器失去唯一外部根，运行中的 QThread 可能被 GC 析构（Qt6 qFatal）。参见 `window_manager._closing`、`automation._LIVE_ENGINES`、`videoseq._LIVE_WORKERS`、`hdrlight._LIVE_THREADS`。

## 菜单入口分发

`dispatcher.run(tool_id)`：

```python
importlib.import_module("houtools.tools." + tool_id).run()
```

菜单 `scriptCode` 只写两行分发器（import dispatcher + 调 `run`），业务逻辑一律在 `houtools/tools/` 与模块内；工具代码迭代走 Reload，菜单结构改动需重启 Houdini。

## 测试

- `tests/smoke_test.py`：全包导入、`reload_all()`、发行版闸门、窗口关闭协议、菜单 XML 分发器结构。
- 改 `houtools/dev` 本身无法热加载，改完必须重启会话验证。
