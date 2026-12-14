"""Generate real-window screenshots for the About page carousel (offline).

Runs headless (QT_QPA_PLATFORM=offscreen) with Houdini's bundled Python.
Instantiates the generated tool windows with stubbed demo data and grabs
each to docs/about_shots/*.png. Never touches the real settings/ (all
stores are patched to temp dirs).

docs/about_shots/hdr.png is a curated, user-supplied screenshot: it is
verified but NEVER regenerated here (see CURATED_SHOTS). Re-run whenever
one of the generated tool windows' UIs changes.

Usage:
    "C:/.../python313/python.exe" tests/gen_about_shots.py
"""

import atexit
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# offscreen 平台用 QBasicFontDatabase，只认 QT_QPA_FONTDIR 指向的字体目录，
# 缺省路径不存在时私有字体缺字形（如 •）无系统回退、渲染成豆腐块——指到
# 系统字体目录，回退行为贴近真实会话（真实会话同样靠系统字体回退补 •）
os.environ.setdefault("QT_QPA_FONTDIR",
                      os.path.join(os.environ.get("WINDIR", r"C:\Windows"),
                                   "Fonts"))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python3.13libs"))

# settings 目录隔离：必须在首个 houtools import 之前设置（同 smoke_test
# 的约定，constants 在 import 期定值）。此前只有窗口级 _SETTINGS 打了桩，
# 模块级 JsonStore（如 HDR 的 _SCAN_INDEX）会写进真实配置目录——演示库
# 快照覆盖真实 hdr_scan_index.json 后下次打开要全量重扫；异常退出还会
# 留下 _about_shots_*.json 残件
_TMP_SETTINGS = Path(tempfile.mkdtemp(prefix="about_shots_cfg."))
os.environ["HOUTOOLS_SETTINGS_DIR"] = str(_TMP_SETTINGS)
atexit.register(lambda: shutil.rmtree(_TMP_SETTINGS, ignore_errors=True))


def _find_houdini_root() -> Path:
    env = os.environ.get("HFS")
    if env and (Path(env) / "python313").exists():
        return Path(env)
    for base in (Path(r"C:\Program Files\Side Effects Software"),
                 Path(r"D:\Program Files\Side Effects Software")):
        if base.is_dir():
            for candidate in sorted(base.glob("Houdini 22.0*"), reverse=True):
                if (candidate / "python313").exists():
                    return candidate
    raise SystemExit("Houdini 22.0 python313 not found")


HOUDINI_ROOT = _find_houdini_root()
_pyside_dir = HOUDINI_ROOT / "python313" / "lib" / "site-packages-forced"
if _pyside_dir.exists():
    sys.path.append(str(_pyside_dir))
_qt_bin = HOUDINI_ROOT / "bin"
if _qt_bin.exists():
    os.add_dll_directory(str(_qt_bin))

# BatchWindow 构造即校验 hython 存在性：隔离环境读不到 Automation 配置、
# $HFS 未设置时首项 data 为空 → 下拉挂 htInvalid 红色警示框，截图不该
# 带警示态——进程内补上 HFS 让首项解析到真实安装路径
os.environ.setdefault("HFS", str(HOUDINI_ROOT))

OUT_DIR = ROOT / "docs" / "about_shots"
OUT_DIR.mkdir(parents=True, exist_ok=True)
SHOT_W, SHOT_H = 1080, 620

# 用户提供的精修展示图：只校验在位，不参与离屏重生成。
# 删掉或改坏时脚本会失败，提醒从源图/版本库恢复，绝不回退到合成截图。
# hdr.png = 用户精修的 HDR Library 图（唯一固定资产）。
# automation.png 曾是用户实机图；2026-12-14 起改离屏生成（shot_automation，
# 覆盖 12-13 新增的执行模式下拉）——CURATED_SHOTS 只剩 hdr.png。
CURATED_SHOTS = ("hdr.png",)

from PySide6 import QtGui, QtWidgets  # noqa: E402
from unittest.mock import patch  # noqa: E402

