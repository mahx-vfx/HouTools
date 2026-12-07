"""Recipe Library 主窗口：基于官方 recipes 的资产浏览/应用/文档面板。

布局：顶部工具栏（刷新/设置/搜索/大小）+ 左侧树形栏（全部/收藏/节点参数/
子菜单▸/标签▸/层级▸，段头整行点击折叠展开）+ 中部缩略图网格 + 右侧预览面板
（动图预览/元信息/标签编辑）+ 底部状态行（分类计数/操作提示，仅状态信息）。
设置面板（ShareX 式左分类右内容）
承载库目录管理与数据导入/导出（transfer.py，.zip 交换包），后续设置项往里加页。

交互（四类 recipe 语义不同，见 store.apply_*）：
- 双击卡片：Tool 按官方工具架体验立即在当前网络创建并框选（无二次点击）；
  Node/Param 预设与 Decoration 需要"先选中目标节点"再双击应用。
- 按住卡片拖到网络编辑器释放：立即在鼠标点创建（自研拖拽，不依赖
  网络编辑器接受任何 MIME——拖动期间装 QApplication 级事件过滤器，
  松手时用 hou.ui.paneTabUnderCursor() 判定落点、editor.cursorPosition()
  取网络坐标，apply 后按返回 items 锚点平移对齐）。仅 Tool 支持拖拽。
- GIF 缩略图：网格里静态首帧（性能），预览区/文档里动起来。

无头约束：__init__ 不调 hou（smoke test 直接实例化）；数据获取全在
reload() 里经 store.list_recipes()（测试里打补丁替换）。
"""

import html
import os
import time

from PySide6 import QtCore, QtGui, QtWidgets

from houtools.core.log import get_logger
from houtools.dev import status
from houtools.recipelib import codeblock, metadata, store, transfer
from houtools.recipelib.crop import ThumbCropDialog
from houtools.recipelib.capture import HIDE_DELAY_MS, SnipOverlay
from houtools.recipelib.docs import (
    DocEditorDialog, DocInfoPopup, GIF_MOVIE_MAX_TOTAL_PIXELS,
    MarkdownMediaView, MediaDialog, _gif_over_budget)
from houtools.ui import fonts as tool_fonts
from houtools.ui import qss, qtcompat, reveal, theme
from houtools.ui.components import EmptyState, apply_window_surface
from houtools.ui.sidebar import (SIDEBAR_COLOR_ROLE, SIDEBAR_COUNT_ROLE,
                                 SIDEBAR_HEADER_ROLE, SIDEBAR_ICON_ROLE,
                                 SVG_ICON_BOOST, SVG_ICON_KINDS,
                                 SidebarDelegate, readable_on_dark,
                                 sidebar_icon_pixmap)
from houtools.ui.badge import WARNING_BADGE_SVG, FavoriteBadge
from houtools.ui.dialogs import info, localize_buttons, localize_color_dialog, warn
from houtools.ui.taskbar import apply_appwindow_flags
from houtools.core.settings import JsonStore

log = get_logger("recipelib.browser")

TOOL_ID = "recipe_library"

# 代码块拖入编辑器后触发面板重建的载体参数（按序取首个命中者）：
# wrangle 家族 → autobind（第二栏 Bindings，工作流看不见）、
# python SOP → maintainstate。见 _refresh_dropped_editor_display。
_CARRIER_PARM_NAMES = ("autobind", "maintainstate")
_REFRESH_TOGGLE_DELAY_MS = 150


def _cover_crop(src, w, h):
    """等比缩放铺满 (w, h) 后裁中心区域（QPixmap）；空图返回 None。

    contain 会在图片比例与卡片不符时留灰边；cover 裁中心，配合设置
    缩略图时的框选（选框锁同一比例）实现"所选即显示"。
    """
    if src.isNull():
        return None
    scaled = src.scaled(w, h, QtCore.Qt.KeepAspectRatioByExpanding,
                        QtCore.Qt.SmoothTransformation)
    x = (scaled.width() - w) // 2
    y = (scaled.height() - h) // 2
    return scaled.copy(x, y, w, h)

KEY_ALL = "__all__"
KEY_FAV = "__fav__"
KEY_CODE = "__code__"          # 侧栏「代码块」段（文本卡片，见 codeblock.py）
KEY_HDA = "__hda__"            # 侧栏「HDA」段（operator 数字资产卡片）
CAT_PREFIX = "cat::"
TAG_PREFIX = "tag::"
LEVEL_PREFIX = "net::"         # 层级（net_category："Sop"/"Lop"/...）
KEY_GRP_HDR = "__grp_hdr__"    # 「子菜单」段头（不可选中，整行点击折叠）
KEY_TAG_HDR = "__tag_hdr__"    # 「标签」段头
KEY_LEVEL_HDR = "__level_hdr__"    # 「层级」段头

GRID_PADDING_X = 24   # 格子水平留白（卡片左右各 4 + 空隙）
GRID_CARD_GAP = 4     # 格子边缘到卡片的留白（卡片间/行间视觉间距 = 2×此值
                      # = 8px，用户指定较原 14px 收紧一半）
_COVER_CACHE_MAX = 512  # cover 缓存条目上限（超出整表清空；滑条 valueChanged
                        # 期间不再逐步全清，旧尺寸条目靠这个兜底）


