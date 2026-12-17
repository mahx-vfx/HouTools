# About 离线使用手册（docs/index.html）

适用：`houtools/tools/about_houtools.py`（主菜单 About HouTools → `os.startfile` 默认浏览器）、`docs/index.html`、`docs/brand.md`、`docs/assets/hero.jpg`、`docs/about_shots/`、`tests/test_about_sync.py`、`tests/gen_about_shots.py`。

## 定位与硬约束

- 离线使用手册：**零外部网络资源**——样式/JS 全内联、字体本地 woff2（`docs/fonts/DingTalk-JinBuTi.woff2`）、图片本地；不引 CDN/在线字体/远程图片。`tests/test_about_sync.py::check_offline` 守卫，另有 smoke 断言无外部 `http` 引用。无互联网工作站可直接打开。
- 页面内容以工具的实际行为为准；条目名照抄工具内实际选项文字（如「打开DW」）。README 只保留简短功能概览，完整说明维护在本页面；只有结构变化才更新 AGENTS.md 索引。
- **`:root` 变量集被测试锁死**：页面不得新增自定义 CSS 变量；`theme.TOKENS` ↔ `:root` 的键集契约由 `check_css_tokens` 校验，内联 SVG 色值也走 token 校验。品牌规范见 [../docs/brand.md](../docs/brand.md)。
- 路径走 `constants.PROJECT_ROOT`（不依赖 cwd）；页面缺失时状态栏 Error 提示，不抛异常。

## 版式

- 三栏：吸顶顶栏（字标 + 右端快捷 nav + 回到顶部）+ 左侧工具目录（分组 + 输入框筛选）+ 中间正文（轮播 + 章节平铺）+ 右侧当前章节小节导航。
- **右栏 TOC 由 JS 从正文 `section > h3[id]` 运行时派生**，禁止硬编码第三份目录；`check_toc_derivation` 锁定。≤1200px 降级为章节内 `.ds-sec-sub` 小节条。
- **左栏目录是页面第一个 `<nav>`**：`check_anchors` 取其 `href` 序列，必须与章节顺序完全一致；顶栏快捷 nav 是 `<div>`，不参与。
- 新增章节须同步维护：左栏目录 / `MENU_ITEM_TO_SECTION`（页面专有章节登记 `PAGE_ONLY_SECTIONS`）/ 正文 `h3[id]`。四份菜单 XML（三份主程序 + `MainMenuMPlay.xml`）的 `scriptItem` ↔ 手册章节覆盖由 `check_menu_coverage` 断言。
- `check_dialog_structure` 另锁全页 div 配平与打赏弹窗闭合位置；`check_a11y` 校验 landmark/替代文本/键盘可达。

## 顶栏液态玻璃

- 顶栏全宽拉通，玻璃材质 = 栏内 **hero.jpg 双层背景副本**（`.lg-replica` 内的两份 `<image href="assets/hero.jpg">`）：
  - 底层 `lg-frost` = blur5 + 提饱和 1.4（中间毛玻璃）；
  - 顶层 `lg-rimsharp` = blur1 + 提饱和 1.5 + 暗染色矩阵（rgb×0.62 + 墨色抬升），**无位移滤镜、纯几何压缩**：JS 把副本按比例向栏垂直中心压缩绘制，边缘从玻璃外约 39px 采样弯入，形成可见厚度带/真实弯曲；`mask="url(#lg-rim)"` 环形遮罩只露边缘带。
- **位移场必须是平滑几何**：`feTurbulence` 噪声（雾感）、`feImage` 贴图、`backdrop-filter:url()` 均已实测失败弃用。SVG 元素滤镜全浏览器支持（lg-frost / lg-rimsharp 走这条）。
- 底部亮边独立 `.ds-top::after` 层 + 水平 mask 调制亮度：mask 的 17 个 stop 按 hero.jpg 顶栏背景条带逐桶实测亮度生成（暗部 α 低、亮部峰值 α 高）。**换 hero 图必须重新采样 stops 并同步 JS 里的 `IW/IH`**，不能只手写固定渐变。
- **副本渐隐让位**：hero 的 DOM 正文滑入栏下后，静态 hero.jpg 副本不再对得上玻璃后的真相；JS 按 hero-inner 顶边 + paddingTop 计算临界点，在 60px 滚动距内把副本与 tint 渐隐，让位给栏自身的 `backdrop-filter` 实时毛玻璃让真内容透出（`.lg-live` 同时把底部亮边切回均匀暗态）。
- 滚过 hero 无 `.lg-on` 时整条等比减暗 .18。
- 仓库地址玻璃卡 `.repo-glass` 同款：卡内 `<svg class="lg-replica-box">` 双层副本 + 同一枚 `lg-rim` 环形遮罩（rx=10），JS 用 `getBoundingClientRect` 把 hero 背景图映射到卡片自身坐标系；`.repo-glass` 必须 `position:relative; z-index:0`（负 z 子元素需要堆叠上下文）+ `overflow:hidden`（副本随圆角裁切）。
- **坑：SVG 替换元素 `position:absolute; inset:0` + auto 宽高会落回固有 300×150**，必须显式 `width/height:100%`。副本/染色层 `z-index:-1`：压在栏底色之上、内容之下（`.ds-top` sticky + z-index 自成堆叠上下文）。滤镜取值不要用 `#hex`（规避 svg-hex 检查；`stop-color` 用 `white/black` 关键字）。
- 顶栏 scrollspy：当前章节标品牌橙下划线；「工具」= Automation 章起、「安装」章止，外链永不激活；页底钳制避免末章顶边够不到触发线；点击即时命中并锁住激活态，滚动停 180ms 后交还位置重算。hover 规则必须写 `.ds-top .ds-nav a:hover`（`.ds-nav` 是 div，元素选择器 `nav` 永不命中）。

