"""主题外观应用引擎：内置预设 + 用户自定义主题 + 全窗口即时生效。

交互模型（2026-12 用户拍板三点反馈）：

- 主题选择走**下拉框、点选即生效**（无确认按钮）：内置预设
  （theme.THEMES：墨青橙 / 曜黑橙）+ 用户命名保存的主题 + 末项
  「自定义」草稿。
- 色卡编辑落在「自定义」项：改任何色块 → 自动切到自定义、立即提交
  并全窗口生效、落盘。用户随后可「取名保存」成命名主题（存
  appearance.json 的 user_themes，重启/跨版本保留，可删除）。

数据流：appearance.json → resolve_tokens（内置/用户/自定义统一合成：
DEFAULT_TOKENS ← 内置预设 colors ← 各层 colors，**单次派生**）→
theme.commit_tokens 原地提交 → _rebind_frozen 重绑固化常量 →
refresh_windows。

本模块顶层只依赖 theme + core（无 Qt），无头可测；Qt 相关引用全部
函数内懒 import。机制与坑表 → dev-notes/appearance.md。
"""

import re
import uuid
import weakref

from houtools.core.log import get_logger
from houtools.core.settings import JsonStore
from houtools.ui import theme

logger = get_logger("ui.appearance")

STORE_FILE = "appearance.json"
# 下拉框末项：未取名的自定义草稿（base + overrides），改色即落
CUSTOM_ID = "custom"

_DEFAULTS = {
    "theme": theme.DEFAULT_THEME_ID,
    "user_themes": [],   # [{id, name, base(内置 id), colors{token: hex}}]
    "custom": {"base": theme.DEFAULT_THEME_ID, "overrides": {}},
}

_HEX_RE = re.compile(r"#[0-9a-fA-F]{6}")

# 外观页色卡分组（token, 显示名, 用途说明）：22 个可编辑 token，分组与
# 顺序即设置页色卡布局。显示名按「这块颜色用在哪个区域/干什么」命名
# （2026-12 用户拍板，不写品牌词）；用途说明进色块 tooltip。
# 派生 token（ACCENT_SOFT 等）与语义浅字变体的生成规则见
# theme._derive_on_override，不在此直接编辑。
EDIT_GROUPS = (
    ("底色层级", (
        ("INK_950", "窗口底色", "整个工具窗口的背景（渐变终点）"),
        ("INK_900", "卡片底", "卡片、列表、分组框的底色"),
        ("INK_850", "按钮底", "普通按钮、下拉弹层、Toast 通知的底色"),
        ("FIELD", "输入框底", "输入框、表格、代码块的凹陷底色"),
        ("LINE", "边框线", "控件与卡片的 1px 描边"),
        ("WINDOW_TOP", "渐变顶", "窗口背景渐变的起始色（左上角）"),
    )),
    ("文字", (
        ("TEXT", "正文文字", "界面主要文字（标题、参数、列表项）"),
        ("TEXT_2", "次要文字", "标签、分组标题等次级文字"),
        ("TEXT_3", "提示文字", "说明、注释、占位提示等弱文字"),
        ("TEXT_4", "禁用文字", "禁用控件与最弱层级的文字"),
    )),
    ("强调与动作", (
        ("ACCENT", "选中/高亮",
         "强调色：列表选中态、页签下划线、卡片选中边框"),
        ("ACCENT_HOVER", "选中悬停", "强调色元素的鼠标悬停态"),
        ("ACCENT_FILL", "主按钮底色", "确认/保存/应用等主操作按钮的底色"),
        ("ON_ACCENT", "主按钮文字", "主按钮上的文字与图标颜色"),
        ("INFO", "链接/进度", "链接、进度条、信息类提示条"),
        ("FOCUS_RING", "焦点边框", "输入框获得焦点时的 2px 描边"),
    )),
    ("反馈", (
        ("SUCCESS", "成功提示", "成功状态条/边框（Toast 左条、成功徽标）"),
        ("SUCCESS_TEXT", "成功文字", "成功类状态文字"),
        ("WARNING", "警告提示", "警告状态条/边框"),
        ("WARNING_TEXT", "警告文字", "警告类状态文字"),
        ("ERROR", "错误提示",
         "错误色唯一来源（2026-12 与强调色解耦，不跟随「选中/高亮」）："
         "字段校验红框、删除按钮描边、错误状态条"),
        ("ERROR_TEXT", "错误文字", "错误类状态文字、危险按钮文字"),
    )),
)

