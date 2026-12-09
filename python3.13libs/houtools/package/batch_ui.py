"""批量工程打包面板（设计文档 §10）。

批量面板**保持简洁**：只管理资产方案、工程来源/队列、任务状态与开始操作。
复杂筛选在独立配置窗口（``discovery_ui``）完成。

**批量开始前只展示工程文件信息**——每个工程的扫描数/纳入数/复制数在打开
前恒为「—」，不展示未经真实扫描产生的依赖数量或容量。

样式走 ``ui/theme.py`` token + ``ui/qss.py``，不写裸 hex。
"""

from __future__ import annotations

import os
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from houtools.core.log import get_logger
from houtools.package import batch as _batch
from houtools.package import profile as _profile
from houtools.ui import components, dialogs, fonts, notify, qss

log = get_logger("package.batch_ui")

TOOL_ID = "package_batch"


def _find_hython():
    """定位 hython 可执行文件（``$HFS/bin/hython.exe``）。"""
    hfs = os.environ.get("HFS") or ""
    candidates = []
    if hfs:
        candidates.append(os.path.join(hfs, "bin", "hython.exe"))
    for base in (r"C:\Program Files\Side Effects Software",
                 r"D:\Program Files\Side Effects Software"):
        if os.path.isdir(base):
            try:
                names = sorted(os.listdir(base), reverse=True)
            except OSError:
                continue
            for name in names:
                if name.startswith("Houdini "):
                    candidates.append(
                        os.path.join(base, name, "bin", "hython.exe"))
    for path in candidates:
        if os.path.isfile(path):
            return path
    return ""