import houtools.core.settings  # noqa: E402


def _settle(win, ms=350):
    """Pump the event loop so the window lays out and paints fully."""
    end = time.time() + ms / 1000.0
    while time.time() < end:
        QtWidgets.QApplication.processEvents()
        time.sleep(0.02)
    QtWidgets.QApplication.processEvents()


def _grab(win, name):
    _settle(win)
    pm = win.grab()
    out = OUT_DIR / name
    ok = pm.save(str(out), "PNG")
    print("shot %-14s %sx%s -> %s (%s)" % (
        name, pm.width(), pm.height(), out, "ok" if ok else "FAIL"))
    return ok


# -------------------------------------------------------------------
# 1b) Home — Python Panel 界面（工具图谱）
# -------------------------------------------------------------------
def shot_home(tmp: Path):
    from houtools.home.window import HomeWindow

    win = HomeWindow()
    win.resize(SHOT_W, 780)
    win.show()
    _settle(win, 400)
    ok = _grab(win, "home.png")
    win.deleteLater()
    return ok


# -------------------------------------------------------------------
# 2) Video to Sequence — plain instantiation
# -------------------------------------------------------------------
def shot_videoseq(tmp: Path):
    from houtools.videoseq.window import _VideoToSequenceWindow

    win = _VideoToSequenceWindow()
    win.resize(SHOT_W, SHOT_H)
    win.show()
    _settle(win, 400)
    ok = _grab(win, "videoseq.png")
    win.deleteLater()
    return ok


# -------------------------------------------------------------------
# 3) Recipe Library — stubbed store, gradient thumbnails, metadata
# -------------------------------------------------------------------
def shot_recipe(tmp: Path):
    from houtools.core.settings import JsonStore
    from houtools.recipelib import metadata as rl_meta
    from houtools.recipelib import browser as rl_browser
    from houtools.recipelib import codeblock as rl_code
    from houtools.recipelib import store as rl_store

    store = JsonStore("_about_shots_rl.json", defaults=dict(rl_meta._DEFAULTS))
    thumbs = tmp / "rl_thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    codelib = tmp / "vex_python_lib"

    infos = [
        rl_store.RecipeInfo(name="mahx::karma_pyro_setup",
                            label="Karma Pyro Setup", category="tool",
                            submenu="HouTools", net_category="Sop"),
        rl_store.RecipeInfo(name="mahx::dome_light_rig",
                            label="Dome Light Rig", category="tool",
                            submenu="HouTools", net_category="Lop"),
        rl_store.RecipeInfo(name="mahx::flipbook_cam",
                            label="Flipbook Cam", category="tool",
                            submenu="", net_category="Sop"),
        rl_store.RecipeInfo(name="mahx::vend_frost_material",
                            label="Frost Material", category="node",
                            submenu="Materials", net_category="Sop"),
        rl_store.RecipeInfo(name="mahx::usd_layer_stack",
                            label="USD Layer Stack", category="tool",
                            submenu="USD", net_category="Lop"),
        rl_store.RecipeInfo(name="mahx::cache_wedge",
                            label="Cache Wedge", category="tool",
                            submenu="HouTools", net_category="Sop"),
    ]
    palette = ["#ff5c38", "#e2571b", "#f2a33c", "#45b06e",
               "#2e8b57", "#d16a7a"]

    with patch.object(rl_meta, "_SETTINGS", store), \
         patch.object(rl_meta, "THUMBS_DIR", thumbs), \
         patch.object(rl_meta, "get_lib_dirs",
                      return_value=["X:/demo_lib"]), \
         patch.object(rl_browser.store, "list_recipes",
                      side_effect=lambda lib_dirs=None:
                          list(infos) if lib_dirs else []), \
         patch.object(rl_code, "CODELIB_ROOT", codelib):
        for info, color in zip(infos, palette):
            pm = QtGui.QPixmap(256, 169)
            pm.fill(QtGui.QColor(color))
            painter = QtGui.QPainter(pm)
            painter.setPen(QtGui.QPen(QtGui.QColor(0, 0, 0, 70)))
            for i in range(6):
                painter.setBrush(QtGui.QBrush(QtGui.QColor(
                    255, 255, 255, 18 + i * 6)))
                painter.drawEllipse(i * 40 - 20, 40 + i * 12, 120, 90)
            painter.end()
            rl_meta.set_thumb_from_file(info.name, _save_tmp_png(tmp, pm))
            rl_meta.set_color(info.name, color)
            if info.name.endswith(("pyro_setup", "frost_material")):
                rl_meta.set_favorite(info.name, True)
        rl_meta.set_display_name(infos[1].name, "穹顶灯光装备")
        rl_meta.set_tags(infos[0].name, ["pyro", "常用"])
        rl_meta.set_tags(infos[3].name, ["材质", "预览"])

        # 代码块打桩:两个语言各一块(卡片缩略图 = 代码高亮渲染),
        # 展示侧栏「代码块」段与代码卡片
        rl_code.save_code("packed_normal", "vex", """\
// 把 @N 转成 packed 朝向(@orient)
vector n = normalize(v@N);
vector up = {0, 1, 0};
if (abs(dot(n, up)) > 0.99) up = {1, 0, 0};
vector axis = cross(up, n);
p@orient = quaternion(axis, n);
""")
        rl_code.save_code("batch_rename", "python", """\
# 按前缀批量重命名选中节点
import hou

prefix = "sim_"
for node in hou.selectedNodes():
    node.setName(prefix + node.name())
print("renamed %d nodes" % len(hou.selectedNodes()))
""")
        rl_meta.set_display_name("batch_rename", "批量重命名")
        rl_meta.set_tags("packed_normal", ["vex", "常用"])
        rl_meta.set_tags("batch_rename", ["python"])
        rl_meta.set_color("packed_normal", "#45b06e")

        win = rl_browser._RecipeLibraryWindow()
        win.resize(SHOT_W, SHOT_H)
        win.show()
        win.reload()
        # 选中第一张卡：截图同时展示预览/元信息/标签面板
        if win.list.count():
            win.list.setCurrentRow(0)
        _settle(win, 500)
        ok = _grab(win, "recipe.png")
        win.deleteLater()
    store.path.unlink(missing_ok=True)
    return ok


