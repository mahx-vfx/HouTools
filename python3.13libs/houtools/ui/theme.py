"""HouTools 品牌 token 唯一来源（深夜技术工作台）。

纯 Python，不 import Qt：UI 模块从这里取颜色/字号/间距/圆角，QSS 由
``houtools.ui.qss`` 按 token 拼接。除本文件外，UI 代码不得写裸 hex
（用户内容色除外：Recipe 主题/标签色见 ``RECIPE_PALETTE``，语法高亮见
``SYNTAX``）。

品牌方向（docs/brand.md，option A）：
- 午夜石墨底 + 品牌橙强调 + 深砖色动作面 + 浅冰蓝动作字
- 主操作/已勾选：深砖 #c93b23 + 冰蓝 #e6f7ff；品牌橙 #ff5c38 只做
  选中/强调/警示；电光蓝 #0297de 只做链接/焦点/进度反馈
- 错误 = 红 #f5222d（2026-12 用户拍板与品牌橙解耦——同色时「选中/强调」
  与「出错」分不清；错误色是独立语义色，不随 ACCENT 派生）
- 状态不能只靠颜色：必须同时有图标或文字
"""

import re

# ---------------------------------------------------------------------------
# 色彩
# ---------------------------------------------------------------------------
TOKENS = {
    # 午夜石墨层级
    "INK_1000": "#05090c",   # 窗口外缘 / About/docs 主背景
    "INK_950": "#0b1115",    # 窗口底 / 工作区落点
    "INK_900": "#182126",    # 卡片 / 列表 / 分组底
    "INK_850": "#1a252b",    # 控件 / hover / 弹层 / Toast 底
    "INK_800": "#22323d",    # 强 hover / 次级按钮 hover
    "WINDOW_TOP": "#151d22",  # 窗口渐变起始
    "FIELD": "#080e12",      # 输入框 / 表格 / 下沉面板
    "DISABLED": "#10171b",   # 停用行 / 停用按钮
    "SYSTEM": "#02070a",     # 系统标题栏（示意图，Houdini/Qt 提供）
    # 线条
    "LINE": "#2b373e",       # 1px 常规边框
    "LINE_SOFT": "#202a30",  # 卡片细边 / 弱分隔（Home 快捷卡）
    "LINE_STRONG": "#3a4b54",  # hover 边框 / 分隔
    # 文字
    "TEXT": "#e9edef",
    "TEXT_2": "#c3cdd1",
    "TEXT_3": "#909ba1",
    "TEXT_4": "#657178",
    # 品牌橙（强调色；不再直接做动作面）
    "ACCENT": "#ff5c38",
    "ACCENT_HOVER": "#ff7454",
    "ACCENT_PRESSED": "#e64a2a",
    "ACCENT_SOFT": "rgba(255,92,56,.12)",
    "ACCENT_SOFT_STRONG": "rgba(255,92,56,.22)",
    "ACCENT_LINE": "rgba(255,92,56,.35)",
    # 动作面：深砖底 + 浅冰蓝字/勾（2026-11 option A 拍板）
    "ACCENT_FILL": "#c93b23",
    "ACCENT_FILL_PRESSED": "#a9321e",
    "ON_ACCENT": "#e6f7ff",
    # 电光蓝：只做链接 / 焦点 / 进度反馈
    "INFO": "#0297de",
    "INFO_HOVER": "#33b3f2",
    "INFO_SOFT": "rgba(2,151,222,.14)",
    "INFO_LINE": "rgba(2,151,222,.42)",
    # 语义（option A：正常/反馈=电光蓝，警示=暖橙；错误=红——2026-12
    # 用户拍板与品牌橙解耦，两套预设都不覆盖 ERROR、统一走这里）
    "SUCCESS": "#0297de",
    "SUCCESS_TEXT": "#6cc6f5",
    "WARNING": "#ff8a5c",
    "WARNING_TEXT": "#ffb49e",
    "ERROR": "#f5222d",
    "ERROR_TEXT": "#ff7875",
    # 蓝图网格（About / 空状态）
    "GRID_LINE": "#0e3a4a",
    "GRID_DOT": "#0297de",
}

# 焦点环 = 电光蓝（链接/焦点/反馈同一语义）
FOCUS_RING = "#0297de"
TOKENS["FOCUS_RING"] = FOCUS_RING


def color(name):
    """按 token 名取色值；未知 token 直接 KeyError（防拼错静默）。"""
    return TOKENS[name]