class _CardDelegate(QtWidgets.QStyledItemDelegate):
    """网格卡片：缩略图 + 名字（颜色竖条）/ 类型·节点数 / 版本 / 标签。

    参考官方 Recipe Manager 卡片布局，去掉"使用次数"，且类型只在第二行
    出现一次（标签行不再重复网络类别）。整体自绘（不调父类 paint），
    选中态画高亮边框。行高公式与 text_block_height 必须保持一致。
    """

    MARGIN = 8        # 卡片内边距（缩略图/文字与卡边距离）
    TEXT_TOP_GAP = 5  # 缩略图与名字行间距
    LINE_GAP = 3      # 文字行间距
    TEXT_BOTTOM_PAD = 3  # 标签行到底边的留白（比 MARGIN 紧，底部不空）
    BAR_W = 3         # 名字旁颜色竖条宽度
    BAR_DEFAULT = theme.color("TEXT")  # 未设自定义色时的竖条色
    DEFAULT_THEME = theme.NEUTRAL_CONTENT  # 未设置自定义颜色时的默认主题（灰）

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self._win = window

    def _font_metrics(self, pixel_size, bold):
        f = self._font(pixel_size, bold)
        return QtGui.QFontMetrics(f)

    @staticmethod
    def _tint(color, alpha):
        """主题色按 alpha 比例混入卡片暗底，得文字区的浅色调背景。"""
        base = QtGui.QColor(theme.color("INK_900"))
        c = QtGui.QColor(color)

        def mix(a, b):
            return round(a * (1 - alpha) + b * alpha)

        return QtGui.QColor(mix(base.red(), c.red()),
                            mix(base.green(), c.green()),
                            mix(base.blue(), c.blue()))

    def text_block_height(self):
        """缩略图以下文字区的总高度（与 paint 的行序严格一致）。

        度量走窗口字体（_font → _win.font()），与 paint 同源，
        否则 gridSize 与实际绘制错位。
        """
        name_h = self._font_metrics(13, True).height()
        line_h = self._font_metrics(12, False).height()  # 三行小字常规字重
        return (self.TEXT_TOP_GAP + name_h + self.LINE_GAP
                + (line_h + self.LINE_GAP) * 3 + self.TEXT_BOTTOM_PAD)

    def _font(self, pixel_size, bold):
        # 基准取窗口字体（fonts.apply 后=工具统一字体），而非应用全局
        # 字体——否则换字体后卡片度量/绘制不跟随
        f = QtGui.QFont(self._win.font())
        f.setPixelSize(pixel_size)
        f.setBold(bold)
        return f

    def _draw_watermark(self, painter, option, clip_path, card, thumb_h,
                        pixmap_fn=None):
        """卡片水印：低透明度铺在文字区右侧（垂直居中）——文字左对齐、
        右侧天然留空，图标如"盖在右下角的章"；居中会与文字重叠打架
        （实测）。pixmap_fn(size, dpr) -> QPixmap 由调用侧决定图标：
        缺省 = 侧栏「节点参数」行同款滑块图标（sidebar_icon_pixmap，
        自带缓存）；代码块传 codeblock.code_watermark_pixmap（Houdini
        官方节点图标）。调用方已保证画在缩略图/文字之前。"""
        dpr = option.widget.devicePixelRatioF() \
            if option.widget is not None else 1.0
        block_h = self.text_block_height()
        text_w = card.width() - self.MARGIN * 2
        size = max(18, min(48, int(block_h * 0.55), int(text_w * 0.6)))
        if pixmap_fn is None:
            pixmap_fn = lambda s, d: sidebar_icon_pixmap("sliders", s, d)
        pm = pixmap_fn(size, dpr)
        area = QtCore.QRectF(card.left() + self.MARGIN,
                             card.top() + self.MARGIN + thumb_h
                             + self.TEXT_TOP_GAP,
                             text_w, block_h)
        painter.save()
        painter.setClipPath(clip_path)
        painter.setOpacity(0.22)
        painter.drawPixmap(int(area.right() - size - 2),
                           int(area.center().y() - size / 2), pm)
        painter.restore()

    def sizeHint(self, option, index):
        return self._win.list.gridSize()

    def paint(self, painter, option, index):
        info = self._win._info_by_name.get(index.data(QtCore.Qt.UserRole))
        thumb_h = self._win.thumb_height()
        selected = bool(option.state & QtWidgets.QStyle.State_Selected)

        painter.save()
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)

        # 整卡主题（参考官方 Recipe Manager 卡片）：自定义颜色时边框/名字
        # 竖条用主题色，背景铺主题色混暗底——文字区 0.35、缩略图区
        # 更暗 0.12 分出层次；未设置颜色时为默认灰主题。标签行文字不随
        # 主题色（2026-10 用户指定），用与显示名一致的固定白
        custom = metadata.get_color(info.name) if info else ""
        if custom:
            card_theme = QtGui.QColor(custom)
            bar = QtGui.QColor(card_theme)
        else:
            card_theme = QtGui.QColor(self.DEFAULT_THEME)
            bar = QtGui.QColor(self.BAR_DEFAULT)
        bg = self._tint(card_theme, 0.10)   # 主题色只做极淡底（上限 0.12）

        # 卡片在格内右对齐（右缘贴格边、左缘留 2×GAP）：卡片右缘恒等于
        # 列数×格宽，与 Qt 的换行判定（分界线 < 列数×格宽）天然重合——
        # 面板收窄时分界线碰到卡片右缘的那一像素就换行，不多让；扩宽时
        # 空位够一整张卡+间距才加列。卡片间距 = 2×GAP、大小只由滑条决定
        card = QtCore.QRect(option.rect.right() + 1 - option.rect.width()
                            + GRID_CARD_GAP * 2,
                            option.rect.top() + GRID_CARD_GAP,
                            option.rect.width() - GRID_CARD_GAP * 2,
                            option.rect.height() - GRID_CARD_GAP * 2)
        path = QtGui.QPainterPath()
        path.addRoundedRect(QtCore.QRectF(card), 8, 8)
        painter.fillPath(path, bg)
        if selected:
            # 12% ACCENT 淡底与 sidebar 选中态同源（0.12×255≈31；U-2）：
            # 实时取 token——此前硬编码默认橙 RGB，改主题后选中淡底脱节
            soft = QtGui.QColor(theme.color("ACCENT"))
            soft.setAlpha(31)
            painter.fillPath(path, soft)

        # 「节点参数」卡片水印 = 侧栏滑块图标；代码块卡片 = Houdini
        # 官方节点图标（VEX=attribwrangle、Python=python SOP，用户指定）。
        # 都铺在卡片最底层（clip 圆角内、缩略图/文字之下）；缩略图不
        # 透明会盖住上半部分，水印实际在文字区与边距透出
        if info is not None and getattr(info, "is_code", False):
            lang = info.language
            self._draw_watermark(
                painter, option, path, card, thumb_h,
                pixmap_fn=lambda s, d: codeblock.code_watermark_pixmap(
                    lang, s, d))
        elif info is not None and info.category != "hda" \
                and not self._win._submenus_of(info):
            self._draw_watermark(painter, option, path, card, thumb_h)

        m = self.MARGIN
        text_w = card.width() - m * 2
        y = card.top() + m

        # 缩略图区（clip 进卡片圆角）比文字区更暗一档；缩略图 cover
        # 裁剪铺满（设置缩略图时的框选锁同一比例，无灰边）
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(QtCore.QRectF(card.left() + m, y, text_w, thumb_h),
                         self._tint(card_theme, 0.06))
        painter.restore()
        # info 的兜底分支在函数末尾（只画空卡不画文字）——取缩略图前先
        # 守卫：thumb_pixmap 需要 info.name
        pm = self._win.thumb_pixmap(info, text_w, thumb_h) \
            if info is not None else None
        if pm is not None:
            painter.drawPixmap(card.left() + m, y, pm)
        badge_size = max(12, min(24, int(text_w * 0.12)))
        margin = max(3, badge_size // 8)
        if info is not None and metadata.is_favorite(info.name):
            badge = self._win._badge.badge_pixmap(badge_size)
            pad = (badge.width() - badge_size) // 2  # 画布含投影余量
            painter.drawPixmap(
                int(card.left() + m + text_w - badge_size - margin - pad),
                int(card.top() + m + margin - pad), badge)
        if info is not None and info.name in self._win._higher_version_names:
            # 高版本 recipe 感叹角标（缩略图左上角，收藏星的对角）：版本
            # 过滤开着时该卡片根本不显示，角标只在关闭过滤后可见
            # （设置面板「显示」页开关）
            badge = self._win._warn_badge.badge_pixmap(badge_size)
            pad = (badge.width() - badge_size) // 2
            painter.drawPixmap(
                int(card.left() + m + margin - pad),
                int(card.top() + m + margin - pad), badge)
        y += thumb_h + self.TEXT_TOP_GAP

        # 选中态边框统一在绘制末尾画品牌橙 2px（不再用卡片主题色）

        if info is None:  # 理论不达（条目都带 UserRole）；兜底不画文字
            painter.restore()
            return

        # 行1：颜色竖条 + 名字（粗体白，超长省略）
        nfm = self._font_metrics(13, True)
        painter.setFont(self._font(13, True))   # 度量之外必须真正设置字体
        bar_h = nfm.height()
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(bar)
        painter.drawRoundedRect(QtCore.QRectF(card.left() + m, y + 1,
                                              self.BAR_W, bar_h - 2),
                                1.5, 1.5)
        name = nfm.elidedText(self._win._display_label(info),
                              QtCore.Qt.ElideRight, text_w - self.BAR_W - 6)
        painter.setPen(QtGui.QColor(theme.color("TEXT")))
        painter.drawText(QtCore.QRect(card.left() + m + self.BAR_W + 6, y,
                                      text_w - self.BAR_W - 6, bar_h),
                         QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, name)
        y += bar_h + self.LINE_GAP

        # 行2-4：类型·节点数 / 版本 / 标签（常规字重，层级靠字号/颜色）
        painter.setFont(self._font(12, False))
        line_h = painter.fontMetrics().height()

        def _line(text, color):
            painter.setPen(QtGui.QPen(QtGui.QColor(color)))
            painter.drawText(QtCore.QRect(card.left() + m, y, text_w, line_h),
                             QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter,
                             text)
            return y + line_h + self.LINE_GAP

        y = _line(self._type_line(info), theme.color("TEXT_3"))
        y = _line(info.houdini_version, theme.color("TEXT_3"))
        # 标签行逐标签着色：设了颜色的标签用可读化后的标签色，无色的用
        # 固定白；超出文字区整体裁切（clip），不做逐 token 省略
        tags = metadata.get_tags(info.name)
        if tags:
            tfm = painter.fontMetrics()
            space_w = tfm.horizontalAdvance(" ")
            tag_rect = QtCore.QRectF(card.left() + m, y, text_w, line_h)
            painter.save()
            painter.setClipRect(tag_rect)
            tx = tag_rect.left()
            for t in tags:
                if tx > tag_rect.right():
                    break
                token = "#" + t
                raw = metadata.get_tag_color(t)
                color = (readable_on_dark(raw).name() if raw
                         else theme.color("TEXT"))
                painter.setPen(QtGui.QPen(QtGui.QColor(color)))
                painter.drawText(
                    QtCore.QRectF(tx, y, text_w, line_h),
                    QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, token)
                tx += tfm.horizontalAdvance(token) + space_w
            painter.restore()
        # 卡片 1px LINE 常规边框；选中态统一品牌橙 2px（不再用主题色做选中）
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        if selected:
            painter.setPen(QtGui.QPen(
                QtGui.QColor(theme.color("ACCENT")), 2))
        else:
            painter.setPen(QtGui.QPen(
                QtGui.QColor(theme.color("LINE")), 1))
        painter.drawPath(path)
        painter.restore()

    @staticmethod
    def _type_line(info):
        """第二行：网络类别（缺省用类别短名）+ 节点数；代码块 = 语言 +
        行数（2026-10 用户指定卡片上写行数，与预览元信息同口径）。"""
        if getattr(info, "is_code", False):
            lines = info.code.count("\n") + 1 if info.code else 0
            return "代码块 • {} • {} 行".format(
                codeblock.LANGUAGE_LABELS.get(info.language, info.language),
                lines)
        parts = []
        cat = info.net_category or {
            "tool": "Tool", "node": "Node", "parm": "Parm",
            "decoration": "Deco", "parmTemplate": "ParmTpl",
            "data": "Data", "hda": "HDA"}.get(info.category, "")
        if cat:
            parts.append(cat)
        if info.node_count >= 0:
            parts.append("{} 节点".format(info.node_count))
        return " • ".join(parts)

_UI_SETTINGS = JsonStore("recipelib_ui.json", defaults={
    "grid_size": 112,     # 缩略图基准大小（滑条 64-256）
    "pin_on_top": False,  # 全局置顶，按机器记住
    "grp_expanded": True,   # 「子菜单」段折叠状态，跨会话记忆
    "tag_expanded": True,   # 「标签」段折叠状态
    "level_expanded": True,   # 「层级」段折叠状态
    "last_export_dir": "",  # 上次导出的目录（导出对话框起始位置）
    # 侧栏顶部显示开关（工具/代码块/参数/HDA）：对应类型的卡片是否显示，
    # 默认全开（2026-10 用户指定）
    "show_tools": True,       # 有 submenu 的 recipe（子菜单分组）
    "show_code": True,        # 代码块卡片
    "show_nodeparm": True,    # 无 submenu 的 recipe（节点参数分组）
    "show_hda": True,         # operator HDA 卡片（普通数字资产，2026-12）
    # 版本过滤（设置面板「显示」页）：默认不显示保存版本高于当前 Houdini
    # 的 recipe（H22 的 recipe 在 H21 可能用到不存在的节点；关闭过滤则
    # 显示并加左上角感叹角标，2026-11 用户拍板）
    "hide_higher_version": True,
})


def _app_version():
    """当前 Houdini 版本串（hou.applicationVersionString）。

    无头（smoke test）/异常返回空串——is_higher_version 对空串恒 False，
    版本过滤自动全兼容。模块级函数便于测试打桩。
    """
    try:
        import hou
        return hou.applicationVersionString()
    except Exception:
        return ""

# 显示开关定义（key / 按钮文字 / 图标种类）：顺序即侧栏按钮条排列序；
# 「参数」是「节点参数」的缩写（用户指定），图标与对应侧栏行同款——
# 工具用工具箱 SVG（icons/toolbox.svg，2026-10 用户定稿 D1 配色）
_TYPE_TOGGLES = (
    ("show_tools", "工具", "toolbox"),
    ("show_code", "代码块", "code"),
    ("show_nodeparm", "参数", "sliders"),
    ("show_hda", "HDA", "hda"),
)


class _Grid(QtWidgets.QListWidget):
    """缩略图网格：识别"按住左键拖动"手势交给窗口（自研拖拽入网）；
    左键点在条目外的空白处则取消选中。"""

    dragStarted = QtCore.Signal(object)
    emptyClicked = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._press_pos = None

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self._press_pos = event.position().toPoint()
            if self.itemAt(self._press_pos) is None:
                self.emptyClicked.emit()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press_pos is not None \
                and event.buttons() & QtCore.Qt.LeftButton \
                and (event.position().toPoint() - self._press_pos) \
                .manhattanLength() \
                >= QtWidgets.QApplication.startDragDistance():
            item = self.itemAt(self._press_pos)
            self._press_pos = None
            if item is not None:
                self.dragStarted.emit(item)
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._press_pos = None
        super().mouseReleaseEvent(event)

    def focusInEvent(self, event):
        # QAbstractItemView 拿到键盘焦点且 current 无效时，会把首行设为
        # current 但不选中（Qt 内建行为）：重开面板时焦点恢复到网格
        # （上次关闭前点过空白 = 网格持焦且无选中）必触发，表现为
        # "预览显示第一卡但卡片无高亮"。焦点建立后若无选中项就把
        # current 退回 -1，维持"currentItem 非空 ⟺ 有选中"的面板
        # 不变量；点卡片时 mousePress 紧随焦点事件、会重新设
        # current+选中，不受影响
        row = self.currentRow()
        super().focusInEvent(event)
        if row == -1 and self.currentRow() != -1 \
                and not self.selectedItems():
            self.setCurrentRow(-1)


class _PreviewNameLabel(QtWidgets.QLabel):
    """预览面板的名称标签：右键「自定义显示名」（支持中文）。

    编辑入口与卡片右键/其它预览区统一走右键菜单（2026-11 用户指定，
    原左键双击改名已移除）；菜单 handler 在窗口侧 _on_name_context_menu。
    名称前画卡片行1同款颜色竖条（宽度/圆角/间距取自 _CardDelegate），
    颜色经 set_bar_color 与卡片主题同步；None 清掉竖条（空态用）。
    """

    _BAR_GAP = 6   # 竖条与名字的间距，同卡片行1
    _INDENT = 8    # 整行（竖条+名字）相对面板左缘的缩进，不贴边

    def __init__(self, parent=None):
        super().__init__(parent)
        self._bar = None

    def set_bar_color(self, color):
        self._bar = QtGui.QColor(color) if color else None
        self.setContentsMargins(
            (self._INDENT + _CardDelegate.BAR_W + self._BAR_GAP)
            if self._bar else 0, 0, 0, 0)
        self.update()

    def paintEvent(self, event):
        if self._bar is not None:
            with QtGui.QPainter(self) as p:
                p.setRenderHint(QtGui.QPainter.Antialiasing, True)
                p.setPen(QtCore.Qt.NoPen)
                p.setBrush(self._bar)
                fm = self.fontMetrics()
                # 与首行文字等高的圆角竖条（卡片行1同款 y+1、高-2）；
                # 布局按 heightForWidth 给高，首行贴 contentsRect 顶
                p.drawRoundedRect(QtCore.QRectF(self._INDENT, 1,
                                                _CardDelegate.BAR_W,
                                                fm.height() - 2), 1.5, 1.5)
        super().paintEvent(event)


class _ClickableImage(QtWidgets.QLabel):
    """可点击的图片标签（预览缩略图 → 大图查看器）。"""

    clicked = QtCore.Signal()

    def mouseReleaseEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _PreviewImageLabel(_ClickableImage):
    """预览缩略图标签：宽度随面板拉伸（高度固定），尺寸变化防抖后发信号
    让窗口按新宽度重渲染预览图（分割条拖动是连续 resize 事件流，每事件
    全量重采样/同步解码一帧 GIF 纯浪费且可感知卡顿——只渲染最后一帧）。"""

    resized = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._resize_timer = QtCore.QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(80)
        self._resize_timer.timeout.connect(self.resized.emit)

    def resizeEvent(self, event):
        self._resize_timer.start()   # 连续 resize 停止后才渲染一次
        super().resizeEvent(event)


class _PreviewCode(codeblock._CodeEditor):
    """预览面板的代码视图（代码块无自定义缩略图时顶替预览图位）。

    只读 + 行号栏复用 codeblock._CodeEditor；等宽字体经 apply_mono
    显式压回（fonts.py 的 ChildAdded 过滤器在挂树时先刷了工具字体）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self._highlighter = None

    def set_code(self, code, language):
        # 先摘旧高亮器再 setPlainText（与 CodeEditorDialog._on_lang_changed
        # 同序）：setPlainText 清格式时旧高亮器若还挂着，contentsChange
        # 会按旧语言规则立即重新着色，新高亮器只覆写自己命中的区间——
        # 旧规则着、新规则不命中的词残留错色
        if self._highlighter is not None:
            self._highlighter.setDocument(None)   # 摘旧高亮器防双重着色
        self.setPlainText(code)
        self._highlighter = codeblock.make_highlighter(
            language, self.document())


class _SidebarTree(QtWidgets.QTreeWidget):
    """侧栏树：右键只弹菜单，不改选中/不切分组。

    QAbstractItemView 默认任何键按下都会把按下位置设为 current——右键
    即跳转分组（2026-10 用户指定右键不应跳转），故右键 press 在此吞掉。
    右键菜单走 customContextMenuRequested（由窗口系统的右键事件合成，
    不依赖控件的 mousePressEvent），不受影响；左键行为不变。
    """

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.RightButton:
            event.accept()
            return
        super().mousePressEvent(event)


class _ZoomScrollArea(QtWidgets.QScrollArea):
    """滚轮即缩放（拦截 wheel 转发步进）；中键按住拖动平移视框——
    与 Houdini 网络编辑器中键拖动同手感：内容跟随抓取移动、光标
    变闭合手掌。平移经滚动条实现，内容小于视口时无可平移量。"""

    zoomStepped = QtCore.Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._panning = False
        self._pan_press = None    # 按下时鼠标位置（viewport 坐标）
        self._pan_scroll = None   # 按下时滚动条值 (h, v)

    def wheelEvent(self, event):
        self.zoomStepped.emit(1 if event.angleDelta().y() > 0 else -1)
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.MiddleButton:
            self._panning = True
            self._pan_press = event.position().toPoint()
            self._pan_scroll = (self.horizontalScrollBar().value(),
                                self.verticalScrollBar().value())
            self.setCursor(QtCore.Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        # 第二次中键按下同样进入平移（QAbstractScrollArea 不派发 press）
        if event.button() == QtCore.Qt.MiddleButton:
            self.mousePressEvent(event)
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if self._panning:
            d = event.position().toPoint() - self._pan_press
            self.horizontalScrollBar().setValue(
                self._pan_scroll[0] - d.x())
            self.verticalScrollBar().setValue(
                self._pan_scroll[1] - d.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == QtCore.Qt.MiddleButton and self._panning:
            self._panning = False
            self.setCursor(QtCore.Qt.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _ImageViewerDialog(QtWidgets.QDialog):
    """大图查看器：滚轮缩放（适配尺寸的 0.2~8 倍）、滚动条平移、
    双击或 Esc 关闭；GIF 缩放后保持播放。缩放从原图重采样（平滑）。"""

    ZOOM_MIN = 0.2
    ZOOM_MAX = 8.0
    ZOOM_STEP = 1.15

    def __init__(self, parent, image_path, title):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setStyleSheet(qss.dialog_qss(
            "QLabel {{ color: {}; background: transparent; }}".format(
                theme.color("TEXT_3"))))
        self._movie = None
        self._factor = 1.0
        # 播放期全帧预算（docs.py 同款，2026-12-02 审查修复）：超限 GIF
        # 按 False 走静态 QPixmap 分支（只解码首帧），不创建 QMovie
        self._is_gif = image_path.lower().endswith(".gif") \
            and not _gif_over_budget(image_path)

        avail = QtGui.QGuiApplication.primaryScreen().availableGeometry()
        self._base = QtCore.QSize(int(avail.width() * 0.85),
                                  int(avail.height() * 0.85))
        if self._is_gif:
            # 挂 self：对话框 C++ 删除时连 movie 一起销毁并断开信号——
            # 无 parent 的 movie 与本对话框经信号构成引用环，关窗后
            # frameChanged 会继续向已删的 label 投帧直到循环 GC
            self._movie = QtGui.QMovie(self)
            self._movie.setCacheMode(QtGui.QMovie.CacheAll)
            self._movie.setFileName(image_path)
            self._movie.jumpToFrame(0)
            pm = self._movie.currentPixmap()
            # 源文件失效（被移动/删除）时 currentPixmap 为空：退回基准
            # 尺寸，别让窗口尺寸算出异常值
            src_size = pm.size() if not pm.isNull() else self._base
            self._fit = src_size.scaled(
                self._base, QtCore.Qt.KeepAspectRatio)
            self._label = QtWidgets.QLabel()
            self._label.setAlignment(QtCore.Qt.AlignCenter)
            # ⚠ GIF 解码器不支持 QImageReader 缩放——QMovie.setScaledSize
            # 对 GIF 无效（帧按原始尺寸交付，缩放后显示不变化）。不
            # setMovie，改由 _show_movie_frame 在 frameChanged 时手动缩放
            self._movie.frameChanged.connect(self._show_movie_frame)
        else:
            self._src = QtGui.QPixmap(image_path)
            self._fit = self._src.size().scaled(
                self._base, QtCore.Qt.KeepAspectRatio)
            self._label = QtWidgets.QLabel()
            self._label.setAlignment(QtCore.Qt.AlignCenter)
        self._label.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)

        self._scroll = _ZoomScrollArea()
        self._scroll.setWidget(self._label)
        self._scroll.setWidgetResizable(False)
        self._scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        # 滚动条常驻占位：视口尺寸恒定，缩放锚定不因滚动条出现/消失跳变
        self._scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOn)
        self._scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOn)
        # 内容缩小到小于视口时居中摆放（否则贴左上，下方露大片底色）
        self._scroll.setAlignment(QtCore.Qt.AlignCenter)
        self._scroll.viewport().setStyleSheet("background-color: {};".format(theme.color("INK_950")))
        self._scroll.zoomStepped.connect(self._zoom)

        hint = QtWidgets.QLabel("滚轮缩放 · 按住中键拖动平移 · Esc 或双击关闭")
        hint.setAlignment(QtCore.Qt.AlignCenter)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._scroll, 1)
        lay.addWidget(hint)
        self._apply()
        self.resize(self._fit.width() + 4, self._fit.height() + 26)

    def done(self, r):
        # 关窗先停帧（Esc/双击/X 都经 accept/reject 收口到 done）：
        # deleteLater 删掉 C++ 对象后 frameChanged 不得再向已删的 label
        # 投递 RuntimeError
        if self._movie is not None:
            self._movie.stop()
        super().done(r)

    def _apply(self):
        """按当前倍率重绘（显示尺寸 = 适配尺寸 × factor）。"""
        w = int(self._fit.width() * self._factor)
        h = int(self._fit.height() * self._factor)
        if self._is_gif:
            self._show_movie_frame()   # 立即按当前倍率显示第一帧
            self._movie.start()
        else:
            self._label.setPixmap(self._src.scaled(
                w, h, QtCore.Qt.KeepAspectRatio,
                QtCore.Qt.SmoothTransformation))
        self._label.setFixedSize(w, h)
        # 立即生效几何：否则滚动条范围要等布局事件，锚定 setValue 会被
        # 旧范围 clamp 掉
        self._label.adjustSize()
        # 内容小于视口时手动居中（QScrollArea.alignment 在宽高超一方向
        # 不足时摆放不可靠）；超出视口时贴 (0,0) 由滚动条接管平移
        vp = self._scroll.viewport().size()
        self._label.move(max(0, (vp.width() - w) // 2),
                         max(0, (vp.height() - h) // 2))

    def _show_movie_frame(self):
        """按当前倍率把 movie 当前帧手动缩放后显示。

        GIF 解码器不支持 QImageReader 缩放（QMovie.setScaledSize 对 GIF
        无效），只能在 frameChanged 时自行缩放交付帧。
        """
        if self._movie is None:
            return
        pm = self._movie.currentPixmap()
        if pm.isNull():
            return
        w = int(self._fit.width() * self._factor)
        h = int(self._fit.height() * self._factor)
        if pm.width() != w or pm.height() != h:
            pm = pm.scaled(w, h, QtCore.Qt.KeepAspectRatio,
                           QtCore.Qt.SmoothTransformation)
        self._label.setPixmap(pm)

    def _zoom(self, steps):
        old = self._factor
        self._factor = max(self.ZOOM_MIN, min(
            self.ZOOM_MAX, self._factor * self.ZOOM_STEP ** steps))
        if abs(self._factor - old) < 1e-9:
            return
        # 视口中心锚定：内容点（label 坐标）= 视口中心 − label.pos——
        # pos 已含滚动偏移与居中偏移，滚动条 value 不进公式（会双重计算）。
        # 缩放后同一内容点的新坐标 = 原坐标 × 倍率比，再转回视口中心
        vp = self._scroll.viewport().size()
        pos = self._label.pos()
        cx = vp.width() / 2 - pos.x()
        cy = vp.height() / 2 - pos.y()
        self._apply()
        k = self._factor / old
        # 同一内容点的新显示坐标 = 旧坐标 × k；让它落回视口中心。
        # 滚动条范围要等布局事件才重算——手动设范围再锚定，否则 setValue
        # 会被旧范围 clamp 掉
        hbar = self._scroll.horizontalScrollBar()
        vbar = self._scroll.verticalScrollBar()
        new_pos = self._label.pos()
        hbar.setRange(0, max(0, self._label.width() - vp.width()))
        vbar.setRange(0, max(0, self._label.height() - vp.height()))
        hbar.setValue(round(cx * k - (vp.width() / 2 - new_pos.x())))
        vbar.setValue(round(cy * k - (vp.height() / 2 - new_pos.y())))

    def mouseDoubleClickEvent(self, _event):
        self.accept()


class _PromptDialog(QtWidgets.QDialog):
    """单行文本输入对话框（自建按钮条：QInputDialog 会在显示时用平台
    文字重置按钮，英文系统上 localize 后仍变回英文）。"""

    def __init__(self, parent, title, label, text=""):
        super().__init__(parent)
        self.setStyleSheet(qss.dialog_qss())
        self.setWindowTitle(title)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel(label))
        self.edit = QtWidgets.QLineEdit(text)
        lay.addWidget(self.edit)
        bbox = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bbox.accepted.connect(self.accept)
        bbox.rejected.connect(self.reject)
        lay.addWidget(bbox)
        localize_buttons(self)   # Ok → 确认、Cancel → 取消
        self.edit.setFocus()
        self.edit.selectAll()

    def text_value(self):
        return self.edit.text()


class _LibDirsPage(QtWidgets.QWidget):
    """设置面板「库目录」页：可配置多个文件夹，列表即加载顺序。

    原独立「库目录...」对话框迁入；改动即时生效（增删一行立即经
    on_changed 回调落盘并重载主面板），无确认/取消语义。
    创建 recipe 用 Houdini 官方保存流程（位置指向库文件夹里的 .hda）；
    其余文件夹常用来挂共享库（队友/项目的 recipe .hda 直接丢进去就被扫描）。
    """

    def __init__(self, on_changed=None):
        super().__init__()
        self._on_changed = on_changed
        self.list = QtWidgets.QListWidget()
        self.list.addItems(metadata.get_lib_dirs())

        add_btn = QtWidgets.QPushButton("添加文件夹...")
        rm_btn = QtWidgets.QPushButton("移除选中")
        hint = QtWidgets.QLabel(
            "每个文件夹里任意层级的 .hda 都会被扫描加载（官方出厂 recipes "
            "不加载）。创建 recipe 用 Houdini 官方保存流程（网络编辑器右键 "
            "▸ Recipes ▸ Save），位置指向库文件夹里的 .hda；"
            "或直接把 .hda 文件放进文件夹。")
        hint.setWordWrap(True)
        hint.setStyleSheet(
            "color: {};".format(theme.color("TEXT_3")))

        side = QtWidgets.QVBoxLayout()
        side.addWidget(add_btn)
        side.addWidget(rm_btn)
        side.addStretch(1)

        body = QtWidgets.QHBoxLayout()
        body.addWidget(self.list, 1)
        body.addLayout(side)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(hint)
        lay.addLayout(body, 1)

        add_btn.clicked.connect(self._add_dir)
        rm_btn.clicked.connect(self._remove_dir)

    def _add_dir(self):
        start = self.list.currentItem().text() if self.list.currentItem() \
            else ""
        d = QtWidgets.QFileDialog.getExistingDirectory(
            self, "选择 recipe 库文件夹", start)
        if not d:
            return
        d = os.path.abspath(d)
        for i in range(self.list.count()):
            if os.path.abspath(self.list.item(i).text()) == d:
                self.list.setCurrentRow(i)  # 已存在：选中即可，不重复
                return
        self.list.addItem(d)
        self.list.setCurrentRow(self.list.count() - 1)
        self._emit()

    def _remove_dir(self):
        row = self.list.currentRow()
        if row >= 0:
            self.list.takeItem(row)
            self._emit()

    def _emit(self):
        if self._on_changed is not None:
            self._on_changed(self.dirs())

    def dirs(self):
        return [self.list.item(i).text() for i in range(self.list.count())]


class _DisplayPage(QtWidgets.QWidget):
    """设置面板「显示」页：高版本 recipe 的版本过滤开关。

    recipe 记录保存时的 Houdini 版本（官方 info 块，store.is_higher_version
    按 major.minor 比较）：高于当前版本的默认整卡隐藏（H22 recipe 在
    H21 可能引用不存在的节点）；取消隐藏则全部显示，来自更高版本的卡片
    左上角带感叹角标。应用层零干预——高版本 recipe 未必不可用，取决于
    节点是否被动过（2026-11 用户拍板：只提醒，不做任何拦截）。
    """

    def __init__(self, on_changed=None):
        super().__init__()
        lay = QtWidgets.QVBoxLayout(self)
        lay.setSpacing(6)

        title = QtWidgets.QLabel("版本过滤")
        title.setStyleSheet("font-weight: 600; font-size: 13px;")
        hint = QtWidgets.QLabel(
            "每个 recipe 记录保存时的 Houdini 版本。来自更高版本的 recipe "
            "可能引用当前版本不存在的节点，默认不显示；取消勾选后全部"
            "显示，更高版本的卡片左上角会带感叹号角标提醒。")
        hint.setWordWrap(True)
        hint.setStyleSheet(
            "color: {};".format(theme.color("TEXT_3")))
        box = QtWidgets.QCheckBox("不显示比当前 Houdini 版本更高的 recipe")
        box.setChecked(bool(_UI_SETTINGS.get("hide_higher_version")))
        box.toggled.connect(lambda on: on_changed(on) if on_changed else None)

        lay.addWidget(title)
        lay.addWidget(hint)
        lay.addWidget(box)
        lay.addStretch(1)


class _DataPage(QtWidgets.QWidget):
    """设置面板「数据」页：导出 / 导入 .zip 交换包（迁移与分享）。"""

    def __init__(self, on_export=None, on_import=None):
        super().__init__()
        lay = QtWidgets.QVBoxLayout(self)
        lay.setSpacing(6)

        exp_title = QtWidgets.QLabel("导出")
        exp_title.setStyleSheet("font-weight: 600; font-size: 13px;")
        exp_hint = QtWidgets.QLabel(
            "把当前库的全部积累（自定义显示名、标签、收藏、卡片颜色、"
            "缩略图、Markdown 文档）打包成 zip，可带到其它电脑或与人分享；"
            "可勾选连同 recipe 工具的 .hda 库文件一起打包。")
        exp_hint.setWordWrap(True)
        exp_hint.setStyleSheet(
            "color: {};".format(theme.color("TEXT_3")))
        exp_btn = QtWidgets.QPushButton("导出...")
        lay.addWidget(exp_title)
        lay.addWidget(exp_hint)
        lay.addWidget(exp_btn)

        lay.addSpacing(20)

        imp_title = QtWidgets.QLabel("导入")
        imp_title.setStyleSheet("font-weight: 600; font-size: 13px;")
        imp_hint = QtWidgets.QLabel(
            "从导出的 zip 包合并导入：按配方内部名逐条覆盖同名条目，"
            "本地独有内容保留；与本地同名的 .hda 库文件会跳过，"
            "避免同名定义冲突。")
        imp_hint.setWordWrap(True)
        imp_hint.setStyleSheet(
            "color: {};".format(theme.color("TEXT_3")))
        imp_btn = QtWidgets.QPushButton("导入...")
        lay.addWidget(imp_title)
        lay.addWidget(imp_hint)
        lay.addWidget(imp_btn)

        lay.addStretch(1)
        exp_btn.clicked.connect(lambda: on_export(self) if on_export else None)
        imp_btn.clicked.connect(lambda: on_import(self) if on_import else None)


class _SettingsDialog(QtWidgets.QDialog):
    """设置面板：左分类列表 + 右内容页（参考 ShareX 设置布局）。

    三类：库目录（原独立对话框迁入，改动即时生效）、显示（版本过滤）、
    数据（导入/导出交换包）。侧栏顶部三个开关（工具/代码块/参数）仍
    不占设置页；版本过滤是首个进设置页的显示类设置。后续设置项往
    _PAGES 追加名称，并在 __init__ 里按同序 addWidget 对应页面即可。
    改动即时生效，底部只有「关闭」。
    """

    _PAGES = ("库目录", "显示", "数据")

    def __init__(self, parent, on_lib_dirs_changed, on_version_filter_changed,
                 on_export, on_import):
        super().__init__(parent)
        self.setStyleSheet(qss.dialog_qss())
        self.setWindowTitle("设置 - Recipe Library")
        self.resize(680, 430)

        self.cats = QtWidgets.QListWidget()
        self.cats.setMinimumWidth(120)
        self.cats.setMaximumWidth(150)
        for label in self._PAGES:
            self.cats.addItem(QtWidgets.QListWidgetItem(label))
        self.stack = QtWidgets.QStackedWidget()
        self.stack.addWidget(_LibDirsPage(on_lib_dirs_changed))
        self.stack.addWidget(_DisplayPage(on_version_filter_changed))
        self.stack.addWidget(_DataPage(on_export, on_import))
        self.cats.currentRowChanged.connect(self.stack.setCurrentIndex)

        body = QtWidgets.QHBoxLayout()
        body.addWidget(self.cats)
        body.addWidget(self.stack, 1)

        bbox = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        bbox.rejected.connect(self.reject)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addLayout(body, 1)
        lay.addWidget(bbox)
        localize_buttons(self)   # Close → 关闭
        self.cats.setCurrentRow(0)


class _ExportDialog(QtWidgets.QDialog):
    """导出选项：目标 zip 路径 + 是否连同 .hda 库文件一起打包。"""

    def __init__(self, parent, recipe_count):
        super().__init__(parent)
        self.setStyleSheet(qss.dialog_qss())
        self.setWindowTitle("导出 Recipe 库")
        self.setMinimumWidth(500)

        self._path = QtWidgets.QLineEdit(self._default_zip_path())
        browse = QtWidgets.QPushButton("浏览...")
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("保存到:"))
        row.addWidget(self._path, 1)
        row.addWidget(browse)

        self._include_hda = QtWidgets.QCheckBox(
            "连同 recipe 工具一起打包（.hda 库文件）")
        self._include_hda.setChecked(True)

        hint = QtWidgets.QLabel(
            "将导出 {} 个配方的 显示名 / 标签 / 收藏 / 颜色 / 缩略图 / "
            "Markdown 文档；.hda 是 recipe 本体，勾选后接收方无需重新"
            "获取这些库文件。".format(recipe_count))
        hint.setWordWrap(True)
        hint.setStyleSheet(
            "color: {};".format(theme.color("TEXT_3")))

        bbox = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bbox.accepted.connect(self.accept)
        bbox.rejected.connect(self.reject)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addLayout(row)
        lay.addWidget(self._include_hda)
        lay.addWidget(hint)
        lay.addWidget(bbox)
        localize_buttons(self)
        browse.clicked.connect(self._browse)

    @staticmethod
    def _default_zip_path():
        name = "HouToolsRecipes_{}.zip".format(time.strftime("%Y%m%d"))
        d = _UI_SETTINGS.get("last_export_dir") or ""
        if not d:
            # 无上次导出目录时落用户主目录：默认名是相对路径，abspath 会
            # 把它解到 Houdini 进程 CWD（用户无从预知是哪个目录）
            d = os.path.expanduser("~")
        return os.path.join(d, name)

    def _browse(self):
        path, _f = QtWidgets.QFileDialog.getSaveFileName(
            self, "选择导出位置",
            self._path.text() or self._default_zip_path(), "Zip 包 (*.zip)")
        if path:
            self._path.setText(os.path.abspath(path))

    def zip_path(self):
        p = self._path.text().strip()
        if not p:
            # 空路径的 abspath("") = 进程 CWD 本身（一个目录），后续
            # ZipFile 报错文案对不上真实原因——返回空串让调用方显式提示
            return ""
        if not p.lower().endswith(".zip"):
            p += ".zip"
        return os.path.abspath(p)

    def include_hda(self):
        return self._include_hda.isChecked()


class _ImportConfirmDialog(QtWidgets.QDialog):
    """导入确认：内容摘要 + （包内带 .hda 时）目标库文件夹选择。"""

    def __init__(self, parent, summary_text, needs_target):
        super().__init__(parent)
        self.setStyleSheet(qss.dialog_qss())
        self.setWindowTitle("导入 Recipe 包")
        self.setMinimumWidth(540)

        text = QtWidgets.QLabel(summary_text)
        # 包内 .hda 成员名等原样拼进摘要（不可信输入）：QLabel 默认
        # AutoText，"<img ..." 之类标记会被当富文本解释——与文本类
        # QLabel 一律钉 PlainText 的既有约定对齐
        text.setTextFormat(QtCore.Qt.PlainText)
        text.setWordWrap(True)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(text)
        lay.addSpacing(8)

        self._combo = None
        if needs_target:
            self._combo = QtWidgets.QComboBox()
            self._combo.addItems(metadata.get_lib_dirs())
            new_btn = QtWidgets.QPushButton("新建文件夹...")
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel("复制 .hda 到库文件夹:"))
            row.addWidget(self._combo, 1)
            row.addWidget(new_btn)
            hint = QtWidgets.QLabel(
                "尚未配置库文件夹时点「新建文件夹...」选择一个位置，"
                "将自动创建并加入库目录。")
            hint.setWordWrap(True)
            hint.setStyleSheet(
            "color: {};".format(theme.color("TEXT_3")))
            lay.addLayout(row)
            lay.addWidget(hint)
            new_btn.clicked.connect(self._new_dir)

        bbox = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bbox.accepted.connect(self.accept)
        bbox.rejected.connect(self.reject)
        lay.addWidget(bbox)
        localize_buttons(self)

    def _new_dir(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(
            self, "选择或新建库文件夹",
            self._combo.currentText() if self._combo.count() else "")
        if not d:
            return
        d = os.path.abspath(d)
        at = self._combo.findText(d)
        if at < 0:
            self._combo.addItem(d)
            at = self._combo.count() - 1
        self._combo.setCurrentIndex(at)

    def target(self):
        """选中的目标库文件夹（.hda 复制目的地；空串 = 未选）。"""
        return os.path.abspath(self._combo.currentText()) \
            if self._combo is not None and self._combo.currentText() else ""


def _run_with_progress(parent, label, work):
    """跑一个带进度/可取消的传输任务（transfer），返回结果或 None=取消。

    work(report) 里 report(done, total, text) 由 transfer 每完成一个
    文件调用一次，返回真值表示用户已点取消。QProgressDialog.setValue
    在模态下自动处理事件，界面保持响应；「取消」置位后 transfer 在
    下一文件边界抛 TransferCancelled。
    """
    dlg = QtWidgets.QProgressDialog(label, "取消", 0, 1, parent)
    dlg.setWindowTitle("Recipe Library")
    dlg.setWindowModality(QtCore.Qt.WindowModal)
    dlg.setMinimumDuration(0)
    dlg.setValue(0)
    state = {"cancelled": False}
    dlg.canceled.connect(lambda: state.update(cancelled=True))

    def report(done, total, text):
        dlg.setLabelText(text)
        dlg.setMaximum(max(1, int(total)) + 1)   # +1：最后一步不触发自动关闭
        dlg.setValue(min(int(done), int(total)))
        return state["cancelled"]

    try:
        return work(report)
    except transfer.TransferCancelled:
        return None
    finally:
        dlg.close()
        dlg.deleteLater()   # 隐藏子控件不留滞留实例（同模态框用完即释放约定）



# Recipe Library 专用 QSS（品牌 token）：侧栏树/开关条与卡片面板。
_EXTRA_QSS_TEMPLATE = """
QTreeWidget#sidebarTree {{
    background-color: {FIELD};
    border: none;
    border-radius: 0;
}}
QWidget#sidebarToggleStrip {{ background-color: {FIELD}; }}
QFrame#sidebarToggleSep {{ background-color: {LINE}; border: none; }}
QPushButton#sidebarToggleBtn {{
    background-color: {INK_850};
    border: 1px solid {LINE};
    border-radius: 4px;
    padding: 2px 4px;
    color: {TEXT_2};
}}
QPushButton#sidebarToggleBtn:!checked {{ color: {TEXT_3}; }}
QPushButton#sidebarToggleBtn:hover {{
    background-color: {INK_800};
    border-color: {LINE_STRONG};
    color: {TEXT};
}}
QPushButton#sidebarToggleBtn:checked {{
    background-color: {ACCENT_SOFT};
    border-color: {ACCENT_LINE};
    color: {TEXT};
}}
QPushButton#sidebarToggleBtn:checked:hover {{
    background-color: {ACCENT_SOFT_STRONG};
    border-color: {ACCENT};
}}
QFrame#metaPanel, QFrame#tagsPanel {{
    background-color: {INK_900};
    border: 1px solid {LINE};
    border-radius: 8px;
}}
QFrame#previewPanel {{
    background-color: {INK_900};
    border: 1px solid {LINE};
    border-radius: 8px;
}}
QLineEdit:focus {{
    border: 2px solid {INFO};
    padding: 3px 7px;
}}
"""


def build_style_sheet():
    """重建主窗口 QSS（appearance.refresh_windows 主题重刷的回放入口）。

    _EXTRA_QSS_TEMPLATE 按 str.format 语义书写（CSS 花括号 {{}} 转义），
    现做 format 而非烤死成品——名字在模块全局解析，Reload 后自动取
    新代码。
    """
    return qss.window_qss(_EXTRA_QSS_TEMPLATE.format(**theme.TOKENS))


class _RecipeLibraryWindow(QtWidgets.QWidget):
    """Recipe Library 主窗口（window_manager 单例登记）。"""

    PREVIEW_W = 272
    PREVIEW_H = 190

    STYLE_SHEET = build_style_sheet()

    def __init__(self, parent=None, flags=None, embedded=False):
        if embedded:
            # 页面形态：无窗口标志（QStackedWidget 子部件）
            super().__init__(parent)
        else:
            if flags is None:
                flags = QtCore.Qt.Window
            super().__init__(parent, flags)
        self._embedded = bool(embedded)
        self.setObjectName("htWindow")
        if not embedded:
            self.setWindowTitle("Recipe Library")
        apply_window_surface(self, qss_builder=build_style_sheet)
        self.setStyleSheet(self.STYLE_SHEET)
        if not embedded:
            self.resize(1240, 680)
            apply_appwindow_flags(self)
        tool_fonts.apply(self)   # 工具统一字体（子树继承，delegate 度量随之）

        self._recipes = []          # 全量 RecipeInfo（store.list_recipes）
        self._code_infos = []       # 代码块 CodeInfo（metadata.code_blocks）
        self._info_by_name = {}
        self._category_key = KEY_ALL
        self._thumb_cache = {}      # name -> QIcon（GIF 首帧也在这里）
        self._hda_defns_cache = {}  # library 路径 -> HDADefinition（内嵌
                                    # 图标读取；一个文件几十张卡只解析一次）
        self._preview_movie = None
        self._preview_pm = None     # 预览原图（面板变宽重采样的源，防糊）
        self._doc_dialog = None
        self._preview_info = None
        self._drag_state = None     # 拖拽中: {name, ghost}
        self._snip_overlay = None   # 截取缩略图的多屏遮罩会话（非 None 即截取中）
        self._snip_pending = False  # singleShot 延时窗口的占位（真会话 _snip_begin 才建）
        self._placeholder = self._placeholder_icon()
        self._badge = FavoriteBadge()   # 收藏角标（共享组件，见 ui.badge；
                                        # delegate 画在卡片右上角，非合成进图标）
        self._warn_badge = FavoriteBadge(WARNING_BADGE_SVG)  # 高版本感叹角标（左上角）
        self._hide_higher = bool(_UI_SETTINGS.get("hide_higher_version"))
        self._current_version = ""  # reload 时经 hou 取；无头/异常为空=不过滤
        self._higher_version_names = set()  # 高版本 recipe 内部名（角标数据源）
        self._cover_cache = {}      # (name, w, h) -> cover 裁剪后的 QPixmap
        self._need_reload = True    # 首次/每次从隐藏到显示时自动枚举
                                    # （见 showEvent/hideEvent）

        # ---- 顶部栏 ----
        self.refresh_btn = QtWidgets.QPushButton("刷新")
        self.settings_btn = QtWidgets.QPushButton("设置...")
        self.settings_btn.setToolTip(
            "库目录 / 版本过滤 / 导入导出设置（后续更多设置项在此面板增加）")
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText(
            "搜索 名称 / 标签 / 备注 / 代码...（#前缀 仅搜标签）")
        self.search.setClearButtonEnabled(True)
        # 右键不弹 Qt 自带标准菜单（撤销/剪切/粘贴等英文项，2026-10 用户
        # 指定取消）；NoContextMenu 下右键事件直接丢弃
        self.search.setContextMenuPolicy(QtCore.Qt.NoContextMenu)
        self.pin_chk = QtWidgets.QCheckBox("全局置顶")
        self.pin_chk.setChecked(bool(_UI_SETTINGS.get("pin_on_top")))
        if embedded:
            # 页面没有窗口标志可设，置顶无意义——隐藏（窗口模式保留）
            self.pin_chk.setVisible(False)
        self.size_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.size_slider.setRange(64, 256)
        self.size_slider.setValue(int(_UI_SETTINGS.get("grid_size")))
        self.size_slider.setFixedWidth(140)
        self.size_slider.setToolTip("缩略图基准大小")
        self.size_label = QtWidgets.QLabel("{}px".format(self.size_slider.value()))

        top = QtWidgets.QHBoxLayout()
        top.addWidget(self.refresh_btn)
        top.addSpacing(8)
        top.addWidget(self.settings_btn)
        top.addSpacing(4)
        top.addWidget(self.search, 1)
        top.addSpacing(12)
        top.addWidget(self.pin_chk)
        top.addSpacing(12)
        top.addWidget(QtWidgets.QLabel("大小:"))
        top.addWidget(self.size_slider)
        top.addWidget(self.size_label)

        # ---- 左侧树形栏：全部 / 收藏 / 未分组 / 分组▸ / 标签▸ ----
        # QTreeWidget + 全自绘 delegate：去掉系统展开箭头（delegate 画在
        # 行内），段头行不可选中、itemClicked 整行切换折叠，子项经
        # indentation 缩进
        self.sidebar = _SidebarTree()
        self.sidebar.setColumnCount(1)
        self.sidebar.setHeaderHidden(True)
        self.sidebar.setRootIsDecorated(False)
        self.sidebar.setExpandsOnDoubleClick(False)
        self.sidebar.setUniformRowHeights(True)
        # 缩进必须为 0：QTreeView 会为子行保留 branch 区（行 rect 从缩进
        # 处开始），那条竖带由 Houdini 全局样式上色、与面板底色不一致——
        # 归零后每行 rect 占满全宽，子项缩进由 delegate 在行内自画
        self.sidebar.setIndentation(0)
        # H21 / PySide6 6.5 表头包装粘连：取派生 API 前重包（ui/qtcompat）
        header = qtcompat.rewrap(self.sidebar.header(),
                                 QtWidgets.QHeaderView)
        if hasattr(header, "setSectionResizeMode"):
            header.setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.sidebar.setMinimumWidth(150)
        self.sidebar.setMaximumWidth(280)
        self.sidebar.setItemDelegate(SidebarDelegate())
        self.sidebar.setObjectName("sidebarTree")
        # 标签行右键 = 自定义标签颜色（_on_sidebar_context_menu，仅标签行）
        self.sidebar.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.sidebar.customContextMenuRequested.connect(
            self._on_sidebar_context_menu)
        # 行区（Qt 行绘制用 palette base 填充）与行以下空白区（viewport
        # 自身底色）在 Houdini 全局样式下色值不一致，出现亮暗分界——
        # viewport 显式同色 + delegate 整行铺底（_SidebarDelegate.paint），
        # 双保险统一为侧栏亮底色（比面板标准色亮一档）
        self.sidebar.viewport().setStyleSheet(
            "background-color: %s;" % theme.color("FIELD"))
        self.sidebar.currentItemChanged.connect(self._on_category_changed)
        self.sidebar.itemClicked.connect(self._on_sidebar_clicked)
        self.sidebar.expanded.connect(self._on_section_toggle)
        self.sidebar.collapsed.connect(self._on_section_toggle)

        # ---- 侧栏顶部：显示开关（工具/代码块/参数/HDA，2026-10/12 用户
        # 指定）----
        # 2×2 网格排布（2026-12-04 用户指定布局：上行 工具|代码块、下行
        # HDA|参数），开关条与树之间 1px 分割线（QSS 走 token，主题切换
        # 跟随）；图标与对应侧栏行同款（见 _TYPE_TOGGLES）；开启显示对应
        # 卡片、关闭隐藏，默认全开，状态存 _UI_SETTINGS 持久化。计数与
        # 网格都按开关过滤（_type_visible）
        self.type_toggles = {}
        strip = QtWidgets.QWidget()
        strip.setObjectName("sidebarToggleStrip")
        toggle_lay = QtWidgets.QGridLayout(strip)
        toggle_lay.setContentsMargins(4, 4, 4, 2)
        toggle_lay.setHorizontalSpacing(4)
        toggle_lay.setVerticalSpacing(4)
        grid_cells = {(0, 0): "show_tools", (0, 1): "show_code",
                      (1, 0): "show_hda", (1, 1): "show_nodeparm"}
        cells_by_key = {v: k for k, v in grid_cells.items()}
        for key, label, kind in _TYPE_TOGGLES:
            btn = QtWidgets.QPushButton(label)
            btn.setObjectName("sidebarToggleBtn")
            btn.setProperty("ht_icon_kind", kind)
            btn.setProperty("ht_key", key)
            btn.setCheckable(True)
            # 只在连接信号前回填持久化状态：toggled 只上报用户操作
            btn.setChecked(bool(_UI_SETTINGS.get(key)))
            btn.setFocusPolicy(QtCore.Qt.NoFocus)   # 不抢侧栏的键盘焦点
            btn.setToolTip("显示/隐藏「{}」类型的卡片（右键：仅选择此项）"
                           .format(
                               "节点参数" if key == "show_nodeparm"
                               else label))
            btn.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, b=btn: self._on_toggle_menu(b, pos))
            icon_px = 12 + (SVG_ICON_BOOST if kind in SVG_ICON_KINDS
                            else 0)
            btn.setProperty("ht_icon_px", icon_px)
            btn.setIconSize(QtCore.QSize(icon_px, icon_px))
            self._refresh_toggle_icon(btn)
            btn.toggled.connect(
                lambda on, k=key: self._on_type_toggle(k, on))
            row, col = cells_by_key[key]
            toggle_lay.addWidget(btn, row, col)
            self.type_toggles[key] = btn

        # 开关条与树之间的分割线（2026-12-04 用户指定；2026-12-05 加粗到
        # 2px，上下经 strip 底边距 2px + side_lay spacing 4px 留呼吸感）
        strip_sep = QtWidgets.QFrame()
        strip_sep.setObjectName("sidebarToggleSep")
        strip_sep.setFrameShape(QtWidgets.QFrame.NoFrame)
        strip_sep.setFixedHeight(2)

        # 侧栏 = 开关条 + 分割线 + 树（同一个分割格子；树属性不变）
        side_panel = QtWidgets.QWidget()
        side_lay = QtWidgets.QVBoxLayout(side_panel)
        side_lay.setContentsMargins(0, 0, 0, 0)
        side_lay.setSpacing(4)
        side_lay.addWidget(strip)
        side_lay.addWidget(strip_sep)
        side_lay.addWidget(self.sidebar, 1)
        # 宽度约束必须挂 side_panel（分割器的直接子项）：QSplitter 只认
        # 子项自身的 min/max，树上的旧约束管不住容器——不挂则拖宽分割
        # 条时开关条与树脱宽、左栏无限变宽（2026-10 用户反馈）
        side_panel.setMinimumWidth(self.sidebar.minimumWidth())
        side_panel.setMaximumWidth(self.sidebar.maximumWidth())

        # ---- 中部网格 ----
        self.list = _Grid()
        self.list.setViewMode(QtWidgets.QListWidget.IconMode)
        self.list.setMovement(QtWidgets.QListWidget.Static)
        self.list.setResizeMode(QtWidgets.QListWidget.Adjust)
        self.list.setLayoutMode(QtWidgets.QListWidget.Batched)
        # UniformItemSizes 必须关（离屏渲染实测）：缩略图原图尺寸超过
        # iconSize 时（竖版 GIF/PNG 很常见），条目 sizeHint 按原图算、
        # 超出 gridSize，Uniform 模式按首个条目的尺寸强行裁剪——表现为
        # 该条目文字标签整个不可见、图标比例失真。本工具条目量小（用户
        # 库），不需要 Uniform 的布局优化
        self.list.setUniformItemSizes(False)
        self.list.setWordWrap(True)
        # 卡片式条目：缩略图 + 名字/类型/版本/标签（自绘 delegate，见下）
        self._thumb_h = 0
        self._card_delegate = _CardDelegate(self)
        self.list.setItemDelegate(self._card_delegate)
        # 空状态覆盖层（网格无条目时显示；不拦截鼠标，空白点选/拖放仍走网格）
        self._empty_state = EmptyState(
            "还没有 recipe",
            "在「设置」里配置库目录，或在空白处右键新建代码块。",
            "empty_grid.svg", parent=self.list.viewport())
        self._empty_state.setAttribute(
            QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._empty_state.hide()
        self.list.viewport().installEventFilter(self)
        self.list.itemDoubleClicked.connect(self._on_double_click)
        self.list.currentItemChanged.connect(self._on_selection_changed)
        self.list.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._on_context_menu)
        self.list.dragStarted.connect(self._start_drag)
        self.list.emptyClicked.connect(self._clear_selection)
        self._apply_grid_size()

        # ---- 右侧预览面板 ----
        # 标签宽度随面板拉伸（高度固定），尺寸变化经 resized 重渲染预览图
        self.preview_label = _PreviewImageLabel()
        self.preview_label.setFixedHeight(self.PREVIEW_H)
        self.preview_label.setAlignment(QtCore.Qt.AlignCenter)
        self.preview_label.setStyleSheet(
            "background-color: {bg}; border: 1px solid {line}; "
            "border-radius: 8px; color: {muted};".format(
                bg=theme.color("INK_900"), line=theme.color("LINE"),
                muted=theme.color("TEXT_4")))
        self.preview_label.clicked.connect(self._view_image)
        self.preview_label.resized.connect(self._refresh_preview_image)
        # 预览缩略图右键 = 缩略图设置入口（设置/截取/清除，与卡片右键
        # 同一套 handler）；QLabel 默认右键本就不弹菜单，无需屏蔽默认行为
        self.preview_label.setContextMenuPolicy(
            QtCore.Qt.CustomContextMenu)
        self.preview_label.customContextMenuRequested.connect(
            self._on_thumb_context_menu)

        # 代码块无自定义缩略图时的预览位：带高亮的只读代码视图（默认
        # 隐藏，_update_preview 按条目类型切换它与预览图的可见性）
        self.preview_code = _PreviewCode()
        self.preview_code.setFixedHeight(self.PREVIEW_H)
        self.preview_code.setStyleSheet(
            "background-color: {bg}; border: 1px solid {line}; "
            "border-radius: 8px;".format(
                bg=theme.color("INK_900"), line=theme.color("LINE")))
        self.preview_code.setVisible(False)
        self.preview_code.setContextMenuPolicy(
            QtCore.Qt.CustomContextMenu)
        self.preview_code.customContextMenuRequested.connect(
            self._on_code_context_menu)

        self.preview_name = _PreviewNameLabel()
        self.preview_name.setWordWrap(True)
        self.preview_name.setStyleSheet("font-weight: 600; font-size: 14px;")
        # 显示名/备注/元信息来自共享库与导入包（半可信）：QLabel 默认
        # AutoText，Qt.mightBeRichText 命中时按富文本渲染——<img src=
        # "file:///..."> 会读本地文件进 UI、未闭合标签吞掉后续文字。
        # 文本类 QLabel 一律钉 PlainText（富文本区集中在 _show_tags，
        # 那边已 html.escape）
        self.preview_name.setTextFormat(QtCore.Qt.PlainText)
        self.preview_name.setToolTip("右键可自定义显示名称（支持中文）")
        # 预览名称右键 = 自定义显示名入口（与卡片右键同一套 handler；
        # QLabel 默认右键本就不弹菜单，无需屏蔽默认行为）
        self.preview_name.setContextMenuPolicy(
            QtCore.Qt.CustomContextMenu)
        self.preview_name.customContextMenuRequested.connect(
            self._on_name_context_menu)
        # 元信息卡片：前三行纵排 + 两列信息（左：分类/版本，右：层级/焦点，
        # 中缝竖线分隔）。不用 QGridLayout rowSpan——其 Expanding 分隔线
        # 会拉伸行距留空隙；改左右双列 VBox 紧凑堆叠
        self.preview_meta = QtWidgets.QLabel()
        self.preview_meta.setStyleSheet(
            "color: {};".format(theme.color("TEXT_3")))
        self.preview_meta.setTextFormat(QtCore.Qt.PlainText)
        self.meta_cell_category = QtWidgets.QLabel()
        self.meta_cell_network = QtWidgets.QLabel()
        self.meta_cell_version = QtWidgets.QLabel()
        self.meta_cell_targets = QtWidgets.QLabel()
        # 卡片内标签一律不折行且行高钉死：折行标签的高度随文本/宽度
        # 取整，空态与选中态之间会差 1px（会话实测卡片 97↔98，
        # "版本/焦点"行随之跳动）；recipe 内部名是无空格 token 本就
        # 不可断行，超宽值横向裁切不撑高
        self.preview_meta.setWordWrap(False)
        self.meta_cell_category.setWordWrap(False)
        self.meta_cell_version.setWordWrap(False)
        self.meta_cell_network.setWordWrap(False)
        self.meta_cell_targets.setWordWrap(False)
        for _plain in (self.meta_cell_category, self.meta_cell_network,
                       self.meta_cell_version, self.meta_cell_targets):
            _plain.setTextFormat(QtCore.Qt.PlainText)
        line_h = self.fontMetrics().height()
        self.preview_meta.setFixedHeight(line_h * 3)
        for cell in (self.meta_cell_category, self.meta_cell_network,
                     self.meta_cell_version, self.meta_cell_targets):
            cell.setFixedHeight(line_h)
            cell.setStyleSheet(
                "color: {};".format(theme.color("TEXT_3")))
        meta_left = QtWidgets.QVBoxLayout()
        meta_left.setSpacing(4)
        meta_left.addWidget(self.meta_cell_category)
        meta_left.addWidget(self.meta_cell_version)
        meta_right = QtWidgets.QVBoxLayout()
        meta_right.setSpacing(4)
        meta_right.addWidget(self.meta_cell_network)
        meta_right.addWidget(self.meta_cell_targets)
        sep = QtWidgets.QFrame()
        sep.setFixedWidth(1)
        sep.setStyleSheet(
            "background-color: {};".format(theme.color("LINE")))
        meta_row = QtWidgets.QHBoxLayout()
        meta_row.setSpacing(8)
        meta_row.addLayout(meta_left, 2)
        meta_row.addWidget(sep)
        meta_row.addLayout(meta_right, 3)

        self.meta_panel = QtWidgets.QFrame()
        self.meta_panel.setObjectName("metaPanel")
        self.meta_panel.setStyleSheet(
            "QFrame#metaPanel {{ background-color: {bg}; "
            "border: 1px solid {line}; border-radius: 8px; }}".format(
                bg=theme.color("INK_900"), line=theme.color("LINE")))
        meta_lay = QtWidgets.QVBoxLayout(self.meta_panel)
        meta_lay.setContentsMargins(8, 6, 8, 6)
        meta_lay.setSpacing(4)
        meta_lay.addWidget(self.preview_meta)
        meta_lay.addLayout(meta_row)
        self.preview_comment = QtWidgets.QLabel()
        self.preview_comment.setWordWrap(True)
        self.preview_comment.setTextFormat(QtCore.Qt.PlainText)
        # 贴顶：comment 拉伸占据 meta 卡片与文档之间的富余空间，
        # 垂直居中会让文字悬在半空
        self.preview_comment.setAlignment(QtCore.Qt.AlignLeft
                                          | QtCore.Qt.AlignTop)
        self.preview_comment.setStyleSheet(
            "color: {};".format(theme.color("TEXT_2")))
        # 备注区与文档区同占一格：无文档时这里显示官方备注，右键同样弹
        # 「编辑文档」——此时文档区是隐藏的，备注区是无文档 recipe 唯一
        # 的右键入口（2026-10 用户反馈补的）
        self.preview_comment.setContextMenuPolicy(
            QtCore.Qt.CustomContextMenu)
        self.preview_comment.customContextMenuRequested.connect(
            self._on_doc_context_menu)
        # 有文档时直接渲染 markdown 文档内容（内联 GIF/视频按钮），
        # 无文档时隐藏、显示官方备注 comment
        self.preview_doc = MarkdownMediaView("")
        self.preview_doc.setStyleSheet(
            "color: {}; background: transparent; border: none;".format(
                theme.color("TEXT_2")))
        # 文档区右键弹自建「编辑文档」菜单（默认菜单已在 _DocPreview 禁用）
        self.preview_doc.customContextMenuRequested.connect(
            self._on_doc_context_menu)
        # 中键弹文档详情浮层（Node Info 风格，失焦自动关）
        self.preview_doc.middleClick.connect(self._show_doc_info_popup)

        # 标签展示：卡片式主题背景（与卡片颜色一致），文字居中、加大
        # 加粗加亮；只读，修改走旁边的「标签设置」弹窗
        self.tags_view = QtWidgets.QLabel()
        self.tags_view.setWordWrap(True)
        self.tags_view.setAlignment(QtCore.Qt.AlignCenter)
        # 标签文字用固定配色（同显示名称文字的固定白），不随卡片主题色
        # 走——2026-10 用户指定；预览面板与卡片标签行均不再取主题色
        self.tags_view.setStyleSheet(
            "color: {text}; font-weight: 600; font-size: 14px; "
            "background: transparent; border: none;".format(
                text=theme.color("TEXT")))
        self.tags_panel = QtWidgets.QFrame()
        self.tags_panel.setObjectName("tagsPanel")
        self.tags_panel.setStyleSheet(
            "QFrame#tagsPanel {{ background-color: {bg}; "
            "border: 1px solid {line}; border-radius: 8px; }}".format(
                bg=theme.color("INK_900"), line=theme.color("LINE")))
        tags_lay = QtWidgets.QVBoxLayout(self.tags_panel)
        tags_lay.setContentsMargins(8, 3, 8, 3)   # 压低内边距与按钮等高
        tags_lay.addWidget(self.tags_view)
        # 标签设置入口 = 标签栏右键（原右下角按钮取消，2026-10 用户指定）；
        # 右键事件落在内层 QLabel 或外层 QFrame 上，两层都接
        for _tw in (self.tags_panel, self.tags_view):
            _tw.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
            _tw.customContextMenuRequested.connect(
                self._on_tags_context_menu)
            _tw.setToolTip("右键设置标签（逗号分隔）")

        pv = QtWidgets.QVBoxLayout()
        pv.setContentsMargins(0, 0, 0, 0)
        pv.addWidget(self.preview_label)
        pv.addWidget(self.preview_code)
        self.preview_code.apply_mono()   # 挂树后压回等宽（fonts.py 过滤器）
        pv.addWidget(self.preview_name)
        pv.addWidget(self.meta_panel)
        pv.addSpacing(8)
        pv.addWidget(self.preview_comment, 1)
        pv.addWidget(self.preview_doc, 1)
        pv.addWidget(self.tags_panel)
        # 收藏/编辑文档/设置缩略图走右键菜单，应用走双击/拖拽卡片——
        # 面板底部不放重复入口

        preview_panel = QtWidgets.QWidget()
        preview_panel.setLayout(pv)
        # 面板随分割条铺满整格（原固定宽在格子更宽时右侧留白）；
        # PREVIEW_W 只作可拖动的最小宽度
        preview_panel.setMinimumWidth(self.PREVIEW_W)

        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self.splitter.setHandleWidth(4)
        self.splitter.addWidget(side_panel)
        self.splitter.addWidget(self.list)
        self.splitter.addWidget(preview_panel)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([190, 740, 300])

        # 底部状态行：只显示分类计数/操作提示等非通知状态信息；
        # 动作结果与错误统一走 dev.status → 左下角 Toast，避免双通道
        self.status = QtWidgets.QLabel("双击卡片应用；或按住卡片拖入网络编辑器。")
        self.status.setObjectName("statusLabel")
        self.status.setTextFormat(QtCore.Qt.PlainText)

        lay = QtWidgets.QVBoxLayout(self)
        if self._embedded:
            # 页面形态加页头与主页视觉融合；窗口模式不加（系统标题栏
            # 已有工具名，独立弹窗不新增品牌头）
            from houtools.ui.components import PageHeader
            lay.addWidget(PageHeader(
                "Recipe Library", "节点配方与代码资产", "home_recipe.svg"))
        lay.addLayout(top)
        lay.addWidget(self.splitter, 1)
        lay.addWidget(self.status)

        self.refresh_btn.clicked.connect(self.reload)
        self.settings_btn.clicked.connect(self._open_settings)
        self.pin_chk.toggled.connect(self._toggle_pin)
        self.size_slider.valueChanged.connect(self._on_size_changed)
        # 拖动结束才清 cover 缓存：valueChanged 期间格子已在连续重排，
        # 逐步全清会让每一步都重算全部缩略图（卡顿）；旧尺寸条目由
        # thumb_pixmap 的缓存上限兜底。gridSize 更新保持在 valueChanged
        self.size_slider.sliderReleased.connect(self._cover_cache.clear)

        self._search_timer = QtCore.QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self._apply_filter)
        self.search.textChanged.connect(lambda _t: self._search_timer.start())

        self._clear_preview()

        # 初始焦点显式给侧栏：不指定时首次激活 Qt 会把焦点给 tab 链
        # 首个可聚焦控件（Houdini 样式下按钮不可聚焦，落点是搜索框，
        # 用户不期望搜索框预激活）。不能给网格——QAbstractItemView
        # 拿到键盘焦点且 current 无效时会把首行设为 current（不选中，
        # 实测），表现为"预览显示第一卡但卡片无高亮"；侧栏在 rebuild
        # 时已静默 setCurrentItem（KEY_ALL），焦点落上去零副作用
        self.sidebar.setFocus()

        if self._embedded:
            # 嵌入页面收不到 closeEvent（pane 关闭无否决通道）：销毁时
            # 兜底做 closeEvent 的尽力收尾（automation 同款协议）
            self.destroyed.connect(self._on_destroyed_embedded)

    def _on_destroyed_embedded(self, *_args):
        """页面销毁（关 pane / 关主窗）兜底：尽力收尾，不弹任何确认。

        文档编辑器未保存的草稿会随页面销毁丢失——切回主页不销毁页面、
        草稿保留；只有关闭整个 pane 才走到这里（automation 同款边界）。
        """
        try:
            _UI_SETTINGS.set("grid_size", int(self.size_slider.value()))
        except RuntimeError:
            return
        if self._doc_dialog is not None:
            try:
                self._doc_dialog.close()
                self._doc_dialog.deleteLater()
            except RuntimeError as exc:
                log.debug("destroyed-time close doc dialog failed: %s", exc)
            self._doc_dialog = None
        media = MediaDialog._current()
        if media is not None:
            try:
                media.close()
                media.deleteLater()
            except RuntimeError as exc:
                log.debug("destroyed-time close media dialog failed: %s", exc)
        self._stop_preview_movie()
        if self._drag_state is not None:
            self._teardown_drag()
        self._teardown_snip_overlay()

    # ---------------- 数据加载与过滤 ----------------

    def reload(self):
        """枚举用户库里的 recipe 并重建侧栏/网格（保留分类与搜索词）。

        代码块内容存 metadata、不依赖库文件——未配置库目录也照常加载。"""
        metadata.migrate_legacy_thumb_paths()  # 旧版绝对路径 → 相对 settings 目录
        metadata.migrate_colliding_doc_dirs()  # safe_name 撞名 → 摘要名（幂等）
        try:
            # 迁移自身已逐条容错；这里兜意外异常，别让一次性迁移把整个
            # 面板 reload 打挂
            codeblock.migrate_legacy_code_blocks()  # 旧 json 段 → 一卡一文件（幂等）
        except Exception as exc:
            log.warning("legacy code block migration failed: %s", exc,
                        exc_info=True)
        self._code_infos = codeblock.list_code_infos()
        # 全量重扫即缓存失效：共享 settings/ 的另一会话可能改过缩略图
        # 文件，_thumb_cache 按名缓存会继续显示旧图（导入路径同款清理）
        self._thumb_cache.clear()
        self._cover_cache.clear()
        self._hda_defns_cache.clear()   # 定义包装随会话装卸失效，一并换新
        lib_dirs = metadata.get_lib_dirs()
        self._recipes = []
        error_text = None
        if lib_dirs:
            try:
                self._recipes = store.list_recipes(lib_dirs)
            except Exception as exc:
                log.warning("list recipes failed: %s", exc, exc_info=True)
                self._recipes = []
                # 与空库同路径重建侧栏/网格：否则网格残留旧卡片，点选会
                # 命中 _info_by_name 里已不存在的 recipe
                error_text = "枚举 recipe 失败: {}".format(exc)
        self._info_by_name = {r.name: r for r in self._recipes}
        # 当前 Houdini 版本 + 高版本 recipe 集合（版本过滤与感叹角标的
        # 数据源，reload 时算一次；无头/异常 → 空 = 不过滤）
        self._current_version = _app_version()
        self._higher_version_names = {
            r.name for r in self._recipes
            if store.is_higher_version(r.houdini_version,
                                       self._current_version)}
        code_by_name = {c.name: c for c in self._code_infos}
        clashes = sorted(set(self._info_by_name) & set(code_by_name))
        if clashes:
            # 创建侧查重只查代码目录、看不到 recipe 名册：撞名时 update
            # 会用代码块静默顶掉同名 recipe（两张卡都进网格，但绘制/双击/
            # 右键全按 _info_by_name 解析成代码块）——至少告警，让
            # "recipe 找不到了"有得查
            log.warning("code blocks shadow same-name recipes: %s",
                        ", ".join(clashes))
        self._info_by_name.update(code_by_name)
        self._rebuild_sidebar()
        # 状态行计数与侧栏/网格同口径：按显示开关过滤后的总数；空库不写
        # 引导文案，避免与下方 Toast 重复
        note = ""
        if self._recipes or self._code_infos:
            visible = sum(1 for r in self._recipes if self._type_visible(r))
            visible += sum(1 for c in self._code_infos
                           if self._type_visible(c))
            note = "，共 {} 个".format(visible)
        self._apply_filter(note=note)
        if error_text:
            status(error_text, severity="error")
        elif clashes:
            status(
                "警告：代码块与配方重名（{}），同名配方卡片不可达"
                .format("、".join(clashes)), severity="warning")
        elif not self._recipes and not self._code_infos:
            status("请先在「设置 ▸ 库目录」配置库文件夹", severity="warning")
        if store.deferred_installs_pending():
            # 装库链条还在跑（启动链条 / 导入或改库目录刚入队）：本轮枚举
            # 的只是已装载部分，链条完成后补一轮 reload 让新配方出现
            store.when_deferred_installs_done(self._reload_after_deferred)

    def _reload_after_deferred(self):
        """装库链条完成后的补刷新（reload 尾部注册；链条完成 → 本方法 →
        reload 重枚举 → 无在跑链条则不再注册，天然收敛）。"""
        self.reload()

    # ---------------- 设置面板：库目录 / 导入导出 ----------------

    def _open_settings(self):
        dlg = _SettingsDialog(
            self,
            on_lib_dirs_changed=self._apply_lib_dirs,
            on_version_filter_changed=self._apply_version_filter,
            on_export=self._export_recipes,
            on_import=self._import_recipes)
        dlg.exec_()
        dlg.deleteLater()   # exec_ 的模态框用完即释放，防积存

    def _apply_version_filter(self, hide):
        """设置面板「显示」页的版本过滤开关：落盘 + 轻量重建侧栏/网格
        （只改显示过滤，_recipes 未变，不重扫库文件；同 _on_type_toggle）。"""
        _UI_SETTINGS.set("hide_higher_version", bool(hide))
        self._hide_higher = bool(hide)
        self._rebuild_sidebar()
        self._apply_filter()

    def _apply_lib_dirs(self, dirs):
        """设置面板改库目录即时生效：落盘并重载主面板（面板在模态下也照常刷）。"""
        metadata.set_lib_dirs(dirs)
        self._category_key = KEY_ALL
        self.reload()

    def _refresh_toggle_icon(self, btn):
        """开关按钮图标随开关态着色：开启用侧栏行同款本色，关闭整体
        调暗（sidebar_icon_pixmap 的 tint，缓存按 tint 分键不互踩）。
        尺寸取建按钮时记下的 ht_icon_px（toolbox 比其他种类大 2px）。"""
        kind = btn.property("ht_icon_kind")
        px = btn.property("ht_icon_px") or 12
        tint = None if btn.isChecked() else theme.color("TEXT_3")
        btn.setIcon(QtGui.QIcon(sidebar_icon_pixmap(
            kind, px, btn.devicePixelRatioF(), tint=tint)))

    def _on_type_toggle(self, key, on):
        """侧栏顶部显示开关切换：落盘 + 轻量重建侧栏与网格（只改显示
        过滤，不重扫库文件；同原「常规」页的即时生效路径）。"""
        _UI_SETTINGS.set(key, bool(on))
        btn = self.type_toggles.get(key)
        if btn is not None:
            self._refresh_toggle_icon(btn)
        self._rebuild_sidebar()
        self._apply_filter()

    def _on_toggle_menu(self, btn, pos):
        """开关按钮右键菜单：仅选择此项（2026-12-04 用户指定）。

        pos 是 customContextMenuRequested 的控件坐标，经 mapToGlobal 弹出；
        菜单取消（exec_ 返回 None）零改动。"""
        key = btn.property("ht_key")
        if key is None:
            return
        menu = QtWidgets.QMenu(self)
        act_only = menu.addAction("仅选择此项")
        act = menu.exec_(btn.mapToGlobal(pos))
        menu.deleteLater()   # exec_ 的模态菜单用完即释放，防积存
        if act is act_only:
            self._on_type_toggle_only(key)

    def _on_type_toggle_only(self, key):
        """「仅选择此项」：只保留当前开关开启，其余三枚全部关闭。

        批量落盘 + 一次重建（逐个 setChecked 会经 toggled 触发四轮
        rebuild）——按钮 blockSignals 静默回填，图标随开关态刷新。"""
        for k, btn in self.type_toggles.items():
            on = (k == key)
            _UI_SETTINGS.set(k, on)
            btn.blockSignals(True)
            btn.setChecked(on)
            btn.blockSignals(False)
            self._refresh_toggle_icon(btn)
        self._rebuild_sidebar()
        self._apply_filter()

    def _export_recipes(self, parent=None):
        """导出向导：选项对话框 → 带进度打包（transfer.export_recipes）。

        条目用当前枚举缓存 self._recipes + self._code_infos（代码块随
        元数据一起走）——面板只从设置面板进入导出，打开设置前必然已
        reload 过，缓存即当前库。
        """
        parent = parent or self
        if not self._recipes and not self._code_infos:
            warn(parent, "导出", "当前库为空，没有可导出的内容。")
            return
        items = list(self._recipes) + list(self._code_infos)
        dlg = _ExportDialog(parent, len(items))
        accepted = dlg.exec_() == QtWidgets.QDialog.Accepted
        zip_path = dlg.zip_path() if accepted else ""
        include_hda = dlg.include_hda() if accepted else False
        dlg.deleteLater()   # exec_ 的模态框用完即释放，防积存（取值后再删）
        if not accepted:
            return
        if not zip_path:
            warn(parent, "导出", "请填写导出 zip 路径。")
            return
        try:
            summary = _run_with_progress(
                parent, "正在打包导出...",
                lambda report: transfer.export_recipes(
                    items, zip_path, include_hda=include_hda,
                    progress=report))
        except (transfer.TransferError, OSError) as exc:
            warn(parent, "导出失败", str(exc))
            return
        if summary is None:
            status("导出已取消", severity="info")
            return
        _UI_SETTINGS.set("last_export_dir", os.path.dirname(zip_path))
        msg = ("导出完成：{} 个配方、代码块 {} 个（文档 {} 份、缩略图 {} 张、"
               "库文件 {} 个）\n{}"
               .format(summary["recipes"], summary["code_blocks"],
                       summary["docs"], summary["thumbs"], summary["hda"],
                       summary["path"]))
        # 文档目录里指向目录外的符号链接不入包（报告 P2-02）——明示跳过数，
        # 用户才不会误以为媒体漏打
        if summary.get("skipped_links"):
            msg += "\n（{} 个指向文档目录外的链接已跳过，未入包）".format(
                summary["skipped_links"])
        status("导出完成 → {}".format(summary["path"]), severity="success")
        info(parent, "导出完成", msg)

    @staticmethod
    def _factory_recipe_names():
        """出厂 recipe 内部名全集（导入冲突检查用）。无头/旧版环境读不到
        时返回空集（smoke test 不执行该路径，逐类别失败仅记 debug）。"""
        names = set()
        try:
            import hou
            import recipeutils as ru
        except Exception as exc:
            log.debug("factory recipes unavailable: %s", exc)
            return names
        for _key, cat in store.category_mapping():
            try:
                names.update(ru.recipeNames(cat, include_label=False,
                                            pad=False))
            except Exception as exc:
                log.debug("factory recipeNames(%r) failed: %s", cat, exc)
        return names

    def _import_recipes(self, parent=None):
        """导入流程：选包 → 校验 + 摘要确认（含 .hda 时选目标库文件夹）
        → 带进度合并导入 → 落 lib_dirs 并 reload（新 .hda 由
        ensure_libraries_installed 自动安装）。"""
        parent = parent or self
        path, _f = QtWidgets.QFileDialog.getOpenFileName(
            parent, "选择导出包",
            str(_UI_SETTINGS.get("last_export_dir") or ""),
            "Zip 包 (*.zip);;全部文件 (*.*)")
        if not path:
            return
        # 只并 recipe 名，不含代码块名：_info_by_name 是两者并集，把代码
        # 块名喂进"已存在"集合会让包内 .hda 声明的 recipe 名恰与本地同名
        # 代码块撞上时整文件误判同名冲突跳过——recipe 静默丢失
        existing = {r.name for r in self._recipes}
        # 出厂 recipe 名并入"已存在"集合：包内含同名 recipe 的 .hda 与
        # 本地同名同语义一律跳过——装进来会与出厂定义同名冲突（Houdini
        # 按库优先级二选一，不可预期）
        existing.update(self._factory_recipe_names())
        try:
            s = transfer.inspect_package(path, existing)
        except transfer.TransferError as exc:
            warn(parent, "导入失败", str(exc))
            return
        if not s["recipes"] and not s["hda_import"] and not s["code_blocks"]:
            warn(parent, "导入失败", "包内没有可导入的内容。")
            return

        lines = ["包内共 {} 个配方（{} 个与本地同名，其标签/显示名/颜色/"
                 "缩略图/文档将合并覆盖，本地独有内容不受影响）。"
                 .format(len(s["recipes"]), len(s["conflicts"]))]
        lines.append("文档 {} 份、缩略图 {} 张。"
                     .format(len(s["docs"]), len(s["thumbs"])))
        if s["code_blocks"]:
            lines.append("代码块 {} 个（同名的代码内容会合并覆盖）。"
                         .format(len(s["code_blocks"])))
        if s["hda_import"]:
            lines.append("库文件 {} 个将复制到下方指定的库文件夹。"
                         .format(len(s["hda_import"])))
        if s["hda_skip"]:
            lines.append("库文件 {} 个因含本地同名配方跳过（{}）；"
                         "如需覆盖请先删除本地同名配方再导入。"
                         .format(len(s["hda_skip"]),
                                 "、".join(a for a, _r in s["hda_skip"])))
        dlg = _ImportConfirmDialog(parent, "\n".join(lines),
                                   bool(s["hda_import"]))
        accepted = dlg.exec_() == QtWidgets.QDialog.Accepted
        lib_dir = dlg.target() if accepted else None
        dlg.deleteLater()   # exec_ 的模态框用完即释放，防积存（取值后再删）
        if not accepted:
            return
        if s["hda_import"] and not lib_dir:
            warn(parent, "导入", "请先选择 .hda 的目标库文件夹"
                                 "（或点「新建文件夹...」）。")
            return

        try:
            result = _run_with_progress(
                parent, "正在导入...",
                lambda report: transfer.import_package(
                    path, lib_dir=lib_dir, existing_names=existing,
                    progress=report))
        except (transfer.TransferError, OSError) as exc:
            warn(parent, "导入失败", str(exc))
            return
        if result is None:
            status("导入已取消", severity="info")
            return
        if lib_dir:
            dirs = metadata.get_lib_dirs()
            if lib_dir not in dirs:
                metadata.set_lib_dirs(dirs + [lib_dir])
        # 包内覆盖同名配方的缩略图时，QIcon/cover 缓存的旧位图不会因文件
        # 覆写失效（预览路径每次重读文件所以是对的，网格不清会一直显示
        # 导入前的旧图，直到重开面板）——先清缓存再重建
        self._thumb_cache.clear()
        self._cover_cache.clear()
        self._hda_defns_cache.clear()
        self.reload()
        msg = ("导入完成：配方 {} 个、代码块 {} 个、文档 {} 份、缩略图 {} 张、"
               "库文件 {} 个{}"
               .format(len(s["recipes"]), result["code_blocks"],
                       result["docs"], result["thumbs"],
                       len(result["hda_copied"]),
                       ("；跳过库文件 {} 个（同名冲突）"
                        .format(len(result["hda_skipped"]))
                        if result["hda_skipped"] else "")))
        status("导入完成：配方 {} 个".format(len(s["recipes"])),
               severity="success")
        info(parent, "导入完成", msg)

    def _type_visible(self, info):
        """侧栏顶部显示开关（工具/代码块/参数/HDA）+ 版本过滤对该卡片
        是否生效。

        全局显示过滤：关闭的类型在所有分组视图里都不显示（2026-10 用户
        指定"开启则显示对应的卡片，关闭则不显示"）。版本过滤（设置面板
        「显示」页）同样全局：hide_higher_version 开着时不显示保存版本
        高于当前 Houdini 的 recipe——侧栏计数/网格/搜索/收藏共用本判定，
        一处收敛。代码块 houdini_version 恒空，永远不在高版本集合里。"""
        if getattr(info, "is_code", False):
            return bool(_UI_SETTINGS.get("show_code"))
        if getattr(info, "category", "") == "hda":
            # operator HDA 卡片（普通数字资产）：第 4 枚显示开关
            return bool(_UI_SETTINGS.get("show_hda"))
        if self._hide_higher and info.name in self._higher_version_names:
            return False
        if self._submenus_of(info):
            return bool(_UI_SETTINGS.get("show_tools"))
        return bool(_UI_SETTINGS.get("show_nodeparm"))

    def _rebuild_sidebar(self):
        """树形侧栏：全部 / 收藏 / 代码块 / 节点参数 / 子菜单▸ / 标签▸ /
        层级▸（可折叠）。

        「代码块」「节点参数」两行**恒显**（2026-10 用户指定统一语义，
        空段也保留，计数 0）；子菜单/标签/层级段仍按库内实际数据动态
        生成。子菜单取自官方字段（node preset 的 submenu、tool 的
        tab_submenu），无任何子菜单的 recipe 归入「节点参数」；标签是
        本工具自己的元数据层；层级取官方 net_category
        （network_categories[0]）。段头行尾计数 = 段内条目数（参考图
        语义），普通行 = 归入该组的条目数——都按三个显示开关过滤后的
        实际显示条数计（保持"计数 = 该组实际显示条数"约定）。折叠状态
        存 _UI_SETTINGS 跨会话记忆。
        """
        cat_counts = {}
        tag_counts = {}
        level_counts = {}
        fav_count = 0
        ungrouped = 0
        hda_count = 0
        all_count = 0
        for r in self._recipes:
            if not self._type_visible(r):
                continue
            all_count += 1
            if getattr(r, "category", "") == "hda":
                # operator HDA 卡：独立「HDA」段（不归节点参数/子菜单）；
                # 标签/层级/收藏计数与 recipe 同池（下方公共段）
                hda_count += 1
                subs = ()
            else:
                subs = self._submenus_of(r)
            if subs:
                for sub in subs:
                    cat_counts[sub] = cat_counts.get(sub, 0) + 1
            elif getattr(r, "category", "") != "hda":
                ungrouped += 1
            tags = metadata.get_tags(r.name)
            for t in tags:
                tag_counts[t] = tag_counts.get(t, 0) + 1
            if r.net_category:
                level_counts[r.net_category] = \
                    level_counts.get(r.net_category, 0) + 1
            if metadata.is_favorite(r.name):
                fav_count += 1

        # 代码块并入标签/收藏计数；自身单独成段（恒显，空段计 0）
        code_count = 0
        for c in self._code_infos:
            if not self._type_visible(c):
                continue
            code_count += 1
            all_count += 1
            for t in metadata.get_tags(c.name):
                tag_counts[t] = tag_counts.get(t, 0) + 1
            if metadata.is_favorite(c.name):
                fav_count += 1

        self.sidebar.blockSignals(True)
        self.sidebar.clear()

        def _add(parent, label, count, key=None, kind=None, header=False):
            # 不用 QTreeWidgetItem(label)：PySide6 会命中 QStringList 重载，
            # 把中文标签按字符拆进多列（"全部" → 列0="全"，列1="部"）
            item = QtWidgets.QTreeWidgetItem()
            item.setText(0, label)
            item.setData(0, QtCore.Qt.UserRole, key)
            item.setData(0, SIDEBAR_HEADER_ROLE, header)
            item.setData(0, SIDEBAR_COUNT_ROLE, count)
            if kind:
                item.setData(0, SIDEBAR_ICON_ROLE, kind)
            item.setFlags(QtCore.Qt.ItemIsEnabled if header else
                          QtCore.Qt.ItemIsSelectable | QtCore.Qt.ItemIsEnabled)
            if parent is None:
                self.sidebar.addTopLevelItem(item)
            else:
                parent.addChild(item)
            return item

        _add(None, "全部", all_count, KEY_ALL, "grid")
        _add(None, "收藏", fav_count, KEY_FAV, "star")
        # 「代码块」「节点参数」「HDA」恒显（空段计 0，2026-10 用户指定
        # 统一语义；HDA 段 2026-12 随 operator HDA 卡片加入）
        _add(None, "代码块", code_count, KEY_CODE, "code")
        _add(None, "节点参数", ungrouped, CAT_PREFIX, "sliders")
        _add(None, "HDA", hda_count, KEY_HDA, "hda")
        if cat_counts:
            grp = _add(None, "子菜单", len(cat_counts), KEY_GRP_HDR,
                       header=True)
            for sub in sorted(cat_counts, key=str.lower):
                _add(grp, sub, cat_counts[sub], CAT_PREFIX + sub, "toolbox")
            grp.setExpanded(bool(_UI_SETTINGS.get("grp_expanded")))
        if tag_counts:
            tag = _add(None, "标签", len(tag_counts), KEY_TAG_HDR, header=True)
            for t in sorted(tag_counts, key=str.lower):
                it = _add(tag, t, tag_counts[t], TAG_PREFIX + t, "tag")
                c = metadata.get_tag_color(t)
                if c:
                    it.setData(0, SIDEBAR_COLOR_ROLE, c)
            tag.setExpanded(bool(_UI_SETTINGS.get("tag_expanded")))
        if level_counts:
            lvl = _add(None, "层级", len(level_counts), KEY_LEVEL_HDR,
                       header=True)
            for lv in sorted(level_counts, key=str.lower):
                _add(lvl, lv, level_counts[lv], LEVEL_PREFIX + lv, "level")
            lvl.setExpanded(bool(_UI_SETTINGS.get("level_expanded")))

        current = self._find_key_item(self._category_key)
        if current is None:
            # 当前分类行已消失（标签被清空/层级不再出现等）：回退高亮
            # 「全部」并同步键——signals 屏蔽中 _on_category_changed 不会
            # 触发，不手动同步会让网格仍按旧键过滤、与侧栏显示脱节
            self._category_key = KEY_ALL
            current = self.sidebar.topLevelItem(0)
        self.sidebar.setCurrentItem(current)
        self.sidebar.blockSignals(False)

    def _find_key_item(self, key):
        """按 UserRole 键找侧栏条目（含折叠子项），找不到返回 None。"""
        if key is None:
            return None
        stack = [self.sidebar.topLevelItem(i)
                 for i in range(self.sidebar.topLevelItemCount())]
        while stack:
            item = stack.pop()
            if item.data(0, QtCore.Qt.UserRole) == key:
                return item
            stack.extend(item.child(i) for i in range(item.childCount()))
        return None

    def _on_sidebar_clicked(self, item, _column=0):
        """点段头整行切换折叠；段头不可选中，不影响当前过滤。"""
        if item.data(0, SIDEBAR_HEADER_ROLE):
            item.setExpanded(not item.isExpanded())

    def _on_section_toggle(self, _index=None):
        """子菜单/标签/层级段展开状态持久化（expanded/collapsed 共用）。"""
        for key, setting in ((KEY_GRP_HDR, "grp_expanded"),
                             (KEY_TAG_HDR, "tag_expanded"),
                             (KEY_LEVEL_HDR, "level_expanded")):
            item = self._find_key_item(key)
            if item is not None:
                _UI_SETTINGS.set(setting, bool(item.isExpanded()))

    @staticmethod
    def _submenus_of(info):
        return [s.strip() for s in (info.submenu or "").split(",") if s.strip()]

    def _on_category_changed(self, current, _previous=None):
        if current is None or current.data(0, SIDEBAR_HEADER_ROLE):
            return
        self._category_key = current.data(0, QtCore.Qt.UserRole) or KEY_ALL
        self._apply_filter()

    def _select_category(self, key):
        """编程式切分类（测试入口）。"""
        self._category_key = key
        self._apply_filter()
        self.sidebar.blockSignals(True)
        item = self._find_key_item(key)
        if item is not None:
            self.sidebar.setCurrentItem(item)
        self.sidebar.blockSignals(False)

    def _display_label(self, info):
        """网格/预览用的显示名链：用户自定义名 > 官方 label >
        内部名末段（自定义名支持中文，存元数据层）。"""
        custom = metadata.get_display_name(info.name)
        if custom:
            return custom
        return info.display_label

    def _match_search(self, info):
        """搜索：普通词做全字段子串匹配；# 开头的词只匹配标签（多个
        词之间 AND，如 "#生成 vex" = 标签含"生成"且全字段含"vex"）。
        比较 # 词时忽略 # 前缀。"""
        text = self.search.text().strip().lower()
        if not text:
            return True
        tag_terms, plain_terms = [], []
        for word in text.split():
            if word.startswith("#"):
                word = word[1:].strip()
                if word:
                    tag_terms.append(word)
            else:
                plain_terms.append(word)
        if tag_terms:
            tags = [t.lower() for t in metadata.get_tags(info.name)]
            for term in tag_terms:
                if not any(term in t for t in tags):
                    return False
        if plain_terms:
            if getattr(info, "is_code", False):
                # 代码块全文参与搜索（片段内容检索是代码块的核心用法）
                hay = " ".join([self._display_label(info), info.name,
                                getattr(info, "language", ""),
                                info.code,
                                " ".join(metadata.get_tags(info.name))])
            else:
                hay = " ".join([self._display_label(info), info.name,
                                info.comment,
                                " ".join(metadata.get_tags(info.name))])
            hay = hay.lower()
            for term in plain_terms:
                if term not in hay:
                    return False
        return True

    def _match_category(self, info):
        key = self._category_key
        if key in (KEY_ALL, None):
            return True
        if key == KEY_FAV:
            return metadata.is_favorite(info.name)
        if key == KEY_CODE:
            return getattr(info, "is_code", False)
        if key == KEY_HDA:
            return getattr(info, "category", "") == "hda"
        if key.startswith(CAT_PREFIX):
            if getattr(info, "is_code", False):
                return False   # 代码块不归「节点参数」/子菜单任何段
            if getattr(info, "category", "") == "hda":
                return False   # HDA 卡不归「节点参数」/子菜单任何段
            sub = key[len(CAT_PREFIX):]
            if not sub:   # 节点参数：没有任何 submenu 的 recipe
                return not self._submenus_of(info)
            return sub in self._submenus_of(info)
        if key.startswith(TAG_PREFIX):
            tag = key[len(TAG_PREFIX):]
            return tag in metadata.get_tags(info.name)
        if key.startswith(LEVEL_PREFIX):
            return info.net_category == key[len(LEVEL_PREFIX):]
        return True

    def _update_empty_state(self):
        """网格无条目时显示空状态（空库/搜索无结果/类型开关全关）。"""
        empty = self.list.count() == 0
        self._empty_state.setVisible(empty)
        if empty:
            self._empty_state.setGeometry(self.list.viewport().rect())

    def _apply_filter(self, note=""):
        """重建网格条目并刷新状态行（hdrlight 同款结论：IconMode+gridSize 下
        setHidden 的条目仍占槽位，必须重建式过滤）。重建会丢选中态——
        按内部名恢复，否则元数据操作（改标签/收藏等）之后
        _selected_info() 变 None，面板按钮会"失灵"。

        重建全程屏蔽信号、结束后按最终选中状态统一对齐预览：clear()
        会把 currentItem 打成 None 并发 currentItemChanged 把预览清成
        空态，而随后的静默恢复不发信号——两头夹出"卡片高亮但预览显示
        未选中、再点同一卡片无效（current 未变不发信号）"的脱节态。"""
        keep_name = None
        current = self.list.currentItem()
        if current is not None:
            keep_name = current.data(QtCore.Qt.UserRole)
        # 显示开关（工具/代码块/参数/HDA）是全局过滤：任何分组视图都
        # 先按 _type_visible 筛掉关闭类型的卡片
        entries = [r for r in self._recipes
                   if self._type_visible(r) and self._match_category(r)
                   and self._match_search(r)]
        entries += [c for c in self._code_infos
                    if self._type_visible(c) and self._match_category(c)
                    and self._match_search(c)]
        self.list.setUpdatesEnabled(False)
        self.list.blockSignals(True)
        try:
            self.list.clear()
            for info in entries:
                item = QtWidgets.QListWidgetItem()
                item.setData(QtCore.Qt.UserRole, info.name)
                # 收藏不加名字前缀，角标由卡片 delegate 画在卡片右上角
                item.setText(self._display_label(info))
                item.setToolTip(self._tooltip_for(info))
                item.setIcon(self._base_icon(info))
                self.list.addItem(item)
        finally:
            self.list.blockSignals(False)
            self.list.setUpdatesEnabled(True)
        if keep_name:
            for i in range(self.list.count()):
                if self.list.item(i).data(QtCore.Qt.UserRole) == keep_name:
                    # 预览对齐统一在函数末尾做，这里保持静默
                    self.list.blockSignals(True)
                    self.list.setCurrentRow(i)
                    self.list.blockSignals(False)
                    break
        self._update_empty_state()
        total = (sum(1 for r in self._recipes if self._type_visible(r))
                 + sum(1 for c in self._code_infos if self._type_visible(c)))
        self.status.setText("{}：{}/{} 个{}。{}{}".format(
            self._category_label(), len(entries), total,
            "代码块" if self._category_key == KEY_CODE else "recipe", note,
            "双击应用；或按住拖入网络编辑器。"))
        current = self.list.currentItem()
        if current is None:
            self._clear_preview()
            return
        info = self._info_by_name.get(current.data(QtCore.Qt.UserRole))
        if info is None:
            self._clear_preview()
        elif self._preview_info is not info:
            # 预览在重建期间未被清过：同一 info 对象（切分类/搜索）说明
            # 预览本就显示它，不必重刷；reload 后 _info_by_name 换了新
            # 对象，须按新数据重刷
            self._update_preview(info)

    def _category_label(self):
        key = self._category_key
        if key in (KEY_ALL, None):
            return "全部"
        if key == KEY_FAV:
            return "收藏"
        if key == KEY_CODE:
            return "代码块"
        if key == KEY_HDA:
            return "HDA"
        if key.startswith(CAT_PREFIX):
            return key[len(CAT_PREFIX):] or "节点参数"
        if key.startswith(TAG_PREFIX):
            return "标签 " + key[len(TAG_PREFIX):]
        if key.startswith(LEVEL_PREFIX):
            return key[len(LEVEL_PREFIX):]
        return key

    def _tooltip_for(self, info):
        lines = [self._display_label(info), "内部名称: " + info.name]
        meta = []
        if info.net_category:
            meta.append(info.net_category)
        if info.node_count >= 0:
            meta.append("{} 个节点".format(info.node_count))
        if meta:
            lines.insert(2, " • ".join(meta))
        if info.houdini_version:
            lines.append("版本: " + info.houdini_version)
        tags = metadata.get_tags(info.name)
        if tags:
            lines.append("标签: " + ", ".join(tags))
        if info.comment:
            lines.append(info.comment)
        if info.patterns:
            # 焦点只显示节点名末段（"Sop/attribwrangle" → "attribwrangle"）
            lines.append("焦点: " + ", ".join(
                p.rsplit("/", 1)[-1] for p in info.patterns))
        # 整段富文本信封：tooltip 按 Qt 的 mightBeRichText 启发式渲染，
        # 共享库的备注/名称里出现 "<img ..." 之类标记就会被当 HTML 解释
        # （可把本地文件读进 UI、伪造排版）——全部字段过 html.escape 后
        # 包进 white-space:pre，所见即原文（与 _show_tags 同一防线）
        return "<span style='white-space:pre'>{}</span>".format(
            html.escape("\n".join(lines)))

    # ---------------- 图标与预览 ----------------

    def thumb_pixmap(self, info, w, h):
        """卡片缩略图：cover 裁剪铺满 (w, h)，按 (名,宽,高,dpr) 缓存。

        GIF 取首帧同样 cover（GIF 无裁剪流程，中心裁剪兜底）；
        无缩略图时占位图走同一 cover 路径。
        """
        dpr = self.list.devicePixelRatioF()
        if dpr <= 0:
            dpr = 1.0
        key = (info.name, w, h, round(dpr, 2))
        pm = self._cover_cache.get(key)
        if pm is not None:
            return pm
        # 该 pixmap 只用于 delegate 的卡片缩略图绘制：按显示需求取档
        # （显示尺寸×设备像素比；QIcon 不放大、只就近缩小），不再固定
        # 1024——QIcon 按请求尺寸生成并内部缓存位图，1024 档每个 recipe
        # 常驻近原图分辨率的大位图
        if getattr(info, "is_code", False) \
                and not metadata.get_thumb(info.name):
            # 代码块无自定义缩略图：直接渲染代码文本（顶部对齐、不做
            # cover——文本必须从第一行可读；代码内容变更后由编辑入口
            # 清 _cover_cache 失效）
            pm = codeblock.render_code_pixmap(info.code, info.language,
                                              w, h, dpr)
        else:
            # 按设备像素取源、cover 出 w*dpr × h*dpr 再标 DPR——直接裁
            # 成 w×h（DPR 恒 1）的话 HiDPI 屏（125%/150% 缩放）必发糊，
            # codeblock.render_code_pixmap 是正确对照组
            want = max(64, int(max(w, h) * dpr))
            src = self._base_icon(info).pixmap(want, want)
            pm = _cover_crop(src, max(1, int(w * dpr)), max(1, int(h * dpr)))
            if pm is not None:
                pm.setDevicePixelRatio(dpr)
            else:
                pm = self._placeholder.pixmap(w, h)
        if len(self._cover_cache) >= _COVER_CACHE_MAX:
            self._cover_cache.clear()   # 上限兜底：旧尺寸条目整表让位
        self._cover_cache[key] = pm
        return pm

    def _base_icon(self, info):
        """无角标的底图（按内部名缓存）。"""
        icon = self._thumb_cache.get(info.name)
        if icon is not None:
            return icon
        thumb = metadata.get_thumb(info.name)
        if thumb:
            if thumb.lower().endswith(".gif"):
                # GIF 只取首帧：QImageReader 直接读第 0 帧，不依赖
                # QMovie 未 start() 时 jumpToFrame 的版本相关行为
                reader = QtGui.QImageReader(thumb)
                pm = reader.read()
                # ⚠ QImage 必须先转 QPixmap 再进 QIcon——Houdini 自带
                # PySide6 6.8.3 的 QIcon(QImage) 签名标注收
                # `QPixmap | QImage`、值分发实测拒绝（ValueError），与
                # capture.drawPixmap(QRect, QPixmap, QRectF) 同款坑
                #（headless 实证：QIcon(QImage) FAILS / QIcon(QPixmap) OK）
                icon = (QtGui.QIcon(QtGui.QPixmap.fromImage(pm))
                        if not pm.isNull() else None)
            else:
                icon = QtGui.QIcon(thumb)
        if icon is None and info.category == "hda":
            # operator HDA 无自定义缩略图：回退 definition.icon() 的图标
            # 名（hou.qt.Icon 取自 Houdini 图标索引，GUI 限定；未知名字/
            # 无头返回 None 落占位图）
            icon = self._hda_icon(info)
        if icon is None:
            # 占位结果也入缓存：无缩略图条目在搜索防抖下高频重过滤，
            # 不缓存则每次都走 get_thumb 的 _to_abs + os.path.exists
            # （缩略图增删的入口都按名 pop _thumb_cache，缓存不会失真）
            self._thumb_cache[info.name] = self._placeholder
            return self._placeholder
        self._thumb_cache[info.name] = icon
        return icon

    def _hda_icon(self, info):
        """operator HDA 卡片的回退图标（QIcon 或 None）。

        icon() 有两种形态（真机实测）：普通图标名（hou.qt.Icon 走图标
        索引）与 opdef:/…?IconSVG|IconImage 内嵌 section 引用——Houdini
        保存资产默认 SaveIcon=1 把图标打进文件，此时 hou.qt.Icon 不认
        opdef 路径（每卡报一条 DEBUG），改走 section 直读渲染。固定
        256px 档取图（同 _placeholder_icon 的理由：QIcon 只缩小不放大）；
        结果入 _thumb_cache，设置/清除缩略图入口按名 pop 失效。"""
        name = (getattr(info, "icon", "") or "").strip()
        if not name:
            return None
        if name.startswith("opdef:"):
            pm = self._hda_embedded_icon_pixmap(info, name)
            return QtGui.QIcon(pm) if pm is not None else None
        try:
            import hou
            icon = hou.qt.Icon(name, 256, 256)
        except Exception as exc:
            log.debug("hou.qt.Icon(%s) unavailable: %s", name, exc)
            return None
        try:
            pm = icon.pixmap(256, 256)
        except Exception:
            return None
        if pm is None or pm.isNull():
            return None
        return icon

    def _hda_embedded_icon_pixmap(self, info, opdef_path):
        """读 HDA 内嵌图标渲染成 QPixmap。

        扫描层已把字节读进 info.icon_bytes（opdef 形态、指纹缓存自带）
        则直接渲染、免查库；为空才走兜底——find_hda_definition +
        store._read_icon_bytes（gzip 口径统一在 store，真机探针语义），
        覆盖非扫描来源的 info。definitionsInFile 结果按 library 路径缓存
        （一个文件几十张卡的库只解析一次；reload/导入时随缓存一起清）。
        SVG 走 QSvgRenderer、位图走 QImage.fromData（解码插件缺失时返回
        None 落占位图）。"""
        want = 256
        data = bytes(getattr(info, "icon_bytes", b"") or b"")
        try:
            if not data:
                defn = self._hda_defns_cache.get(info.library)
                if defn is None:
                    defn = store.find_hda_definition(info)
                    if defn is None:
                        return None
                    self._hda_defns_cache[info.library] = defn
                data = store._read_icon_bytes(
                    defn, opdef_path.rsplit("?", 1)[-1].strip())
        except Exception as exc:
            log.debug("read embedded icon %s failed: %s", opdef_path, exc)
            return None
        if not data:
            return None
        is_svg = opdef_path.endswith("SVG") or data.lstrip()[:1] == b"<"
        try:
            if is_svg:
                from PySide6 import QtSvg
                renderer = QtSvg.QSvgRenderer(QtCore.QByteArray(data))
                if not renderer.isValid():
                    return None
                pm = QtGui.QPixmap(want, want)
                pm.fill(QtCore.Qt.transparent)
                p = QtGui.QPainter(pm)
                renderer.render(p, QtCore.QRectF(0, 0, want, want))
                p.end()
                return pm
            img = QtGui.QImage.fromData(data)
            if img.isNull():
                return None
            return QtGui.QPixmap.fromImage(img)
        except Exception as exc:
            log.debug("render embedded icon %s failed: %s",
                      opdef_path, exc)
            return None

    def _placeholder_icon(self):
        # 256px 档：QIcon 不会把小图放大，占位图太小会在大网格下与真实
        # 缩略图尺寸不一致；给足尺寸让各档位都由 QIcon 缩小呈现
        pm = QtGui.QPixmap(256, 168)
        pm.fill(QtGui.QColor(theme.color("INK_800")))
        painter = QtGui.QPainter(pm)
        painter.setPen(QtGui.QColor(theme.color("TEXT_4")))
        f = painter.font()
        f.setPixelSize(22)
        painter.setFont(f)
        painter.drawText(pm.rect(), QtCore.Qt.AlignCenter, "recipe")
        painter.end()
        return QtGui.QIcon(pm)

    def _on_size_changed(self, val):
        self.size_label.setText("{}px".format(val))
        self._apply_grid_size()

    def thumb_height(self):
        """当前卡片缩略图区高度（delegate paint 与 gridSize 共用）。"""
        return self._thumb_h

    def _apply_grid_size(self):
        base = int(self.size_slider.value())   # 缩略图宽度基准
        self._thumb_h = int(base * 0.66)
        self.list.setIconSize(QtCore.QSize(base, self._thumb_h))
        card_w = base + _CardDelegate.MARGIN * 2
        grid_h = (GRID_CARD_GAP + _CardDelegate.MARGIN + self._thumb_h
                  + self._card_delegate.text_block_height() + GRID_CARD_GAP)
        self.list.setGridSize(QtCore.QSize(
            card_w + GRID_CARD_GAP * 2, grid_h))
        # cover 缓存不在本函数清：它随滑条 valueChanged 连发，而缓存键
        # 含 (名,宽,高)，旧尺寸条目不会被误用——统一在 sliderReleased 清

    def _on_selection_changed(self, current, _previous=None):
        if current is None:
            self._clear_preview()
            return
        info = self._info_by_name.get(current.data(QtCore.Qt.UserRole))
        if info is not None:
            self._update_preview(info)

    def _selected_info(self):
        item = self.list.currentItem()
        if item is None:
            return None
        return self._info_by_name.get(item.data(QtCore.Qt.UserRole))

    def _clear_selection(self):
        """点空白处取消选中：currentItem 置空，预览面板随之复位。"""
        self.list.setCurrentRow(-1)

    def _clear_preview(self):
        self._preview_info = None   # 空态即无预览对象，防 _view_image 摸旧值
        self._stop_preview_movie()
        self._preview_pm = None
        self.preview_code.setVisible(False)   # 代码视图让位回预览图
        self.preview_label.setVisible(True)
        self.preview_label.setPixmap(QtGui.QPixmap())
        self.preview_label.setText("未选中")
        self.preview_label.setCursor(QtCore.Qt.ArrowCursor)
        self.preview_label.setToolTip("")
        self.preview_name.setText("")
        # 空态也保留竖条（默认色，位置同选中态）：名称行版式不跳动
        self.preview_name.set_bar_color(_CardDelegate.BAR_DEFAULT)
        # 空态与选中态同版式：标签保留、值留空（用户指定）
        self.preview_meta.setText(
            "内部名称: \n类型: \n来源: ")
        self.meta_cell_category.setText("子菜单: ")
        self.meta_cell_network.setText("层级: ")
        self.meta_cell_version.setText("版本: ")
        self.meta_cell_targets.setText("焦点: ")
        self.meta_panel.setVisible(True)
        self.preview_comment.setText("")
        # doc 分支会把 comment 藏起来——必须恢复，否则布局里没有任何
        # stretch 项，剩余空间会把空的名字标签/卡片拉伸推挤（空态错乱）
        self.preview_comment.setVisible(True)
        self.preview_doc.stop_media()   # 隐藏后内联 GIF 仍在逐帧烧 CPU，一并停掉
        self.preview_doc.setVisible(False)
        self.tags_view.setText("（无标签）")
        self._apply_tags_panel_theme(None)

    def _view_image(self):
        """点击预览缩略图：弹大图查看器（原图分辨率，GIF 播放动画）。"""
        info = self._preview_info
        if info is None:
            return
        thumb = metadata.get_thumb(info.name)
        if not thumb:
            return
        dlg = _ImageViewerDialog(self, thumb,
                                 "大图 - {}".format(
                                     self._display_label(info)))
        dlg.exec_()
        dlg.deleteLater()   # exec_ 的模态框用完即释放，防积存

    def _update_preview(self, info):
        self._preview_info = info
        fav = metadata.is_favorite(info.name)
        self.preview_name.setText(self._display_label(info))
        # 名称竖条与卡片行1同色：自定义色=主题色，无色=卡片默认竖条色
        self.preview_name.set_bar_color(
            metadata.get_color(info.name) or _CardDelegate.BAR_DEFAULT)
        lib = os.path.basename(info.library) if info.library else ""
        if getattr(info, "is_code", False):
            # 代码块的元信息：语言/修改时间/行数（无库来源、无网络层级）
            self.preview_meta.setText("\n".join([
                "内部名称: " + info.name,
                "类型: " + store.CATEGORY_LABELS.get(info.category,
                                                     info.category),
                "来源: 面板内建",
            ]))
            self.meta_cell_category.setText("子菜单: 无")
            self.meta_cell_network.setText("语言: " + info.language_label)
            self.meta_cell_version.setText(
                "修改: " + (info.modified or "—"))
            self.meta_cell_targets.setText(
                "行数: {}".format(info.code.count("\n") + 1
                                  if info.code else 0))
        else:
            self.preview_meta.setText("\n".join([
                "内部名称: " + info.name,
                "类型: " + store.CATEGORY_LABELS.get(info.category,
                                                     info.category),
                "来源: " + lib,
            ]))
            net_meta = []
            if info.net_category:
                net_meta.append(info.net_category)
            if info.node_count >= 0:
                net_meta.append("{} 节点".format(info.node_count))
            self.meta_cell_category.setText(
                "子菜单: " + (info.submenu or "无"))
            self.meta_cell_network.setText("层级: " + " • ".join(net_meta))
            self.meta_cell_version.setText("版本: " + info.houdini_version)
            self.meta_cell_targets.setText(
                "焦点: " + (", ".join(
                    p.rsplit("/", 1)[-1] for p in info.patterns)
                    if info.patterns else ""))
        self.meta_panel.setVisible(True)
        # 文档区：有文档渲染 markdown（内联 GIF/视频按钮），
        # 无文档回退显示官方备注（读一次按内容判空——doc_exists +
        # read_doc 连读两遍盘是纯浪费）
        doc_text = metadata.read_doc(info.name)
        if doc_text.strip():
            self.preview_doc.set_doc_dir(metadata.doc_dir(info.name))
            self.preview_doc.set_markdown_with_media(doc_text)
            self.preview_doc.setVisible(True)
            self.preview_doc.setEnabled(True)
            self.preview_comment.setVisible(False)
        else:
            self.preview_doc.stop_media()   # 切到无文档条目：停掉上一卡的 GIF
            self.preview_doc.setVisible(False)
            self.preview_comment.setVisible(True)
            self.preview_comment.setText(
                info.comment or "（无备注——点「编辑文档」补一篇用法说明）")
        self._show_tags(metadata.get_tags(info.name))
        self._apply_tags_panel_theme(info)

        # 大图预览：GIF 动起来，其余静态缩放；有图时光标手形提示可点。
        # 原图存 _preview_pm（面板变宽时 _refresh_preview_image 从原图
        # 重采样，不重读文件也不糊）
        self._stop_preview_movie()
        self.preview_label.setText("")
        self._preview_pm = None
        thumb = metadata.get_thumb(info.name)
        if getattr(info, "is_code", False) and not thumb:
            # 代码块无自定义缩略图：预览位显示带高亮的只读代码（编辑走
            # 右键菜单）；预览图让位
            self.preview_label.setVisible(False)
            self.preview_code.setVisible(True)
            self.preview_code.set_code(info.code, info.language)
            return
        self.preview_code.setVisible(False)
        self.preview_label.setVisible(True)
        if thumb:
            self.preview_label.setCursor(QtCore.Qt.PointingHandCursor)
        else:
            self.preview_label.setCursor(QtCore.Qt.ArrowCursor)
            self.preview_label.setToolTip("")
        if thumb and thumb.lower().endswith(".gif") \
                and not _gif_over_budget(thumb):
            # 播放期全帧预算（docs.py 同款语义，2026-12-02 审查修复）：
            # 预览是选中卡片即自动开播，CacheAll 全帧缓存随帧数无上限，
            # 超限动画不建 QMovie、落进下面静态分支只读首帧
            movie = QtGui.QMovie(self.preview_label)
            movie.setFileName(thumb)
            movie.setCacheMode(QtGui.QMovie.CacheAll)
            movie.jumpToFrame(0)
            self._preview_pm = movie.currentPixmap()   # 原始尺寸首帧
            # 与大图查看器同一手法：不 setMovie、不依赖 setScaledSize
            # （GIF 解码器不支持 QImageReader 缩放，帧按原始尺寸交付
            # ），frameChanged 时按当前预览框手动缩放交付帧
            movie.frameChanged.connect(self._show_preview_movie_frame)
            if not self._preview_pm.isNull():
                self._show_preview_movie_frame()
            movie.start()
            self._preview_movie = movie
        elif thumb:
            pm = QtGui.QPixmap(thumb)
            if not pm.isNull():
                self._preview_pm = pm
                self.preview_label.setPixmap(pm.scaled(
                    self._preview_box(), QtCore.Qt.KeepAspectRatio,
                    QtCore.Qt.SmoothTransformation))
            else:
                self._clear_preview_image()
        else:
            self._clear_preview_image()

    def _apply_tags_panel_theme(self, info):
        """预览标签栏统一卡片规范：INK_900 面 + 1px LINE，不随卡片主题色
        （主题色只留在卡片 3px 竖条/标签点等点缀处；标签文字仍按各自的
        标签色显示）。"""
        self.tags_panel.setStyleSheet(
            "QFrame#tagsPanel {{ background-color: {bg}; "
            "border: 1px solid {line}; border-radius: 8px; }}".format(
                bg=theme.color("INK_900"), line=theme.color("LINE")))

    def _preview_box(self):
        """预览图可用绘制区（标签当前尺寸 - 边距）。"""
        return QtCore.QSize(max(1, self.preview_label.width() - 8),
                            self.PREVIEW_H - 8)

    def _show_preview_movie_frame(self):
        """预览 GIF 的当前帧按预览框手动缩放后显示（与大图查看器的
        _show_movie_frame 同一手法，对"setScaledSize 是否有效"两种现实
        都正确）。"""
        movie = self._preview_movie
        if movie is None:
            return
        pm = movie.currentPixmap()
        if pm.isNull():
            return
        box = self._preview_box()
        fitted = pm.size().scaled(box, QtCore.Qt.KeepAspectRatio)
        if pm.width() != fitted.width() or pm.height() != fitted.height():
            pm = pm.scaled(fitted, QtCore.Qt.KeepAspectRatio,
                           QtCore.Qt.SmoothTransformation)
        self.preview_label.setPixmap(pm)

    def _refresh_preview_image(self):
        """预览标签宽度变化（面板拉伸）后按新宽度重渲染当前预览图。"""
        if self._preview_info is None:
            return
        thumb = metadata.get_thumb(self._preview_info.name)
        if not thumb:
            return
        if thumb.lower().endswith(".gif"):
            movie = self._preview_movie
            if movie is not None:
                # 帧经 _show_preview_movie_frame 按当前预览框手动缩放：
                # 强制重投当前帧即按新宽度重渲染（不等下一帧播放）
                movie.jumpToFrame(max(0, movie.currentFrameNumber()))
        elif self._preview_pm is not None and not self._preview_pm.isNull():
            self.preview_label.setPixmap(self._preview_pm.scaled(
                self._preview_box(), QtCore.Qt.KeepAspectRatio,
                QtCore.Qt.SmoothTransformation))

    def _clear_preview_image(self):
        self.preview_label.setText("无缩略图\n（右键卡片 → 设置缩略图）")
        self.preview_label.setCursor(QtCore.Qt.ArrowCursor)
        self.preview_label.setToolTip("")

    def _stop_preview_movie(self):
        movie = self._preview_movie
        if movie is not None:
            try:
                movie.stop()
                # movie 挂在 preview_label 下：不显式释放则 C++ 对象随
                # label 滞留，CacheAll 的 GIF 全帧缓存一并滞留
                movie.deleteLater()
            except RuntimeError as exc:
                log.debug("stop preview movie failed: %s", exc)
        self.preview_label.setMovie(None)
        self._preview_movie = None

    # ---------------- 应用（双击 / 按钮） ----------------

    # 同一配方重复应用去重窗口（秒）：双击序列偶尔会漏进第二发（拖拽
    # 落网后紧跟的平台级 DblClick、事件循环重入、连点节奏尾巴等），会
    # 造成重复通知与节点/代码重复创建。
    APPLY_DEDUP_WINDOW = 1.2

    def _apply_gated(self, info, apply_fn):
        """入口层同配方去重：窗口内的重复应用直接吞掉（不刷时间戳，让
        下一次真正点击在窗口期满后正常触发），被吞时给一句 toast 反馈、
        不静默。apply_fn 返回 False（未真正应用）或抛异常都回滚时间戳
        ——失败不占闸，修正层级后可立即重试。gate 在用户入口层，
        _apply_recipe 返回是否真正应用但自身吞异常（smoke test 直接调它）。"""
        now = time.monotonic()
        last = getattr(self, "_last_apply", None)
        if last is not None and last[0] == info.name \
                and now - last[1] < self.APPLY_DEDUP_WINDOW:
            status("（{} 的重复应用已忽略，稍候再试）".format(
                self._display_label(info)), severity="info")
            return False
        self._last_apply = (info.name, now)
        try:
            applied = bool(apply_fn())
        except Exception:
            self._last_apply = last
            raise
        if not applied:
            self._last_apply = last
        return applied

    def _on_double_click(self, item):
        info = self._info_by_name.get(item.data(QtCore.Qt.UserRole))
        if info is not None:
            self._apply_gated(info, lambda: self._apply_recipe(info))

    def _apply_recipe(self, info):
        """按类型分发应用；错误进 toast 通知，不打断窗口。

        Tool 走官方工具架参数（立即在当前网络创建并 frame 框选），
        与"点工架按钮"同体验；预设/装饰类需要先选中目标节点。

        返回 True = 已真正应用；False = 未应用（前置不满足/失败/不支持
        的类型）——_apply_gated 据此回滚去重时间戳，失败不占闸。
        """
        try:
            if getattr(info, "is_code", False):
                # 代码块双击 = 追加到全部选中节点（2026-10 用户拍板）；
                # 无匹配参数的节点逐个跳过并汇报
                nodes = store.selected_nodes()
                if not nodes:
                    status(
                        "代码块：请先在场景中选中目标节点"
                        "（双击 = 把代码追加到选中节点的代码参数）",
                        severity="warning")
                    return False
                appended, skipped = codeblock.append_to_nodes(
                    nodes, info.language, info.code)
                if appended:
                    msg = "已把「{}」追加到 {} 个节点".format(
                        self._display_label(info), len(appended))
                else:
                    msg = "追加失败：「{}」没有可填充的节点".format(
                        self._display_label(info))
                if skipped:
                    msg += "；跳过 {} 个（{}）".format(len(skipped),
                                                      skipped[0])
                if appended:
                    status(msg, severity="success")
                else:
                    status(msg, severity="error")
                    return False
                return True
            elif info.category == "tool":
                editor = store.current_network_editor()
                if editor is None:
                    status("找不到网络编辑器面板，请先打开一个网络视图",
                           severity="warning")
                    return False
                store.apply_tool_recipe(info.name, pane=editor, mode="shelf")
                status("已把「{}」创建到当前网络".format(
                    info.display_label), severity="success")
                return True
            elif info.category == "hda":
                # operator HDA：双击 = 工具体验（临时安装 + 实例化见
                # _apply_hda_card，成功提示由其发出，不在此重复）
                editor = store.current_network_editor()
                if editor is None:
                    status("找不到网络编辑器面板，请先打开一个网络视图",
                           severity="warning")
                    return False
                return self._apply_hda_card(info, pane=editor,
                                            position=None, mode="shelf")
            elif info.category == "node":
                nodes = store.selected_nodes()
                if not nodes:
                    status("Node 预设：请先在场景中选中目标节点",
                           severity="warning")
                    return False
                store.apply_node_preset(info.name, nodes[0])
                status("已把预设应用到 {}".format(nodes[0].path()),
                       severity="success")
                return True
            elif info.category == "parm":
                nodes = store.selected_nodes()
                if not nodes:
                    status("参数预设：请先在场景中选中目标节点",
                           severity="warning")
                    return False
                store.apply_parm_preset(info.name, nodes[0])
                status("已把参数预设应用到 {}".format(nodes[0].path()),
                       severity="success")
                return True
            elif info.category == "decoration":
                nodes = store.selected_nodes()
                if not nodes:
                    status("Decoration：请先选中中心节点", severity="warning")
                    return False
                store.apply_decoration(info.name, nodes[0])
                status("已把装饰应用到 {}".format(nodes[0].path()),
                       severity="success")
                return True
            else:
                status(
                    "类型 {} 暂不支持面板内应用，请用官方菜单".format(info.category),
                    severity="warning")
                return False
        except store.ContextMismatch as exc:
            status(str(exc), severity="warning")
            return False
        except Exception as exc:
            log.warning("apply %s failed: %s", info.name, exc, exc_info=True)
            status("应用失败: {}".format(exc), severity="error")
            return False

    # ---------------- 拖拽进网络编辑器 ----------------

    def _apply_hda_card(self, info, pane, position, mode):
        """operator HDA 卡片应用（双击 shelf / 拖拽 drag 共用）。

        已装载 → 直接实例化；未装载 → 先会话级安装（链条驱动、不写
        OPlibraries，重启会话自动消失），完成后回调里实例化。成功提示
        由本方法发出（调用方不得重复提示）；层级不匹配抛 ContextMismatch
        由调用方转 warning（同步路径），回调路径就地处理。
        返回 True = 已创建或已排程（供 _apply_gated 占闸）。
        """
        store.check_hda_context(info, pane)   # 装库前先验层级，不匹配不白装
        if store.hda_installed(info):
            store.apply_hda(info, pane=pane, position=position, mode=mode)
            status("已把「{}」创建到当前网络".format(
                self._display_label(info)), severity="success")
            return True

        def _create():
            try:
                store.apply_hda(info, pane=pane, position=position,
                                mode=mode)
            except store.ContextMismatch as exc:
                status(str(exc), severity="warning")
                return
            except Exception as exc:
                log.warning("apply hda %s after install failed: %s",
                            info.name, exc, exc_info=True)
                status("创建失败: {}".format(exc), severity="error")
                return
            status("已临时安装 HDA 库并创建「{}」（重启会话自动卸载）"
                   .format(self._display_label(info)), severity="success")

        store.install_hda_files_deferred([info.library], on_complete=_create)
        return True

    def _start_drag(self, item):
        info = self._info_by_name.get(item.data(QtCore.Qt.UserRole))
        if info is None:
            return
        if info.category not in ("tool", "hda"):
            if getattr(info, "is_code", False):
                self._start_code_drag(info)
                return
            status(
                "{} 是 {} 类型：请先选中目标节点后双击应用（拖拽仅支持 Tool/HDA）"
                .format(self._display_label(info),
                        store.CATEGORY_LABELS.get(info.category, info.category)),
                severity="warning")
            return
        icon = self._base_icon(info)
        pm = icon.pixmap(56, 56)
        ghost = QtWidgets.QLabel(None)
        ghost.setPixmap(pm)
        ghost.setWindowFlags(QtCore.Qt.Tool | QtCore.Qt.FramelessWindowHint
                             | QtCore.Qt.WindowStaysOnTopHint)
        ghost.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        ghost.setAttribute(QtCore.Qt.WA_ShowWithoutActivating)
        ghost.setStyleSheet(
            "background-color: rgba(13, 99, 153, 0.35); border-radius: 6px;")
        ghost.move(QtGui.QCursor.pos() + QtCore.QPoint(16, 16))
        ghost.show()
        self._drag_state = {"info": info, "ghost": ghost}
        QtWidgets.QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj is self.list.viewport()                 and event.type() == QtCore.QEvent.Type.Resize:
            self._empty_state.setGeometry(self.list.viewport().rect())
            return False
        if getattr(self, "_code_drag_active", False):
            # 代码块拖拽：只吞掉「目标是异语言代码编辑器」的 Drop——
            # Houdini 的写入处理不会执行；其余事件一律放行
            if event.type() == QtCore.QEvent.Drop:
                if not self._code_drop_language_ok():
                    self._code_drag_vetoed = True
                    return True
                return False
            return False
        state = self._drag_state
        if state is not None:
            et = event.type()
            if et == QtCore.QEvent.MouseMove:
                ghost = state["ghost"]
                ghost.move(QtGui.QCursor.pos() + QtCore.QPoint(16, 16))
                # 落点探查（HOM 的 paneTabUnderCursor）按 ~50ms 节流、
                # 样式只在翻转时写：拖拽全程每个 MouseMove 都查会话 +
                # setStyleSheet 重复解析 repolish，60Hz 下全程白烧
                now = time.monotonic()
                if now - state.get("over_check_at", 0.0) >= 0.05:
                    state["over_check_at"] = now
                    over = store.network_editor_under_cursor() is not None
                    if over != state.get("was_over"):
                        state["was_over"] = over
                        ghost.setStyleSheet(
                            "background-color: rgba(13, 99, 153, 0.55);"
                            if over else
                            "background-color: rgba(13, 99, 153, 0.25);")
                return True
            if et == QtCore.QEvent.MouseButtonRelease \
                    and event.button() == QtCore.Qt.LeftButton:
                self._finish_drag()
                return True
            if et == QtCore.QEvent.KeyPress and event.key() == QtCore.Qt.Key_Escape:
                self._cancel_drag()
                return True
        return super().eventFilter(obj, event)

    def _finish_drag(self):
        state = self._drag_state
        if state is None:
            return
        self._teardown_drag()
        info = state["info"]
        pane = store.network_editor_under_cursor()
        if pane is None:
            return
        position = None
        try:
            position = pane.cursorPosition()
        except Exception as exc:
            log.debug("cursorPosition failed, fallback to apply default: %s", exc)
        def _do_apply():
            if info.category == "hda":
                # HDA 卡的成功提示由 _apply_hda_card 发出（含临时安装
                # 语义），外层通用提示跳过、不双通道
                return self._apply_hda_card(info, pane=pane,
                                            position=position, mode="drag")
            store.apply_tool_recipe(info.name, pane=pane, position=position,
                                    mode="drag")
            return True   # 抛异常 = 失败回滚闸；正常返回 = 已应用

        try:
            if self._apply_gated(info, _do_apply):
                if info.category != "hda":
                    status("已在当前网络中创建 {}".format(
                        self._display_label(info)), severity="success")
        except store.ContextMismatch as exc:
            status(str(exc), severity="warning")
        except Exception as exc:
            log.warning("drag apply %s failed: %s", info.name, exc, exc_info=True)
            status("创建失败: {}".format(exc), severity="error")

    def _cancel_drag(self):
        self._teardown_drag()

    def _teardown_drag(self):
        state = self._drag_state
        if state is None:
            return
        self._drag_state = None
        QtWidgets.QApplication.instance().removeEventFilter(self)
        ghost = state["ghost"]
        ghost.hide()
        ghost.deleteLater()

    def _code_drop_language_ok(self):
        """Drop 落点语言检查：光标下参数面板显示的代码节点与拖拽卡片
        同语言（或根本不是代码编辑器）返回 True 放行；异语言返回 False
        并给出 toast 提示。识别不了也放行——无法确定就不拦。"""
        info = getattr(self, "_code_drag_info", None)
        if info is None:
            return True
        try:
            import hou
            tab = hou.ui.paneTabUnderCursor()
            if tab is None or tab.type() != hou.paneTabType.Parm:
                return True
            node = tab.currentNode()
            node_lang = codeblock.node_code_language(node) \
                if node is not None else None
        except Exception as exc:
            log.debug("code drop language check failed: %s", exc)
            return True
        if node_lang is None or node_lang == info.language:
            return True
        msg = "{} 代码块不能拖入 {} 编辑器（{}）".format(
            codeblock.LANGUAGE_LABELS[info.language],
            codeblock.LANGUAGE_LABELS[node_lang], node.path())
        status(msg, severity="warning")
        return False

    def _start_code_drag(self, info):
        """代码块拖拽（终态）：放行原生落点 + 参数模板可见性往返触发
        面板重建修复显示；网络编辑器分支 = 代码节点并入 / 空白创建节点。

        探针实证（2026-10-18/20 用户会话）：内建 VEX 编辑器是 GL 虚拟
        控件，其原生落点把多行文本写进编辑器但显示层不重算（只渲染首
        行、其余可框选不可见）——显示 bug；拖拽来源（外部文本/文件拖）
        与 Ctrl+Enter 提交对显示 bug 全部无关。机制——纯公开 API，无
        模拟/无剪贴板/无注入：
        1. QDrag 正常发车、**不拦截 Drop**——Houdini 自己的落点处理
           负责定位+写入（定位与数据都对）；
        2. exec 返回非 Ignore（落点被接受）后走
           _refresh_dropped_editor_display：拖放瞬间光标悬在编辑器上，
           paneTabUnderCursor 识别节点，跨事件周期翻载体参数
           （autobind/maintainstate）的隐藏旗标两次——每次真实变更各
           触发一次面板整体重建，编辑器控件销毁重建后显示正常，结束时
           旗标归位；
        3. 载体缺失/识别失败一律静默（普通文本框的原生落点显示本来就
           是好的）；语言错配（Python 卡拖进 VEX 编辑器或反向）在拖放
           层拦截：Drop 事件流经应用过滤器，目标是异语言代码编辑器时
           直接吞掉——写入根本不发生；过滤器识别不了的旁路落点事后只
           给 toast 提示。
        拖在网络编辑器上：原生落点不接受外来文本（exec 返回 Ignore），
        落点命中同语言代码节点 → NodeCodeDialog 并入；异语言代码节点 →
        拒绝（不并入不创建）；空白 → 创建对应节点并填码（同 recipe
        拖拽语义）。
        """
        drag = QtGui.QDrag(self)
        # 载荷只装 text/plain（坑注见 codeblock.build_drag_mime）：
        # nodePath 官方格式曾被用来装代码以"最大化兼容面"，实测落点
        # 控件按节点路径解析载荷——代码逗号被当路径列表分隔符吞成
        # 空格（2026-10-28 H21/H22 双版本复现），该格式必须保持节点
        # 路径语义、不得携带任意文本
        mime = codeblock.build_drag_mime(info.code)
        drag.setMimeData(mime)
        pm = codeblock.render_code_pixmap(
            info.code, info.language, 72, 48,
            self.list.devicePixelRatioF())
        drag.setPixmap(pm)
        drag.setHotSpot(QtCore.QPoint(pm.width() // 2, pm.height() // 2))
        # 语言错配在拖放层拦截：真实拖放的 Drop 事件流经应用过滤器，
        # 目标是异语言代码编辑器时直接吞掉——Houdini 的写入处理根本
        # 不会执行，从根上拒绝，无需任何事后撤销
        self._code_drag_info = info
        self._code_drag_vetoed = False
        self._code_drag_active = True
        QtWidgets.QApplication.instance().installEventFilter(self)
        try:
            result = drag.exec(QtCore.Qt.CopyAction)
        finally:
            self._code_drag_active = False
            QtWidgets.QApplication.instance().removeEventFilter(self)
        drag.deleteLater()
        pane = store.network_editor_under_cursor()
        # 拖拽落网后紧跟的平台级 DblClick 会再跑一次 _apply_recipe（重复
        # 通知 + 选中节点被误追加），与 _finish_drag 同款：先盖
        # 去重时间戳，让紧跟的第二发被 _apply_gated 吞掉。中途取消（落点
        # 无效且不在任何网络编辑器上）没有落网、没有尾巴——盖了闸反而把
        # 随后 1.2s 内的正常双击吞掉且不刷时间戳
        if self._code_drag_vetoed or result != QtCore.Qt.IgnoreAction \
                or pane is not None:
            self._last_apply = (info.name, time.monotonic())
        if self._code_drag_vetoed:
            return   # Drop 已被吞掉，什么都没写入，提示已在过滤器里给出
        if result != QtCore.Qt.IgnoreAction:
            self._refresh_dropped_editor_display(language=info.language)
            return
        if pane is None:
            return
        # 拖在已有代码节点上：同语言 → 弹自建编辑器并入；异语言 → 拒绝
        # （不并入、也不 fallback 成在旁边凭空创建异语言节点）；空白或
        # 非代码节点 → 走创建。自建编辑器是内建 GL 编辑器多行拖放渲染
        # bug（2026-10-18 实验排除）之外验证多年的替代形态，见
        # codeblock.NodeCodeDialog
        try:
            target = codeblock.find_code_node_at(pane, None)
        except Exception as exc:
            log.debug("find code node failed: %s", exc)
            target = None
        if target is not None:
            target_lang = codeblock.node_code_language(target)
            if target_lang != info.language:
                msg = "{} 代码块不能拖入 {} 代码节点 {}（语言不匹配）".format(
                    codeblock.LANGUAGE_LABELS[info.language],
                    codeblock.LANGUAGE_LABELS[target_lang], target.path())
                status(msg, severity="warning")
                return
            parm_name = codeblock.code_parm_name(target, info.language)
            parm = target.parm(parm_name) if parm_name else None
            # 写回前与 append_to_nodes 同一套三态预检（dev-notes/codeblock.md
            # 「追加写入的三态预检」）：带表达式/关键帧/channel reference 的
            # 参数上 set() 静默失效却报成功，带引用时还会顺链覆盖被引用参
            # 数——并入路径此前漏了同款防护。预检在弹窗前做：不可写参数不
            # 开窗，也顺带消除"预填 existing 吞成空串"的误导
            reason = codeblock.check_parm_writable(parm) if parm is not None \
                else "无 {} 参数".format(parm_name)
            if reason:
                msg = "并入已跳过：{} {}".format(target.path(), reason)
                log.warning(msg)
                status(msg, severity="warning")
                return
            try:
                existing = parm.unexpandedString()
            except Exception as exc:
                log.debug("read existing code failed: %s", exc)
                existing = ""
            dlg = codeblock.NodeCodeDialog(
                self, target.path(), parm_name, info.language,
                existing, info.code)
            accepted = dlg.exec_() == QtWidgets.QDialog.Accepted
            code_out = dlg.result_code() if accepted else None
            dlg.deleteLater()   # exec_ 的模态框用完即释放，防积存
            if not accepted:
                return
            try:
                import hou
                with hou.undos.group("HouTools 并入代码块"):
                    # 预检已确认干净参数，follow_parm_reference=False 与
                    # append_to_nodes 同款双保险
                    parm.set(code_out, follow_parm_reference=False)
            except Exception as exc:
                log.warning("merge code failed: %s", exc, exc_info=True)
                status("并入失败: {}".format(exc), severity="error")
                return
            status("已把「{}」并入 {}".format(
                self._display_label(info), target.path()), severity="success")
            return
        position = None
        try:
            position = pane.cursorPosition()
        except Exception as exc:
            log.debug("cursorPosition failed, apply default: %s", exc)
        try:
            import hou
            # 单 undo 槽（与追加/并入一致）：否则创建+填码落两条记录，
            # 一次 Ctrl+Z 只撤掉代码、节点残留
            with hou.undos.group("HouTools 创建代码节点"):
                node = codeblock.create_node_with_code(
                    pane.pwd(), info.language, info.code,
                    self._display_label(info), position)
            status("已在当前网络创建 {} 并填入代码".format(
                node.name()), severity="success")
        except Exception as exc:
            log.warning("code drag create failed: %s", exc, exc_info=True)
            status("创建失败: {}".format(exc), severity="error")

    def _refresh_dropped_editor_display(self, language=None):
        """原生落点写入后触发参数面板整体重建，修复 GL 编辑器多行拖放
        只渲染首行的显示 bug（数据本身正确）。

        实测定律（2026-10-20 多轮会话）：parm.set 值变更、重绘（拖面板/
        切窗口）、别处新开面板（浮动/复制——新实例天生干净但救不了旧实
        例）、搜索过滤全部无效；唯一有效的是让面板整体重建（编辑器控件
        销毁重建），且只在「模板组真的变了」时触发——同一脚本内关了又
        开被判净零变化（节点首次定制那次例外），processEvents 救不了
        （面板重建走 Houdini 空闲队列，非 Qt 事件）。
        修复 = 两次真实变更各落一个事件周期：先翻载体隐藏旗标（第一
        跳），QTimer 延迟后翻回来（第二跳）——各触发一次重建，结束时
        旗标归位、面板外观零变化（载体选在用户看不到的位置：autobind
        在 wrangle 第二栏 Bindings）。参数值零触碰。
        语言错配只给 toast 提示不做撤销：正常情况下错配 Drop 已在事件过滤
        器层被吞掉（根本不会写进来），走到这里说明落点绕过了拦截（浮
        动窗等旁路），不可靠的事后撤销比如实提示更糟。
        识别失败/无载体一律静默返回（普通文本框的原生落点显示本来就是
        好的）；锁定 HDA 等修改被拒 → toast 提示。"""
        import hou
        tab = None
        try:
            tab = hou.ui.paneTabUnderCursor()
        except Exception as exc:
            log.debug("paneTabUnderCursor failed: %s", exc)
        node = None
        if tab is not None:
            try:
                if tab.type() == hou.paneTabType.Parm:
                    node = tab.currentNode()
            except Exception as exc:
                log.debug("currentNode failed: %s", exc)
        if language is not None and node is not None:
            node_lang = codeblock.node_code_language(node)
            if node_lang is not None and node_lang != language:
                msg = "{} 代码块不能拖入 {} 编辑器（{}）".format(
                    codeblock.LANGUAGE_LABELS[language],
                    codeblock.LANGUAGE_LABELS[node_lang], node.path())
                status(msg, severity="warning")
                return
        ptg = None
        if node is not None:
            try:
                ptg = node.parmTemplateGroup()
            except Exception as exc:
                log.debug("parmTemplateGroup failed: %s", exc)
        carrier = None
        if ptg is not None:
            for name in _CARRIER_PARM_NAMES:
                if ptg.find(name) is not None:
                    carrier = name
                    break
        if ptg is None or carrier is None:
            status("代码已插入落点", severity="success")
            return
        try:
            with hou.undos.group("HouTools 刷新编辑器"):
                template = ptg.find(carrier)
                template.hide(not template.isHidden())
                ptg.replace(carrier, template)
                node.setParmTemplateGroup(ptg)
        except Exception as exc:
            log.warning("editor display refresh failed: %s", exc, exc_info=True)
            status("刷新编辑器显示失败: {}".format(exc), severity="warning")
            return

        def _toggle_back():
            # 第二跳必须落在独立事件周期（见 docstring），否则两跳合并
            # 被判净零变化、面板不重建；旗标按当前值取反，天然自愈
            try:
                with hou.undos.group("HouTools 刷新编辑器"):
                    ptg2 = node.parmTemplateGroup()
                    t2 = ptg2.find(carrier)
                    t2.hide(not t2.isHidden())
                    ptg2.replace(carrier, t2)
                    node.setParmTemplateGroup(ptg2)
            except RuntimeError as exc:
                log.debug("editor display restore skipped: %s", exc)
            except Exception as exc:
                log.warning("editor display restore failed: %s", exc, exc_info=True)

        QtCore.QTimer.singleShot(_REFRESH_TOGGLE_DELAY_MS, _toggle_back)
        status("代码已插入落点（已触发面板重建）", severity="success")

    def _apply_code_blocks(self):
        """代码块数据变更后的轻量重建：不重扫 HDA 库，只并表 + 重建
        侧栏/网格，当前选中还在时按新数据刷新预览。"""
        self._code_infos = codeblock.list_code_infos()
        self._info_by_name = {r.name: r for r in self._recipes}
        clashes = sorted(
            set(self._info_by_name) & {c.name for c in self._code_infos})
        if clashes:
            # 与 reload() 同款撞名告警：创建侧查重只查代码目录、看不到
            # recipe 名册，新建/编辑撞名时 update 会用代码块静默顶掉
            # 同名 recipe——轻量路径此前漏了这层，用户要到下次全量重扫
            # 才看得到警告
            log.warning("code blocks shadow same-name recipes: %s",
                        ", ".join(clashes))
        self._info_by_name.update({c.name: c for c in self._code_infos})
        self._rebuild_sidebar()
        self._apply_filter()
        if clashes:
            status(
                "警告：代码块与配方重名（{}），同名配方卡片不可达"
                .format("、".join(clashes)), severity="warning")
        if self._preview_info is not None:
            current = self._info_by_name.get(self._preview_info.name)
            if current is not None:
                self._update_preview(current)

    def _new_code_block(self):
        """空白数据区右键「新建代码块」：弹窗录入（内部名称实时查重，
        重名/非法禁用确定键），确认才落盘为一卡一文件；创建后切到
        「代码块」段并选中新卡片（其他段看不到它，主动亮出来）。"""
        dlg = codeblock.CodeEditorDialog(self, info=None)
        if dlg.exec_() != QtWidgets.QDialog.Accepted:
            dlg.deleteLater()   # exec_ 的模态框用完即释放，防积存
            return
        stem, language, code = dlg.result_values()
        dlg.deleteLater()
        try:
            codeblock.save_code(stem, language, code)
        except (OSError, RuntimeError) as exc:
            # 落盘失败必须可见（磁盘满/只读/杀软占用）：弹窗已关、代码只
            # 在内存，异常抛出 Qt 槽只有控制台 traceback = 用户写的代码
            # 无声丢失；不刷新列表，避免面板显示与磁盘不一致
            log.warning("save code block %s failed: %s", stem, exc)
            warn(self, "代码块",
                 "保存失败：{}\n（代码内容未能保存，请重试）".format(exc))
            return
        self._apply_code_blocks()
        self._select_category(KEY_CODE)
        for i in range(self.list.count()):
            if self.list.item(i).data(QtCore.Qt.UserRole) == stem:
                self.list.setCurrentRow(i)
                break
        status("已创建代码块「{}」（{}）".format(
            stem, codeblock.LANGUAGE_LABELS[language]), severity="success")

    def _edit_code(self, info):
        """编辑代码块内容/语言（内部名称创建后不可改——弹窗只读）。"""
        dlg = codeblock.CodeEditorDialog(self, info=info)
        if dlg.exec_() != QtWidgets.QDialog.Accepted:
            dlg.deleteLater()   # exec_ 的模态框用完即释放，防积存
            return
        stem, language, code = dlg.result_values()
        dlg.deleteLater()
        try:
            codeblock.save_code(info.name, language, code)   # 改语言=搬文件
        except (OSError, RuntimeError) as exc:
            # 落盘失败必须可见（磁盘满/只读/杀软占用）：弹窗已关、修改只
            # 在内存，静默抛槽 = 用户的编辑无声丢失
            log.warning("update code block %s failed: %s", info.name, exc)
            warn(self, "代码块",
                 "保存失败：{}\n（修改未能保存，请重试）".format(exc))
            return
        self._thumb_cache.pop(info.name, None)
        self._cover_cache.clear()   # 代码变了：代码文本缩略图全部重渲染
        self._apply_code_blocks()
        status("已更新代码块「{}」".format(info.name), severity="success")

    def _delete_code_block(self, info):
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("删除代码块")
        # 名称只显示一次（用户指定）：统一走显示链（自定义显示名 > 内部名
        # 末段），不重复展示内部全名
        box.setText("确定删除「{}」？\n（缩略图与文档也会一并清理）"
                    .format(self._display_label(info)))
        box.setStandardButtons(QtWidgets.QMessageBox.Yes
                               | QtWidgets.QMessageBox.No)
        localize_buttons(box)   # Yes → 确认、No → 取消
        choice = box.exec_()
        box.deleteLater()   # exec_ 的模态框用完即释放，防积存
        if choice != QtWidgets.QMessageBox.Yes:
            return
        try:
            codeblock.delete_code(info.name, info.language)
        except RuntimeError as exc:
            # 删除失败必须可见：异常抛出槽会让下面的元数据清理与列表
            # 刷新全部不执行，界面上却毫无线索
            log.warning("delete code block %s failed: %s", info.name, exc)
            warn(self, "删除代码块", str(exc))
            return
        metadata.clear_thumb(info.name)
        metadata.set_favorite(info.name, False)
        metadata.set_tags(info.name, [])
        metadata.set_display_name(info.name, None)
        metadata.set_color(info.name, None)
        # 与 _delete_recipe 同序同语义（代码卡元数据全按内部名复用）：
        # 弹窗承诺"文档也会一并清理"，stems 登记表只覆盖存活名册——漏了
        # 这两步，文档目录成永久孤儿、同名重建的新卡继承陈旧文档、已删名
        # 还参与撞名检测让 recipelib.json 只增不减
        metadata.delete_doc_dir(info.name)
        metadata.forget_stem(info.name)
        self._thumb_cache.pop(info.name, None)
        self._cover_cache.clear()
        self._apply_code_blocks()
        status("已删除代码块 {}".format(info.name), severity="success")

    def _on_code_context_menu(self, pos):
        """预览代码区右键：「编辑代码」（卡片右键同款入口的预览位版）。"""
        info = self._preview_info
        if info is None or not getattr(info, "is_code", False):
            return
        menu = QtWidgets.QMenu(self.preview_code)
        act_edit = menu.addAction("编辑代码")
        act = menu.exec_(self.preview_code.viewport().mapToGlobal(pos))
        menu.deleteLater()   # exec_ 的模态菜单用完即释放，防积存
        if act is act_edit:
            self._edit_code(info)

    # ---------------- 右键菜单 ----------------

    def _on_context_menu(self, pos):
        item = self.list.itemAt(pos)
        if item is None:
            # 空白数据区右键：新建代码块入口（2026-10 新功能）
            menu = QtWidgets.QMenu(self)
            act_new = menu.addAction("新建代码块")
            # QAbstractScrollArea 的右键事件投递给 viewport，customContext
            # MenuRequested 的 pos 是 viewport 坐标——必须经 viewport 转
            # 全局，用控件自身会偏移一个 frame（dev-notes「右键菜单体系」）
            act = menu.exec_(self.list.viewport().mapToGlobal(pos))
            menu.deleteLater()   # exec_ 的模态菜单用完即释放，防积存
            if act is act_new:
                self._new_code_block()
            return
        info = self._info_by_name.get(item.data(QtCore.Qt.UserRole))
        if info is None:
            return
        if getattr(info, "is_code", False):
            self._on_code_card_menu(pos, info, item)
            return
        fav = metadata.is_favorite(info.name)
        menu = QtWidgets.QMenu(self)
        act_fav = menu.addAction("取消收藏" if fav else "收藏")
        menu.addSeparator()
        # 恢复默认显示名不进菜单：自定义显示名留空确认即恢复
        act_rename = menu.addAction("自定义显示名")
        act_tags = menu.addAction("标签设置")
        menu.addSeparator()
        act_doc = menu.addAction("编辑文档")
        menu.addSeparator()
        # 缩略图相关一组：设置 / 截取 / 清除
        act_thumb = menu.addAction("设置缩略图")
        act_thumb_snip = menu.addAction("截取缩略图")
        act_thumb_clear = None
        if metadata.get_thumb(info.name):
            act_thumb_clear = menu.addAction("清除缩略图")
        menu.addSeparator()
        # 清除颜色不进菜单：颜色对话框里「恢复默认」+ 确认
        act_color = menu.addAction("自定义颜色")
        act_copy = menu.addAction("复制内部名")
        menu.addSeparator()
        act_del = None
        act_open_dir = None
        if getattr(info, "category", "") == "hda":
            # operator HDA：不提供删除（v1 边界，删除定义的事务化另议），
            # 代之以打开 .hda 所在文件夹（库文件管理入口）
            if info.library:
                act_open_dir = menu.addAction("打开库文件所在文件夹")
        elif not info.under_hfs:
            act_del = menu.addAction("删除 Recipe")
        # 同上：pos 是 viewport 坐标，经 viewport 转全局
        act = menu.exec_(self.list.viewport().mapToGlobal(pos))
        menu.deleteLater()   # exec_ 的模态菜单用完即释放，防积存
        if act is act_fav:
            self._set_favorite(info, not fav)
        elif act is act_rename:
            self._rename_selected()
        elif act is act_tags:
            self._edit_tags(info)
        elif act is act_doc:
            self._open_doc_for(info)
        elif act is act_thumb:
            self._set_thumb(info)
        elif act is act_thumb_snip:
            self._snip_thumb(info)
        elif act is not None and act is act_thumb_clear:
            self._clear_thumb(info, item)
        elif act is act_color:
            self._set_color(info)
        elif act is act_copy:
            QtWidgets.QApplication.clipboard().setText(info.name)
        elif act is not None and act is act_open_dir:
            self._open_library_folder(info)
        elif act is not None and act is act_del:
            self._delete_recipe(info)

    def _open_library_folder(self, info):
        """operator HDA 卡片：打开 .hda 所在文件夹并选中文件。"""
        lib = getattr(info, "library", "") or ""
        if not lib or not os.path.exists(lib):
            status("库文件不存在：{}".format(lib or info.name),
                   severity="warning")
            return
        try:
            reveal.reveal(lib)
        except Exception as exc:
            log.warning("reveal %s failed: %s", lib, exc)
            status("打开文件夹失败: {}".format(exc), severity="error")

    def _on_code_card_menu(self, pos, info, item=None):
        """代码块卡片右键：编辑代码/显示名/文档/缩略图三件套/颜色/删除
        （结构对照 recipe 卡片菜单，少了「删除 Recipe」的出厂保护——
        代码块永远可删）。item 为右键命中的卡片条目。"""
        fav = metadata.is_favorite(info.name)
        menu = QtWidgets.QMenu(self)
        act_fav = menu.addAction("取消收藏" if fav else "收藏")
        menu.addSeparator()
        # 恢复默认显示名不进菜单：自定义显示名留空确认即恢复
        act_edit = menu.addAction("编辑代码")
        act_rename = menu.addAction("自定义显示名")
        act_tags = menu.addAction("标签设置")
        act_doc = menu.addAction("编辑文档")
        menu.addSeparator()
        act_thumb = menu.addAction("设置缩略图")
        act_thumb_snip = menu.addAction("截取缩略图")
        act_thumb_clear = None
        if metadata.get_thumb(info.name):
            act_thumb_clear = menu.addAction("清除缩略图")
        menu.addSeparator()
        # 清除颜色不进菜单：颜色对话框里「恢复默认」+ 确认
        act_color = menu.addAction("自定义颜色")
        act_copy = menu.addAction("复制内部名")
        menu.addSeparator()
        act_del = menu.addAction("删除代码块")
        # 同上：pos 是 viewport 坐标，经 viewport 转全局
        act = menu.exec_(self.list.viewport().mapToGlobal(pos))
        menu.deleteLater()   # exec_ 的模态菜单用完即释放，防积存
        if act is act_fav:
            self._set_favorite(info, not fav)
        elif act is act_edit:
            self._edit_code(info)
        elif act is act_rename:
            self._rename_selected()
        elif act is act_tags:
            self._edit_tags(info)
        elif act is act_doc:
            self._open_doc_for(info)
        elif act is act_thumb:
            self._set_thumb(info)
        elif act is act_thumb_snip:
            self._snip_thumb(info)
        elif act is not None and act is act_thumb_clear:
            self._clear_thumb(info, item)
        elif act is act_color:
            self._set_color(info)
        elif act is act_copy:
            QtWidgets.QApplication.clipboard().setText(info.name)
        elif act is not None and act is act_del:
            self._delete_code_block(info)

    def _on_doc_context_menu(self, pos):
        """文档/备注渲染区右键：自建「编辑文档」菜单（替代 QTextBrowser
        自带英文标准菜单）。customContextMenuRequested 的 pos 在事件接收
        控件的坐标系里——QAbstractScrollArea 的右键事件投递给 viewport，
        QLabel 则是控件自身，按 sender 分流定位。"""
        info = self._preview_info
        if info is None:
            return
        w = self.sender() or self.preview_doc
        if isinstance(w, QtWidgets.QAbstractScrollArea):
            anchor = w.viewport().mapToGlobal(pos)
        else:
            anchor = w.mapToGlobal(pos)
        menu = QtWidgets.QMenu(w)
        # 文档区子树豁免工具字体（阅读字体），挂在其下的弹出菜单不会被
        # enforcer 刷——显式沿用工具窗口字体，与其他区域右键菜单一致
        menu.setFont(self.font())
        act_doc = menu.addAction("编辑文档")
        # 目录不存在（无文档）不显示打开入口，与卡片菜单「清除缩略图」
        # 仅在有缩略图时显示同款约定
        act_open_dir = None
        if os.path.isdir(metadata.doc_dir(info.name)):
            act_open_dir = menu.addAction("打开文档文件夹")
        act = menu.exec_(anchor)
        menu.deleteLater()   # exec_ 的模态菜单用完即释放，防积存
        if act is act_doc:
            self._open_doc_for(info)
        elif act is not None and act is act_open_dir:
            self._open_doc_dir(info)

    def _show_doc_info_popup(self, global_pos):
        """中键：在点击处弹文档详情浮层（无选中 recipe 不弹）。"""
        info = self._preview_info
        if info is None:
            return
        DocInfoPopup.open_at(self, info, global_pos)

    def _open_doc_dir(self, info):
        """资源管理器打开该配方的文档文件夹（doc.md + assets/）。
        失败只发 toast 不抛（文件夹可能被占用或已被外部删除）。"""
        path = metadata.doc_dir(info.name)
        try:
            os.startfile(path)
        except OSError as exc:
            log.warning("cannot open doc folder %s: %s", path, exc)
            status("无法打开文档文件夹: {}".format(exc), severity="error")

    def _on_thumb_context_menu(self, pos):
        """预览缩略图区右键：缩略图设置入口（与卡片右键同一套 handler）。
        无选中 recipe 时右键不弹。"""
        info = self._preview_info
        if info is None:
            return
        menu = QtWidgets.QMenu(self.preview_label)
        act_set = menu.addAction("设置缩略图")
        act_snip = menu.addAction("截取缩略图")
        act_clear = None
        if metadata.get_thumb(info.name):
            act_clear = menu.addAction("清除缩略图")
        act = menu.exec_(self.preview_label.mapToGlobal(pos))
        menu.deleteLater()   # exec_ 的模态菜单用完即释放，防积存
        if act is act_set:
            self._set_thumb(info)
        elif act is act_snip:
            self._snip_thumb(info)
        elif act is not None and act is act_clear:
            self._clear_thumb(info, self.list.currentItem())

    def _on_name_context_menu(self, pos):
        """预览名称右键：自定义显示名入口（与卡片右键同一 handler）。
        无预览 recipe 时不弹。QLabel 的 pos 在控件自身坐标系，
        mapToGlobal 不经 viewport（对照 _on_doc_context_menu 分流）。"""
        if self._preview_info is None:
            return
        menu = QtWidgets.QMenu(self.preview_name)
        act_rename = menu.addAction("自定义显示名")
        act = menu.exec_(self.preview_name.mapToGlobal(pos))
        menu.deleteLater()   # exec_ 的模态菜单用完即释放，防积存
        if act is act_rename:
            self._rename_selected()

    def _set_color(self, info):
        """卡片颜色框取色（_pick_color，颜色/恢复默认语义见其 docstring）。"""
        color, cleared = self._pick_color(
            "自定义颜色 - {}".format(self._display_label(info)),
            metadata.get_color(info.name) or _CardDelegate.DEFAULT_THEME,
            _CardDelegate.DEFAULT_THEME)
        if color is None:
            return
        if cleared:
            metadata.set_color(info.name, None)
            status("{}：颜色已恢复默认".format(
                self._display_label(info)), severity="success")
        else:
            metadata.set_color(info.name, color)
            status("{}：颜色已更新（{}）".format(
                self._display_label(info), color), severity="success")
        self._refresh_current_item()

    def _pick_color(self, title, current, default):
        """卡片颜色/标签颜色共用的非原生取色对话框（中文按钮）。

        「恢复默认」= 清除自定义色：点击后预览色切到默认色并置清除
        标志，用户点「确认」才生效；期间再选其他颜色自动撤销标志。
        清除靠标志而非色值判断——用户如果本来就设的是默认色，点恢复
        默认 + 确认也能清除。返回 (color|None, cleared)：取消 =
        (None, False)；确认 = (色值, cleared)。
        """
        dlg = QtWidgets.QColorDialog(QtGui.QColor(current), self)
        dlg.setWindowTitle(title)
        dlg.setOption(QtWidgets.QColorDialog.DontUseNativeDialog, True)
        localize_buttons(dlg)
        localize_color_dialog(dlg)   # Pick Screen Color 等内部英文 → 中文
        state = {"clear": False}
        hint = QtGui.QColor(default)

        def _on_changed(color):
            if state["clear"] and color.name().lower() != default.lower():
                state["clear"] = False   # 用户又选了其他颜色

        def _reset_default():
            state["clear"] = True
            dlg.setCurrentColor(hint)    # 视觉提示：默认色

        # QColorDialog 没有 QMessageBox 式 addButton：往内部按钮条插按钮
        bbox = dlg.findChild(QtWidgets.QDialogButtonBox)
        reset_btn = QtWidgets.QPushButton("恢复默认")
        if bbox is not None:
            bbox.addButton(reset_btn, QtWidgets.QDialogButtonBox.ActionRole)
            reset_btn.clicked.connect(_reset_default)
            dlg.currentColorChanged.connect(_on_changed)
        accepted = dlg.exec_() == QtWidgets.QDialog.Accepted
        dlg.deleteLater()   # exec_ 的模态框用完即释放，防积存
        if not accepted:
            return None, False
        return dlg.currentColor().name(), state["clear"]

    def _set_tag_color(self, tag):
        """标签颜色取色：侧栏标签行/卡片标签行/预览面板按此色显示
        （用户指定，同卡片主题色的交互模式）。"""
        color, cleared = self._pick_color(
            "自定义颜色 - #{}".format(tag),
            metadata.get_tag_color(tag) or _CardDelegate.DEFAULT_THEME,
            _CardDelegate.DEFAULT_THEME)
        if color is None:
            return
        if cleared:
            metadata.set_tag_color(tag, None)
            status("#{}：颜色已恢复默认".format(tag), severity="success")
        else:
            metadata.set_tag_color(tag, color)
            status("#{}：颜色已更新（{}）".format(tag, color),
                   severity="success")
        # 标签色影响侧栏行/卡片标签行/预览面板三处显示，整层重建
        self._rebuild_sidebar()
        self._apply_filter()
        if self._preview_info is not None:
            self._update_preview(self._preview_info)

    def _on_sidebar_context_menu(self, pos):
        """侧栏右键：目前仅标签行有菜单（自定义标签颜色）。pos 是
        viewport 坐标（QAbstractScrollArea 投递右键给 viewport）。"""
        item = self.sidebar.itemAt(pos)
        if item is None or item.data(0, SIDEBAR_HEADER_ROLE):
            return
        if item.data(0, SIDEBAR_ICON_ROLE) != "tag":
            return
        key = item.data(0, QtCore.Qt.UserRole)
        if not key or not key.startswith(TAG_PREFIX):
            return
        tag = key[len(TAG_PREFIX):]
        menu = QtWidgets.QMenu(self.sidebar)
        act_color = menu.addAction("自定义颜色")
        act = menu.exec_(self.sidebar.viewport().mapToGlobal(pos))
        menu.deleteLater()   # exec_ 的模态菜单用完即释放，防积存
        if act is act_color:
            self._set_tag_color(tag)

    def _refresh_current_item(self):
        """当前条目按最新元数据重刷（收藏星标/图标/提示）。"""
        current = self.list.currentItem()
        if current is None:
            return
        name = current.data(QtCore.Qt.UserRole)
        info = self._info_by_name.get(name)
        if info is not None:
            self._apply_filter()
            # 过滤视图下元数据变更可能把条目滤出网格：_apply_filter 已把
            # 预览清成空态，此时再刷预览会显示一张网格里不存在的卡
            current = self.list.currentItem()
            if current is not None \
                    and current.data(QtCore.Qt.UserRole) == name:
                self._update_preview(info)

    # ---------------- 元数据操作 ----------------

    def _rename_selected(self):
        """自定义显示名（支持中文）；清空输入即恢复默认显示链。"""
        info = self._selected_info() or self._preview_info
        if info is None:
            return
        current = self._display_label(info)
        dlg = _PromptDialog(self, "自定义显示名",
                            "显示名称（留空恢复默认，支持中文）：", current)
        accepted = dlg.exec_() == QtWidgets.QDialog.Accepted
        title = dlg.text_value() if accepted else ""
        dlg.deleteLater()   # exec_ 的模态框用完即释放，防积存（取值后再删）
        if not accepted:
            return
        metadata.set_display_name(info.name, title)
        self._rebuild_sidebar()
        self._apply_filter()
        if self._preview_info is not None:
            self._update_preview(self._preview_info)
        if (title or "").strip():
            status("「{}」显示名已设为「{}」".format(
                info.name, title.strip()), severity="success")
        else:
            status("「{}」已恢复默认显示名".format(info.name),
                   severity="success")

    def _set_favorite(self, info, fav):
        metadata.set_favorite(info.name, fav)
        self._rebuild_sidebar()
        self._apply_filter()
        # 过滤视图（收藏/标签）下取消收藏可能把卡片移出网格：_apply_filter
        # 末尾已按幸存条目对齐/清空预览，这里只在条目幸存时补刷，防"预览
        # 显示一张网格里不存在的卡"（预览右键全在操作隐形卡）
        current = self.list.currentItem()
        if current is not None \
                and current.data(QtCore.Qt.UserRole) == info.name:
            self._update_preview(info)
        status("{}：{}".format(
            self._display_label(info), "已收藏" if fav else "已取消收藏"),
            severity="success")

    def _show_tags(self, tags):
        """预览面板标签展示（# 前缀，与卡片标签行同款；只读不可编辑）。

        富文本逐标签着色：设了颜色的标签按其颜色显示（同卡片标签行），
        过暗的颜色经 readable_on_dark 提亮；标签名经 html.escape 防
        用户标签内容被当 HTML 解析。"""
        if not tags:
            self.tags_view.setText("（无标签）")
            return
        parts = []
        for t in tags:
            raw = metadata.get_tag_color(t)
            color = (readable_on_dark(raw).name() if raw
                     else theme.color("TEXT"))
            parts.append('<span style="color: {};">#{}</span>'.format(
                color, html.escape(t)))
        self.tags_view.setText(" ".join(parts))

    def _on_tags_context_menu(self, pos):
        """标签栏右键：「标签设置」（原右下角按钮迁入，2026-10 用户指定）。
        无选中 recipe 时右键不弹。"""
        if self._preview_info is None:
            return
        w = self.sender() or self.tags_panel
        menu = QtWidgets.QMenu(w)
        act_edit = menu.addAction("标签设置")
        act = menu.exec_(w.mapToGlobal(pos))
        menu.deleteLater()   # exec_ 的模态菜单用完即释放，防积存
        if act is act_edit:
            self._edit_tags()

    def _edit_tags(self, info=None):
        """「标签设置」弹窗：确认后才写入（展示区保持只读）。

        info 缺省取当前选中（标签栏右键入口）；卡片右键传命中卡片的
        info（双保险：网格右键的 Qt 原生行为是先改选中再弹菜单——用户
        期望保留，正常时两者一致，写入目标不依赖该时序）。"""
        if info is None:
            info = self._selected_info()
        if info is None:
            return
        dlg = _PromptDialog(
            self, "标签设置 - {}".format(self._display_label(info)),
            "标签（多个用逗号分隔，留空清除全部标签）：",
            ", ".join(metadata.get_tags(info.name)))
        accepted = dlg.exec_() == QtWidgets.QDialog.Accepted
        tags_text = dlg.text_value() if accepted else ""
        dlg.deleteLater()   # exec_ 的模态框用完即释放，防积存（取值后再删）
        if not accepted:
            return
        tags = [t.strip() for t in tags_text.split(",") if t.strip()]
        metadata.set_tags(info.name, tags)
        self._show_tags(tags)
        self._rebuild_sidebar()
        self._apply_filter()
        # 同 _set_favorite：标签过滤视图下删掉本配方正在用的标签会把卡片
        # 移出网格，仅条目幸存时才刷预览
        current = self.list.currentItem()
        if current is not None \
                and current.data(QtCore.Qt.UserRole) == info.name:
            self._update_preview(info)
        status("{}：标签已更新".format(self._display_label(info)),
               severity="success")

    def _set_thumb(self, info):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "设置缩略图 - {}".format(self._display_label(info)), "",
            metadata.MEDIA_FILTER)
        if not path:
            return
        try:
            if path.lower().endswith(".gif"):
                # GIF 动图：Qt 无 GIF 编码器，裁剪存不回动图——原样复制，
                # 卡片显示端按 cover 中心裁剪兜底。
                # 入口全帧预算（2026-12-02 审查修复）：metadata 无 Qt，
                # _gif_over_budget 只能在 Qt 侧调（browser 是唯一调用方）
                # ——超限 GIF 不进缩略图管线，否则预览/查看器全帧解码
                # 打爆整个 Houdini 会话（CacheAll 缓存随帧数无上限）
                if _gif_over_budget(path):
                    reader = QtGui.QImageReader(path)
                    size, count = reader.size(), reader.imageCount()
                    warn(self, "设置缩略图",
                         "GIF 全帧解码尺寸超预算（{}×{}，{} 帧，累计超 "
                         "{}MP）——播放需全帧缓存，已拒绝".format(
                             size.width(), size.height(), max(count, 0),
                             GIF_MOVIE_MAX_TOTAL_PIXELS // (1000 * 1000)))
                    return
                stored = metadata.set_thumb_from_file(info.name, path)
            else:
                dlg = ThumbCropDialog(self, path, self._display_label(info))
                accepted = dlg.exec_() == QtWidgets.QDialog.Accepted
                dlg.deleteLater()   # exec_ 的模态框用完即释放，防积存
                if not accepted:
                    return
                # 尊重源图格式：jpg 存 JPEG、png 存 PNG（其余回退 PNG）
                stored = metadata.set_thumb_from_pixmap(
                    info.name, dlg.result_pixmap(),
                    fmt=metadata.thumb_format_for_source(path))
        except (OSError, RuntimeError) as exc:
            warn(self, "设置缩略图", str(exc))
            return
        self._thumb_cache.pop(info.name, None)
        self._cover_cache.clear()
        self._apply_filter()
        self._update_preview(info)
        status("{}：缩略图已更新（{}）".format(
            self._display_label(info), os.path.basename(stored)),
            severity="success")

    def _clear_thumb(self, info, item):
        """清除缩略图，带确认防误触：只删工具内保存的缩略图副本，
        用户原图不受影响。item 是右键命中的卡片（右键不改选中，
        未必是 current）；预览缩略图区入口没有命中卡片，传 None。"""
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("清除缩略图")
        box.setText("确定清除「{}」的缩略图？\n"
                    "（只删工具内保存的缩略图副本，原图不受影响）".format(
                        self._display_label(info)))
        box.setStandardButtons(QtWidgets.QMessageBox.Yes
                               | QtWidgets.QMessageBox.No)
        localize_buttons(box)   # Yes → 确认、No → 取消
        choice = box.exec_()
        box.deleteLater()   # exec_ 的模态框用完即释放（保留实例+exec_ 形态，
                            # smoke test patch 了 QMessageBox.exec_）
        if choice != QtWidgets.QMessageBox.Yes:
            return
        metadata.clear_thumb(info.name)
        self._thumb_cache.pop(info.name, None)
        self._cover_cache.clear()
        if item is not None:
            try:
                item.setIcon(self._base_icon(info))
            except RuntimeError:
                # 菜单/确认弹窗 exec_ 的嵌套事件循环里，搜索防抖等异步
                # 重建可能已删掉旧 item 的 C++ 对象——随后的
                # _refresh_current_item 会整表重建刷新图标，这里不必硬刷
                log.debug("stale list item on clear thumb: %s", info.name)
        self._refresh_current_item()

    # ---------------- 截取缩略图（屏幕框选，capture.SnipOverlay） ----------------

    def _snip_thumb(self, info):
        """截屏设缩略图：隐藏面板 → 延时抓屏 → 比例锁定遮罩框选。

        隐藏面板避免把自己截进素材；hideEvent 会置 _need_reload，紧跟着
        压掉（本次隐藏由截图引发，恢复时不做全量 reload，同 _toggle_pin
        的豁免手法）。异步序列经 singleShot 续上，info 走闭包携带。
        """
        # 占位须在排 singleShot 前置位：_snip_overlay 要等 HIDE_DELAY_MS
        # 后 _snip_begin 才被赋值，只查它挡不住 200ms 窗口内的重入——
        # 连点两次会建两个 SnipOverlay，先建的失去唯一引用只能等 GC
        if self._snip_overlay is not None or self._snip_pending:
            return
        self._snip_pending = True
        self.hide()
        self._need_reload = False
        QtCore.QTimer.singleShot(HIDE_DELAY_MS,
                                 lambda: self._snip_begin_safe(info))

    def _snip_begin_safe(self, info):
        """singleShot 回调：等待期面板可能被 Reload 销毁。

        任何异常都必须收尾：不恢复面板不复位 _snip_pending，面板就永久
        停在隐藏态、之后每次点「截取缩略图」都在重入守卫处静默 return
        （功能终身失效，且从菜单重开走 show() 不经过 closeEvent，没有
        复位机会）。恢复动作自身兜 RuntimeError——面板真被销毁时属性
        访问即抛，无可恢复，Reload 重建后自愈。
        """
        try:
            self._snip_begin(info)
        except Exception as exc:
            log.warning("截取缩略图启动失败（%s: %s），恢复面板",
                        type(exc).__name__, exc)
            try:
                self._snip_restore_panel()
            except RuntimeError:
                log.warning("recipe 面板已销毁，跳过截取缩略图面板恢复")

    def _snip_begin(self, info):
        # 抓取全部屏幕：每屏一块遮罩，选框可在任意屏拖拽、允许跨屏；
        # 某屏抓取失败跳过该屏（选框边界不含它），全部失败才中止
        grabs = []
        for scr in QtGui.QGuiApplication.screens():
            pm = scr.grabWindow(0)
            if pm.isNull():
                log.warning("屏幕 %s 抓取失败，截取缩略图跳过该屏",
                            scr.name())
                continue
            grabs.append((scr, pm))
        if not grabs:
            self._snip_restore_panel()
            warn(self, "截取缩略图", "抓取屏幕失败，无法截取缩略图")
            return
        self._snip_overlay = SnipOverlay(grabs)
        self._snip_pending = False   # 已换真会话，占位退役
        self._snip_overlay.confirmed.connect(
            lambda pm: self._on_snip_confirmed(info, pm))
        self._snip_overlay.cancelled.connect(self._on_snip_cancelled)
        self._snip_overlay.begin()

    def _on_snip_confirmed(self, info, pixmap):
        # 先落库（纯磁盘/设置操作）再刷 UI——截图期间面板被 Reload 销毁的
        # 极端时序下，落库不能丢，UI 刷新失败仅记日志
        try:
            stored = metadata.set_thumb_from_pixmap(info.name, pixmap,
                                                    fmt="JPEG")
        except (OSError, RuntimeError) as exc:
            self._snip_restore_panel()
            warn(self, "截取缩略图", str(exc))
            return
        self._snip_restore_panel()
        try:
            self._thumb_cache.pop(info.name, None)
            self._cover_cache.clear()
            self._apply_filter()
            self._update_preview(info)
            status("{}：缩略图已更新（{}）".format(
                self._display_label(info), os.path.basename(stored)),
                severity="success")
        except RuntimeError:
            log.warning("recipe 面板已销毁，跳过截取缩略图收尾刷新")

    def _on_snip_cancelled(self):
        self._snip_restore_panel()

    def _snip_restore_panel(self):
        # 面板可能在截图会话期间被 Reload 经 window_manager.close_all 销毁
        # （pane 收不到 close，Python 包装还在）：show() 的 RuntimeError 只
        # 记日志——落库已在前一步完成，UI 收尾失败不回滚（thumb-snip 约定
        # "UI 收尾 RuntimeError 仅记日志"，守卫下沉到本函数供两条信号槽
        # 与确认异常分支共用）
        self._teardown_snip_overlay()
        self._need_reload = False   # 截图引发的隐藏/重显不触发 reload
        try:
            self.show()
        except RuntimeError:
            log.warning("recipe 面板已销毁，跳过截取缩略图面板恢复")

    def _teardown_snip_overlay(self):
        ov, self._snip_overlay = self._snip_overlay, None
        self._snip_pending = False
        if ov is not None:
            try:
                ov.close()   # 会话逐屏关闭；遮罩 WA_DeleteOnClose 自行释放
            except RuntimeError as exc:
                log.debug("close snip overlay failed: %s", exc)

    def _open_doc_for(self, info):
        if self._doc_dialog is not None:
            try:
                if not self._doc_dialog.close():
                    # closeEvent 在用户拒绝「放弃修改」时 ignore，close()
                    # 返回 False——此时无条件 deleteLater 会绕过确认把
                    # 未保存正文连窗销毁（确认框形同虚设）。中止本次打开。
                    status(
                        "上一个文档编辑器还有未保存修改，未打开新文档",
                        severity="warning")
                    return
                self._doc_dialog.deleteLater()
            except RuntimeError as exc:
                log.debug("close previous doc dialog failed: %s", exc)
            self._doc_dialog = None
        self._doc_dialog = DocEditorDialog(self, info,
                                           display_label=self._display_label(info))
        self._doc_dialog.docSaved.connect(self._on_doc_saved)
        self._doc_dialog.show()
        self._doc_dialog.raise_()

    def _on_doc_saved(self, name):
        """文档编辑器保存后，主面板若正显示同一配方则同步刷新文档预览。"""
        info = self._preview_info
        if info is not None and info.name == name \
                and metadata.doc_exists(name):
            self.preview_doc.set_doc_dir(metadata.doc_dir(name))
            self.preview_doc.set_markdown_with_media(
                metadata.read_doc(name))
            self.preview_doc.setVisible(True)
            self.preview_comment.setVisible(False)

    # ---------------- 删除 ----------------

    def _delete_recipe(self, info):
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("删除 Recipe")
        # 名称只显示一次（用户指定）：统一走显示链（自定义显示名 > 官方
        # label > 内部名末段），不重复展示内部全名
        box.setText("确定删除「{}」？\n（缩略图与文档也会一并清理）"
                    .format(self._display_label(info)))
        box.setStandardButtons(QtWidgets.QMessageBox.Yes
                               | QtWidgets.QMessageBox.No)
        localize_buttons(box)   # Yes → 确认、No → 取消
        choice = box.exec_()
        box.deleteLater()   # exec_ 的模态框用完即释放，防积存
        if choice != QtWidgets.QMessageBox.Yes:
            return
        try:
            store.delete_recipe(info.name)
        except Exception as exc:
            log.warning("delete recipe failed: %s", exc, exc_info=True)
            warn(self, "删除 Recipe", "删除失败: {}".format(exc))
            return
        metadata.clear_thumb(info.name)
        metadata.set_favorite(info.name, False)
        metadata.set_tags(info.name, [])
        metadata.set_display_name(info.name, None)
        metadata.set_color(info.name, None)
        metadata.delete_doc_dir(info.name)
        metadata.forget_stem(info.name)   # 登记表只留存活名册，防只增不减
        self._thumb_cache.pop(info.name, None)
        self._cover_cache.clear()
        self.reload()
        status("已删除 {}".format(info.display_label), severity="success")

    # ---------------- 窗口生命周期 ----------------

    def _toggle_pin(self, on):
        _UI_SETTINGS.set("pin_on_top", bool(on))
        self.setWindowFlag(QtCore.Qt.WindowStaysOnTopHint, on)
        self._need_reload = False   # 置顶切换引发的隐藏/重显不触发重载
        self.show()  # setWindowFlag 会使窗口隐藏，需要重新 show

    def showEvent(self, event):
        super().showEvent(event)
        # 每次从隐藏到显示都自动刷新（库文件可能已被外部增删；单例窗口
        # 关闭只是隐藏，重开面板时 showEvent 会再次触发）。hideEvent 置
        # 标志，避免最小化/置顶切换等多余刷新
        if self._need_reload:
            self._need_reload = False
            self.reload()

    def hideEvent(self, event):
        self._need_reload = True
        super().hideEvent(event)

    def closeEvent(self, event):
        _UI_SETTINGS.set("grid_size", int(self.size_slider.value()))
        if self._doc_dialog is not None:
            try:
                if not self._doc_dialog.close():
                    # 编辑器「放弃修改」被取消：连带取消主面板关闭，让
                    # 用户回去保存（此处 deleteLater 会静默丢稿）
                    event.ignore()
                    return
                self._doc_dialog.deleteLater()
            except RuntimeError as exc:
                log.debug("close doc dialog failed: %s", exc)
            self._doc_dialog = None
        media = MediaDialog._current()
        if media is not None:
            try:
                media.close()
                media.deleteLater()
            except RuntimeError as exc:
                log.debug("close media dialog failed: %s", exc)
        self._stop_preview_movie()
        if self._drag_state is not None:
            self._teardown_drag()
        self._teardown_snip_overlay()
        super().closeEvent(event)


# --------------------------------------------------------------------------
# 入口（tools.recipe_library.run 调用）
# --------------------------------------------------------------------------

def create_page_widget(parent=None):
    """创建嵌入形态页面（HouTools Home 控制台路由入口）。

    与独立窗口共用同一个类：embedded=True 剥离窗口壳（无窗口标志/
    任务栏/置顶 pin），生命周期兜底走 destroyed 信号。页面实例与
    窗口实例互不登记、状态不互通（双入口并存，2026-11 用户拍板）。
    """
    return _RecipeLibraryWindow(parent, embedded=True)


def show_recipe_library():
    """打开（或置前）Recipe Library 窗口（window_manager 单例登记）。"""
    from houtools.ui import window_manager

    parent = None
    try:
        import hou
        parent = hou.qt.mainWindow()
    except (ImportError, AttributeError) as exc:
        log.debug("hou parent unavailable (headless): %s", exc)

    pin = bool(_UI_SETTINGS.get("pin_on_top"))

    def factory():
        flags = QtCore.Qt.Window
        if pin:
            flags |= QtCore.Qt.WindowStaysOnTopHint
        return _RecipeLibraryWindow(parent, flags)

    return window_manager.open_window(TOOL_ID, factory)
