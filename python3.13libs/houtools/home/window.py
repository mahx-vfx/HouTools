"""Home 主页（Python Panel 界面）：工具图谱、搜索过滤、节点快捷提示。

入口 = Houdini 面板栏的 ``+`` → Python Panel 列表里的 ``HouTools Home``
——点它就在当前面板里嵌一个主页标签页（可停靠、可拖拽、随布局保存），
**不是**菜单弹出的浮动窗口（2026-11 用户明确指定）。

``python_panels/Home.pypanel`` 的 ``onCreateInterface`` 调本模块
``create_panel_widget()``；接口由 ``uiready`` 在会话启动时调
``ensure_installed()`` 注册，保证 ``+`` 列表里直接能看到。
面板是 Houdini 托管的 Python Panel 部件，因此按用户拍板允许带品牌
顶栏（独立弹窗工具不带）。
"""

from __future__ import annotations

import platform

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from houtools import __version__
from houtools.core.constants import PROJECT_ROOT
from houtools.core.log import get_logger
from houtools.ui import components, fonts, notify, qss

logger = get_logger("home.window")

INTERFACE_NAME = "HouToolsHome"


# ---------------------------------------------------------------------------
# 工具数据（纯展示 + 启动入口；新工具在此登记）
# ---------------------------------------------------------------------------
TOOLS = (
    # key, 名称, 副标题, 标签, 分类, 图标
    ("automation", "Automation", "自动化任务队列", "AUTOMATION", "自动化",
     "home_automation.svg"),
    ("hdr_library", "HDR Library", "HDR 环境贴图库", "ASSET LIBRARY", "资源库",
     "home_hdr.svg"),
    ("recipe_library", "Recipe Library", "节点配方与代码资产", "RECIPES", "资源库",
     "home_recipe.svg"),
    ("package_project", "Package Project", "工程打包与依赖收集", "PROJECT", "工程",
     "home_package.svg"),
    ("video_to_sequence", "Video to Sequence", "视频转序列图", "MEDIA", "媒体",
     "home_media.svg"),
    ("houtools_settings", "HouTools Settings", "快捷键与应用级配置", "SETTINGS",
     "系统", "home_settings.svg"),
    ("about_houtools", "使用手册", "离线 About 页面与工具说明", "DOCS", "系统",
     "home_manual.svg"),
)

CATEGORIES = ("全部", "自动化", "资源库", "工程", "媒体", "系统")

# 节点/网络菜单里的操作：主页只做提示，不伪造可执行入口
SHORTCUTS = (
    ("Paste as Object Merge", "Ctrl+Shift+V", "网络编辑器 · 粘贴为引用节点"),
    ("Copy Output Path", "Ctrl+Shift+C", "网络编辑器 · 复制输出目录"),
    ("Capture Viewport", "节点右键", "把视窗截图钉在节点旁"),
    ("File Cache 转绝对", "网络编辑器菜单", "三路径参数冻结为绝对路径"),
    ("Paste Bounding Box", "节点右键", "粘贴包围盒 size / t"),
    ("Paste Center", "节点右键", "目标内容平移到源中心"),
)

CARD_W, CARD_H = 264, 108
GRID_GAP = 12


def _pixmap(name, size):
    from houtools.ui.icons import svg_icon
    icon = svg_icon(name, sizes=(size * 2,))
    if icon is None:
        return None
    pm = icon.pixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2.0)
    return pm


