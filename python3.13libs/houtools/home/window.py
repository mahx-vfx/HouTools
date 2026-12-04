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

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QLinearGradient, \
    QPainter
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QToolTip,
    QVBoxLayout, QWidget,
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

SIDEBAR_W = 176                # 初始/恢复宽（sizeHint）
SIDEBAR_RAIL_W = 44            # 收起图标列宽
SIDEBAR_MIN_W = 160            # 展开态停滞线 = 收拢翻态基准（2026-11-30 用户
                               # 拍板参考截图绿线提高下限减少收窄活动量；
                               # 176 过头回退 160，保留 160~200 少量余量）
SIDEBAR_MAX_W = 200            # 展开态上限（2026-11 用户反馈 280 太宽）
SIDEBAR_BREAK_PX = 40          # 翻态滞后带：过基准线再推这么多 px 才翻态
                               # （同一次按住中可反复 收拢↔展开）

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
QFrame#htNavItem[compact="true"] {
    border-left: none;
}
QLabel#htNavItemLabel { color: {TEXT_2}; font-size: 11.5px; }
QFrame#htNavItem[active="true"] QLabel#htNavItemLabel { color: {TEXT}; }
QFrame#htNavItem[recent="true"] QLabel#htNavItemLabel { color: {TEXT_4}; }
QLabel#htSideStatus { color: {TEXT_4}; font-size: 10px; }
QFrame#htSideDivider { background: {LINE_SOFT}; border: none; }