def rgba(name, alpha):
    """token → ``rgba(r,g,b,a)``；alpha 为 0-1 浮点（QSS 可直接用）。"""
    value = color(name)
    if value.startswith("rgba("):
        return value
    r = int(value[1:3], 16)
    g = int(value[3:5], 16)
    b = int(value[5:7], 16)
    return "rgba({},{},{},{:.2f})".format(r, g, b, float(alpha))


def with_alpha(hex_color, alpha):
    """任意 ``#rrggbb`` → ``rgba(...)``（Qt 绘制用，alpha 0-1）。"""
    value = hex_color.lstrip("#")
    r = int(value[0:2], 16)
    g = int(value[2:4], 16)
    b = int(value[4:6], 16)
    return "rgba({},{},{},{:.2f})".format(r, g, b, float(alpha))


def on_color(hex_color):
    """深/浅底上的可读前景色：亮底用墨黑字，暗底用白字。"""
    value = hex_color.lstrip("#")[:6]
    r, g, b = (int(value[i:i + 2], 16) for i in (0, 2, 4))
    # sRGB 相对亮度（粗略；阈值取经验值，保证橙/绿底用墨黑字）
    lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0
    return TOKENS["INK_1000"] if lum > 0.42 else "#ffffff"


# ---------------------------------------------------------------------------
# 字体角色
# ---------------------------------------------------------------------------
FONT_ROLES = {
    # 品牌字：窗口标题、产品字标、About/docs 大标题
    "brand": {
        "families": ("DingTalk JinBuTi", "Alimama ShuHeiTi",
                     "Microsoft YaHei UI", "Microsoft YaHei"),
        "size": 13,
        "weight": 600,
        "letter_spacing": 0.06,
    },
    # UI 字：参数、列表、输入、正文——沿用面板原字体（阿里妈妈数黑体
    # Bold，功能性优先：操作界面可读性比品牌字形更重要；用户 2026-11
    # 明确要求面板字体不改）
    "ui": {
        "families": ("Alimama ShuHeiTi", "Microsoft YaHei UI",
                     "Microsoft YaHei", "Segoe UI"),
        "size": 12,
        "weight": 700,
        "letter_spacing": 0.0,
    },
    # 等宽：路径、版本、帧数、代码、计数
    "mono": {
        "families": ("Consolas", "Courier New"),
        "size": 11,
        "weight": 400,
        "letter_spacing": 0.0,
    },
    # 文档正文：Recipe 文档阅读——沿用原方圆体 VF（有完整字重轴）；
    # docs/index.html 的正文仍用系统雅黑（网页独立）
    "doc": {
        "families": ("Alimama FangYuanTi VF", "Microsoft YaHei",
                     "Segoe UI"),
        "size": 15,
        "weight": 400,
        "letter_spacing": 0.0,
    },
}

# 字号阶梯（px）：11 caption / 12 dense / 13 body / 15 section /
# 18 window title / 24 hero；行高 16/18/20/24/28/32
FONT_SIZES = {
    "caption": 11,
    "dense": 12,
    "body": 13,
    "section": 15,
    "window_title": 18,
    "hero": 24,
}


def font_role(name):
    """取字体角色定义（未知角色 KeyError）。"""
    return FONT_ROLES[name]


