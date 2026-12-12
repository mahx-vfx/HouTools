"""按品牌 token 生成 Qt 样式表。

所有颜色/字号/圆角来自 ``houtools.ui.theme``，本模块只做拼接；窗口模块
通过 ``window_qss(extra)`` 取基础表再叠加自己的 objectName 规则。选择器
优先 ``objectName`` / 动态属性（``[htRole="primary"]``），不依赖类型选择器
压 Houdini 全局样式。
"""

from pathlib import Path
import re

from houtools.ui import theme

_ICONS = Path(__file__).resolve().parent.parent / "icons"
_CHECK_OFF_ICON = (_ICONS / "check_off_28.png").as_posix()
_CHECK_ON_ICON = (_ICONS / "check_on_28.png").as_posix()
_CHEVRON_DOWN_ICON = (_ICONS / "chevron_down.svg").as_posix()

# ``{TOKEN}`` 占位符（大写+数字/下划线）：``render()`` 只替换这类字段，
# CSS 样式块的花括号原样保留
_TOKEN_RE = re.compile(r"\{([A-Z][A-Z0-9_]*)\}")


def _tokens():
    tokens = dict(theme.TOKENS)
    tokens["CHECK_OFF_ICON"] = _CHECK_OFF_ICON
    tokens["CHECK_ON_ICON"] = _CHECK_ON_ICON
    tokens["CHEVRON_DOWN"] = _CHEVRON_DOWN_ICON
    return tokens


def _fmt(template):
    """``str.format`` 注入 token（模板里的 CSS 花括号写成 ``{{``/``}}``）。"""
    return template.format(**_tokens())


def render(template):
    """按 token 填充 ``{TOKEN}``，CSS 花括号原样保留。

    与 ``_fmt`` 的区别：不用把样式块的花括号写成 ``{{``/``}}``，适合
    整段 CSS 直接书写的窗口模块；未登记的 token 直接 KeyError（防拼错
    静默落成字面量选择器）。
    """
    tokens = _tokens()

    def _sub(match):
        name = match.group(1)
        if name not in tokens:
            raise KeyError("unknown qss token: %s" % name)
        return tokens[name]

    return _TOKEN_RE.sub(_sub, template)


def render_with(tokens, template):
    """按传入 token 表填充 ``{TOKEN}``（预览/候选态专用，不碰全局）。

    与 ``render`` 的差别：token 来源是调用方合成的完整表（外观页预览
    传 ``theme.build_tokens`` 产物），未登记的 token 同样 KeyError
    （防拼错静默落成字面量选择器）；CHECK_*_ICON 缺失时自动补。
    """
    mapping = dict(tokens)
    mapping.setdefault("CHECK_OFF_ICON", _CHECK_OFF_ICON)
    mapping.setdefault("CHECK_ON_ICON", _CHECK_ON_ICON)
    mapping.setdefault("CHEVRON_DOWN", _CHEVRON_DOWN_ICON)

    def _sub(match):
        name = match.group(1)
        if name not in mapping:
            raise KeyError("unknown qss token: %s" % name)
        return mapping[name]

    return _TOKEN_RE.sub(_sub, template)


