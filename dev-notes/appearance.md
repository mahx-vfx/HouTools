# 外观主题切换（Appearance）— 机制与坑表

设置窗口「外观」页：主题下拉框**点选即生效** + 分组色卡微调 + 自定义主题命名保存。布局 = 方案 C（分组色卡网格 + 右侧窄预览）；交互模型为 2026-12 用户拍板三点反馈的定稿（下拉即选即生效 / 自定义可命名保存 / 新增内置预设）。

## 主题模型（三类来源，统一合成）

| 来源 | id | 定义位置 | 说明 |
|---|---|---|---|
| 内置预设 | `moqingcheng`（墨青橙，默认）/ `yaobeicheng`（曜黑橙） | `theme.THEMES`（raw hex 只许在 theme.py） | 曜黑橙源自用户 Studio Console 设计稿（A_Studio_Console.svg，2026-12）：深靛蓝黑底 + 暖褐线（`LINE #2b2421`，冷底暖线签名）+ 同款橙/电光蓝 + 薄荷绿成功色（`SUCCESS #70c9a0` 显式给、不走派生） |
| 用户命名主题 | `u_<uuid8>` | `appearance.json` 的 `user_themes` | `{id, name, base(内置 id), colors}`；从「自定义」草稿取名保存而来；可删除；base 只允许内置预设（一层结构） |
| 自定义草稿 | `custom`（下拉末项「自定义」） | `appearance.json` 的 `custom` | `{base(内置或用户 id), overrides}`；色卡编辑的落点；可清空（恢复默认）、可转正（取名保存） |

下拉清单 = 内置（THEMES 插入序）→ 用户命名（保存序）→ 「自定义」。名称来自 `appearance.list_themes()`。

## 交互模型（2026-12 最终：暂存 + 全局保存闸门）

设置窗口**统一「保存才生效」**：底部全局「保存/重置」按钮条——保存逐页 apply（失败项不阻断）；重置只回退当前选中页；按钮 tooltip 说明规则。外观页为暂存模型：下拉选主题/色块取色/「恢复默认」只改本页内存候选（`_staged_id/_staged_base/_staged_overrides`），预览用 `resolve_tokens(候选)` 即时渲染，**TOKENS 与磁盘不动**；点「保存」走 `set_custom/apply_theme` 提交链。`apply_theme`/`set_custom`/`save_custom_as`/`delete_theme` 均返回 **`(结果, saved)`**——saved=落盘是否成功（2026-12-02 审查修复 S-5：此前写盘结果被丢弃，配置目录不可写时内存生效、重启回退，调用方却按成功上报；设置窗口据此如实提示「写盘失败——重启后回退/丢失/恢复」，与 Automation 页口径拉齐）。`has_changes/apply/reset` 是外观页协议（smoke 断言）。「保存主题」（原「取名保存」）= 只把暂存草稿**存入主题库**（写盘，不切换、不生效，候选切到新主题；应用走全局「保存」——2026-12 用户拍板）；`save_custom_as(name, base, overrides)` 只写 user_themes 键返回 entry（不动 theme 字段与 TOKENS），base 为用户主题 id 时拍平为内置 base + 合并 colors；自定义态侧钮「恢复默认」已删除（全局重置覆盖其作用）。全局重置语义（2026-12 二次反馈修正）= 当前页恢复**出厂默认候选**（此前实现为回退到上次保存状态，用户实测「没回到默认主题」不成立）：快捷键=ASSIGNABLE 出厂键位、Automation=`aps.DW_EXE_PATH_DEFAULT`（Deadline 安装路径，首次反馈：重置成空与出厂语义矛盾）+ `ext.default_apps()` 出厂版本表、外观=墨青橙 + 清空草稿（用户主题列表是主题库，重置不动）；重置后若与生效值有差异 → hint「已恢复出厂默认候选，点保存生效」；无差异 → 「已是出厂默认状态」。**关窗丢弃暂存**（2026-12 用户反馈：关面板重开，未保存的候选与 hint 残留）：设置窗口是 window_manager 单例（关闭=隐藏、重开复用同一实例）→ `closeEvent` 调 `_discard_staging()`：三页暂存回读到已保存值（外观走 `revert()`，区别于 `reset()`=出厂默认）+ hint 复位；已保存配置不受影响。

## 数据流（一条链）

```
选主题：QComboBox.activated → appearance.apply_theme(id)
  → resolve_tokens(id)   内置/用户/自定义统一合成（见下）
  → _save_state(theme)   落盘选择
  → commit_tokens + _rebind_frozen + refresh_windows

改色块：_pick_color 确认 → _apply_overrides(base_id, overrides)
  → appearance.set_custom(base, overrides)   落「自定义」草稿 + theme=custom
  → 同上提交链 → _warn_contrast（未达标只提示不拦）

取名保存：_prompt_theme_name → appearance.save_custom_as(name)
删除：dialogs.question → appearance.delete_theme(id)（激活中则回落 base）
恢复默认（自定义态）：appearance.reset_custom()（清 overrides 保 base）
```

