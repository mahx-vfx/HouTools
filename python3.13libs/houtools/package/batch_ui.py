"""批量工程打包面板（设计文档 §10，SVG05/06）。

批量面板**保持简洁**：只管理打包方案、工程来源/队列、任务状态与开始操作。
复杂筛选在独立配置窗口（``discovery_ui``）完成。

- 队列表带**选择列**（默认全选，勾选决定本次批量提交哪些工程）+ 工程来源
  下拉（按来源过滤）+ 搜索框（只过滤显示，不改勾选集合）。
- 执行进度块（SVG06）：整体进度条 + 「第 i / N 个工程」+ 状态计数。
- **暂停队列**：工程边界暂停——``batch_worker`` 在每个 HIP 之间轮询
  ``run_dir/pause.flag``，GUI 只写/删标志文件，不打断正在跑的工程
  （协作式，与取消同边界）。

**批量开始前只展示工程文件信息**——每个工程的扫描数/纳入数/复制数在打开
前恒为「尚未打开，不存在扫描结果」，不展示未经真实扫描产生的依赖数量或
容量。

样式走 ``ui/theme.py`` token + ``ui/qss.py``，不写裸 hex。
"""

from __future__ import annotations

import os
import queue
import json
import threading
import time

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QProgressBar, QTableWidget,
    QTableWidgetItem, QToolTip, QVBoxLayout, QWidget,
)

from houtools.core.constants import SETTINGS_DIR
from houtools.core.log import get_logger
from houtools.package import batch as _batch
from houtools.package import profile as _profile
from houtools.ui import components, dialogs, fonts, icons, notify, qss, qtcompat

log = get_logger("package.batch_ui")

TOOL_ID = "package_batch"

SOURCE_MANUAL = "手动添加"
SOURCE_DISCOVERY = "工程筛选结果"


def _find_hython():
    """当前会话自带的 hython（``$HFS/bin/hython.exe``）；拿不到返回空串。

    不扫盘兜底（2026-12-12 用户拍板）：隐式猜版本不可控，跨版本打包
    交给 Automation_Config.json 的 apps 配置显式选择；$HFS 拿不到时
    下拉只剩 Automation 项，缺失由警示框标出。
    """
    hfs = os.environ.get("HFS") or ""
    if not hfs:
        return ""
    path = os.path.join(hfs, "bin", "hython.exe")
    return path if os.path.isfile(path) else ""


def _make_icon_button(rel_name, tooltip, fallback_text):
    """22×22 无边框图标按钮（视频转序列编码器 ⓘ 同款，Automation 同源）。

    图标经 icons.svg_icon 离屏渲染；QtSvg 缺失/渲染失败回退文字
    （仅极端环境，正常环境都有 QtSvg）。
    """
    btn = QPushButton()
    btn.setObjectName("iconBtn")
    btn.setFixedSize(22, 22)
    btn.setToolTip(tooltip)
    icon = icons.svg_icon(rel_name)
    if icon is not None:
        btn.setIcon(icon)
        btn.setIconSize(QSize(16, 16))
    else:
        btn.setText(fallback_text)
    btn.setStyleSheet(
        "QPushButton { border: none; padding: 0px; background: transparent; }"
        "QPushButton:hover { background: rgba(255,255,255,0.15); "
        "border-radius: 3px; }"
    )
    return btn


AUTOMATION_CONFIG_FILE = "Automation_Config.json"


def _automation_hythons():
    """Automation_Config.json 的 apps 键 → ``[(id, hython 路径)]``。

    apps 的 exe 指向 ``<安装>/bin/`` 下的启动器（houdini*.exe），hython 在
    **同目录**。只收文件名 houdini* 开头的应用（自动化里其他软件不适用）；
    配置缺失 / 损坏 / 键位不对 → 空列表（用户可能没配过，静默降级，下拉
    只剩 $HFS 项）。直读 JSON 不 import automation 模块——避免 reload
    依赖序把 automation 排到 package 之前。
    """
    path = os.path.join(str(SETTINGS_DIR), AUTOMATION_CONFIG_FILE)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        log.debug("读 Automation 配置失败（忽略，只剩 $HFS 项）: %s", exc)
        return []
    apps = data.get("apps") if isinstance(data, dict) else None
    out = []
    for app in apps or []:
        if not isinstance(app, dict):
            continue
        exe = str(app.get("exe") or "").strip()
        app_id = str(app.get("id") or "").strip()
        if not exe or not app_id:
            continue
        if not os.path.basename(exe.replace("\\", "/")).lower() \
                .startswith("houdini"):
            continue                      # 非 Houdini 应用（其他软件）
        out.append((app_id, os.path.join(os.path.dirname(exe), "hython.exe")))
    return out


