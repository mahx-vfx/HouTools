"""HouTools Settings 设置窗口。

主菜单 HouTools -> HouTools Settings 打开（window_manager 单例）。
布局照 ``recipelib/browser.py::_SettingsDialog``：**左分类列表 +
右内容页**（ShareX 式），四类：

- 配置目录：只读展示当前生效的 settings 目录与修改方法（HouTools.json
  包清单 env 条目 HOUTOOLS_SETTINGS_DIR，改后重启 Houdini 生效；
  constants.settings_env_override 判定是否处于显式覆盖态）；
- 快捷键：可改键捕获式设置（按 houtools.core.hotkeys.ASSIGNABLE 登记
  表渲染，每条一行：名称 + 捕获框 + 应用/恢复默认；自定义键位持久化
  settings/hotkeys.json，uiready 每次启动应用）；
- Automation：同一个 ``Automation_Config.json`` 里的 ``dw_exe_path``
  （打开DW 软件路径，输入框 + 浏览 + 保存）与 ``apps``（跨应用执行版本
  列表，QTableWidget 两列增删改）都在此可视化编辑；两者共用
  ``automation.app_settings`` 的 JsonStore，脏键合并 + 跨进程互斥，
  两个保存入口不会互相覆盖；
- 外观（见 ``_AppearancePage``）：主题下拉框**点选即生效**（内置预设
  「墨青橙」/「曜黑橙」+ 用户命名主题 + 「自定义」草稿项）；色卡取色
  落在自定义项并即时应用全窗口，可「取名保存」成命名主题（存
  ``appearance.json`` user_themes，可删除），右侧窄预览随时看效果。

左侧新增分类只往 ``_PAGES`` 追加名称，并在 ``__init__`` 里按同序
``addWidget`` 对应页面即可。底部反馈行是**全局**的（跨页可见），
沿用共享 ``_hint``；视觉走 ui.theme / ui.qss 品牌 token + tool_fonts。
"""

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (
    QDialogButtonBox, QHBoxLayout, QKeySequenceEdit, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPushButton, QStackedWidget,
    QVBoxLayout, QTableWidget, QTableWidgetItem, QAbstractItemView,
    QFileDialog, QWidget, QColorDialog, QDialog, QFrame, QGridLayout,
    QProgressBar, QComboBox,
)

from houtools.automation import app_settings as aps
from houtools.automation import external_run as ext
from houtools.core import constants
from houtools.core.log import get_logger
from houtools.dev import status
from houtools.ui import appearance, fonts as tool_fonts, qss, theme
from houtools.ui.components import apply_window_surface
from houtools.ui.dialogs import localize_buttons, localize_color_dialog

logger = get_logger("tools.houtools_settings")

TOOL_ID = "houtools_settings"


def build_style_sheet():
    """重建设置窗口 QSS（appearance.refresh_windows 主题重刷回放入口）。"""
    return qss.dialog_qss(qss.table_qss())


def run():
    """菜单入口:打开设置窗口(window_manager 单例)。"""
    import hou

    from houtools.ui import window_manager

    parent = None
    try:
        parent = hou.qt.mainWindow()
    except Exception as exc:
        logger.debug("主窗口不可用: %s", exc)
    window_manager.open_window(TOOL_ID,
                               lambda: _HouToolsSettingsDialog(parent))