- `resolve_tokens` 用 `theme._compose(base_id, layers)`：**内置 base ← 各层 colors 依序合并后单次 build**——派生 token 只跑一遍，ACCENT/INFO 别名按最终值重算（用户主题层 + 自定义层叠加时不重复派生）。
- `ensure_applied()`（幂等重放）调用点三处：uiready bootstrap（先于窗口构建）/ reload_all 收尾（reload 重执行 theme.py 后重放）/ 设置页打开时读态。

## appearance.json（v2）

```json
{
  "theme": "yaobeicheng",
  "user_themes": [{"id": "u_ab12cd34", "name": "暗橙工作台", "base": "yaobeicheng", "colors": {"ACCENT": "#ff8a5c"}}],
  "custom": {"base": "yaobeicheng", "overrides": {"ACCENT": "#ff8a5c"}}
}
```

- **v1 迁移是一次性的**：旧文件只有 `theme` + `overrides`——load_config 发现旧键就搬进 `custom.overrides` 并**从盘上删除旧键**（`s.remove("overrides")`）。曾因只在内存里搬不落盘删键，每次读都复活旧覆盖值（`reset_custom` 永远清不空），probe 抓到后改为迁移即落盘。
- 容错：theme id 未知回默认；user_themes 条目缺 id/name/base 丢弃、colors 清洗、重复 id 丢弃；custom.base 未知回默认主题；非 `#rrggbb` 丢弃。

## 派生 token 清单（`theme._derive_on_override`）

| 基础色被改 | 重算的派生 token |
|---|---|
| `ACCENT` | `ACCENT_HOVER`（混白 10%）/ `ACCENT_PRESSED`（混黑 12%）/ `ACCENT_SOFT`(0.12) / `ACCENT_SOFT_STRONG`(0.22) / `ACCENT_LINE`(0.35)。**`ERROR` 不再是别名**（2026-12 用户拍板：错误色与品牌橙解耦——同色时「选中/强调」与「出错」分不清；错误色由外观页「反馈」组的「错误提示」色卡单独控制，两套内置预设都继承默认红 `#f5222d`） |
| `INFO` | `INFO_SOFT`(0.14) / `INFO_LINE`(0.42) / `FOCUS_RING` / `SUCCESS` / `GRID_DOT`（别名） |

规则：派生键若被**显式给出**（预设 colors / 覆盖层）则以显式值为准（曜黑橙显式给了 `SUCCESS #70c9a0`，不跟随 INFO）。默认主题 colors 为空 → 合成结果逐字节等于源码默认（`check_themes` 断言）。`commit_tokens` 另重绑模块属性 `FOCUS_RING / NEUTRAL_CONTENT / DOC_*` 系列 + `DOC_HEADINGS[1-3]` 原地条目重建（**不换新 dict**——`recipelib/docs.py` 的 `_HEAD_STYLES` 持引用）。

## import 期固化常量清单（`appearance._rebind_frozen`）

| 模块 | 常量 | 用途 |
|---|---|---|
| `ui/notify.py` | `COLORS`（原地 update）+ `_BG_COLOR` + `_TEXT_COLOR` | Toast paintEvent 每笔现读 |
| `recipelib/capture.py` | `CHIP_FG` / `BAR_CHECK` / `BAR_CROSS` | 截取缩略图按钮条 |
| `recipelib/docs.py` | `_PIN_COLOR_IDLE` / `_PIN_COLOR_PINNED` | Recipe 文档图钉 |
| `recipelib/browser.py` | `_CardDelegate.BAR_DEFAULT` / `_CardDelegate.DEFAULT_THEME`（类属性） | 卡片名字竖条/未设色默认主题 |

已知不追改（重开窗口/下次弹出自愈）：`BrandHeader` 字标富文本 HTML 色、存活 toast 的 `_accent`、automation/window.py 三个未函数化的部件级内联样式、MPlay 工具集（无 theme 依赖）。

