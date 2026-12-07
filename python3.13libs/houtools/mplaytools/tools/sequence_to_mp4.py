"""MPlay → 序列图转 MP4：中文设置面板、后台进度与取消。"""

import os
import threading
from datetime import date

import shiboken6
from PySide6 import QtCore, QtGui, QtWidgets

from houtools.mplaytools import export, feedback, session
from houtools.ui import dialogs, fonts, icons, qss, theme

try:
    _LIVE_WORKERS
except NameError:
    _LIVE_WORKERS = set()
try:
    _LIVE_CONTROLLERS
except NameError:
    _LIVE_CONTROLLERS = set()


def _main_window():
    app = QtWidgets.QApplication.instance()
    if app is None:
        return None
    windows = []
    for widget in app.topLevelWidgets():
        try:
            if (widget.isWindow() and widget.isVisible()
                    and not isinstance(widget, QtWidgets.QLabel)):
                windows.append(widget)
        except RuntimeError:
            continue
    return _largest_window(windows)


def _largest_window(windows):
    """按面积取最大窗；候选在取值瞬间失效就丢弃（不掀翻调用链）。

    max 的 key 回调不在上方 try/except 覆盖范围内，失效包装在此抛
    RuntimeError 会一路穿到 run()；单线程下被删控件已离开
    topLevelWidgets 列表，这里是兜底不是主路径。
    """
    largest = None
    largest_area = -1
    for widget in windows:
        try:
            area = widget.width() * widget.height()
        except RuntimeError:
            continue
        if area > largest_area:
            largest, largest_area = widget, area
    return largest


def _ffmpeg_tooltip():
    from houtools.videoseq.ffmpeg import find_ffmpeg
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return ("FFmpeg：未找到（转换不可用）\n"
                "请把 ffmpeg.exe 放到 HouTools 配置目录"
                "（HOUTOOLS_FFMPEG 指向处）或加入系统 PATH")
    return "FFmpeg：" + os.path.realpath(ffmpeg)


def _show_ffmpeg_tooltip(button):
    QtWidgets.QToolTip.showText(
        button.mapToGlobal(button.rect().center()), button.toolTip(), button)


def _info_button():
    button = QtWidgets.QToolButton()
    icon = icons.svg_icon("info.svg")
    if icon is not None:
        button.setIcon(icon)
    else:
        button.setText("i")
    button.setAutoRaise(True)
    button.setCursor(QtCore.Qt.PointingHandCursor)
    button.setToolTip(_ffmpeg_tooltip())
    button.clicked.connect(lambda: _show_ffmpeg_tooltip(button))
    return button


def _pair_spinboxes(defaults, minimum=-1000000000, special_text=None):
    row = QtWidgets.QWidget()
    layout = QtWidgets.QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    spins = []
    for value in defaults:
        spin = QtWidgets.QSpinBox()
        spin.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        spin.setRange(minimum, 1000000000)
        if special_text:
            spin.setSpecialValueText(special_text)
        spin.setValue(int(value))
        spin.setMinimumWidth(150)
        layout.addWidget(spin)
        spins.append(spin)
    return row, spins


def _default_resolution():
    """弹窗默认分辨率 = 本次导出实际会用的尺寸（2026-11-28 用户指定：
    分辨率显示具体数值，不显示「原始」）。

    磁盘序列直接读首帧；读不出（EXR 等 QImage 不认的格式）或内存序列
    （拍屏/ip 渲染，``seqls -f`` 拿不到路径）时，用**单帧 imgsave 临时
    落盘**探测（复用 dump 的 ``-g auto -p C``/格式降级矩阵，png 优先——
    探测只读尺寸与画质无关），用完即清理临时目录；彻底失败返回 None
    （spinbox 落 0 =「原始」语义兜底，导出仍按原始尺寸）。
    """
    try:
        sequence, _warnings, _cleanup = session.current_sequence(
            allow_dump=False)
    except session.MPlaySessionError:
        sequence = None
    if sequence is not None:
        size = _sequence_resolution(sequence)
        if size is not None:
            return size
    frame_range = session.global_frame_range()
    if not frame_range:
        return None
    try:
        spec, cleanup = session.dump_current_sequence(
            frame_range=(frame_range[0], frame_range[0]),
            extensions=("png", "jpg"))
    except session.MPlaySessionError:
        return None
    try:
        return _sequence_resolution(spec)
    finally:
        cleanup()


