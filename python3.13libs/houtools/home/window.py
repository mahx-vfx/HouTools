"""HouTools 控制台主页（Python Panel 界面）：侧边栏导航 + 工具页面路由。

入口 = Houdini 面板栏的 ``+`` → Python Panel 列表里的 ``HouTools Home``
——点它就在当前面板里嵌一个控制台标签页（可停靠、可拖拽、随布局保存），
**不是**菜单弹出的浮动窗口（2026-11 用户明确指定）。

结构（2026-11 控制台化改造，参考 Studio Console 布局）::

    BrandHeader（品牌顶栏，右侧挂侧栏收起钮）
    ├─ _SidebarNav  左侧边栏：总览 / 分类分组工具 / 最近使用 / 环境状态
    └─ QStackedWidget
        ├─ _HomePage   工具图谱（搜索 / 分类 chips / 卡片 / 快捷提示 / hero 状态）
        └─ 各工具页面  navigate(key) 懒创建并缓存（双入口的「页面入口」）

路由协议（``navigate``）：
  * ``home``           → 回主页（侧栏「总览」）
  * ``about_houtools`` → 浏览器打开离线手册（用户拍板不嵌入）
  * ``automation``     → 单实例特例：已有实例激活复用（不双开），否则经
                         ``automation.window.create_panel_widget()`` 嵌入
  * 其余工具           → 懒 import 各工具模块的 ``create_page_widget()``
                         （工具类以 embedded=True 构造页面形态，见各工具）
菜单入口（``tools/*.run()``）不受影响，仍走 window_manager 独立窗口——
双入口并存（2026-11 用户拍板），页面实例与窗口实例状态不互通。

``python_panels/Home.pypanel`` 的 ``onCreateInterface`` 调本模块
``create_panel_widget()``；接口由 ``uiready`` 在会话启动时调
``ensure_installed()`` 注册，保证 ``+`` 列表里直接能看到。
面板是 Houdini 托管的 Python Panel 部件，因此按用户拍板允许带品牌
顶栏（独立弹窗工具不带）。
"""

from __future__ import annotations

import importlib
import platform
import weakref

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from houtools import __version__
from houtools.core.constants import PROJECT_ROOT
from houtools.core.log import get_logger
from houtools.core.settings import JsonStore
from houtools.ui import components, fonts, notify, qss

logger = get_logger("home.window")

INTERFACE_NAME = "HouToolsHome"


# ---------------------------------------------------------------------------
# 工具数据（纯展示 + 路由入口；新工具在此登记 TOOLS + PAGE_FACTORIES）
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

# 工具页工厂注册表：key → (模块路径, 工厂函数名)；首次导航时懒 import，
# 保持主页构造零工具依赖（与菜单链路的懒加载同语义）
PAGE_FACTORIES = {
    "video_to_sequence": ("houtools.videoseq.window", "create_page_widget"),
    "hdr_library": ("houtools.hdrlight.browser", "create_page_widget"),
    "recipe_library": ("houtools.recipelib.browser", "create_page_widget"),
    "package_project": ("houtools.package.window", "create_page_widget"),
    "houtools_settings": ("houtools.tools.houtools_settings",
                          "create_page_widget"),
}

# 主页路由可承载（嵌入页面）的 key；automation 是单实例特例，about 走浏览器
EMBEDDABLE_KEYS = ("automation",) + tuple(PAGE_FACTORIES)

HOME_KEY = "home"
RECENT_FILE = "home.json"
RECENT_MAX = 4

SIDEBAR_W = 176
SIDEBAR_COLLAPSED_W = 44

_TOOL_MAP = {t[0]: t for t in TOOLS}


def _pixmap(name, size):
    from houtools.ui.icons import svg_icon
    icon = svg_icon(name, sizes=(size * 2,))
    if icon is None:
        return None
    pm = icon.pixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2.0)
    return pm


def _repolish(widget):
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