**2026-12-02 审查修复（固化常量收编 + 缓存键补色）**：`ui/sidebar` 的 `PANEL_BG` 类属性与选中淡底硬编码 `(255,92,56,31)`、`ui/status_flash` 的 `SUCCESS_COLOR/ERROR_COLOR` 模块常量全部删除，改为 **paint/调用时实时 `theme.color(...)`**（此前不在重绑清单、切主题后不跟随且 Reload 前不自愈——U-2/U-3）；侧栏淡底从 `ACCENT` 现算 `setAlpha(31)`（与 QSS 的 `ACCENT_SOFT` 同源 0.12×255≈31；`ACCENT_SOFT` token 是 rgba 字符串供 QSS，QPainter 侧不直接解析）。`sidebar_icon_pixmap` 的 `_SIDEBAR_ICON_CACHE` 键由 `(kind,size,dpr,tint)` 改为含**最终色值** `(kind,size,dpr,color)`——键里没色值的话主题切换后命中旧色位图；`recipelib/browser.py:982/1320` 等 `SidebarDelegate.PANEL_BG` 读者同改实时取 `FIELD`。

## 窗口 QSS 重刷登记表（`appearance._QSS_SOURCES`）

- 结构 `(weakref(widget), builder|None)`，NameError 守卫活过 Reload（同 `window_manager._closing`）。
- 登记入口 = `components.apply_window_surface(widget, tokens=None, qss_builder=_REGISTER_AUTO)`：缺省哨兵按基础 `window_qss()` 登记（hdrlight 零改动）；显式 callable 按它登记；显式 `None` 只打表面不登记（**预览 mock 与 refresh_windows 内部必须传 None**，否则覆盖定制 builder）。
- builder 名字在各自模块全局解析，Reload 复用模块 dict → 老函数看新全局，自动取新代码。
- `refresh_windows` 失效项（weakref 空 / RuntimeError）静默摘除；单窗失败 debug 不阻断。**摘除必须持有源列表里的原条目对象再按 id 比对**（2026-12-02 审查修复 U-1）：旧实现在 stale 里存新造的 `(ref, builder)` 元组，id 与 `_QSS_SOURCES` 里的旧元组永不相等——摘除是空操作、死条目随窗口开关持续累积。
- 各窗口 `build_style_sheet()`：package / videoseq / recipelib（`_EXTRA_QSS_TEMPLATE.format(**theme.TOKENS)` 现做 format）、home（`window_qss(qss.render(_EXTRA_QSS))`）、automation（`styles.build_style_sheet(tokens=None)`，window.py 手工 `register_qss_source`）、settings（`dialog_qss(table_qss())`）。

## 外观页（`_AppearancePage`）要点

- **下拉用 `activated` 而非 `currentIndexChanged`**：activated 只在用户点选时触发，程序化 `setCurrentIndex`/`blockSignals` 回填不会误触apply。程序化路径（编辑后自动切「自定义」、删除后回落 base）统一走 `_reload_combo(select)` 回填——`_on_theme_activated` 内也补一次回填（直接调 handler 的测试路径 index 未必同步）。
- 色卡编辑落点 = `_apply_overrides(base_id, overrides)`（取色确认与测试共用）：**对比度未达标只提示不拦截**（即选即生效模型下用户自由优先，`_warn_contrast` 列前 3 项 + 总数；预览角标同步显红）。预览 mock 与页面 chrome 全部跟随**当前生效值**（theme.TOKENS）——改动即提交，生效值就是候选值。
- 取色对话框照 `recipelib/browser.py::_pick_color` 移植：非原生 QColorDialog + 中文 + 屏幕取色 + 「恢复默认」= 清该 token 覆盖项（对照值 = `resolve_tokens(base 链)` 的原值）。
- 取名保存弹窗：实例化 QDialog + `QDialogButtonBox(Save|Cancel)`（`localize_buttons` 把 Save→确认）+ `build_style_sheet()` 品牌样式 + `tool_fonts.apply`。
- 侧翼按钮显隐：恢复默认（仅自定义态、有覆盖才可用）/ 取名保存（仅自定义态且有覆盖）/ 删除主题（仅用户命名主题态）。内置预设态三钮全隐。
- 色块标记：被自定义覆盖的 token 色块描边 2px ACCENT；hex 标签即时刷新。

## 坑表