# ---------------------------------------------------------------------------
# 基础窗口
# ---------------------------------------------------------------------------
# 文本拖选 = 电光蓝 INFO（与输入焦点环同 token，2026-12 用户拍板；原为深砖
# 橙 ACCENT_FILL）：输入类规则里一条；QTextEdit / QPlainTextEdit /
# QTextBrowser（日志 / 代码编辑器 / 文档预览）不走输入类规则、选区默认取
# palette 的 Highlight（品牌橙），另有单独一条同色规则。列表行高亮仍是
# 品牌橙（ACCENT_SOFT / palette Highlight）。
_BASE_TEMPLATE = """
QWidget {{
    color: {TEXT};
}}
QWidget#htWindow, QDialog {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 {WINDOW_TOP}, stop:1 {INK_950});
}}
QLabel {{
    background: transparent;
    color: {TEXT};
    border: none;
}}
QLabel[htTextRole="secondary"] {{ color: {TEXT_2}; }}
QLabel[htTextRole="muted"]     {{ color: {TEXT_3}; }}
QLabel[htTextRole="disabled"]  {{ color: {TEXT_4}; }}
QLabel[htTextRole="mono"]      {{ color: {TEXT_2}; }}
QLabel[htTextRole="success"]   {{ color: {SUCCESS_TEXT}; }}
QLabel[htTextRole="warning"]   {{ color: {WARNING_TEXT}; }}
QLabel[htTextRole="error"]     {{ color: {ERROR_TEXT}; }}
QLabel[htTextRole="info"]      {{ color: {INFO}; }}

QPushButton {{
    background-color: {INK_850};
    color: {TEXT};
    border: 1px solid {LINE};
    border-radius: 4px;
    padding: 0 12px;
    min-height: 28px;
    font-size: 13px;
}}
QPushButton:hover {{
    background-color: {INK_800};
    border-color: {LINE_STRONG};
}}
QPushButton:pressed {{ background-color: {INK_900}; }}
QPushButton:disabled {{
    background-color: {DISABLED};
    color: {TEXT_4};
    border-color: {LINE};
}}
QPushButton[htRole="primary"], QPushButton#startBtn, QPushButton#convertBtn,
QPushButton#okBtn, QPushButton#confirmBtn {{
    background-color: {ACCENT_FILL};
    color: {ON_ACCENT};
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 0 14px;
    min-height: 28px;
    font-size: 13px;
    font-weight: 600;
}}
QPushButton[htRole="primary"]:hover, QPushButton#startBtn:hover,
QPushButton#convertBtn:hover, QPushButton#okBtn:hover,
QPushButton#confirmBtn:hover {{ border-color: {ACCENT}; }}
QPushButton[htRole="primary"]:pressed, QPushButton#startBtn:pressed,
QPushButton#convertBtn:pressed, QPushButton#okBtn:pressed,
QPushButton#confirmBtn:pressed {{ background-color: {ACCENT_FILL_PRESSED}; }}
QPushButton[htRole="primary"]:disabled, QPushButton#startBtn:disabled,
QPushButton#convertBtn:disabled, QPushButton#okBtn:disabled,
QPushButton#confirmBtn:disabled {{
    background-color: {DISABLED};
    color: {TEXT_4};
}}
QPushButton[htRole="primary"]:focus, QPushButton#startBtn:focus,
QPushButton#convertBtn:focus, QPushButton#okBtn:focus,
QPushButton#confirmBtn:focus {{ border: 2px solid {FOCUS_RING}; }}

QPushButton[htRole="ghost"] {{
    background: transparent;
    border: none;
    color: {TEXT_2};
}}
QPushButton[htRole="ghost"]:hover {{
    background-color: rgba(255,255,255,0.05);
    color: {TEXT};
}}
QPushButton[htRole="danger"], QPushButton#cancelBtn,
QPushButton#configDeleteBtn {{
    background-color: transparent;
    color: {ERROR_TEXT};
    border: 1px solid {ERROR};
}}
QPushButton[htRole="danger"]:hover, QPushButton#cancelBtn:hover,
QPushButton#configDeleteBtn:hover {{
    background-color: {ACCENT_SOFT};
    border-color: {ERROR};
}}
QPushButton[htRole="danger"]:pressed, QPushButton#cancelBtn:pressed,
QPushButton#configDeleteBtn:pressed {{
    background-color: {ACCENT_SOFT_STRONG};
}}

QLineEdit, QSpinBox, QDoubleSpinBox, QKeySequenceEdit {{
    background-color: {FIELD};
    color: {TEXT};
    border: 1px solid {LINE};
    border-radius: 4px;
    padding: 4px 8px;
    min-height: 28px;
    font-size: 12px;
    selection-background-color: {INFO};
    selection-color: {ON_ACCENT};
}}
/* 下拉必须与输入框一眼可辨（用户反馈：像输入框会误导）：亮一档底色 +
   常驻下箭头；QLineEdit 保持深色 = 「在这里输入」。 */
QComboBox {{
    background-color: {INK_850};
    color: {TEXT};
    border: 1px solid {LINE};
    border-radius: 4px;
    padding: 4px 26px 4px 8px;
    min-height: 28px;
    font-size: 12px;
}}
QComboBox:hover {{
    background-color: {INK_800};
    border-color: {LINE_STRONG};
}}
/* 非编辑下拉不画强焦点环（2026-12-11 用户反馈：点击即常亮、无信息量）
   ——焦点态与 hover 同款；可编辑下拉保留焦点环（要打字，同输入框） */
QComboBox:focus {{
    background-color: {INK_800};
    border-color: {LINE_STRONG};
}}
QComboBox[editable="true"]:focus {{
    border: 2px solid {INFO};
    padding: 3px 25px 3px 7px;
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
    background: transparent;
}}
QComboBox::down-arrow {{
    image: url({CHEVRON_DOWN});
    width: 12px;
    height: 12px;
}}
QTextEdit, QPlainTextEdit, QTextBrowser {{
    selection-background-color: {INFO};
    selection-color: {ON_ACCENT};
}}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QKeySequenceEdit:hover {{
    border-color: {LINE_STRONG};
}}
/* 非编辑下拉的焦点已单独声明（上方，hover 同款）；这里只留真正接受
   键盘输入的控件——焦点环 = 「打字会落在这里」 */
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QKeySequenceEdit:focus {{
    border: 2px solid {INFO};
    padding: 3px 7px;
}}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 0;
    height: 0;
    border: none;
    background: transparent;
}}
QAbstractSpinBox::up-arrow, QAbstractSpinBox::down-arrow {{
    width: 0;
    height: 0;
    image: none;
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
    background: transparent;
}}
QComboBox QAbstractItemView {{
    background-color: {INK_850};
    color: {TEXT_2};
    border: 1px solid {LINE};
    selection-background-color: {ACCENT_FILL};
    selection-color: {ON_ACCENT};
    outline: 0;
}}
QComboBox#configCombo {{
    background-color: {FIELD};
    color: {TEXT};
    border: 1px solid {LINE};
    padding: 4px 8px;
}}
QComboBox#configCombo:hover {{
    border-color: {LINE_STRONG};
    background-color: {INK_850};
}}
QComboBox#configCombo:focus {{
    border: 1px solid {INFO};
    padding: 4px 8px;
    background-color: {INK_850};
}}
QComboBox#configCombo::drop-down:hover {{
    background-color: {ACCENT_SOFT};
}}
QComboBox#configCombo::drop-down:on {{
    background-color: {ACCENT_SOFT_STRONG};
}}
QLineEdit[htMono="true"], QLabel[htMono="true"] {{
    font-family: "Consolas", "Courier New", monospace;
}}

QCheckBox {{
    color: {TEXT_2};
    spacing: 6px;
    background: transparent;
}}
QCheckBox::indicator {{
    width: 14px;
    height: 14px;
    image: url("{CHECK_OFF_ICON}");
}}
QCheckBox::indicator:checked {{
    image: url("{CHECK_ON_ICON}");
}}
QGroupBox {{
    background-color: {INK_900};
    border: 1px solid {LINE};
    border-radius: 8px;
    margin-top: 14px;
    padding: 8px 8px 6px 8px;
    font-size: 12px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    top: -2px;
    padding: 0 6px;
    color: {TEXT_2};
    background-color: {INK_950};
}}

QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollArea > QWidget > QWidget > QWidget {{ background: transparent; }}

QMenu {{
    background-color: {INK_850};
    color: {TEXT_2};
    border: 1px solid {LINE};
    border-radius: 8px;
    padding: 4px;
}}
QMenu::item {{
    color: {TEXT_2};
    padding: 5px 28px 5px 14px;
    border-radius: 4px;
}}
QMenu::item:selected {{
    background-color: {ACCENT_SOFT};
    color: {TEXT};
}}
QMenu::item:disabled {{ color: {TEXT_4}; }}
QMenu::separator {{
    height: 1px;
    background: {LINE};
    margin: 4px 6px;
}}

QListWidget, QTreeWidget, QListView, QTreeView, QPlainTextEdit, QTextBrowser,
QTextEdit {{
    background-color: {FIELD};
    color: {TEXT_2};
    border: 1px solid {LINE};
    border-radius: 8px;
    outline: 0;
}}
QListWidget::item, QListView::item, QTreeWidget::item, QTreeView::item {{
    color: {TEXT_2};
}}
QListWidget::item:selected, QListView::item:selected,
QTreeWidget::item:selected, QTreeView::item:selected {{
    background-color: {ACCENT_SOFT};
    color: {TEXT};
}}

QSplitter::handle:horizontal {{
    background: {LINE};
    width: 2px;
}}
QSlider::groove:horizontal {{
    height: 3px;
    background: {LINE};
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {INFO};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: {TEXT};
    width: 12px;
    height: 12px;
    margin: -5px 0;
    border-radius: 6px;
}}
QSlider::handle:horizontal:hover {{ background: {INFO}; }}
QSlider::handle:horizontal:pressed {{ background: {INFO_HOVER}; }}

QProgressBar {{
    border: 1px solid {LINE};
    border-radius: 4px;
    text-align: center;
    background-color: {FIELD};
    color: {TEXT_2};
    min-height: 18px;
    font-size: 11px;
}}
QProgressBar::chunk {{
    background-color: {INFO};
    border-radius: 3px;
}}

QTabWidget::pane {{
    border: 1px solid {LINE};
    border-radius: 8px;
    background: {INK_950};
}}
QTabBar::tab {{
    background: transparent;
    color: {TEXT_3};
    padding: 6px 14px;
    border-bottom: 2px solid transparent;
}}
QTabBar::tab:selected {{
    color: {TEXT};
    border-bottom: 2px solid {ACCENT};
}}

QToolTip {{
    background-color: {INK_850};
    color: {TEXT};
    border: 1px solid {LINE};
    padding: 4px 8px;
}}

QLabel#hdrStatusLine, QLabel#statusLabel {{
    color: {TEXT_3};
    padding: 4px 8px;
    font-size: 11px;
}}
QFrame[htFrame="line"] {{ background: {LINE}; max-height: 1px; border: none; }}
QFrame[htFrame="vline"] {{ background: {LINE}; max-width: 1px; border: none; }}

QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {LINE_STRONG};
    border-radius: 4px;
    min-height: 24px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {LINE_STRONG};
    border-radius: 4px;
    min-width: 24px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
"""