# ---------------------------------------------------------------------------
# QSS
# ---------------------------------------------------------------------------
_EXTRA_QSS = """
QLabel#htHomeKicker { color: {ACCENT}; font-size: 10px; }
QLabel#htHomeTitle  { color: {TEXT}; font-size: 20px; }
QLabel#htHomeSub    { color: {TEXT_3}; font-size: 11px; }
QLabel#htHomeSection { color: {TEXT}; font-size: 12.5px; }
QLabel#htHomeMeta   { color: {TEXT_4}; font-size: 10px; }

QFrame#htHomeHero {
    background-color: {INK_900};
    border: 1px solid {LINE};
    border-radius: 8px;
}
QLabel#htHomeHeroEnv { color: {TEXT_3}; font-size: 11px; }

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

/* ---- 侧边栏 ---- */
QFrame#htSideBar { background: transparent; border: none; }
QLabel#htSideSection {
    color: {TEXT_4};
    font-size: 9.5px;
    font-weight: 600;
    letter-spacing: 1.2px;
}
QFrame#htNavItem {
    background: transparent;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 6px;
}
QFrame#htNavItem:hover { background: {INK_850}; }
QFrame#htNavItem[active="true"] {
    background: {ACCENT_SOFT};
    border-left: 3px solid {ACCENT};
}
QLabel#htNavItemLabel { color: {TEXT_2}; font-size: 11.5px; }
QFrame#htNavItem[active="true"] QLabel#htNavItemLabel { color: {TEXT}; }
QLabel#htSideStatus { color: {TEXT_4}; font-size: 10px; }
QFrame#htSideDivider { background: {LINE_SOFT}; border: none; }
"""

STYLE_SHEET = qss.window_qss(qss.render(_EXTRA_QSS))


# ---------------------------------------------------------------------------
# 侧边栏
# ---------------------------------------------------------------------------
class _NavItem(QFrame):
    """侧栏导航项：图标 + 文字；激活态 = 橙左条 + ACCENT_SOFT 底。"""

    activated = Signal(str)

    def __init__(self, key, label, icon, parent=None):
        super().__init__(parent)
        self.key = key
        self.setObjectName("htNavItem")
        self.setProperty("active", False)
        self.setFixedHeight(30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 0, 6, 0)
        lay.setSpacing(8)
        self._icon_lbl = QLabel()
        self._icon_lbl.setFixedSize(16, 16)
        pm = _pixmap(icon, 16)
        if pm is not None:
            self._icon_lbl.setPixmap(pm)
        self._icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._icon_lbl)
        self._label = QLabel(label)
        self._label.setObjectName("htNavItemLabel")
        lay.addWidget(self._label, 1)

    def set_active(self, on):
        self.setProperty("active", bool(on))
        _repolish(self)

    def set_compact(self, compact):
        """收起形态：只留图标居中。"""
        self._label.setVisible(not compact)
        lay = self.layout()
        lay.setContentsMargins(7 if compact else 9, 0, 7 if compact else 6, 0)
        if compact:
            self.setFixedWidth(30)
        else:
            self.setMinimumWidth(0)
            self.setMaximumWidth(16777215)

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