# ---------------------------------------------------------------------------
# 间距 / 圆角 / 尺寸 / 动效
# ---------------------------------------------------------------------------
SPACE = {"xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 24}
RADIUS = {"control": 4, "card": 8, "dialog": 12, "pill": 999}
METRICS = {
    "window_padding": 16,
    "control_height": 28,
    "control_height_compact": 24,
    "row_height": 30,
    "focus_border": 2,
}
MOTION = {"hover_ms": 120, "panel_ms": 180, "easing": "OutCubic"}

# ---------------------------------------------------------------------------
# 用户内容色（Recipe 主题/标签、语法高亮）——8 色品牌邻近色板 + 中性
# ---------------------------------------------------------------------------
RECIPE_PALETTE = (
    "#ff5c38",  # 品牌橙
    "#e2571b",  # 焦橙
    "#f2a33c",  # 琥珀
    "#45b06e",  # 品牌绿
    "#2e8b57",  # 深绿
    "#5b9bd5",  # 冷蓝（仅内容色）
    "#9b8cd9",  # 雾紫（仅内容色）
    "#d16a7a",  # 玫瑰
)
NEUTRAL_CONTENT = TOKENS["TEXT_3"]

# 语法高亮（Recipe 代码块，深底可读；随主题换为品牌邻近色）
SYNTAX = {
    "keyword": "#c586c0",
    "type": "#4ec9b0",
    "func": "#dcdcaa",
    "string": "#ce9178",
    "comment": "#6a9955",
    "number": "#b5cea8",
    "directive": "#c586c0",
    "binding": "#9cdcfe",
    "builtin": "#9cdcfe",
    "text": "#d4d4d4",
    "thumb_bg": "#17171b",
    "gutter_text": "#55555c",
}

# 历史资源内容色（外部 SVG 原始 fill 等；仅用于着色替换，不作 UI chrome）
ASSET_COLORS = {
    "pin_svg_fill": "#e6e6e6",
}

# 文档阅读（Recipe Markdown）标题层级：颜色/字重与品牌橙体系对齐
DOC_HEADINGS = {
    1: (15.0, TOKENS["ACCENT"], 700, 10, 4),
    2: (12.5, TOKENS["WARNING"], 600, 8, 3),
    3: (11.25, TOKENS["SUCCESS"], 500, 7, 2),
    4: (10.5, "#5b9bd5", 500, 6, 2),
    5: (10.0, "#9b8cd9", 500, 6, 2),
    6: (9.5, "#d16a7a", 500, 6, 2),
}
DOC_BOLD_COLOR = TOKENS["WARNING"]
DOC_ITALIC_COLOR = TOKENS["SUCCESS_TEXT"]
DOC_LINK_COLOR = TOKENS["INFO"]
DOC_CODE_BG = TOKENS["INK_850"]
DOC_QUOTE_BG = TOKENS["INK_900"]
DOC_QUOTE_BAR = TOKENS["LINE_STRONG"]


# ---------------------------------------------------------------------------
# 主题预设（外观设置）。raw hex 只允许出现在本文件；预设放独立注册表、
# 不往 TOKENS 增删键——docs/index.html 的 :root 变量集与 TOKENS 键集
# 同步被 tests/test_about_sync.py 锁死，动键集会破坏该契约。
# ---------------------------------------------------------------------------
THEMES = {
    # 墨青橙（默认）：当前品牌配色本体，colors 留空 = 逐 token 取源码
    # 默认值；后续预设往此注册表追加 {"name": 显示名, "colors": 覆盖表}
    "moqingcheng": {
        "name": "墨青橙",
        "colors": {},
    },
    # 曜黑橙：源自用户提供的 Studio Console 设计稿（A_Studio_Console.svg，
    # 2026-12）——深靛蓝黑底 + 暖褐线条（冷底暖线签名）+ 同款品牌橙/电光蓝
    # + 薄荷绿成功色 + 冷白文字。SUCCESS/GRID_LINE 等为显式给出、不走派生
    "yaobeicheng": {
        "name": "曜黑橙",
        "colors": {
            "INK_1000": "#02070a",
            "INK_950": "#070e13",
            "INK_900": "#0a1116",
            "INK_850": "#0e171e",
            "INK_800": "#1e2d38",
            "WINDOW_TOP": "#050c11",
            "FIELD": "#050b0f",
            "DISABLED": "#0c151b",
            "LINE": "#2b2421",
            "LINE_SOFT": "#201a18",
            "LINE_STRONG": "#34434d",
            "TEXT": "#e8f0f5",
            "TEXT_2": "#9aa8b2",
            "TEXT_3": "#8b9aa5",
            "TEXT_4": "#52616c",
            "SUCCESS": "#70c9a0",
            "SUCCESS_TEXT": "#8fe0b8",
            "GRID_LINE": "#253642",
        },
    },
}

DEFAULT_THEME_ID = "moqingcheng"


def _is_hex6(value):
    return (isinstance(value, str)
            and bool(re.fullmatch(r"#[0-9a-fA-F]{6}", value)))


def _mix_hex(hex_color, target_rgb, ratio):
    """``#rrggbb`` 向 target_rgb 线性混合 ratio（0-1），返回 ``#rrggbb``。

    仅用于派生：用户改 ACCENT 时按亮/暗推导 hover/pressed，默认主题
    的手工精调值不走这里（默认路径保持源码值逐字节一致）。
    """
    value = hex_color.lstrip("#")
    parts = []
    for i in range(3):
        c = int(value[i * 2:i * 2 + 2], 16)
        parts.append(round(c + (target_rgb[i] - c) * ratio))
    return "#{:02x}{:02x}{:02x}".format(*parts)


def _derive_on_override(tokens, explicit):
    """基础色被预设/覆盖改掉时重算派生 token（未被显式给出才动）。

    派生关系与源码默认值一一对应：
    - ACCENT → ACCENT_SOFT/_STRONG/_LINE（rgba 变体）、ACCENT_HOVER
      （混白 10%）、ACCENT_PRESSED（混黑 12%）
    - INFO → INFO_SOFT/_LINE、FOCUS_RING、SUCCESS、GRID_DOT（别名）
    ERROR **不再**是 ACCENT 的别名（2026-12）：错误色与品牌橙解耦，改
    强调色不会连带把错误提示变成强调色；要改错误色在外观页单独编辑。
    explicit = 被预设/覆盖显式给出过的键集合；派生键若也被显式给出，
    以显式值为准（预设作者想精确控制 hover/pressed 就直接写进 colors）。
    """
    def _recompute(key, value):
        if key not in explicit:
            tokens[key] = value

    if "ACCENT" in explicit:
        accent = tokens["ACCENT"]
        _recompute("ACCENT_HOVER", _mix_hex(accent, (255, 255, 255), 0.10))
        _recompute("ACCENT_PRESSED", _mix_hex(accent, (0, 0, 0), 0.12))
        _recompute("ACCENT_SOFT", with_alpha(accent, 0.12))
        _recompute("ACCENT_SOFT_STRONG", with_alpha(accent, 0.22))
        _recompute("ACCENT_LINE", with_alpha(accent, 0.35))
    if "INFO" in explicit:
        info = tokens["INFO"]
        _recompute("INFO_SOFT", with_alpha(info, 0.14))
        _recompute("INFO_LINE", with_alpha(info, 0.42))
        _recompute("FOCUS_RING", info)
        _recompute("SUCCESS", info)
        _recompute("GRID_DOT", info)


def build_tokens(theme_id, overrides=None):
    """按主题 id + 用户覆盖合成完整 token 表（纯函数，不改全局）。

    合并顺序：DEFAULT_TOKENS ← 预设 colors ← overrides。未知 token 键
    与非法色值静默丢弃（合法性提示在外观层做，本文件保持零依赖）。
    返回新 dict，可直接交给 :func:`commit_tokens` 提交。
    """
    preset = THEMES.get(theme_id) or THEMES[DEFAULT_THEME_ID]
    tokens = dict(DEFAULT_TOKENS)
    explicit = set()
    for source in (preset.get("colors"), overrides):
        if not source:
            continue
        for key, value in source.items():
            if key in DEFAULT_TOKENS and _is_hex6(value):
                tokens[key] = value
                explicit.add(key)
    _derive_on_override(tokens, explicit)
    return tokens


def commit_tokens(tokens):
    """把合成好的 token 表原地提交进 TOKENS（dict 对象身份不变）。

    原地更新保住两类活引用：``qss._tokens()`` 每次调用现读 TOKENS；
    ``recipelib/docs.py`` 的 ``_HEAD_STYLES = theme.DOC_HEADINGS`` 持有
    dict 引用——DOC_HEADINGS 用条目赋值原地重建（1-3 色位跟随 token，
    4-6 是固定内容色不动），引用不失效。
    """
    TOKENS.clear()
    TOKENS.update(tokens)
    DOC_HEADINGS[1] = (15.0, TOKENS["ACCENT"], 700, 10, 4)
    DOC_HEADINGS[2] = (12.5, TOKENS["WARNING"], 600, 8, 3)
    DOC_HEADINGS[3] = (11.25, TOKENS["SUCCESS"], 500, 7, 2)
    # import 期固化的模块级字符串别名：重绑到新值（docs/capture 等的
    # 活引用由 ui.appearance._rebind_frozen 处理，这里只管 theme 自身）
    globals()["FOCUS_RING"] = TOKENS["FOCUS_RING"]
    globals()["NEUTRAL_CONTENT"] = TOKENS["TEXT_3"]
    globals()["DOC_BOLD_COLOR"] = TOKENS["WARNING"]
    globals()["DOC_ITALIC_COLOR"] = TOKENS["SUCCESS_TEXT"]
    globals()["DOC_LINK_COLOR"] = TOKENS["INFO"]
    globals()["DOC_CODE_BG"] = TOKENS["INK_850"]
    globals()["DOC_QUOTE_BG"] = TOKENS["INK_900"]
    globals()["DOC_QUOTE_BAR"] = TOKENS["LINE_STRONG"]


# 进程内原始默认快照：build_tokens 永远从这里出发合并（commit_tokens
# 原地改 TOKENS 不影响本快照）。模块被 Reload 重执行时随模块体重建，
# 仍是源码默认——重放由 ui.appearance.ensure_applied 负责。
DEFAULT_TOKENS = dict(TOKENS)
