# HouTools 品牌手册（Brand Guide）

**产品名**：HouTools（一个词，H/T 大写；不写 Hou Tools / Houtools）。
**方向**：午夜石墨工作台——石墨层级、品牌橙强调、深砖动作面 + 冰蓝动作字、
电光蓝信息反馈、1.5px 精确线条、克制动效。
**原则**：同一套品牌，不同密度；品牌橙是选中/强调/警示色，不做背景色，
也不直接做动作面（单屏橙色 ≤ ~10%）；动作面固定深砖底 + 浅冰蓝字；
品牌来自系统（颜色/字阶/间距/圆角/图标一致），不来自装饰。

> 唯一 token 源：`python3.13libs/houtools/ui/theme.py`。
> 改品牌只改 token，不在各窗口重写颜色。除该文件外，Python UI 代码不得写裸 hex。

---

## 1. 色彩（Option A：石墨 + 品牌橙 + 深砖/冰蓝动作 + 电光蓝信息）

| Token | 值 | 用途 |
|---|---|---|
| `INK_1000` | `#05090c` | 窗口外缘 / About/docs 主背景 |
| `INK_950` | `#0b1115` | 窗口底 / 工作区落点 |
| `INK_900` | `#182126` | 卡片 / 列表 / 分组底 |
| `INK_850` | `#1a252b` | 控件 / hover / 弹层 / Toast 底 |
| `INK_800` | `#22323d` | 强 hover / 次级按钮 hover |
| `WINDOW_TOP` | `#151d22` | 窗口渐变起始（`WINDOW_TOP` → `INK_950`） |
| `FIELD` | `#080e12` | 输入框 / 表格 / 下沉面板 |
| `DISABLED` | `#10171b` | 停用行 / 停用按钮 |
| `SYSTEM` | `#02070a` | 系统标题栏（Houdini/Qt 提供，示意图用） |
| `LINE` | `#2b373e` | 1px 常规边框 |
| `LINE_SOFT` | `#202a30` | 卡片细边 / 弱分隔（Home 快捷卡） |
| `LINE_STRONG` | `#3a4b54` | hover 边框 / 分隔 |
| `TEXT` | `#e9edef` | 标题 / 正文 |
| `TEXT_2` | `#c3cdd1` | 说明 / 标签 |
| `TEXT_3` | `#909ba1` | 提示 / 占位 |
| `TEXT_4` | `#657178` | 禁用 |
| `ACCENT` | `#ff5c38` | 选中 / 强调 / 关键值 / 警示；不做大面积背景 |
| `ACCENT_HOVER` | `#ff7454` | 强调 hover |
| `ACCENT_PRESSED` | `#e64a2a` | 强调 pressed |
| `ACCENT_SOFT` | `rgba(255,92,56,.12)` | 选中行底 / tab 底 |
| `ACCENT_SOFT_STRONG` | `rgba(255,92,56,.22)` | 强选中 / 勾选 hover |
| `ACCENT_LINE` | `rgba(255,92,56,.35)` | 选中描边 / 弱强调 |
| `ACCENT_FILL` | `#c93b23` | 主按钮 / 已勾选常态底（深砖，冰蓝字过 AA） |
| `ACCENT_FILL_PRESSED` | `#a9321e` | 主按钮 / 已勾选按下 |
| `ON_ACCENT` | `#e6f7ff` | 动作面文字 / 勾选符号（浅冰蓝） |
| `INFO` | `#0297de` | 链接 / 输入焦点 / 进度 / 成功反馈 |
| `INFO_HOVER` | `#33b3f2` | 链接 hover / 滑块 handle hover |
| `INFO_SOFT` | `rgba(2,151,222,.14)` | 信息底 |
| `INFO_LINE` | `rgba(2,151,222,.42)` | 信息描边 |
| `SUCCESS` | `#0297de` | 成功 / 完成 / 进度（与 INFO 同色相） |
| `SUCCESS_TEXT` | `#6cc6f5` | 深色底成功文字 |
| `WARNING` | `#ff8a5c` | 警告 / 待处理（橙家族） |
| `WARNING_TEXT` | `#ffb49e` | 深色底警告文字 |
| `ERROR` | `#f5222d` | 错误 / 危险边框（红，独立于品牌橙） |
| `ERROR_TEXT` | `#ff7875` | 深色底错误文字 |
| `FOCUS_RING` | `#0297de` | 输入 / 主按钮焦点环 |
| `GRID_LINE` / `GRID_DOT` | `#0e3a4a` / `#0297de` | 仅品牌背景网格 |

规则：

- 主按钮 = `ACCENT_FILL` 深砖底 + `ON_ACCENT` 浅冰蓝字（对比度 4.62 过 AA）；
  悬停**不改底色**（任何底色变亮都会压低文字对比——「提亮/点亮底色」方案
  实测否决），点亮感由边缘 `ACCENT` 亮橙描边表达（About 页另加外发光光
  晕），文字像素级不变；按下压深 `ACCENT_FILL_PRESSED`（文字对比度更高，
  方向安全）。品牌亮橙 `#ff5c38` 不承载文字——选中高亮文字用墨黑
  `INK_1000`（约定：功能性观感优先）。
- 动作面统一深砖/冰蓝：主按钮、勾选框已选态、破坏性确认按钮同语言；
  品牌橙只做描边、选中底、标签点与警示。
