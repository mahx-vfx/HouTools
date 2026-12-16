"""品牌共享组件：品牌头、区块标题、按钮、空状态、胶囊、状态点。

只做组合与样式，不接管业务逻辑。所有颜色/间距来自 ``ui.theme``，字体
角色经 ``ui.fonts`` 设置。窗口模块可把右侧控件（置顶/设置等）传给
``BrandHeader``，保持工具既有功能。
"""

from PySide6 import QtCore, QtGui, QtWidgets

from houtools.ui import fonts, theme
from houtools.ui.icons import svg_icon, svg_pixmap


def _pixmap(name, size, dpr=2.0):
    """SVG 图标 → 指定逻辑尺寸的 QPixmap（高分屏按 dpr 渲染）。"""
    icon = svg_icon(name, sizes=(int(size * dpr),))
    if icon is None:
        return None
    pm = icon.pixmap(int(size * dpr), int(size * dpr))
    pm.setDevicePixelRatio(dpr)
    return pm


# apply_window_surface 的 qss_builder 缺省哨兵：以基础 window_qss 登记
# 重刷构建器；显式传 callable 按它登记；显式传 None 跳过登记（预览
# mock / appearance.refresh_windows 内部调用，避免覆盖定制 builder）。
_REGISTER_AUTO = object()


def apply_window_palette(widget, tokens=None):
    """品牌暗色 palette（apply_window_surface 的配色半体，可单独重打）。

    tokens=None 读全局 theme.TOKENS（主题提交后的重刷路径）；外观页
    预览传候选 token 表渲染（与 qss.render_with 同源候选）。
    """
    src = theme.TOKENS if tokens is None else tokens
    widget.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
    widget.setAutoFillBackground(True)
    pal = widget.palette()
    pal.setColor(QtGui.QPalette.ColorRole.Window, QtGui.QColor(src["INK_950"]))
    pal.setColor(QtGui.QPalette.ColorRole.Base, QtGui.QColor(src["INK_950"]))
    pal.setColor(QtGui.QPalette.ColorRole.AlternateBase, QtGui.QColor(src["INK_900"]))
    pal.setColor(QtGui.QPalette.ColorRole.WindowText, QtGui.QColor(src["TEXT"]))
    pal.setColor(QtGui.QPalette.ColorRole.Text, QtGui.QColor(src["TEXT"]))
    pal.setColor(QtGui.QPalette.ColorRole.Button, QtGui.QColor(src["INK_850"]))
    pal.setColor(QtGui.QPalette.ColorRole.ButtonText, QtGui.QColor(src["TEXT"]))
    pal.setColor(QtGui.QPalette.ColorRole.PlaceholderText,
                 QtGui.QColor(src["TEXT_4"]))
    pal.setColor(QtGui.QPalette.ColorRole.Highlight, QtGui.QColor(src["ACCENT"]))
    pal.setColor(QtGui.QPalette.ColorRole.HighlightedText,
                 QtGui.QColor(src["INK_1000"]))
    widget.setPalette(pal)


def apply_window_surface(widget, tokens=None, qss_builder=_REGISTER_AUTO):
    """工具窗口/面板根部件统一暗色表面。

    Houdini 的 pane 底色（灰色）会从透明区域透出；QWidget 子类还要
    ``WA_StyledBackground`` 才画 QSS 背景。这里同时设置 palette 兜底，
    让未写样式的子控件也落在品牌暗色上（Python Panel 尤其需要）。

    qss_builder 同时是 QSS 重刷登记入口（主题切换时由
    ``appearance.refresh_windows`` 回放）：默认以基础 window_qss 登记；
    带 extra QSS 的窗口传自己的构建器（如
    ``lambda: qss.window_qss(_EXTRA_QSS)``——闭包内运行时取 qss 函数，
    Reload 后自动用新代码）；传 None 只打表面不登记。

    **登记 ≠ 初始应用**：这里不打样式表，窗口构造时必须自己
    ``setStyleSheet(builder())`` 应用一次（全项目契约，见 AGENTS 外观
    条款）——漏了就只剩 palette 暗底，控件全部 Qt 默认色（2026-12-12
    打包规则/批量/筛选窗口实漏，smoke 有 styleSheet 非空断言兜底）。
    """
    apply_window_palette(widget, tokens)
    if qss_builder is None:
        return
    from houtools.ui import appearance
    appearance.register_qss_source(
        widget, None if qss_builder is _REGISTER_AUTO else qss_builder)