def _default_output_dir(hip):
    """默认输出目录 ``$HIP/Flipbook/<日期>``（与 versioned_output_path 同口径）。"""
    return os.path.join(hip, export.OUTPUT_FOLDER_NAME,
                        date.today().strftime("%Y-%m-%d"))


def _hip_missing_reason(hip, hipname):
    """输出信息不完整时的警示文案；齐备时返回空串。

    两种情况分开说（2026-12 实机截图反馈：HIP 正确却误报「未读到
    工程路径」——MPlay 里 `$HIPNAME` 常常只有启动时的旧快照，读到的
    是 untitled，与 `$HIP` 无关）：

    * ``$HIP`` 取不到 / 落 HOME → 「未能读到工程路径」，输出目录会
      落用户目录，必须警示并允许改目录；
    * ``$HIP`` 正确但名字 untitled → 「未能读到工程名」，目录没问题，
      只是成片文件名叫 ``untitled.vNNN.mp4``，提示即可。
    """
    if not hip or session.hip_is_home(hip):
        return ("未能读到工程路径：MPlay 的 $HIP 指向用户目录"
                "（常见于 MPlay 先启动、工程后保存，或独立启动的 MPlay）。"
                "可先在 Houdini 里保存工程再重启 MPlay 重试，"
                "或直接在下方修改输出目录。")
    if not hipname or hipname.lower() == "untitled":
        return ("未能读到工程名（$HIPNAME 快照初值、工程目录名也不可用）："
                "输出目录已按工程路径，成片文件名将使用 untitled.vNNN.mp4。")
    return ""


class _SettingsDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        # 打开无焦点（2026-11-28 用户指定「面板打开不要有任何焦点，由
        # 用户自己去点击」）：QDialog 显示/首次激活时把首控件焦点分给
        # 「首个 Tab 序可聚焦子控件」，放进一个 1x1 不可见占位首控件，
        # 自动焦点就落在它上面——用户可见控件零焦点，且稳定（激活恢复
        # 的也是占位）。占位不进布局、不参与点击语义；用户点击任意控件
        # 时焦点正常移交，空白点击清焦点的 mousePressEvent 语义不变。
        placeholder = QtWidgets.QWidget(self)
        placeholder.setObjectName("htFocusPlaceholder")
        placeholder.setGeometry(0, 0, 1, 1)
        placeholder.setFocusPolicy(QtCore.Qt.StrongFocus)
        placeholder.show()

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            # 子控件点击会冒泡到对话框，按全局坐标识别真正的空白落点。
            local_pos = self.mapFromGlobal(event.globalPosition().toPoint())
            try:
                clicked = self.childAt(local_pos)
                while (clicked is not None and clicked is not self
                       and clicked.focusPolicy() == QtCore.Qt.NoFocus):
                    clicked = clicked.parentWidget()
            except RuntimeError:
                # 延迟删除交接时，childAt 可能返回 C++ 端已失效的包装。
                clicked = None
            if clicked is None or clicked is self:
                focused = self.focusWidget()
                if focused is not None:
                    focused.clearFocus()
        super().mousePressEvent(event)