# ---------------------------------------------------------------------------
# QSS
# ---------------------------------------------------------------------------
_EXTRA_QSS = """
QLabel#htHomeKicker { color: {ACCENT}; font-size: 10px; }
QLabel#htHomeTitle  { color: {TEXT}; font-size: 20px; }
QLabel#htHomeSub    { color: {TEXT_3}; font-size: 11px; }
QLabel#htHomeSection { color: {TEXT}; font-size: 12.5px; }
QLabel#htHomeMeta   { color: {TEXT_4}; font-size: 10px; }

QFrame#htHomeCard {
    background-color: {INK_900};
    border: 1px solid {LINE};
    border-radius: 8px;
}
QFrame#htHomeCard[hover="true"] {
    background-color: {INK_850};
    border-color: {LINE_STRONG};
}
QFrame#htHomeCard:focus {
    border: 2px solid {FOCUS_RING};
}
QLabel#htHomeCardName { color: {TEXT}; font-size: 12.5px; }
QLabel#htHomeCardSub  { color: {TEXT_3}; font-size: 10px; }
QLabel#htHomeCardTag  { color: {TEXT_4}; font-size: 8px; }
QLabel#htHomeCardOpen { color: {INFO}; font-size: 9.5px; }
QFrame#htHomeIconTile {
    background-color: {INK_850};
    border: 1px solid {LINE};
    border-radius: 8px;
}

QPushButton#htHomeChip {
    background-color: {INK_900};
    color: {TEXT_3};
    border: 1px solid {LINE};
    border-radius: 12px;
    padding: 0 14px;
    min-height: 24px;
    font-size: 11px;
}
QPushButton#htHomeChip:hover { color: {TEXT}; border-color: {LINE_STRONG}; }
QPushButton#htHomeChip:checked {
    background-color: {ACCENT_SOFT};
    border-color: {ACCENT_LINE};
    color: {ACCENT};
}

QLineEdit#htHomeSearch {
    background-color: {FIELD};
    border: 1px solid {LINE};
    border-radius: 6px;
    padding: 4px 10px;
    min-height: 26px;
    font-size: 11px;
}
QLineEdit#htHomeSearch:focus { border: 2px solid {INFO}; padding: 3px 9px; }

QFrame#htHomeShortcut {
    background-color: {INK_950};
    border: 1px solid {LINE_SOFT};
    border-radius: 8px;
}
QLabel#htHomeShortcutName { color: {TEXT_2}; font-size: 10px; }
QLabel#htHomeShortcutNote { color: {TEXT_4}; font-size: 9px; }
QLabel#htHomeKey {
    color: {TEXT_3};
    background: {INK_850};
    border: 1px solid {LINE};
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 9px;
}
QFrame#htHomeDivider { background: {LINE}; border: none; }
"""

STYLE_SHEET = qss.window_qss(qss.render(_EXTRA_QSS))


def _repolish(widget):
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


# ---------------------------------------------------------------------------
# 卡片
# ---------------------------------------------------------------------------
class _ToolCard(QFrame):
    """一张工具卡：图标 + 名称/副标题 + 标签 + 打开提示；整卡可点。"""

    activated = Signal(str)

    def __init__(self, key, name, subtitle, tag, icon, parent=None):
        super().__init__(parent)
        self.key = key
        self.setObjectName("htHomeCard")
        self.setProperty("hover", False)
        self.setFixedSize(CARD_W, CARD_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(12)
        tile = QFrame()
        tile.setObjectName("htHomeIconTile")
        tile.setFixedSize(36, 36)
        tile_lay = QVBoxLayout(tile)
        tile_lay.setContentsMargins(0, 0, 0, 0)
        icon_lbl = QLabel()
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pm = _pixmap(icon, 20)
        if pm is not None:
            icon_lbl.setPixmap(pm)
        tile_lay.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignCenter)
        head.addWidget(tile, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        name_lbl = QLabel(name)
        name_lbl.setObjectName("htHomeCardName")
        sub_lbl = QLabel(subtitle)
        sub_lbl.setObjectName("htHomeCardSub")
        text_col.addWidget(name_lbl)
        text_col.addWidget(sub_lbl)
        head.addLayout(text_col, 1)
        lay.addLayout(head)

        lay.addStretch(1)

        foot = QHBoxLayout()
        foot.setSpacing(6)
        tag_lbl = QLabel(tag)
        tag_lbl.setObjectName("htHomeCardTag")
        foot.addWidget(tag_lbl)
        foot.addStretch(1)
        open_lbl = QLabel("打开 →")
        open_lbl.setObjectName("htHomeCardOpen")
        foot.addWidget(open_lbl)
        lay.addLayout(foot)

    # 悬停高亮走动态属性 + repolish（QSS 属性选择器）
    def enterEvent(self, event):  # noqa: N802 — Qt 命名约定
        self.setProperty("hover", True)
        _repolish(self)
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 — Qt 命名约定
        self.setProperty("hover", False)
        _repolish(self)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 — Qt 命名约定
        if (event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.activated.emit(self.key)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):  # noqa: N802 — Qt 命名约定
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter,
                           Qt.Key.Key_Space):
            self.activated.emit(self.key)
            return
        super().keyPressEvent(event)