# -------------------------------------------------------------------
# 4) Package Project — 6 列预览表里塞一组演示引用（真实窗口 UI）
# -------------------------------------------------------------------
def shot_package(tmp: Path):
    from houtools.package import collect as pkg_collect
    from houtools.package import paths as pkg_paths
    from houtools.package.window import PackageProjectWindow

    def ref(kind, node, parm, raw, files, in_hip=False, token="",
            rewrite_dir=False):
        return pkg_collect.Ref(
            kind=kind, node_path=node, parm_name=parm, raw=raw,
            abs_path=raw, files=files, in_hip=in_hip, token=token,
            rewrite_dir=rewrite_dir)

    frames = ["D:/shots/SA01/geo/cache.%04d.bgeo.sc" % n
              for n in range(1001, 1025)]
    udims = ["D:/proj/tex/diffuse.%d.exr" % n for n in range(1001, 1004)]
    refs = [
        ref("input", "/obj/geo1/file1", "file",
            "$HIP/geo/hero_base.bgeo.sc",
            ["D:/shots/SA01/geo/hero_base.bgeo.sc"], in_hip=True),
        ref("input", "/obj/geo1/shop_material1", "texture",
            "D:/proj/tex/albedo.exr", ["D:/proj/tex/albedo.exr"]),
        ref("output", "/out/karma1", "picture",
            "$HIP/render/shot.$F4.exr",
            ["D:/shots/SA01/render/shot.%04d.exr" % n
             for n in range(1001, 1004)],
            in_hip=True, token="$F4"),
        ref("output", "/obj/cache1", "basedir", "$HIP/geo/", frames,
            in_hip=True, token="$F4", rewrite_dir=True),
        ref("input", "/obj/geo1/principled1", "file",
            "D:/proj/tex/diffuse.<UDIM>.exr", udims,
            token=pkg_paths.UDIM_TOKEN),
        ref("input", "/obj/geo1/missing_tex", "file",
            "D:/proj/tex/missing_normal.exr", []),
    ]
    targets = [
        "$HIP/geo/hero_base.bgeo.sc",
        "$HIP/tex/D_proj_tex/albedo.exr",
        "$HIP/render/shot.$F4.exr",
        "$HIP/geo/",
        "$HIP/tex/D_proj_tex/diffuse.<UDIM>.exr",
        "$HIP/tex/D_proj_tex/missing_normal.exr",
    ]

    win = PackageProjectWindow(None)
    # 无 hou 会话：setText 会触发 _on_targets_changed → _base_dir()
    # → import hou 失败，改名期间先屏蔽信号（演示数据随后直接灌入表格）
    win._pkg_edit.blockSignals(True)
    win._pkg_edit.setText("shot_v001-pack")
    win._pkg_edit.blockSignals(False)
    win._refs = refs
    win._targets = targets
    win._checked = set(range(len(refs) - 1))   # 缺失行不勾选
    win._fill_table()
    # 2026-12-12 dade3fb 起状态合并为单一徽章（STATE_BADGES），_set_status
    # 已删除——此前沿用旧 API 会在这里 AttributeError 截断整套截图
    win._set_state_badge("scanned")
    win._set_hint("共 6 个引用 · 选中 5 · 待复制 31 个文件（128.4 MB）")
    win._apply_btn.setEnabled(True)
    win._log("[信息] 扫描完成：6 个引用，1 个缺失（打包时跳过）")
    win._log("[信息] 按文件类型归入 geo / tex / render，帧模板 $F4 原样保留")
    win.resize(1080, 680)
    win.show()
    _settle(win, 500)
    ok = _grab(win, "package.png")
    win.deleteLater()
    return ok