def _ask_range(parent=None):
    """返回设置字典；取消返回 None。

    2026-12 新增「输出目录」行：面板显示实际输出目录（可改），
    $HIP 落不到工程时给可见警示——确认前就能发现路径不对。
    """
    defaults = session.global_frame_range() or (1, 240)
    resolution = _default_resolution()
    hip = session.resolve_hip()
    hipname = session.resolve_hip_name()
    default_dir = _default_output_dir(hip)
    dialog = _SettingsDialog(parent)
    dialog.setWindowTitle("序列图转 MP4")
    dialog.setObjectName("htWindow")
    outer = QtWidgets.QVBoxLayout(dialog)
    group = QtWidgets.QGroupBox("额外编码设置")
    form = QtWidgets.QFormLayout(group)
    form.setSpacing(10)
    range_row, (start, end) = _pair_spinboxes(defaults)
    form.addRow("起始/结束", range_row)
    resolution_row, (width, height) = _pair_spinboxes(
        resolution or (0, 0), minimum=0, special_text="原始")
    width.setToolTip("0 表示保持原始宽度")
    height.setToolTip("0 表示保持原始高度")
    form.addRow("分辨率", resolution_row)
    codec_label = QtWidgets.QWidget()
    codec_layout = QtWidgets.QHBoxLayout(codec_label)
    codec_layout.setContentsMargins(0, 0, 0, 0)
    codec_layout.setSpacing(4)
    codec_layout.addStretch()
    codec_layout.addWidget(_info_button())
    codec_layout.addWidget(QtWidgets.QLabel("编码器"))
    form.addRow(codec_label, QtWidgets.QLabel("H.264"))
    dir_edit = QtWidgets.QLineEdit(default_dir)
    dir_edit.setObjectName("htOutputDirEdit")
    dir_edit.setToolTip(
        "成片将保存为 <此目录>/<工程名>.vNNN.mp4，版本号自动递增。\n"
        "读到工程路径时默认为 $HIP/Flipbook/<日期>；此处可直接修改。")
    form.addRow("输出目录", dir_edit)
    missing = _hip_missing_reason(hip, hipname)
    if missing:
        warning = QtWidgets.QLabel(missing)
        warning.setWordWrap(True)
        # 警示色只从 token 取（UI 唯一 token 源），不写裸 hex
        warning.setStyleSheet("color: %s;" % theme.color("WARNING_TEXT"))
        form.addRow(warning)
    outer.addWidget(group)
    buttons = QtWidgets.QDialogButtonBox(
        QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel,
        parent=dialog)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    outer.addWidget(buttons)
    fonts.apply(dialog)
    dialogs.localize_buttons(dialog)
    ok_button = _rewrap_button(buttons.button(QtWidgets.QDialogButtonBox.Ok))
    cancel_button = _rewrap_button(
        buttons.button(QtWidgets.QDialogButtonBox.Cancel))
    if ok_button is not None:
        ok_button.setText("转换")
        ok_button.setProperty("htRole", "primary")
        ok_button.setFocusPolicy(QtCore.Qt.NoFocus)
    if cancel_button is not None:
        cancel_button.setText("取消")
    dialog.setStyleSheet(qss.dialog_qss())
    if dialog.exec_() != QtWidgets.QDialog.Accepted:
        dialog.deleteLater()
        return None
    chosen_resolution = (width.value(), height.value())
    if chosen_resolution == (0, 0):
        chosen_resolution = None
    else:
        chosen_resolution = tuple(value if value > 0 else -1
                                  for value in chosen_resolution)
    value = {
        "frame_range": tuple(sorted((start.value(), end.value()))),
        "resolution": chosen_resolution,
        "hip": hip,
        "hipname": hipname,
        "output_dir": (os.path.normpath(dir_edit.text().strip())
                       if dir_edit.text().strip() else default_dir),
    }
    dialog.deleteLater()
    return value


def _rewrap_button(button):
    return dialogs._rewrap(button, QtWidgets.QAbstractButton)


def _sequence_resolution(sequence=None):
    if sequence is None:
        return None
    if not sequence.files:
        return None
    size = QtGui.QImage(str(sequence.files[0])).size()
    if size.width() <= 0 or size.height() <= 0:
        return None
    return size.width(), size.height()


class _ExportWorker(QtCore.QThread):
    progress = QtCore.Signal(int)
    completed = QtCore.Signal(object)
    failed = QtCore.Signal(str)
    cancelled = QtCore.Signal()

    def __init__(self, sequence, output, fps, ffmpeg, resolution, cancel_event):
        super().__init__()
        self.sequence = sequence
        self.output = output
        self.fps = fps
        self.ffmpeg = ffmpeg
        self.resolution = resolution
        self.cancel_event = cancel_event

    def run(self):
        try:
            result, _codec = export.run_export(
                self.sequence, self.output, self.fps, self.ffmpeg,
                progress=self.progress.emit, resolution=self.resolution,
                cancel_event=self.cancel_event)
        except export.MPlayExportCancelled:
            self.cancelled.emit()
            return
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.completed.emit(result)