class _SidebarNav(QWidget):
    """左侧边栏：工作空间（总览）+ 分类分组工具 + 最近使用 + 环境状态。"""

    navigate = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("htSideBar")
        self._items = []
        self._recent_items = []
        self._collapsed = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        body = QWidget()
        body.setAutoFillBackground(False)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        lay = QVBoxLayout(body)
        lay.setContentsMargins(12, 8, 6, 8)
        lay.setSpacing(2)

        self._sections = []
        self._add_section(lay, "工作空间")
        self._add_item(lay, HOME_KEY, "总览", "home_overview.svg")

        for cat in CATEGORIES[1:]:
            tools = [t for t in TOOLS
                     if t[4] == cat and t[0] != "about_houtools"]
            if not tools:
                continue
            self._add_section(lay, cat)
            for key, name, _sub, _tag, _cat, icon in tools:
                self._add_item(lay, key, name, icon)

        # ---- 最近使用（JsonStore 持久化，条目由 set_recent 重建）
        self._recent_section = self._add_section(lay, "最近使用")
        self._recent_body = QWidget()
        self._recent_body.setAutoFillBackground(False)
        self._recent_lay = QVBoxLayout(self._recent_body)
        self._recent_lay.setContentsMargins(0, 0, 0, 0)
        self._recent_lay.setSpacing(2)
        lay.addWidget(self._recent_body)

        lay.addStretch(1)

        # ---- 底部：分割线 + 环境状态（导航区外，钉在侧栏底部）
        self._divider = QFrame()
        self._divider.setObjectName("htSideDivider")
        self._divider.setFixedHeight(1)
        outer.addWidget(self._divider)

        status_box = QWidget()
        status_lay = QHBoxLayout(status_box)
        status_lay.setContentsMargins(12, 6, 8, 10)
        status_lay.setSpacing(8)
        dot = components.StatusDot()
        status_lay.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self._status_col = QVBoxLayout()
        self._status_col.setSpacing(1)
        self._status_hip = QLabel("")
        self._status_hip.setObjectName("htSideStatus")
        self._status_py = QLabel("")
        self._status_py.setObjectName("htSideStatus")
        self._status_col.addWidget(self._status_hip)
        self._status_col.addWidget(self._status_py)
        status_lay.addLayout(self._status_col, 1)
        self._status_box = status_box
        outer.addWidget(status_box)

    def _add_section(self, lay, text):
        lbl = QLabel(text)
        lbl.setObjectName("htSideSection")
        lay.addSpacing(8)
        lay.addWidget(lbl)
        self._sections.append(lbl)
        return lbl

    def _add_item(self, lay, key, label, icon):
        item = _NavItem(key, label, icon)
        item.activated.connect(self.navigate)
        lay.addWidget(item)
        self._items.append(item)
        return item

    # ---- 状态
    def set_active(self, key):
        """同步激活项（最近使用条目不参与高亮，避免与正式条目重复）。"""
        for item in self._items:
            item.set_active(item.key == key)

    def set_recent(self, keys):
        while self._recent_lay.count():
            item = self._recent_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._recent_items = []
        for key in keys:
            tool = _TOOL_MAP.get(key)
            if tool is None:
                continue
            item = _NavItem(key, tool[1], tool[5], self._recent_body)
            item.activated.connect(self.navigate)
            item.set_compact(self._collapsed)
            self._recent_lay.addWidget(item)
            self._recent_items.append(item)
        has = bool(self._recent_items)
        self._recent_section.setVisible(has and not self._collapsed)
        self._recent_body.setVisible(has and not self._collapsed)

    def set_collapsed(self, collapsed):
        self._collapsed = bool(collapsed)
        self.setFixedWidth(SIDEBAR_COLLAPSED_W if self._collapsed
                           else SIDEBAR_W)
        for item in self._items + self._recent_items:
            item.set_compact(self._collapsed)
        for lbl in self._sections:
            lbl.setVisible(not self._collapsed)
        has_recent = bool(self._recent_items)
        self._recent_section.setVisible(has_recent and not self._collapsed)
        self._recent_body.setVisible(has_recent and not self._collapsed)
        self._divider.setVisible(not self._collapsed)
        self._status_box.setVisible(not self._collapsed)

    def set_status(self, houdini_line, python_line):
        self._status_hip.setText(houdini_line)
        self._status_py.setText(python_line)