class _HythonCombo(QComboBox):
    """hython 下拉：弹开时重扫候选（同 _ProfileCombo 的弹开重枚举模式）。

    Automation_Config.json 可能被随时编辑，窗口常驻单例不能只靠构建期
    填充一次。
    """

    def __init__(self, refresh, parent=None):
        super().__init__(parent)
        self._refresh = refresh

    def showPopup(self):
        self._refresh()
        super().showPopup()


def _build_qss():
    """窗口 QSS = 基础表 + 配置面板公共片段 + 表格强化 + hython 警示框。"""
    extra = qss.panel_qss() + qss.render("""
QTableWidget {
    background-color: {FIELD};
    alternate-background-color: {INK_900};
    color: {TEXT_2};
    gridline-color: {LINE};
    border: 1px solid {LINE};
    border-radius: 8px;
    selection-background-color: {ACCENT_SOFT};
    selection-color: {TEXT};
}
QHeaderView::section {
    background-color: {INK_850};
    color: {TEXT_3};
    border: none;
    border-right: 1px solid {LINE};
    border-bottom: 1px solid {LINE};
    padding: 5px 8px;
}
QTableCornerButton::section {
    background-color: {INK_850};
    border: none;
}
""")
    return qss.window_qss(extra + qss.field_invalid_qss("pkgHythonCombo"))