## Hero 主视觉

- `docs/assets/hero.jpg`：1344×756 / 1.78:1 / JPG q4 ≈135KB，黑金工业基座 + 发光球体机械结构 + 品牌橙光线、左侧 40% 留暗部压字、图内不烤文字、体积 ≤600KB（2026-12-17 换图，源图保留在个人 Pictures 目录）。
- 不预裁：`cover` 随窗口自适应取带，`background-position: center 45%`；桌面仅两处结构性渐变（横向左缘护字 .88 → .6@30% → 0@47%，文字列外不碰图；纵向底边 78% 起窄渐隐）。≤900px 单列布局恢复整幅护底。
- 字标用固定 PNG `docs/brand/houtools-wordmark.png`（由定稿矢量 `python3.13libs/houtools/icons/houtools-wordmark.svg` 3× 渲染为 1266×150；不依赖 woff2 加载，版本胶囊零位移、无黑闪）；其余品牌标题 woff2 `font-display:block`（`swap` 会回退字跳换）。

## 轮播与截图

- 真实窗口截图在 `docs/about_shots/`：`tests/gen_about_shots.py` 离屏生成 home / videoseq / recipe / package / rules / batch 六张（QApplication 暗色 QPalette + 打桩演示数据；rules/batch 2026-12-14 起入镜，shot_batch 进程内补 `HFS` 防 hython 下拉挂 htInvalid 红框）。README 界面表格与手册轮播引用同一目录，重生成即两处同步生效。
- `CURATED_SHOTS = ("hdr.png",)`：提供的固定资产，脚本只校验在位、**绝不重新生成**；`test_about_sync.check_curated_shots` 泛化校验全部登记项（守卫只锁 hdr）。截图缺失/保存失败脚本退出非零。automation.png 曾是用户实机图（等真机补图会滞后 UI），2026-12-14 起改离屏生成（`shot_automation`，EXTERNAL_RUN + 无头模式下拉 + 演示配置下拉），随发版流程自动重截。
- 轮播为原生 JS（自动播放 / hover 暂停 / 显式暂停按钮 / 箭头 / 圆点 / 触摸滑动；`prefers-reduced-motion` 时默认不自动播放，`aria-pressed` 反映状态）。网络编辑器场景离屏截不了的新工具，按 880×320 内联 SVG 示意补一张，色值只能取 `theme.TOKENS`。
- **`mplay-sequence-to-mp4`（MPlay）按约定不配截图、不进工具速览轮播**：该功能无需图片展示，正文说明足够；`check_anchors` 只要求章节存在，不要求每个章节都有 slide。
- `gen_about_shots` 在首个 houtools import 前隔离 `HOUTOOLS_SETTINGS_DIR` 并打桩 `_SCAN_INDEX`，防演示快照覆盖真实 `hdr_scan_index.json`。

## 同步检查（改页面/发版/改 token/增删菜单项/换截图后必跑）

```
python tests/test_about_sync.py      # 版本 / :root token / 锚点 / 菜单覆盖 / 资源孤儿 / 离线 / a11y / TOC 派生 / 弹窗结构
python tests/test_theme_tokens.py    # token lint + 对比度
python tests/smoke_test.py           # 附带无外部 http 引用断言
```

版本号只改 `python3.13libs/houtools/__init__.py`（无 `v`）与 `docs/index.html` 头部横幅（带 `v`），`check_version` 校验一致；发版全流程走 `.agents/skills/houtools-release`。