1. **str.format 与 qss.render 两种模板语义别混**：`{TOKEN}`+`{{}}` 转义 → str.format（package/videoseq/recipelib/automation 的 `_EXTRA_QSS_TEMPLATE`）；`{TOKEN}`+CSS 花括号原样 → qss.render / render_with（home、settings `_PAGE_QSS`/`_PREVIEW_QSS`）。模板必须原始形态、format/render 在 builder 现做——烤死成品串会让主题切换失效。
2. **qss.render_with(tokens, template)**：候选表直渲不碰全局；CHECK_*_ICON 自动补；未登记 token KeyError。
3. **THEMES 注册表约束**：预设 hex 只许写进 theme.py（token lint）；**不往 `TOKENS` 增删键**（docs `:root`↔TOKENS 键集契约在 test_about_sync）；新增预设只追加条目 + `check_themes` 会跑每预设对比度（预设是交付的一部分，曜黑橙的 `TEXT_2 #9aa8b2` 因此从 svg 原值 `#8B9AA5` 提亮一档过 7.0 门槛）。
4. **对比度配对三处同源**：`appearance._CONTRAST_PAIRS`（运行时提示 + check_themes 预设校验）与 `tests/test_theme_tokens.py::check_contrast`（默认值守卫）——增删必须同步。
5. **JsonStore 迁移一次性**：见 v1 迁移坑（上文）。
6. **下拉即选即生效的对比度权衡**：预设出厂前经 `check_themes` 全配对校验；用户自定义靠提示不拦截——如需恢复"拦截"，在 `_apply_overrides` 里对 `contrast_report` 结果 return 即可（历史版本曾拦截，2026-12 用户拍板改为即时生效 + 提示）。
7. **`htRole` 必须先于 `setStyleSheet`**（dialogs 同款坑）：预览 mock 的 primary/ghost 按钮构造期先 setProperty。
8. **可编辑 token 只有 22 个**（`appearance.EDIT_GROUPS`：底色层级 6 / 文字 4 / 强调与动作 6 / 反馈 6，条目为 `(token, 显示名, 用途说明)` 三元组——显示名按「用在哪个区域/干什么」命名，不写品牌词（2026-12 用户拍板），用途说明进 tooltip）；扩可编辑面改 `EDIT_GROUPS`（smoke 断言 22 个键同步改，注意三元组解包）。布局填满（2026-12 两轮反馈定稿）：外观页卡片**双向填满**——色块条横向 Expanding 撑满格子、卡内行列均 setRowStretch/ColumnStretch 分布、标签纵向 Fixed + 单元尾部 addStretch（名称/hex 紧贴色条，QLabel 纵向 Preferred 会参与分余量把间距撑开）；设置窗口 `setMaximumSize(1280, 760)` 兜住上限（内容按此区间设计，再大只产空白）。**预览面板 = Home 主页布局的静态仿样**（2026-12 用户拍板，替代迷你工具窗）：`_PreviewMock` 照 home/window.py 结构（侧栏导航/工具图谱：标题搜索 + hero 条 + 分类 chips + 工具卡 + 节点快捷操作），全部 QFrame/QLabel/未接线按钮零交互，选择器与 home `_EXTRA_QSS` 同名同构、字号按面板比例缩小；不随主页工具增减更新；预览列宽 330（卡片单列纵排保证名称完整，侧栏用中文短名）。侧栏分类项走 `_CATS_QSS`；左 16px 呼吸感。**Qt 陷阱（像素探针实证）**：`::item` 的 padding 只在该状态**显式设置了 background** 时才参与盒子模型——基础表给普通态只设 color（无背景）→ padding 整块被忽略（文字 x=3），选中态因带 ACCENT_SOFT 背景而生效（x=19）→ 点选瞬间文字跳 16px。修复 = 普通态显式 `background-color: transparent` + 两状态各自写同一组 padding。**选中效果与主页侧栏一致**（2026-12 用户拍板）：ACCENT 3px 左条 + ACCENT_SOFT 底 + 文字提亮——左条在两状态用同宽边框占位（普通态透明）、padding 相应减 3，保证文字零位移（注意：探针按「首个非背景像素」取列时，选中行整行有底色，取到的是背景边缘而非文字，需取样行内背景色再比对）。预览列宽 380、设置窗口最小宽 980（默认 980×600）；色块名最长 5 字（卡片底/按钮底/输入框底/渐变顶/焦点边框——完整说明在 tooltip），保证窄窗口 3 列网格不裁字。
9. **预设限定暗色家族**：勾选框 PNG 指示器、品牌多彩 SVG 是烤死资产，亮色主题需另行生成配套素材。
10. **Recipe 内容色不随 chrome**（RECIPE_PALETTE/卡片色/标签色是用户数据）；MPlay 零足迹。
11. **窗口加宽**：设置窗口 880×560 容外观页；嵌入 Home 共用页面类，min 640。

## 测试接缝

- `tests/smoke_test.py` 设置窗口段外观块：下拉清单三态（内置×2+自定义）/ 点选曜黑橙立即提交 TOKENS+落盘+hex 跟随 / `_apply_overrides` 落自定义草稿+派生跟随+base 底色 / `save_custom_as` 落 user_themes+下拉多一项 / `delete_theme` 激活态回落 base / `_on_reset_custom` 清空 / 对比度未达标提示（不拦截）/ 清理重放 / refresh_windows 失效项安全。
- `tests/test_theme_tokens.py::check_themes`：THEMES 键值合法 + 默认主题恒等 + **每预设对比度全过**。
- 无头探针（appearance.json 迁移/删除回落等）直接调 `ui.appearance`（纯 Python 无 Qt）。