- Info 语义 = `INFO` 电光蓝，只用于链接 / 输入焦点 / 进度 / 成功反馈
  （以及与之同色的文本拖选）；不铺大面积 chrome。`SUCCESS` 与 `INFO`
  同色相，不再引入绿色语义（曜黑橙预设的薄荷绿成功色是显式给出的例外）。
- 警告 = 暖橙家族（`WARNING` / `WARNING_TEXT`）；错误 = 红（`ERROR` /
  `ERROR_TEXT`，与品牌橙解耦：同色时「选中/强调」与「出错」分不清；
  错误色是独立语义色，不随强调色派生，两套内置预设统一继承）。
- 文本拖选 = `INFO` 电光蓝底 + `ON_ACCENT` 冰蓝字（约定：与输入框激活态边框同色）；列表行高亮仍是品牌橙
  （`ACCENT_SOFT` / palette `Highlight`），不随拖选走。
- 蓝 `#0d6399`、紫 `#8a5cf5` 已从 UI chrome 退役；只允许作为 Recipe 用户内容色
  （8 色板：`theme.RECIPE_PALETTE`）。
- 状态不能只靠颜色：必须同时有图标或文字。
- 错误文字用 `ERROR_TEXT`，错误图标/边框用 `ERROR`。

---

## 2. 字体

| 角色 | 字体 | 字号 / 字重 | 用途 |
|---|---|---|---|
| `brand` | DingTalk JinBuTi（随包 TTF） | 15–24px / 600 | 仅品牌资产：docs 首页字标、README 头图、品牌手册 |
| `ui` | **Alimama ShuHeiTi Bold**（随包 TTF，单一 Bold 字面） | 11–13px / 700 | 全部工具面板：参数、列表、按钮、输入、正文 |
| `mono` | Consolas | 11–12px / 400 | 仅代码编辑器/代码块（面板路径保持 UI 字，不单独改 mono） |
| `doc` | **Alimama FangYuanTi VF**（随包 TTF） | 15px / 400 | Recipe 文档正文与标题 |

- **工具面板字体固定为 Alimama ShuHeiTi Bold**——操作界面以功能性与清晰度为先，
  面板继续用品牌统一前的阿里妈妈数黑体 Bold；只有品牌资产（docs 字标、
  README 头图、品牌手册）使用钉钉进步体。
- 字号阶梯：`11 caption / 12 dense / 13 body / 15 section / 18 window title / 24 hero`；
  行高 `16/18/20/24/28/32`。
- 字重只用 400/500/600；正文不用 700。
- 中文不加字距；英文产品名/工具名可加 `0.04–0.08em`。
- 产品字标以定稿矢量 `icons/houtools-wordmark.svg`（422×50 透明底；HOU 象牙白 `#F6F3ED`、TOOLS 橙色渐变，几何切角骨架）为准，不再用字体排字；Home 顶栏经 `ui.icons.svg_pixmap` 等比渲染（高 13px），渲染失败才回退旧两色文本。
- **About 页字标使用固定尺寸 `docs/brand/houtools-wordmark.png`（由 `icons/houtools-wordmark.svg` 3× 渲染为 1266×150），不依赖运行时字体加载**：避免布局等待字体加载造成版本胶囊位移/黑闪；图片有明确宽高（`1266×150`），布局零位移。
- 品牌字缺失时回退阿里妈妈数黑体 Bold（文件保留），再回退系统 UI 字。
- **逐控件 `setFont` + QApplication ChildAdded 兜底不可退化为父子继承**：
  Houdini 在应用层给控件类设了 SideFX 字体，压过继承。

代码入口：

```python
from houtools.ui import fonts
fonts.apply(window)                  # 整窗 UI 角色
fonts.apply_role(widget, fonts.ROLE_BRAND)   # 仅品牌资产字标
fonts.apply_role(widget, fonts.ROLE_MONO)    # 仅代码编辑器/代码块
```

---

## 3. 间距 / 圆角 / 边框 / 图标 / 动效

| 项 | 值 |
|---|---|
| 基准 | 4px；间距 4 / 8 / 12 / 16 / 24 |
| 窗口内边距 | 16 |
| 控件高 | 28（紧凑 24） |
| 行高 | 30 |
| 圆角 | 控件 4 / 卡片面板 8 / 对话框 12 / 胶囊 999 |
| 边框 | 常规 1px；选中/焦点 2px |
| 图标 | 24 网格、1.5px 描边、圆角端点；14/16/20/24 四档 |
| 动效 | hover/press 120ms；面板 180ms；OutCubic；不弹跳、不无限漂移 |
| 焦点 | 选中/强调 2px `ACCENT` 边框（QSS 无 outline）；输入与主按钮焦点环 2px `FOCUS_RING`（电光蓝） |
| 阴影 | 工作区不用重阴影；浮层 1px 边框 + 轻手绘阴影 |

图标规则：

- 侧栏图标默认 `TEXT_2`/`TEXT_3`；选中 `ACCENT`。
- 收藏星用 `ACCENT` 橙系；高版本警告角标用 `WARNING`。
- 官方 Houdini 图标只作为 Recipe 卡片水印（0.18–0.22 透明度），不进 chrome。
- 产品图标 = `icons/brand_product.svg`（**产品标源稿** `docs/brand/houtools-logo.svg`——天圆地方：立体橙色六边形方框内嵌白球与橙色圆环，1024×1024。图标文件只把 viewBox 裁到内容区（`104 104 816 816`），图形零改动；改标先改源稿。UI 线稿图标仍是 1.5px 单色规则，brand_product 是唯一的多彩品牌标例外。