class BlankClickFocusMixin:
    """点空白收焦点混入（窗口根部件用）。

    输入控件（搜索框 / 方案名 / 输出目录…）聚焦后，点窗口背景、静态
    标签、卡片空白处焦点要能收走：QLabel / QFrame 等 NoFocus 控件默认
    忽略点击并把事件向上冒泡到窗口，混入在窗口层接住左键、把焦点收回
    窗口本身。表格 / 日志 / 按钮 / 输入类自己消费点击（点击本就移焦点），
    不受影响。与「首开窗口自持焦点」策略同向。

    用法：``class MyWindow(BlankClickFocusMixin, QtWidgets.QWidget)``。
    """

    def mousePressEvent(self, event):  # noqa: N802 — Qt 命名约定
        super().mousePressEvent(event)
        if event.button() == QtCore.Qt.LeftButton:
            self.setFocus()


def set_field_invalid(widget, invalid, tooltip=""):
    """切换单个控件的字段级红框（动态属性 ``htInvalid``）。

    选择器由 ``qss.field_invalid_qss`` 按控件的 objectName 生成，窗口模块
    把片段并进自己的样式表即可。``tooltip`` 是红框态的悬停说明（原因 +
    修复位置）；摘红时恢复控件原有的 tooltip。幂等：状态未变化不重新
    unpolish/polish（动态属性要 repolish 才重评估，与 taskSlot 的
    ``missing`` 同一机制）。
    """
    base = getattr(widget, "_ht_base_tip", None)
    if base is None:
        base = widget.toolTip()
        widget._ht_base_tip = base
    if getattr(widget, "_ht_invalid", False) != invalid:
        widget._ht_invalid = invalid
        widget.setProperty("htInvalid", invalid)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
    tip = tooltip if invalid else base
    if widget.toolTip() != tip:
        widget.setToolTip(tip)


