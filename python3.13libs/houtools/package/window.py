"""打包工程：把工程用到的文件收进包目录、参数改成相对写法，并生成 zip。

流程（对应渲染农场提交前的"整理工程"）：

1. **扫描**：遍历已启用节点上的文件参数，收外部引用 / 节点缓存 /
   `$HIP` 内相对引用——凡是场景真正用到的、磁盘上存在的文件；
2. **预览**：逐行「节点 / 参数 / 参数现值 / 打包后参数值 / 状态」，可勾选；
   「重置」按钮可随时清空列表（与切换工程时的自动清理同一套逻辑），
   扫描旁标注「未启用节点将不被扫描」；
3. **打包**：后台线程把勾选的文件复制到 `<包根>/<包名>/<类型>/…`，
   完成后主线程按**所选包根**改写参数（$HIP / $JOB，见 `_target_prefix`；
   帧模板 `$F4` 原样保留）。两个包根共用「输出目录」输入框（留空 =
   当前工程目录，可填任意绝对目录改变产物落点）：选 $HIP 时参数仍写
   `$HIP/…`（另存 hip 后会话 $HIP 自动指向包目录），选 $JOB 时额外用
   `hou.putenv` 把会话 $JOB 指向该目录；都不读取任何环境变量配置；
4. **生成方式**：固定「另存到包目录（原工程不动）」——改写后**保留原
   文件名**另存到 `<包名>/<原文件名>`（2026-12-07 用户拍板：包目录本身
   已经把副本与原工程隔开，文件名不再加 _packed 后缀），磁盘上的原工程
   不动（2026-11-21 用户拍板删除「覆盖当前工程」）；
5. **打包 / 打包+zip**：「打包」只复制+改写+另存；「打包+zip」在打包成功
   且打包日志（H<版本>_<工程名>_pack_log.txt）落盘后自动后台压缩成 `<包根>/<包名>.zip`
   （先写唯一临时名 `.part<PID>_<线程id>` 再原子替换——并发压缩同一
   目标的另一实例/进程互不踩，报告 P2-03），无需再点一次；
6. **结果面板**：完成/失败 + 复制、改写、保存的逐条失败原因。

布局冲突按**勾选集合**判定（`_selected_conflicts`，报告 P2-01）：未勾选
的问题行不阻断其余引用的打包，勾选语义与待复制统计一致；表格的
「打包后参数值」列仍按全量引用展示落点（展示与门控分离）。

线程模型：复制/压缩是纯文件 IO，放 `_CopyWorker`/`_ZipWorker`（QThread，
协作式取消——文件边界检查标志，对齐 Automation 的取消语义）；参数改写
与 hipFile.save 必须主线程（HOM 非线程安全），由 worker 的 done 信号
（队列连接自动回主线程）触发。改写/保存不进 worker。
扫描/复制/压缩共用 `_WorkerGate`（threading.Condition）：暂停时在工作项
边界阻塞，「中断」或关窗取消会唤醒等待；窗口底部与扫描遮罩上都有
「暂停 / 中断」按钮。参数改写与保存仍在主线程，这段很短、不可暂停。

样式：品牌 token 体系——`qss.window_qss(_EXTRA_QSS_TEMPLATE)`（表格/表头等基础
表没有的控件在 _EXTRA_QSS_TEMPLATE 里按 token 补），根 objectName=`htWindow`，
主按钮走 components.PrimaryButton（htRole=primary）。
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
import zipfile

from PySide6.QtCore import Qt, QEvent, QRect, QThread, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QPlainTextEdit,
    QProgressBar, QPushButton, QStyle, QStyleOptionViewItem, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from houtools.package import (
    behavior, collect, engine, form, paths, profile as profile_store, rules,
)
from houtools.ui import (
    components, dialogs, fonts as tool_fonts, notify, qss, qtcompat, reveal,
    taskbar, theme,
)

# 失败反馈一律走结果面板 + notify，不打控制台日志（houtools 日志器 DEBUG
# 级、任何 log 都会刷控制台——同 copy_output_path 的用户拍板）。

TOOL_ID = "package_project"

_COL_CHECK = 0
_COL_NODE = 1
_COL_PARM = 2
_COL_ATTR = 3      # 属性（形态 + 类型，SVG01 表格第 3 列）
_COL_SRC = 4
_COL_DST = 5
_COL_STATE = 6
# 类型列已并入状态列（2026-11-20 用户拍板：两列信息重复——
# 「缓存（序列 50 帧）」vs「缓存目录 · 50 帧」），表格 7 列 → 6 列。

# 扫描排除原因 → 展示文案（collect.collect 返回的统计键）
_SKIP_LABELS = {
    "noise": "目录/记账路径",
    "not_written": "未落盘输出",
    "expr": "表达式驱动",
    "unlisted": "未识别后缀",
    # 官方 API 来源（hou.fileReferences）新增的计数（2026-12-07）
    "bypassed": "已禁用节点",
    "locked_hda": "锁定 HDA 内部",
    "cache_write": "未开启读取缓存",
}

# ---------------------------------------------------------------------------
# 样式：基础表（qss.window_qss）没有的控件按 token 补在这里
# ---------------------------------------------------------------------------
_EXTRA_QSS_TEMPLATE = """
QTableWidget {{
    background-color: {FIELD};
    alternate-background-color: {INK_900};
    color: {TEXT_2};
    gridline-color: {LINE};
    border: 1px solid {LINE};
    border-radius: 8px;
    selection-background-color: {ACCENT_SOFT};
    selection-color: {TEXT};
}}
QHeaderView::section {{
    background-color: {INK_850};
    color: {TEXT_3};
    border: none;
    border-right: 1px solid {LINE};
    border-bottom: 1px solid {LINE};
    padding: 5px 8px;
}}
QTableCornerButton::section {{
    background-color: {INK_850};
    border: none;
}}
QLabel#pkgHintLabel, QLabel#pkgStatusLbl {{
    font-size: 11px;
}}
QPlainTextEdit#pkgLogView {{
    font-family: "Consolas", "Courier New", monospace;
}}
/* 分类分隔行：通栏底色 + 分类名加粗 + 右侧全选/清空按钮（SVG01） */
QWidget#pkgSepHolder {{
    background-color: {INK_850};
}}
QLabel#pkgSepName {{
    color: {TEXT_2};
    font-weight: 500;
}}
QLabel#pkgSepStats {{
    color: {TEXT_3};
    font-size: 11px;
}}
QPushButton#pkgSepBtn {{
    background-color: transparent;
    border: none;
    color: {INFO};
    padding: 2px 6px;
    font-size: 11px;
}}
QPushButton#pkgSepBtn:hover {{
    color: {INFO_HOVER};
    text-decoration: underline;
}}
QLabel#pkgHipLabel {{
    color: {TEXT_2};
    font-size: 11px;
}}
QLabel#pkgScanBadge {{
    /* 纯文字状态（2026-12-11 用户反馈：不要边框卡片）——空文本时
       不占位不画底；语义色走 htTextRole（muted/success/warning/error） */
    font-size: 11px;
}}
QLabel#pkgResultTitle {{
    color: {TEXT};
    font-weight: 500;
}}
QLabel#pkgResultStats {{
    color: {TEXT_3};
    font-size: 11px;
}}
"""


def build_style_sheet():
    """重建窗口 QSS（appearance.refresh_windows 主题重刷的回放入口）。

    _EXTRA_QSS_TEMPLATE 按 str.format 语义书写（CSS 花括号 {{}} 转义），
    必须走 format 而非 qss.render；名字在模块全局解析，Reload 后自动
    取新代码。
    """
    return qss.window_qss(_EXTRA_QSS_TEMPLATE.format(**theme.TOKENS))


STYLE_SHEET = build_style_sheet()


def _repolish(widget):
    """动态属性（htTextRole）改过后让 QSS 属性选择器重新解析。"""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


class _Cancelled(Exception):
    """_ZipWorker 的协作式取消信号（zip 写到一半，只在文件边界抛）。"""


def _scrim_color():
    """半透明遮罩底色：来自 token，仅设 alpha（不引入裸 hex）。"""
    color = QColor(theme.color("INK_950"))
    color.setAlpha(205)
    return color


# 扫描等待遮罩的样式（token 化，无裸 hex）：半透明盖住整个窗口，中央一条
# marquee 进度条 + 提示，避免"扫描中…"文字太小让人以为卡死（用户反馈）。
_scrim = _scrim_color()
_BUSY_STYLE = """
QWidget#htScanBusy {{
    background-color: rgba({r}, {g}, {b}, {a});
}}
QLabel#htScanBusyLabel {{
    color: {TEXT};
    font-size: 13px;
}}
QProgressBar#htScanBusyBar {{
    min-height: 8px;
    max-height: 8px;
    border: none;
    background-color: {INK_800};
}}
""".format(r=_scrim.red(), g=_scrim.green(), b=_scrim.blue(),
           a=_scrim.alpha(), **theme.TOKENS)


class _ScanBusyOverlay(QWidget):
    """覆盖整个窗口的扫描等待遮罩：半透明底 + 滚动条 + 提示文字。

    挂在窗口上、随窗口尺寸变化；只在扫描阶段显示，扫描结束（完成/失败/
    取消）即隐藏。鼠标事件被遮罩吞掉，避免扫描中误触底部控件。
    """

    def __init__(self, host):
        super().__init__(host)
        self.setObjectName("htScanBusy")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(_BUSY_STYLE)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignCenter)
        layout.setContentsMargins(0, 0, 0, 120)
        self.label = QLabel("正在扫描场景文件引用，请稍候…")
        self.label.setObjectName("htScanBusyLabel")
        self.label.setAlignment(Qt.AlignCenter)
        bar = QProgressBar(self)
        bar.setObjectName("htScanBusyBar")
        bar.setRange(0, 0)          # 0/0 = indeterminate marquee 动画
        bar.setTextVisible(False)
        bar.setFixedWidth(360)
        # 遮罩吞掉鼠标事件，底部按钮点不到：扫描阶段的暂停/中断必须放在
        # 遮罩上，连到窗口同一组槽。
        self.pause_btn = QPushButton("暂停")
        self.pause_btn.setFixedWidth(110)
        self.pause_btn.setToolTip(
            "暂停扫描（当前候选项检查完后停住）；再点一次「继续」恢复")
        self.pause_btn.clicked.connect(host._on_pause)
        self.abort_btn = QPushButton("中断")
        self.abort_btn.setFixedWidth(110)
        self.abort_btn.setToolTip("打断（取消）本次扫描，窗口保持打开")
        self.abort_btn.clicked.connect(host._on_abort)
        ctrl = QHBoxLayout()
        ctrl.setAlignment(Qt.AlignCenter)
        ctrl.addWidget(self.pause_btn)
        ctrl.addSpacing(12)
        ctrl.addWidget(self.abort_btn)
        layout.addStretch(1)
        layout.addWidget(self.label)
        layout.addSpacing(14)
        layout.addWidget(bar, 0, Qt.AlignCenter)
        layout.addSpacing(18)
        layout.addLayout(ctrl)
        layout.addStretch(1)
        self.hide()

    def set_paused(self, paused):
        self.pause_btn.setText("继续" if paused else "暂停")
        self.label.setText(
            "已暂停：点「继续」恢复，或点「中断」打断。"
            if paused else "正在扫描场景文件引用，请稍候…")

    def set_aborting(self):
        self.label.setText("正在中断：等待当前工作项结束…")
        self.pause_btn.setEnabled(False)
        self.abort_btn.setEnabled(False)

    def reset(self):
        self.label.setText("正在扫描场景文件引用，请稍候…")
        self.pause_btn.setText("暂停")
        self.pause_btn.setEnabled(True)
        self.abort_btn.setEnabled(True)

    def show_over(self):
        self.reset()
        self.setGeometry(0, 0, self.parentWidget().width(),
                         self.parentWidget().height())
        self.raise_()
        self.show()

    def hide_over(self):
        self.hide()


# 运行中的复制/压缩 worker 的进程级保留引用。必须活过 Reload：关闭路径
# 会把窗口 deleteLater，实例属性随之失去引用根，运行中的 QThread 被 GC
# 析构即 Qt6 qFatal（同 videoseq/window_manager._closing 的守卫语义）。
# worker 的内建 finished 到达后自动移出。
try:
    _LIVE_WORKERS
except NameError:
    _LIVE_WORKERS = set()


class _WorkerGate:
    """协作式「暂停 / 继续 / 打断」闸门（扫描/复制/压缩三个 worker 共用）。

    只在工作项边界生效：单个 ``shutil.copy2`` / zip 条目 / glob 不可打断。
    ``wait_if_paused()`` 在暂停时阻塞；``cancel()`` 会清掉暂停并唤醒等待——
    否则「暂停中关窗」或「暂停中点中断」会让线程永远等下去，延迟关闭协议
    轮询不到 done（2026-11-21 加暂停/打断时的关键约束）。
    """

    def __init__(self):
        self._cond = threading.Condition()
        self._paused = False
        self._cancelled = False

    def pause(self):
        with self._cond:
            self._paused = True

    def resume(self):
        with self._cond:
            self._paused = False
            self._cond.notify_all()

    def cancel(self):
        with self._cond:
            self._cancelled = True
            self._paused = False
            self._cond.notify_all()

    @property
    def paused(self):
        with self._cond:
            return self._paused

    @property
    def cancelled(self):
        with self._cond:
            return self._cancelled

    def wait_if_paused(self):
        """暂停时阻塞；返回 True 表示已取消，调用方应立即 break / raise。"""
        with self._cond:
            while self._paused and not self._cancelled:
                self._cond.wait(0.2)
            return self._cancelled


class _CopyWorker(QThread):
    """后台线程：按计划复制素材进包目录（纯文件 IO，不碰 hou）。

    协作式取消：单个 copy2 不可打断，只能在文件边界检查 cancel 标志
    （对齐 Automation 的取消语义）；每个文件发一次 progress，结束发
    done（取消/失败同样发 done，由窗口按 worker.cancelled 分流）。
    单文件先写唯一临时名、成功后 os.replace 原子落位（报告 P2-03 顺带
    加固）：双实例/双进程并发打包同一包目录时 copy2 直写会交错写坏
    文件，原子替换保证目标时刻是一份完整拷贝（后完成者整体覆盖）。
    """

    progress = Signal(int, int)       # 已复制数, 总数
    # 注意：完成信号不可叫 finished——会覆盖 QThread 内建的 finished
    # （retire 兜底依赖内建信号区分"线程收尾"与"业务完成"）
    done = Signal(int, list)          # 已复制数, [(源路径, 原因), ...]

    def __init__(self, plan):
        super().__init__()
        self._items = list(plan.items())
        self.cancelled = False
        self.gate = _WorkerGate()

    def cancel(self):
        self.cancelled = True
        self.gate.cancel()

    def run(self):
        copied = 0
        failures = []
        for source, target in self._items:
            if self.gate.wait_if_paused():
                break
            tmp_target = None
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                tmp_target = "{}.~htpart{}_{}".format(
                    target, os.getpid(), threading.get_ident())
                shutil.copy2(source, tmp_target)
                os.replace(tmp_target, target)
                tmp_target = None
                copied += 1
            except OSError as exc:
                failures.append((source, str(exc)))
            finally:
                if tmp_target is not None:
                    try:
                        os.remove(tmp_target)
                    except OSError:
                        pass
            self.progress.emit(copied, len(self._items))
        self.done.emit(copied, failures)


class _ScanWorker(QThread):
    """后台线程：对 gather() 的候选做文件系统检查（不碰 hou）。

    扫描拆两段：主线程 gather（HOM），本线程 resolve（isfile/glob/isdir），
    大工程或网络盘扫描不再卡住 GUI。
    """

    done = Signal(object, object)     # refs, skip_stats（error 时 stats 带 error）

    def __init__(self, candidates, hip_dir, include_output):
        super().__init__()
        self._candidates = candidates
        self._hip_dir = hip_dir
        self._include_output = include_output
        self.cancelled = False
        self.gate = _WorkerGate()

    def cancel(self):
        self.cancelled = True
        self.gate.cancel()

    def run(self):
        try:
            refs, stats = collect.resolve(
                self._candidates, self._hip_dir, self._include_output,
                should_cancel=lambda: self.cancelled, gate=self.gate)
        except Exception as exc:                  # 错误文本回结果面板展示
            self.done.emit([], {"error": str(exc)})
            return
        self.done.emit(refs, stats)


class _ZipWorker(QThread):
    """后台线程：包目录整体压成 zip。

    先写 ``<zip>.part<PID>_<线程id>``（临时名唯一，报告 P2-03）、成功后
    ``os.replace`` 原子替换——取消/失败不会在正式路径留半截 zip 被下次
    误当成品（os.replace 同盘原子）。并发压缩同一目标（菜单窗口 + Home
    页面双实例并存是文档化行为，dev-notes/home.md「双实例不互通」；跨
    进程同理）时各自临时文件互不干扰，正式 zip 的提交语义 = 最后完成者
    整体覆盖，任何时刻正式路径都是一份完整归档。
    归档前用 realpath 检查边界：包内指向包外的符号链接/junction 跳过，
    不把本机私有文件卷进提交农场的 zip（报告 P2-02）。
    """

    done = Signal(int, int, str)      # 文件数, 跳过的链接数, 错误文本

    def __init__(self, zip_path, base, package_dir, hip_path):
        super().__init__()
        self.zip_path = zip_path
        self._base = base
        self._package_dir = package_dir
        self._hip_path = hip_path
        self.cancelled = False
        self.gate = _WorkerGate()

    def cancel(self):
        self.cancelled = True
        self.gate.cancel()

    def run(self):
        # 固定 .part 会被并发压缩同一目标的另一实例/进程截断或误删；
        # 带 PID+线程 id 后各写各的临时文件（同 transfer.py 导出约定）
        tmp_path = "{}.part{}_{}".format(
            self.zip_path, os.getpid(), threading.get_ident())
        count = 0
        skipped = 0
        real_pkg = os.path.realpath(self._package_dir)
        try:
            with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as archive:
                for root, dirs, files in os.walk(self._package_dir):
                    if self.gate.wait_if_paused():
                        raise _Cancelled()
                    # 目录级链接：os.walk 默认不跟随，但要计数并显式摘掉，
                    # 否则用户看不到「跳过」，且 followlinks 语义一变就泄漏
                    for name in list(dirs):
                        full_dir = os.path.join(root, name)
                        if not collect.archivable(full_dir, real_pkg):
                            skipped += 1
                            dirs.remove(name)
                    for name in files:
                        if self.gate.wait_if_paused():
                            raise _Cancelled()
                        full = os.path.join(root, name)
                        if not collect.archivable(full, real_pkg):
                            skipped += 1       # 指向包外的链接：跳过，不泄漏
                            continue
                        arc = os.path.relpath(full, self._base).replace("\\", "/")
                        archive.write(full, arc)
                        count += 1
                # 若当前 hip 不在包目录内（例如用户打包后又手动另存到别处），
                # 单独附一份进 zip：hip 是当前工程本身，不是包内链接，故意
                # 不做边界检查；正常另存流程下 hip 已在包目录内，会被跳过。
                hip = self._hip_path
                if hip and os.path.isfile(hip) and \
                        not paths.is_within(hip, self._package_dir):
                    if self.gate.wait_if_paused():
                        raise _Cancelled()
                    archive.write(hip, os.path.basename(hip))
                    count += 1
        except _Cancelled:
            self._discard(tmp_path)
            self.done.emit(0, 0, "")
            return
        except Exception as exc:                  # 错误文本回结果面板展示
            self._discard(tmp_path)
            self.done.emit(0, 0, str(exc))
            return
        try:
            os.replace(tmp_path, self.zip_path)
        except OSError as exc:
            self._discard(tmp_path)
            self.done.emit(0, 0, str(exc))
            return
        self.done.emit(count, skipped, "")

    @staticmethod
    def _discard(path):
        # 清理 .part 临时文件：已不存在/被占用时留着无碍（.part 不是正式名）
        try:
            os.remove(path)
        except OSError:
            pass


class _CheckHeader(QHeaderView):
    """表头勾选列的三态复选框（Windows 详细信息视图的全选框）。

    只负责画与记住状态：点击仍走 ``QHeaderView.sectionClicked`` →
    ``PackageProjectWindow._on_header_clicked``（全选 / 全不选），状态由窗口
    按勾选集合用 ``set_check_state()`` 同步。指示器用与表格行相同的
    ``PE_IndicatorItemViewItemCheck`` 原语、同样的 option 类型与 widget 上下文
    绘制，外观跟着主题和调色板走，不另写颜色（不引入裸 hex）。
    """

    _STATES = {Qt.Unchecked: QStyle.State_Off,
               Qt.Checked: QStyle.State_On,
               Qt.PartiallyChecked: QStyle.State_NoChange}

    def __init__(self, section, parent=None):
        super().__init__(Qt.Horizontal, parent)
        # 坑：QHeaderView 自己默认「分节不可点击、按下不高亮」（两项都是
        # False）；QTableView 只给它初始化时建的那只表头打开，不会替之后
        # setHorizontalHeader 换上来的表头补。不显式打开，鼠标按下 / 抬起
        # 都送到了表头，却始终不发 sectionClicked——框画出来了但点不动
        # （2026-12-06 用户实测反馈；只 emit 信号、不发真实鼠标事件的测试
        # 测不出来）。
        self.setSectionsClickable(True)
        self.setHighlightSections(True)
        self._section = section
        self.check_state = Qt.Unchecked

    def set_check_state(self, state):
        """窗口按勾选集合同步：未勾 / 全勾 / 部分勾选。"""
        if state != self.check_state:
            self.check_state = state
            self.updateSection(self._section)

    def indicator_rect(self, section_rect):
        """指示器矩形：与行内勾选框走同一个 subElementRect，正好落在各行勾选框的正上方。

        行内勾选框的 option 由 delegate 填好 ``HasCheckIndicator``；缺了这个
        feature，style 对该 subElement 直接返回空矩形（离屏实测），所以这里要补上。
        """
        option = QStyleOptionViewItem()
        option.initFrom(self)
        option.rect = section_rect
        option.features |= QStyleOptionViewItem.HasCheckIndicator
        rect = self.style().subElementRect(
            QStyle.SE_ItemViewItemCheckIndicator, option, self)
        if rect.isEmpty():
            # 个别 style 仍不给尺寸：按行内勾选框最终使用的 pixelMetric 自己拼
            style = self.style()
            height = style.pixelMetric(QStyle.PM_IndicatorHeight, option, self)
            rect = QRect(section_rect.left() + style.pixelMetric(
                QStyle.PM_FocusFrameHMargin, option, self) + 1,
                section_rect.top() + (section_rect.height() - height) // 2,
                style.pixelMetric(QStyle.PM_IndicatorWidth, option, self), height)
        return rect

    def paintSection(self, painter, rect, logicalIndex):  # noqa: N802 — Qt 命名约定
        # 坑：基类画完分节后 painter 的裁剪区被留成空矩形（hasClipping=True、
        # 范围 0×0），不 save/restore 的话之后补画的指示器会被整块裁掉——
        # 离屏实测三种状态表头都是空白才发现。
        painter.save()
        super().paintSection(painter, rect, logicalIndex)
        painter.restore()
        if logicalIndex != self._section or rect.isEmpty():
            return
        option = QStyleOptionViewItem()
        option.initFrom(self)
        option.rect = self.indicator_rect(rect)
        # 行内勾选框由 delegate 以 State_On/Off/NoChange 画，不带 MouseOver
        option.state &= ~QStyle.State_MouseOver
        option.state |= self._STATES[self.check_state]
        # widget 上下文取表格：与行内勾选框命中同一套样式表规则
        self.style().drawPrimitive(
            QStyle.PE_IndicatorItemViewItemCheck, option, painter,
            self.parentWidget())


class PackageProjectWindow(QWidget):
    """工程打包主窗口（窗口模式）/ 工具页（embedded=True 页面模式）。"""

    def __init__(self, parent=None, embedded=False):
        if embedded:
            # 页面形态：无窗口标志（QStackedWidget 子部件）
            super().__init__(parent)
        else:
            super().__init__(parent, Qt.Window)
        self._embedded = bool(embedded)
        self.setObjectName("htWindow")
        components.apply_window_surface(self, qss_builder=build_style_sheet)
        if not embedded:
            self.setWindowTitle("Pack Project")
            self.setMinimumSize(1040, 680)
            self.resize(1260, 840)
        else:
            # 面板可窄于窗口默认值；只设下限防控件挤压不可用
            self.setMinimumSize(520, 420)

        self._refs = []
        self._targets = []
        self._plan = {}
        self._layout_notes = []
        self._checked = set()
        self._row_map = []          # 表格行 → ("sep", key) / ("ref", 数据行号)
        self._filling = False
        self._hip_dir = ""
        # 打包会话记录：只有"复制+改写+保存"全部成功才登记，zip 只认它
        # （防止换 hip 后沿用上一个工程的快照，报告 P1-02）
        self._pack_session = None
        # 「打包+zip」：本次打包成功后自动压缩（确认后才置位，取消无副作用）
        self._zip_after_apply = False
        # 暂停 / 打断：窗口级暂停态 + 当前阶段的状态文字（继续时恢复）
        self._paused = False
        self._run_label = ""
        # 扫描/复制/压缩 worker（QThread）：None = 空闲；_apply_ctx 是复制
        # 完成后主线程继续改写/保存所需的上下文
        self._scan_worker = None
        self._copy_worker = None
        self._zip_worker = None
        self._apply_ctx = None
        # 延迟关闭协议（window_manager）：worker 运行中关窗先取消、隐藏，
        # 线程退出后再真正 close + 自删（见 is_close_deferred/closeEvent）
        self._pending_close = False
        self._close_poll = None
        # 首次打开不应有初始焦点（2026-12-07 用户反馈）：焦点分派晚于
        # showEvent——window_manager._show 是 show → raise_ → activateWindow，
        # 焦点在窗口被激活时才落到 tab 序第一个可聚焦控件（包根下拉），
        # 需要多拍重试等它真的落地再清（见 _clear_initial_focus）
        self._initial_focus_done = False
        self._initial_focus_retries = 0
        # 场景指纹：new/open 工程后窗口复用，指纹变化时清空上一工程残留
        self._scene_sig = None
        # 资产方案（筛选规则 + 行为规则）与它的判定结果（2026-12-09 接入）：
        #   _profile    当前选中的方案（None = 不套方案，全部按默认走）
        #   _verdicts   与 _refs 同序的筛选判定（Verdict）
        #   _selections {ref_index: AssetSelection} 行为执行结果
        # 行为只作用复制侧：选中文件集由 _selections 派生，**不改 ref.files**
        # （ref.missing 语义保持「扫描时就缺失」，改它会让参数反而不改写）。
        self._profile = None
        self._profile_path = ""
        self._verdicts = []
        self._selections = {}
        # 搜索词（SVG01「搜索资源名称或路径」）：过滤表格行，不影响勾选集合
        self._search_text = ""
        # 分类分隔行的统计标签与组内数据行号（分类级全选/清空用）
        self._sep_stats = {}
        self._sep_indices = {}
        # 勾选列批量操作：鼠标按下时记录选区快照（点框会改变 selection）
        self._check_batch_rows = set()
        # 切换工程轮询（parent=本窗口，随窗口销毁；1.2s 一拍，空闲才检查）
        self._scene_poll = QTimer(self)
        self._scene_poll.setInterval(1200)
        self._scene_poll.timeout.connect(self._poll_scene)

        self._build_ui()
        self.setStyleSheet(STYLE_SHEET)
        tool_fonts.apply(self)
        if not self._embedded:
            taskbar.apply_appwindow_flags(self)
        else:
            # 嵌入页面收不到 closeEvent（pane 关闭无否决通道）：销毁时
            # 兜底取消在途 worker（automation 同款协议）
            self.destroyed.connect(self._on_destroyed_embedded)
        # 表格字号缩放基线（2026-11-20 用户要求：长列表可放大缩小查看）
        self._table_default_pt = self._table.font().pointSize() or 9
        self._scan_busy = _ScanBusyOverlay(self)   # 扫描等待遮罩（最后加，置顶）
        # 窗口自己占住焦点位：Qt 在窗口激活时若未指定焦点控件，会自动抓
        # tab 序第一个可聚焦控件（包根下拉）。show 前对顶层窗口调用
        # setFocus()，激活时焦点就落在窗口本身——任何子控件从第一帧都
        # 没有焦点（PySide6 offscreen 实测，2026-12-07）。showEvent 的
        # _clear_initial_focus 重试降级为保险丝
        self.setFocus()
        self._set_default_package_name()
        self._set_hint("点「扫描」收集当前工程用到的文件。")
        self._set_status("—")
        self._log("等待扫描…")
        self._scene_poll.start()

    def _on_destroyed_embedded(self, *_args):
        """页面销毁（关 pane / 关主窗）兜底：取消在途扫描/复制/压缩线程。"""
        for attr in ("_scan_worker", "_copy_worker", "_zip_worker"):
            worker = getattr(self, attr, None)
            if worker is None:
                continue
            try:
                worker.cancel()
                self._retire_worker(worker)
            except RuntimeError:
                pass

    def _current_scene_sig(self):
        """当前场景指纹（未保存 / hip 路径）——new/open 后用于清空残留。"""
        import hou
        try:
            is_new = bool(hou.hipFile.isNewFile())
            path = "" if is_new else hou.hipFile.path()
        except Exception:
            is_new, path = True, ""
        return paths.scene_signature(path, is_new)

    def _clear_results(self, headline=None):
        """清空扫描结果 / 表格 / 勾选 / 打包会话（重置按钮与切换工程共用）。

        worker 运行中一律不动：此时清空会让在跑的复制/改写与界面错位。
        返回清掉的引用条数；被 worker 挡住时返回 -1。
        """
        if self._active_worker() is not None:
            return -1
        dropped = len(self._refs)
        self._refs = []
        self._targets = []
        self._plan = {}
        self._layout_notes = []
        self._checked = set()
        self._row_map = []          # 表格行 → ("sep", key) / ("ref", 数据行号)
        self._sep_stats = {}
        self._sep_indices = {}
        self._verdicts = []
        self._selections = {}
        self._pack_session = None
        self._zip_after_apply = False
        self._hip_dir = ""
        self._filling = True
        self._table.setRowCount(0)
        self._filling = False
        self._set_default_package_name()
        self._log_view.clear()
        self._update_status()
        self._set_scan_badge("未扫描")
        self._set_hip_label("")
        self._set_status("—")
        self._set_hint(headline or
                       "已重置：点「扫描」重新收集当前工程用到的文件。")
        return dropped

    def _on_reset(self):
        """「重置」按钮：清空列表，等同切换工程时的自动清理。"""
        if self._active_worker() is not None:
            self._set_hint("正在扫描或打包，等完成后再重置。", error=True)
            return
        dropped = self._clear_results()
        self._log("[信息] 已重置：清空 {} 条引用、复制计划、勾选、打包会话"
                  "与包目录路径；zip 已失效，请重新点「扫描」。".format(dropped))

    def _sync_scene(self):
        """场景切换检测：工程切换完成后清空上一工程的表格/日志/扫描结果。

        window_manager 让工具窗口跨工程复用；若不清理，用户打开另一个 hip
        后仍看到上一工程的引用列表与路径（2026-11-20 用户实测反馈）。
        触发时机：显示时、点扫描时、以及 `_scene_poll` 定时轮询（切工程
        完成时窗口仍开着，光靠前两者不够）。worker 运行中不复位，避免打断
        正在进行的复制/改写。清空逻辑与「重置」按钮共用 `_clear_results()`。
        """
        if self._active_worker() is not None:
            return
        sig = self._current_scene_sig()
        if self._scene_sig is None:
            self._scene_sig = sig
            return
        if sig == self._scene_sig:
            return
        previous = self._scene_sig
        self._scene_sig = sig
        dropped = self._clear_results(
            "已切换工程：点「扫描」收集当前工程用到的文件。")
        self._log("[信息] 检测到工程切换：{} → {}".format(
            self._scene_label(previous), self._scene_label(sig)))
        self._log("[信息] 已清空上一工程的 {} 条引用、复制计划、打包会话"
                  "与包目录路径；zip 已失效，请重新点「扫描」。".format(dropped))

    @staticmethod
    def _scene_label(sig):
        """场景指纹 → 可读文字（日志用）。"""
        if not sig:
            return "（未知）"
        kind, path = sig
        return "未保存的新工程" if kind == "new" else (path or "（空路径）")

    def _poll_scene(self):
        """`_scene_poll` 回调：窗口可见且空闲时比对场景指纹。

        用窗口内 QTimer 而非 hou.hipFile 全局事件回调——后者在 Reload /
        窗口销毁后会残留对已删除 Qt 对象的引用（RuntimeError）。QTimer 的
        parent 是本窗口，随窗口一起销毁，零生命周期风险；「切换工程完成后」
        由加载结束后的下一拍检测到，符合用户要求。
        """
        if not self.isVisible() or self._active_worker() is not None:
            return
        try:
            self._sync_scene()
        except Exception:
            # Houdini 正在加载 hip 的瞬间 HOM 可能暂不可用；忽略这一拍，
            # 下一拍（1.2s 后）再比，不要在 UI 事件循环里抛异常。
            pass

    def _set_default_package_name(self, force=False):
        """包名默认取「工程名-pack」（用户要求）；已手改则不覆盖，除非 force。

        无 hou 环境（冒烟测试）回落默认包名，不 import 失败。
        """
        current = self._pkg_edit.text().strip() if hasattr(self, "_pkg_edit") else ""
        default_like = current in (paths.PACKAGE_DIR, "") or current.endswith("-pack")
        if not force and current and not default_like:
            return
        hip_path = ""
        try:
            import hou
            if not hou.hipFile.isNewFile():
                hip_path = hou.hipFile.path()
        except Exception:
            pass
        self._pkg_edit.setText(paths.default_package_name(hip_path))

    # ------------------------------------------------------------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        if self._embedded:
            # 页面形态加页头与主页视觉融合；窗口模式不加（系统标题栏
            # 已有工具名，独立弹窗不新增品牌头）
            from houtools.ui.components import PageHeader
            layout.addWidget(PageHeader(
                "Pack Project", "工程打包与依赖收集", "home_package.svg"))

        # 顶栏三行分组（2026-12-11 用户拍板：原单行 12 个控件挤压重叠）。
        # 行 1 = 方案与模式；行 2 = 输出三件套；行 3 = 扫描与动作。
        # 模式不再用下拉选择（方案 A 完全互斥）：「资产方案」下拉是唯一
        # 驱动源——不套方案 = 手动模式；选了方案 = 条件规则模式；手动改
        # 勾选即脱离方案（勾选保持不变）。模式只做信息展示。
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(QLabel("资产方案"))
        self._profile_combo = QComboBox()
        self._profile_combo.setMinimumWidth(180)
        self._profile_combo.setToolTip(
            "资产打包方案：筛选规则决定哪些资产进包，行为规则决定命中资产\n"
            "带多少帧（如序列帧只打包 1001）。选「（不套方案）」则回到手动\n"
            "模式（全部按默认行为打包）。方案在「规则…」里编辑。")
        self._profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        row1.addWidget(self._profile_combo)
        self._rules_btn = QPushButton("规则…")
        self._rules_btn.setToolTip("打开资产规则编辑器（筛选规则 + 行为规则 + 模拟验证）")
        self._rules_btn.clicked.connect(self._on_open_rules)
        row1.addWidget(self._rules_btn)
        # 模式信息 pill（只读，随方案下拉派生）
        self._mode_pill = components.Pill("手动模式")
        row1.addWidget(self._mode_pill)
        row1.addStretch(1)
        self._help_btn = self._make_help_button()
        row1.addWidget(self._help_btn)
        layout.addLayout(row1)

        # 行 2 = 输出三件套：包根目录 / 输出目录 / 打包名称
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("包根目录"))
        self._root_combo = QComboBox()
        self._root_combo.addItem("$HIP", "HIP")
        self._root_combo.addItem("$JOB", "JOB")
        self._root_combo.setToolTip(
            "$HIP = 当前工程目录；$JOB = 项目根。两者默认都输出到当前工程目录，"
            "都可在右侧改成任意绝对目录")
        self._root_combo.currentIndexChanged.connect(self._on_root_changed)
        row2.addWidget(self._root_combo)
        row2.addSpacing(8)
        # 输出目录：两个包根共用（2026-11-21 二次反馈）。留空 = 当前工程
        # 目录；填任意绝对目录 = 只改变打包产物的落点，参数写法不变：
        # $HIP 仍写 $HIP/…（另存 hip 后 $HIP 自动指向包目录），$JOB 额外
        # 用 hou.putenv 把会话 $JOB 指向该目录。
        row2.addWidget(QLabel("输出目录"))
        self._root_path_edit = QLineEdit()
        self._root_path_edit.setPlaceholderText(
            "输出目录（留空 = 当前工程目录）")
        self._root_path_edit.setToolTip(
            "留空：包目录输出到当前工程目录；也可手输/浏览任意绝对目录改变产物落点。"
            "选 $HIP 时参数仍写 $HIP/…（另存 hip 后 $HIP 就是包目录）；"
            "选 $JOB 时额外设置本次会话 $JOB 指向该目录。不修改任何配置文件。")
        self._root_path_edit.setMinimumWidth(220)
        self._root_path_edit.setEnabled(True)
        self._root_path_edit.textChanged.connect(self._on_targets_changed)
        row2.addWidget(self._root_path_edit)
        self._root_path_btn = QPushButton("浏览…")
        self._root_path_btn.setEnabled(True)
        self._root_path_btn.setToolTip("选择一个已存在的绝对目录作为包根输出目录")
        self._root_path_btn.clicked.connect(self._on_browse_root)
        row2.addWidget(self._root_path_btn)
        row2.addSpacing(8)
        row2.addWidget(QLabel("打包名称"))
        self._pkg_edit = QLineEdit(paths.PACKAGE_DIR)
        self._pkg_edit.setFixedWidth(160)
        self._pkg_edit.textChanged.connect(self._on_targets_changed)
        row2.addWidget(self._pkg_edit)
        row2.addStretch(1)
        layout.addLayout(row2)

        # 行 3 = 扫描与动作：当前工程 / 扫描模式 + 扫描 / 重置
        row3 = QHBoxLayout()
        row3.setSpacing(8)
        row3.addWidget(QLabel("当前工程"))
        self._hip_label = QLabel("")
        self._hip_label.setObjectName("pkgHipLabel")
        self._hip_label.setToolTip("当前扫描的 HIP 工程")
        row3.addWidget(self._hip_label)
        row3.addSpacing(8)
        # 扫描模式（2026-12-08 用户定稿：下拉，默认常规扫描；2026-12-11
        # 拍板保持纯手动选择）——常规 = 官方 API + HDA 层（扩展名白名单）；
        # 深度扫描输出参数 = 额外全场景遍历收集官方 API 看不见的输出参数
        self._scan_mode = QComboBox()
        self._scan_mode.addItem("常规扫描")
        self._scan_mode.addItem("深度扫描输出参数")
        self._scan_mode.setToolTip(
            "常规扫描：官方 API + HDA 层已覆盖常规依赖（扩展名白名单）。\n"
            "深度扫描输出参数：额外做一次全场景遍历，收集官方 API 看不到\n"
            "的输出参数（Karma/Mantra 渲染图、ROP Geometry/FBX 的\n"
            "sopoutput、COP2 合成、USD 保存、Arnold sOutputFile 等）。\n"
            "注意：方案规则若涉及「渲染输出」类资产，需用深度扫描，\n"
            "否则这些资产不会出现在扫描列表里。")
        row3.addWidget(self._scan_mode)
        row3.addStretch(1)
        self._scan_btn = QPushButton("扫描")
        self._scan_btn.setToolTip(
            "收集用户手动填过的文件引用与已落盘的缓存，缺失的也会列出来。\n"
            "未启用节点将不被扫描（bypass 节点与锁定 HDA 内部都不收）")
        self._scan_btn.clicked.connect(self._on_scan)
        row3.addWidget(self._scan_btn)
        self._reset_btn = QPushButton("重置")
        self._reset_btn.setToolTip(
            "清空扫描列表、勾选、复制计划、执行结果与打包会话"
            "（等同切换工程时的自动清理），之后重新点「扫描」即可")
        self._reset_btn.clicked.connect(self._on_reset)
        row3.addWidget(self._reset_btn)
        layout.addLayout(row3)

        # 生成方式固定「另存到包目录（原工程不动）」——2026-11-21 用户拍板
        # 删除「覆盖当前工程」。这里只留一行静态说明，不再给可选项。
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("生成方式"))
        mode_note = QLabel("另存到包目录（原工程不动）")
        mode_note.setProperty("htTextRole", "muted")
        mode_note.setToolTip(
            "包内保留原文件名另存（靠包目录与原工程分隔）；磁盘上的原 hip "
            "不会被改。"
            "打包后参数按所选包根开头：$HIP → $HIP/…（不带包名，另存后 "
            "$HIP 就是包目录）；$JOB → $JOB/<包名>/…。"
            "两个包根都可在上方自定义输出目录，只改产物落点、不改参数写法")
        mode_row.addWidget(mode_note)
        mode_row.addStretch()
        layout.addLayout(mode_row)

        # 搜索框 + 扫描结果统计行（SVG01）
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self._result_title = QLabel("扫描结果")
        self._result_title.setObjectName("pkgResultTitle")
        search_row.addWidget(self._result_title)
        self._result_stats = QLabel("")
        self._result_stats.setObjectName("pkgResultStats")
        search_row.addWidget(self._result_stats)
        search_row.addStretch(1)
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("搜索资源名称或路径")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setMaximumWidth(280)
        self._search_edit.textChanged.connect(self._on_search_changed)
        search_row.addWidget(self._search_edit)
        layout.addLayout(search_row)

        # 预览表
        self._table = QTableWidget(0, 7, self)
        # 表头换成会画三态全选框的子类：此前勾选列表头是一片空白，点击能
        # 全选/全不选但没有任何可见提示（2026-12-06 用户实测反馈）。
        # 表头的 parent 归表格（setHorizontalHeader 转移所有权）。
        self._check_header = _CheckHeader(_COL_CHECK, self._table)
        self._table.setHorizontalHeader(self._check_header)
        self._table.setHorizontalHeaderLabels(
            ["", "节点", "参数", "属性", "参数现值", "打包后参数值", "状态"])
        self._table.horizontalHeaderItem(_COL_CHECK).setToolTip(
            "全选 / 全不选：点击切换；框里是横线表示只勾了一部分")
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        # Windows 资源管理器风格多选（2026-11-20 用户拍板）：Ctrl 加选 /
        # Shift 连选 / 拖拽框选；选中多行后点任一勾选框整批一起切换。
        self._table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setAlternatingRowColors(True)
        self._table.itemChanged.connect(self._on_item_changed)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_context_menu)
        self._table.doubleClicked.connect(self._on_row_activated)
        self._table.horizontalHeader().sectionClicked.connect(
            self._on_header_clicked)
        # viewport 接鼠标（记录点勾选框时的选区快照 + Ctrl+滚轮缩放字号）；
        # table 本身接键盘（空格 / Ctrl+A）。表格级 tooltip 仍不设——
        # 用户反馈空白区弹 tooltip 干扰视线，说明改挂在「全选」按钮上。
        self._table.viewport().installEventFilter(self)
        self._table.installEventFilter(self)
        # tooltip 只挂在具体单元项上（见 _fill_table）：鼠标停在打包项上才
        # 弹出操作说明，停在表格空白区域不再弹（用户反馈）。
        # H21 / PySide6 6.5 会把表头指针粘连成 QAbstractScrollArea 包装，
        # 取派生 API 前按 C++ 指针重包（见 ui/qtcompat）。重包失败也要
        # 保住窗口可用：只是少几列自适应策略，不能让整个工具打不开。
        # 表头是上面装的 _CheckHeader 实例；重包到基类只为取 resize API，
        # 画三态复选框的是 Python 对象本身（rewrap 对已是目标类型即短路）。
        header = qtcompat.rewrap(self._table.horizontalHeader(), QHeaderView)
        self._table.setColumnWidth(_COL_CHECK, 34)
        # 全部数据列 Interactive：鼠标拖列边界直接调宽（2026-11-20 用户要求）。
        # ResizeToContents / Stretch 模式 Qt 不响应拖动，之前拖不动就是它们。
        # 勾选列保持固定 34px；末列吸收余宽，其余列宽保持用户拖过的值。
        if hasattr(header, "setSectionResizeMode"):
            header.setSectionResizeMode(_COL_CHECK, QHeaderView.Fixed)
            for column in (_COL_NODE, _COL_PARM, _COL_ATTR,
                           _COL_SRC, _COL_DST, _COL_STATE):
                header.setSectionResizeMode(column, QHeaderView.Interactive)
            header.setStretchLastSection(True)
        for column, width in ((_COL_NODE, 200), (_COL_PARM, 90),
                              (_COL_ATTR, 110), (_COL_SRC, 300),
                              (_COL_DST, 300)):
            self._table.setColumnWidth(column, width)
        layout.addWidget(self._table, 1)

        self._hint_label = QLabel("")
        self._hint_label.setObjectName("pkgHintLabel")
        self._hint_label.setWordWrap(True)
        layout.addWidget(self._hint_label)

        # 结果面板
        result_row = QHBoxLayout()
        result_row.addWidget(QLabel("执行结果"))
        self._status_label = QLabel("—")
        self._status_label.setObjectName("pkgStatusLbl")
        result_row.addWidget(self._status_label)
        result_row.addSpacing(8)
        # 扫描状态三态（2026-12-11 用户反馈：未扫描 / 扫描中… / 扫描完成，
        # 另有不完整 / 失败）：纯文字 + 语义色，放「执行结果」行
        self._scan_badge = QLabel("未扫描")
        self._scan_badge.setObjectName("pkgScanBadge")
        self._scan_badge.setProperty("htTextRole", "muted")
        result_row.addWidget(self._scan_badge)
        result_row.addStretch()
        # 清除打印框（2026-12-11 用户反馈）；分隔线见 _log_break
        # （连接放在 _log_view 创建之后，见下方）
        self._log_clear_btn = QPushButton("清除")
        self._log_clear_btn.setToolTip("清空执行结果打印框")
        result_row.addWidget(self._log_clear_btn)
        layout.addLayout(result_row)
        self._log_view = QPlainTextEdit()
        self._log_view.setObjectName("pkgLogView")
        self._log_view.setReadOnly(True)
        self._log_view.setMaximumHeight(120)
        self._log_view.setPlaceholderText("打包完成后在这里显示逐条结果")
        self._log_clear_btn.clicked.connect(self._log_view.clear)
        layout.addWidget(self._log_view)

        # 按钮
        btn_row = QHBoxLayout()
        # 「全选 / 清空」按钮已移除（2026-12-11 用户反馈）：表头三态勾选框、
        # 分类分隔行的全选/清空、Ctrl+A / 空格已覆盖同一功能
        # 「保存为方案」（SVG01）：把当前勾选 + 行为结果固化成方案，供批量复用。
        self._save_profile_btn = QPushButton("保存为方案")
        self._save_profile_btn.setEnabled(False)
        self._save_profile_btn.setToolTip(
            "把当前勾选结果存成资产打包方案（筛选规则），供批量模式复用。\n"
            "只保存「哪些资产进包」的规则，不保存本次扫描的具体文件。")
        self._save_profile_btn.clicked.connect(self._on_save_selection_as_profile)
        btn_row.addWidget(self._save_profile_btn)
        btn_row.addSpacing(16)
        self._apply_btn = components.PrimaryButton("打包")
        self._apply_btn.setEnabled(False)
        self._apply_btn.setToolTip(
            "把勾选的文件复制到包目录，改写参数并另存 hip；不生成 zip")
        # 用 lambda 固定实参：QPushButton.clicked 会把 checked(bool) 传给槽，
        # 直接连 _on_apply 会把 False 当 with_zip 传进来。
        self._apply_btn.clicked.connect(lambda: self._on_apply(False))
        btn_row.addWidget(self._apply_btn)
        # 「打包+zip」不再是独立的「生成 zip」按钮：它自己走完整打包链路，
        # 成功后由 _on_copy_done 自动压缩（属性名沿用 _zip_btn，历史引用多）。
        self._zip_btn = QPushButton("打包+zip")
        self._zip_btn.setEnabled(False)
        self._zip_btn.setToolTip(
            "执行打包，并在成功后自动把包目录压成 <包根>/<包名>.zip"
            "（无需再点一次）")
        self._zip_btn.clicked.connect(lambda: self._on_apply(True))
        btn_row.addWidget(self._zip_btn)
        # 「输出扫描报告」：把当前扫描列表按 丢失/包含 两段写成
        # file_report.txt 落到包目录（随包一起归档）；路径打印到控制台。
        # 只输出报告，不依赖勾选/布局冲突，有扫描结果即可用
        self._report_btn = QPushButton("输出扫描报告")
        self._report_btn.setEnabled(False)
        self._report_btn.setToolTip(
            "把扫描列表写成报告文件：上半部分丢失文件、下半部分包含文件，"
            "输出到 <包根>/<包名>/<工程名>_扫描报告.txt，路径打印到控制台，"
            "并在资源管理器中定位该文件")
        self._report_btn.clicked.connect(self._on_report)
        btn_row.addWidget(self._report_btn)
        btn_row.addSpacing(16)
        self._pause_btn = QPushButton("暂停")
        self._pause_btn.setEnabled(False)
        self._pause_btn.setToolTip(
            "暂停当前扫描 / 打包 / 压缩（当前工作项完成后停住）；"
            "再点一次「继续」恢复")
        self._pause_btn.clicked.connect(self._on_pause)
        btn_row.addWidget(self._pause_btn)
        self._abort_btn = QPushButton("中断")
        self._abort_btn.setEnabled(False)
        self._abort_btn.setToolTip(
            "打断（取消）当前操作，窗口保持打开；复制被中断后"
            "不会改写参数或保存 hip")
        self._abort_btn.clicked.connect(self._on_abort)
        btn_row.addWidget(self._abort_btn)
        btn_row.addStretch()
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.close)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        self._reload_profiles()
        self._update_mode_pill()    # 初始化同步：未选方案 = 手动模式

    # ------------------------------------------------------------------
    # 资产方案
    # ------------------------------------------------------------------
    def _reload_profiles(self, select_path=""):
        """重新枚举方案库填充下拉。``select_path`` 指定要选中的方案文件。"""
        if not hasattr(self, "_profile_combo"):
            return
        self._profile_combo.blockSignals(True)
        self._profile_combo.clear()
        self._profile_combo.addItem("（不套方案）", "")
        target = 0
        for item in profile_store.list_profiles():
            self._profile_combo.addItem(item["name"], item["path"])
            if select_path and item["path"] == select_path:
                target = self._profile_combo.count() - 1
        self._profile_combo.setCurrentIndex(target)
        self._profile_combo.blockSignals(False)
        self._on_profile_changed()

    def _on_profile_changed(self, *_args):
        """切换方案：重算筛选判定与行为结果，勾选集合按判定重置。

        方案下拉是唯一模式驱动源（方案 A）：选「（不套方案）」= 手动模式
        （勾选回默认集合）；选方案 = 条件规则模式。
        """
        path = self._profile_combo.currentData() or ""
        data = profile_store.load_profile(path) if path else None
        if path and data is None:
            self._set_hint("方案读取失败：{}".format(path), error=True)
            self._profile = None
            self._profile_path = ""
        else:
            self._profile = data
            self._profile_path = path if data is not None else ""
        self._update_mode_pill()
        self._apply_profile()

    def _update_mode_pill(self):
        """模式信息 pill（方案 A：方案下拉是唯一驱动源，模式只读展示）。"""
        if self._profile is None:
            self._mode_pill.setText("手动模式")
            self._mode_pill.setStyleSheet(components.pill_style())
            self._mode_pill.setToolTip(
                "手动模式：扫描结果由你逐项勾选，不套任何方案。\n"
                "选择资产方案即进入条件规则模式。")
        else:
            name = self._profile.get("name") or "方案"
            self._mode_pill.setText("条件规则 · {}".format(name))
            self._mode_pill.setStyleSheet(components.pill_style(
                theme.color("INFO")))
            self._mode_pill.setToolTip(
                "条件规则：方案「{}」自动判定哪些资产进包、带多少帧。\n"
                "手动修改勾选会脱离方案（勾选保持当前状态）。".format(name))

    def _detach_profile_manual(self):
        """方案 A（2026-12-11 用户拍板）：手动勾选操作与方案完全互斥。

        手动改勾选（单项 / 表头全选 / 分类全选清空 / 空格批切）即脱离方案
        ——方案下拉自动回落「（不套方案）」，**勾选集合保持当前显示不变**
        （判定与行为选中集一并清空，打包按勾选全带走）。重新选择方案可
        回到条件规则模式。
        """
        if self._profile is None:
            return
        self._profile = None
        self._profile_path = ""
        self._verdicts = []
        self._selections = {}
        self._profile_combo.blockSignals(True)
        self._profile_combo.setCurrentIndex(0)
        self._profile_combo.blockSignals(False)
        self._update_mode_pill()
        self._refresh_targets()
        self._update_status()
        self._log("[信息] 已切换为手动模式：勾选保持当前状态；"
                  "重新选择方案可回到条件规则模式。")

    def _on_search_changed(self, text):
        """搜索词变化：只过滤表格显示，不改勾选集合与统计。"""
        self._search_text = text or ""
        self._fill_table()

    def _on_save_selection_as_profile(self):
        """「保存为方案」（SVG01）：把当前勾选结果拟成规则草案，打开编辑器让
        用户审阅后再存。

        **不直接落盘**——规划稿 §7.4「不把单工程手动勾选结果默认为通用资产
        规则」：单次扫描的勾选是具体文件，直接固化成规则会把「这个工程恰好
        勾了这些」当成通用策略。这里只生成**按分类 + 形态归纳**的草案，
        由用户在编辑器里确认或修改后才保存。
        """
        if not self._refs:
            return
        checked = sorted(self._checked)
        if not checked:
            dialogs.warn(self, "保存为方案", "没有勾选任何资产。")
            return

        combos = {}
        for index in checked:
            ref = self._refs[index]
            key = (collect.group_key_for(ref), form.form_of(ref))
            combos.setdefault(key, 0)
            combos[key] += 1

        draft = profile_store.new_profile("由勾选生成")
        group = profile_store.new_group("OR")
        for (category, kind) in sorted(combos):
            group["conditions"].append(profile_store.new_condition(
                "category", "eq", category))
            # 形态拆成独立条件行 AND 进同一个分支
            group["conditions"][-1]["field"] = "category"
        # AND/OR 组合需要嵌套：每个「分类 + 形态」组合是一个 AND 分支
        group["logic"] = "OR"
        group["conditions"] = []
        for (category, kind) in sorted(combos):
            branch = profile_store.new_group("AND")
            branch["conditions"].append(
                profile_store.new_condition("category", "eq", category))
            branch["conditions"].append(
                profile_store.new_condition("form", "eq", kind))
            group["branches"].append(branch)
        draft["include_rules"].append(group)
        draft["default_unmatched_action"] = "exclude"

        from houtools.package.rules_ui import RulesEditorWindow
        from houtools.ui import window_manager

        # 编辑器已开时 open_window 只会弹旧窗口、新草案被静默丢弃——
        # 先征询：重载草案会丢弃编辑器里未保存的修改
        if window_manager.has_window("package_rules"):
            if not dialogs.question(
                    self, "保存为方案",
                    "规则编辑器已打开，重新载入草案会丢弃其中未保存的修改。"
                    "继续？"):
                return
            window_manager.close_window("package_rules")

        parent = self.window() if self._embedded else None

        def _factory():
            return RulesEditorWindow(
                profile=draft,
                on_saved=lambda data, path: self._reload_profiles(path),
                parent=parent)

        window_manager.open_window("package_rules", _factory)
        self._log("[信息] 已按当前勾选（{} 项 / {} 个分类组合）生成规则草案，"
                  "请在编辑器里审阅后保存。".format(len(checked), len(combos)))

    def _on_open_rules(self):
        """打开资产规则编辑器；保存后刷新方案列表并选中它。"""
        from houtools.package.rules_ui import RulesEditorWindow
        from houtools.ui import window_manager

        def _factory():
            window = RulesEditorWindow(
                profile=self._profile,
                on_saved=lambda data, path: self._reload_profiles(path),
                parent=self.window() if self._embedded else None)
            return window

        window_manager.open_window("package_rules", lambda: _factory())

    def _apply_profile(self):
        """按当前方案重算判定与行为结果。

        无方案时清空判定，勾选回到默认集合（内置资源不勾），行为结果为空
        ——等价于旧行为，保证不选方案时零变化。
        """
        if not self._refs:
            self._verdicts = []
            self._selections = {}
            return
        if self._profile is None:
            self._verdicts = []
            self._selections = {}
            self._checked = collect.default_checked_indices(self._refs)
        else:
            self._verdicts = rules.evaluate_all(
                self._refs, self._profile, self._hip_dir)
            included = {i for i, v in enumerate(self._verdicts)
                        if v.included}
            self._selections = behavior.apply_behaviors(
                self._refs, self._profile, included, self._hip_dir)
            # 勾选 = 筛选命中集合；用户仍可手动覆盖（session 级，不改方案）
            self._checked = set(included)
        self._refresh_targets()
        self._update_status()
        if self._refs:
            self._log_profile_result()

    def _log_profile_result(self):
        """把方案判定与行为降级写进结果面板（无方案时不刷屏）。"""
        if self._profile is None:
            return
        included = sum(1 for v in self._verdicts if v.included)
        anomaly = sum(1 for v in self._verdicts
                      if v.decision == rules.DECISION_ANOMALY)
        self._log("[信息] 方案「{}」：命中 {} / {} 个资产{}".format(
            self._profile.get("name", ""), included, len(self._refs),
            "，异常 {} 个".format(anomaly) if anomaly else ""))
        for note in behavior.report_notes(self._selections):
            self._log("    " + note.replace("\n", "\n    "))

    def _selected_map(self):
        """当前勾选资产的选中文件集（喂给 engine 的 ``selected``）。

        返回 ``(refs, selected)``：``refs`` 是勾选的引用（保持数据行序），
        ``selected`` 与它同序重新编号；**无方案时 selected 为 None**——引擎
        沿用 ``ref.files``，行为零变化。

        手动勾选了方案排除的资产时，该资产没有行为结果 → 回退全带（行为
        只对命中资产生效，勾选是 session 级覆盖）。
        """
        indices = sorted(self._checked)
        refs = [self._refs[i] for i in indices]
        if self._profile is None:
            return refs, None
        selected = {}
        for position, index in enumerate(indices):
            selection = self._selections.get(index)
            selected[position] = list(selection.files) \
                if selection is not None \
                else list(getattr(self._refs[index], "files", None) or [])
        return refs, selected

    # ------------------------------------------------------------------
    # 包目录
    # ------------------------------------------------------------------
    def _root_var(self):
        return self._root_combo.currentData() or "HIP"

    def _pkg_name(self):
        # 包名是用户输入、直接进 os.path.join：必须净化（非法字符换 _、
        # 防 ".." 穿越），否则会写出包根之外（见 paths.sanitize_pkg_name）
        return paths.sanitize_pkg_name(self._pkg_edit.text())

    def _on_root_changed(self, *_args):
        """切换包根：$HIP / $JOB 都可自定义输出目录，输入框恒可用。"""
        self._root_path_edit.setEnabled(True)
        self._root_path_btn.setEnabled(True)
        self._on_targets_changed()

    def _on_browse_root(self):
        start = self._root_path_value() or self._hip_dir or os.path.expanduser("~")
        folder = QFileDialog.getExistingDirectory(
            self, "选择包根输出目录", start, QFileDialog.Option.ShowDirsOnly)
        if folder:
            self._root_path_edit.setText(os.path.normpath(folder))

    def _root_path_value(self):
        # 右键复制路径常带首尾引号；strip('"') 已覆盖任意多对引号
        return self._root_path_edit.text().strip().strip('"')

    def _hip_value(self):
        """当前工程目录（$HIP 展开值）；失败返回空串。"""
        # import 在 try 内：无头环境（smoke）没有 hou 模块，按契约返回空串
        try:
            import hou
            value = hou.text.expandString("$HIP").strip().strip('"')
        except Exception:
            return ""
        return os.path.normpath(value) if value else ""

    def _root_dir(self):
        """包根输出目录：输入框留空 = 当前工程目录；填了就用填的。

        2026-11-21 二次反馈：$HIP / $JOB 共用这一输入框，语义相同——
        只是改变打包产物的落点，不靠任何环境变量配置。
        """
        custom = self._root_path_value()
        return os.path.normpath(custom) if custom else self._hip_value()

    def _root_var_value(self):
        """（变量名, 实际输出目录）——给界面与错误提示用，不做可用性判断。

        两个包根共用同一个输出目录输入框；$HIP 自定义目录时参数仍写
        `$HIP/…`（另存 hip 后会话 $HIP 自动指向包目录）。
        """
        return "$" + self._root_var(), self._root_dir()

    def _base_dir(self):
        """包根目录的绝对路径；不是绝对路径时返回空串。"""
        _name, value = self._root_var_value()
        if not value or not os.path.isabs(value):
            return ""
        return os.path.normpath(value.rstrip("\\/"))

    def _package_dir(self):
        return paths.package_dir_abs(self._base_dir(), self._pkg_name())

    def _set_session_job(self):
        """选 $JOB 时把会话 $JOB 指向实际输出目录；返回是否成功。

        2026-11-21：$JOB 不再由外部配置指定。$HIP / $JOB 共用输出目录输入框；
        选 $HIP 时不需要 putenv（另存 hip 后 $HIP 自动指向包目录），选 $JOB 时
        用 ``hou.putenv`` 把**本次 Houdini 会话**的 $JOB 指向该目录，参数前缀
        ``$JOB/<包名>/…`` 与实际包根因此永远同源。工具不修改任何配置文件。
        """
        if self._root_var() != "JOB":
            return True
        import hou
        root = self._root_dir()
        if not root or not os.path.isabs(root):
            self._set_hint("$JOB 路径必须是绝对目录：{!r}".format(root),
                           error=True)
            self._set_status("失败", ok=False)
            self._log("[失败] $JOB 路径不可用：{!r}".format(root))
            return False
        try:
            hou.putenv("JOB", root.replace("\\", "/"))
        except Exception as exc:
            self._set_hint("设置会话 $JOB 失败：{}".format(exc), error=True)
            self._set_status("失败", ok=False)
            self._log("[失败] 设置会话 $JOB 失败：{}".format(exc))
            return False
        self._log("[信息] 本次会话 $JOB = {}（参数前缀与之同源）".format(root))
        return True

    # ------------------------------------------------------------------
    def _set_hint(self, text, error=False):
        self._hint_label.setText(text)
        self._hint_label.setProperty(
            "htTextRole", "error" if error else "muted")
        _repolish(self._hint_label)

    def _log(self, text):
        self._log_view.appendPlainText(text)

    def _log_break(self):
        """新一段输出前补分隔线（2026-12-11 用户反馈：与历史记录分割开）。

        打印框已有内容且末行不是分隔线才补——分隔线出现在上一段输出的
        最后一行之后，下一段（扫描 / 打包 / 压缩）从线后开始，逐次操作
        一眼可分。
        """
        text = self._log_view.toPlainText()
        if not text.strip():
            return
        lines = [line for line in text.splitlines() if line.strip()]
        if lines and lines[-1].strip() == "=" * 56:
            return
        self._log_view.appendPlainText("=" * 56)

    def _set_status(self, text, ok=None):
        """执行状态：ok=True 完成 / ok=False 失败 / None 进行中或中性。"""
        self._status_label.setText(text)
        self._status_label.setProperty(
            "htTextRole", {True: "success", False: "error"}.get(ok, "muted"))
        _repolish(self._status_label)

    # ------------------------------------------------------------------
    def _docs_help_url(self):
        """帮助文档 URL：docs/index.html#package-project。"""
        from pathlib import Path

        docs = (Path(__file__).resolve().parents[3] / "docs" /
                "index.html")
        return docs.as_uri() + "#package-project" if docs.exists() else ""

    def _make_help_button(self):
        """帮助按钮：自绘圆形问号，按品牌 token 上色，点击系统浏览器打开。

        不用 hou.ui.createHelpButton：原生问号图标靠 Houdini 全局样式表
        绘制，本窗口根 htWindow 的品牌 QSS（全局 QPushButton 规则）会把它
        覆盖掉，问号丢失只剩空白按钮（2026-12-08 实测 H22）；自绘按钮在
        品牌主题下稳定可见。无 Houdini 环境（无头测试）同样走这里。
        """
        btn = QPushButton("?")
        btn.setFixedSize(28, 28)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setToolTip("打开帮助文档（Pack Project 章节）")
        # padding: 0 必须显式声明——窗口 QSS 的全局 QPushButton 规则带
        # padding: 0 12px，会把 28px 圆钮的内容区挤成 2px 竖条，问号被
        # 裁剪成「⋮」（2026-12-09 实测复现）
        btn.setStyleSheet(
            "QPushButton {{ padding: 0; background: transparent;"
            " border: 1px solid {LINE}; border-radius: 14px;"
            " color: {TEXT_2}; font-size: 17px; font-weight: 700; }}"
            "QPushButton:hover {{ background-color: {INK_850};"
            " border-color: {LINE_STRONG}; color: {TEXT}; }}"
            "QPushButton:pressed {{ background-color: {INK_900}; }}".format(
                **theme.TOKENS))
        btn.clicked.connect(self._open_help)
        return btn

    # ------------------------------------------------------------------
    def _open_help(self):
        """打开帮助文档（docs/index.html#package-project，默认浏览器）。

        Windows 上 ``webbrowser.open`` / ``os.startfile`` / QDesktopServices
        对本地文件走文档关联，**file:// 的 #锚点会被丢掉**——浏览器停在
        页面顶部而不是 Pack Project 章节（2026-12-11 用户实测）。所以先读
        注册表里的默认浏览器命令行、带完整 URL 直接启动；拿不到再逐级
        退到 QDesktopServices / webbrowser（至少页面能打开）。
        """
        url = self._docs_help_url()
        if not url:
            self._log("[失败] 帮助文档不存在（docs/index.html）")
            return
        opened = self._launch_default_browser(url)
        if not opened:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            opened = QDesktopServices.openUrl(QUrl(url))
        if not opened:
            import webbrowser
            opened = webbrowser.open(url)
        if opened:
            self._log("[信息] 帮助文档：{}".format(url))
        else:
            self._log("[失败] 无法打开浏览器：{}".format(url))

    @staticmethod
    def _launch_default_browser(url):
        """用默认浏览器直接打开完整 URL（file:// 的 #锚点不丢）。

        读 ``HKCU\\...\\UrlAssociations\\https\\UserChoice`` 的 ProgId →
        ``shell\\open\\command``（如 ``"...msedge.exe" --single-argument %1``），
        把 ``%1`` 换成完整 URL 后启动。任何一步拿不到或启动失败返回
        False，调用方走退路——不做任何弹窗，静默降级。
        """
        import subprocess

        try:
            import winreg
            with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\Shell\Associations"
                    r"\UrlAssociations\https\UserChoice") as key:
                progid = winreg.QueryValueEx(key, "ProgId")[0]
            command = winreg.QueryValue(
                winreg.HKEY_CLASSES_ROOT, progid + r"\shell\open\command")
            if "%1" not in command:
                return False
            # 命令模板形如 `"<exe路径>" --single-argument %1`（exe 路径含
            # 空格、带引号）：引号感知地拆出 exe 与参数段，%1 换成 URL
            # 作为独立参数交给 subprocess 重新加引号
            if command.startswith('"'):
                exe, _, rest = command[1:].partition('"')
            else:
                exe, _, rest = command.partition(" ")
            exe = exe.strip()
            if not exe:
                return False
            argv = [exe] + [part for part in
                            rest.replace("%1", " ").replace('"', " ").split()
                            if part] + [url]
            subprocess.Popen(argv, close_fds=True)
            return True
        except OSError:
            return False

    # ------------------------------------------------------------------
    def _on_scan(self):
        import hou

        if self._active_worker() is not None:
            return
        self._log_break()               # 新一段输出与历史记录分割
        # 扫描所有行为的最前面：先切 Manual 更新模式（2026-12-09 用户
        # 约定）——_sync_scene / 场景遍历会触碰重节点，Auto / OnMouseUp
        # 模式下当场重烤卡顿，必须先斩断自动重烤入口。
        self._ensure_manual_update("避免扫描触发自动重烤卡顿")
        self._sync_scene()
        if hou.hipFile.isNewFile():
            self._set_hint("工程还没保存：先保存 hip，$HIP 才有确定的目录。",
                           error=True)
            self._log("[失败] 工程未保存，无法扫描（$HIP 未确定）")
            return
        self._hip_dir = os.path.normpath(hou.text.expandString("$HIP"))
        self._drop_stale_session()
        # 「含空输出路径」勾选已移除（2026-11-20 用户拍板）：未落盘的输出
        # 既不会被复制也不会被改写，列出来只是一行缺失、无可操作价值。
        # 扫描固定只收已落盘输出；collect 的 include_output 参数保留给
        # 无窗口调用/测试。
        include_output = False
        deep_output = self._scan_mode.currentIndex() == 1
        if deep_output:
            self._log("[信息] 深度扫描输出参数：开启（全场景遍历输出参数名）")
        try:
            candidates, skip_stats = collect.gather(
                self._hip_dir, include_output, deep_output)
        except Exception as exc:                  # HOM 读取失败直接报
            self._set_status("失败", ok=False)
            self._log("[失败] 扫描（读取场景）：{}".format(exc))
            return
        self._pending_skip_stats = skip_stats
        self._set_busy(True)
        self._run_label = "扫描中…"          # 暂停/继续恢复文案用（_on_pause）
        self._set_status("—")                # 扫描态由徽章表达，不重复文案
        self._set_scan_badge("扫描中…", "info")
        # 第 8 项：全窗口等待遮罩（marquee 进度条），文件检查在后台线程，
        # 主线程事件循环空闲，动画正常滚动，用户不会误以为卡死。
        self._scan_busy.show_over()
        QApplication.processEvents()
        worker = _ScanWorker(candidates, self._hip_dir, include_output)
        worker.done.connect(self._on_scan_done)
        self._retire_worker(worker)
        self._scan_worker = worker
        worker.start()

    def _on_scan_done(self, refs, skip_stats):
        worker = self._scan_worker
        self._scan_worker = None
        self._scan_busy.hide_over()
        self._set_busy(False)
        pending = getattr(self, "_pending_skip_stats", {}) or {}
        self._pending_skip_stats = {}
        if worker is not None and worker.cancelled:
            self._set_status("已取消", ok=False)
            self._set_scan_badge("扫描不完整", "warning")
            self._log("[失败] 已取消：扫描未完成")
            return
        if isinstance(skip_stats, dict) and skip_stats.get("error"):
            self._set_status("失败", ok=False)
            self._set_scan_badge("扫描失败", "error")
            self._log("[失败] 扫描（检查文件）：{}".format(skip_stats["error"]))
            return
        stats = dict(pending)
        for key, count in (skip_stats or {}).items():
            stats[key] = stats.get(key, 0) + count
        self._refs = list(refs or [])
        self._set_scan_badge("扫描完成", "success")
        import hou as _hou_mod
        try:
            _hp = _hou_mod.hipFile.path()
            self._set_hip_label(
                os.path.basename(_hp) if _hp and
                not _hou_mod.hipFile.isNewFile() else "未保存工程")
        except Exception:
            self._set_hip_label("")
        # 默认勾选全部，唯独「内置资源」组不勾（Houdini 安装目录里的
        # 资源农场本来就有，2026-12-08 用户定稿；可手动勾选）。
        # 有方案时 _apply_profile 会按判定覆盖勾选集合。
        self._checked = collect.default_checked_indices(self._refs)
        if self._profile is not None:
            self._apply_profile()     # 内部已 refresh_targets + update_status
        else:
            self._verdicts = []
            self._selections = {}
            self._refresh_targets()
            self._update_status()
        self._report_scan(stats)

    def _session_matches(self, session):
        """打包会话是否仍属于当前 hip（P1-02：换工程后旧快照必须失效）。"""
        import hou

        return collect.session_matches_hip(
            session, hou.hipFile.path(), hou.hipFile.isNewFile())

    def _drop_stale_session(self):
        if self._pack_session is not None and \
                not self._session_matches(self._pack_session):
            self._pack_session = None

    def _report_scan(self, skip_stats):
        if not self._refs:
            self._log("[失败] 没有扫到可打包的引用"
                      "（只收用户填过的文件引用与已落盘的缓存）")
            return
        missing = [ref for ref in self._refs if ref.missing]
        self._log("[{}] 扫描到 {} 个引用（输入 + 已落盘输出），{} 个文件".format(
            "失败" if missing else "完成", len(self._refs),
            sum(len(ref.files) for ref in self._refs)))
        for ref in missing:
            self._log("[失败] 缺失 {}:{} → {}（手动引用了但文件不存在，"
                      "打包时跳过）".format(ref.node_path, ref.parm_name,
                                            ref.abs_path))
        if skip_stats:
            detail = "、".join(
                "{} {} 个".format(_SKIP_LABELS.get(key, key), count)
                for key, count in sorted(skip_stats.items()))
            self._log("    （另有 {} 个疑似文件路径未列出：{}）".format(
                sum(skip_stats.values()), detail))

    def _on_targets_changed(self, *_args):
        if self._filling:
            return
        self._refresh_targets()
        if self._refs:
            self._update_status()

    def _target_prefix(self):
        """包内目标前缀——由「包根选项」决定（生成方式固定另存）。

        - 包根 ``$JOB`` → ``$JOB/<包名>``：包目录是 ``<$JOB>/<包名>``，
          会话 $JOB 由 ``_set_session_job()`` 在打包时指向实际目录，带包名
          才指向包内；
        - 包根 ``$HIP`` → ``$HIP``（**不带包名**）：hip 另存进
          ``<输出目录>/<包名>/`` 后会话的 $HIP 就变成包目录，再带一层包名
          会得到 ``<包目录>/<包名>/…``（多一级、读取不到）。输出目录可自定义，
          但只改产物落点，参数仍写 ``$HIP/…``。
        """
        return paths.target_prefix(self._root_var(), self._pkg_name())

    def _refresh_targets(self):
        prefix = self._target_prefix()
        base = self._base_dir()
        # 全量布局只喂表格展示（每行「打包后参数值」列要显示每条引用的
        # 落点，勾选与否都要给）。打包门控与 _on_apply 不用这份结果——
        # 冲突按勾选集合单独重算（_selected_conflicts，报告 P2-01）：
        # 全量冲突会让未勾选的问题行也把整次打包堵死，勾选形同虚设。
        # 有方案时 plan 反映行为过滤后的选中文件集（体积统计才对得上），
        # targets 不受影响（行为只作用复制侧）。
        selected = None
        if self._profile is not None and self._selections:
            selected = {}
            for index in range(len(self._refs)):
                selection = self._selections.get(index)
                selected[index] = list(selection.files) \
                    if selection is not None \
                    else list(getattr(self._refs[index], "files", None) or [])
        pre = engine.preflight(
            self._refs, prefix, base, self._pkg_name(), self._hip_dir,
            by_category=True, selected=selected)
        self._targets, self._plan = list(pre.targets), dict(pre.plan)
        self._layout_notes = list(pre.notes)
        self._fill_table()

    def _build_row_map(self):
        """按分组重排表格行：每组一行分隔行 + 组内数据行（相对顺序不变）。

        ``self._row_map`` 是表格行到数据的映射——分隔行 ``("sep", key,
        标签)``、数据行 ``("ref", 数据行号)``。``self._refs/_checked/
        _targets`` 的数据行号语义不变，表格行号一律经此映射换算
        （2026-12-08 用户定稿的分组展示）。分隔行标签含条数与去重体积。
        """
        groups = {}
        needle = (self._search_text or "").strip().lower()
        for index, ref in enumerate(self._refs):
            if needle and not self._ref_matches(ref, needle):
                continue
            groups.setdefault(collect.group_key_for(ref), []).append(index)
        self._row_map = []
        for key, label in collect.DISPLAY_GROUPS:
            indices = groups.pop(key, [])
            if not indices:
                continue
            self._row_map.append(("sep", key, label))
            self._row_map.extend(("ref", index) for index in indices)

    @staticmethod
    def _ref_matches(ref, needle):
        """搜索匹配：节点路径 / 参数名 / 参数现值 / 属性文本（大小写不敏感）。"""
        haystack = " ".join((
            getattr(ref, "node_path", "") or "",
            getattr(ref, "parm_name", "") or "",
            getattr(ref, "raw", "") or "",
            getattr(ref, "abs_path", "") or "",
        )).lower()
        return needle in haystack

    @staticmethod
    def _fmt_size(total):
        """字节数 → 人类可读（GB/MB/KB/B）。"""
        if total >= 1024 ** 3:
            return "{:.2f} GB".format(total / 1024 ** 3)
        if total >= 1024 ** 2:
            return "{:.1f} MB".format(total / 1024 ** 2)
        if total >= 1024:
            return "{:.0f} KB".format(total / 1024)
        return "{} B".format(total)

    def _group_size_text(self, indices):
        """组内全部文件的去重体积（读不到大小的文件按 0 计）。

        ``indices`` 可能过期（refs 换了但表格还没重建）——越界索引直接跳过，
        不让统计刷新炸掉整个窗口。
        """
        files = set()
        for index in indices:
            if 0 <= index < len(self._refs):
                files.update(self._refs[index].files or [])
        total = 0
        for path in files:
            try:
                total += os.path.getsize(path)
            except OSError:
                continue
        return self._fmt_size(total)

    def _set_separator_row(self, row, label, key="", indices=()):
        """分组分隔行：通栏分隔带 + 分类级「全选 / 清空」（SVG01）。

        分隔带是 setSpan 合并全部列的 cell widget：左侧分类名，中间
        「N 项 · 选中 M · 体积」，右侧两个按钮。不合并的话标签挤在 34px
        勾选列里竖排折行、其余列留碎片空格，交替行色还会漏出灰块
        （2026-12-08 用户反馈样式粗糙）。底色 INK_850（主题"分组底"）、
        文字 TEXT_2 加粗；不可选中、不可勾选。

        「全选 / 清空」只作用于本分类（规划稿 §6.2：分类标题提供分类总数、
        选中数、总容量，以及全选 / 清空）。
        """
        holder = QWidget()
        holder.setObjectName("pkgSepHolder")
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(10, 2, 10, 2)
        layout.setSpacing(10)

        name = QLabel(label)
        name.setObjectName("pkgSepName")
        font = name.font()
        font.setBold(True)
        name.setFont(font)
        layout.addWidget(name)

        self._sep_stats[key] = QLabel("")
        self._sep_stats[key].setObjectName("pkgSepStats")
        layout.addWidget(self._sep_stats[key])
        layout.addStretch(1)

        for text, checked in (("全选", True), ("清空", False)):
            button = QPushButton(text)
            button.setObjectName("pkgSepBtn")
            button.setToolTip(
                "只作用于「{}」分类".format(label))
            button.clicked.connect(
                lambda _checked=False, k=key, c=checked:
                self._set_group_checked(k, c))
            layout.addWidget(button)

        self._table.setCellWidget(row, 0, holder)
        self._table.setSpan(row, 0, 1, self._table.columnCount())
        self._sep_indices[key] = tuple(indices)
        self._update_sep_stats(key)

    def _update_sep_stats(self, key):
        """刷新分类分隔行的「N 项 · 选中 M · 体积」。"""
        label = self._sep_stats.get(key)
        if label is None:
            return
        indices = tuple(i for i in self._sep_indices.get(key, ())
                        if 0 <= i < len(self._refs))
        checked = sum(1 for i in indices if i in self._checked)
        label.setText("{} 项 · 选中 {} · {}".format(
            len(indices), checked, self._group_size_text(indices)))

    def _refresh_sep_stats(self):
        """全部分类分隔行的统计（勾选变化时调，不重建表格）。"""
        for key in list(self._sep_stats):
            self._update_sep_stats(key)

    def _set_group_checked(self, key, checked):
        """分类级全选 / 清空：只改本分类的勾选，不影响其他分类。

        规划稿测试用例：「分类全选不会误改其他分类」。
        """
        self._detach_profile_manual()       # 方案 A：分类全选/清空与方案互斥
        indices = tuple(i for i in self._sep_indices.get(key, ())
                        if 0 <= i < len(self._refs))
        if not indices:
            return
        if checked:
            self._checked.update(indices)
        else:
            self._checked.difference_update(indices)
        self._fill_table()
        # 底栏统计（共 N 个引用 · 选中 M · 待复制…）与分隔行选中数一致刷新
        # ——此前只刷分隔行，底栏停留在旧值（2026-12-11 方案 A 重排后暴露：
        # 旧实现被「工作模式下拉」切换的 _apply_profile 副作用掩盖）
        self._update_status()

    @staticmethod
    def _attr_text(ref):
        """属性列文本（SVG01 第 3 列）：形态 + 类型。

        形态走 ``form.form_of`` 派生（不用 ``is_sequence``——UDIM 会误归序列，
        「序列模板但磁盘仅 1 帧」会误归单帧）；类型取扩展名链（``.bgeo.sc``
        整链优先）。
        """
        kind = form.form_of(ref)
        label = {"single": "单帧", "sequence": "序列", "udim": "UDIM",
                 "missing": "缺失"}.get(kind, kind)
        files = getattr(ref, "files", None) or []
        if kind == "udim" and files:
            label = "UDIM · {} 块".format(len(files))
        elif kind == "sequence" and files:
            label = "序列 · {} 帧".format(len(files))
        chain = paths._ext_chain(
            getattr(ref, "raw", "") or getattr(ref, "abs_path", "") or "")
        if chain:
            return "{} · .{}".format(label, chain[0])
        return label

    def _view_data_index(self, row):
        """表格行号 → 数据行号；分隔行 / 越界返回 None。"""
        if 0 <= row < len(self._row_map):
            entry = self._row_map[row]
            if entry[0] == "ref":
                return entry[1]
        return None

    def _data_rows(self, view_rows):
        """一批表格行号 → 数据行号集合（分隔行跳过）。"""
        data = set()
        for row in view_rows:
            index = self._view_data_index(row)
            if index is not None:
                data.add(index)
        return data

    def _fill_table(self):
        self._filling = True
        self._table.setUpdatesEnabled(False)
        self._table.clearSpans()                # 旧分隔带不随行数清掉
        self._sep_stats = {}
        self._sep_indices = {}
        self._build_row_map()
        self._table.setRowCount(len(self._row_map))
        for row, entry in enumerate(self._row_map):
            if entry[0] == "sep":
                key = entry[1]
                indices = [e[1] for e in self._row_map
                           if e[0] == "ref" and
                           collect.group_key_for(self._refs[e[1]]) == key]
                self._set_separator_row(row, entry[2], key, indices)
                continue
            data_index = entry[1]
            ref = self._refs[data_index]
            check = QTableWidgetItem("")
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled
                           | Qt.ItemIsSelectable)
            check.setCheckState(
                Qt.Checked if data_index in self._checked else Qt.Unchecked)
            # 成功色判定（2026-12-07 用户拍板重新梳理）：两个条件同时满足
            # ① 参数写法可移植（$HIP/$JOB 相对形式或纯相对路径，paths.
            #    is_portable_ref）——文件物理在 $HIP 内但参数写绝对路径的
            #    行不给成功色（写法本身不可移植，打包要靠改写才能搬走）；
            # ② 文件存在（不缺失）——缺失行直接红色，轮不到成功色。
            portable = paths.is_portable_ref(ref.raw)
            if ref.missing:
                # 类型列并入状态列后，缺失行保留 缓存/引用 前缀（kind 信息）
                state_text = "{}缺失".format(
                    "缓存" if ref.kind == "output" else "引用")
                color = QColor(theme.color("ERROR_TEXT"))
            elif getattr(ref, "expr_locked", False):
                # sopoutput 被用户接管成表达式：文件照常复制，落写时恢复
                # 默认表达式并切 file（filemethod=1）——状态列说明这个动作。
                # 写法是表达式源码、不是静态路径，条件①无法判定，且打包会
                # 替换用户表达式——统一警告色，不再按 in_hip 给成功色
                state_text = ("$HIP 内 · " if ref.in_hip else "") + \
                    "表达式接管 · {} 个文件".format(len(ref.files))
                color = QColor(theme.color("WARNING_TEXT"))
            elif ref.rewrite_dir:
                # 缓存目录行按写法分层：basedir 是 $HIP/$JOB 相对写法才标
                # 成功色（2026-11-20 用户反馈：basedir=$HIP/geo 的行看不出
                # 区别；2026-12-07 改成功色后，成功色语义再收紧为「写法
                # 可移植 + 文件存在」，绝对写法的 basedir 用正文色）。
                state_text = ("$HIP 内 · " if ref.in_hip else "") + \
                    "缓存目录 · {} 帧".format(len(ref.files))
                color = QColor(
                    theme.color("SUCCESS_TEXT" if portable else "TEXT"))
            else:
                if ref.token == paths.UDIM_TOKEN:
                    source_text = "UDIM {} 块".format(len(ref.files))
                elif ref.is_sequence:
                    source_text = "序列 {} 帧".format(len(ref.files))
                else:
                    source_text = "{} 个文件".format(len(ref.files))
                state_text = "{} · {}".format(
                    "$HIP 内" if ref.in_hip else "包外", source_text)
                color = QColor(
                    theme.color("SUCCESS_TEXT" if portable else "TEXT"))
            # $HH/$HFS 指向 Houdini 安装目录的内置资源（如 $HH/geo/defgeo.bgeo
            # 默认几何体），不是工程素材；按用户要求仍列出，但状态列标「内置」
            # 便于识别，避免误以为需要随包搬运。
            if getattr(ref, "builtin", False):
                state_text = "内置 · " + state_text
            if not ref.parm_name:
                # HDA 定义文件行（无参数可改写，仅复制进 hda/ 分类）
                state_text = "HDA 定义 · " + state_text
            cells = [
                check,
                QTableWidgetItem(ref.node_path),
                QTableWidgetItem(ref.parm_name),
                QTableWidgetItem(self._attr_text(ref)),
                QTableWidgetItem(ref.raw),
                QTableWidgetItem(self._targets[data_index]
                                 if ref.parm_name and
                                 data_index < len(self._targets) else ""),
                QTableWidgetItem(state_text),
            ]
            for cell in cells[1:]:
                cell.setForeground(color)
            tip = "双击跳转到节点；右键可打开原路径"
            if getattr(ref, "builtin", False):
                tip = ("Houdini 安装目录内置资源（$HH/$HFS），非工程素材；"
                       "取消勾选即可不打包。\n" + tip)
            if getattr(ref, "expr_tail", ""):
                tip = ("文件名里的表达式原样保留，打包只换目录、表达式继续"
                       "逐帧生效。\n" + tip)
            if getattr(ref, "expr_locked", False):
                tip = ("sopoutput 被用户表达式接管：打包时恢复 Houdini 默认"
                       "表达式、切换直接模式（filemethod=1），把包内路径写进"
                       " file（$F 逐帧语义保留）——自定义表达式会被替换。\n"
                       + tip)
            for column, cell in enumerate(cells):
                # tooltip 按单元项挂载，只在悬停打包项时显示（用户反馈：
                # 表格级 tooltip 会在空白区域也弹，干扰视线）
                cell.setToolTip(tip)
                self._table.setItem(row, column, cell)
        self._table.setUpdatesEnabled(True)
        # 行高跟随当前字号（缩放后重扫的场景行数会变，新行也要套用）
        self._table.resizeRowsToContents()
        self._filling = False
        # 表格按 _checked 重建完，表头全选框要立刻与之一致：只调 _fill_table
        # 不调 _update_status 的调用方（如离屏截图脚本直接灌演示数据）否则
        # 会看到上一次的表头状态（6 行勾 5 行、表头却显示未勾）
        self._sync_header_check()

    def _on_item_changed(self, item):
        if self._filling or item.column() != _COL_CHECK:
            return
        data_index = self._view_data_index(item.row())
        if data_index is None:
            return                              # 分隔行不可勾选
        checked = item.checkState() == Qt.Checked
        # Windows 文件夹语义：选中多行后点其中一行的勾选框，整批一起切换。
        # 选区快照在鼠标按下时记录（点勾选框会改变 selection，不能在这里
        # 读 selectionModel——那时通常只剩刚点的那一行）。批量行号是表格
        # 行号，换算成数据行号后再比对。
        batch = getattr(self, "_check_batch_rows", None)
        self._check_batch_rows = None
        if batch and len(batch) > 1:
            data_batch = self._data_rows(batch)
            if data_index in data_batch and len(data_batch) > 1:
                self._set_rows_checked(batch, checked)
                return
        self._detach_profile_manual()       # 方案 A：手动勾选与方案互斥
        if checked:
            self._checked.add(data_index)
        else:
            self._checked.discard(data_index)
        self._update_status()

    def _selected_rows(self):
        """当前选中的行号集合（ExtendedSelection 下可多行）。"""
        model = self._table.selectionModel()
        if model is None:
            return set()
        return {index.row() for index in model.selectedIndexes()
                if 0 <= index.row() < self._table.rowCount()}

    def _set_rows_checked(self, rows, checked):
        """批量设置勾选状态；_filling 屏蔽 itemChanged 避免逐行回灌。

        ``rows`` 是表格行号（可含分隔行，跳过）；勾选集合按数据行号记。
        """
        self._detach_profile_manual()       # 方案 A：空格/拖拽批切与方案互斥
        self._filling = True
        for row in rows:
            data_index = self._view_data_index(row)
            if data_index is None:
                continue                        # 分隔行不可勾选
            cell = self._table.item(row, _COL_CHECK)
            if cell is not None:
                cell.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            if checked:
                self._checked.add(data_index)
            else:
                self._checked.discard(data_index)
        self._filling = False
        self._update_status()

    def _toggle_selected_rows(self):
        """空格键：选中行全勾则整批取消，否则整批勾选（Windows 语义）。"""
        rows = self._selected_rows()
        data_rows = self._data_rows(rows)
        if not data_rows:
            return
        self._set_rows_checked(rows, not data_rows.issubset(self._checked))

    def _on_header_clicked(self, section):
        """点表头勾选列：全选 / 全不选（表头三态复选框，全勾时点了变全不选）。"""
        if section != _COL_CHECK:
            return
        self._set_all_checked(len(self._checked) < len(self._refs))

    def _sync_header_check(self):
        """表头全选框跟随勾选集合：全未勾 / 全勾 / 部分勾选（三态）。

        只数数据行：``_checked`` 以数据行号记账（分隔行不参与勾选），
        测试或异常路径下可能留着越界的旧行号，不能让它把「全勾」算成
        「部分勾选」。
        """
        total = len(self._refs)
        count = sum(1 for index in range(total) if index in self._checked)
        if count == 0:
            state = Qt.Unchecked
        elif count == total:
            state = Qt.Checked
        else:
            state = Qt.PartiallyChecked
        self._check_header.set_check_state(state)

    def _set_all_checked(self, checked):
        self._detach_profile_manual()       # 方案 A：表头全选与方案互斥
        self._checked = set(range(len(self._refs))) if checked else set()
        self._filling = True
        for row, entry in enumerate(self._row_map):
            if entry[0] != "ref":
                continue                        # 分隔行无勾选框
            cell = self._table.item(row, _COL_CHECK)
            if cell is not None:
                cell.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self._filling = False
        self._update_status()

    def _selected_refs(self):
        return [ref for index, ref in enumerate(self._refs)
                if index in self._checked]

    def _set_hip_label(self, text):
        """当前工程标签（SVG01「当前工程 shot_v001.hip」）。"""
        if not hasattr(self, "_hip_label"):
            return
        self._hip_label.setText(text or "")

    def _update_result_stats(self):
        """扫描结果统计行（SVG01「15 个引用 · 14 个默认选中 · 1 个缺失」）。"""
        if not hasattr(self, "_result_stats"):
            return
        total = len(self._refs)
        checked = len(self._checked)
        missing = sum(1 for ref in self._refs if ref.missing)
        parts = ["{} 个引用".format(total), "{} 个已选中".format(checked)]
        if missing:
            parts.append("{} 个缺失".format(missing))
        self._result_stats.setText(" · ".join(parts))
        # 搜索过滤时提示当前显示数
        if self._search_text:
            shown = sum(1 for e in self._row_map if e[0] == "ref")
            self._result_stats.setText(
                "{} · 搜索命中 {} / {}".format(
                    self._result_stats.text(), shown, total))

    def _set_scan_badge(self, text, role="muted"):
        if not hasattr(self, "_scan_badge"):
            return
        self._scan_badge.setText(text or "")
        self._scan_badge.setProperty("htTextRole", role)
        _repolish(self._scan_badge)

    def _selected_conflicts(self):
        """只按勾选引用重算布局冲突（报告 P2-01）。

        冲突门控与勾选语义一致：未勾选的问题行（缓存文件越出 basedir、
        同源多目标等）不得阻断其余引用的打包。engine.preflight 是纯路径
        计算、无文件系统 IO，勾选每次变更重算成本可忽略。
        """
        refs, selected = self._selected_map()
        if not refs:
            return []
        pre = engine.preflight(
            refs, self._target_prefix(), self._base_dir(),
            self._pkg_name(), self._hip_dir, by_category=True,
            selected=selected)
        return pre.conflicts

    def _update_status(self):
        refs = self._selected_refs()
        # 表头全选框是勾选集合的派生态：每次勾选变化都从这里同步，单一批
        # 量/右键/空格/表头各条路径不必各自记得去改它
        self._sync_header_check()
        # 用纯函数按当前勾选重算：取消勾选某项后，它的文件立刻从"待复制
        # 文件数/体积"里消失（用户反馈该项曾不更新）。plan 的键可能与
        # ref.files 大小写/分隔符不同，用 normcase 匹配兜底。
        count, total_size = collect.selection_summary(
            self._refs, self._checked, self._plan)
        parts = ["共 {} 个引用".format(len(self._refs)),
                 "选中 {}".format(len(refs)),
                 "待复制 {} 个文件（{}）".format(count,
                                                paths.human_size(total_size))]
        builtin_count = sum(1 for ref in self._refs
                            if getattr(ref, "builtin", False))
        if builtin_count:
            parts.append("内置 {} 个（$HH/$HFS，非工程素材）".format(
                builtin_count))
        if self._layout_notes:
            parts.append("重名已改名 {} 处".format(len(self._layout_notes)))
        # 冲突只算勾选引用（P2-01）：取消勾选问题行即解锁打包
        conflicts = self._selected_conflicts()
        if conflicts:
            parts.append("布局冲突 {} 处（禁止打包）".format(len(conflicts)))
        self._set_hint(" · ".join(parts), error=bool(conflicts))
        self._refresh_sep_stats()
        self._update_result_stats()
        if hasattr(self, "_save_profile_btn"):
            self._save_profile_btn.setEnabled(
                bool(self._refs) and self._active_worker() is None)
        self._apply_btn.setEnabled(bool(refs) and not conflicts)
        # 「打包」/「打包+zip」是两个平级选项：只要勾选了引用且布局无冲突
        # 就都可用；后者不需要先单独打包一次（自动压缩在打包成功后触发）。
        self._zip_btn.setEnabled(bool(refs) and not conflicts)
        self._zip_btn.setToolTip(
            "执行打包，并在成功后自动把包目录压成 <包根>/<包名>.zip"
            "（无需再点一次）")
        # 报告只读当前扫描列表，不看勾选/冲突：有结果就可用
        self._report_btn.setEnabled(bool(self._refs))

    # ------------------------------------------------------------------
    # 行操作
    # ------------------------------------------------------------------
    def _ref_at(self, index):
        data_index = self._view_data_index(
            index.row() if index is not None else -1)
        if data_index is not None:
            return self._refs[data_index]
        return None

    def _on_row_activated(self, index):
        ref = self._ref_at(index)
        if ref is not None:
            self._jump_to_node(ref)

    def _on_context_menu(self, pos):
        index = self._table.indexAt(pos)
        ref = self._ref_at(index)
        rows = self._selected_rows()
        if not rows:
            return
        menu = QMenu(self)
        label = "所选 {} 项".format(len(rows)) if len(rows) > 1 else "该项"
        menu.addAction("勾选" + label,
                       lambda: self._set_rows_checked(rows, True))
        menu.addAction("取消勾选" + label,
                       lambda: self._set_rows_checked(rows, False))
        menu.addAction("反选" + label,
                       lambda: self._invert_rows(rows))
        if ref is not None:
            menu.addSeparator()
            menu.addAction("跳转到节点", lambda: self._jump_to_node(ref))
            menu.addAction("在资源管理器中打开原路径",
                           lambda: self._reveal_source(ref))
        menu.exec(self._table.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def _invert_rows(self, rows):
        """反选指定行（右键批量操作；行号是表格行号，分隔行跳过）。"""
        self._filling = True
        for row in rows:
            data_index = self._view_data_index(row)
            if data_index is None:
                continue
            checked = data_index not in self._checked
            cell = self._table.item(row, _COL_CHECK)
            if cell is not None:
                cell.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            if checked:
                self._checked.add(data_index)
            else:
                self._checked.discard(data_index)
        self._filling = False
        self._update_status()

    # ---- 表格字号缩放（Ctrl+滚轮，仅本窗口会话内生效） ----
    _FONT_MIN_PT = 7
    _FONT_MAX_PT = 24

    def _table_pt(self):
        """当前表格字号（字体对象是唯一事实源，不另设缓存）。"""
        pt = self._table.font().pointSize()
        return pt if pt > 0 else self._table_default_pt

    def _set_table_pt(self, pt):
        pt = max(self._FONT_MIN_PT, min(self._FONT_MAX_PT, int(pt)))
        if pt == self._table.font().pointSize():
            return
        font = self._table.font()
        font.setPointSize(pt)
        self._table.setFont(font)
        self._table.resizeRowsToContents()
        self._set_hint("表格字号：{}pt（7–24，Ctrl+滚轮或右键调整）".format(pt))

    def eventFilter(self, obj, event):  # noqa: N802 — Qt 命名约定
        if obj is self._table.viewport():
            if event.type() == QEvent.Wheel \
                    and event.modifiers() & Qt.ControlModifier:
                delta = event.angleDelta().y()
                if delta:
                    self._set_table_pt(self._table_pt() +
                                       (1 if delta > 0 else -1))
                return True
            # 点勾选框「按下」时先记下选区：Qt 会在点击时把 selection 收
            # 到当前行，itemChanged 触发时再读就只剩一行了。
            if event.type() == QEvent.MouseButtonPress \
                    and event.button() == Qt.LeftButton:
                hit = self._table.indexAt(event.pos())
                self._check_batch_rows = (
                    self._selected_rows()
                    if hit.isValid() and hit.column() == _COL_CHECK else set())
            return super().eventFilter(obj, event)
        if obj is self._table and event.type() == QEvent.KeyPress:
            if event.key() == Qt.Key_Space:
                self._toggle_selected_rows()
                return True
            if event.key() == Qt.Key_A \
                    and event.modifiers() & Qt.ControlModifier:
                self._table.selectAll()
                return True
        return super().eventFilter(obj, event)

    def _ensure_manual_update(self, why):
        """切更新模式到 Manual（已 Manual 不动、不重复记）。

        **setter 是 hou.setUpdateMode**：updateModeSetting 是只读 getter，
        传参会 TypeError——一版误当 setter 且 try/except 吞错，真机才
        暴露（hython 验证 setUpdateMode 读回正确）。
        """
        try:
            import hou
            if hou.updateModeSetting() != hou.updateMode.Manual:
                hou.setUpdateMode(hou.updateMode.Manual)
                self._log("[信息] 更新模式已切到 Manual（{}），"
                          "需要恢复在播放条选回".format(why))
        except Exception as exc:
            self._log("[失败] 切 Manual 更新模式失败：{}".format(exc))

    def _jump_to_node(self, ref):
        from houtools.ui import networknav
        # 跳到重节点（filecache/sim/karma 等）时，Auto Update / OnMouseUp
        # 模式都会当场重烤、界面卡住（2026-11-20 用户实测）——跳转前
        # 无条件切 Manual。
        self._ensure_manual_update("避免跳转后自动重烤卡顿")
        networknav.jump_to_node(ref.node_path, prefix="Pack Project")

    def _source_path(self, ref):
        if ref.files:
            return ref.files[0]
        return ref.abs_path

    def _reveal_source(self, ref):
        path = self._source_path(ref)
        if not path:
            notify.warning("该行没有可打开的磁盘路径")
            return
        try:
            reveal.reveal(path)
        except OSError as exc:
            notify.error("打开失败：{}".format(exc))
            return
        self._set_hint("已在资源管理器中定位：{}".format(path))

    # ------------------------------------------------------------------
    # 打包（复制在后台线程；改写/保存回主线程）
    # ------------------------------------------------------------------
    def _on_apply(self, with_zip=False):
        import hou

        if self._active_worker() is not None:
            return
        base = self._base_dir()
        if not base:
            name, value = self._root_var_value()
            reason = "未设置" if not value else "不是绝对路径"
            self._set_hint("包根目录不可用：{} = {!r}（{}）。".format(
                name, value, reason), error=True)
            self._set_status("失败", ok=False)
            self._log("[失败] 包根目录不可用：{} = {!r}（{}）".format(
                name, value, reason))
            return
        refs, selected = self._selected_map()
        if not refs:
            self._set_hint("没有勾选的引用。", error=True)
            return
        pkg = self._pkg_name()
        root = self._root_var()
        package_dir = paths.package_dir_abs(base, pkg)
        prefix = self._target_prefix()
        # 只对勾选的引用算布局（报告 P2-01）：先按勾选筛选、再算冲突，
        # 未勾选的问题行（缓存文件越出 basedir、同源多目标等）不再阻断
        # 整次打包。布局按同一集合生成：targets 与 refs 天然同序一一对应
        # （改写按 zip(refs, targets) 消费）、plan 只含勾选引用的文件；
        # 包根/包名变化后按当前值重算，复制目标与参数改写目标来自同一份
        # 映射（报告 P1-01）。有方案时 plan 反映行为过滤后的选中文件集，
        # **targets 不变**（行为只作用复制侧，参数照旧改写）。
        pre = engine.preflight(
            refs, prefix, base, pkg, self._hip_dir, by_category=True,
            selected=selected)
        all_targets, plan, _notes, conflicts = (
            pre.targets, pre.plan, pre.notes, pre.conflicts)
        if conflicts:
            self._log_view.clear()
            self._log("[失败] 打包布局有冲突，已中止（未复制/改写任何文件）：")
            for text in conflicts:
                self._log("  - " + text)
            self._set_status("失败", ok=False)
            self._set_hint("布局冲突 {} 处：详见下方执行结果".format(
                len(conflicts)), error=True)
            return
        targets = list(all_targets)
        mode_text = "另存到包目录（原工程不动）"
        root_label = "$" + root
        # 确认弹窗按用户拍板精简（2026-11-21）：生成方式固定、去掉所有
        #「环境变量指定 / 会话变量 / 持久化」文字，只说落点与参数改写。
        # 包根只有 $HIP / $JOB 两种，都是变量写法（随包可移植）。
        path_text = "改写 {} 个参数为 {} 下的相对路径".format(
            len(refs), root_label)
        if root == "HIP" and self._root_path_value():
            # $HIP 自定义输出目录：只改产物落点，参数写法不变（另存 hip 后
            # 会话 $HIP 自动指向包目录）。写进弹窗，避免用户误以为前缀会变。
            path_text += "（另存 hip 后 $HIP 会指向该包目录）"
        zip_text = ("，完成后自动生成 {}".format(pkg + ".zip")
                    if with_zip else "")
        if not dialogs.question(
                self, "打包工程",
                "将把 {} 个文件复制到\n{}\n\n并按文件类型归入官方工程目录"
                "（geo/tex/render/…），{}{}。".format(
                    len(plan), package_dir, path_text, zip_text)):
            self._zip_after_apply = False
            return
        # 用户确认后才记住「打包完自动压缩」：取消打包不留任何副作用
        self._zip_after_apply = bool(with_zip)
        self._log_view.clear()
        # 用户确认后才改会话变量：取消打包不留下任何副作用。放在 clear
        # 之后，成功/失败的 [信息] 日志才会留在结果面板里。
        if not self._set_session_job():
            # $JOB 会话变量没设成：本次打包中止，连同「打包+zip」标志一并
            # 清掉——否则下一次普通「打包」成功时会读到残留标志意外自动
            # 压缩（_maybe_auto_zip 声明要防的失效模式，2026-12-02 审查）
            self._zip_after_apply = False
            return
        if root == "HIP" and self._root_path_value():
            self._log("[信息] $HIP 输出目录 = {}（另存后会话 $HIP 指向包目录，"
                      "参数仍写 $HIP/…）".format(base))
        self._log("[开始] 包目录：{}".format(package_dir))
        if self._zip_after_apply:
            self._log("[信息] 打包+zip：打包完成后将自动压缩，无需再点一次。")
        missing = [ref for ref in refs if ref.missing]
        for ref in missing:
            self._log("[失败] 缺失 {}:{} → {}（手动引用了但文件不存在，"
                      "已跳过）".format(ref.node_path, ref.parm_name,
                                        ref.abs_path))

        self._set_busy(True)
        self._run_label = "打包中…"
        self._set_status(self._run_label)
        # 开始新的打包：旧的会话记录立即作废（失败/取消后 zip 不可用）
        self._pack_session = None
        source_hip = "" if hou.hipFile.isNewFile() else hou.hipFile.path()
        self._apply_ctx = {"refs": refs, "targets": targets,
                           "selected": selected,
                           "missing": missing, "total": len(plan),
                           "base": base, "pkg": pkg,
                           "package_dir": package_dir,
                           "source_hip": source_hip,
                           "mode_text": mode_text, "prefix": prefix,
                           "plan": dict(plan), "notes": list(_notes)}
        worker = _CopyWorker(plan)
        worker.progress.connect(self._on_copy_progress)
        worker.done.connect(self._on_copy_done)
        self._retire_worker(worker)
        self._copy_worker = worker
        worker.start()

    def _on_copy_progress(self, copied, total):
        self._set_hint("复制 {}/{} …".format(copied, total))

    def _on_copy_done(self, copied, failures):
        worker = self._copy_worker
        self._copy_worker = None
        ctx = self._apply_ctx or {}
        self._apply_ctx = None
        refs = ctx.get("refs", [])
        targets = ctx.get("targets", [])
        total = ctx.get("total", 0)
        self._set_busy(False)
        self._update_status()

        if worker is not None and worker.cancelled:
            self._zip_after_apply = False
            self._set_status("已取消", ok=False)
            self._log("[失败] 已取消：复制 {}/{}".format(copied, total))
            notify.info("打包已取消")
            return

        for source, reason in failures:
            self._log("[失败] 复制 {}：{}".format(source, reason))
        self._log("[信息] 复制完成 {}/{}".format(copied, total))
        failed_sources = {source for source, _reason in failures}

        # 改写 / 内嵌 / 另存统一走 engine（无 Qt，批量与单工程共用同一套
        # 判定）。selected 是行为过滤后的选中文件集：空集 → 不改写参数。
        selected = ctx.get("selected")
        rewrite_result = engine.rewrite(
            refs, targets, failed_sources, selected=selected)
        rewritten = rewrite_result.rewritten
        rewrite_failures = rewrite_result.failures
        skipped = rewrite_result.skipped
        expr_reclaimed = rewrite_result.expr_reclaimed
        for text in rewrite_failures:
            self._log("[失败] 改写 {}".format(text))
        for node_path in expr_reclaimed:
            self._log("[信息] {} 的 sopoutput 是表达式接管：已恢复默认表达式"
                      "并改走 file（filemethod=1），包内路径已写入".format(
                          node_path))
        for ref in rewrite_result.no_files:
            # 行为后零文件：参数不改写（保留原路径），包内无该资产文件
            self._log("[信息] {}:{} 未选中任何文件（行为降级/指定帧不存在），"
                      "参数未改写".format(ref.node_path, ref.parm_name))

        # HDA 定义内嵌（2026-12-08 用户定稿）：HDA 文件复制进包只是带走
        # 了文件，hip 里没有"从哪加载"的参数可改写——跨机器打开时定义
        # 加载不到，资产仍是丢失态。把定义内嵌进打包 hip（Embedded），
        # 打开打包工程不再依赖原 .hda 文件；包内 hda/ 目录的文件保留，
        # 作为继续编辑的源文件。
        embed_result = engine.embed_hda(refs, selected=selected)
        embedded, embed_failures = (embed_result.embedded,
                                    embed_result.failures)
        for text in embed_failures:
            self._log("[失败] 嵌入 HDA 定义 {}".format(text))
        if embedded:
            self._log("[信息] 已内嵌 HDA 定义 {} 个：打开打包工程不再依赖"
                      "原 .hda 文件".format(len(embedded)))
        elif any(not ref.parm_name for ref in refs):
            self._log("[失败] 嵌入 HDA 定义 0 个（有 HDA 行但全部失败）")

        saved_path, save_error = engine.save_scene(
            ctx.get("base", ""), ctx.get("pkg", ""))
        if save_error:
            self._log("[失败] 保存工程：{}".format(save_error))
        elif saved_path:
            self._log("[完成] 工程已保存：{}".format(saved_path))
            # 另存把会话切到包内 hip：同步场景指纹，否则 _scene_poll 会把
            # 这次打包内部的 save-as 误判成「用户切换工程」，清空列表并
            # 作废 _pack_session（紧接着的自动压缩就不可用了）。
            self._scene_sig = self._current_scene_sig()

        missing = ctx.get("missing", [])
        ok = not (failures or rewrite_failures or save_error or missing)
        summary = "复制 {}/{} 个文件，改写 {}/{} 个参数".format(
            copied, total, rewritten, len(refs))
        if missing:
            summary += "，缺失 {} 个".format(len(missing))
        if skipped:
            summary += "，跳过 {} 个（其文件复制失败）".format(skipped)
        if expr_reclaimed:
            summary += "，{} 个接管表达式已收回".format(len(expr_reclaimed))
        if ok:
            # 只有整条链路成功才登记会话；zip 只认这份记录（P1-02）
            self._pack_session = {
                "base": ctx.get("base", ""),
                "pkg": ctx.get("pkg", ""),
                "package_dir": ctx.get("package_dir", ""),
                "source_hip": ctx.get("source_hip", ""),
                "saved_hip": saved_path or ctx.get("source_hip", ""),
            }
            self._set_status("完成", ok=True)
            self._log("[完成] " + summary)
            notify.success("打包完成：" + summary)
        else:
            self._pack_session = None
            self._set_status("失败", ok=False)
            self._log("[失败] " + summary + "（原因见上）")
            notify.error("打包有失败项：" + summary)
        self._update_status()
        self._set_hint(summary + " · 详见下方执行结果")
        # 第 2 项：把本次打包明细写成日志文件放进包目录（随包一起交付）
        all_failures = (["复制 {}：{}".format(s, r) for s, r in failures]
                        + ["改写 " + t for t in rewrite_failures])
        if save_error:
            all_failures.append("保存工程：" + save_error)
        self._write_package_log(ctx, refs, targets, summary, all_failures)
        # 打包日志已落盘，此时压缩才能把它一并归档
        self._maybe_auto_zip(ok)

    def _open_package_folder(self, package_dir):
        """打包成功后在资源管理器打开包目录（失败只记面板，不打断）。

        复用 ui/reveal：目录走 os.startfile；路径不存在/系统拒绝只记面板，
        不改变打包成功/失败判定（同「输出扫描报告」的定位约定）。
        """
        if not package_dir or not os.path.isdir(package_dir):
            return
        try:
            reveal.reveal(package_dir)
            self._log("[信息] 已打开包目录：{}".format(package_dir))
        except OSError as exc:
            self._log("[警告] 包目录已生成，但资源管理器打开失败：{}".format(
                exc))

    def _maybe_auto_zip(self, ok):
        """打包成功后的收尾（在日志落盘之后调用）。

        普通「打包」：成功后直接打开包目录；「打包+zip」：走自动压缩，
        包目录留到压缩完成回调里再打开。只在用户点了「打包+zip」且整条
        链路成功时压缩；失败/取消都清标志，避免下一次普通「打包」被
        连带压缩。
        """
        if not self._zip_after_apply:
            if ok:
                self._open_package_folder(
                    (self._pack_session or {}).get("package_dir", ""))
            return
        self._zip_after_apply = False
        if not ok or self._pack_session is None:
            self._log("[信息] 打包未完成，已跳过自动压缩。")
            return
        self._log("[信息] 打包完成，开始自动压缩…")
        self._on_zip()

    def _write_package_log(self, ctx, refs, targets, summary, failures):
        """把打包明细写到包目录内的打包日志（失败不影响打包结果）。

        文件名以 Houdini 版本 + 工程名开头（2026-12-11 用户反馈）：
        ``H<版本>_<工程名>_pack_log.txt``，例如 ``H22.0.429_shot_v001_pack_log.txt``
        ——接手人一眼看出打包用的版本与来源工程。

        日志随包目录一起存在，zip 生成时会被一并归档；写入失败只在结果面板
        记一条，不改变打包成功/失败的判定。行为降级段落（设计文档 §9）由
        ``engine.build_report`` 追加——接手人看报告就懂包为什么不完整。
        """
        package_dir = ctx.get("package_dir", "")
        if not package_dir or not os.path.isdir(package_dir):
            return
        try:
            import hou
            from datetime import datetime
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            text = engine.build_report(
                refs=refs, targets=targets, plan=ctx.get("plan", {}),
                package_dir=package_dir, package_name=ctx.get("pkg", ""),
                mode_text=ctx.get("mode_text", ""), prefix=ctx.get("prefix", ""),
                stats="[{}] {}".format("完成" if self._pack_session else "失败",
                                       summary),
                failures=failures, notes=ctx.get("notes", []),
                houdini_version=hou.applicationVersionString(),
                behavior_notes=self._behavior_report_lines(ctx))
            text = stamp + " 由开源工具 HouTools · Pack Project 打包生成\n" + text
            # 文件名：H<版本>_<工程名>_pack_log.txt（工程名替换非法字符）
            project = re.sub(r'[\\/:*?"<>|]', "_", self._project_name())
            log_path = os.path.join(
                package_dir,
                "H{}_{}_pack_log.txt".format(
                    hou.applicationVersionString(), project or "pack"))
            error = engine.write_report(log_path, text)
            if error:
                self._log("[失败] 写打包日志失败：{}".format(error))
            else:
                self._log("[信息] 打包日志已写入：{}".format(log_path))
        except OSError as exc:
            self._log("[失败] 写打包日志失败：{}".format(exc))

    def _behavior_report_lines(self, ctx):
        """本次打包涉及的行为记录行（按 ctx 的 refs 重新编号）。

        ``_selections`` 按数据行号索引，``ctx["refs"]`` 是勾选子集——这里按
        节点路径 + 参数名反查，保证报告里的行为段落与实际打包的资产对应。
        """
        if not self._selections:
            return []
        keys = {(getattr(ref, "node_path", ""),
                 getattr(ref, "parm_name", ""))
                for ref in ctx.get("refs", [])}
        picked = {}
        for index, selection in self._selections.items():
            for note in selection.notes:
                if (note.node_path, note.parm_name) not in keys:
                    continue
                picked.setdefault((note.node_path, note.parm_name),
                                  []).append(note)
        lines = []
        for notes in picked.values():
            for note in notes:
                if note.kind == "default" and not any(
                        n.kind in ("applied", "no_files") for n in notes):
                    continue        # 默认全部打包且未降级：不占报告篇幅
                lines.append(note.render())
        return lines

    # ------------------------------------------------------------------
    def _project_name(self):
        """工程名（hip 文件名主干）：报告等派生文件命名用。

        hou.hipFile.path() 取主干；未保存工程（untitled.hip / 无 hou）
        用工程目录名兜底，再回落 ``ht_package``（同 default_package_name
        的回落约定）。"""
        hip = ""
        try:
            import hou
            hip = hou.hipFile.path() or ""
        except Exception:
            hip = ""
        if hip and not os.path.basename(hip).startswith("untitled"):
            stem = os.path.splitext(os.path.basename(hip))[0]
            if stem:
                return stem
        if self._hip_dir:
            stem = os.path.basename(os.path.normpath(self._hip_dir))
            if stem:
                return stem
        return paths.PACKAGE_DIR

    def _on_report(self):
        """「输出扫描报告」：把当前扫描列表按 丢失/包含 两段写成
        `<工程名>_扫描报告.txt`，落到包目录 <包根>/<包名>/（与
        package_log.txt 同目录，随包一起归档）。首部风格与打包日志一致；
        写完把文件路径打印到控制台（用户点名），并打开所在文件夹选中该
        文件。只输出报告：不改文件、不写参数，重复点击覆盖。"""
        if not self._refs:
            return
        base = self._base_dir()
        if not base:
            name, value = self._root_var_value()
            msg = "包根目录不可用：{} = {!r}（不是绝对路径），报告未输出。".format(
                name, value)
            self._set_hint(msg, error=True)
            self._log("[失败] " + msg)
            return
        pkg = self._pkg_name()
        project = self._project_name()
        package_dir = os.path.join(base, pkg)
        report_path = os.path.join(
            package_dir, "{}_扫描报告.txt".format(project))
        output_dir_note = self._root_path_value()
        meta_lines = [
            "工程目录 : {}".format(self._hip_dir or "(未知)"),
            "包根     : ${}{}".format(
                self._root_var(),
                "（输出目录 {}）".format(output_dir_note)
                if output_dir_note else ""),
            "包名     : {}".format(pkg),
            "包目录   : {}".format(package_dir),
        ]
        title = "{} 由开源工具 HouTools · Pack Project 生成".format(
            time.strftime("%Y-%m-%d %H:%M:%S"))
        try:
            os.makedirs(package_dir, exist_ok=True)
            text = collect.build_file_report(
                self._refs, title=title, meta_lines=meta_lines)
            with open(report_path, "w", encoding="utf-8") as fh:
                fh.write(text)
        except Exception as exc:              # 权限/盘符等 IO 异常回面板
            msg = "报告写入失败：{}".format(exc)
            self._set_hint(msg, error=True)
            self._log("[失败] " + msg)
            return
        missing_n = sum(1 for r in self._refs if r.missing)
        self._log("[完成] 扫描报告已输出（丢失 {} / 包含 {}）：{}".format(
            missing_n, len(self._refs) - missing_n, report_path))
        self._set_hint("扫描报告已输出到包目录。")
        # 用户点名：控制台打印格式 = 标题行 + 换行 + 顶格路径
        print("扫描报告：\n{}".format(report_path))
        # 完成后打开文件所在文件夹并选中该文件（ui/reveal 的
        # SHOpenFolderAndSelectItems；路径不存在/失败只记面板不打断）
        try:
            reveal.reveal(report_path)
        except OSError as exc:
            self._log("[警告] 报告已写出，但资源管理器定位失败：{}".format(
                exc))

    # ------------------------------------------------------------------
    def _on_zip(self):
        import hou

        if self._active_worker() is not None:
            return
        session = self._pack_session
        if session is None:
            self._set_hint("还没有成功打包过（或已换工程），先点「打包」。",
                           error=True)
            return
        if not self._session_matches(session):
            self._pack_session = None
            self._set_hint("当前工程已切换，旧打包结果作废：请重新打包。",
                           error=True)
            self._update_status()
            return
        base = session.get("base", "")
        pkg = session.get("pkg", "")
        package_dir = session.get("package_dir", "")
        if not base or not os.path.isdir(package_dir):
            self._set_hint("包目录还不存在，先点「打包」。", error=True)
            return
        zip_path = os.path.join(base, pkg + ".zip")
        hip_path = hou.hipFile.path() if not hou.hipFile.isNewFile() else ""
        self._log_break()               # 新一段输出与历史记录分割
        self._set_busy(True)
        self._run_label = "压缩中…"
        self._set_status(self._run_label)
        worker = _ZipWorker(zip_path, base, package_dir, hip_path)
        worker.done.connect(self._on_zip_done)
        self._retire_worker(worker)
        self._zip_worker = worker
        worker.start()

    def _on_zip_done(self, count, skipped, error):
        worker = self._zip_worker
        self._zip_worker = None
        self._set_busy(False)
        self._update_status()
        zip_path = worker.zip_path if worker is not None else ""
        if worker is not None and worker.cancelled:
            self._set_status("已取消", ok=False)
            self._log("[失败] 已取消：zip 未生成")
            return
        if error:
            self._set_status("失败", ok=False)
            self._log("[失败] 生成 zip：{}".format(error))
            notify.error("打包失败：{}".format(error))
            return
        # 「打包+zip」成功后同样打开包目录（普通「打包」由 _maybe_auto_zip
        # 打开）；两条路径都只在整条链路成功时触发，失败/取消不打扰用户。
        self._open_package_folder(
            (self._pack_session or {}).get("package_dir", ""))
        try:
            size = paths.human_size(os.path.getsize(zip_path))
        except OSError:
            size = "?"
        if count == 0:
            self._set_status("空包", ok=False)
            self._log("[警告] 已生成 {}，但没有归档任何文件（跳过 {} 个指向"
                      "包外的链接）".format(zip_path, skipped))
            self._set_hint("zip 为空，请检查包目录内容与链接边界", error=True)
            return
        self._set_status("完成", ok=True)
        text = "[完成] 已生成 {}（{}，{} 个文件）".format(zip_path, size, count)
        if skipped:
            text += "，跳过 {} 个指向包外的链接".format(skipped)
        self._log(text)
        notify.success("已生成 {}".format(os.path.basename(zip_path)))
        self._set_hint("已生成：{}（{}）".format(zip_path, size))

    # ------------------------------------------------------------------
    # 忙态与生命周期（worker 运行中锁界面 + 延迟关闭协议）
    # ------------------------------------------------------------------
    def _set_busy(self, busy):
        """复制/压缩进行中锁界面：计划已固定，中途改勾选/包根/输出目录会
        与在跑的复制错位。解锁后由调用方 _update_status 恢复按钮态。"""
        for widget in (self._scan_btn, self._reset_btn, self._apply_btn,
                       self._zip_btn, self._report_btn,
                       self._save_profile_btn,
                       self._profile_combo, self._search_edit,
                       self._table, self._root_combo, self._pkg_edit):
            widget.setEnabled(not busy)
        # 包根输出目录控件对 $HIP / $JOB 都可用；busy 时一律禁用
        root_path_enabled = not busy
        self._root_path_edit.setEnabled(root_path_enabled)
        self._root_path_btn.setEnabled(root_path_enabled)
        # 「暂停 / 中断」反过来只在有 worker 运行时可用；空闲时禁用并复位。
        # 这两颗不能和上面的控件一起锁死，否则运行中没有打断入口。
        self._pause_btn.setEnabled(busy)
        self._abort_btn.setEnabled(busy)
        if not busy:
            self._paused = False
            self._pause_btn.setText("暂停")
        overlay = getattr(self, "_scan_busy", None)
        if overlay is not None:
            overlay.reset()

    def _on_pause(self):
        """「暂停 / 继续」：只在工作项边界生效，扫描/复制/压缩统一走 gate。"""
        worker = self._active_worker()
        if worker is None:
            return
        if self._paused:
            worker.gate.resume()
            self._paused = False
            self._pause_btn.setText("暂停")
            self._set_status(self._run_label or "进行中…")
            self._set_hint("已继续：正在处理…")
            self._log("[信息] 已继续。")
        else:
            worker.gate.pause()
            self._paused = True
            self._pause_btn.setText("继续")
            self._set_status("已暂停")
            self._set_hint("已暂停：点「继续」恢复，或点「中断」打断。")
            self._log("[信息] 已暂停：当前工作项完成后停住。")
        overlay = getattr(self, "_scan_busy", None)
        if overlay is not None and not overlay.isHidden():
            overlay.set_paused(self._paused)

    def _on_abort(self):
        """「中断」：原地打断当前操作（窗口保持打开），不改写参数/保存 hip。"""
        worker = self._active_worker()
        if worker is None:
            return
        worker.cancel()               # gate.cancel() 会唤醒暂停中的等待
        self._paused = False
        self._pause_btn.setText("暂停")
        self._pause_btn.setEnabled(False)
        self._abort_btn.setEnabled(False)
        self._set_status("中断中…")
        self._set_hint("已请求中断：当前工作项完成后停止。")
        self._log("[信息] 已请求中断（打断）：等待当前工作项结束…")
        overlay = getattr(self, "_scan_busy", None)
        if overlay is not None and not overlay.isHidden():
            overlay.set_aborting()

    def _active_worker(self):
        for worker in (self._scan_worker, self._copy_worker, self._zip_worker):
            if worker is not None and worker.isRunning():
                return worker
        return None

    def _retire_worker(self, worker):
        """给运行中的 worker 保引用，直到其线程真正退出。

        引用一旦无人持有，Python 回收会析构运行中的 QThread（Qt6 下
        qFatal 崩溃）。保留集合在模块级（_LIVE_WORKERS）：Reload 关闭
        路径会把本窗口 deleteLater，实例属性保不住引用——必须活过
        Reload。worker 的内建 finished 到达后自动移出保留集合。
        """
        if worker is None or worker in _LIVE_WORKERS:
            return
        _LIVE_WORKERS.add(worker)
        worker.finished.connect(
            lambda w=worker: _LIVE_WORKERS.discard(w))

    def is_close_deferred(self):
        """window_manager.close_all 用：closeEvent 是否被推迟。

        worker 运行中一律算延迟关闭——无论用户已确认取消（_pending_close）
        还是刚在 Reload 的 close_all 里被关闭。close_all 对返回 True 的
        窗口移入 _closing 持引用、不做 deleteLater：本窗口是运行线程的
        信号接收方（done 回调做改写/保存），删了它运行中的 QThread 会被
        GC 析构（Qt6 qFatal，Houdini 直接崩）。
        """
        if bool(getattr(self, "_pending_close", False)):
            return True
        return self._active_worker() is not None

    def resizeEvent(self, event):  # noqa: N802 — Qt 命名约定
        # 等待遮罩覆盖整个窗口：窗口缩放时同步尺寸
        overlay = getattr(self, "_scan_busy", None)
        if overlay is not None and not overlay.isHidden():
            overlay.setGeometry(0, 0, self.width(), self.height())
        super().resizeEvent(event)

    def showEvent(self, event):  # noqa: N802 — Qt 命名约定
        # 重开窗口即撤销"取消并关闭"的决定（取消已在进入 pending 时请求）：
        # 清推迟标记、停轮询，窗口保持打开（同 videoseq 语义）
        if getattr(self, "_pending_close", False):
            self._pending_close = False
            if self._close_poll is not None:
                self._close_poll.stop()
        self._sync_scene()
        super().showEvent(event)
        # 首次打开清初始焦点：多拍重试直到真清到或放弃（见 _clear_initial_focus）
        if not self._initial_focus_done:
            QTimer.singleShot(0, self._clear_initial_focus)

    def _clear_initial_focus(self):
        """保险丝：万一 setFocus 自占焦点位失效（窗口标志/环境差异），
        兜底把落进本窗口的初始焦点清掉。正常路径焦点在窗口自身，直接收尾。"""
        if self._initial_focus_done:
            return
        app = QApplication.instance()
        focused = app.focusWidget() if app is not None else None
        if focused is None or focused is self:
            # 窗口自身持焦点（setFocus 生效）或无焦点：没有子控件被选中
            self._initial_focus_done = True
            return
        if self.isAncestorOf(focused):
            focused.clearFocus()
            self._initial_focus_done = True
            return
        # 窗口尚未激活/焦点尚未分派：下一拍再试（有界，几十拍内必然结束）
        self._initial_focus_retries += 1
        if self._initial_focus_retries < 100:
            QTimer.singleShot(0, self._clear_initial_focus)
        else:
            self._initial_focus_done = True

    def closeEvent(self, event):  # noqa: N802 — Qt 命名约定
        # Reload 的 close_all 触发的关闭不弹确认（模态框会卡住 reload，
        # 交互上也是错的）：直接取消 worker 走延迟关闭（同 videoseq）
        from houtools.ui import window_manager as _wm
        reload_closing = bool(getattr(_wm, "_closing_all", False))
        worker = self._active_worker()
        if worker is None:
            super().closeEvent(event)
            return
        if self._pending_close:
            # 已处于延迟关闭中（隐藏窗口再被 close_all 触发）：维持推迟
            event.ignore()
            return
        if not reload_closing and not worker.cancelled and not dialogs.question(
                self, "打包进行中",
                "打包仍在进行，取消并关闭窗口？",
        ):
            event.ignore()
            return
        # 协作式取消（文件边界生效），随后隐藏窗口、QTimer 轮询线程退出
        # 再真正关——直接 wait() 会卡 UI，线程对象也不能先于运行中的
        # 线程销毁
        worker.cancel()
        self._pending_close = True
        self.hide()
        event.ignore()
        if self._close_poll is None:
            self._close_poll = QTimer(self)
            self._close_poll.timeout.connect(self._poll_worker_done)
        self._close_poll.start(200)

    def _poll_worker_done(self):
        """worker 线程退出后完成延迟关闭。"""
        if self._active_worker() is not None:
            return
        if getattr(self, "_pending_close", False):
            self._pending_close = False
            if self._close_poll is not None:
                self._close_poll.stop()
            self.close()
            # 延迟关闭的窗口必须自删：window_manager.close_all 对声明了
            # is_close_deferred 的窗口移入 _closing 持引用、不再兜底
            # deleteLater（防 GC 析构运行中的 QThread），收尾在这里销毁
            self.deleteLater()


def create_page_widget(parent=None):
    """创建嵌入形态页面（HouTools Home 控制台路由入口）。

    与独立窗口共用同一个类：embedded=True 剥离窗口壳（无窗口标志/
    任务栏），生命周期兜底走 destroyed 信号。页面实例与窗口实例互不
    登记、状态不互通（双入口并存，2026-11 用户拍板）。
    """
    return PackageProjectWindow(parent, embedded=True)