# -------------------------------------------------------------------
# 5) Pack Rules — 演示方案：纳入贴图/缓存/几何，排除超大文件，
#    缓存只带首帧、渲染输出只带指定帧（真实窗口 UI）
# -------------------------------------------------------------------
def shot_rules(tmp: Path):
    from houtools.package import profile as pkg_profile
    from houtools.package.rules_ui import RulesEditorWindow

    demo = pkg_profile.new_profile("农场提交瘦身")
    demo["default_unmatched_action"] = "exclude"
    include = pkg_profile.new_group("OR")
    include["conditions"] = [
        pkg_profile.new_condition("category", "eq", "tex"),
        pkg_profile.new_condition("category", "eq", "cache"),
        pkg_profile.new_condition("category", "eq", "geo"),
    ]
    demo["include_rules"] = [include]
    exclude = pkg_profile.new_group("AND")
    exclude["conditions"] = [
        pkg_profile.new_condition("size_bytes", "gt", 524288000)]
    demo["exclude_rules"] = [exclude]
    who_cache = pkg_profile.new_group("AND")
    who_cache["conditions"] = [
        pkg_profile.new_condition("category", "eq", "cache")]
    who_render = pkg_profile.new_group("AND")
    who_render["conditions"] = [
        pkg_profile.new_condition("category", "eq", "render")]
    demo["behavior_rules"] = [
        pkg_profile.new_behavior("缓存序列只带首帧",
                                 action_type="first_frame", who=who_cache),
        pkg_profile.new_behavior("渲染输出只带指定帧", action_type="frames",
                                 frames=[1001, 1041], who=who_render),
    ]

    win = RulesEditorWindow(profile=demo)
    # 默认 800 高会把行为规则卡截到折叠线下；940 让首条行为全貌入镜
    # （再高窗口比例就和其它 slide 拉开太多）
    win.resize(1280, 940)
    win.show()
    _settle(win, 500)
    # 跑一遍模拟验证：右栏数字卡片（纳入/排除/总数）与结果表格才有数据，
    # 徽章转「已验证」——空「未验证」态不像真实使用中的样子（用户反馈）
    win._on_simulate()
    _settle(win, 400)
    ok = _grab(win, "rules.png")
    win.deleteLater()
    return ok