class BrandHeader(QtWidgets.QWidget):
    """品牌头：产品图标 + “HouTools” 字标 + 工具名 + 版本胶囊。

    高度 40；底部 1px LINE。右侧可挂置顶/设置等既有控件；版本胶囊固定
    在最右。只做展示，不连接任何业务信号。
    """

    HEIGHT = 40

    def __init__(self, tool_name, version=None, right_widgets=None,
                 parent=None):
        super().__init__(parent)
        self.setObjectName("htBrandHeader")
        self.setFixedHeight(self.HEIGHT)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QWidget#htBrandHeader {{ background: {ink}; }}".format(
                ink=theme.color("INK_950")))

        lay = QtWidgets.QHBoxLayout(self)
        # 左右 12px 呼吸感：多彩品牌标（brand_product）铺满 20px 图标格后
        # 直贴面板边框会显得顶死（2026-11 用户反馈），右侧版本胶囊同样受益
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(8)

        icon_lbl = QtWidgets.QLabel()
        icon_lbl.setFixedSize(20, 20)
        pm = _pixmap("brand_product.svg", 20)
        if pm is not None:
            icon_lbl.setPixmap(pm)
        lay.addWidget(icon_lbl)
        lay.addSpacing(2)

        self.wordmark = QtWidgets.QLabel()
        self.wordmark.setObjectName("htBrandWordmark")
        self.wordmark.setAccessibleName("HouTools")
        # 定稿字标（422×50 透明矢量）按高度等比渲染；QtSvg 缺失/坏文件时
        # 回退原两色富文本，保证顶栏不空。
        wm_pm = svg_pixmap("houtools-wordmark.svg", height=13, dpr=2.0)
        if wm_pm is not None:
            self.wordmark.setPixmap(wm_pm)
            self.wordmark.setAlignment(
                QtCore.Qt.AlignmentFlag.AlignLeft |
                QtCore.Qt.AlignmentFlag.AlignVCenter)
            lay.addWidget(self.wordmark)
        else:
            self.wordmark.setText(
                '<span style="color:{text}">Hou</span>'
                '<span style="color:{accent}">Tools</span>'.format(
                    text=theme.color("TEXT"),
                    accent=theme.color("ACCENT")))
            self.wordmark.setTextFormat(QtCore.Qt.TextFormat.RichText)
            f = self.wordmark.font()
            f.setPixelSize(13)
            fonts.set_letter_spacing(f, 0.06, 13)
            self.wordmark.setFont(f)
            fonts.apply_role(self.wordmark, fonts.ROLE_BRAND)
            lay.addWidget(self.wordmark)

        lay.addWidget(self._separator())

        self.tool_label = QtWidgets.QLabel(tool_name)
        self.tool_label.setObjectName("htBrandTool")
        f = self.tool_label.font()
        f.setPixelSize(13)
        f.setWeight(QtGui.QFont.Weight.Medium)
        self.tool_label.setFont(f)
        fonts.apply_role(self.tool_label, fonts.ROLE_UI)
        lay.addWidget(self.tool_label)

        lay.addStretch(1)

        for widget in right_widgets or ():
            lay.addWidget(widget)
            lay.addSpacing(4)

        if version:
            pill = Pill("v{}".format(str(version).lstrip("v")), mono=True)
            lay.addWidget(pill)

        # 子控件颜色（QSS 类型选择器会被 Houdini 全局样式压过，这里按
        # objectName 明确声明）
        self.setStyleSheet(self.styleSheet() + """
            QLabel#htBrandWordmark {{ color: %s; background: transparent; }}
            QLabel#htBrandTool {{ color: %s; background: transparent; }}
        """ % (theme.color("TEXT"), theme.color("TEXT_2")))

    def _separator(self):
        line = QtWidgets.QWidget()
        line.setFixedSize(1, 16)
        line.setStyleSheet(
            "background: %s;" % theme.color("LINE_STRONG"))
        return line

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QtGui.QPainter(self)
        painter.setPen(QtGui.QPen(
            QtGui.QColor(theme.color("LINE")), 1))
        painter.drawLine(0, self.height() - 1, self.width(),
                         self.height() - 1)
        painter.end()


class PageHeader(QtWidgets.QFrame):
    """工具页面页头：图标瓷片 + 工具名 + 副标题（嵌入式页面专用）。

    只在 Python Panel 页面形态使用（与主页视觉融合）；独立窗口不加
    ——系统标题栏已有工具名，且约定独立弹窗不新增品牌头。样式内联、
    全部取自 theme token。
    """

    def __init__(self, title, subtitle, icon_name=None, parent=None):
        super().__init__(parent)
        self.setObjectName("htPageHeader")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QFrame#htPageHeader {{ background: transparent; }}"
            "QFrame#htPageIconTile {{ background: {ink}; "
            "  border: 1px solid {line}; border-radius: 10px; }}"
            "QLabel#htPageHeaderTitle {{ color: {text}; font-size: 15px; "
            "  font-weight: 600; background: transparent; }}"
            "QLabel#htPageHeaderSub {{ color: {text3}; font-size: 11px; "
            "  background: transparent; }}".format(
                ink=theme.color("INK_850"), line=theme.color("LINE"),
                text=theme.color("TEXT"), text3=theme.color("TEXT_3")))

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(4, 0, 4, 2)
        lay.setSpacing(12)

        tile = QtWidgets.QFrame()
        tile.setObjectName("htPageIconTile")
        tile.setFixedSize(40, 40)
        tile_lay = QtWidgets.QVBoxLayout(tile)
        tile_lay.setContentsMargins(0, 0, 0, 0)
        icon_lbl = QtWidgets.QLabel()
        icon_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        if icon_name:
            pm = _pixmap(icon_name, 22)
            if pm is not None:
                icon_lbl.setPixmap(pm)
        tile_lay.addWidget(icon_lbl, 0, QtCore.Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(tile, 0, QtCore.Qt.AlignmentFlag.AlignTop)

        text_col = QtWidgets.QVBoxLayout()
        text_col.setSpacing(2)
        title_lbl = QtWidgets.QLabel(title)
        title_lbl.setObjectName("htPageHeaderTitle")
        fonts.apply_role(title_lbl, fonts.ROLE_UI)
        text_col.addWidget(title_lbl)
        sub_lbl = QtWidgets.QLabel(subtitle)
        sub_lbl.setObjectName("htPageHeaderSub")
        fonts.apply_role(sub_lbl, fonts.ROLE_UI)
        text_col.addWidget(sub_lbl)
        lay.addLayout(text_col, 1)


class SectionHeader(QtWidgets.QWidget):
    """区块标题：13/600 + 可选 2px 品牌橙左条 + 底部 1px LINE。"""

    HEIGHT = 30

    def __init__(self, text, accent=True, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        if accent:
            bar = QtWidgets.QWidget()
            bar.setFixedSize(2, 14)
            bar.setStyleSheet(
                "background: %s; border-radius: 1px;"
                % theme.color("ACCENT"))
            lay.addWidget(bar)
        label = QtWidgets.QLabel(text)
        label.setObjectName("htSectionTitle")
        f = label.font()
        f.setPixelSize(13)
        f.setWeight(QtGui.QFont.Weight.DemiBold)
        label.setFont(f)
        fonts.apply_role(label, fonts.ROLE_UI)
        label.setStyleSheet(
            "color: %s; background: transparent;"
            % theme.color("TEXT"))
        lay.addWidget(label)
        lay.addStretch(1)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QtGui.QPainter(self)
        painter.setPen(QtGui.QPen(QtGui.QColor(theme.color("LINE")), 1))
        painter.drawLine(0, self.height() - 1, self.width(),
                         self.height() - 1)
        painter.end()


class PrimaryButton(QtWidgets.QPushButton):
    """主按钮：深砖底 + 浅冰蓝字 ON_ACCENT（每个窗口只应有一个）。"""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setProperty("htRole", "primary")
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)


class SecondaryButton(QtWidgets.QPushButton):
    """次按钮：INK_850 底 + TEXT + 1px LINE。"""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)