class _HouToolsSettingsDialog(QWidget):
    """设置面板：左分类列表 + 右内容页（与 Recipe Library 设置同构）。

    窗口模式（菜单入口）/ 页面模式（embedded=True，HouTools Home 控制台
    路由入口）共用同一个类：页面模式去掉底部关闭按钮盒并加页头——页面
    由 Houdini 面板托管、没有「关闭」语义。
    四类：配置目录 / 快捷键 / Automation / 外观。快捷键区按
    hotkeys.ASSIGNABLE 登记表渲染，新增可改键无需改本窗口；Automation
    页的 dw_exe_path 与 apps 共用 app_settings 的 JsonStore，两个保存
    入口各写自己的脏键。反馈走底部全局 _hint（错误色分支），切换分类时
    不会丢失。
    """

    _PAGES = ("配置目录", "快捷键", "Automation", "外观")

    def __init__(self, parent=None, embedded=False):
        if embedded:
            # 页面形态：无窗口标志（QStackedWidget 子部件）
            super().__init__(parent)
        else:
            super().__init__(parent, Qt.Window)
        self._embedded = bool(embedded)
        self.setObjectName("htWindow")
        apply_window_surface(self, qss_builder=build_style_sheet)
        if not embedded:
            self.setWindowTitle("HouTools Settings")
            # 外观页（方案 C：2×2 色卡 + 右侧窄预览）需要横向空间
            self.setMinimumWidth(880)
            self.resize(880, 560)
        self.setStyleSheet(build_style_sheet())

        # ---- 左分类列表 + 右内容页（照 recipelib._SettingsDialog） ----
        self.cats = QListWidget()
        self.cats.setObjectName("settingsCats")
        self.cats.setMinimumWidth(120)
        self.cats.setMaximumWidth(150)
        for label in self._PAGES:
            self.cats.addItem(QListWidgetItem(label))
        self.stack = QStackedWidget()
        self.stack.setObjectName("settingsStack")
        self.stack.addWidget(self._build_general_page())
        self.stack.addWidget(self._build_hotkeys_page())
        self.stack.addWidget(self._build_automation_page())
        self.stack.addWidget(self._build_appearance_page())
        self.cats.currentRowChanged.connect(self.stack.setCurrentIndex)

        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self.cats)
        body.addWidget(self.stack, 1)

        # 全局反馈行：所有页共用，切分类时仍看得到最近一次操作结果
        self._hint = QLabel(
            "设置修改即时保存；部分配置需重开或刷新 Automation 面板后生效。")
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet(
            "color: {}; font-size: 11px; background: transparent;".format(
                theme.color("TEXT_3")))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)
        if self._embedded:
            # 页面形态加页头与主页视觉融合；窗口模式不加（系统标题栏
            # 已有工具名，独立弹窗不新增品牌头）
            from houtools.ui.components import PageHeader
            lay.addWidget(PageHeader(
                "HouTools Settings", "快捷键与应用级配置", "home_settings.svg"))
        lay.addLayout(body, 1)
        lay.addWidget(self._hint)
        if not self._embedded:
            bbox = QDialogButtonBox(QDialogButtonBox.Close)
            # QWidget 没有 reject：关闭按钮直接关窗口
            bbox.rejected.connect(self.close)
            lay.addWidget(bbox)
            localize_buttons(self)   # Close → 关闭（须在按钮盒挂进布局之后）
        self.cats.setCurrentRow(0)
        tool_fonts.apply(self)   # 工具统一字体（子树继承 + ChildAdded 兜底）

    # ── 右内容页 ─────────────────────────────────────────────

    def _new_page(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(10)
        return page, lay

    @staticmethod
    def _sub_label(text, size=12):
        label = QLabel(text)
        label.setStyleSheet(
            "color: {}; font-size: {}px; background: transparent;".format(
                theme.color("TEXT_2"), size))
        return label

    @staticmethod
    def _hint_label(text, selectable=False):
        label = QLabel(text)
        label.setWordWrap(True)
        if selectable:
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        label.setStyleSheet(
            "color: {}; font-size: 11px; background: transparent;".format(
                theme.color("TEXT_3")))
        return label

    def _build_general_page(self):
        """配置目录页：只读展示生效路径 + 修改方法。"""
        page, lay = self._new_page()

        if constants.settings_env_override():
            origin = "（由 HOUTOOLS_SETTINGS_DIR 指定）"
        else:
            origin = "（默认位置）"
        dir_label = QLabel("{} {}".format(constants.SETTINGS_DIR, origin))
        dir_label.setWordWrap(True)
        # 文本可选中复制（排障时直接粘路径）
        dir_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        dir_label.setStyleSheet(
            "color: {}; background: transparent;".format(theme.color("TEXT_2")))
        self._dir_label = dir_label  # smoke test 断言生效路径展示
        lay.addWidget(dir_label)
        lay.addWidget(self._hint_label(
            "修改方法：编辑 HouTools.json 包清单，把 env 里的 "
            "HOUTOOLS_SETTINGS_DIR 改为目标目录的绝对路径（默认值为 "
            "$HOUDINI_USER_PREF_DIR/../HouTools/settings），重启 Houdini "
            "后生效。"))
        lay.addStretch(1)
        return page

    def _build_hotkeys_page(self):
        """快捷键页：ASSIGNABLE 登记表驱动，每条一行。"""
        from houtools.core import hotkeys

        page, lay = self._new_page()
        self._rows = {}  # name -> QKeySequenceEdit（smoke test 断言登记齐全）
        for name, (display, _ctx, _symbol, _default) in \
                hotkeys.ASSIGNABLE.items():
            row = QHBoxLayout()
            label = QLabel(display)
            label.setStyleSheet(
                "color: {}; background: transparent;".format(
                    theme.color("TEXT_2")))
            row.addWidget(label)
            editor = QKeySequenceEdit(hotkeys.hotkey_current_key(name))
            editor.setMinimumHeight(28)
            row.addWidget(editor, 1)
            apply_btn = QPushButton("应用")
            apply_btn.setProperty("htRole", "primary")
            apply_btn.clicked.connect(
                lambda checked=False, n=name: self._on_apply(n))
            row.addWidget(apply_btn)
            reset_btn = QPushButton("恢复默认")
            reset_btn.setProperty("htRole", "ghost")
            reset_btn.clicked.connect(
                lambda checked=False, n=name: self._on_reset(n))
            row.addWidget(reset_btn)
            lay.addLayout(row)
            self._rows[name] = editor

        lay.addWidget(self._hint_label(
            "捕获按键后点「应用」立即生效并持久化；「恢复默认」清除自定义键位。"))
        lay.addStretch(1)
        return page

    def _build_automation_page(self):
        """Automation 应用级设置页：DW 路径 + 跨应用版本列表。"""
        page, lay = self._new_page()

        lay.addWidget(self._hint_label(
            "打开DW 软件路径与跨应用执行版本都保存在 {}；"
            "改完重开或刷新 Automation 面板即生效，不必重启 Houdini。"
            .format(aps.config_path()), selectable=True))

        # dw_exe_path：输入框 + 系统对话框浏览 + 保存（只走 QFileDialog，
        # 不用 hou.ui.selectFile，避免点关闭后又弹第二次的 bug）
        dw_row = QHBoxLayout()
        dw_row.setSpacing(6)
        dw_row.addWidget(self._sub_label("打开DW 软件路径"))
        self._dw_path_le = QLineEdit()
        self._dw_path_le.setObjectName("dwExePath")
        self._dw_path_le.setPlaceholderText("deadlineworker.exe 绝对路径")
        self._dw_path_le.setText(aps.get_dw_exe_path())
        dw_browse = QPushButton("浏览…")
        dw_browse.setObjectName("dwBrowseBtn")
        dw_browse.clicked.connect(self._on_browse_dw)
        dw_save = QPushButton("保存")
        dw_save.setObjectName("dwSaveBtn")
        dw_save.setProperty("htRole", "primary")
        dw_save.clicked.connect(self._on_save_dw)
        dw_row.addWidget(self._dw_path_le, 1)
        dw_row.addWidget(dw_browse)
        dw_row.addWidget(dw_save)
        lay.addLayout(dw_row)

        lay.addWidget(self._sub_label("跨应用执行版本"))
        self._apps_table = QTableWidget(0, 2)
        self._apps_table.setObjectName("appsTable")
        self._apps_table.setHorizontalHeaderLabels(
            ["版本标识 (id)", "可执行文件 (exe)"])
        self._apps_table.horizontalHeader().setStretchLastSection(True)
        self._apps_table.setColumnWidth(0, 170)
        self._apps_table.verticalHeader().setVisible(False)
        self._apps_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._apps_table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self._apps_table.setMinimumHeight(150)
        lay.addWidget(self._apps_table, 1)
        self._load_apps_table()

        apps_btns = QHBoxLayout()
        apps_btns.setSpacing(6)
        for text, slot, role in (
            ("添加", self._on_add_app, None),
            ("删除", self._on_del_app, None),
            ("浏览…", self._on_browse_app, None),
            ("保存", self._on_save_apps, "primary"),
            ("恢复默认", self._on_reset_apps, "ghost"),
        ):
            btn = QPushButton(text)
            if role:
                btn.setProperty("htRole", role)
            btn.clicked.connect(slot)
            apps_btns.addWidget(btn)
        apps_btns.addStretch()
        lay.addLayout(apps_btns)
        return page

    def _build_appearance_page(self):
        """外观页：方案 C——预设 chips + 2×2 分组色卡 + 右侧窄预览。"""
        return _AppearancePage(self._set_hint)

    # ── 反馈与快捷键 ─────────────────────────────────────────

    def _set_hint(self, text, error=False):
        color = theme.color("ERROR_TEXT") if error else theme.color("TEXT_3")
        self._hint.setText(text)
        self._hint.setStyleSheet(
            "color: {}; font-size: 11px; background: transparent;".format(
                color))

    def _on_apply(self, name):
        from houtools.core import hotkeys

        key = self._rows[name].keySequence().toString()
        if not key:
            self._set_hint("未捕获到按键。要清除自定义键位请点「恢复默认」。")
            return
        if not hotkeys.hotkey_apply_key(name, key):
            self._set_hint("应用失败：Houdini 拒绝了该键位，或配置目录"
                           "不可写（原因见控制台日志）。", error=True)
            logger.warning("键位应用失败: %s", key)
            return
        display = hotkeys.ASSIGNABLE[name][0]
        logger.info("%s 快捷键已设为: %s", display, key)
        status("{} 快捷键已设为:{}".format(display, key),
               severity="success")
        self._set_hint("已应用:{} → {}".format(display, key))

    def _on_reset(self, name):
        from houtools.core import hotkeys
        from houtools.ui.dialogs import question

        display, _ctx, _sym, default_key = hotkeys.ASSIGNABLE[name]
        if not question(self, "恢复默认",
                        "清除 {} 的自定义键位、恢复默认（{}）？".format(
                            display, default_key)):
            return
        if not hotkeys.hotkey_reset_default(name):
            self._set_hint("恢复失败：Houdini 拒绝了默认键位，或配置目录"
                           "不可写（原因见控制台日志）。", error=True)
            return
        self._rows[name].setKeySequence(QKeySequence(default_key))
        logger.info("%s 自定义键位已清除", display)
        status("{} 快捷键已恢复默认:{}".format(display, default_key),
               severity="success")
        self._set_hint("已恢复默认:{} → {}".format(display, default_key))

    # ── dw_exe_path（打开DW 软件路径） ─────────────────────────

    def _on_browse_dw(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Deadline Worker 可执行文件", "",
            "可执行文件 (*.exe);;所有文件 (*)")
        if path:
            self._dw_path_le.setText(os.path.normpath(path))
            self._set_hint("已选择路径，点「保存」写入配置文件。")

    def _on_save_dw(self):
        if not aps.set_dw_exe_path(self._dw_path_le.text().strip()):
            self._set_hint("保存失败：配置文件不可写（原因见控制台日志）。",
                           error=True)
            return
        # 空值会被统一层回落成出厂默认，回填让用户看到实际生效值
        self._dw_path_le.setText(aps.get_dw_exe_path())
        status("打开DW 软件路径已保存", severity="success")
        self._set_hint("已保存；重开或刷新 Automation 面板后生效。")

    # ── 跨应用执行版本列表 ────────────────────────────────────

    def _load_apps_table(self):
        """从应用级配置的 apps 键重载表格（缺失时按出厂默认补建）。"""
        self._apps_table.setRowCount(0)
        for row, app in enumerate(ext.load_apps()):
            self._apps_table.insertRow(row)
            self._apps_table.setItem(row, 0, QTableWidgetItem(app["id"]))
            self._apps_table.setItem(row, 1, QTableWidgetItem(app["exe"]))

    def _apps_from_table(self):
        """收集表格内容 → (apps, errors)。空行跳过；id/exe 缺一、id 重复报错。"""
        apps, errors, seen = [], [], set()
        for row in range(self._apps_table.rowCount()):
            id_item = self._apps_table.item(row, 0)
            exe_item = self._apps_table.item(row, 1)
            app_id = (id_item.text() if id_item else "").strip()
            exe = (exe_item.text() if exe_item else "").strip()
            if not app_id and not exe:
                continue
            if not app_id or not exe:
                errors.append("第 {} 行 id / exe 都要填".format(row + 1))
                continue
            if app_id in seen:
                errors.append("版本标识重复: {}".format(app_id))
                continue
            seen.add(app_id)
            apps.append({"id": app_id, "exe": exe})
        return apps, errors

    def _on_add_app(self):
        row = self._apps_table.rowCount()
        self._apps_table.insertRow(row)
        self._apps_table.setItem(row, 0, QTableWidgetItem(""))
        self._apps_table.setItem(row, 1, QTableWidgetItem(""))
        self._apps_table.selectRow(row)
        self._apps_table.editItem(self._apps_table.item(row, 0))
        self._set_hint("已添加一行，填写 id 与 exe 后点「保存」。")

    def _on_del_app(self):
        rows = sorted({idx.row()
                       for idx in self._apps_table.selectedIndexes()},
                      reverse=True)
        if not rows:
            self._set_hint("先选中要删除的行。")
            return
        for row in rows:
            self._apps_table.removeRow(row)
        self._set_hint(
            "已删除 {} 行，点「保存」才会写入配置文件。".format(len(rows)))

    def _on_browse_app(self):
        row = self._apps_table.currentRow()
        if row < 0:
            self._set_hint("先选中一行再点「浏览」。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Houdini 可执行文件", "",
            "可执行文件 (*.exe);;所有文件 (*)")
        if path:
            self._apps_table.setItem(
                row, 1, QTableWidgetItem(os.path.normpath(path)))
            self._set_hint(
                "已设置第 {} 行的 exe，点「保存」生效。".format(row + 1))

    def _on_save_apps(self):
        apps, errors = self._apps_from_table()
        if errors:
            self._set_hint("；".join(errors[:3]), error=True)
            return
        if not ext.save_apps(apps):
            self._set_hint(
                "保存失败：配置文件不可写（原因见控制台日志）。", error=True)
            return
        status("跨应用执行版本已保存", severity="success")
        self._set_hint(
            "已保存 {} 个版本；重开或刷新 Automation 面板后下拉更新。"
            .format(len(apps)))

    def _on_reset_apps(self):
        from houtools.ui.dialogs import question

        if not question(self, "恢复默认",
                        "清除自定义版本，恢复 H21 / H22 两条出厂默认？"):
            return
        if not ext.reset_apps():
            self._set_hint("恢复失败：配置文件不可写。", error=True)
            return
        self._load_apps_table()
        self._set_hint("已恢复出厂默认。")


# ---------------------------------------------------------------------------
# 外观页（方案 C · 下拉即选即生效版）
# ---------------------------------------------------------------------------
# 交互（2026-12 用户拍板）：主题下拉框点选**立即**全窗口生效并落盘；
# 色卡编辑落在「自定义」草稿项（自动切换 + 即时生效），可「取名保存」
# 为命名主题（appearance.json user_themes，可删除）。页面 chrome 与
# 预览 mock 全部跟随当前生效值（theme.TOKENS）——改动即提交，生效值
# 就是候选值。
#
# 页内 chrome 样式（色卡外框）——qss.render 语义，构造与每次生效后用
# _restyle_chrome 重渲；CSS 花括号单层原样。
_PAGE_QSS = """
QFrame#htAppearanceCard {
    background-color: {INK_900};
    border: 1px solid {LINE};
    border-radius: 8px;
}
"""

# 预览 mock 专表（qss.render 语义，经 qss.render_with 用生效 token 填充）
_PREVIEW_QSS = """
QFrame#htPreviewWin {
    background-color: {INK_950};
    border: 1px solid {LINE};
    border-radius: 6px;
}
QFrame#htPreviewTitle {
    background-color: {INK_900};
    border: none;
    border-bottom: 1px solid {LINE};
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
}
QLabel#htPreviewTitleText { color: {TEXT_2}; font-size: 10px; background: transparent; }
QLabel#htPreviewPill {
    background-color: {ACCENT_FILL};
    color: {ON_ACCENT};
    border-radius: 8px;
    padding: 1px 10px;
    font-size: 9px;
    font-weight: 600;
}
QLineEdit#htPreviewInput {
    background-color: {FIELD};
    color: {TEXT_3};
    border: 1px solid {LINE};
    border-radius: 3px;
    padding: 2px 6px;
    font-size: 10px;
}
QListWidget#htPreviewList {
    background-color: {FIELD};
    color: {TEXT_2};
    border: 1px solid {LINE};
    border-radius: 3px;
    outline: 0;
    font-size: 10px;
}
QListWidget#htPreviewList::item { padding: 2px 4px; }
QListWidget#htPreviewList::item:selected {
    background-color: {ACCENT_SOFT};
    color: {TEXT};
}
QPushButton#htPreviewBtn {
    background-color: {INK_850};
    color: {TEXT_2};
    border: 1px solid {LINE};
    border-radius: 3px;
    padding: 0 10px;
    min-height: 20px;
    max-height: 20px;
    font-size: 10px;
}
QPushButton#htPreviewBtn[htRole="primary"] {
    background-color: {ACCENT_FILL};
    color: {ON_ACCENT};
    border: 1px solid transparent;
    font-weight: 600;
}
QPushButton#htPreviewBtn[htRole="ghost"] {
    background: transparent;
    border: none;
    color: {TEXT_2};
}
QProgressBar#htPreviewBar {
    background-color: {FIELD};
    border: 1px solid {LINE};
    border-radius: 3px;
    text-align: center;
    color: {TEXT_2};
    min-height: 12px;
    max-height: 12px;
    font-size: 8px;
}
QProgressBar#htPreviewBar::chunk {
    background-color: {INFO};
    border-radius: 2px;
}
QFrame#htPreviewToast {
    background-color: {INK_850};
    border: 1px solid {INFO};
    border-left: 4px solid {INFO};
    border-radius: 4px;
}
QLabel#htPreviewToastText { color: {TEXT}; font-size: 10px; background: transparent; }
QLabel#htPreviewStatus { color: {TEXT_3}; font-size: 9px; background: transparent; }
"""


class _PreviewMock(QFrame):
    """迷你工具窗口 mock：当前生效 token 的 QSS 直渲（qss.render_with）。

    结构对照真实工具窗口的最小可辨识子集：标题栏+主操作胶囊 / 输入框 /
    列表（首行选中）/ 主·次·幽灵按钮 / 进度条 / Toast / 状态行。
    只做展示，不接业务信号。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("htPreviewWin")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedSize(196, 232)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(5)

        title = QFrame()
        title.setObjectName("htPreviewTitle")
        tlay = QHBoxLayout(title)
        tlay.setContentsMargins(8, 3, 6, 3)
        tlay.setSpacing(4)
        tlabel = QLabel("工具窗口")
        tlabel.setObjectName("htPreviewTitleText")
        pill = QLabel("主操作")
        pill.setObjectName("htPreviewPill")
        pill.setAlignment(Qt.AlignCenter)
        tlay.addWidget(tlabel)
        tlay.addStretch(1)
        tlay.addWidget(pill)
        root.addWidget(title)

        body = QVBoxLayout()
        body.setContentsMargins(8, 0, 8, 8)
        body.setSpacing(5)

        self._input = QLineEdit()
        self._input.setObjectName("htPreviewInput")
        self._input.setPlaceholderText("输入框…")
        self._input.setFixedHeight(20)
        body.addWidget(self._input)

        self._list = QListWidget()
        self._list.setObjectName("htPreviewList")
        self._list.setFixedHeight(58)
        for text in ("列表项 · 选中", "列表项", "列表项"):
            self._list.addItem(QListWidgetItem(text))
        self._list.setCurrentRow(0)
        body.addWidget(self._list)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)
        confirm = QPushButton("确认")
        confirm.setObjectName("htPreviewBtn")
        confirm.setProperty("htRole", "primary")   # 先设属性再刷样式
        cancel = QPushButton("取消")
        cancel.setObjectName("htPreviewBtn")
        ghost = QPushButton("跳过")
        ghost.setObjectName("htPreviewBtn")
        ghost.setProperty("htRole", "ghost")
        for btn in (confirm, cancel, ghost):
            btn_row.addWidget(btn)
        btn_row.addStretch(1)
        body.addLayout(btn_row)

        self._bar = QProgressBar()
        self._bar.setObjectName("htPreviewBar")
        self._bar.setValue(65)
        self._bar.setFixedHeight(12)
        body.addWidget(self._bar)

        toast = QFrame()
        toast.setObjectName("htPreviewToast")
        toast.setFixedHeight(22)
        hlay = QHBoxLayout(toast)
        hlay.setContentsMargins(10, 1, 6, 1)
        toast_text = QLabel("保存成功")
        toast_text.setObjectName("htPreviewToastText")
        hlay.addWidget(toast_text)
        hlay.addStretch(1)
        body.addWidget(toast)

        status_lbl = QLabel("状态行 · 提示文字")
        status_lbl.setObjectName("htPreviewStatus")
        body.addWidget(status_lbl)

        root.addLayout(body, 1)

    def refresh(self, tokens):
        """按生效 token 重渲整只 mock（QSS + palette 双保险）。"""
        from houtools.ui.components import apply_window_palette
        apply_window_palette(self, tokens)
        self.setStyleSheet(qss.render_with(tokens, _PREVIEW_QSS))


class _AppearancePage(QWidget):
    """外观页：主题下拉即选即生效 + 分组色卡 + 右侧窄预览。

    取色对话框照 ``recipelib/browser.py::_pick_color`` 移植（非原生
    QColorDialog，中文按钮 + 内部英文本地化，含屏幕取色）；「恢复默认」
    语义 = 清除该 token 的自定义覆盖（回到所在主题的原值）。
    """

    PREVIEW_W = 208

    def __init__(self, hint_cb, parent=None):
        super().__init__(parent)
        self._hint_cb = hint_cb
        self._active_id = appearance.active_id()
        self._swatches = {}   # token -> (QPushButton, hex QLabel)
        self._token_labels = {
            token: label
            for _group, entries in appearance.EDIT_GROUPS
            for token, label in entries
        }

        self.setMinimumWidth(640)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # ---- 主题下拉行（点选即生效）----
        combo_row = QHBoxLayout()
        combo_row.setSpacing(6)
        combo_row.addWidget(self._label("主题", "TEXT_2", 12))
        self._combo = QComboBox()
        self._combo.setObjectName("htThemeCombo")
        self._combo.setMinimumWidth(150)
        self._reload_combo()
        # activated 只在用户点选时触发（程序化 setCurrentIndex 不触发），
        # 天然区分用户操作与刷新回填
        self._combo.activated.connect(self._on_theme_activated)
        combo_row.addWidget(self._combo)
        combo_row.addStretch(1)
        self._reset_btn = QPushButton("恢复默认")
        self._reset_btn.setProperty("htRole", "ghost")
        self._reset_btn.clicked.connect(self._on_reset_custom)
        combo_row.addWidget(self._reset_btn)
        self._save_btn = QPushButton("取名保存…")
        self._save_btn.clicked.connect(self._on_save_as)
        combo_row.addWidget(self._save_btn)
        self._delete_btn = QPushButton("删除主题")
        self._delete_btn.setProperty("htRole", "danger")
        self._delete_btn.clicked.connect(self._on_delete)
        combo_row.addWidget(self._delete_btn)
        root.addLayout(combo_row)

        # ---- 主体：左 2×2 分组色卡 + 右窄预览 ----
        body = QHBoxLayout()
        body.setSpacing(12)
        cards_grid = QGridLayout()
        cards_grid.setSpacing(10)
        for index, (group, entries) in enumerate(appearance.EDIT_GROUPS):
            cards_grid.addWidget(self._build_group_card(group, entries),
                                 index // 2, index % 2)
        cards_grid.setRowStretch(0, 1)
        cards_grid.setRowStretch(1, 1)
        cards_grid.setColumnStretch(0, 1)
        cards_grid.setColumnStretch(1, 1)
        body.addLayout(cards_grid, 1)
        body.addWidget(self._build_preview_card())
        root.addLayout(body, 1)

        self._restyle_chrome(None)
        self._sync_from_active()

    # ── 构建 ─────────────────────────────────────────────────

    @staticmethod
    def _label(text, token, size, weight=None):
        lbl = QLabel(text)
        style = "color: {}; font-size: {}px; background: transparent;".format(
            theme.color(token), size)
        if weight:
            style += " font-weight: {};".format(weight)
        lbl.setStyleSheet(style)
        return lbl

    def _build_group_card(self, group, entries):
        card = QFrame()
        card.setObjectName("htAppearanceCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(self._label(group, "TEXT", 12, weight=600))
        head.addStretch(1)
        head.addWidget(self._label("{} 色".format(len(entries)), "TEXT_4", 10))
        lay.addLayout(head)
        grid = QGridLayout()
        grid.setSpacing(10)
        for index, (token, label) in enumerate(entries):
            grid.addLayout(self._build_swatch_cell(token, label),
                           index // 3, index % 3)
        lay.addLayout(grid)
        lay.addStretch(1)
        return card

    def _build_swatch_cell(self, token, label):
        cell = QVBoxLayout()
        cell.setSpacing(2)
        swatch = QPushButton()
        swatch.setFixedSize(30, 28)
        swatch.setCursor(Qt.PointingHandCursor)
        swatch.setToolTip("{}（{}）\n点击取色（支持屏幕取色）".format(
            label, token))
        swatch.clicked.connect(
            lambda checked=False, t=token: self._pick_token_color(t))
        name_lbl = self._label(label, "TEXT_2", 9)
        name_lbl.setAlignment(Qt.AlignHCenter)
        hex_lbl = QLabel("")
        hex_lbl.setAlignment(Qt.AlignHCenter)
        hex_lbl.setStyleSheet(
            "color: {}; font-size: 8px; background: transparent;".format(
                theme.color("TEXT_4")))
        cell.addWidget(swatch, 0, Qt.AlignHCenter)
        cell.addWidget(name_lbl)
        cell.addWidget(hex_lbl)
        self._swatches[token] = (swatch, hex_lbl)
        return cell

    def _build_preview_card(self):
        card = QFrame()
        card.setObjectName("htAppearanceCard")
        card.setFixedWidth(self.PREVIEW_W)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(self._label("实时预览", "TEXT", 12, weight=600))
        head.addStretch(1)
        head.addWidget(self._label("即时生效", "TEXT_4", 9))
        lay.addLayout(head)
        self._mock = _PreviewMock()
        lay.addWidget(self._mock, 0, Qt.AlignHCenter)
        self._badge = QLabel("")
        lay.addWidget(self._badge)
        note = self._label("改动立即应用到全部窗口；\n取名保存见上方按钮。",
                           "TEXT_3", 9)
        note.setWordWrap(True)
        lay.addWidget(note)
        lay.addStretch(1)
        return card

    # ── 主题切换（下拉即选即生效）────────────────────────────

    def _reload_combo(self, select=None):
        """按 appearance.list_themes 重建下拉项（id 存 userData）。"""
        current = select or self._active_id
        index = 0
        self._combo.blockSignals(True)
        self._combo.clear()
        for i, (tid, name) in enumerate(appearance.list_themes()):
            self._combo.addItem(name, tid)
            if tid == current:
                index = i
        self._combo.setCurrentIndex(index)
        self._combo.blockSignals(False)

    def _on_theme_activated(self, index):
        tid = self._combo.itemData(index)
        if not tid or tid == self._active_id:
            return
        appearance.apply_theme(tid)
        self._active_id = tid
        self._reload_combo(select=tid)   # 程序化触发时 index 未必已同步
        self._sync_from_active()
        name = appearance.theme_name(tid)
        status("主题已切换:{}".format(name), severity="success")
        self._hint_cb("主题「{}」已应用并保存。".format(name))

    def _update_side_buttons(self):
        config = appearance.load_config()
        is_custom = self._active_id == appearance.CUSTOM_ID
        is_user = any(e["id"] == self._active_id
                      for e in config["user_themes"])
        has_overrides = is_custom and bool(config["custom"]["overrides"])
        self._reset_btn.setVisible(is_custom)
        self._reset_btn.setEnabled(has_overrides)
        self._save_btn.setVisible(is_custom and has_overrides)
        self._delete_btn.setVisible(is_user)

    # ── 色卡编辑（落「自定义」草稿，即时生效）──────────────────

    def _pick_token_color(self, token):
        config = appearance.load_config()
        if self._active_id == appearance.CUSTOM_ID:
            base_id = config["custom"]["base"]
            overrides = dict(config["custom"]["overrides"])
        else:
            base_id = self._active_id
            overrides = {}
        # 「恢复默认」的对照值 = 所在主题（base 链）里该 token 的原值
        default = appearance.resolve_tokens(base_id, config)[token]
        color, cleared = self._pick_color(
            "自定义颜色 - {}".format(self._token_labels[token]),
            theme.TOKENS[token], default)
        if color is None:
            return
        if cleared:
            overrides.pop(token, None)
        else:
            overrides[token] = color
        tokens = self._apply_overrides(base_id, overrides)
        if cleared:
            status("{} 已恢复所在主题原值".format(
                self._token_labels[token]), severity="success")
        else:
            status("{} 已应用:{}".format(self._token_labels[token], color),
                   severity="success")

    def _apply_overrides(self, base_id, overrides):
        """写入自定义草稿并切到「自定义」（取色确认与测试共用的落点）。

        对比度未达标时只提示不拦截——即选即生效模型下用户自由优先，
        角标与反馈行给出具体不达标配对。
        """
        tokens = appearance.set_custom(base_id, overrides)
        self._active_id = appearance.CUSTOM_ID
        self._reload_combo()
        self._sync_from_active()
        self._warn_contrast(tokens)
        return tokens

    def _warn_contrast(self, tokens):
        failures = appearance.contrast_report(tokens)
        if not failures:
            return
        detail = "；".join(
            "{} {:.2f}<{}".format(label, ratio, minimum)
            for label, _fg, _bg, ratio, minimum in failures[:3])
        more = "…共 {} 项".format(len(failures)) \
            if len(failures) > 3 else ""
        self._hint_cb("已应用，但对比度未达标（{}{}）；界面可读性可能受损。"
                      .format(detail, more), error=True)

    # ── 同步 ─────────────────────────────────────────────────

    def _sync_from_active(self):
        """生效值（theme.TOKENS）→ 色块/色值/预览/角标/chrome 全量刷新。"""
        tokens = theme.TOKENS
        overridden = set()
        if self._active_id == appearance.CUSTOM_ID:
            overridden = set(appearance.load_config()
                             ["custom"]["overrides"])
        for token, (swatch, hex_lbl) in self._swatches.items():
            value = tokens[token]
            is_overridden = token in overridden
            swatch.setStyleSheet(
                "QPushButton {{ background: {}; border: {}px solid {}; "
                "border-radius: 4px; min-height: 28px; max-height: 28px; "
                "padding: 0; }}".format(
                    value, 2 if is_overridden else 1,
                    theme.color("ACCENT") if is_overridden
                    else theme.color("LINE_STRONG")))
            hex_lbl.setText(value)
        self._mock.refresh(tokens)
        self._set_badge(appearance.contrast_report(tokens))
        self._restyle_chrome(None)
        self._update_side_buttons()

    def _restyle_chrome(self, tokens):
        """页内 chrome（色卡外框）按 token 表重渲（None = 生效值）。"""
        src = theme.TOKENS if tokens is None else tokens
        style = qss.render_with(src, _PAGE_QSS)
        for card in self.findChildren(QFrame, "htAppearanceCard"):
            card.setStyleSheet(style)

    def _set_badge(self, failures):
        if failures:
            self._badge.setText("▲ 对比度 {} 项未达标".format(len(failures)))
            role = "error"
        else:
            self._badge.setText("● 对比度校验全部通过")
            role = "success"
        self._badge.setProperty("htTextRole", role)
        style = self._badge.style()
        style.unpolish(self._badge)
        style.polish(self._badge)

    # ── 取色 ─────────────────────────────────────────────────

    def _pick_color(self, title, current, default):
        """非原生取色对话框（照 recipelib/browser.py::_pick_color 移植）。

        「恢复默认」= 清除该 token 的自定义：点击后预览色切到默认色并
        置清除标志，用户点「确认」才生效；期间再选其他颜色自动撤销标志。
        返回 (color|None, cleared)：取消 = (None, False)。
        """
        dlg = QColorDialog(QColor(current), self)
        dlg.setWindowTitle(title)
        dlg.setOption(QColorDialog.DontUseNativeDialog, True)
        localize_buttons(dlg)
        localize_color_dialog(dlg)   # Pick Screen Color 等内部英文 → 中文
        state = {"clear": False}

        def _on_changed(color):
            if state["clear"] and color.name().lower() != default.lower():
                state["clear"] = False   # 用户又选了其他颜色

        def _reset_default():
            state["clear"] = True
            dlg.setCurrentColor(QColor(default))   # 视觉提示：默认色

        # QColorDialog 没有 QMessageBox 式 addButton：往内部按钮条插按钮
        bbox = dlg.findChild(QDialogButtonBox)
        reset_btn = QPushButton("恢复默认")
        if bbox is not None:
            bbox.addButton(reset_btn, QDialogButtonBox.ActionRole)
            reset_btn.clicked.connect(_reset_default)
            dlg.currentColorChanged.connect(_on_changed)
        accepted = dlg.exec_() == QDialog.Accepted
        dlg.deleteLater()   # exec_ 的模态框用完即释放，防积存
        if not accepted:
            return None, False
        return dlg.currentColor().name(), state["clear"]

    # ── 命名保存 / 删除 / 恢复默认 ────────────────────────────

    def _prompt_theme_name(self):
        """取名弹窗（实例化对话框 + localize_buttons，标准 Save→确认）。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("保存自定义主题")
        lay = QVBoxLayout(dlg)
        lay.setSpacing(10)
        lay.addWidget(self._label("为当前自定义配色取一个名字：", "TEXT_2", 12))
        edit = QLineEdit()
        edit.setPlaceholderText("例如：暗橙工作台")
        lay.addWidget(edit)
        bbox = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bbox.accepted.connect(dlg.accept)
        bbox.rejected.connect(dlg.reject)
        lay.addWidget(bbox)
        localize_buttons(dlg)
        dlg.setStyleSheet(build_style_sheet())
        tool_fonts.apply(dlg)
        edit.setFocus()
        if dlg.exec_() != QDialog.Accepted:
            return None
        return edit.text().strip()

    def _on_save_as(self):
        name = self._prompt_theme_name()
        if not name:
            return
        _tokens, entry = appearance.save_custom_as(name)
        self._active_id = entry["id"]
        self._reload_combo()
        self._sync_from_active()
        status("自定义配色已保存为主题:{}".format(name), severity="success")
        self._hint_cb("已保存为主题「{}」，可随时从下拉框切回。".format(name))

    def _on_delete(self):
        from houtools.ui.dialogs import question

        name = appearance.theme_name(self._active_id)
        if not question(self, "删除主题",
                        "删除主题「{}」？该操作不可撤销。".format(name)):
            return
        self._active_id = appearance.delete_theme(self._active_id)
        self._reload_combo()
        self._sync_from_active()
        self._hint_cb("已删除主题「{}」。".format(name))

    def _on_reset_custom(self):
        config = appearance.load_config()
        base_name = appearance.theme_name(config["custom"]["base"])
        appearance.reset_custom()
        self._sync_from_active()
        self._hint_cb("自定义已恢复默认（基于「{}」）。".format(base_name))

def create_page_widget(parent=None):
    """创建嵌入形态页面（HouTools Home 控制台路由入口）。

    与独立窗口共用同一个类：embedded=True 剥离窗口壳（无窗口标志/
    关闭按钮盒），页面实例与窗口实例互不登记、状态不互通（双入口
    并存，2026-11 用户拍板）。
    """
    return _HouToolsSettingsDialog(parent, embedded=True)
