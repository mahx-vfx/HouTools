"""HouTools Settings 设置窗口。

主菜单 HouTools -> HouTools Settings 打开（window_manager 单例）。
**统一「保存才生效」闸门（2026-12 用户拍板）**：所有页面的修改先暂存，
点底部「保存」才写入配置并生效；「重置」只回退当前选中页面的修改
（按钮悬停有文字提示）。各页实现 has_changes/apply/reset 页面协议。
布局照 ``recipelib/browser.py::_SettingsDialog``：**左分类列表 +
右内容页**（ShareX 式），四类：

- 配置目录：只读展示当前生效的 settings 目录与修改方法（HouTools.json
  包清单 env 条目 HOUTOOLS_SETTINGS_DIR，改后重启 Houdini 生效；
  constants.settings_env_override 判定是否处于显式覆盖态）；
- 快捷键：可改键捕获式设置（按 houtools.core.hotkeys.ASSIGNABLE 登记
  表渲染，每条一行：名称 + 捕获框（暂存，底部「保存」统一生效）；自定义键位持久化
  settings/hotkeys.json，uiready 每次启动应用）；
- Automation：同一个 ``Automation_Config.json`` 里的 ``dw_exe_path``
  （打开DW 软件路径，输入框 + 浏览 + 保存）与 ``apps``（跨应用执行版本
  列表，QTableWidget 两列增删改）都在此可视化编辑；两者共用
  ``automation.app_settings`` 的 JsonStore，脏键合并 + 跨进程互斥，
  两个保存入口不会互相覆盖。路径存在性检测与 Automation 面板同一套
  规则（2026-12 用户拍板）：DW 输入框与表格里的 exe 不存在时红框
  （表格单元格由 ``InvalidCellDelegate`` 自绘红框），只提示、不阻止
  保存；id/exe 缺一、id 重复照旧阻止保存，红框标在出错的格子上；
- 外观（见 ``_AppearancePage``）：主题下拉（内置「墨青橙」/「曜黑橙」
  + 用户命名主题 + 「自定义」草稿项）+ 分组色卡取色 + 右侧 Home 主页
  布局静态预览——全部走暂存候选，点「保存」才提交生效；「保存主题」
  「删除主题」是显式单用途命令，仍立即执行。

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
    QProgressBar, QComboBox, QSizePolicy,
)

from houtools.automation import app_settings as aps
from houtools.automation import external_run as ext
from houtools.core import constants
from houtools.core.log import get_logger
from houtools.dev import status
from houtools.ui import appearance, fonts as tool_fonts, qss, theme
from houtools.ui.components import (
    apply_window_surface, set_field_invalid, InvalidCellDelegate,
)
from houtools.ui.dialogs import localize_buttons, localize_color_dialog

logger = get_logger("tools.houtools_settings")

TOOL_ID = "houtools_settings"


# 左侧分类列表：加大行高与字号（2026-12 用户反馈默认项太小、栏内
# 空余太多）；qss.render 语义（CSS 花括号原样）
# 侧栏条目 padding 的 Qt 坑（像素探针实证）：::item 的 padding 只在
# 显式设置了 background 时才参与盒子模型——基础表给普通态只设了
# color、无背景，padding 被整块忽略（文字 x=3），而选中态因带
# ACCENT_SOFT 背景生效（x=19）→ 点选瞬间文字跳 16px。修复 = 普通态
# 显式 background-color: transparent，两个状态 padding 完全一致。
# 选中效果与主页侧边栏一致（2026-12 用户拍板）：ACCENT 3px 左条 +
# ACCENT_SOFT 底 + 文字提亮。左条在两个状态都用同宽边框占位（普通态
# 透明）——padding 相应减 3px，保证选中前后文字零位移（Qt ::item
# padding 只在有 background 时生效，见上）。
_CATS_QSS = """
QListWidget#settingsCats::item {
    background-color: transparent;
    border-left: 3px solid transparent;
    padding: 11px 8px 11px 13px;
    font-size: 13px;
}
QListWidget#settingsCats::item:selected {
    background-color: {ACCENT_SOFT};
    border-left: 3px solid {ACCENT};
    color: {TEXT};
    padding: 11px 8px 11px 13px;
    font-size: 13px;
}
"""


def build_style_sheet():
    """重建设置窗口 QSS（appearance.refresh_windows 主题重刷回放入口）。

    末段是 Automation 页 DW 路径输入框的字段级红框片段（表格单元格的
    红框由委托自绘，不走 QSS）。
    """
    return qss.dialog_qss(qss.table_qss() + qss.render(_CATS_QSS)
                          + qss.field_invalid_qss("dwExePath"))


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
            self.setMinimumWidth(980)
            # 上限 1280×760：外观页内容按此区间设计，再大只会产生大片
            # 空白（2026-12 用户反馈拉大后留白丑）
            self.setMaximumSize(1280, 760)
            self.resize(980, 600)
        self.setStyleSheet(build_style_sheet())

        # Automation 页路径检测的簿记（建页前初始化：建页会触发评估）：
        # DW 输入框检测结果 (文本, 是否存在)；表格评估的重入护栏
        self._dw_check = None
        self._apps_validation_guard = False

        # ---- 左侧分类列表 + 右内容页（照 recipelib._SettingsDialog） ----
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
        # 外观页留实例引用：全局保存/重置闸门要调它的页面协议
        self._appearance_page = self._build_appearance_page()
        self.stack.addWidget(self._appearance_page)
        self.cats.currentRowChanged.connect(self.stack.setCurrentIndex)
        # 切到 Automation 页 = 强制重测路径（软件可能在外部装好/删掉）
        self.cats.currentRowChanged.connect(self._on_cat_changed)

        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self.cats)
        body.addWidget(self.stack, 1)

        # 全局反馈行：所有页共用，切分类时仍看得到最近一次操作结果
        self._hint = QLabel(
            "修改后点「保存」写入并生效；「重置」把当前页恢复为"
            "出厂默认（悬停按钮查看说明）。")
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

        # 全局「保存 / 重置」条（2026-12 用户拍板：保存才生效；重置只
        # 回退当前页）——悬停 tooltip 说明规则
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self._save_btn = QPushButton("保存")
        self._save_btn.setProperty("htRole", "primary")
        self._save_btn.setToolTip(
            "保存所有页面的修改并生效\n（快捷键 / Automation / 外观主题）；"
            "未保存的修改不会写入配置。")
        self._save_btn.clicked.connect(self._on_save_all)
        bottom.addWidget(self._save_btn)
        self._page_reset_btn = QPushButton("重置")
        self._page_reset_btn.setToolTip(
            "把当前选中页面恢复为出厂默认（仍需点「保存」才生效），\n"
            "未保存的修改一并丢弃；其他页面不受影响。")
        self._page_reset_btn.clicked.connect(self._on_reset_page)
        bottom.addWidget(self._page_reset_btn)
        bottom.addStretch(1)
        if not self._embedded:
            bbox = QDialogButtonBox(QDialogButtonBox.Close)
            # QWidget 没有 reject：关闭按钮直接关窗口
            bbox.rejected.connect(self.close)
            bottom.addWidget(bbox)
        lay.addLayout(bottom)
        if not self._embedded:
            localize_buttons(self)   # Close → 关闭
        self.cats.setCurrentRow(0)
        tool_fonts.apply(self)   # 工具统一字体（子树继承 + ChildAdded 兜底）

    def closeEvent(self, event):
        """关窗即丢弃未保存的暂存（窗口单例关闭=隐藏，重开复用同一
        实例——不重置的话暂存候选与 hint 会跨开关残留；已保存配置与
        磁盘不受影响）。"""
        self._discard_staging()
        super().closeEvent(event)

    def showEvent(self, event):
        # 窗口是「关闭=隐藏」的单例：重新可见时重测路径（软件可能在外部
        # 装好/删掉）。只在停着 Automation 页时做——别的页没有要检测的路径
        super().showEvent(event)
        stack = getattr(self, "stack", None)
        if stack is not None and stack.currentIndex() == 2:
            self._validate_automation(force=True)

    def _discard_staging(self):
        """三页暂存全部回退到上次保存的状态 + hint 复位。"""
        from houtools.core import hotkeys

        for name, editor in self._rows.items():
            editor.setKeySequence(QKeySequence(
                hotkeys.hotkey_current_key(name)))
        self._dw_path_le.setText(aps.get_dw_exe_path())
        self._load_apps_table()   # itemChanged → 表格重新评估
        self._validate_dw_path()  # setText 不发 editingFinished，显式评估
        self._appearance_page.revert()
        self._hint.setText(
            "修改后点「保存」写入并生效；「重置」把当前页恢复为"
            "出厂默认（悬停按钮查看说明）。")
        self._hint.setStyleSheet(
            "color: {}; font-size: 11px; background: transparent;".format(
                theme.color("TEXT_3")))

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
            lay.addLayout(row)
            self._rows[name] = editor

        lay.addWidget(self._hint_label(
            "捕获按键后点底部「保存」生效并持久化；清空捕获框 = 恢复该键默认；"
            "「重置」恢复全部出厂键位。"))
        lay.addStretch(1)
        return page

    def _build_automation_page(self):
        """Automation 应用级设置页：DW 路径 + 跨应用版本列表。"""
        page, lay = self._new_page()

        lay.addWidget(self._hint_label(
            "打开DW 软件路径与跨应用执行版本都保存在 {}；路径不存在时对应"
            "输入框 / 单元格显示红框（只提示，不阻止保存）。改完点底部"
            "「保存」写入，Automation 面板上的红框即时刷新、版本下拉的"
            "选项列表重开面板后生效；「重置」恢复出厂版本列表。"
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
        # 回车 / 失焦且内容变过 → 立即检测（不逐键：见 _validate_automation）
        self._dw_path_le.editingFinished.connect(self._on_dw_path_settled)
        dw_row.addWidget(self._dw_path_le, 1)
        dw_row.addWidget(dw_browse)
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
        # 出错单元格的红框由委托自绘（标记在条目数据 INVALID_ROLE）
        self._apps_table.setItemDelegate(InvalidCellDelegate(self._apps_table))
        lay.addWidget(self._apps_table, 1)
        self._load_apps_table()
        # itemChanged = 编辑提交 / 增删 / 浏览回填（提交才发，不是逐键）
        # → 重新评估。接在初次装载之后：装载期不评估，切到本页时统一强制测
        self._apps_table.itemChanged.connect(self._on_apps_item_changed)

        apps_btns = QHBoxLayout()
        apps_btns.setSpacing(6)
        for text, slot, role in (
            ("添加", self._on_add_app, None),
            ("删除", self._on_del_app, None),
            ("浏览…", self._on_browse_app, None),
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
        """外观页：主题下拉 + 分组色卡 + Home 主页布局静态预览。"""
        return _AppearancePage(self._set_hint)

    # ── 全局「保存 / 重置」闸门（2026-12 用户拍板）────────────

    def _page_has_changes(self, index):
        """当前页是否有未保存的修改（0 配置目录只读恒为 False）。"""
        if index == 1:
            return self._hotkeys_has_changes()
        if index == 2:
            return self._automation_has_changes()
        if index == 3:
            return self._appearance_page.has_changes()
        return False

    def _on_save_all(self):
        """保存所有页面的暂存修改：逐页 apply，失败项不阻断其余页面。"""
        results = []
        ok = True
        if self._hotkeys_has_changes():
            page_ok, msg = self._hotkeys_apply()
            ok = ok and page_ok
            results.append(msg)
        if self._automation_has_changes():
            page_ok, msg = self._automation_apply()
            ok = ok and page_ok
            results.append(msg)
        if self._appearance_page.has_changes():
            page_ok, msg = self._appearance_page.apply()
            ok = ok and page_ok
            results.append(msg)
        if not results:
            self._set_hint("没有需要保存的修改。")
            return
        if ok:
            status("HouTools 设置已保存生效", severity="success")
            self._set_hint("；".join(results))
        else:
            self._set_hint("；".join(results), error=True)

    def _on_reset_page(self):
        """把当前选中页恢复为**出厂默认**候选（点「保存」后才生效）。

        未保存的修改一并丢弃；已保存的自定义也在重置候选之列——用户
        预期即「回到默认的主题/键位/版本表」（2026-12 反馈）。
        """
        index = self.stack.currentIndex()
        if index == 1:
            self._hotkeys_reset()
        elif index == 2:
            self._automation_reset()
        elif index == 3:
            self._appearance_page.reset()
        else:
            self._set_hint("配置目录页为只读，没有可重置的内容。")
            return
        if self._page_has_changes(index):
            self._set_hint("「{}」已恢复出厂默认候选，点「保存」生效。"
                           .format(self._PAGES[index]))
        else:
            self._set_hint("「{}」已是出厂默认状态。"
                           .format(self._PAGES[index]))

    # ── 反馈与快捷键 ─────────────────────────────────────────

    def _set_hint(self, text, error=False):
        color = theme.color("ERROR_TEXT") if error else theme.color("TEXT_3")
        self._hint.setText(text)
        self._hint.setStyleSheet(
            "color: {}; font-size: 11px; background: transparent;".format(
                color))

    # ── 快捷键页协议（暂存 = 编辑器内容；保存才应用）──────────

    def _hotkeys_has_changes(self):
        from houtools.core import hotkeys

        return any(self._rows[name].keySequence().toString()
                   != hotkeys.hotkey_current_key(name)
                   for name in self._rows)

    def _hotkeys_apply(self):
        """应用全部改动的键位（清空捕获框 = 恢复该键默认）。

        返回 (是否全部成功, 汇总消息)；单键失败不阻断其余键位。
        """
        from houtools.core import hotkeys

        changed = [(name, self._rows[name].keySequence().toString())
                   for name in self._rows
                   if self._rows[name].keySequence().toString()
                   != hotkeys.hotkey_current_key(name)]
        if not changed:
            return True, ""
        failures = []
        applied = 0
        for name, key in changed:
            display = hotkeys.ASSIGNABLE[name][0]
            try:
                if not key:
                    # 清空捕获框 = 清除自定义键位、恢复默认
                    ok = hotkeys.hotkey_reset_default(name)
                else:
                    ok = hotkeys.hotkey_apply_key(name, key)
            except Exception as exc:
                # 异常（如无头缺 hou）计为该键失败，不掀翻整个保存流程
                logger.warning("键位应用异常 %s -> %s: %s", display, key, exc)
                ok = False
            if ok and not key:
                applied += 1
            elif ok:
                applied += 1
            else:
                logger.warning("键位应用失败: %s -> %s", display, key)
                failures.append("{} → {}".format(display, key))
        if failures:
            return False, "快捷键保存失败：{}；其余已生效".format(
                "、".join(failures))
        return True, "快捷键已保存生效（{} 项）".format(applied)

    def _hotkeys_reset(self):
        """恢复出厂默认键位候选（暂存；点「保存」才应用）。"""
        from houtools.core import hotkeys

        for name, editor in self._rows.items():
            _display, _ctx, _sym, default = hotkeys.ASSIGNABLE[name]
            editor.setKeySequence(QKeySequence(default))

    # ── dw_exe_path（打开DW 软件路径） ─────────────────────────

    def _on_browse_dw(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Deadline Worker 可执行文件", "",
            "可执行文件 (*.exe);;所有文件 (*)")
        if path:
            # 逐字保留（不 normpath）：面板/配置文件/用户书写三者一致
            self._dw_path_le.setText(path)
            # setText 不发 editingFinished；浏览是显式动作，强制重测——
            # 重选同一路径（文件是后来才装好的）也要能摘红
            self._validate_dw_path(force=True)
            self._set_hint("已选择路径，点「保存」写入配置文件。")

    # ── Automation 页的路径检测（2026-12 用户拍板：红框只提示）──────
    #
    # 与 Automation 面板同一套时机规则——不逐键、不定时、不监听文件：
    #   立即  DW 输入框回车/失焦（editingFinished，内容没变不发）/
    #         表格单元格编辑提交（itemChanged，提交才发）/ 增删 / 浏览
    #   强制  切到本页 / 窗口重新可见（停在本页）/ 保存成功后
    # 去重 = 值没变不重测：DW 记 (文本, 是否存在)，表格记在 exe 条目数据
    # ``_EXE_MEMO_ROLE`` 上（随条目走，行增删不错位）；``force`` 才重测。
    # 红框规则：DW 路径 / exe 非空且文件不存在；id/exe 只填一半、id 重复
    # （后者照旧阻止保存，见 ``_apps_from_table``）。空值不标红。
    # 检测在主线程同步做（连不上的网络路径会等系统超时——用户拍板暂不
    # 做后台线程保护，同面板）。

    _EXE_MEMO_ROLE = Qt.UserRole

    def _on_dw_path_settled(self):
        self._validate_dw_path()

    def _on_apps_item_changed(self, _item=None):
        self._validate_apps_table()

    def _on_cat_changed(self, row):
        if row == 2:
            self._validate_automation(force=True)

    def _validate_automation(self, force: bool = False):
        """Automation 页两处路径检测的总入口（切页 / 重开 / 保存后调）。"""
        self._validate_dw_path(force=force)
        self._validate_apps_table(force=force)

    def _validate_dw_path(self, force: bool = False):
        """打开DW 软件路径输入框：非空且文件不存在 → 红框。

        空值不标红——保存时空值会回落成出厂默认（``set_dw_exe_path``），
        保存后输入框被回填成实际生效值，届时再按实际值评估。
        """
        text = self._dw_path_le.text().strip()
        memo = self._dw_check
        if force or memo is None or memo[0] != text:
            memo = (text, bool(text) and os.path.isfile(text))
            self._dw_check = memo
        bad = bool(text) and not memo[1]
        set_field_invalid(
            self._dw_path_le, bad,
            "软件文件不存在：\n{}".format(text) if bad else "")

    def _validate_apps_table(self, force: bool = False):
        """版本表格逐格评估：出错的格子标记给委托画红框 + 悬停说明。

        写标记本身会再触发 ``itemChanged``——屏蔽信号 + 重入护栏双保险。
        重复 id 只标后出现的行（与 ``_apps_from_table`` 报错口径一致）。
        """
        table = self._apps_table
        if self._apps_validation_guard:
            return
        self._apps_validation_guard = True
        was_blocked = table.blockSignals(True)
        try:
            seen = set()
            for row in range(table.rowCount()):
                id_item = table.item(row, 0)
                exe_item = table.item(row, 1)
                app_id = id_item.text().strip() if id_item else ""
                exe = exe_item.text().strip() if exe_item else ""
                if not app_id and not exe:
                    self._mark_cell(id_item, "")   # 空行：保存时跳过，不算错
                    self._mark_cell(exe_item, "")
                    continue
                id_error = ""
                if not app_id:
                    id_error = "版本标识不能为空（已填写可执行文件）"
                elif app_id in seen:
                    id_error = "版本标识重复：{}".format(app_id)
                seen.add(app_id)
                exe_error = ""
                if not exe:
                    exe_error = "可执行文件不能为空（已填写版本标识）"
                else:
                    memo = exe_item.data(self._EXE_MEMO_ROLE)
                    if force or not isinstance(memo, tuple) or memo[0] != exe:
                        memo = (exe, os.path.isfile(exe))
                        exe_item.setData(self._EXE_MEMO_ROLE, memo)
                    if not memo[1]:
                        exe_error = "可执行文件不存在：\n{}".format(exe)
                self._mark_cell(id_item, id_error)
                self._mark_cell(exe_item, exe_error)
        finally:
            table.blockSignals(was_blocked)
            self._apps_validation_guard = False
        table.viewport().update()

    @staticmethod
    def _mark_cell(item, error: str):
        """单元格标成出错 / 正常：委托据 ``INVALID_ROLE`` 画红框，
        ``ToolTipRole`` 给原因（视图自动显示，正常时清空）。"""
        if item is None:
            return
        item.setData(InvalidCellDelegate.INVALID_ROLE, bool(error))
        item.setData(Qt.ToolTipRole, error or None)

    def automation_error_count(self) -> int:
        """Automation 页当前的红框数（保存后的提示摘要用）。"""
        count = 1 if getattr(self._dw_path_le, "_ht_invalid", False) else 0
        role = InvalidCellDelegate.INVALID_ROLE
        for row in range(self._apps_table.rowCount()):
            for col in (0, 1):
                item = self._apps_table.item(row, col)
                if item is not None and item.data(role):
                    count += 1
        return count

    # ── Automation 页协议（暂存 = 输入框/表格内容；保存才写盘）──

    def _automation_has_changes(self):
        apps, _errors = self._apps_from_table()
        return (self._dw_path_le.text().strip()
                != aps.get_dw_exe_path()
                or apps != ext.load_apps())

    def _automation_apply(self):
        """写盘 DW 路径与版本表；返回 (是否全部成功, 汇总消息)。"""
        apps, errors = self._apps_from_table()
        if errors:
            return False, "Automation 页未保存：" + "；".join(errors[:3])
        dw_ok = aps.set_dw_exe_path(self._dw_path_le.text().strip())
        apps_ok = ext.save_apps(apps)
        if not (dw_ok and apps_ok):
            return False, "Automation 页保存失败：配置文件不可写"                           "（原因见控制台日志）。"
        # 空值会被统一层回落成出厂默认，回填让用户看到实际生效值
        self._dw_path_le.setText(aps.get_dw_exe_path())
        # 保存 = 显式动作：本页强制重测（回填后的 DW 实际生效值、外部
        # 装好/删掉的软件都在这里现形），有红框就在提示里给出数量
        self._validate_automation(force=True)
        missing = self.automation_error_count()
        note = ("；{} 处路径不存在，已标红（不影响保存）".format(missing)
                if missing else "")
        # DW 路径 / 版本表已落盘：让存活的 Automation 面板立即重测路径类
        # 字段的红框（打开DW 提示标签 + 跨应用执行三字段；软件缺失的现红 /
        # 修好后摘红，不用重开面板）。只刷新红框状态——下拉里的版本选项
        # 列表仍在创建槽时读文件。懒 import：面板模块较重，设置窗口独立
        # 使用时不必带上它
        from houtools.automation import window as _auto_window
        _auto_window.refresh_path_states()
        return True, ("Automation 页已保存（面板上的红框已刷新；版本下拉的"
                      "选项列表重开面板后生效）" + note)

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
                row, 1, QTableWidgetItem(path))
            self._set_hint(
                "已设置第 {} 行的 exe，点「保存」生效。".format(row + 1))

    def _automation_reset(self):
        """恢复出厂默认候选（暂存；点「保存」才写盘）。

        DW 路径恢复出厂默认（Deadline worker 安装路径）；版本表恢复
        H21/H22 两条出厂默认。
        """
        self._dw_path_le.setText(aps.DW_EXE_PATH_DEFAULT)
        self._apps_table.setRowCount(0)
        for row, app in enumerate(ext.default_apps()):
            self._apps_table.insertRow(row)
            self._apps_table.setItem(row, 0, QTableWidgetItem(app["id"]))
            self._apps_table.setItem(row, 1, QTableWidgetItem(app["exe"]))
        # 回填触发的 itemChanged 已评估表格；DW 输入框 setText 不发信号
        self._validate_dw_path()


# ---------------------------------------------------------------------------
# 外观页（方案 C · 下拉即选即生效版）
# ---------------------------------------------------------------------------
# 交互（2026-12 用户拍板）：主题下拉框点选**立即**全窗口生效并落盘；
# 色卡编辑落在「自定义」草稿项（暂存候选），可「保存主题」存入主题库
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

# 预览 mock 专表：照 HouTools Home 主页布局的**静态**仿样（qss.render
# 语义，经 qss.render_with 用生效 token 填充；选择器形状与
# home/window.py 的 _EXTRA_QSS 同名同构，字号按预览面板比例缩小）。
# 全部元素为 QFrame/QLabel/未接线的 QPushButton——零交互，只看配色。
_PREVIEW_QSS = """
QFrame#htPreviewWin {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 {WINDOW_TOP}, stop:1 {INK_950});
    border: 1px solid {LINE};
    border-radius: 6px;
}
QFrame#htSideBar { background: transparent; border: none; }
QLabel#htPVSideSection {
    color: {TEXT_4}; font-size: 8px; font-weight: 600;
    letter-spacing: 1px; background: transparent;
}
QFrame#htNavItem {
    background: transparent; border: none;
    border-left: 3px solid transparent; border-radius: 4px;
}
QFrame#htNavItem[active="true"] {
    background: {ACCENT_SOFT}; border-left: 3px solid {ACCENT};
}
QLabel#htNavItemLabel { color: {TEXT_2}; font-size: 10px; background: transparent; }
QFrame#htNavItem[active="true"] QLabel#htNavItemLabel { color: {TEXT}; }
QFrame#htSideDivider { background: {LINE_SOFT}; border: none; max-height: 1px; }
QLabel#htSideStatus { color: {TEXT_4}; font-size: 8px; background: transparent; }
QFrame#htPVDot { border-radius: 4px; background: {INFO}; }
QFrame#htPVDotG { border-radius: 4px; background: {SUCCESS}; }
QLabel#htHomeKicker { color: {ACCENT}; font-size: 8px; letter-spacing: 1px; background: transparent; }
QLabel#htHomeTitle { color: {TEXT}; font-size: 15px; font-weight: 600; background: transparent; }
QFrame#htHomeSearch { background-color: {FIELD}; border: 1px solid {LINE}; border-radius: 6px; }
QLabel#htHomeSearchText { color: {TEXT_4}; font-size: 10px; background: transparent; }
QFrame#htHomeHero { background-color: {INK_900}; border: 1px solid {LINE}; border-radius: 6px; }
QLabel#htHomeHip { color: {TEXT_2}; font-size: 10px; background: transparent; }
QPushButton#htHomeManual {
    background-color: {ACCENT_FILL}; color: {ON_ACCENT}; border: none;
    border-radius: 4px; padding: 2px 10px; font-size: 10px; font-weight: 600;
}
QPushButton#htHomeChip {
    background-color: {INK_900}; color: {TEXT_3}; border: 1px solid {LINE};
    border-radius: 10px; padding: 0 8px; min-height: 18px; font-size: 9px;
}
QPushButton#htHomeChip:checked {
    background-color: {ACCENT_SOFT}; border-color: {ACCENT_LINE}; color: {ACCENT};
}
QLabel#htHomeMeta { color: {TEXT_4}; font-size: 8px; background: transparent; }
QFrame#htHomeCard { background-color: {INK_900}; border: 1px solid {LINE}; border-radius: 6px; }
QFrame#htHomeIconTile { background-color: {INK_850}; border: 1px solid {LINE}; border-radius: 5px; }
QLabel#htHomeCardName { color: {TEXT}; font-size: 10px; font-weight: 600; background: transparent; }
QLabel#htHomeCardSub { color: {TEXT_3}; font-size: 8px; background: transparent; }
QLabel#htHomeCardTag { color: {TEXT_4}; font-size: 8px; background: transparent; }
QLabel#htHomeCardOpen { color: {INFO}; font-size: 8px; background: transparent; }
QLabel#htHomeSection { color: {TEXT}; font-size: 11px; font-weight: 600; background: transparent; }
QFrame#htHomeShortcut { background-color: {INK_950}; border: 1px solid {LINE_SOFT}; border-radius: 6px; }
QLabel#htHomeShortcutName { color: {TEXT_2}; font-size: 9px; background: transparent; }
QLabel#htHomeShortcutNote { color: {TEXT_4}; font-size: 8px; background: transparent; }
QLabel#htHomeKey {
    color: {TEXT_3}; background: {INK_850}; border: 1px solid {LINE};
    border-radius: 3px; padding: 1px 5px; font-size: 8px;
}
"""


def _pv_icon(name, size=16):
    """主页工具图标 → QPixmap（固定品牌 SVG 资产，不随主题变色）。"""
    from houtools.ui.icons import svg_icon
    icon = svg_icon(name, sizes=(size * 2,))
    if icon is None:
        return None
    pm = icon.pixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2.0)
    return pm


class _PreviewMock(QFrame):
    """照 HouTools Home 主页布局的静态预览（零交互，只看配色感觉）。

    结构同 home/window.py：左侧栏（工作空间/分类分组/最近使用/底部环境
    状态）+ 工具图谱（标题搜索 / hero 状态条 / 分类 chips / 工具卡网格 /
    节点快捷操作）。元素全部为静态件（QFrame/QLabel/未接线按钮），不
    随主页工具增减更新；refresh() 按生效 token 重渲整只 mock。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("htPreviewWin")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setMinimumSize(300, 470)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_sidebar())
        root.addWidget(self._build_main(), 1)

    # ── 侧栏 ─────────────────────────────────────────────────

    def _side_section(self, text):
        lbl = QLabel(text)
        lbl.setObjectName("htPVSideSection")
        return lbl

    def _nav_item(self, text, icon=None, active=False):
        item = QFrame()
        item.setObjectName("htNavItem")
        if active:
            item.setProperty("active", True)   # 先设属性再刷样式
        lay = QHBoxLayout(item)
        lay.setContentsMargins(7, 3, 4, 3)
        lay.setSpacing(5)
        if icon is not None:
            icon_lbl = QLabel()
            icon_lbl.setPixmap(icon)
            icon_lbl.setStyleSheet("background: transparent;")
            lay.addWidget(icon_lbl)
        lbl = QLabel(text)
        lbl.setObjectName("htNavItemLabel")
        lay.addWidget(lbl)
        lay.addStretch(1)
        return item

    def _build_sidebar(self):
        bar = QFrame()
        bar.setObjectName("htSideBar")
        bar.setFixedWidth(88)
        lay = QVBoxLayout(bar)
        lay.setContentsMargins(8, 8, 6, 8)
        lay.setSpacing(2)

        lay.addWidget(self._side_section("工作空间"))
        lay.addWidget(self._nav_item("总览", active=True))
        lay.addSpacing(4)
        lay.addWidget(self._side_section("资源库"))
        lay.addWidget(self._nav_item("HDR 库",
                                     _pv_icon("home_hdr.svg", 12)))
        lay.addWidget(self._nav_item("配方库",
                                     _pv_icon("home_recipe.svg", 12)))
        lay.addSpacing(4)
        lay.addWidget(self._side_section("最近使用"))
        lay.addWidget(self._nav_item("自动化",
                                     _pv_icon("home_automation.svg", 12)))
        lay.addStretch(1)

        divider = QFrame()
        divider.setObjectName("htSideDivider")
        divider.setFixedHeight(1)
        lay.addWidget(divider)

        status = QWidget()
        s_lay = QHBoxLayout(status)
        s_lay.setContentsMargins(4, 6, 0, 2)
        s_lay.setSpacing(5)
        dot = QFrame()
        dot.setObjectName("htPVDotG")
        dot.setFixedSize(8, 8)
        s_lay.addWidget(dot, 0, Qt.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(1)
        hip = QLabel("D:/proj/shot.hip")
        hip.setObjectName("htSideStatus")
        env = QLabel("H22.0 · Py3.13")
        env.setObjectName("htSideStatus")
        col.addWidget(hip)
        col.addWidget(env)
        s_lay.addLayout(col, 1)
        lay.addWidget(status)
        return bar

    # ── 主区（工具图谱）───────────────────────────────────────

    def _build_main(self):
        main = QWidget()
        lay = QVBoxLayout(main)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        # 标题 + 搜索框（静态 QLabel 仿输入框）
        head = QHBoxLayout()
        head.setSpacing(8)
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        kicker = QLabel("TOOLS / WORKFLOWS")
        kicker.setObjectName("htHomeKicker")
        title = QLabel("工具图谱")
        title.setObjectName("htHomeTitle")
        title_col.addWidget(kicker)
        title_col.addWidget(title)
        head.addLayout(title_col)
        head.addStretch(1)
        search = QFrame()
        search.setObjectName("htHomeSearch")
        s_lay = QHBoxLayout(search)
        s_lay.setContentsMargins(8, 4, 8, 4)
        s_text = QLabel("搜索工具…")
        s_text.setObjectName("htHomeSearchText")
        s_lay.addWidget(s_text)
        head.addWidget(search, 0, Qt.AlignBottom)
        lay.addLayout(head)

        # hero 状态条：环境点 + $HIP + 主按钮样式手册入口
        hero = QFrame()
        hero.setObjectName("htHomeHero")
        h_lay = QHBoxLayout(hero)
        h_lay.setContentsMargins(10, 6, 8, 6)
        h_lay.setSpacing(6)
        dot = QFrame()
        dot.setObjectName("htPVDot")
        dot.setFixedSize(8, 8)
        h_lay.addWidget(dot, 0, Qt.AlignVCenter)
        hip = QLabel("$HIP/shot_010.hip")
        hip.setObjectName("htHomeHip")
        h_lay.addWidget(hip, 1)
        manual = QPushButton("手册 →")
        manual.setObjectName("htHomeManual")
        manual.setFocusPolicy(Qt.NoFocus)
        h_lay.addWidget(manual)
        lay.addWidget(hero)

        # 分类 chips + 计数
        chips = QHBoxLayout()
        chips.setSpacing(5)
        for i, name in enumerate(("全部", "自动化", "资源库", "工程")):
            chip = QPushButton(name)
            chip.setObjectName("htHomeChip")
            chip.setCheckable(True)
            chip.setChecked(i == 0)
            chip.setFocusPolicy(Qt.NoFocus)
            chips.addWidget(chip)
        chips.addStretch(1)
        meta = QLabel("6 个工具")
        meta.setObjectName("htHomeMeta")
        chips.addWidget(meta)
        lay.addLayout(chips)

        # 工具卡单列纵排（预览面板窄：全宽保证名称完整；静态卡：图标
        # 瓦片 + 名称/副标题 + 标签/打开）
        cards_col = QVBoxLayout()
        cards_col.setSpacing(6)
        cards = (
            ("Automation", "自动化任务队列", "AUTOMATION",
             "home_automation.svg"),
            ("HDR Library", "HDR 环境贴图库", "ASSET LIBRARY",
             "home_hdr.svg"),
            ("Recipe Library", "节点配方与代码资产", "RECIPES",
             "home_recipe.svg"),
            ("Package Project", "工程打包与依赖收集", "PROJECT",
             "home_package.svg"),
        )
        for name, sub, tag, icon in cards:
            cards_col.addWidget(self._build_card(name, sub, tag, icon))
        cards_col.addStretch(1)
        lay.addLayout(cards_col, 1)

        # 节点快捷操作
        sec = QHBoxLayout()
        sec_lbl = QLabel("节点快捷操作")
        sec_lbl.setObjectName("htHomeSection")
        sec.addWidget(sec_lbl)
        sec.addStretch(1)
        sec_note = QLabel("网络编辑器右键使用")
        sec_note.setObjectName("htHomeMeta")
        sec.addWidget(sec_note)
        lay.addLayout(sec)

        tile = QFrame()
        tile.setObjectName("htHomeShortcut")
        t_lay = QVBoxLayout(tile)
        t_lay.setContentsMargins(10, 7, 10, 7)
        t_lay.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(6)
        name_lbl = QLabel("复制输出路径")
        name_lbl.setObjectName("htHomeShortcutName")
        top.addWidget(name_lbl)
        top.addStretch(1)
        key_lbl = QLabel("Ctrl+Shift+C")
        key_lbl.setObjectName("htHomeKey")
        top.addWidget(key_lbl)
        t_lay.addLayout(top)
        note_lbl = QLabel("复制选中节点输出路径所在文件夹")
        note_lbl.setObjectName("htHomeShortcutNote")
        t_lay.addWidget(note_lbl)
        lay.addWidget(tile)
        return main

    def _build_card(self, name, sub, tag, icon):
        card = QFrame()
        card.setObjectName("htHomeCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(9, 8, 9, 7)
        lay.setSpacing(0)
        head = QHBoxLayout()
        head.setSpacing(7)
        tile = QFrame()
        tile.setObjectName("htHomeIconTile")
        tile.setFixedSize(24, 24)
        t_lay = QVBoxLayout(tile)
        t_lay.setContentsMargins(0, 0, 0, 0)
        icon_lbl = QLabel()
        icon_lbl.setAlignment(Qt.AlignCenter)
        pm = _pv_icon(icon, 14)
        if pm is not None:
            icon_lbl.setPixmap(pm)
        t_lay.addWidget(icon_lbl, 0, Qt.AlignCenter)
        head.addWidget(tile, 0, Qt.AlignTop)
        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        name_lbl = QLabel(name)
        name_lbl.setObjectName("htHomeCardName")
        sub_lbl = QLabel(sub)
        sub_lbl.setObjectName("htHomeCardSub")
        text_col.addWidget(name_lbl)
        text_col.addWidget(sub_lbl)
        head.addLayout(text_col, 1)
        lay.addLayout(head)
        lay.addStretch(1)
        foot = QHBoxLayout()
        foot.setSpacing(4)
        tag_lbl = QLabel(tag)
        tag_lbl.setObjectName("htHomeCardTag")
        foot.addWidget(tag_lbl)
        foot.addStretch(1)
        open_lbl = QLabel("打开 →")
        open_lbl.setObjectName("htHomeCardOpen")
        foot.addWidget(open_lbl)
        lay.addLayout(foot)
        return card

    def refresh(self, tokens):
        """按生效 token 重渲整只 mock（QSS + palette 双保险）。"""
        from houtools.ui.components import apply_window_palette
        apply_window_palette(self, tokens)
        self.setStyleSheet(qss.render_with(tokens, _PREVIEW_QSS))


class _AppearancePage(QWidget):
    """外观页：主题下拉 + 分组色卡 + Home 主页布局静态预览。

    **暂存模型**（2026-12 用户拍板：设置窗口统一「保存才生效」）——
    下拉选主题 / 色块取色都只改本页内存里的暂存候选
    （_staged_id/_staged_base/_staged_overrides），预览与色块即时反映
    候选，但全局 TOKENS 与磁盘不动；底部「保存」才经
    ``appearance.set_custom / apply_theme`` 提交并全窗口生效；「重置」
    （全局按钮）把本页恢复为出厂默认候选。
    「保存主题」只把暂存草稿存入主题库（写盘但不生效）；「删除主题」
    是显式单用途命令，仍然立即执行。

    取色对话框照 ``recipelib/browser.py::_pick_color`` 移植（非原生
    QColorDialog，中文按钮 + 内部英文本地化，含屏幕取色）；「恢复默认」
    语义 = 清除该 token 的暂存覆盖（回到所在主题的原值）。
    """

    PREVIEW_W = 380

    def __init__(self, hint_cb, parent=None):
        super().__init__(parent)
        self._hint_cb = hint_cb
        cfg = appearance.load_config()
        self._staged_id = cfg["theme"]
        self._staged_base = cfg["custom"]["base"]
        self._staged_overrides = dict(cfg["custom"]["overrides"])
        self._swatches = {}   # token -> (QPushButton, hex QLabel)
        self._token_labels = {
            token: label
            for _group, entries in appearance.EDIT_GROUPS
            for token, label, _tip in entries
        }
        self._chips = ()

        self.setMinimumWidth(640)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # ---- 主题下拉行（点选只改暂存候选）----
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
        # 保存主题/删除主题紧贴下拉（2026-12 用户反馈：不要甩到最右侧）
        self._save_btn = QPushButton("保存主题")
        self._save_btn.setToolTip("把当前自定义草稿存入主题库（只存盘，"
                                  "不生效）；应用走底部「保存」。")
        self._save_btn.clicked.connect(self._on_save_as)
        combo_row.addWidget(self._save_btn)
        self._delete_btn = QPushButton("删除主题")
        self._delete_btn.setProperty("htRole", "danger")
        self._delete_btn.clicked.connect(self._on_delete)
        combo_row.addWidget(self._delete_btn)
        combo_row.addStretch(1)
        root.addLayout(combo_row)

        # ---- 主体：左 2×2 分组色卡 + 右窄预览 ----
        body = QHBoxLayout()
        body.setSpacing(12)
        cards_grid = QGridLayout()
        cards_grid.setSpacing(10)
        for index, (group, entries) in enumerate(appearance.EDIT_GROUPS):
            cards_grid.addWidget(self._build_group_card(group, entries),
                                 index // 2, index % 2)
        cards_grid.setColumnStretch(0, 1)
        cards_grid.setColumnStretch(1, 1)
        cards_grid.setRowStretch(0, 1)
        cards_grid.setRowStretch(1, 1)
        body.addLayout(cards_grid, 1)
        body.addWidget(self._build_preview_card())
        root.addLayout(body, 1)

        self._restyle_chrome(None)
        self._sync_from_candidate()

    # ── 暂存态 ────────────────────────────────────────────────

    def _staged_config(self):
        """暂存候选对应的配置视图（resolve_tokens 用；user_themes 取磁盘）。"""
        return {
            "theme": self._staged_id,
            "user_themes": appearance.load_config()["user_themes"],
            "custom": {"base": self._staged_base,
                       "overrides": self._staged_overrides},
        }

    def _candidate_tokens(self):
        return appearance.resolve_tokens(self._staged_id,
                                         self._staged_config())

    def has_changes(self):
        """暂存候选与上次保存的状态是否有差异。"""
        cfg = appearance.load_config()
        if self._staged_id != cfg["theme"]:
            return True
        if self._staged_id == appearance.CUSTOM_ID:
            return (self._staged_base != cfg["custom"]["base"]
                    or self._staged_overrides
                    != cfg["custom"]["overrides"])
        return False

    def apply(self):
        """提交暂存候选（全局「保存」走这里）：写盘 + 全窗口生效。

        落盘结果如实上报（2026-12-02 审查修复 S-5）：写盘失败时主题已在
        内存生效但重启回退——返回 False 与 Automation 页「配置文件不可写」
        同一口径，不给「已保存生效」的成功 toast。"""
        if self._staged_id == appearance.CUSTOM_ID:
            _tokens, saved = appearance.set_custom(self._staged_base,
                                                   self._staged_overrides)
        else:
            _tokens, saved = appearance.apply_theme(self._staged_id)
        self._sync_from_candidate()
        if not saved:
            return (False, "外观主题已在内存生效，但写盘失败（配置目录不"
                    "可写）——重启后回退原主题")
        name = appearance.theme_name(self._staged_id)
        suffix = ""
        if self._staged_id == appearance.CUSTOM_ID:
            count = len(self._staged_overrides)
            suffix = "（{} 处自定义）".format(count) if count else ""
        return True, "外观主题已生效:「{}」{}".format(name, suffix)

    def reset(self):
        """恢复出厂默认候选（暂存；点「保存」才提交）。

        默认 = 主题「墨青橙」+ 自定义草稿清空；已保存的用户主题列表
        不动（那是主题库，重置只换当前选择）。
        """
        self._staged_id = theme.DEFAULT_THEME_ID
        self._staged_base = theme.DEFAULT_THEME_ID
        self._staged_overrides = {}
        self._reload_combo()
        self._sync_from_candidate()

    def revert(self):
        """丢弃暂存候选、回到上次保存的状态（关窗未保存时走这里）。"""
        cfg = appearance.load_config()
        self._staged_id = cfg["theme"]
        self._staged_base = cfg["custom"]["base"]
        self._staged_overrides = dict(cfg["custom"]["overrides"])
        self._reload_combo()
        self._sync_from_candidate()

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
        grid.setSpacing(12)
        for index, (token, label, tip) in enumerate(entries):
            grid.addLayout(self._build_swatch_cell(token, label, tip),
                           index // 3, index % 3)
        # 行列均拉伸：色块条随卡片尺寸摊开成规整的色板网格
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        grid.setRowStretch(0, 1)
        grid.setRowStretch(1, 1)
        lay.addLayout(grid)
        return card

    def _build_swatch_cell(self, token, label, tip):
        cell = QVBoxLayout()
        cell.setSpacing(3)
        swatch = QPushButton()
        swatch.setFixedHeight(32)
        # 横向 Expanding：色条撑满所在格子（色板条形态，吃掉横向空白）
        swatch.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        swatch.setCursor(Qt.PointingHandCursor)
        swatch.setToolTip(
            ("{}（{}）\n{}\n点击取色，支持屏幕取色").format(
                label, token, tip))
        swatch.clicked.connect(
            lambda checked=False, t=token: self._pick_token_color(t))
        name_lbl = self._label(label, "TEXT_2", 10)
        name_lbl.setAlignment(Qt.AlignHCenter)
        hex_lbl = QLabel("")
        hex_lbl.setAlignment(Qt.AlignHCenter)
        hex_lbl.setStyleSheet(
            "color: {}; font-size: 9px; background: transparent;".format(
                theme.color("TEXT_4")))
        # 标签纵向 Fixed：行高拉伸时余量全给尾部 stretch，名称与 hex
        # 始终紧贴色条（QLabel 纵向 Preferred 会参与分余量，把间距撑开）
        name_lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        hex_lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        cell.addWidget(swatch)
        cell.addWidget(name_lbl)
        cell.addWidget(hex_lbl)
        cell.addStretch(1)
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
        head.addWidget(self._label("即时刷新", "TEXT_4", 9))
        lay.addLayout(head)
        self._mock = _PreviewMock()
        lay.addWidget(self._mock, 1)
        self._badge = QLabel("")
        lay.addWidget(self._badge)
        note = self._label(
            "按 HouTools 主页布局的静态预览（不交互）；\n"
            "点「保存」后应用到全部窗口。", "TEXT_3", 9)
        note.setWordWrap(True)
        lay.addWidget(note)
        lay.addStretch(1)
        return card

    # ── 主题下拉（点选只改暂存候选）──────────────────────────

    def _reload_combo(self, select=None):
        """按 appearance.list_themes 重建下拉项（id 存 userData）。"""
        current = select or self._staged_id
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
        if not tid or tid == self._staged_id:
            return
        self._staged_id = tid
        self._sync_from_candidate()
        self._hint_cb("主题「{}」已选择，点「保存」生效。".format(
            appearance.theme_name(tid)))

    def _update_side_buttons(self):
        config = appearance.load_config()
        is_custom = self._staged_id == appearance.CUSTOM_ID
        is_user = any(e["id"] == self._staged_id
                      for e in config["user_themes"])
        self._save_btn.setVisible(
            self._staged_id == appearance.CUSTOM_ID
            and bool(self._staged_overrides))
        self._delete_btn.setVisible(is_user)

    # ── 色卡编辑（落暂存候选）─────────────────────────────────

    def _pick_token_color(self, token):
        is_custom = self._staged_id == appearance.CUSTOM_ID
        base_id = self._staged_base if is_custom else self._staged_id
        overrides = dict(self._staged_overrides) if is_custom else {}
        # 「恢复默认」的对照值 = 所在主题（base 链）里该 token 的原值
        default = appearance.resolve_tokens(base_id,
                                            self._staged_config())[token]
        color, cleared = self._pick_color(
            "自定义颜色 - {}".format(self._token_labels[token]),
            self._candidate_tokens()[token], default)
        if color is None:
            return
        if cleared:
            overrides.pop(token, None)
        else:
            overrides[token] = color
        self._apply_overrides(base_id, overrides)
        # 暂存模型下不弹 toast：候选变化由预览/色块/hint 行传达，
        # 「保存」成功才是值得 toast 的事件（用户反馈：没点保存不该弹）

    def _apply_overrides(self, base_id, overrides):
        """写入暂存候选（取色确认与测试共用的落点）；不落盘不提交。"""
        self._staged_id = appearance.CUSTOM_ID
        self._staged_base = base_id
        self._staged_overrides = dict(overrides)
        self._reload_combo()
        self._sync_from_candidate()
        self._warn_contrast(self._candidate_tokens())

    def _warn_contrast(self, tokens):
        failures = appearance.contrast_report(tokens)
        if not failures:
            return
        detail = "；".join(
            "{} {:.2f}<{}".format(label, ratio, minimum)
            for label, _fg, _bg, ratio, minimum in failures[:3])
        more = "…共 {} 项".format(len(failures)) \
            if len(failures) > 3 else ""
        self._hint_cb("候选对比度未达标（{}{}），保存后界面可读性可能受损。"
                      .format(detail, more), error=True)

    # ── 同步（候选 → 界面）───────────────────────────────────

    def _sync_from_candidate(self):
        """暂存候选 → 色块/色值/预览/角标全量刷新（不碰全局 TOKENS）。"""
        tokens = self._candidate_tokens()
        overridden = set(self._staged_overrides) \
            if self._staged_id == appearance.CUSTOM_ID else set()
        for token, (swatch, hex_lbl) in self._swatches.items():
            value = tokens[token]
            is_overridden = token in overridden
            swatch.setStyleSheet(
                "QPushButton {{ background: {}; border: {}px solid {}; "
                "border-radius: 4px; min-height: 32px; max-height: 32px; "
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

    # ── 保存主题 / 删除主题 ──────────────────────────────────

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
        """保存主题：显式单用途命令，把暂存草稿存入主题库。

        只写盘、不切换、不生效（2026-12 用户拍板：应用走底部「保存」）；
        候选切到新主题（同一配色），随后「保存」即以命名主题身份生效。
        """
        is_custom = self._staged_id == appearance.CUSTOM_ID
        name = self._prompt_theme_name()
        if not name:
            return
        entry, saved = appearance.save_custom_as(
            name,
            self._staged_base if is_custom else None,
            self._staged_overrides if is_custom else None)
        self._staged_id = entry["id"]
        self._reload_combo()
        self._sync_from_candidate()
        if not saved:
            # 落盘结果如实上报（S-5）：条目仅在本会话内存里，重启丢失
            self._hint_cb("「{}」已在本会话可用，但写盘失败（配置目录不可"
                          "写）——重启后丢失".format(name))
            return
        status("主题已存入主题库:{}".format(name), severity="success")
        self._hint_cb("已存入主题库：「{}」；点「保存」生效。".format(name))

    def _on_delete(self):
        """删除主题：显式单用途命令，确认后立即执行。"""
        from houtools.ui.dialogs import question

        name = appearance.theme_name(self._staged_id)
        if not question(self, "删除主题",
                        "删除主题「{}」？该操作不可撤销。".format(name)):
            return
        self._staged_id, saved = appearance.delete_theme(self._staged_id)
        self._reload_combo()
        self._sync_from_candidate()
        if not saved:
            # 落盘结果如实上报（S-5）：本会话已删、重启恢复
            self._hint_cb("「{}」已从本会话移除，但写盘失败（配置目录不可"
                          "写）——重启后恢复".format(name))
            return
        self._hint_cb("已删除主题「{}」。".format(name))



def create_page_widget(parent=None):
    """创建嵌入形态页面（HouTools Home 控制台路由入口）。

    与独立窗口共用同一个类：embedded=True 剥离窗口壳（无窗口标志/
    关闭按钮盒），页面实例与窗口实例互不登记、状态不互通（双入口
    并存，2026-11 用户拍板）。
    """
    return _HouToolsSettingsDialog(parent, embedded=True)