# -------------------------------------------------------------------
# 6) Pack Batch — 演示队列 3 个工程 + 输出目录（真实窗口 UI）
# -------------------------------------------------------------------
def shot_batch(tmp: Path):
    from houtools.package.batch_ui import BatchWindow

    win = BatchWindow(None)
    win.add_hips([
        "D:/proj/kitchen_shot_v012.hip",
        "D:/proj/forest_env_v003.hip",
        "D:/proj/hero_char_v007.hip",
    ])
    win._output_edit.blockSignals(True)
    win._output_edit.setText("D:/proj/pack_out")
    win._output_edit.blockSignals(False)
    win.resize(1280, 780)
    win.show()
    _settle(win, 500)
    ok = _grab(win, "batch.png")
    win.deleteLater()
    return ok


# -------------------------------------------------------------------
# 7) Automation — 五种任务类型同框：按钮点击 / Flipbook / Webhook /
#    打开DW / 跨应用执行（含无头模式下拉），全部参数页一次入镜。
#    前身是用户实机图（CURATED），2026-12-14 起改离屏生成，随 UI 迭代重截
# -------------------------------------------------------------------
def shot_automation(tmp: Path):
    from unittest.mock import patch

    from houtools.automation.data_manager import AutomationDataManager
    from houtools.automation.window import AutomationWindow

    # 面板配置根接管到隔离目录 + 配置名改中性名：默认落真实 %TEMP% 且以
    # 真实主机名命名——主机名/用户目录进公开文档是隐私红线
    demo_base = tmp / "panel_cfg"
    demo_base.mkdir(parents=True, exist_ok=True)

    # hip 演示文件放 %PUBLIC%（真实存在 → 路径存在性检测不挂红框；路径
    # 文本不含用户名），拍完即删
    pub = Path(os.environ.get(
        "PUBLIC", os.environ.get("SystemDrive", "C:") + r"\Users\Public"))
    demo_dir = pub / "HouTools_demo" / "ext_hip"
    cfg_root = demo_dir / "HouTools_cfg" / "Automation_json"
    cfg_root.mkdir(parents=True)
    for name in ("CacheSubmit", "CacheSubmit_LQ"):
        (cfg_root / (name + ".json")).write_text(
            json.dumps({"tasks": [], "rev": 1}), encoding="utf-8")
    (demo_dir / "kitchen_shot_v012.hip").write_bytes(b"")

    try:
        with patch.object(AutomationDataManager, "_hip_base",
                          classmethod(lambda cls: str(demo_base))), \
             patch.object(AutomationDataManager, "config_hostname",
                          classmethod(lambda cls: "Workstation")):
            win = AutomationWindow()
            while len(win._slot_widgets) < 5:
                win._add_slot()
            slots = win._slot_widgets[:5]
            # 每个槽一种类型：0 按钮点击 / 1 Flipbook / 2 Webhook /
            # 3 打开DW / 4 跨应用执行（枚举序 = 页序）
            for i, slot in enumerate(slots):
                slot.findChild(QtWidgets.QComboBox,
                               "taskType").setCurrentIndex(i)
            slots[0].findChild(QtWidgets.QLineEdit, "parmPath").setText(
                "/obj/geo1/cache1/execute")
            slots[1].findChild(QtWidgets.QLineEdit,
                               "flipbookStartFrame").setText("1001")
            slots[1].findChild(QtWidgets.QLineEdit,
                               "flipbookEndFrame").setText("1041")
            slots[1].findChild(QtWidgets.QCheckBox,
                               "flipbookSaveToDisk").setChecked(True)
            slots[1].findChild(QtWidgets.QLineEdit,
                               "flipbookOutputPath").setText(
                "$HIP/FlipBook/$HIPNAME/$HIPNAME.$F4.jpg")
            slots[2].findChild(QtWidgets.QLineEdit, "webhookUrl").setText(
                "http://homeassistant.local:8123/api/webhook/hou_cache_done")
            hip = slots[4].findChild(QtWidgets.QLineEdit, "externalHipPath")
            hip.setText(str(demo_dir / "kitchen_shot_v012.hip"))
            hip.editingFinished.emit()  # 回车/失焦才枚举配置（不在逐键上）
            slots[4].findChild(QtWidgets.QComboBox,
                               "externalApp").setCurrentText("H22")
            slots[4].findChild(
                QtWidgets.QComboBox, "externalConfig").setCurrentText(
                "CacheSubmit")
            # 执行模式下拉（2026-12-13 新增）：选「无头模式」，截图体现最新 UI
            slots[4].findChild(QtWidgets.QComboBox,
                               "externalMode").setCurrentIndex(1)
            # 900 高会留下大片空白 stretch：实拍五槽内容约 460px，收到 500
            win.resize(760, 500)
            win.show()
            _settle(win, 500)
            _settle(win, 300)
            ok = _grab(win, "automation.png")
            win.deleteLater()
    finally:
        shutil.rmtree(demo_dir.parent, ignore_errors=True)
    return ok