class BatchWindow(QWidget):
    """批量工程打包主面板。"""

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Window)
        self.setObjectName("htWindow")
        components.apply_window_surface(self, qss_builder=qss.window_qss)
        fonts.apply(self)
        self.setWindowTitle("批量工程打包")
        self.setMinimumSize(980, 640)
        self.resize(1180, 780)

        self._hips = []
        self._jobs = []
        self._stop_event = None
        self._running = False
        self._result = None
        self._build_ui()

    # ------------------------------------------------------------------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        title = QLabel("批量工程打包")
        title.setObjectName("htDialogTitle")
        root.addWidget(title)

        hint = QLabel(
            "批量面板只管理工程队列和打包方案；复杂筛选在独立配置窗口完成。"
            "每个 HIP 打开后才扫描其真实依赖。")
        hint.setObjectName("htHint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        # 方案与来源
        top = QFrame()
        top.setObjectName("htCard")
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(12, 10, 12, 10)
        top_layout.setSpacing(8)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("资产打包方案"))
        self._profile_combo = QComboBox()
        self._profile_combo.setMinimumWidth(220)
        row.addWidget(self._profile_combo)
        row.addSpacing(16)
        row.addWidget(QLabel("输出目录"))
        self._output_edit = QLineEdit()
        self._output_edit.setPlaceholderText("批量产物根目录（每个工程独立子目录）")
        row.addWidget(self._output_edit, 1)
        browse = QPushButton("浏览…")
        browse.clicked.connect(self._on_browse_output)
        row.addWidget(browse)
        top_layout.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("包名"))
        self._pkg_edit = QLineEdit("ht_package")
        self._pkg_edit.setFixedWidth(160)
        row2.addWidget(self._pkg_edit)
        row2.addWidget(QLabel("hython"))
        self._hython_edit = QLineEdit(_find_hython())
        self._hython_edit.setPlaceholderText("hython.exe 绝对路径")
        row2.addWidget(self._hython_edit, 1)
        top_layout.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(8)
        discover = QPushButton("工程筛选…")
        discover.setToolTip("打开工程筛选配置窗口，扫描真实文件系统发现 HIP")
        discover.clicked.connect(self._on_open_discovery)
        row3.addWidget(discover)
        add_hip = QPushButton("＋ 添加 HIP 工程")
        add_hip.clicked.connect(self._on_add_hips)
        row3.addWidget(add_hip)
        clear = QPushButton("清空队列")
        clear.clicked.connect(self._on_clear)
        row3.addWidget(clear)
        row3.addStretch()
        self._count_label = QLabel("")
        self._count_label.setObjectName("htHint")
        row3.addWidget(self._count_label)
        top_layout.addLayout(row3)
        root.addWidget(top)

        # 队列
        self._table = QTableWidget(0, 6, self)
        self._table.setHorizontalHeaderLabels(
            ["工程文件", "输出位置", "阶段", "扫描 / 判定 / 打包结果",
             "任务状态", "操作"])
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QTableWidget.NoEditTriggers)
        header = self._table.horizontalHeader()
        header.setStretchLastSection(True)
        root.addWidget(self._table, 1)

        # 日志
        log_row = QHBoxLayout()
        log_row.addWidget(QLabel("当前工程日志"))
        log_row.addStretch()
        root.addLayout(log_row)
        self._log_view = QPlainTextEdit()
        self._log_view.setObjectName("htMono")
        self._log_view.setReadOnly(True)
        self._log_view.setMaximumHeight(140)
        self._log_view.setPlaceholderText("批量开始后在这里显示逐工程进度")
        root.addWidget(self._log_view)

        # 底部
        bottom = QHBoxLayout()
        self._status = QLabel("")
        self._status.setObjectName("htHint")
        bottom.addWidget(self._status)
        bottom.addStretch()
        self._stop_btn = QPushButton("停止队列")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self._on_stop)
        bottom.addWidget(self._stop_btn)
        self._start_btn = components.PrimaryButton("开始批量打包")
        self._start_btn.clicked.connect(self._on_start)
        bottom.addWidget(self._start_btn)
        root.addLayout(bottom)

        note = QLabel(
            "固定执行机制：逐个打开工程 → 扫描真实依赖 → 应用资产方案 → "
            "打包并记录报告。失败工程按队列策略记录并继续后续工程；"
            "已完成工程不会因单项失败而回滚。")
        note.setObjectName("htHint")
        note.setWordWrap(True)
        root.addWidget(note)

        self._reload_profiles()
        self._update_count()

    # ------------------------------------------------------------------
    def _reload_profiles(self, select_path=""):
        self._profile_combo.blockSignals(True)
        self._profile_combo.clear()
        self._profile_combo.addItem("（不套方案）", "")
        target = 0
        for item in _profile.list_profiles():
            self._profile_combo.addItem(item["name"], item["path"])
            if select_path and item["path"] == select_path:
                target = self._profile_combo.count() - 1
        self._profile_combo.setCurrentIndex(target)
        self._profile_combo.blockSignals(False)

    def _update_count(self):
        self._count_label.setText("待打包 {} 个工程".format(len(self._hips)))
        self._start_btn.setEnabled(bool(self._hips) and not self._running)

    def _on_browse_output(self):
        directory = QFileDialog.getExistingDirectory(self, "选择批量产物根目录")
        if directory:
            self._output_edit.setText(directory)

    def _on_open_discovery(self):
        from houtools.package.discovery_ui import (
            DiscoveryConfigWindow, DiscoveryResultWindow)
        from houtools.ui import window_manager

        def _factory():
            def _on_scanned(config, result):
                window_manager.open_window(
                    "package_discovery_result",
                    lambda: DiscoveryResultWindow(
                        config, result, on_queued=self.add_hips))
            return DiscoveryConfigWindow(on_scanned=_on_scanned)

        window_manager.open_window("package_discovery", _factory)

    def _on_add_hips(self):
        paths, _filter = QFileDialog.getOpenFileNames(
            self, "选择 HIP 工程", "",
            "Houdini 工程 (*.hip *.hiplc *.hipnc)")
        if paths:
            self.add_hips(paths)

    def add_hips(self, paths, _config=None):
        """加入队列（去重）。工程发现结果与手动添加走同一入口。"""
        seen = {os.path.normcase(os.path.normpath(p)) for p in self._hips}
        added = 0
        for path in paths:
            norm = os.path.normcase(os.path.normpath(path))
            if norm in seen:
                continue
            seen.add(norm)
            self._hips.append(path)
            added += 1
        if added:
            self._fill_table()
            self._update_count()
        return added

    def _on_clear(self):
        if self._running:
            return
        self._hips = []
        self._jobs = []
        self._result = None
        self._fill_table()
        self._update_count()
        self._log_view.clear()

    def _fill_table(self):
        self._table.setRowCount(len(self._hips))
        for row, path in enumerate(self._hips):
            self._table.setItem(row, 0, QTableWidgetItem(
                os.path.basename(path)))
            self._table.setItem(row, 1, QTableWidgetItem("—"))
            self._table.setItem(row, 2, QTableWidgetItem("等待处理"))
            self._table.setItem(row, 3, QTableWidgetItem(
                "尚未打开，不存在扫描结果"))
            self._table.setItem(row, 4, QTableWidgetItem("等待打包"))
            remove = QPushButton("移除")
            remove.clicked.connect(
                lambda _checked=False, r=row: self._on_remove(r))
            self._table.setCellWidget(row, 5, remove)

    def _on_remove(self, row):
        if self._running or row >= len(self._hips):
            return
        self._hips.pop(row)
        self._fill_table()
        self._update_count()

    # ------------------------------------------------------------------
    def _on_start(self):
        if self._running or not self._hips:
            return
        output = self._output_edit.text().strip()
        if not output or not os.path.isdir(output):
            dialogs.warn(self, "批量工程打包",
                         "请选择已存在的批量产物根目录。")
            return
        hython = self._hython_edit.text().strip()
        if not hython or not os.path.isfile(hython):
            dialogs.warn(self, "批量工程打包",
                         "找不到 hython.exe，请检查路径。")
            return
        profile_path = self._profile_combo.currentData() or ""
        if not profile_path:
            dialogs.warn(self, "批量工程打包",
                         "批量模式必须选择一个资产打包方案"
                         "（无人值守不能靠手动勾选）。")
            return

        self._running = True
        self._stop_event = threading.Event()
        self._start_btn.setEnabled(False)
        self._stop_btn.setEnabled(True)
        self._status.setText("正在启动 hython…")
        self._log_view.clear()

        self._jobs = [_batch.Job(hip_path=p, index=i)
                      for i, p in enumerate(self._hips)]
        self._result = None

        def _worker():
            try:
                result = _batch.run_batch(
                    self._hips, profile_path, output, hython,
                    package_name=self._pkg_edit.text().strip()
                    or "ht_package",
                    on_progress=lambda jobs, data: self._poll_queue.put(
                        ("progress", data)),
                    stop_event=self._stop_event)
                self._poll_queue.put(("done", result))
            except Exception as exc:      # 兜底：线程里绝不让异常逃逸
                log.debug("批量线程异常: %s", exc)
                self._poll_queue.put(("error", str(exc)))

        import queue
        self._poll_queue = queue.Queue()
        self._thread = threading.Thread(target=_worker, daemon=True)
        self._thread.start()
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._drain_queue)
        self._timer.start()

    def _drain_queue(self):
        import queue
        while True:
            try:
                kind, payload = self._poll_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                self._on_progress(payload)
            elif kind == "done":
                self._on_done(payload)
                return
            else:
                self._on_error(payload)
                return

    def _on_progress(self, data):
        index = data.get("index")
        if not isinstance(index, int) or not 0 <= index < len(self._jobs):
            return
        job = self._jobs[index]
        _batch.apply_progress(self._jobs, data)
        row = index
        self._table.setItem(row, 2, QTableWidgetItem(
            data.get("stage") or _batch.STATE_LABELS.get(job.state, "")))
        if job.scanned >= 0:
            text = "扫描 {} · 纳入 {} · 复制 {}".format(
                job.scanned, max(job.included, 0), max(job.copied, 0))
        else:
            text = "尚未打开，不存在扫描结果"
        self._table.setItem(row, 3, QTableWidgetItem(text))
        self._table.setItem(row, 4, QTableWidgetItem(
            _batch.STATE_LABELS.get(job.state, job.state)))
        stage = data.get("stage") or ""
        detail = data.get("detail") or ""
        self._log("[{}] {} {}{}".format(
            index + 1, os.path.basename(job.hip_path), stage,
            " · " + detail if detail else ""))

    def _log(self, text):
        self._log_view.appendPlainText(text)

    def _on_done(self, result):
        self._finish()
        self._result = result
        self._status.setText(result.summary())
        self._log("—— 批量结束：{}（耗时 {:.1f}s）".format(
            result.summary(), result.elapsed))
        if result.error:
            self._log("[失败] 进程错误：{}".format(result.error))
        report = _batch.build_batch_report(result)
        path = os.path.join(
            self._output_edit.text().strip(), "_batch_runs",
            "batch_report.txt")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(report)
            self._log("[信息] 批量报告：{}".format(path))
        except OSError as exc:
            self._log("[失败] 写批量报告失败：{}".format(exc))
        if result.error:
            notify.error("批量打包失败：{}".format(result.error))
        else:
            notify.success("批量打包完成：{}".format(result.summary()))

    def _on_error(self, message):
        self._finish()
        self._status.setText("批量异常终止")
        self._log("[失败] {}".format(message))
        notify.error("批量打包异常：{}".format(message))

    def _finish(self):
        self._running = False
        if getattr(self, "_timer", None) is not None:
            self._timer.stop()
        self._stop_btn.setEnabled(False)
        self._update_count()

    def _on_stop(self):
        if self._stop_event is not None:
            self._stop_event.set()
            self._status.setText("正在停止队列…")
            self._log("[信息] 已请求停止：当前工程完成后终止子进程。")

    def is_close_deferred(self):
        """延迟关闭协议：批量运行中关窗先请求停止。"""
        return self._running

    def closeEvent(self, event):
        if self._running and self._stop_event is not None:
            self._stop_event.set()
            event.ignore()
            self.hide()
            return
        super().closeEvent(event)


def create_page_widget(parent=None):
    """window_manager 工厂用。"""
    return BatchWindow(parent=parent)