def window_qss(extra=""):
    """窗口/面板基础 QSS；``extra`` 追加模块自己的 objectName 规则。"""
    return _fmt(_BASE_TEMPLATE) + ("\n" + extra if extra else "")


def dialog_qss(extra=""):
    """对话框基础 QSS（内容底 INK_950、12 圆角由窗口设置）。"""
    return window_qss(extra)


def table_qss():
    """QTableWidget 样式片段（设置窗口的版本列表按需追加）。

    与基础表共用同一套 token，不写裸 hex；``window_qss(extra)`` 的 extra
    不再过 ``_fmt``，所以这里自己格式化后返回。
    """
    return _fmt("""
QTableWidget {{
    background-color: {FIELD};
    color: {TEXT};
    border: 1px solid {LINE};
    border-radius: 6px;
    gridline-color: {LINE};
    selection-background-color: {ACCENT_SOFT};
    selection-color: {TEXT};
}}
QTableWidget::item {{ padding: 3px 6px; }}
QTableWidget::item:selected {{
    background-color: {ACCENT_SOFT};
    color: {TEXT};
}}
QHeaderView::section {{
    background-color: {INK_850};
    color: {TEXT_2};
    border: none;
    border-right: 1px solid {LINE};
    border-bottom: 1px solid {LINE};
    padding: 4px 6px;
}}
""")