class _ExportController(QtCore.QObject):
    """主线程接收 worker 信号，避免后台线程直接操作 Qt 窗口。"""

    def __init__(self, worker, progress_dialog, cleanup, cancel_event):
        super().__init__()
        self.worker = worker
        self.progress_dialog = progress_dialog
        self.cleanup = cleanup
        self.cancel_event = cancel_event

    def _cleanup_sequence(self):
        if self.cleanup is not None:
            cleanup, self.cleanup = self.cleanup, None
            cleanup()

    def _dismiss_dialog(self):
        """收尾关闭进度框；失效包装（已被 _teardown_progress 立即销毁）
        一律吞掉 RuntimeError，槽里不能刷栈。"""
        dialog, self.progress_dialog = self.progress_dialog, None
        if dialog is None:
            return
        try:
            dialog.close()
            dialog.deleteLater()
        except RuntimeError:
            pass

    @QtCore.Slot()
    def cancel(self):
        if self.worker.isFinished():
            return
        self.cancel_event.set()
        if self.progress_dialog is not None:
            self.progress_dialog.setCancelButtonText("正在取消…")
            self.progress_dialog.setLabelText("正在取消转换…")

    @QtCore.Slot(object)
    def succeeded(self, result):
        self._cleanup_sequence()
        self._dismiss_dialog()
        export.reveal_file(result)
        feedback.output_path(result)

    @QtCore.Slot(str)
    def failed(self, message):
        self._cleanup_sequence()
        self._dismiss_dialog()
        feedback.report("序列图转 MP4 失败：%s" % message, error=True)

    @QtCore.Slot()
    def cancelled(self):
        self._cleanup_sequence()
        self._dismiss_dialog()

    @QtCore.Slot()
    def retired(self):
        _LIVE_WORKERS.discard(self.worker)
        _LIVE_CONTROLLERS.discard(self)
        self.worker.deleteLater()
        self._dismiss_dialog()
        self.deleteLater()


def _teardown_progress(dialog):
    """立即销毁进度框（shiboken6.delete），把 0ms forceTimer 一起带走。

    两个硬事实（离屏实测，2026-11-28）：
    * QProgressDialog 构造后 minimumDuration=0，0ms 定时器会在下一个
      事件循环自动 show()——漏掉销毁就留下「出现了但没用」的孤儿；
    * DeferredDelete 在直接 processEvents 里**不会完成**（对象持续
      有效、定时器持续武装），毒化对象的 show 是段错误，所以必须
      立即销毁而不是 deleteLater。
    """
    if dialog is None:
        return
    try:
        dialog.canceled.disconnect()
    except RuntimeError:
        pass
    dialog.close()
    try:
        shiboken6.delete(dialog)
    except RuntimeError:
        pass    # 已失效（毒化对象多半同时被外部销毁过）
    QtWidgets.QApplication.processEvents()


def _widget_children(dialog):
    """QProgressDialog 的 QWidget 子控件清单；自身失效返回 None。"""
    try:
        return [child for child in dialog.children()
                if isinstance(child, QtWidgets.QWidget)]
    except RuntimeError:
        return None


def _child_class_names(children):
    """子控件 C++ 类名（供前后对比）；单个失效包装记 <invalid>。"""
    names = []
    for child in children:
        try:
            names.append(str(child.metaObject().className()))
        except RuntimeError:
            names.append("<invalid>")
    return names


def _build_progress_dialog(parent, text):
    """构造品牌进度框；内部控件被销毁时整只丢弃重建一次。

    真实 MPlay 实测：``fonts.apply`` 遍历间隙内部 QLabel 会被宿主环境
    同步销毁，且 QProgressDialog 由此毒化——离屏复现显示此后连给该
    对象新增子控件都段错误（setLabel 原位换新同样崩），所以绝不能
    修复，只能整个换新对象；两次都失败返回 None，走无进度框模式
    （导出与控制台输出照常，只少进度 UI，无法取消）。"""
    for attempt in (1, 2):
        dialog = QtWidgets.QProgressDialog(text, "取消", 0, 100, parent)
        dialog.setWindowTitle("序列图转 MP4")
        dialog.setObjectName("htWindow")
        dialog.setCancelButtonText("取消")
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.setMinimumDuration(0)
        dialog.setMinimumWidth(420)
        before = _child_class_names(_widget_children(dialog) or [])
        try:
            fonts.apply(dialog)
        except RuntimeError as exc:
            # _stamp_tree 已跳过失效包装仍抛出 = 根节点本身失效
            feedback.log_diagnostic(
                "QProgressDialog fonts.apply 失败（第 %d 次构造）" % attempt,
                ["  %s" % exc,
                 "  构造时子树: %s" % before,
                 "  现存子树:   %s"
                 % _child_class_names(_widget_children(dialog) or [])])
            _teardown_progress(dialog)
            continue
        after = _child_class_names(_widget_children(dialog) or [])
        vanished = sorted(set(before) - set(after))
        if not vanished:
            dialog.setStyleSheet(qss.dialog_qss())
            return dialog
        # fonts.apply 期间内部控件被销毁（children() 不可能列出已销毁
        # 控件，类名集合只减不增即为被删证据）。快照落盘供定位宿主侧
        # 删除源，随后整只丢弃。
        feedback.log_diagnostic(
            "QProgressDialog 内部控件在 fonts.apply 间隙被销毁"
            "（第 %d 次构造，丢弃重建）" % attempt,
            ["  消失: %s" % vanished,
             "  构造时子树: %s" % before,
             "  现存子树:   %s" % after])
        _teardown_progress(dialog)
    return None