class DangerButton(QtWidgets.QPushButton):
    """危险按钮：透明底 + ERROR_TEXT + 1px ERROR。"""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setProperty("htRole", "danger")
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)


class GhostButton(QtWidgets.QPushButton):
    """幽灵按钮：透明底 + TEXT_2。"""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setProperty("htRole", "ghost")
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)


def pill_style(color=None):
    """Pill 样式串（``Pill`` 与运行期需要换色的场景共用）。"""
    if color:
        qc = QtGui.QColor(color)
        return ("QLabel#htPill {{ background: rgba({r},{g},{b},0.14);"
                " color: {c}; border-radius: 999px; padding: 1px 9px; }}"
                .format(r=qc.red(), g=qc.green(), b=qc.blue(), c=color))
    return ("QLabel#htPill {{ background: rgba(255,255,255,0.06);"
            " color: {c}; border-radius: 999px; padding: 1px 9px; }}"
            .format(c=theme.color("TEXT_3")))


class Pill(QtWidgets.QLabel):
    """胶囊标签：11px / 999 圆角；语义色用 14% 透明底 + 同色文字。"""

    def __init__(self, text="", color=None, mono=False, parent=None):
        super().__init__(text, parent)
        self.setObjectName("htPill")
        f = self.font()
        f.setPixelSize(11)
        self.setFont(f)
        fonts.apply_role(self, fonts.ROLE_MONO if mono else fonts.ROLE_UI)
        self.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(pill_style(color))


class StatCard(QtWidgets.QFrame):
    """数字卡片：大号数值 + 小号说明（统计行用，样式见 ``qss.panel_qss``）。"""

    def __init__(self, caption, value="0", parent=None):
        super().__init__(parent)
        self.setObjectName("htStatCard")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(14, 9, 14, 8)
        lay.setSpacing(1)
        self._value = QtWidgets.QLabel(str(value))
        self._value.setObjectName("htStatValue")
        self._caption = QtWidgets.QLabel(caption)
        self._caption.setObjectName("htStatCaption")
        lay.addWidget(self._value)
        lay.addWidget(self._caption)

    def set_value(self, value):
        self._value.setText(str(value))

    def value(self):
        return self._value.text()