def _save_tmp_png(tmp: Path, pm: QtGui.QPixmap) -> str:
    p = tmp / ("thumb_%d.png" % int(time.time() * 1000))
    pm.save(str(p), "PNG")
    return str(p)


def main():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    # 离屏环境没有 Houdini 的全局暗色样式,Qt 默认调色板是浅色的——
    # 未显式铺底的窗口(如 Automation 主背景)会发白,这里模拟品牌暗色
    # 主题（午夜石墨 + 品牌橙强调 + 深砖/冰蓝动作,与 ui/theme.py 同一套 token 色值）
    from houtools.ui import theme  # noqa: E402
    pal = app.palette()
    pal.setColor(QtGui.QPalette.Window,
                 QtGui.QColor(theme.color("INK_950")))
    pal.setColor(QtGui.QPalette.WindowText,
                 QtGui.QColor(theme.color("TEXT")))
    pal.setColor(QtGui.QPalette.Base, QtGui.QColor(theme.color("INK_900")))
    pal.setColor(QtGui.QPalette.AlternateBase,
                 QtGui.QColor(theme.color("INK_850")))
    pal.setColor(QtGui.QPalette.Text, QtGui.QColor(theme.color("TEXT")))
    pal.setColor(QtGui.QPalette.Button,
                 QtGui.QColor(theme.color("INK_850")))
    pal.setColor(QtGui.QPalette.ButtonText,
                 QtGui.QColor(theme.color("TEXT")))
    pal.setColor(QtGui.QPalette.PlaceholderText,
                 QtGui.QColor(theme.color("TEXT_4")))
    pal.setColor(QtGui.QPalette.Highlight,
                 QtGui.QColor(theme.color("ACCENT")))
    pal.setColor(QtGui.QPalette.HighlightedText,
                 QtGui.QColor(theme.color("INK_1000")))
    app.setPalette(pal)
    with tempfile.TemporaryDirectory(prefix="about_shots_") as td:
        tmp = Path(td)
        results = [
            shot_home(tmp),
            shot_videoseq(tmp),
            shot_recipe(tmp),
            shot_package(tmp),
            shot_rules(tmp),
            shot_batch(tmp),
            shot_automation(tmp),
        ]
    # 精修图只读校验：缺失即失败，绝不用合成图兜底覆盖。
    for name in CURATED_SHOTS:
        path = OUT_DIR / name
        kept = path.is_file() and path.stat().st_size > 0
        print("shot %-14s kept (not regenerated): %s" % (
            name, "ok" if kept else "MISS"))
        results.append(kept)
    print("done:", ["ok" if r else "MISS" for r in results])
    # 截图缺失/保存失败必须让自动化感知：此前正常返回退出码 0，发布流程
    # 会拿着旧截图或缺图继续
    if not all(results):
        raise SystemExit("about shots incomplete: %d/%d ok" % (
            sum(1 for r in results if r), len(results)))


if __name__ == "__main__":
    main()
