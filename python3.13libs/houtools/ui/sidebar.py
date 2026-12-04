"""侧栏行绘制共享组件（Recipe Library / HDR Library 分类板块同款）。

行结构：行首图标 + 名称 + 右对齐计数；选中行品牌橙淡底 + 橙描边；树形视图的
段头行带折叠箭头（收拢态整行调暗）。图标默认中性色 QPainter 手绘扁平线稿
（grid/star/folder/tag/level/sliders/code），toolbox/tag 为矢量文件
渲染（icons/*.svg，QSvgRenderer，同 favorite_badge 先例），按
(种类, 尺寸, DPR, tint) 缓存。

数据协议（条目经 ItemRole 携带，QListWidget / QTreeWidget 通用）：
- SIDEBAR_HEADER_ROLE（bool）：段头行（画折叠箭头；不可选中由条目 flags 保证）
- SIDEBAR_COUNT_ROLE（int）：行尾计数
- SIDEBAR_ICON_ROLE（str）：行首图标种类
- SIDEBAR_COLOR_ROLE（str）：行着色 "#rrggbb"（可选，标签颜色等场景；
  行文字用可读化后的该色，图标线稿整体着色）
"""

import math
import re
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from houtools.core.log import get_logger
from houtools.ui import theme

log = get_logger("ui.sidebar")

# ItemRole 协议（Qt.UserRole 之上，QListWidget / QTreeWidget 通用）
SIDEBAR_HEADER_ROLE = QtCore.Qt.UserRole + 1   # True=段头行
SIDEBAR_COUNT_ROLE = QtCore.Qt.UserRole + 2    # 行尾计数
SIDEBAR_ICON_ROLE = QtCore.Qt.UserRole + 3     # 行首图标种类
SIDEBAR_COLOR_ROLE = QtCore.Qt.UserRole + 4    # 行着色 "#rrggbb"（可选）

_FAV_SVG_PATH = (Path(__file__).resolve().parent.parent / "icons"
                 / "favorite_badge.svg")
_FAV_SVG_RENDERER = False   # False=未初始化；None=不可用
_SIDEBAR_ICON_CACHE = {}    # (kind, size, dpr, tint) -> QPixmap

# 矢量图标注册表：kind -> (文件, 内容 viewBox 或 None=整画布)。
# - toolbox：用户矢量图定稿 D1 配色（去 iconfont 装饰圆），tint=None 时
#   用文件原配色（白箱体+品牌橙），tint 时全部 fill 替换（开关关闭态）
# - tag：用户矢量图，**填充永远整体替换**——标签可自定义颜色（用户指定），
#   tint=标签色（delegate 已做 readable_on_dark 提亮），无色用默认蓝；
#   文件原配色不参与显示
# 内容均未铺满 1024 画布（~83%），viewBox 裁到内容外扩 6 单位再渲染
_TOOLBOX_SVG_PATH = (Path(__file__).resolve().parent.parent / "icons"
                     / "toolbox.svg")
_TAG_SVG_PATH = (Path(__file__).resolve().parent.parent / "icons" / "tag.svg")
_TOOLBOX_VIEWBOX = QtCore.QRectF(72.0, 120.0, 861.0, 772.0)   # x 78.9..926.3 / y 126.2..886.2
_TAG_VIEWBOX = QtCore.QRectF(79.0, 78.0, 865.0, 866.0)        # x 85..937 / y 84..937
_SVG_ICONS = {
    "toolbox": (_TOOLBOX_SVG_PATH, _TOOLBOX_VIEWBOX),
    "tag": (_TAG_SVG_PATH, _TAG_VIEWBOX),
}
SVG_ICON_KINDS = frozenset(_SVG_ICONS)
# 实心填充图形同 px 下比线稿显小（2026-10 用户反馈"图标小了看不清"）：
# 行/开关渲染放大 2px，delegate 的占位/推进量同步用实际尺寸
SVG_ICON_BOOST = 2
_SVG_TEXTS = {}        # kind -> str（False=不可用）
_SVG_RENDERERS = {}    # (kind, replace_color) -> QSvgRenderer