# 对比度配对（与 tests/test_theme_tokens.py 的 check_contrast 同源——
# 两处增删必须同步；check_themes 用它校验内置预设，外观页用它提示
# 自定义候选）
_CONTRAST_PAIRS = (
    ("正文/工作区", "TEXT", "INK_950", 12.0),
    ("次要文字/工作区", "TEXT_2", "INK_950", 7.0),
    ("提示文字/工作区", "TEXT_3", "INK_950", 4.5),
    ("正文/卡片", "TEXT", "INK_900", 12.0),
    ("主按钮文字/主按钮底", "ON_ACCENT", "ACCENT_FILL", 4.5),
    ("错误文字/浮层", "ERROR_TEXT", "INK_850", 4.5),
    # 错误红框画在输入框底上：非文字图形对比按 3:1 提示
    ("错误提示/输入框底", "ERROR", "FIELD", 3.0),
    ("成功文字/浮层", "SUCCESS_TEXT", "INK_850", 7.0),
    ("警告文字/浮层", "WARNING_TEXT", "INK_850", 7.0),
)

# QSS 重刷登记表：(weakref(widget), builder|None)。None = 基础
# window_qss。NameError 守卫：本模块会被 Reload Modules 重载，模块体
# 重跑不得丢掉存活窗口的登记（同 window_manager._closing 手法）。
try:
    _QSS_SOURCES
except NameError:
    _QSS_SOURCES = []


# ---------------------------------------------------------------------------
# 配置存取（appearance.json v2：theme + user_themes + custom）
# ---------------------------------------------------------------------------

def store():
    return JsonStore(STORE_FILE, _DEFAULTS)


def _clean_colors(raw):
    """token→色值映射清洗：未知 token / 非法 hex 丢弃。"""
    clean = {}
    if not isinstance(raw, dict):
        return clean
    for key, value in raw.items():
        if key in theme.DEFAULT_TOKENS and _HEX_RE.fullmatch(value or ""):
            clean[key] = value
        else:
            logger.debug("appearance 色值无效已丢弃: %s=%r", key, value)
    return clean


def _clean_user_themes(raw):
    """user_themes 列表清洗：条目缺 id/name/base 丢弃，colors 清洗。"""
    entries = []
    seen = set()
    if not isinstance(raw, list):
        return entries
    for item in raw:
        if not isinstance(item, dict):
            continue
        entry_id = item.get("id")
        name = item.get("name")
        base = item.get("base")
        if (not isinstance(entry_id, str) or not entry_id
                or not isinstance(name, str) or not name.strip()
                or entry_id in seen):
            logger.debug("appearance 用户主题条目无效已丢弃: %r", item)
            continue
        seen.add(entry_id)
        entries.append({
            "id": entry_id,
            "name": name.strip(),
            # base 只允许内置预设（用户主题从内置派生，一层结构）
            "base": theme.DEFAULT_THEME_ID if base not in theme.THEMES
                    else base,
            "colors": _clean_colors(item.get("colors")),
        })
    return entries


def load_config():
    """读 appearance.json（v2 结构；v1 旧 overrides 键一次性迁入 custom）。"""
    data = store().as_dict()
    user_themes = _clean_user_themes(data.get("user_themes"))
    raw_custom = data.get("custom")
    custom = {"base": theme.DEFAULT_THEME_ID, "overrides": {}}
    if isinstance(raw_custom, dict):
        custom["base"] = raw_custom.get("base") \
            if isinstance(raw_custom.get("base"), str) \
            else theme.DEFAULT_THEME_ID
        custom["overrides"] = _clean_colors(raw_custom.get("overrides"))
    theme_id = data.get("theme")
    known = ({e["id"] for e in user_themes} | set(theme.THEMES)
             | {CUSTOM_ID})
    if not isinstance(theme_id, str) or theme_id not in known:
        theme_id = theme.DEFAULT_THEME_ID
    result = {
        "theme": theme_id,
        "user_themes": user_themes,
        "custom": custom,
    }
    # v1 迁移：旧文件只有 theme + overrides——照搬进 custom 并**从盘上
    # 删掉旧键**（一次性；否则每次读都会把旧覆盖值复活）
    legacy = data.get("overrides")
    if isinstance(legacy, dict) and legacy:
        if not custom["overrides"]:
            custom["overrides"] = _clean_colors(legacy)
        s = store()
        s.remove("overrides", save=False)
        s.set("custom", custom, save=False)
        s.set("theme", theme_id, save=False)
        s.save()
    return result