class StatusDot(QtWidgets.QWidget):
    """状态点：8px 实心圆；颜色用语义 token（同时配文字/图标使用）。"""

    def __init__(self, color=None, size=8, parent=None):
        super().__init__(parent)
        self._color = QtGui.QColor(color or theme.color("SUCCESS"))
        self._size = size
        self.setFixedSize(size, size)

    def set_color(self, color):
        self._color = QtGui.QColor(color)
        self.update()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(self.rect())
        painter.end()


class EmptyState(QtWidgets.QWidget):
    """空状态：48px 线稿图标 + 15/600 标题 + 12 TEXT_3 提示。

    可选 6% 品牌蓝图网格 + 四角标记点（半内半外 2px），只用于空状态/
    About 这类低密度区域，不铺进参数/列表。
    """

    def __init__(self, title, hint="", icon_name="empty_grid.svg",
                 show_grid=True, parent=None):
        super().__init__(parent)
        self._show_grid = show_grid
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(8)
        lay.addStretch(1)

        icon_lbl = QtWidgets.QLabel()
        icon_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        pm = _pixmap(icon_name, 48)
        if pm is not None:
            icon_lbl.setPixmap(pm)
        lay.addWidget(icon_lbl)

        self.title = QtWidgets.QLabel(title)
        self.title.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        f = self.title.font()
        f.setPixelSize(15)
        f.setWeight(QtGui.QFont.Weight.DemiBold)
        self.title.setFont(f)
        fonts.apply_role(self.title, fonts.ROLE_UI)
        self.title.setStyleSheet(
            "color: %s; background: transparent;" % theme.color("TEXT"))
        lay.addWidget(self.title)

        if hint:
            self.hint = QtWidgets.QLabel(hint)
            self.hint.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.hint.setWordWrap(True)
            f = self.hint.font()
            f.setPixelSize(12)
            self.hint.setFont(f)
            fonts.apply_role(self.hint, fonts.ROLE_UI)
            self.hint.setStyleSheet(
                "color: %s; background: transparent;"
                % theme.color("TEXT_3"))
            lay.addWidget(self.hint)
        lay.addStretch(1)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._show_grid:
            return
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        # 6% 蓝图网格（48px 虚线格），只在空状态轻量铺底
        grid = QtGui.QColor(theme.color("GRID_LINE"))
        grid.setAlphaF(0.06)
        pen = QtGui.QPen(grid, 1, QtCore.Qt.PenStyle.DashLine)
        pen.setDashPattern([4, 8])
        painter.setPen(pen)
        step = 48
        for x in range(0, self.width(), step):
            painter.drawLine(x, 0, x, self.height())
        for y in range(0, self.height(), step):
            painter.drawLine(0, y, self.width(), y)
        # 四角标记点：2px，半内半外
        dot = QtGui.QColor(theme.color("GRID_DOT"))
        dot.setAlphaF(0.55)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(dot)
        for px, py in ((0, 0), (self.width() - 1, 0),
                       (0, self.height() - 1),
                       (self.width() - 1, self.height() - 1)):
            painter.drawEllipse(QtCore.QPointF(px, py), 2, 2)
        painter.end()


class InvalidCellDelegate(QtWidgets.QStyledItemDelegate):
    """给出错的表格单元格画红框的委托（表格单元格没有「边框」可设）。

    标记放条目数据 ``INVALID_ROLE``（bool），悬停说明走 ``Qt.ToolTipRole``
    （视图自动显示，不必另写 helpEvent）。``paint`` 先按原样式画格子，再
    在单元格内侧画 2px ERROR 边框——颜色绘制时实时取 token，主题切换即时
    跟随。编辑器弹出期间盖住单元格，此时不显示红框（提交后重新评估）。
    """

    INVALID_ROLE = int(QtCore.Qt.ItemDataRole.UserRole) + 1

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if not index.data(self.INVALID_ROLE):
            return
        painter.save()
        painter.setPen(QtGui.QPen(
            QtGui.QColor(theme.color("ERROR")), 2.0,
            QtCore.Qt.PenStyle.SolidLine,
            QtCore.Qt.PenCapStyle.SquareCap,
            QtCore.Qt.PenJoinStyle.BevelJoin))
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        painter.drawRect(option.rect.adjusted(1, 1, -2, -2))
        painter.restore()