def _svg_icon_text(kind):
    """矢量图文件文本；缺失/读失败返回 False（降级线稿）。"""
    text = _SVG_TEXTS.get(kind)
    if text is None:
        path = _SVG_ICONS[kind][0]
        try:
            loaded = path.read_text(encoding="utf-8")
            _SVG_TEXTS[kind] = loaded if loaded.strip() else False
        except OSError as exc:
            log.warning("%s svg unreadable: %s", path.name, exc)
            _SVG_TEXTS[kind] = False
    return _SVG_TEXTS[kind]


def _svg_renderer(kind, replace_color):
    """(kind, 替换色) 键控的 QSvgRenderer。

    replace_color=None 用文件原配色；非空把全部 fill 替换成该色
    （QSvgRenderer 无逐元素换色 API，直接改 SVG 文本，渲染器按色缓存）。
    QtSvg/文件不可用返回 None（调用方降级线稿）。"""
    try:
        from PySide6 import QtSvg
    except ImportError:
        log.warning("QtSvg unavailable, %s icon falls back to line art",
                    kind)
        return None
    key = (kind, replace_color or "")
    renderer = _SVG_RENDERERS.get(key)
    if renderer is None:
        text = _svg_icon_text(kind)
        if not text:
            return None
        if replace_color:
            text = re.sub(r'fill="#[0-9A-Fa-f]{6}"',
                          'fill="%s"' % replace_color, text)
        candidate = QtSvg.QSvgRenderer(
            QtCore.QByteArray(text.encode("utf-8")))
        if not candidate.isValid():
            log.warning("%s svg invalid", _SVG_ICONS[kind][0])
            return None
        viewbox = _SVG_ICONS[kind][1]
        if viewbox is not None:
            candidate.setViewBox(viewbox)   # 裁掉画布留白
        _SVG_RENDERERS[key] = renderer = candidate
    return renderer


def _draw_folder_icon(p, color):
    """folder 线稿（子菜单分类行；toolbox 的降级 fallback 同用）。"""
    path = QtGui.QPainterPath()
    path.moveTo(1.5, 11.0)
    path.lineTo(1.5, 4.2)
    path.quadTo(1.5, 3.2, 2.5, 3.2)
    path.lineTo(4.8, 3.2)
    path.quadTo(5.7, 3.2, 6.2, 3.9)
    path.lineTo(7.1, 5.0)
    path.lineTo(11.5, 5.0)
    path.quadTo(12.5, 5.0, 12.5, 6.0)
    path.lineTo(12.5, 11.0)
    path.quadTo(12.5, 12.0, 11.5, 12.0)
    path.lineTo(2.5, 12.0)
    path.quadTo(1.5, 12.0, 1.5, 11.0)
    pen = QtGui.QPen(QtGui.QColor(color), 1.5)
    pen.setJoinStyle(QtCore.Qt.RoundJoin)
    p.strokePath(path, pen)


def readable_on_dark(color):
    """深色底上的可读色：颜色过暗时提亮（侧栏标签行/卡片标签行共用）。"""
    c = QtGui.QColor(color)
    if c.lightness() < 90:
        c = c.lighter(180)
    return c


def _favorite_svg_renderer():
    """收藏星图标 SVG 渲染器（QtSvg 缺失或文件损坏时返回 None）。"""
    global _FAV_SVG_RENDERER
    if _FAV_SVG_RENDERER is False:
        renderer = None
        try:
            from PySide6 import QtSvg
            if _FAV_SVG_PATH.is_file():
                candidate = QtSvg.QSvgRenderer(str(_FAV_SVG_PATH))
                if candidate.isValid():
                    renderer = candidate
                else:
                    log.warning("favorite badge svg invalid: %s",
                                _FAV_SVG_PATH)
            else:
                log.warning("favorite badge svg missing: %s", _FAV_SVG_PATH)
        except ImportError:
            log.warning("QtSvg unavailable, sidebar star falls back to draw")
        _FAV_SVG_RENDERER = renderer
    return _FAV_SVG_RENDERER