# ---------------------------------------------------------------------------
# 主页页（stack 首页）：工具图谱
# ---------------------------------------------------------------------------
class _HomePage(QWidget):
    """工具图谱页：标题搜索 + hero 状态条 + 分类 chips + 卡片 + 快捷提示。"""

    def __init__(self, on_navigate, parent=None):
        super().__init__(parent)
        self._on_navigate = on_navigate
        self._category = "全部"
        self._query = ""

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        body = QWidget()
        body.setObjectName("htHomeBody")
        scroll.setWidget(body)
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
        sub = QLabel("点卡片在当前面板内进入工具页，侧栏可随时返回。")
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

        # ---- hero 状态条（环境信息 + 使用手册；由页脚上移而来）
        hero = QFrame()
        hero.setObjectName("htHomeHero")
        hero_lay = QHBoxLayout(hero)
        hero_lay.setContentsMargins(14, 10, 14, 10)
        hero_lay.setSpacing(8)
        dot = components.StatusDot()
        hero_lay.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self._env_lbl = QLabel("")
        self._env_lbl.setObjectName("htHomeHeroEnv")
        self._env_lbl.setWordWrap(True)
        hero_lay.addWidget(self._env_lbl, 1)
        manual = components.GhostButton("打开使用手册 →")
        manual.setAutoDefault(False)
        manual.clicked.connect(lambda: self._on_navigate("about_houtools"))
        hero_lay.addWidget(manual)
        lay.addWidget(hero)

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
        self._grid.activated.connect(self._on_navigate)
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

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(scroll)
        self._scroll = scroll

        self._refresh_count()
        self._on_search("")

    # ---- 过滤
    def eventFilter(self, obj, event):  # noqa: N802 — Qt 命名约定
        """视口尺寸变化时把网格宽度钉到视口宽度。

        卡片是固定宽度控件，网格的最小宽度会把滚动区 body 撑住——
        不钉住的话面板变窄后 `_CardGrid.width()` 仍是旧值（窄面板两列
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

    def set_env_text(self, text):
        self._env_lbl.setText(text)

    def _hint_node_tools(self):
        notify.info("这是网络编辑器 / 节点右键里的操作，请到对应位置使用。")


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
# 控制台外壳
# ---------------------------------------------------------------------------
class HomeWindow(QWidget):
    """HouTools 控制台（Python Panel 部件）：侧边栏 + 页面栈路由。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("htWindow")
        components.apply_window_surface(self)
        self.setStyleSheet(STYLE_SHEET)
        fonts.apply(self)

        self._pages = {}          # key → 页面实例（控制台生命周期内缓存复用）
        self._active_key = HOME_KEY
        self._collapsed = False
        self._recent_store = JsonStore(RECENT_FILE, {"recent": []})

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 品牌顶栏（Home 面板豁免约定）；右侧挂侧栏收起钮
        self._collapse_btn = components.GhostButton("‹")
        self._collapse_btn.setFixedSize(24, 24)
        self._collapse_btn.setToolTip("收起侧栏")
        self._collapse_btn.setAutoDefault(False)
        self._collapse_btn.clicked.connect(self._toggle_sidebar)
        outer.addWidget(components.BrandHeader(
            "Home", version=__version__, right_widgets=[self._collapse_btn]))

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self._sidebar = _SidebarNav()
        self._sidebar.navigate.connect(self.navigate)
        body.addWidget(self._sidebar)

        self._stack = QStackedWidget()
        self._home_page = _HomePage(self.navigate)
        self._stack.addWidget(self._home_page)
        body.addWidget(self._stack, 1)
        outer.addLayout(body, 1)

        self._home_page.set_env_text(self._env_text())
        houdini_line, python_line = self._env_status_lines()
        self._sidebar.set_status(houdini_line, python_line)
        # 只保留可嵌入的 key（旧版本 recent 里可能残留 about 等不可嵌入项）
        recent = [k for k in self._recent_store.get("recent", [])
                  if k in EMBEDDABLE_KEYS]
        self._sidebar.set_recent(recent)
        self._sidebar.set_active(HOME_KEY)

    # ---- 路由
    def navigate(self, key):
        """主页路由入口（卡片 / 侧栏 / 最近使用共用）。

        成功嵌入的 key 会记入「最近使用」；about 走浏览器不记；
        automation 已有实例时只激活复用（不切页、不记）。
        """
        if not key or key == HOME_KEY:
            self._stack.setCurrentWidget(self._home_page)
            self._set_active(HOME_KEY)
            return
        if key == "about_houtools":
            self._launch_external(key)
            return
        if key == "automation":
            self._open_automation()
            return
        page = self._page_for(key)
        if page is None:
            return
        self._stack.setCurrentWidget(page)
        self._set_active(key)
        self._record_recent(key)

    def _page_for(self, key):
        page = self._pages.get(key)
        if page is not None:
            try:
                page.objectName()  # C++ 已删则 RuntimeError
            except RuntimeError:
                page = None
                self._pages.pop(key, None)
        if page is not None:
            return page
        try:
            module_path, factory_name = PAGE_FACTORIES[key]
            module = importlib.import_module(module_path)
            factory = getattr(module, factory_name)
            page = factory()
        except Exception as exc:
            logger.warning("Home 打开工具页 %s 失败: %s", key, exc)
            notify.error(f"打开失败：{key}（{exc}）")
            return None
        self._pages[key] = page
        self._stack.addWidget(page)
        return page

    def _open_automation(self):
        # 已在本控制台内嵌过：直接切页（实例可能已被销毁，先验活）
        page = self._pages.get("automation")
        if page is not None:
            try:
                page.objectName()
            except RuntimeError:
                page = None
                self._pages.pop("automation", None)
        if page is not None:
            self._stack.setCurrentWidget(page)
            self._set_active("automation")
            self._record_recent("automation")
            return
        # 单实例去重：其他面板（停靠/浮动）已有实例 → 激活复用，不双开。
        # activate_existing 只有确认用户能立刻看到面板才返回 True——
        # False = 定位失败（残留浮动面板刚被回收 / 实例藏在不可达位置），
        # 此时按无实例处理回落嵌入，保证点击必有可见结果；绝不弹
        # 「已为您定位」的误导 toast（2026-11 用户实测踩过：toast 弹了、
        # 面板没出现）
        try:
            from houtools.automation import window as aw
            if aw.find_live_panel() is not None:
                if aw.activate_existing():
                    notify.info("Automation 已在其他面板中打开，已为您定位。")
                    return
            page = aw.create_panel_widget()
        except Exception as exc:
            logger.warning("Home 嵌入 Automation 失败: %s", exc)
            notify.error(f"打开失败：automation（{exc}）")
            return
        self._pages["automation"] = page
        self._stack.addWidget(page)
        self._stack.setCurrentWidget(page)
        self._set_active("automation")
        self._record_recent("automation")

    def _launch_external(self, key):
        """一次性动作工具（about → 浏览器）；不在面板内切页。"""
        try:
            module = importlib.import_module("houtools.tools." + key)
            module.run()
        except Exception as exc:
            logger.warning("Home 打开工具 %s 失败: %s", key, exc)
            notify.error(f"打开失败：{key}（{exc}）")

    def _set_active(self, key):
        self._active_key = key
        self._sidebar.set_active(key)

    def _record_recent(self, key):
        recent = [k for k in self._recent_store.get("recent", []) if k != key]
        recent.insert(0, key)
        recent = recent[:RECENT_MAX]
        self._recent_store.set("recent", recent)
        self._sidebar.set_recent(recent)

    def _toggle_sidebar(self):
        self._collapsed = not self._collapsed
        self._sidebar.set_collapsed(self._collapsed)
        self._collapse_btn.setText("›" if self._collapsed else "‹")
        self._collapse_btn.setToolTip("展开侧栏" if self._collapsed
                                      else "收起侧栏")

    # ---- 环境信息
    @staticmethod
    def _env_parts():
        houdini_line = "Houdini"
        hip = ""
        try:
            import hou
            houdini_line = ("Houdini "
                            + ".".join(str(v)
                                       for v in hou.applicationVersion()))
            hip = hou.hipFile.path()
        except Exception:
            pass
        python_line = "Python " + platform.python_version()
        return houdini_line, hip, python_line

    @classmethod
    def _env_status_lines(cls):
        houdini_line, _hip, python_line = cls._env_parts()
        return houdini_line, python_line

    @classmethod
    def _env_text(cls):
        houdini_line, hip, python_line = cls._env_parts()
        parts = [houdini_line]
        parts.append("$HIP: " + (hip if hip and hip != "untitled.hip"
                                 else "（未保存）"))
        parts.append(python_line)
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

try:  # 模块级登记表必须活过 Reload（NameError 守卫，见 window_manager 同款）
    _PANEL_REFS
except NameError:
    _PANEL_REFS = []


def create_panel_widget(parent=None):
    """创建 Python Panel 界面部件（.pypanel 的 onCreateInterface 入口）。

    弱引用登记进 ``_PANEL_REFS``，供测试/调试枚举存活实例（不参与
    window_manager——面板部件禁入登记表，见 AGENTS 约定）。
    """
    widget = HomeWindow(parent)
    _PANEL_REFS.append(weakref.ref(widget))
    return widget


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