def field_invalid_qss(*object_names, tokens=None):
    """字段级红框片段：给定 objectName 的控件在 ``htInvalid="true"`` 时画
    2px ERROR 边（属性由 ``ui.components.set_field_invalid`` 置位）。

    只适用输入类控件（QLineEdit / QComboBox）：ID + 属性选择器的特异度
    高于本表里的 ``:hover`` / ``:focus`` 规则——聚焦蓝环、悬停描边都压不
    住红框；边框 2px + padding ``3px 7px`` 与聚焦态几何一致，红框出现/
    消失时框内文字不位移。标签类控件没有这条 padding 基线，由调用方
    自带规则。``tokens`` 缺省取全局 token（候选态预览可传表）。
    """
    if not object_names:
        return ""
    selector = ",\n".join('#{}[htInvalid="true"]'.format(name)
                          for name in object_names)
    return render_with(_tokens() if tokens is None else tokens, (
        selector + " {\n    border: 2px solid {ERROR};\n"
        "    padding: 3px 7px;\n}"))


def menu_qss():
    """独立菜单 QSS（QMenu 顶层弹层用）。"""
    return window_qss()


def card_qss():
    """卡片面板 QSS 片段。"""
    return _fmt("""
QFrame[htCard="true"], QWidget[htCard="true"] {{
    background-color: {INK_900};
    border: 1px solid {LINE};
    border-radius: 8px;
}}
QFrame[htCard="true"]:hover, QWidget[htCard="true"]:hover {{
    background-color: {INK_850};
    border-color: {LINE_STRONG};
}}
""")