def _run_export(settings):
    """主线程准备序列，后台编码；完成打开目录并打印纯路径。"""
    from houtools.videoseq.ffmpeg import find_ffmpeg

    frame_range = settings["frame_range"]
    resolution = settings.get("resolution")
    # 弹窗已解析过 HIP/HIPNAME 并允许用户改输出目录（2026-12）；旧测试
    # 与外部调用只给 frame_range/resolution 时走原解析链。
    hip = settings.get("hip") or session.resolve_hip()
    hipname = settings.get("hipname") or session.resolve_hip_name()
    fps = session.session_fps()
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise export.MPlayExportError(
            "未找到 FFmpeg：请把 ffmpeg.exe 放到 HouTools 配置目录，"
            "或确保 hffmpeg 在 PATH / $HFS/bin。")
    output = export.versioned_output_path(
        hip, hipname, folder=settings.get("output_dir") or None)

    cancel_event = threading.Event()
    progress_dialog = _build_progress_dialog(_main_window(),
                                             "正在准备 MPlay 序列…")
    if progress_dialog is not None:
        progress_dialog.canceled.connect(lambda: cancel_event.set())

    cleanup = None
    try:
        if progress_dialog is not None:
            progress_dialog.show()
            QtWidgets.QApplication.processEvents()
        sequence, _warnings, cleanup = session.current_sequence(
            frame_range=frame_range)
        if cancel_event.is_set():
            if cleanup is not None:
                cleanup()
            _teardown_progress(progress_dialog)
            return
        resolution = resolution or _sequence_resolution(sequence)
        if progress_dialog is not None:
            progress_dialog.setLabelText("正在转换 MP4…")
        worker = _ExportWorker(sequence, output, fps, ffmpeg, resolution,
                               cancel_event)
        _LIVE_WORKERS.add(worker)
        controller = _ExportController(worker, progress_dialog, cleanup,
                                       cancel_event)
        _LIVE_CONTROLLERS.add(controller)
        if progress_dialog is not None:
            progress_dialog.canceled.disconnect()
            progress_dialog.canceled.connect(controller.cancel)
            worker.progress.connect(progress_dialog.setValue)
        worker.completed.connect(controller.succeeded)
        worker.failed.connect(controller.failed)
        worker.cancelled.connect(controller.cancelled)
        worker.finished.connect(controller.retired)
        worker.start()
    except Exception:
        if cleanup is not None:
            cleanup()
        _teardown_progress(progress_dialog)
        raise


def run(**_kwargs):
    feedback.install_excepthook()
    if os.environ.get("HOUTOOLS_MPLAY_DEBUG_PATH"):
        feedback.console(session.diagnose_hip())
    try:
        settings = _ask_range(_main_window())
        if settings is None:
            return
        _run_export(settings)
    except Exception as exc:
        feedback.logger.exception("序列图转 MP4 执行失败")
        # MPlay 从桌面启动看不到 stderr；完整栈 + Qt 清单落盘供排障
        log_path = feedback.log_exception("序列图转 MP4")
        detail = ("；详情已写入 %s" % log_path) if log_path else ""
        feedback.report("序列图转 MP4：%s%s" % (exc, detail), error=True)