def _save_state(theme_id=None, user_themes=None, custom=None):
    """按需写键并落盘一次（返回是否成功；调用方负责提示）。"""
    s = store()
    if theme_id is not None:
        s.set("theme", theme_id, save=False)
    if user_themes is not None:
        s.set("user_themes", user_themes, save=False)
    if custom is not None:
        s.set("custom", custom, save=False)
    return s.save()


# ---------------------------------------------------------------------------
# 主题清单与合成
# ---------------------------------------------------------------------------

def list_themes():
    """下拉框清单 [(id, 显示名), ...]：内置预设 → 用户命名主题 → 自定义。"""
    entries = [(tid, preset["name"])
               for tid, preset in theme.THEMES.items()]
    entries.extend((e["id"], e["name"]) for e in load_config()["user_themes"])
    entries.append((CUSTOM_ID, "自定义"))
    return entries


def theme_name(theme_id):
    """显示名（未知 id 回「自定义」占位）。"""
    for tid, name in list_themes():
        if tid == theme_id:
            return name
    return "自定义"


def _builtin_or_default(theme_id):
    return theme_id if theme_id in theme.THEMES else theme.DEFAULT_THEME_ID


def _compose(base_id, color_layers):
    """内置 base ← 各层 colors 依序合并后**单次** build（派生只跑一遍，
    ACCENT/INFO 别名按最终值重算）。color_layers：可空的覆盖层列表。"""
    merged = {}
    for layer in color_layers:
        merged.update(_clean_colors(layer))
    return theme.build_tokens(_builtin_or_default(base_id), merged)


def resolve_tokens(theme_id, config=None):
    """按 id 合成完整 token 表；未知 id 回默认主题。"""
    config = config or load_config()
    users = {e["id"]: e for e in config["user_themes"]}
    if theme_id in theme.THEMES:
        return theme.build_tokens(theme_id, {})
    if theme_id in users:
        entry = users[theme_id]
        return _compose(entry["base"], (entry["colors"],))
    if theme_id == CUSTOM_ID:
        custom = config["custom"]
        base_id = custom["base"]
        if base_id in users:
            return _compose(users[base_id]["base"],
                            (users[base_id]["colors"], custom["overrides"]))
        return _compose(base_id, (custom["overrides"],))
    return theme.build_tokens(theme.DEFAULT_THEME_ID, {})


def active_id():
    return load_config()["theme"]


# ---------------------------------------------------------------------------
# 应用（即选即生效）
# ---------------------------------------------------------------------------

def _commit(tokens):
    theme.commit_tokens(tokens)
    _rebind_frozen(tokens)


def _apply_and_refresh(tokens):
    _commit(tokens)
    refresh_windows()
    return tokens


def ensure_applied():
    """读盘 → 合成 → 提交 → 重绑（幂等，可重放）。

    调用点：uiready bootstrap（启动先于任何窗口构建）、reload_all 收尾
    （Reload 重执行 theme.py 会把 TOKENS 重置为源码默认）。
    """
    return _commit(resolve_tokens(load_config()["theme"]))


def apply_theme(theme_id):
    """切主题并立即全窗口生效 + 落盘选择。未知 id 回默认主题。

    返回 ``(tokens, saved)``——saved=落盘是否成功（2026-12-02 审查修复
    S-5：此前写盘结果被丢弃，配置目录不可写时内存生效、重启回退，调用
    方却按成功上报）。
    """
    config = load_config()
    tokens = resolve_tokens(theme_id, config)
    saved = _save_state(theme_id=theme_id)
    return _apply_and_refresh(tokens), saved