class _ShortcutTile(QFrame):
    """节点快捷操作提示（只展示，不伪造可执行入口）。"""

    def __init__(self, name, key, note, on_click, parent=None):
        super().__init__(parent)
        self.setObjectName("htHomeShortcut")
        self._on_click = on_click
        self.setCursor(Qt.CursorShape.WhatsThisCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(8)
        name_lbl = QLabel(name)
        name_lbl.setObjectName("htHomeShortcutName")
        top.addWidget(name_lbl)
        top.addStretch(1)
        key_lbl = QLabel(key)
        key_lbl.setObjectName("htHomeKey")
        top.addWidget(key_lbl)
        lay.addLayout(top)

        note_lbl = QLabel(note)
        note_lbl.setObjectName("htHomeShortcutNote")
        lay.addWidget(note_lbl)

    def mouseReleaseEvent(self, event):  # noqa: N802 — Qt 命名约定
        if (event.button() == Qt.MouseButton.LeftButton and self._on_click):
            self._on_click()
        super().mouseReleaseEvent(event)


# ---------------------------------------------------------------------------
# 卡片网格：按面板宽度决定列数（Python Panel 可任意停靠/改宽）
# ---------------------------------------------------------------------------
class _CardGrid(QWidget):
    activated = Signal(str)

    def __init__(self, tools, parent=None):
        super().__init__(parent)
        self._cards = []
        self._cols = 0
        self._card_w = 0
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(GRID_GAP)
        for key, name, subtitle, tag, _cat, icon in tools:
            card = _ToolCard(key, name, subtitle, tag, icon, self)
            card.activated.connect(self.activated)
            self._cards.append((card, key))
        self._visible_keys = {key for _, key, *_ in tools}

    def apply_filter(self, keys):
        self._visible_keys = set(keys)
        for card, key in self._cards:
            card.setVisible(key in self._visible_keys)
        self._reflow(force=True)

    def resizeEvent(self, event):  # noqa: N802 — Qt 命名约定
        super().resizeEvent(event)
        self._reflow()

    def _reflow(self, force=False):
        avail = max(self.width(), CARD_W)
        cols = max(1, (avail + GRID_GAP) // (CARD_W + GRID_GAP))
        # 卡片按列数均分可用宽度（下限 CARD_W），右缘不残留大片空白
        card_w = max(CARD_W, (avail - (cols - 1) * GRID_GAP) // cols)
        if cols == self._cols and card_w == self._card_w and not force:
            return
        self._cols, self._card_w = cols, card_w
        visible = [c for c, k in self._cards if k in self._visible_keys]
        for card, _key in self._cards:
            self._grid.removeWidget(card)
            card.setFixedWidth(card_w)
        for i, card in enumerate(visible):
            self._grid.addWidget(card, i // cols, i % cols,
                                 Qt.AlignmentFlag.AlignLeft)
        # 清掉旧的行/列伸展，避免上次列数残留的额外空隙
        for c in range(self._grid.columnCount()):
            self._grid.setColumnStretch(c, 0)
        self._grid.setColumnStretch(cols, 1)


# ---------------------------------------------------------------------------
# 主面板
# ---------------------------------------------------------------------------
class HomeWindow(QWidget):
    """Home 主界面（Python Panel 部件）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("htWindow")
        components.apply_window_surface(self)
        self.setStyleSheet(STYLE_SHEET)
        fonts.apply(self)

        self._category = "全部"
        self._query = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(components.BrandHeader("Home", version=__version__))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        body = QWidget()
        body.setObjectName("htHomeBody")
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        self._scroll = scroll
        # 视口尺寸事件直接给出新宽度（窗口 resizeEvent 里读 viewport 会
        # 拿到上一轮的值，列数判断滞后一格）；用它把网格宽度钉死
        scroll.viewport().installEventFilter(self)

        lay = QVBoxLayout(body)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(14)

        # ---- 标题 + 搜索
        head = QHBoxLayout()
        head.setSpacing(12)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        kicker = QLabel("TOOLS / WORKFLOWS")
        kicker.setObjectName("htHomeKicker")
        title = QLabel("工具图谱")
        title.setObjectName("htHomeTitle")
        sub = QLabel("按工作场景组织工具入口，搜索或点卡片即可打开。")
        sub.setObjectName("htHomeSub")
        title_col.addWidget(kicker)
        title_col.addWidget(title)
        title_col.addWidget(sub)
        head.addLayout(title_col)
        head.addStretch(1)
        self._search = QLineEdit()
        self._search.setObjectName("htHomeSearch")
        self._search.setPlaceholderText("搜索工具…")
        self._search.setClearButtonEnabled(True)
        self._search.setFixedWidth(240)
        self._search.textChanged.connect(self._on_search)
        head.addWidget(self._search, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(head)

        # ---- 分类 chips
        chips = QHBoxLayout()
        chips.setSpacing(6)
        self._chips = []
        for i, name in enumerate(CATEGORIES):
            btn = QPushButton(name)
            btn.setObjectName("htHomeChip")
            btn.setCheckable(True)
            btn.setAutoDefault(False)
            btn.setChecked(i == 0)
            btn.clicked.connect(
                lambda _checked=False, n=name: self._on_category(n))
            chips.addWidget(btn)
            self._chips.append(btn)
        chips.addStretch(1)
        self._count_lbl = QLabel("")
        self._count_lbl.setObjectName("htHomeMeta")
        chips.addWidget(self._count_lbl)
        lay.addLayout(chips)

        # ---- 卡片网格
        self._grid = _CardGrid(TOOLS)
        self._grid.activated.connect(self._launch)
        lay.addWidget(self._grid)

        # ---- 空结果
        self._empty = QLabel("没有匹配的工具，换个关键词或分类试试。")
        self._empty.setObjectName("htHomeMeta")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.hide()
        lay.addWidget(self._empty)

        # ---- 节点快捷操作
        lay.addSpacing(4)
        sec = QHBoxLayout()
        sec_lbl = QLabel("节点快捷操作")
        sec_lbl.setObjectName("htHomeSection")
        sec.addWidget(sec_lbl)
        sec.addStretch(1)
        sec_note = QLabel("在网络编辑器 / 节点右键中使用，主页面只做提示")
        sec_note.setObjectName("htHomeMeta")
        sec.addWidget(sec_note)
        lay.addLayout(sec)

        shortcuts = QGridLayout()
        shortcuts.setHorizontalSpacing(10)
        shortcuts.setVerticalSpacing(10)
        for i, (name, key, note) in enumerate(SHORTCUTS):
            tile = _ShortcutTile(name, key, note, self._hint_node_tools)
            shortcuts.addWidget(tile, i // 3, i % 3)
        for c in range(3):
            shortcuts.setColumnStretch(c, 1)
        lay.addLayout(shortcuts)

        lay.addStretch(1)

        # ---- 页脚：环境 + 使用手册
        divider = QFrame()
        divider.setObjectName("htHomeDivider")
        divider.setFixedHeight(1)
        lay.addWidget(divider)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self._env_lbl = QLabel(self._env_text())
        self._env_lbl.setObjectName("htHomeMeta")
        foot.addWidget(self._env_lbl)
        foot.addStretch(1)
        manual = QPushButton("打开使用手册 →")
        manual.setProperty("htRole", "ghost")
        manual.setCursor(Qt.CursorShape.PointingHandCursor)
        manual.setAutoDefault(False)
        manual.clicked.connect(lambda: self._launch("about_houtools"))
        foot.addWidget(manual)
        lay.addLayout(foot)

        self._refresh_count()
        self._on_search("")

    # ---- 过滤
    def eventFilter(self, obj, event):  # noqa: N802 — Qt 命名约定
        """视口尺寸变化时把网格宽度钉到视口宽度。

        卡片是固定宽度控件，网格的最小宽度会把滚动区 body 撑住——
        不钉住的话窗口变窄后 `_CardGrid.width()` 仍是旧值（窄面板两列
        被裁切）。视口 Resize 事件的 size() 就是新宽度，不滞后。
        """
        if (obj is self._scroll.viewport()
                and event.type() == QEvent.Type.Resize):
            avail = event.size().width() - 40
            self._grid.setFixedWidth(max(avail, CARD_W))
        return super().eventFilter(obj, event)

    def _on_category(self, name):
        self._category = name
        for btn in self._chips:
            btn.setChecked(btn.text() == name)
        self._apply_filter()

    def _on_search(self, text):
        self._query = (text or "").strip().lower()
        self._apply_filter()

    def _matches(self, tool):
        key, name, subtitle, tag, category, _icon = tool
        if self._category != "全部" and category != self._category:
            return False
        if not self._query:
            return True
        haystack = " ".join((key, name, subtitle, tag, category)).lower()
        return all(word in haystack for word in self._query.split())

    def _apply_filter(self):
        keys = {t[0] for t in TOOLS if self._matches(t)}
        self._grid.apply_filter(keys)
        self._empty.setVisible(not keys)
        self._refresh_count(len(keys))

    def _refresh_count(self, shown=None):
        total = len(TOOLS)
        if shown is None:
            shown = total
        self._count_lbl.setText(f"{shown} / {total} 个工具")

    # ---- 启动
    def _launch(self, key):
        try:
            if key == "automation":
                from houtools.automation.window import open_floating_panel
                open_floating_panel()
                return
            import importlib
            module = importlib.import_module("houtools.tools." + key)
            module.run()
        except Exception as exc:
            logger.warning("Home 打开工具 %s 失败: %s", key, exc)
            notify.error(f"打开失败：{key}（{exc}）")

    def _hint_node_tools(self):
        notify.info("这是网络编辑器 / 节点右键里的操作，请到对应位置使用。")

    # ---- 环境信息
    @staticmethod
    def _env_text():
        parts = []
        try:
            import hou
            parts.append("Houdini " + ".".join(
                str(v) for v in hou.applicationVersion()))
            hip = hou.hipFile.path()
            parts.append("$HIP: " + (hip if hip and hip != "untitled.hip"
                                     else "（未保存）"))
        except Exception:
            parts.append("Houdini")
        parts.append("Python " + platform.python_version())
        return " · ".join(parts)

    def paintEvent(self, event):
        """根背景直绘对角渐变（WINDOW_TOP → INK_950）。

        实机 Python Panel 里 QSS qlineargradient 在根 QWidget 上不渲染、
        palette 兜底只平铺 INK_950（Automation 同款实测），这里用同一对
        端点直绘，实机/离屏/无头一致。
        """
        super().paintEvent(event)
        from houtools.ui import theme
        grad = QLinearGradient(0.0, 0.0,
                               float(self.width()), float(self.height()))
        grad.setColorAt(0.0, QColor(theme.color("WINDOW_TOP")))
        grad.setColorAt(1.0, QColor(theme.color("INK_950")))
        painter = QPainter(self)
        try:
            painter.fillRect(event.rect(), grad)
        finally:
            painter.end()


# ---------------------------------------------------------------------------
# Python Panel 接入
# ---------------------------------------------------------------------------
INTERFACE_FILE = PROJECT_ROOT / "python_panels" / "Home.pypanel"


def create_panel_widget(parent=None):
    """创建 Python Panel 界面部件（.pypanel 的 onCreateInterface 入口）。"""
    return HomeWindow(parent)


def ensure_installed():
    """把 Home.pypanel 注册进当前会话（启动时调用）。

    主页的入口是面板栏的 ``+`` → Python Panel 列表里的 ``HouTools Home``
    （嵌进布局的标签页），不是菜单弹窗——因此界面必须在会话启动时就
    已注册，否则 ``+`` 列表里看不到。注册幂等；无头/无 UI 会话直接跳过。
    """
    try:
        import hou
    except ImportError:
        return False
    try:
        if hou.pypanel.interfaceByName(INTERFACE_NAME) is not None:
            return True
        hou.pypanel.installFile(str(INTERFACE_FILE))
        ok = hou.pypanel.interfaceByName(INTERFACE_NAME) is not None
        if not ok:
            logger.warning("Home 面板接口注册失败: %s (%s)",
                           INTERFACE_NAME, INTERFACE_FILE)
        return ok
    except Exception as exc:
        logger.warning("Home 面板接口注册异常: %s", exc)
        return False