QSplitter::handle:horizontal { background: {LINE_SOFT}; }
QSplitter::handle:horizontal:hover { background: {ACCENT_LINE}; }
"""

def build_style_sheet():
    """重建主页 QSS（appearance.refresh_windows 主题重刷的回放入口）。

    _EXTRA_QSS 是 qss.render 语义（{TOKEN} 占位、CSS 花括号原样），
    render 每次现读 theme.TOKENS；名字在模块全局解析，Reload 后自动
    取新代码。
    """
    return qss.window_qss(qss.render(_EXTRA_QSS))


STYLE_SHEET = build_style_sheet()


# ---------------------------------------------------------------------------
# 侧边栏
# ---------------------------------------------------------------------------
class _NavItem(QFrame):
    """侧栏导航项：图标 + 文字；激活态 = 橙左条 + ACCENT_SOFT 底。"""

    activated = Signal(str)

    def __init__(self, key, label, icon, parent=None, recent=False):
        super().__init__(parent)
        self.key = key
        self.setObjectName("htNavItem")
        self.setProperty("active", False)
        # 最近使用条目：文字更淡（图2 参考；属性须在样式生效前设置）
        self.setProperty("recent", bool(recent))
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
        """收起形态：只留图标，水平居中于 44px 图标列。"""
        self._label.setVisible(not compact)
        self.setProperty("compact", bool(compact))
        _repolish(self)
        lay = self.layout()
        if compact:
            # 16px 图标居中于 44px 图标列 → 左右各 14；QSS compact 态
            # 去掉激活橙左条（避免把居中图标顶偏）
            lay.setContentsMargins(14, 0, 14, 0)
            self.setFixedWidth(SIDEBAR_RAIL_W)
        else:
            lay.setContentsMargins(9, 0, 6, 0)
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
        self._compact = False
        # 宽度交给 QSplitter 分界线两段式拖拽（HomeWindow 切换钳制模式）：
        # 展开态 160~200 原生跟手（min 160 即停滞线——收窄到 160 即停滞，
        # 只保留少量拖动余量），收拢态钉死 44px 图标列
        self.set_width_mode(False)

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
        self._body_lay = lay   # compact 态边距归零（44 栏内由条目自身居中）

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

        # ---- 最近使用（图2 参考：分割线隔开 + 拉开距离 + 时钟图标 +
        # 颜色更淡；JsonStore 持久化，条目由 set_recent 重建）
        lay.addSpacing(44)
        self._recent_divider = QFrame()
        self._recent_divider.setObjectName("htSideDivider")
        self._recent_divider.setFixedHeight(1)
        lay.addWidget(self._recent_divider)
        lay.addSpacing(6)
        header = QWidget()
        h_lay = QHBoxLayout(header)
        h_lay.setContentsMargins(0, 0, 0, 0)
        h_lay.setSpacing(6)
        clock_lbl = QLabel()
        clock_pm = _pixmap("home_recent.svg", 12)
        if clock_pm is not None:
            clock_lbl.setPixmap(clock_pm)
        clock_lbl.setStyleSheet("background: transparent;")
        h_lay.addWidget(clock_lbl)
        section_lbl = QLabel("最近使用")
        section_lbl.setObjectName("htSideSection")
        h_lay.addWidget(section_lbl)
        h_lay.addStretch(1)
        lay.addWidget(header)
        # 显隐逻辑作用于整行（图标 + 文字一起），不是单个标签
        self._recent_section = header
        self._recent_body = QWidget()
        self._recent_body.setAutoFillBackground(False)
        self._recent_lay = QVBoxLayout(self._recent_body)
        self._recent_lay.setContentsMargins(0, 2, 0, 0)
        self._recent_lay.setSpacing(4)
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
            item = _NavItem(key, tool[1], tool[5], self._recent_body,
                            recent=True)
            item.activated.connect(self.navigate)
            item.set_compact(self._compact)
            if self._compact:
                self._body_lay.setAlignment(
                    item, Qt.AlignmentFlag.AlignHCenter)
            self._recent_lay.addWidget(item)
            self._recent_items.append(item)
        has = bool(self._recent_items)
        self._recent_section.setVisible(has and not self._compact)
        self._recent_body.setVisible(has and not self._compact)
        self._recent_divider.setVisible(has and not self._compact)

    def _apply_form(self, compact):
        """按栏宽切换完整/图标列形态（宽度驱动，随拖动即时切换）。

        body 边距一并切换——展开态的左 12px 边距在 44px 栏里会把条目推出
        视口右缘（图标跑偏 + body 最小宽 62 > 视口 44，实测踩过）；compact
        条目经 setAlignment 居中于任意栏宽。"""
        if compact == self._compact:
            return
        self._compact = compact
        if compact:
            self._body_lay.setContentsMargins(0, 8, 0, 8)
        else:
            self._body_lay.setContentsMargins(12, 8, 6, 8)
        for item in self._items + self._recent_items:
            item.set_compact(compact)
            self._body_lay.setAlignment(
                item, Qt.AlignmentFlag.AlignHCenter if compact
                else Qt.AlignmentFlag.AlignLeft)
        for lbl in self._sections:
            lbl.setVisible(not compact)
        has_recent = bool(self._recent_items)
        self._recent_section.setVisible(has_recent and not compact)
        self._recent_body.setVisible(has_recent and not compact)
        self._divider.setVisible(not compact)
        self._recent_divider.setVisible(has_recent and not compact)
        self._status_box.setVisible(not compact)

    def resizeEvent(self, event):  # noqa: N802 — Qt 命名约定
        self._apply_form(self.width() < SIDEBAR_MIN_W)
        super().resizeEvent(event)

    def set_width_mode(self, collapsed):
        """分界线拖拽钳制模式（两段式收拢/展开）。

        展开态 min 150 / max 200 自由拖，左缘 150 由原生钳制产生停滞；
        收拢态 min=max=44 钉死图标列，右拉同样停滞在 44——两个方向都要
        再推过 SIDEBAR_BREAK_PX 才由 HomeWindow 一次性翻态。"""
        if collapsed:
            self.setMinimumWidth(SIDEBAR_RAIL_W)
            self.setMaximumWidth(SIDEBAR_RAIL_W)
        else:
            self.setMinimumWidth(SIDEBAR_MIN_W)
            self.setMaximumWidth(SIDEBAR_MAX_W)

    def set_status(self, houdini_line, python_line):
        self._status_hip.setText(houdini_line)
        self._status_py.setText(python_line)

    def sizeHint(self):  # noqa: N802 — Qt 命名约定
        """固定建议宽：初始分布与拖回恢复都回到 176。"""
        return QSize(SIDEBAR_W, super().sizeHint().height())


# ---------------------------------------------------------------------------
# 可点击的 $HIP 路径（hero 状态条内）
# ---------------------------------------------------------------------------
class _CopyPathLabel(QLabel):
    """$HIP 路径标签：点击复制到剪贴板（2026-11 用户拍板交互）。

    单行不换行（换行标签的 sizeHint 会主动收窄导致诡异地折行，实测踩
    过）：超长路径在 paintEvent 里做中段省略（C:/Users/…/xxx.hip），
    完整路径在 tooltip。有有效路径 = 可点击链接态（INFO 电光蓝 + 悬停
    提亮 + 手型光标，符合「电光蓝只做链接」的品牌约定；颜色走 token
    直绘，不走 QSS——自绘 paintEvent 里 QSS 颜色不可靠）；未保存 =
    退化纯文本（TEXT_4 置灰、箭头光标、NoFocus），点击只发空路径由
    调用方告警。
    """

    clicked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("htHomeHip")
        self._path = ""
        self._display = ""
        self.setProperty("clickable", False)
        # 横向可被布局压缩：显式 minimumWidth(100) + Preferred（**不能**
        # 用 Expanding——它不带 ShrinkFlag，布局禁收缩，长路径会把 hero
        # 行撑出滚动区，实测踩过）；空间不足时压缩自己，paintEvent 中段
        # 省略接管
        self.setMinimumWidth(100)
        self.setSizePolicy(QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Preferred)

    def set_path(self, path):
        self._path = (path or "").strip()
        clickable = bool(self._path)
        self.setProperty("clickable", clickable)
        self.setCursor(Qt.CursorShape.PointingHandCursor if clickable
                       else Qt.CursorShape.ArrowCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if clickable
                            else Qt.FocusPolicy.NoFocus)
        self._display = f"$HIP: {self._path}" if clickable \
            else "$HIP: （未保存）"
        # 完整文字存入 label（text() 可查、读屏可读），绘制时才省略
        self.setText(self._display)
        self.setToolTip(f"{self._path}\n点击复制工程路径" if clickable
                        else "工程尚未保存，保存后可点击复制")
        _repolish(self)
        self.update()

    def _emit_copy(self):
        self.clicked.emit(self._path)

    def enterEvent(self, event):  # noqa: N802 — Qt 命名约定
        self.setProperty("hover", True)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 — Qt 命名约定
        self.setProperty("hover", False)
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):  # noqa: N802 — Qt 命名约定
        from houtools.ui import theme
        if not self._path:
            color = theme.color("TEXT_4")
        elif self.property("hover"):
            color = theme.color("INFO_HOVER")
        else:
            color = theme.color("INFO")
        painter = QPainter(self)
        try:
            painter.setFont(self.font())
            painter.setPen(QColor(color))
            elided = painter.fontMetrics().elidedText(
                self._display, Qt.TextElideMode.ElideMiddle,
                max(self.width(), 60))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                elided)
        finally:
            painter.end()

    def mouseReleaseEvent(self, event):  # noqa: N802 — Qt 命名约定
        if (event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self._emit_copy()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):  # noqa: N802 — Qt 命名约定
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter,
                           Qt.Key.Key_Space):
            self._emit_copy()
            return
        super().keyPressEvent(event)


class _ElidedLabel(QLabel):
    """单行省略标签：超宽时 paintEvent 右侧省略、tooltip 存全文。

    不开 wordWrap（换行标签的 sizeHint 会主动收窄，宽面板也诡异地折行，
    实测踩过）；显式 minimumWidth=0——body 的最小宽不再被一字排开的长
    文本撑死（窄面板整个内容区被滚动区裁掉右缘的元凶之一）。
    """

    def __init__(self, text, token="TEXT_3", parent=None):
        super().__init__(text, parent)
        self._color_token = token
        # 显式最小宽必须 > 0 才会被布局登记（qSmartMinSize 对 0 视为未设
        # 置、回落到 sizeHint/minimumSizeHint——实测踩过）
        self.setMinimumWidth(24)
        self.setSizePolicy(QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Preferred)

    def paintEvent(self, event):  # noqa: N802 — Qt 命名约定
        from houtools.ui import theme
        painter = QPainter(self)
        try:
            painter.setFont(self.font())
            painter.setPen(QColor(theme.color(self._color_token)))
            elided = painter.fontMetrics().elidedText(
                self.text(), Qt.TextElideMode.ElideRight,
                max(self.width(), 20))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                elided)
        finally:
            painter.end()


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
        sub = _ElidedLabel("点卡片在当前面板内进入工具页，侧栏可随时返回。",
                           token="TEXT_3")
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
        # 140~240 可伸缩（窄面板收缩自己、宽面板封顶），整行最小宽不被撑死
        self._search.setMinimumWidth(140)
        self._search.setMaximumWidth(240)
        self._search.textChanged.connect(self._on_search)
        head.addWidget(self._search, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(head)

        # ---- hero 状态条：只放 $HIP 可点击路径 + 使用手册入口。
        # Houdini/Python 版本在侧栏底部状态行（2026-11 用户拍板：hero 不
        # 重复展示）；$HIP 段点击复制到剪贴板 + 左下角 toast
        hero = QFrame()
        hero.setObjectName("htHomeHero")
        hero_lay = QHBoxLayout(hero)
        hero_lay.setContentsMargins(14, 10, 14, 10)
        hero_lay.setSpacing(8)
        dot = components.StatusDot()
        hero_lay.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self._hip_lbl = _CopyPathLabel()
        self._hip_lbl.clicked.connect(self._copy_hip)
        hero_lay.addWidget(self._hip_lbl, 1)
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
        self._shortcut_grid = shortcuts
        self._shortcut_cols = 0
        self._shortcut_tiles = [
            _ShortcutTile(name, key, note, self._hint_node_tools)
            for name, key, note in SHORTCUTS]
        self._fill_shortcuts(3)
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
            self._sync_narrow()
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

    def set_hip(self, hip):
        """hero 只承载 $HIP 可点击路径（版本信息在侧栏底部，不重复展示）。"""
        self._hip_lbl.set_path(hip)
        self._sync_narrow()

    def _sync_narrow(self):
        """窄面板响应：可用宽 < 500px 时隐藏工具计数、快捷瓦片 3 列→2 列
        （瓦片三列的最小宽 ~660px 会把 body 撑出滚动区、右缘被裁）。"""
        wide = self._scroll.viewport().width() >= 500
        self._count_lbl.setVisible(wide)
        self._fill_shortcuts(3 if wide else 2)

    def _fill_shortcuts(self, cols):
        """快捷操作瓦片按列数重排（列数不变时零操作）。"""
        if cols == self._shortcut_cols:
            return
        self._shortcut_cols = cols
        grid = self._shortcut_grid
        while grid.count():
            grid.takeAt(0)
        for i, tile in enumerate(self._shortcut_tiles):
            grid.addWidget(tile, i // cols, i % cols)
        for c in range(cols):
            grid.setColumnStretch(c, 1)

    def _copy_hip(self, path):
        """点击 $HIP 路径：复制到系统剪贴板 + 左下角 toast（用户拍板）。"""
        if not path:
            notify.warning("工程尚未保存，暂无路径可复制。")
            return
        QGuiApplication.clipboard().setText(path)
        notify.success("已复制 $HIP 工程路径到剪贴板")

    def _hint_node_tools(self, tile):
        # 光标旁原生 tooltip（2026-12-05 用户拍板：不走 notify toast——
        # 反馈应在点击位置旁；与 videoseq 详情按钮点击弹 tooltip 同款）。
        # 必须 singleShot(0) 延后一拍：QTipLabel 构造即装全局事件过滤器，
        # 见 MouseButtonRelease 立即自毁，而 release 事件在弹 tip 后仍会
        # 沿父链传播（QFrame 默认 ignore）——当拍弹会被传播尾巴当场收掉，
        # 点击后永远看不见（离屏探针实证）；延后到事件出栈再弹才站得住，
        # 下一次点击 / 移出瓦片自动收起
        text = "这是网络编辑器 / 节点右键里的操作，请到对应位置使用。"
        pos = QCursor.pos()

        def _show():
            try:
                QToolTip.showText(pos, text, tile)
            except RuntimeError:
                pass    # 瓦片在延后一拍内被销毁：无处锚定，静默放弃

        QTimer.singleShot(0, _show)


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
        # 名称用单行省略（窄面板可压缩）——瓦片 min 宽不被「名称+键位」
        # 一字排开撑死（三列 ~665px 会把整个 body 撑爆、右缘被裁，实测踩过）
        name_lbl = _ElidedLabel(name, token="TEXT_2")
        name_lbl.setObjectName("htHomeShortcutName")
        top.addWidget(name_lbl)
        top.addStretch(1)
        key_lbl = QLabel(key)
        key_lbl.setObjectName("htHomeKey")
        top.addWidget(key_lbl)
        lay.addLayout(top)

        note_lbl = _ElidedLabel(note, token="TEXT_4")
        note_lbl.setObjectName("htHomeShortcutNote")
        note_lbl.setToolTip(note)   # 窄面板说明被省略时悬停看全文
        lay.addWidget(note_lbl)

    def mouseReleaseEvent(self, event):  # noqa: N802 — Qt 命名约定
        if (event.button() == Qt.MouseButton.LeftButton and self._on_click):
            # 传自身：tooltip 要靠控件定屏/挂样式链（与按钮 clicked 不同，
            # QFrame 默认 ignore，release 会沿父链传播，见 _hint_node_tools）
            self._on_click(self)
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
        components.apply_window_surface(self, qss_builder=build_style_sheet)
        self.setStyleSheet(STYLE_SHEET)
        fonts.apply(self)

        self._pages = {}          # key → 页面实例（控制台生命周期内缓存复用）
        self._active_key = HOME_KEY
        self._recent_store = JsonStore(RECENT_FILE, {"recent": []})

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 品牌顶栏（Home 面板豁免约定）；侧栏收起改由分界线拖动
        outer.addWidget(components.BrandHeader("Home", version=__version__))

        # 侧栏 + 页面栈之间是可拖动的分界线（两段式连续翻态，停滞参照
        # Recipe 侧栏原生 min 钳制手感）：展开态 160~200 原生跟手，拖到
        # 160 停滞（下限已提高，只保留少量余量）；推越滞后带（40px）
        # 收拢成 44px 图标列；收拢态钉 44，右推越滞后带展开——落点=光标位
        # （≥160）并继续跟手；同一次按住中可反复收拢↔展开（相对滞后带防
        # 原地误回翻），带内松手原样停留。首次翻态后吞掉手势剩余 Move、
        # 由状态机接管跟手（原生 moveSplitter 持按下旧锚点，放行会用旧
        # 目标把栏宽拽回）
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.setHandleWidth(4)
        self._splitter.setChildrenCollapsible(False)
        # 手柄控件首次布局后才存在：拖拽意图过滤器的安装 showEvent 懒装
        self._split_handle = None
        # 两段式连续翻态状态机（_split_begin 在每次手柄按下时重置）
        self._split_regime = "expanded"       # 当前形态（翻态判定的正反面）
        self._split_fire_desired = SIDEBAR_MIN_W  # 翻态基准线（每次翻态后=翻态点）
        self._split_tracking = False          # 已接管跟手（首次翻态后 True）

        self._sidebar = _SidebarNav()
        self._sidebar.navigate.connect(self.navigate)
        self._splitter.addWidget(self._sidebar)

        self._stack = QStackedWidget()
        self._home_page = _HomePage(self.navigate)
        self._stack.addWidget(self._home_page)
        self._splitter.addWidget(self._stack)
        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 1)
        outer.addWidget(self._splitter, 1)

        houdini_line, hip, python_line = self._env_parts()
        self._home_page.set_hip(hip)
        self._sidebar.set_status(houdini_line, python_line)
        # hero 的 $HIP 跟随场景刷新（2026-11 用户反馈：开新工程后不刷新）：
        # showEvent + 回主页 + 可见期 2s 轮询，hip 变了才重写 hero。不用
        # 全局 hipFile 事件回调——Reload 后回调会引用已删 Qt 对象（package
        # 的 _scene_poll 同款决策）
        self._env_hip = hip
        self._env_poll = QTimer(self)
        self._env_poll.setInterval(2000)
        self._env_poll.timeout.connect(self._poll_env)
        self._env_poll.start()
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
            self._refresh_env()   # 回主页即重读 $HIP（开新工程后路径跟随）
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

    # ---- 分界线两段式拖拽（连续翻态）：停滞 → 推越滞后带 → 翻态，
    # 同一次按住中可反复 收拢↔展开（2026-11-30 三次拍板）
    def _split_begin(self):
        """手势开始：按当前停驻形态初始化滞后带基准。

        翻态基准 = 当前钳制线（展开 150 / 收拢 44）；每次翻态后基准重置为
        翻态点——反向须再推满一个滞后带才回翻（相对滞后：原地不误回翻）。"""
        collapsed = self._sidebar.maximumWidth() == SIDEBAR_RAIL_W
        self._split_regime = "collapsed" if collapsed else "expanded"
        self._split_fire_desired = (SIDEBAR_RAIL_W if collapsed
                                    else SIDEBAR_MIN_W)
        self._split_tracking = False

    def _split_fire(self, regime, desired):
        """翻态并接管跟手（此后该手势的 Move 全部吞掉、由状态机自绘）。

        收拢落 44 图标列；展开落 max(150, 光标位)——落点与光标同源，翻态
        后 setSizes 跟手不会与原生旧锚点互拽。"""
        self._split_regime = regime
        self._split_fire_desired = desired
        self._split_tracking = True
        if regime == "collapsed":
            self._sidebar.set_width_mode(True)
            pos = SIDEBAR_RAIL_W
        else:
            self._sidebar.set_width_mode(False)
            pos = max(SIDEBAR_MIN_W, min(SIDEBAR_MAX_W, int(desired)))
        total = max(sum(self._splitter.sizes()), pos + 100)
        self._splitter.setSizes([pos, total - pos])

    def _split_step(self, desired):
        """推进翻态判定（相对滞后带 SIDEBAR_BREAK_PX）；返回是否翻态。

        desired 与 QSplitterHandle.moveSplitter 同源（光标全局 x − splitter
        原点，无按下锚点偏移）：自由段两者相等，原生钳制停滞时 desired
        仍随光标走、与基准线的差值即停滞过冲量。"""
        if self._split_regime == "collapsed":
            if desired >= self._split_fire_desired + SIDEBAR_BREAK_PX:
                self._split_fire("expanded", desired)
                return True
        elif desired <= self._split_fire_desired - SIDEBAR_BREAK_PX:
            self._split_fire("collapsed", desired)
            return True
        return False

    def _split_track(self, desired):
        """接管后的连续跟手：展开态随光标 150~200，收拢态钉 44。"""
        if self._split_regime == "collapsed":
            pos = SIDEBAR_RAIL_W
        else:
            pos = max(SIDEBAR_MIN_W, min(SIDEBAR_MAX_W, int(desired)))
        if pos != self._sidebar.width():
            total = max(sum(self._splitter.sizes()), pos + 100)
            self._splitter.setSizes([pos, total - pos])

    def eventFilter(self, obj, event):  # noqa: N802 — Qt 命名约定
        if obj is self._split_handle:
            etype = event.type()
            if etype == QEvent.Type.MouseButtonPress:
                self._split_begin()
            elif etype == QEvent.Type.MouseButtonRelease:
                if not self._split_tracking:
                    # 松手兜底：拖动流里没翻过态（个别环境 MouseMove 不达
                    # 手柄过滤器——真机"拉不开"实测）而松手位已推越阈值，
                    # 补翻态完成手势；带内松手是 no-op
                    desired = (event.globalPosition().x()
                               - self._splitter.mapToGlobal(QPoint(0, 0)).x())
                    self._split_step(desired)
                self._split_tracking = False  # 手势结束
            elif etype == QEvent.Type.MouseMove:
                if event.buttons() & Qt.MouseButton.LeftButton:
                    desired = (event.globalPosition().x()
                               - self._splitter.mapToGlobal(QPoint(0, 0)).x())
                    fired = self._split_step(desired)
                    if self._split_tracking:
                        if not fired:
                            self._split_track(desired)
                        # 已接管：吞掉本事件——原生 moveSplitter 仍持按下
                        # 旧锚点，放行会用旧目标把栏宽拽回
                        return True
        return super().eventFilter(obj, event)

    # ---- 环境行刷新（hero 的 $HIP 跟随场景）
    def showEvent(self, event):  # noqa: N802 — Qt 命名约定
        self._refresh_env()
        if self._split_handle is None:
            self._split_handle = self._splitter.handle(1)
            if self._split_handle is not None:
                self._split_handle.installEventFilter(self)
        super().showEvent(event)

    def _poll_env(self):
        """可见期轮询：不弹窗的轻量刷新（面板常驻可见时也能感知换工程）。"""
        if not self.isVisible():
            return
        self._refresh_env()

    def _refresh_env(self):
        """重读环境：$HIP 变了才重写 hero，避免无谓重绘。"""
        _houdini, hip, _py = self._env_parts()
        if hip == self._env_hip:
            return
        self._env_hip = hip
        self._home_page.set_hip(hip)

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
            if hip == "untitled.hip":
                hip = ""   # 未保存场景无真实路径（hero 路径段退化为置灰）
        except Exception:
            pass
        python_line = "Python " + platform.python_version()
        return houdini_line, hip, python_line

    @classmethod
    def _env_status_lines(cls):
        houdini_line, _hip, python_line = cls._env_parts()
        return houdini_line, python_line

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


# ---------------------------------------------------------------------------
# 顶部菜单入口：嵌进当前三维视窗所在 pane
# ---------------------------------------------------------------------------
# HOM 一条调用完成「新建页签 + 装载接口 + 隐藏工具条 + 置为当前页签」：
#   pane.createTab(hou.paneTabType.PythonPanel, python_panel_interface=名)
# H21.0.512 / H22.0.429 签名一致（hython 反射核对过）。已知边界：
# pane() 对「精简浮动面板」（createFloatingPaneTab 产物）返回 None——
# 这类面板放不进新页签，只能浮动兜底重建。


def _desktop_tabs(desktop):
    """停靠页签 + 浮动面板页签 + 精简浮动页签的并集。

    Desktop.paneTabs() 只含停靠页签（FloatingPanel 不从 Desktop 派生，
    automation._activate_existing_panel 注释同款事实）；浮动面板逐个
    paneTabs() 展开，floatingPaneTabs() 兜住精简浮动面板的页签。
    单个来源求值失败（面板正在关闭等 UI 竞态）跳过不掀翻遍历。
    """
    tabs = []
    try:
        tabs.extend(desktop.paneTabs())
    except Exception:
        pass
    try:
        panels = desktop.floatingPanels()
    except Exception:
        panels = []
    for panel in panels:
        try:
            tabs.extend(panel.paneTabs())
        except Exception:
            pass
    try:
        tabs.extend(desktop.floatingPaneTabs())
    except Exception:
        pass
    return tabs


def _find_home_tab(desktop):
    """已打开的 HouTools Home Python Panel 页签（停靠或浮动）。

    按 ``activeInterface().name()`` 认领（automation 单实例激活同款），
    不认页签名——``+`` 菜单/浮动兜底创建的页签名各异。求值异常
    （面板关闭竞态等）一律视为非本工具页签。
    """
    import hou

    for tab in _desktop_tabs(desktop):
        try:
            if tab.type() != hou.paneTabType.PythonPanel:
                continue
            interface = tab.activeInterface()
        except Exception:
            continue
        if interface is not None and interface.name() == INTERFACE_NAME:
            return tab
    return None


def _floating_window(panel):
    """浮动面板的原生窗口 QWidget；拿不到返回 None。

    HOM 公开桥 FloatingPanel.qtParentWindow()（H21/H22 均在）优先，
    再退 hou.qt.floatingPanelWindow 官方桥。拿不到只影响「抬前」，
    不影响页签切换本身。
    """
    try:
        return panel.qtParentWindow()
    except Exception:
        pass
    try:
        import hou
        return hou.qt.floatingPanelWindow(panel)
    except Exception:
        return None


def _activate_home_tab(tab):
    """激活已打开的 Home 页签；返回 False 表示用户此刻看不到它。

    停靠页签：切为所在 pane 的当前页即可。浮动面板：页签切换之外还
    要把原生窗口抬前（最小化先还原）。关闭后仍挂桌面的隐藏残留浮动
    面板直接 close 回收（automation 同款）并返回 False——抬前隐藏
    窗口用户什么也看不到，按虚命中处理、调用方照常新开。
    激活后经 ``_PANEL_REFS`` 验活（automation 通道③同款）：有存活
    实例且全部不可见才算虚命中；实例一个都没有（界面尚未构建）信任
    页签切换。
    """
    import hou

    floating = False
    try:
        floating = bool(tab.isFloating())
    except Exception:
        pass

    if floating:
        try:
            panel = tab.floatingPanel()
            if panel is not None:
                if not tab.isCurrentTab():
                    tab.setIsCurrentTab()
                win = _floating_window(panel)
                if win is None or not win.isVisible():
                    try:
                        panel.close()  # 隐藏残留浮动面板：回收后按未激活处理
                    except Exception:
                        pass
                    return False
                if win.isMinimized():
                    win.showNormal()
                win.raise_()
                win.activateWindow()
        except Exception:
            pass
    else:
        try:
            if not tab.isCurrentTab():
                tab.setIsCurrentTab()
        except Exception:
            pass

    try:
        widgets = []
        for ref in _PANEL_REFS:
            widget = ref()
            if widget is None:
                continue
            try:
                widget.objectName()  # C++ 已删会抛 RuntimeError
            except RuntimeError:
                continue
            widgets.append(widget)
        if widgets and not any(widget.isVisible() for widget in widgets):
            return False  # 虚命中：页签在而实例全部不可见
    except Exception:
        pass
    return True


def _viewport_pane(desktop):
    """三维视口（SceneViewer）所在且可容纳新页签的 pane。

    定位偏好：聚焦页签是视口 > 可见（所在 pane 的当前页）的视口 >
    先扫到的视口；同 rank 保序（停靠页签先于浮动）。页签包装对象
    等值不可信（同节点包装，按 (type, name) 比较聚焦态）；pane() 为
    None 的精简浮动视口不入列（放不进新页签）。全无返回 None。
    """
    import hou

    focused_key = None
    try:
        focused = hou.ui.currentPaneTab()
        focused_key = (focused.type(), focused.name())
    except Exception:
        pass

    best_pane = None
    best_rank = None
    for tab in _desktop_tabs(desktop):
        try:
            if tab.type() != hou.paneTabType.SceneViewer:
                continue
            pane = tab.pane()
        except Exception:
            continue
        if pane is None:
            continue
        try:
            rank = (focused_key is not None
                    and (tab.type(), tab.name()) == focused_key,
                    bool(tab.isCurrentTab()))
        except Exception:
            rank = (False, False)
        if best_rank is None or rank > best_rank:
            best_pane, best_rank = pane, rank
    return best_pane


def open_pane_tab():
    """顶部菜单入口：把 HouTools Home 打进当前三维视窗所在 pane。

    语义（2026-12 用户拍板）：
    1. 已有本工具页签（停靠/浮动）→ 只激活定位、不重复开（单例，同
       Automation 的 activate_existing 语义）；
    2. 找三维视口所在 pane，``pane.createTab(PythonPanel,
       python_panel_interface=...)`` 一步嵌入并置为当前页签；
    3. 无视窗（Tech 桌面等）或视窗在精简浮动面板里 → 退回
       ``createFloatingPaneTab`` 浮动页签，黄色提示说明退回了浮动。
    反馈只走 toast（模块内 notify 直用，同 navigate 的 Automation
    定位提示），不打控制台日志。异常由 dispatcher 统一兜底转 toast。
    """
    import hou

    if not ensure_installed():
        notify.error("HouTools: Home 面板接口注册失败，无法打开 HouTools Home")
        return

    try:
        desktop = hou.ui.curDesktop()
    except Exception as exc:
        notify.error("HouTools: 取当前桌面失败，无法打开 HouTools Home（{}）"
                     .format(exc))
        return

    tab = _find_home_tab(desktop)
    if tab is not None and _activate_home_tab(tab):
        notify.info("HouTools Home 已在其他面板中打开，已为您定位。")
        return
    # 页签在而激活虚命中（隐藏残留已回收）：视为无实例，照常新开

    pane = _viewport_pane(desktop)
    if pane is not None:
        try:
            pane.createTab(hou.paneTabType.PythonPanel,
                           python_panel_interface=INTERFACE_NAME)
        except Exception as exc:
            notify.error("HouTools: 在视窗面板中打开 HouTools Home 失败（{}）"
                         .format(exc))
            return
        notify.success("HouTools: 已在三维视窗面板中打开 HouTools Home")
        return

    try:
        desktop.createFloatingPaneTab(
            hou.paneTabType.PythonPanel,
            position=(), size=(),
            python_panel_interface=INTERFACE_NAME)
    except Exception as exc:
        notify.error("HouTools: 打开 HouTools Home 失败（{}）".format(exc))
        return
    notify.warning("HouTools: 未找到三维视窗，已在浮动面板打开 HouTools Home")