def set_custom(base_id, overrides):
    """写入「自定义」草稿并立即生效（色卡编辑的落点）。

    base_id 可为内置预设或用户主题 id；overrides 为全量覆盖表（调用方
    传当前累计值，本函数不合并）。返回 ``(tokens, saved)``，saved 同
    ``apply_theme``（2026-12-02 审查修复 S-5）。
    """
    config = load_config()
    custom = {
        # base 允许内置或用户主题；都归一成可解析的 id
        "base": base_id if isinstance(base_id, str) and
                (base_id in theme.THEMES or
                 base_id in {e["id"] for e in config["user_themes"]})
                else theme.DEFAULT_THEME_ID,
        "overrides": _clean_colors(overrides),
    }
    config["custom"] = custom
    tokens = resolve_tokens(CUSTOM_ID, config)
    saved = _save_state(theme_id=CUSTOM_ID, custom=custom)
    return _apply_and_refresh(tokens), saved


def reset_custom():
    """清空自定义覆盖（保留 base），立即生效——自定义态恢复默认。

    返回 ``(tokens, saved)``（透传 set_custom）。"""
    config = load_config()
    return set_custom(config["custom"]["base"], {})


def save_custom_as(name, base=None, overrides=None):
    """把「自定义」草稿取名为用户主题，存入主题库（只写盘，不切换、
    不生效——应用走设置窗口的全局「保存」，2026-12 用户拍板：这个
    按钮只负责存入磁盘）。返回新条目。

    base/overrides 缺省读磁盘 custom；设置窗口传**暂存候选**值以保存
    未落盘的草稿。base 若是用户主题 id（草稿叠在用户主题上），拍平为
    内置 base + 合并 colors——命名主题从内置预设独立派生。
    name 去首尾空白；空名回退「我的主题 N」。id 用 uuid 片段保证唯一。
    返回 ``(entry, saved)``——saved=落盘是否成功（同 apply_theme，
    2026-12-02 审查修复 S-5）。
    """
    name = (name or "").strip()
    config = load_config()
    if not name:
        name = "我的主题 {}".format(len(config["user_themes"]) + 1)
    base_id = base if base is not None else config["custom"]["base"]
    colors = dict(overrides) if overrides is not None \
        else dict(config["custom"]["overrides"])
    if base_id not in theme.THEMES:
        users = {e["id"]: e for e in config["user_themes"]}
        if base_id in users:
            colors = {**users[base_id]["colors"], **colors}
            base_id = users[base_id]["base"]
    entry = {
        "id": "u_" + uuid.uuid4().hex[:8],
        "name": name,
        "base": _builtin_or_default(base_id),
        "colors": colors,
    }
    config["user_themes"].append(entry)
    saved = _save_state(user_themes=config["user_themes"])
    return entry, saved


def delete_theme(theme_id):
    """删除用户命名主题（内置预设/自定义草稿不可删）。

    若删除的是当前激活主题，回落到其 base（内置）并立即生效。
    返回 ``(新的激活 id, saved)``——saved=落盘是否成功（同 apply_theme，
    2026-12-02 审查修复 S-5）；未知名删除零写盘按 True 返回。
    """
    config = load_config()
    users = {e["id"]: e for e in config["user_themes"]}
    if theme_id not in users:
        return config["theme"], True
    base_id = _builtin_or_default(users[theme_id]["base"])
    config["user_themes"] = [e for e in config["user_themes"]
                             if e["id"] != theme_id]
    next_id = config["theme"]
    tokens = None
    if next_id == theme_id:
        next_id = base_id
        tokens = resolve_tokens(next_id, config)
    saved = _save_state(theme_id=next_id, user_themes=config["user_themes"])
    if tokens is not None:
        _apply_and_refresh(tokens)
    return next_id, saved


# ---------------------------------------------------------------------------
# 固化常量重绑
# ---------------------------------------------------------------------------