def _draw_tag_icon(p, color):
    """tag 线稿（矢量 tag 的降级 fallback 同用）。"""
    path = QtGui.QPainterPath()
    path.moveTo(3.0, 2.5)
    path.lineTo(7.0, 2.5)
    path.quadTo(7.6, 2.5, 8.0, 2.9)
    path.lineTo(12.1, 6.3)
    path.quadTo(12.5, 7.0, 12.1, 7.7)
    path.lineTo(8.0, 11.1)
    path.quadTo(7.6, 11.5, 7.0, 11.5)
    path.lineTo(3.0, 11.5)
    path.quadTo(2.0, 11.5, 2.0, 10.5)
    path.lineTo(2.0, 3.5)
    path.quadTo(2.0, 2.5, 3.0, 2.5)
    pen = QtGui.QPen(QtGui.QColor(color), 1.5)
    pen.setJoinStyle(QtCore.Qt.RoundJoin)
    p.strokePath(path, pen)
    p.drawEllipse(QtCore.QRectF(4.0, 5.9, 2.2, 2.2))


def sidebar_icon_pixmap(kind, size, dpr, tint=None):
    """侧栏行首图标：grid/star/folder/tag/level/sliders/code/hda 扁平
    线稿，toolbox/tag 为矢量文件渲染（icons/*.svg，见 _SVG_ICONS 注册表）。

    线稿 QPainter 手绘（颜色随主题实时取、不新增资源文件）；矢量
    图 QSvgRenderer 直渲染，fill 整体替换实现着色。统一在 14×14 逻辑
    坐标绘制后缩放，按 (种类, 尺寸, DPR, 颜色) 缓存保证高分屏不糊。
    tint 非空时线稿整体改用该色（标签色等场景），None 用各 kind 的默认色。

    缓存键含**最终颜色**（2026-12-02 审查修复 U-2）：默认色随主题实时取
    （TEXT_2/ACCENT），键里没有色值的话主题切换后会拿到旧色位图。
    """
    color = {"grid": theme.color("TEXT_2"), "star": theme.color("ACCENT"),
             "folder": theme.color("TEXT_2"), "tag": theme.RECIPE_PALETTE[5],
             "level": theme.color("TEXT_2"),
             "code": theme.color("TEXT_2")}.get(kind, theme.color("TEXT_2"))
    if tint:
        color = tint
    key = (kind, size, round(dpr, 2), color)
    pm = _SIDEBAR_ICON_CACHE.get(key)
    if pm is not None:
        return pm
    pm = QtGui.QPixmap(max(1, int(size * dpr)), max(1, int(size * dpr)))
    pm.setDevicePixelRatio(dpr)
    pm.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.scale(size / 14.0, size / 14.0)
    if kind == "grid":
        pen = QtGui.QPen(QtGui.QColor(color), 1.5)
        pen.setJoinStyle(QtCore.Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(QtCore.Qt.NoBrush)
        for gx in (1.0, 8.0):
            for gy in (1.0, 8.0):
                p.drawRoundedRect(QtCore.QRectF(gx, gy, 5.0, 5.0), 1.2, 1.2)
    elif kind == "folder":
        _draw_folder_icon(p, color)
    elif kind in _SVG_ICONS:
        # 矢量图（QSvgRenderer 直渲染，随 viewBox 缩放无损）：toolbox
        # tint=None 用文件原配色、tint 时全部替换（开关关闭态）；tag
        # **永远整体替换**成标签色（color 已含"tint 或默认蓝"语义）。
        # QtSvg/文件缺失降级手绘线稿，不空手
        replace_color = color if kind == "tag" else tint
        renderer = _svg_renderer(kind, replace_color)
        if renderer is not None:
            renderer.render(p, QtCore.QRectF(0, 0, 14, 14))
        elif kind == "tag":
            _draw_tag_icon(p, color)
        else:
            _draw_folder_icon(p, color)
    elif kind == "sliders":
        # 参数滑块：两行滑轨，左端实心方点 + 滑轨 + 错位的空心方滑块
        # （节点参数语义，参考用户提供的参考图）
        pen = QtGui.QPen(QtGui.QColor(color), 1.5)
        pen.setCapStyle(QtCore.Qt.RoundCap)
        pen.setJoinStyle(QtCore.Qt.RoundJoin)
        for yy, knob_x in ((4.5, 8.0), (10.0, 5.0)):
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor(color))
            p.drawRect(QtCore.QRectF(1.5, yy - 1.25, 2.5, 2.5))   # 左端实心点
            p.setPen(pen)
            p.setBrush(QtCore.Qt.NoBrush)
            p.drawLine(QtCore.QPointF(4.5, yy), QtCore.QPointF(12.0, yy))
            p.drawRect(QtCore.QRectF(knob_x, yy - 1.75, 3.5, 3.5))  # 空心滑块
    elif kind == "level":
        # 迷你节点图：两个圆角方节点 + 折线连线（网络层级语义）
        pen = QtGui.QPen(QtGui.QColor(color), 1.5)
        pen.setJoinStyle(QtCore.Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(QtCore.Qt.NoBrush)
        p.drawRoundedRect(QtCore.QRectF(1.0, 8.0, 5.0, 5.0), 1.2, 1.2)
        p.drawRoundedRect(QtCore.QRectF(8.0, 1.0, 5.0, 5.0), 1.2, 1.2)
        path = QtGui.QPainterPath()
        path.moveTo(6.0, 10.5)
        path.lineTo(10.5, 10.5)
        path.lineTo(10.5, 6.0)
        p.strokePath(path, pen)
    elif kind == "code":
        # 尖括号斜杠 </>（代码语义）
        pen = QtGui.QPen(QtGui.QColor(color), 1.5)
        pen.setCapStyle(QtCore.Qt.RoundCap)
        pen.setJoinStyle(QtCore.Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(QtCore.Qt.NoBrush)
        p.drawLine(QtCore.QPointF(4.8, 3.6), QtCore.QPointF(1.8, 7.0))
        p.drawLine(QtCore.QPointF(1.8, 7.0), QtCore.QPointF(4.8, 10.4))
        p.drawLine(QtCore.QPointF(9.2, 3.6), QtCore.QPointF(12.2, 7.0))
        p.drawLine(QtCore.QPointF(12.2, 7.0), QtCore.QPointF(9.2, 10.4))
        p.drawLine(QtCore.QPointF(8.0, 2.8), QtCore.QPointF(6.0, 11.2))
    elif kind == "hda":
        # 立方体线框（数字资产语义：单文件打包的节点箱体，2026-12 随
        # operator HDA 卡片加入；侧栏行/显示开关同用）
        pen = QtGui.QPen(QtGui.QColor(color), 1.5)
        pen.setJoinStyle(QtCore.Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(QtCore.Qt.NoBrush)
        p.drawRoundedRect(QtCore.QRectF(2.0, 5.0, 7.5, 7.5), 1.2, 1.2)
        path = QtGui.QPainterPath()
        path.moveTo(2.0, 5.0)      # 前面左上 → 顶面展开
        path.lineTo(4.5, 2.5)
        path.lineTo(12.0, 2.5)
        path.lineTo(12.0, 10.0)    # 右侧面右缘
        path.lineTo(9.5, 12.5)     # 收回前面右下角
        path.moveTo(9.5, 5.0)      # 前面右上 → 顶面右前
        path.lineTo(12.0, 2.5)
        path.moveTo(4.5, 2.5)      # 顶面左缘垂线
        path.lineTo(4.5, 5.0)
        p.strokePath(path, pen)
    elif kind == "star":
        # 与卡片收藏角标同一素材（favorite_badge.svg）；QtSvg 缺失或
        # 文件损坏时回退 QPainter 手绘星
        renderer = _favorite_svg_renderer()
        if renderer is not None:
            renderer.render(p, QtCore.QRectF(0, 0, 14, 14))
        else:
            poly = QtGui.QPolygonF()
            for i in range(10):
                ang = -math.pi / 2 + i * math.pi / 5
                rad = 5.6 if i % 2 == 0 else 2.3
                poly.append(QtCore.QPointF(7.0 + rad * math.cos(ang),
                                           7.0 + rad * math.sin(ang)))
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor(color))
            p.drawPolygon(poly)
    p.end()
    _SIDEBAR_ICON_CACHE[key] = pm
    return pm


def draw_chevron(painter, cx, cy, expanded, color):
    """段头折叠箭头（展开▼ / 折叠▶），圆帽细线。"""
    pen = QtGui.QPen(QtGui.QColor(color), 1.4)
    pen.setCapStyle(QtCore.Qt.RoundCap)
    pen.setJoinStyle(QtCore.Qt.RoundJoin)
    path = QtGui.QPainterPath()
    if expanded:
        path.moveTo(cx - 2.7, cy - 1.7)
        path.lineTo(cx, cy + 1.7)
        path.lineTo(cx + 2.7, cy - 1.7)
    else:
        path.moveTo(cx - 1.7, cy - 2.7)
        path.lineTo(cx + 1.7, cy)
        path.lineTo(cx - 1.7, cy + 2.7)
    painter.strokePath(path, pen)


class SidebarDelegate(QtWidgets.QStyledItemDelegate):
    """侧栏行全自绘（不调父类 paint）：普通行画种类图标 + 名称 + 右对齐
    计数；树形视图的段头行画折叠箭头（收拢态整行调暗）；选中行画蓝底
    圆角高亮。行高统一 ROW_H；行底色实时取 FIELD token（与所属面板
    侧栏底色一致）。数据经 ItemRole 携带（见模块 docstring），列表/树通用。"""

    ROW_H = 26
    ICON_PX = 14
    INDENT = 14      # 树形子项视觉缩进（按层级深度，扁平列表为 0）
    PAD_L = 8        # 行左内边距
    PAD_R = 10       # 计数距右缘
    GAP_ICON = 6     # 图标与文字间距

    def sizeHint(self, option, index):
        return QtCore.QSize(60, self.ROW_H)

    @staticmethod
    def _depth(index):
        """条目在树中的层级深度（扁平列表 = 0）。"""
        depth = 0
        parent = index.parent()
        while parent.isValid():
            depth += 1
            parent = parent.parent()
        return depth

    @staticmethod
    def _is_expanded(option, index):
        """段头展开态（树形视图专用；扁平视图无段头，不会走到这里）。"""
        view = option.widget
        is_expanded = getattr(view, "isExpanded", None)
        if is_expanded is None:
            return True
        try:
            return is_expanded(index)
        except RuntimeError:
            return True

    def paint(self, painter, option, index):
        is_header = bool(index.data(SIDEBAR_HEADER_ROLE))
        count = index.data(SIDEBAR_COUNT_ROLE)
        kind = index.data(SIDEBAR_ICON_ROLE)
        color_hint = index.data(SIDEBAR_COLOR_ROLE) or None
        selected = bool(option.state & QtWidgets.QStyle.State_Selected)
        rect = QtCore.QRectF(option.rect)

        painter.save()
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)

        # 整行铺侧栏底色：行区由 Qt 用 palette base 填充、色值可能与
        # viewport 不一致（亮暗分界），delegate 亲自铺底保证全栏同色。
        # 底色实时取 token（2026-12-02 审查修复 U-2）：此前 PANEL_BG 是
        # import 期固化类属性、不在主题重绑清单——切主题后行底色不跟随
        # 且 Reload 前不自愈
        painter.fillRect(rect, QtGui.QColor(theme.color("FIELD")))

        # 选中态：品牌橙淡底 + 1px 橙描边（选中底色只做弱强调）。
        # 淡底 12% ACCENT 与 QSS 的 ACCENT_SOFT 同源（0.12×255≈31；
        # ACCENT_SOFT token 是 rgba 字符串供 QSS 用，QPainter 侧从
        # ACCENT 重算透明度）。淡底与描边同取实时 ACCENT，改色不脱节
        if selected:
            path = QtGui.QPainterPath()
            path.addRoundedRect(rect.adjusted(2.0, 1.5, -2.0, -1.5), 4, 4)
            soft = QtGui.QColor(theme.color("ACCENT"))
            soft.setAlpha(31)
            painter.fillPath(path, soft)
            painter.setPen(QtGui.QPen(QtGui.QColor(theme.color("ACCENT")), 1))
            painter.drawPath(path)

        # 文字层级：正文 400，段头 600（不再全 Bold）
        font = QtGui.QFont(option.font)
        if is_header:
            font.setWeight(QtGui.QFont.Weight.DemiBold)
        else:
            font.setWeight(QtGui.QFont.Weight.Normal)
        painter.setFont(font)
        fm = QtGui.QFontMetrics(font)

        x = rect.left() + self.PAD_L + self.INDENT * self._depth(index)
        # 段头收拢态整行调暗（"已折叠"的视觉反馈；背景不动作保持全栏统一）
        collapsed = is_header and not self._is_expanded(option, index)
        if is_header:
            draw_chevron(painter, x + 4, rect.center().y(),
                         not collapsed,
                         theme.color("TEXT_4") if collapsed
                         else theme.color("TEXT_3"))
            x += 14
        if kind:
            widget = option.widget
            dpr = widget.devicePixelRatioF() if widget is not None else 1.0
            # 矢量实心图形显小，渲染放大 2px（SVG_ICON_BOOST），占位与
            # 推进量同步用实际尺寸，防 16px 图标压住文字
            icon_px = self.ICON_PX + (SVG_ICON_BOOST
                                      if kind in SVG_ICON_KINDS else 0)
            # 带色行（标签）：图标与文字同用 readable_on_dark 提亮色——
            # 过暗的自定义色当线稿时勉强可见，填充大面积后必须提亮
            tint = readable_on_dark(color_hint).name() if color_hint \
                else None
            # 选中行的线稿图标走品牌橙（收藏星/矢量图保留自身语义色）
            if selected and kind not in _SVG_ICONS and kind != "star":
                tint = theme.color("ACCENT")
            pm = sidebar_icon_pixmap(kind, icon_px, dpr, tint=tint)
            painter.drawPixmap(
                int(round(x)),
                int(round(rect.center().y() - icon_px / 2)), pm)
            x += icon_px + self.GAP_ICON

        count_text = "" if count is None else str(count)
        count_w = fm.horizontalAdvance(count_text)
        text_w = rect.right() - self.PAD_R - count_w - 8 - x
        text = fm.elidedText(index.data(QtCore.Qt.DisplayRole) or "",
                             QtCore.Qt.ElideRight,
                             max(0, int(text_w)))
        if is_header:
            if collapsed:
                text_color, count_color = theme.color("TEXT_4"), \
                    theme.color("TEXT_4")
            else:
                text_color, count_color = theme.color("TEXT_2"), \
                    theme.color("TEXT_3")
        else:
            text_color, count_color = theme.color("TEXT_2"), \
                theme.color("TEXT_3")
        if color_hint and not is_header:
            # 带色的行（标签颜色）：文字用可读化后的标签色（用户内容色）
            text_color = readable_on_dark(color_hint).name()
        if selected:
            text_color = theme.color("TEXT")
            count_color = theme.color("TEXT_2")
        painter.setPen(QtGui.QColor(text_color))
        painter.drawText(
            QtCore.QRectF(x, rect.top(),
                          rect.right() - self.PAD_R - count_w - 8 - x,
                          rect.height()),
            QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, text)
        if count_text:
            painter.setPen(QtGui.QColor(count_color))
            painter.drawText(
                QtCore.QRectF(rect.right() - self.PAD_R - count_w,
                              rect.top(), count_w, rect.height()),
                QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter, count_text)
        painter.restore()