def status_qss():
    """状态栏/提示文本 QSS 片段。"""
    return _fmt("""
QLabel[htTextRole="success"] {{ color: {SUCCESS_TEXT}; }}
QLabel[htTextRole="warning"] {{ color: {WARNING_TEXT}; }}
QLabel[htTextRole="error"]   {{ color: {ERROR_TEXT}; }}
QLabel[htTextRole="info"]    {{ color: {INFO}; }}
""")


def panel_qss():
    """配置面板公共片段：卡片 / 区块小标题 / 条件组 / 数字卡片 / 行内删除钮。

    打包规则编辑器、工程发现、批量面板共用（``window_qss(panel_qss())``）。
    徽章直接用 ``components.Pill``（自带 token 配色），这里不重复定义。
    """
    return _fmt("""
QFrame#htCard {{
    background-color: {INK_900};
    border: 1px solid {LINE};
    border-radius: 8px;
}}
QLabel#htDialogTitle {{
    color: {TEXT};
    font-size: 15px;
    font-weight: 600;
    background: transparent;
}}
QLabel#htHint {{
    color: {TEXT_3};
    font-size: 11px;
    background: transparent;
}}
QLabel#htCardTitle {{
    color: {TEXT_2};
    font-weight: 500;
    background: transparent;
}}
QLabel#htMono {{
    font-family: "Consolas", "Courier New", monospace;
}}
QPlainTextEdit#htMono {{
    font-family: "Consolas", "Courier New", monospace;
    background-color: {FIELD};
    color: {TEXT_2};
    border: 1px solid {LINE};
    border-radius: 6px;
}}
QFrame#htRuleGroup, QFrame#htBehaviorRow {{
    background-color: {INK_850};
    border: 1px solid {LINE};
    border-radius: 6px;
}}
QFrame#htStatCard {{
    background-color: {FIELD};
    border: 1px solid {LINE};
    border-radius: 8px;
}}
QLabel#htStatValue {{
    color: {TEXT};
    font-size: 19px;
    font-weight: 600;
    background: transparent;
}}
QLabel#htStatCaption {{
    color: {TEXT_3};
    font-size: 11px;
    background: transparent;
}}
QPushButton#htRowClose {{
    border: none;
    background: transparent;
    color: {TEXT_3};
    font-weight: 600;
    padding: 0;
}}
QPushButton#htRowClose:hover {{ color: {ERROR_TEXT}; }}
""")