class BatchWindow(components.BlankClickFocusMixin, QWidget):
    """批量工程打包主面板。"""

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Window)
        self.setObjectName("htWindow")
        components.apply_window_surface(self, qss_builder=_build_qss)
        # apply_window_surface 只登记重刷不应用初始 QSS（见其 docstring），
        # 构造时必须自己应用一次——漏了只剩 palette 暗底，控件全是默认色。
        self.setStyleSheet(_build_qss())
        fonts.apply(self)
        # 首开不落焦点到控件（与主窗口 2026-12-07 策略同源）：窗口自己
        # 持焦，激活时不抓 tab 序首控件，避免控件带着蓝焦点环亮相。
        self.setFocus()
        self.setWindowTitle("批量工程打包")
        self.setMinimumSize(1040, 640)
        self.resize(1280, 780)

        self._hips = []
        self._sources = []           # 每个工程的来源（与 _hips 对齐）
        self._selected = set()       # 勾选的 hip 索引（默认全选）
        self._jobs = []              # 本次提交的 Job（与 _active_rows 对齐）
        self._active_rows = []       # 提交顺序 → hip 索引
        self._result = None
        self._running = False
        self._stop_event = None
        self._run_dir = ""
        self._pause_flag = ""
        self._filling = False
        self._build_ui()

    # ------------------------------------------------------------------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        title = QLabel("批量工程打包")
        title.setObjectName("htDialogTitle")
        root.addWidget(title)
        hint = QLabel(
            "批量面板只管理工程队列和打包方案；复杂筛选在独立配置窗口完成。"
            "每个 HIP 打开后才扫描其真实依赖。")
        hint.setObjectName("htHint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        # 方案与来源（SVG05）
        top = QFrame()
        top.setObjectName("htCard")
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(12, 10, 12, 10)
        top_layout.setSpacing(8)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("打包方案"))
        self._profile_combo = QComboBox()
        self._profile_combo.setMinimumWidth(200)
        row.addWidget(self._profile_combo)
        row.addSpacing(8)
        row.addWidget(QLabel("工程来源"))
        self._source_combo = QComboBox()
        self._source_combo.setMinimumWidth(200)
        self._source_combo.currentIndexChanged.connect(self._apply_filter)
        row.addWidget(self._source_combo)
        row.addStretch(1)
        discover = QPushButton("工程筛选…")
        discover.setToolTip("打开工程筛选配置窗口，扫描真实文件系统发现 HIP")
        discover.clicked.connect(self._on_open_discovery)
        row.addWidget(discover)
        add_hip = QPushButton("＋ 添加 HIP 工程")
        add_hip.clicked.connect(self._on_add_hips)
        row.addWidget(add_hip)
        clear = QPushButton("清空队列")
        clear.clicked.connect(self._on_clear)
        row.addWidget(clear)
        top_layout.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("输出目录"))
        self._output_edit = QLineEdit()
        self._output_edit.setPlaceholderText("批量产物根目录（每个工程独立子目录）")
        row2.addWidget(self._output_edit, 2)
        browse = QPushButton("浏览…")
        browse.clicked.connect(self._on_browse_output)
        row2.addWidget(browse)
        row2.addWidget(QLabel("包名"))
        self._pkg_edit = QLineEdit("HT_PackBatch")
        self._pkg_edit.setFixedWidth(120)
        row2.addWidget(self._pkg_edit)
        row2.addWidget(QLabel("hython"))
        # hython 下拉（2026-12-12 用户拍板，原单行输入框）：首项 = 当前
        # Houdini（$HFS → 扫盘兜底），其余来自 Automation_Config.json 的
        # apps 键（应用同目录 hython.exe）。弹开重扫、换选即检存在性，
        # 缺失按字段级警示标（与 Automation 路径校验同表现）。
        self._hython_combo = _HythonCombo(self._refresh_hython_items)
        self._hython_combo.setObjectName("pkgHythonCombo")
        self._hython_combo.setToolTip(
            "批量用的无头 Houdini 解释器。\n"
            "首项「当前 Houdini（$HFS）」自动取当前会话自带版本；其余项来自\n"
            "{} 的 apps 键（应用同目录的 hython.exe），弹开下拉重新扫描；\n"
            "选中项文件缺失会以警示框标出。".format(
                os.path.join(str(SETTINGS_DIR), AUTOMATION_CONFIG_FILE)))
        self._hython_combo.currentIndexChanged.connect(self._validate_hython)
        self._hython_combo.setFixedWidth(220)   # 候选都是短 ID，不占满行
        row2.addWidget(self._hython_combo)
        # ⓘ 信息按钮（视频转序列编码器旁同款）：悬停 tooltip / 点击强弹，
        # 显示当前选用的 hython 路径与存在状态，随换选/重扫刷新
        self._hython_info_btn = _make_icon_button("info.svg", "", "i")
        self._hython_info_btn.clicked.connect(self._show_hython_info)
        row2.addWidget(self._hython_info_btn)
        self._refresh_hython_items()   # 初次填充 + 存在性校验 + 信息刷新
        top_layout.addLayout(row2)
        root.addWidget(top)

        # 队列头：标题 + 计数 + 搜索
        queue_head = QHBoxLayout()
        queue_head.setSpacing(8)
        queue_head.addWidget(components.SectionHeader("待打包工程"))
        self._total_hint = QLabel("")
        self._total_hint.setObjectName("htHint")
        queue_head.addWidget(self._total_hint)
        queue_head.addStretch(1)
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索工程名称")
        self._search.setClearButtonEnabled(True)
        self._search.setFixedWidth(220)
        self._search.textChanged.connect(self._apply_filter)
        queue_head.addWidget(self._search)
        root.addLayout(queue_head)

        # 队列表（选择 | 工程文件 | 输出位置 | 阶段 | 结果 | 任务状态 | 操作）
        self._table = QTableWidget(0, 7, self)
        self._table.setHorizontalHeaderLabels(
            ["选择", "工程文件", "输出位置", "阶段",
             "扫描 / 判定 / 打包结果", "任务状态", "操作"])
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QTableWidget.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.itemChanged.connect(self._on_item_changed)
        # H21 / PySide6 6.5 表头指针可能粘连成祖先类包装（见 ui/qtcompat）：
        # 取派生 API 前按 C++ 指针重包；失败只少列宽策略，窗口仍要能打开。
        header = qtcompat.rewrap(self._table.horizontalHeader(), QHeaderView)
        if hasattr(header, "setSectionResizeMode"):
            header.setSectionResizeMode(0, QHeaderView.Fixed)
            header.setSectionResizeMode(1, QHeaderView.Stretch)
            header.setSectionResizeMode(2, QHeaderView.Interactive)
            header.setSectionResizeMode(3, QHeaderView.Interactive)
            header.setSectionResizeMode(4, QHeaderView.Stretch)
            header.setSectionResizeMode(5, QHeaderView.Interactive)
            header.setSectionResizeMode(6, QHeaderView.Interactive)
        self._table.setColumnWidth(0, 46)
        self._table.setColumnWidth(2, 200)
        self._table.setColumnWidth(3, 110)
        self._table.setColumnWidth(4, 240)
        self._table.setColumnWidth(5, 90)
        self._table.setColumnWidth(6, 64)
        root.addWidget(self._table, 1)

        self._filter_hint = QLabel("")
        self._filter_hint.setObjectName("htHint")
        root.addWidget(self._filter_hint)

        # 执行进度（SVG06）
        progress_card = QFrame()
        progress_card.setObjectName("htCard")
        progress_layout = QVBoxLayout(progress_card)
        progress_layout.setContentsMargins(12, 10, 12, 10)
        progress_layout.setSpacing(6)
        prow = QHBoxLayout()
        prow.setSpacing(8)
        ptitle = QLabel("整体进度")
        ptitle.setObjectName("htCardTitle")
        prow.addWidget(ptitle)
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setFormat("")     # 百分比由右侧标签显示，不重复
        prow.addWidget(self._progress, 1)
        self._progress_pct = QLabel("0%")
        self._progress_pct.setObjectName("htHint")
        prow.addWidget(self._progress_pct)
        progress_layout.addLayout(prow)
        prow2 = QHBoxLayout()
        prow2.setSpacing(8)
        self._progress_pos = QLabel("第 0 / 0 个工程")
        self._progress_pos.setObjectName("htHint")
        prow2.addWidget(self._progress_pos)
        prow2.addStretch(1)
        self._progress_counts = QLabel(
            "已完成 0 · 正在处理 0 · 待处理 0 · 失败 0")
        self._progress_counts.setObjectName("htHint")
        prow2.addWidget(self._progress_counts)
        progress_layout.addLayout(prow2)
        root.addWidget(progress_card)

        # 日志头 + 失败详情 / 暂停
        log_head = QHBoxLayout()
        log_head.setSpacing(8)
        log_head.addWidget(components.SectionHeader("当前工程日志"))
        log_head.addStretch(1)
        self._fail_btn = QPushButton("查看失败详情")
        self._fail_btn.clicked.connect(self._on_fail_detail)
        log_head.addWidget(self._fail_btn)
        self._pause_btn = QPushButton("暂停队列")
        self._pause_btn.setEnabled(False)
        self._pause_btn.clicked.connect(self._on_pause)
        log_head.addWidget(self._pause_btn)
        root.addLayout(log_head)
        self._log_view = QPlainTextEdit()
        self._log_view.setObjectName("htMono")
        self._log_view.setReadOnly(True)
        self._log_view.setMaximumHeight(120)
        self._log_view.setPlaceholderText("批量开始后在这里显示逐工程进度")
        root.addWidget(self._log_view)

        # 底部
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        left_col = QVBoxLayout()
        left_col.setSpacing(0)
        self._sel_label = QLabel("已选择 0 个工程")
        self._sel_label.setObjectName("htHint")
        left_col.addWidget(self._sel_label)
        self._profile_echo = QLabel("")
        self._profile_echo.setObjectName("htHint")
        left_col.addWidget(self._profile_echo)
        bottom.addLayout(left_col, 1)
        self._status = QLabel("")
        self._status.setObjectName("htHint")
        bottom.addWidget(self._status)
        self._stop_btn = QPushButton("停止队列")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self._on_stop)
        bottom.addWidget(self._stop_btn)
        self._start_btn = components.PrimaryButton("开始批量打包")
        self._start_btn.clicked.connect(self._on_start)
        bottom.addWidget(self._start_btn)
        root.addLayout(bottom)

        note = QLabel(
            "固定执行机制：逐个打开工程 → 扫描真实依赖 → 应用打包方案 → "
            "打包并记录报告。失败工程按队列策略记录并继续后续工程；"
            "已完成工程不会因单项失败而回滚。")
        note.setObjectName("htHint")
        note.setWordWrap(True)
        root.addWidget(note)

        self._reload_profiles()
        self._refresh_sources()
        self._update_counts()

    # ------------------------------------------------------------------
    def _reload_profiles(self, select_path=""):
        self._profile_combo.blockSignals(True)
        self._profile_combo.clear()
        # 首项 = 内置「全部打包」（2026-12-12 用户拍板）：批量无人值守必须
        # 有方案替人决定，占位项「（不套方案）」已移除；哨兵路径不落盘，
        # 由 batch.py / batch_worker 识别。
        self._profile_combo.addItem(_profile.ALL_PACK_NAME,
                                    _profile.ALL_PACK_SENTINEL)
        target = 0
        for item in _profile.list_profiles():
            self._profile_combo.addItem(item["name"], item["path"])
            if select_path and item["path"] == select_path:
                target = self._profile_combo.count() - 1
        self._profile_combo.setCurrentIndex(target)
        self._profile_combo.blockSignals(False)
        self._refresh_profile_echo()

    def _refresh_hython_items(self):
        """重扫 hython 候选：首项 $HFS 链，其余 Automation apps 同目录项。

        只重建条目、按路径保持当前选中（全程 blockSignals），重建后立即
        校验存在性——Automation_Config.json 随时可被编辑。
        """
        keep = self._hython_combo.currentData() or ""
        self._hython_combo.blockSignals(True)
        self._hython_combo.clear()
        self._hython_combo.addItem("当前 Houdini（$HFS）", _find_hython())
        for app_id, hython_path in _automation_hythons():
            if hython_path and self._hython_combo.findData(hython_path) < 0:
                self._hython_combo.addItem(app_id, hython_path)
        idx = self._hython_combo.findData(keep)
        self._hython_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._hython_combo.blockSignals(False)
        self._validate_hython()

    def _hython_info_text(self):
        """信息按钮 tooltip：当前选用的 hython 路径与存在状态。"""
        path = self._hython_combo.currentData() or ""
        if not path:
            return ("未找到 hython.exe：$HFS 不可用，且 "
                    "Automation_Config.json 未配置 Houdini 应用")
        state = "存在，可直接用于打包" if os.path.isfile(path) \
            else "不存在（该版本无法用于打包）"
        return "当前 hython：{}\n{}".format(path, state)

    def _show_hython_info(self):
        """点击同样弹出路径详情（悬停由 Qt 原生 tooltip 覆盖）。"""
        QToolTip.showText(
            self._hython_info_btn.mapToGlobal(
                self._hython_info_btn.rect().center()),
            self._hython_info_btn.toolTip(),
            self._hython_info_btn)

    def _validate_hython(self, *_args):
        """换选 / 重扫即检存在性：缺失按字段级警示标出（htInvalid）。

        与 Automation 路径校验同表现（set_field_invalid：2px 警示边 +
        悬停说明，恢复时还原基础 tooltip）。开始打包仍有 isfile 终检。
        """
        path = self._hython_combo.currentData() or ""
        missing = not path or not os.path.isfile(path)
        self._hython_info_btn.setToolTip(self._hython_info_text())
        components.set_field_invalid(
            self._hython_combo, missing,
            "" if not missing else
            "hython.exe 不存在：{}\n换选其他版本，或在 "
            "Automation_Config.json 里修正对应应用的路径".format(
                path or "（未找到任何 hython）"))

    def _refresh_profile_echo(self, *_args):
        name = self._profile_combo.currentText()
        self._profile_echo.setText(
            "打包方案：{}".format(name) if name else "")

    def _refresh_sources(self):
        """工程来源下拉（全部来源 + 按来源过滤，SVG05）。"""
        current = self._source_combo.currentData() or ""
        self._source_combo.blockSignals(True)
        self._source_combo.clear()
        self._source_combo.addItem("全部来源（{} 个工程）".format(
            len(self._hips)), "")
        counts = {}
        for source in self._sources:
            counts[source] = counts.get(source, 0) + 1
        for source in sorted(counts):
            self._source_combo.addItem(
                "{} · {} 个工程".format(source, counts[source]), source)
        index = self._source_combo.findData(current)
        self._source_combo.setCurrentIndex(max(index, 0))
        self._source_combo.blockSignals(False)

    def _update_counts(self):
        self._total_hint.setText("{} 个工程".format(len(self._hips)))
        self._sel_label.setText(
            "已选择 {} 个工程".format(len(self._selected)))
        self._start_btn.setEnabled(
            bool(self._hips) and bool(self._selected) and not self._running)

    def _apply_filter(self, *_args):
        """搜索 + 来源过滤：只隐藏显示行，不改勾选集合（SVG05「显示 N / M」）。"""
        needle = self._search.text().strip().lower()
        source_filter = self._source_combo.currentData() or ""
        visible = 0
        for row, path in enumerate(self._hips):
            match_text = os.path.basename(path).lower()
            match = needle in match_text or needle in path.lower()
            match_source = not source_filter or \
                (row < len(self._sources) and
                 self._sources[row] == source_filter)
            show = match and match_source
            self._table.setRowHidden(row, not show)
            if show:
                visible += 1
        self._filter_hint.setText("显示 {} / {} 个工程".format(
            visible, len(self._hips)))

    def _on_item_changed(self, item):
        if self._filling or item.column() != 0:
            return
        row = item.row()
        if item.checkState() == Qt.Checked:
            self._selected.add(row)
        else:
            self._selected.discard(row)
        self._update_counts()

    # ------------------------------------------------------------------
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
                        config, result,
                        on_queued=self._queue_from_discovery))
            return DiscoveryConfigWindow(on_scanned=_on_scanned)

        window_manager.open_window("package_discovery", _factory)

    def _on_add_hips(self):
        paths, _filter = QFileDialog.getOpenFileNames(
            self, "选择 HIP 工程", "",
            "Houdini 工程 (*.hip *.hiplc *.hipnc)")
        if paths:
            self.add_hips(paths)

    def add_hips(self, paths, _config=None, source=SOURCE_MANUAL):
        """加入队列（去重）。工程发现结果与手动添加走同一入口。"""
        seen = {os.path.normcase(os.path.normpath(p)) for p in self._hips}
        added = 0
        for path in paths:
            norm = os.path.normcase(os.path.normpath(path))
            if norm in seen:
                continue
            seen.add(norm)
            self._hips.append(path)
            self._sources.append(source)
            self._selected.add(len(self._hips) - 1)
            added += 1
        if added:
            self._fill_table()
            self._refresh_sources()
            self._update_counts()
        return added

    def _queue_from_discovery(self, paths, cfg):
        """工程筛选「加入批量队列」：入队并把批量面板弹到前台。

        结果窗口自关 + 规则窗口关闭由结果窗口负责（discovery_ui._on_queue）。
        """
        self.add_hips(paths, cfg, source=SOURCE_DISCOVERY)
        from houtools.ui import window_manager
        window_manager.open_window(TOOL_ID, lambda: self)

    def _on_clear(self):
        if self._running:
            return
        self._hips = []
        self._sources = []
        self._selected = set()
        self._jobs = []
        self._active_rows = []
        self._result = None
        self._fill_table()
        self._refresh_sources()
        self._update_counts()
        self._log_view.clear()

    def _fill_table(self):
        self._filling = True
        try:
            self._table.setRowCount(len(self._hips))
            for row, path in enumerate(self._hips):
                check = QTableWidgetItem("")
                check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                check.setCheckState(
                    Qt.Checked if row in self._selected else Qt.Unchecked)
                self._table.setItem(row, 0, check)
                self._table.setItem(row, 1, QTableWidgetItem(
                    os.path.basename(path)))
                self._table.setItem(row, 2, QTableWidgetItem("—"))
                self._table.setItem(row, 3, QTableWidgetItem("等待处理"))
                self._table.setItem(row, 4, QTableWidgetItem(
                    "尚未打开，不存在扫描结果"))
                self._table.setItem(row, 5, QTableWidgetItem("等待打包"))
                remove = QPushButton("移除")
                remove.clicked.connect(
                    lambda _checked=False, r=row: self._on_remove(r))
                self._table.setCellWidget(row, 6, remove)
        finally:
            self._filling = False
        self._apply_filter()

    def _on_remove(self, row):
        if self._running or row >= len(self._hips):
            return
        self._hips.pop(row)
        self._sources.pop(row)
        # 勾选集合按行号平移（row 之后各前移一位）
        self._selected = {index - 1 if index > row else index
                          for index in self._selected
                          if index != row}
        self._fill_table()
        self._refresh_sources()
        self._update_counts()

    # ------------------------------------------------------------------
    def _on_start(self):
        if self._running or not self._hips:
            return
        if not self._selected:
            dialogs.warn(self, "批量工程打包",
                         "请勾选要打包的工程（选择列）。")
            return
        output = self._output_edit.text().strip()
        if not output or not os.path.isdir(output):
            dialogs.warn(self, "批量工程打包",
                         "请选择已存在的批量产物根目录。")
            return
        hython = self._hython_combo.currentData() or ""
        if not hython or not os.path.isfile(hython):
            dialogs.warn(self, "批量工程打包",
                         "找不到 hython.exe，请检查路径。")
            return
        profile_path = self._profile_combo.currentData() or ""

        # 勾选子集按队列顺序提交；run_dir 由 GUI 预生成（暂停标志文件要落这里）
        self._active_rows = [row for row in sorted(self._selected)
                             if row < len(self._hips)]
        active_hips = [self._hips[row] for row in self._active_rows]
        self._run_dir = os.path.join(
            output, "_batch_runs", time.strftime("%Y%m%d_%H%M%S"))
        self._pause_flag = os.path.join(self._run_dir, "pause.flag")
        try:
            os.makedirs(self._run_dir, exist_ok=True)
        except OSError as exc:
            dialogs.warn(self, "批量工程打包",
                         "无法创建运行目录：{}".format(exc))
            return

        self._running = True
        self._stop_event = threading.Event()
        self._start_btn.setEnabled(False)
        self._stop_btn.setEnabled(True)
        self._pause_btn.setEnabled(True)
        self._status.setText("正在启动 hython…")
        self._log_view.clear()
        self._refresh_profile_echo()

        self._jobs = [_batch.Job(hip_path=path, index=i)
                      for i, path in enumerate(active_hips)]
        self._result = None
        self._refresh_progress()

        def _worker():
            try:
                result = _batch.run_batch(
                    active_hips, profile_path, output, hython,
                    package_name=self._pkg_edit.text().strip()
                    or "HT_PackBatch",
                    run_dir=self._run_dir,
                    on_progress=lambda jobs, data: self._poll_queue.put(
                        ("progress", data)),
                    stop_event=self._stop_event)
                self._poll_queue.put(("done", result))
            except Exception as exc:      # 兜底：线程里绝不让异常逃逸
                log.debug("批量线程异常: %s", exc)
                self._poll_queue.put(("error", str(exc)))

        self._poll_queue = queue.Queue()
        self._thread = threading.Thread(target=_worker, daemon=True)
        self._thread.start()
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._drain_queue)
        self._timer.start()

    def _drain_queue(self):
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
        row = self._active_rows[index] \
            if index < len(self._active_rows) else index
        stage = data.get("stage") or _batch.STATE_LABELS.get(job.state, "")
        self._table.setItem(row, 3, QTableWidgetItem(stage))
        if job.scanned >= 0:
            text = "扫描 {} · 纳入 {} · 复制 {}".format(
                job.scanned, max(job.included, 0), max(job.copied, 0))
        else:
            text = "尚未打开，不存在扫描结果"
        if job.error:
            text = job.error
        self._table.setItem(row, 4, QTableWidgetItem(text))
        self._table.setItem(row, 5, QTableWidgetItem(
            _batch.STATE_LABELS.get(job.state, job.state)))
        detail = data.get("detail") or ""
        self._log("[{}] {} {}{}".format(
            row + 1, os.path.basename(job.hip_path), stage,
            " · " + detail if detail else ""))
        self._refresh_progress()

    def _refresh_progress(self):
        total = len(self._jobs)
        counts = {"completed": 0, "active": 0, "pending": 0,
                  "failed": 0, "skipped": 0, "cancelled": 0}
        for job in self._jobs:
            if job.state == _batch.STATE_COMPLETED:
                counts["completed"] += 1
            elif job.state == _batch.STATE_FAILED:
                counts["failed"] += 1
            elif job.state == _batch.STATE_SKIPPED:
                counts["skipped"] += 1
            elif job.state == _batch.STATE_CANCELLED:
                counts["cancelled"] += 1
            elif job.finished:
                counts["skipped"] += 1
            elif job.state == _batch.STATE_PENDING:
                counts["pending"] += 1
            else:
                counts["active"] += 1
        done = counts["completed"] + counts["failed"] + counts["skipped"] \
            + counts["cancelled"]
        percent = int(done * 100 / total) if total else 0
        self._progress.setValue(percent)
        self._progress_pct.setText("{}%".format(percent))
        self._progress_pos.setText("第 {} / {} 个工程".format(
            min(done + 1, total) if total else 0, total))
        parts = [
            "已完成 {}".format(counts["completed"]),
            "正在处理 {}".format(counts["active"]),
            "待处理 {}".format(counts["pending"]),
            "失败 {}".format(counts["failed"]),
        ]
        if counts["skipped"]:
            parts.append("已跳过 {}".format(counts["skipped"]))
        if counts["cancelled"]:
            parts.append("已取消 {}".format(counts["cancelled"]))
        self._progress_counts.setText(" · ".join(parts))

    def _log(self, text):
        self._log_view.appendPlainText(text)

    def _on_fail_detail(self):
        """失败详情对话框（SVG06「查看失败详情」）。"""
        failed = [job for job in self._jobs if job.state ==
                  _batch.STATE_FAILED or job.error]
        if not self._jobs:
            dialogs.info(self, "失败详情", "尚未开始批量打包。")
            return
        if not failed:
            dialogs.info(self, "失败详情", "本次批量没有失败工程。")
            return
        lines = []
        for job in failed:
            lines.append("· {}".format(job.hip_path))
            lines.append("  原因：{}".format(
                job.error or job.detail or _batch.STATE_LABELS.get(
                    job.state, job.state)))
            if job.log_path:
                lines.append("  日志：{}".format(job.log_path))
            if job.report_path:
                lines.append("  报告：{}".format(job.report_path))
        dialogs.info(self, "失败详情", "\n".join(lines))

    def _on_pause(self):
        """暂停/继续队列：工程边界生效（写/删 pause.flag，batch_worker 轮询）。"""
        if not self._running or not self._pause_flag:
            return
        if os.path.isfile(self._pause_flag):
            try:
                os.remove(self._pause_flag)
            except OSError as exc:
                log.debug("移除暂停标志失败: %s", exc)
            self._pause_btn.setText("暂停队列")
            self._status.setText("队列继续。")
            self._log("[信息] 队列继续。")
        else:
            try:
                with open(self._pause_flag, "w", encoding="utf-8") as handle:
                    handle.write("")
            except OSError as exc:
                log.debug("写暂停标志失败: %s", exc)
                self._status.setText("暂停失败：无法写标志文件。")
                return
            self._pause_btn.setText("继续队列")
            self._status.setText(
                "已请求暂停：当前工程完成后，队列在下一个工程边界暂停。")
            self._log("[信息] 已请求暂停：下一个工程边界生效。")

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
        if self._pause_flag and os.path.isfile(self._pause_flag):
            try:
                os.remove(self._pause_flag)
            except OSError:
                pass
        self._stop_btn.setEnabled(False)
        self._pause_btn.setEnabled(False)
        self._pause_btn.setText("暂停队列")
        self._update_counts()
        self._refresh_progress()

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