def _rebind_frozen(tokens):
    """重绑 import 期把 token 烤成模块常量的位置（各自 try 包住：单点
    失败不阻断整体应用；对应模块未加载/无头缺 hou 时静默跳过）。"""
    # Toast：paintEvent 每笔现读模块常量；存活实例的 _accent 不追改
    # （瞬时对象，下一条 toast 起新值）
    try:
        from houtools.ui import notify
        notify.COLORS.update({
            "success": tokens["SUCCESS"],
            "info": tokens["INFO"],
            "warning": tokens["WARNING"],
            "error": tokens["ERROR"],
        })
        notify._BG_COLOR = tokens["INK_850"]
        notify._TEXT_COLOR = tokens["TEXT"]
    except Exception as exc:
        logger.debug("notify 常量重绑失败: %s", exc)
    # 截取缩略图（SnipOverlay 按钮条/提示条）
    try:
        from houtools.recipelib import capture
        capture.CHIP_FG = tokens["TEXT"]
        capture.BAR_CHECK = tokens["SUCCESS"]
        capture.BAR_CROSS = tokens["ERROR"]
    except Exception as exc:
        logger.debug("capture 常量重绑失败: %s", exc)
    # Recipe 文档图钉色
    try:
        from houtools.recipelib import docs
        docs._PIN_COLOR_IDLE = tokens["TEXT_4"]
        docs._PIN_COLOR_PINNED = tokens["ACCENT"]
    except Exception as exc:
        logger.debug("docs 常量重绑失败: %s", exc)
    # Recipe 卡片名字竖条 / 未设色默认主题（类属性）
    try:
        from houtools.recipelib import browser
        browser._CardDelegate.BAR_DEFAULT = tokens["TEXT"]
        browser._CardDelegate.DEFAULT_THEME = tokens["TEXT_3"]
    except Exception as exc:
        logger.debug("browser 类常量重绑失败: %s", exc)


# ---------------------------------------------------------------------------
# 窗口 QSS 重刷登记
# ---------------------------------------------------------------------------

def register_qss_source(widget, builder=None):
    """登记窗口的 QSS 重刷构建器（builder None = 基础 window_qss）。

    同一 widget 重复登记替换旧条目；weakref 持有，窗口销毁自动失效。
    builder 闭包内运行时经 sys.modules 现取 qss 函数，Reload 后自动
    用新代码。
    """
    ref = weakref.ref(widget)
    _QSS_SOURCES[:] = [(r, b) for (r, b) in _QSS_SOURCES if r() is not widget]
    _QSS_SOURCES.append((ref, builder))


def _default_qss():
    from houtools.ui import qss
    return qss.window_qss()


def refresh_windows():
    """对全部登记窗口重打 palette + 重建 QSS（主题提交后调用）。

    失效窗口（weakref 空 / C++ 已删抛 RuntimeError）静默摘除；单窗
    失败 debug 记录、不阻断其他窗口。

    摘除必须持有**源列表里的原条目对象**再按 id 比对（2026-12-02 审查
    修复 U-1）：此前 stale 里存的是新造的 ``(ref, builder)`` 元组，id 与
    `_QSS_SOURCES` 里的旧元组永不相等——摘除是空操作，死条目永不清理。
    """
    from houtools.ui import components

    stale_ids = set()
    for entry in list(_QSS_SOURCES):
        ref, builder = entry
        widget = ref()
        if widget is None:
            stale_ids.add(id(entry))
            continue
        try:
            components.apply_window_surface(widget, qss_builder=None)
            widget.setStyleSheet((builder or _default_qss)())
        except RuntimeError:
            stale_ids.add(id(entry))
        except Exception as exc:
            logger.debug("窗口重刷失败 %s: %s", type(widget).__name__, exc)
    if stale_ids:
        _QSS_SOURCES[:] = [entry for entry in _QSS_SOURCES
                           if id(entry) not in stale_ids]


# ---------------------------------------------------------------------------
# 对比度
# ---------------------------------------------------------------------------

def _lum(hex_color):
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))

    def f(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = f(r), f(g), f(b)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_report(tokens=None):
    """返回未达标对比度配对 [(label, fg, bg, ratio, minimum)]。

    tokens=None 检查当前生效值；外观页在每次即时生效后用它提示。
    """
    src = theme.TOKENS if tokens is None else tokens
    failures = []
    for label, fg, bg, minimum in _CONTRAST_PAIRS:
        l1, l2 = sorted((_lum(src[fg]), _lum(src[bg])), reverse=True)
        ratio = (l1 + 0.05) / (l2 + 0.05)
        if ratio < minimum:
            failures.append((label, fg, bg, ratio, minimum))
    return failures
