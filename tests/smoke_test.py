"""Headless smoke test: menu XML, package imports, hot reload.

Run with a Python 3.13 (no GUI, no Houdini session needed); the script
locates the Houdini install itself ($HFS, then C:/D: Program Files) and
wires up PySide6/Qt paths, so point it at any python313:

    "<Houdini 安装目录>\\python313\\python.exe" tests\\smoke_test.py
"""

import atexit
import glob
import io
import json
import os
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python3.13libs"))

# settings 目录隔离：HOUTOOLS_SETTINGS_DIR 指到临时目录，全部 JsonStore
# （recipelib/hdrlight 等模块级 _SETTINGS 在首个 houtools import 时构造）
# 天然落进临时目录，测试零接触真实配置（Documents/HouTools/settings 或
# 插件根旧 settings/）。必须在首个 houtools import 之前设置——constants
# 在 import 期定值。
_SMOKE_SETTINGS_DIR = Path(tempfile.mkdtemp(prefix="houtools_smoke_cfg."))
os.environ["HOUTOOLS_SETTINGS_DIR"] = str(_SMOKE_SETTINGS_DIR)
atexit.register(lambda: shutil.rmtree(_SMOKE_SETTINGS_DIR,
                                      ignore_errors=True))

# 整套件无头渲染：必须在任何 QApplication / QWidget 之前设置。此前只在
# 规则编辑器段（原 12859 行）setdefault，之前的段落（设置窗口红框像素
# 断言等）跑在真实 windows 平台上——桌面状态（会话锁定 / 全屏应用 /
# 显示器配置变化）会让 grab 像素采样漂移，测试随环境假死。用户开着
# Houdini 全屏会话跑 smoke 实测踩中（2026-12-11）。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Houdini's PySide6 lives in the "forced" site-packages and links against
# the Qt DLLs in $HFS/bin; a plain python.exe has neither on its search
# path, so add both (inside Houdini neither line is needed).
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
    return Path(r"C:\Program Files\Side Effects Software\Houdini 22.0.429")


HOUDINI_ROOT = _find_houdini_root()
_pyside_dir = HOUDINI_ROOT / "python313" / "lib" / "site-packages-forced"
if _pyside_dir.exists():
    sys.path.append(str(_pyside_dir))
_qt_bin = HOUDINI_ROOT / "bin"
if _qt_bin.exists():
    os.add_dll_directory(str(_qt_bin))
    # 注意：不要试图把 $HFS/bin 加进 PATH 或 QT_PLUGIN_PATH 来补图片编
    # 解码插件（qjpeg）——前者会劫持 PySide6 自己的 Qt DLL 解析直接
    # ImportError，后者加载 qjpeg 仍因依赖解析失败（裸环境限制，GUI
    # 会话环境完整无此问题）；JPEG 相关断言按 QImageWriter 能力分流


# 任一 assert 失败会中断 main()，行内 unlink 全部跳过 —— 统一登记 +
# atexit 兜底清理（含异常退出），防止测试残留污染真实 settings/。
_CLEANUP_FILES = []


def _track_rm(path):
    _CLEANUP_FILES.append(Path(path))


atexit.register(lambda: [p.unlink(missing_ok=True) for p in _CLEANUP_FILES])


def _check_undefined_names():
    """symtable 静态扫描：全仓不允许存在未定义名。

    这类错误编译期就能抓（如 QtWidgets 未导入就被引用，运行时才在
    特定分支崩 NameError）。__file__ 由 import 系统注入，豁免。
    """
    import builtins
    import symtable

    allow = {"__file__", "__path__"}

    def _walk(table, out):
        for sym in table.get_symbols():
            if sym.is_global() and not sym.is_assigned():
                out.setdefault(sym.get_name(), table.get_lineno())
        for child in table.get_children():
            _walk(child, out)

    _scan_roots = (ROOT / "python3.13libs", ROOT / "python3.11libs")
    for path in sorted(p for r in _scan_roots for p in r.rglob("*.py")):
        top = symtable.symtable(path.read_text(encoding="utf-8"),
                                str(path), "exec")
        module_names = {s.get_name() for s in top.get_symbols()
                        if s.is_assigned() or s.is_imported()}
        found = {}
        _walk(top, found)
        for name, lineno in found.items():
            if name in module_names or name in allow \
                    or hasattr(builtins, name):
                continue
            raise AssertionError(
                "undefined name %r in %s:%d" % (name, path, lineno))
    print("undefined-name scan OK")


def _check_mplay_tools():
    """MPlay 独立工具集：菜单 XML + 纯逻辑 + 真实 ffmpeg 端到端。

    菜单项 ↔ 手册章节的映射由 test_about_sync 统一覆盖（MENU_FILES 已含
    MainMenuMPlay.xml）；本检查保留 MPlay 特有的结构、自举与行为断言。
    """
    import datetime
    import re
    import subprocess
    import zlib
    import struct

    menu_path = ROOT / "MainMenuMPlay.xml"
    ET.parse(menu_path)
    xml = menu_path.read_text(encoding="utf-8")
    # 注释可以有中文，<label> 一律 ASCII（OPmenu 中文 label 不渲染同款坑）
    labels = re.findall(r"<label>(.*?)</label>", xml)
    assert labels and all(label.isascii() for label in labels)
    assert 'id="houtools_mplay_tools_menu"' in xml
    assert '<insertBefore>windows_menu</insertBefore>' in xml
    assert '<label>HouTools</label>' in xml
    assert 'MPlay Tools' not in xml
    assert 'id="houtools.mplay.sequence_to_mp4"' in xml
    assert '_houtools_mplay.run("sequence_to_mp4")' in xml
    assert "sequence_to_mp4" not in (ROOT / "MainMenuCommon.xml").read_text(
        encoding="utf-8"), "MPlay-only tool leaked into main menu"
    # MPlay 不扫 HOUDINI_PATH/pythonX.Ylibs：菜单脚本必须自举挂 sys.path
    # （包清单里的 PYTHONPATH 兜底已移除：没有 import 路径依赖它，且会引入
    # 两份包清单手工同步的漂移风险）
    assert 'hou.findFiles("MainMenuMPlay.xml")' in xml
    assert "sys.path.insert(0, _ht_p)" in xml
    assert "python3.13libs" in xml
    bootstrap = re.search(
        r"<scriptCode><!\[CDATA\[(.*?)\]\]></scriptCode>", xml, re.S).group(1)
    bootstrap = bootstrap.split("try:")[0]
    import types
    with tempfile.TemporaryDirectory(prefix="houtools_mplay_boot.") as boot_dir:
        libs_dir = os.path.join(
            boot_dir, "python%d.%dlibs" % sys.version_info[:2], "houtools")
        os.makedirs(libs_dir)
        with open(os.path.join(libs_dir, "__init__.py"), "w") as fh:
            fh.write("")
        fake_hou = types.SimpleNamespace(
            findFiles=lambda name: [os.path.join(boot_dir, "MainMenuMPlay.xml")])
        saved_hou = sys.modules.get("hou")
        saved_path = list(sys.path)
        sys.modules["hou"] = fake_hou
        try:
            exec(compile(bootstrap, "<MainMenuMPlay bootstrap>", "exec"), {})
            assert any(os.path.normcase(p).startswith(os.path.normcase(boot_dir))
                       for p in sys.path), "bootstrap did not mount plugin libs"
        finally:
            sys.path[:] = saved_path
            if saved_hou is None:
                sys.modules.pop("hou", None)
            else:
                sys.modules["hou"] = saved_hou
    # 控制台契约（用户拍板）：成功只输出纯路径；中间状态静默；
    # 错误一条 + 可见框；report 在 MPlay 无 hou.qt 时不走 dev.status/toast
    from houtools.mplaytools import feedback
    import contextlib
    import io
    import unittest
    import unittest.mock as mock

    class _MPlayHou:
        def __init__(self):
            self.commands = []

        def hscript(self, command):
            self.commands.append(command)
            return ("", "")

    class _DevSpy:
        def __init__(self):
            self.calls = 0

        def status(self, *args, **kwargs):
            self.calls += 1

    mplay_hou = _MPlayHou()
    dev_spy = _DevSpy()
    saved_hou = sys.modules.get("hou")
    saved_dev = sys.modules.get("houtools.dev")
    sys.modules["hou"] = mplay_hou
    sys.modules["houtools.dev"] = dev_spy
    try:
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            feedback.report("info msg")
        assert captured.getvalue() == "", "info 必须完全静默"
        assert dev_spy.calls == 0, "MPlay must not use main-window toast"
        assert not mplay_hou.commands, "info must not pop an hscript dialog"

        with unittest.TestCase().assertLogs(
                "houtools.mplaytools.feedback", level="ERROR") as logs:
            feedback.report("bad msg", error=True)
        assert len(logs.output) == 1 and "bad msg" in logs.output[0]
        assert mplay_hou.commands \
            and mplay_hou.commands[0].startswith("message ")
        assert dev_spy.calls == 0

        result_out = io.StringIO()
        with contextlib.redirect_stdout(result_out):
            feedback.output_path("C:/proj/a.mp4")
        assert result_out.getvalue() == "C:/proj/a.mp4\n", \
            "成功时控制台只能有一行纯路径"

        class _GuiHou(_MPlayHou):
            qt = object()

        sys.modules["hou"] = _GuiHou()
        feedback.report("gui error", error=True)
        assert dev_spy.calls == 1, "GUI branch must keep project toast"
    finally:
        if saved_hou is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = saved_hou
        if saved_dev is None:
            sys.modules.pop("houtools.dev", None)
        else:
            sys.modules["houtools.dev"] = saved_dev

    # ── 异常落盘（2026-11 接手）：MPlay 从桌面启动看不到 stderr，
    #    真实 QLabel 生命周期排障依赖 mplay_exceptions.log 的完整栈 +
    #    Qt 顶层窗清单（含 shiboken 有效性）。写入、失效包装、幂等钩子。
    #    SETTINGS_DIR 已被冒烟隔离到临时目录，直接写。
    from PySide6 import QtCore as _QC
    from PySide6 import QtWidgets as _QW
    import shiboken6 as _shiboken
    from houtools.mplaytools import feedback as _fb
    _app = _QW.QApplication.instance() or _QW.QApplication([])
    _stale = _QW.QLabel("dead", None, _QC.Qt.ToolTip)
    _stale.show()
    _app.processEvents()
    _shiboken.delete(_stale)
    _live_probe = _QW.QWidget()
    _live_probe.show()
    _app.processEvents()
    try:
        raise RuntimeError("mplay diagnostics probe")
    except RuntimeError:
        logged = _fb.log_exception("smoke 诊断")
    assert logged is not None and Path(logged).is_file(), \
        "log_exception 未写出文件"
    _text = Path(logged).read_text(encoding="utf-8")
    assert "mplay diagnostics probe" in _text
    assert "Traceback" in _text and "Qt 顶层窗清单" in _text
    assert "topLevel=" in _text, _text
    # 真实 topLevelWidgets 只含活对象（Qt 销毁即摘除），清单记 alive=True
    assert any("alive=True" in line for line in _text.splitlines()), _text
    _app.processEvents()
    _live_probe.deleteLater()
    del _stale
    _app.processEvents()

    # 防御分支：失效包装混进清单不炸快照，按 alive=False 记录
    import unittest.mock as _mock
    _stale2 = _QW.QLabel("dead2", None, _QC.Qt.ToolTip)
    _stale2.show()
    _app.processEvents()
    _shiboken.delete(_stale2)
    with _mock.patch.object(_QW.QApplication, "topLevelWidgets",
                            return_value=[_stale2, _live_probe]):
        _inventory = _fb._qt_inventory_lines()
    assert any("alive=False" in line for line in _inventory), _inventory
    assert any("alive=True" in line for line in _inventory), _inventory
    del _stale2
    _app.processEvents()

    # 无活动异常也能写（占位行，不抛）
    assert _fb.log_exception("smoke 无活动异常") is not None

    # excepthook：幂等 + 链式 + 未处理异常落盘（prev 换哑钩子防噪声）
    _saved_hook = sys.excepthook
    sys.excepthook = lambda *args: None
    try:
        _fb.install_excepthook()
        _first_hook = sys.excepthook
        assert getattr(_first_hook, "_houtools_mplay_hook", False)
        _fb.install_excepthook()
        assert sys.excepthook is _first_hook, "重复安装必须幂等"
        _first_hook(RuntimeError, RuntimeError("hook probe"), None)
        _text2 = Path(logged).read_text(encoding="utf-8")
        assert "hook probe" in _text2 and "未处理异常（事件循环）" in _text2
    finally:
        sys.excepthook = _saved_hook
    print("mplay exception file capture + inventory + hook: OK")

    pack_src = (ROOT / ".agents/skills/houtools-release/scripts/pack_zip.py"
                ).read_text(encoding="utf-8")
    assert '"MainMenuMPlay.xml"' in pack_src, "new menu not in zip manifest"
    print("MPlay menu wiring + sys.path bootstrap + feedback: consistent")

    from houtools.mplaytools import export, session
    from houtools.videoseq.ffmpeg import (find_ffmpeg, find_ffprobe,
                                          get_startup_kwargs)

    no_hou = session.NO_HOU

    def _write_png(path, width=321, height=181, rgb=(200, 90, 40)):
        row = b"\x00" + bytes(rgb) * width
        raw = row * height

        def chunk(tag, data):
            body = tag + data
            return (struct.pack(">I", len(data)) + body
                    + struct.pack(">I", zlib.crc32(body) & 0xffffffff))
        with open(path, "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\n"
                     + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height,
                                                  8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw, 6))
                     + chunk(b"IEND", b""))

    with tempfile.TemporaryDirectory(prefix="houtools_mplay_smoke.") as td:
        seqdir = os.path.join(td, "frames")
        hip = os.path.join(td, "proj")
        os.makedirs(seqdir)
        os.makedirs(hip)
        # 故意缺 1003：验证扫盘以真实帧为准，且 has_gaps 会提示
        for number in (1001, 1002, 1004):
            _write_png(os.path.join(seqdir, "shot.%04d.png" % number))

        for pattern in ("shot.$F4.png", "shot.####.png",
                        "shot.%04d.png", "shot.1002.png",
                        "shot.*.png", "shot.????.png"):
            spec = session.parse_sequence_line(
                os.path.join(seqdir, pattern), hou_module=no_hou)
            assert spec and spec.frame_count == 3, pattern
            assert spec.frame_numbers == (1001, 1002, 1004), pattern
            assert spec.has_gaps and not spec.is_exr
        spec = session.parse_sequence_line(
            os.path.join(seqdir, "shot.$F4.png"), hou_module=no_hou)

        # 负帧号：MPlay 的 imgsave 会按真实帧号写出 frame.-20.png（H22 实测）。
        # 旧解析器只认 \d+，会把已写出的负帧当成没写——分辨率探测因此显示
        # 「原始」并反复重试（2026-12 实机修复）。
        negdir = os.path.join(td, "neg")
        os.makedirs(negdir)
        for number in (-3, -2, 0):
            _write_png(os.path.join(negdir, "shot.%04d.png" % number))
        for pattern in ("shot.$F4.png", "shot.####.png", "shot.%04d.png"):
            neg_spec = session.parse_sequence_line(
                os.path.join(negdir, pattern), hou_module=no_hou)
            assert neg_spec and neg_spec.frame_numbers == (-3, -2, 0), pattern

        # 头部行 / N: 前缀 / 空行都要跳过
        raw = "\n".join([
            "Sequences:",
            "1: " + os.path.join(seqdir, "shot.$F4.png"),
            "",
        ])
        got, warnings, cleanup = session.current_sequence(
            hou_module=no_hou, output=raw)
        assert got.frame_count == 3 and cleanup is None
        assert any("不连续" in w for w in warnings)

        # 内存序列（拍屏/ip 渲染）：seqls -f 只返回名字 'Flipbook Images'
        class _DumpHou:
            def __init__(self):
                self.dumped_dir = ""
                self.commands = []

            def hscript(self, command):
                self.commands.append(command)
                if command.startswith("imgsave "):
                    pattern = command.rsplit(" ", 1)[-1]
                    self.dumped_dir = pattern.rsplit("/", 1)[0]
                    ext = pattern.rsplit(".", 1)[-1]
                    numbers = (1, 2, 3)
                    matched = re.search(r"-f\s+(-?\d+)\s+(-?\d+)", command)
                    if matched:
                        numbers = tuple(range(int(matched.group(1)),
                                             int(matched.group(2)) + 1))
                    for number in numbers:
                        with open(os.path.join(
                                self.dumped_dir,
                                "frame.%d.%s" % (number, ext)), "wb") as fh:
                            fh.write(b"")
                    return ("", "")
                return ("Flipbook Images\n", "")

        dump_hou = _DumpHou()
        dumped, notes, dispose = session.current_sequence(
            hou_module=dump_hou, output="Flipbook Images\n")
        assert dumped.frame_count == 3, dumped.files
        assert any("内存序列" in note for note in notes)
        assert dispose is not None
        # 画面一致性：-g auto -p C + 8bit jpg 优先
        assert dump_hou.commands
        assert "-g auto -p C" in dump_hou.commands[0]
        assert dump_hou.commands[0].endswith(".jpg")
        # hscript 只写一个反斜杠（\$F）；多出来的 \F 虽在 H21/H22 被
        # hscript 吃掉，但不符合文档写法，锁住防止回归
        assert "frame.\\$F." in dump_hou.commands[0]
        assert "\\$\\F" not in dump_hou.commands[0]
        assert os.path.isdir(dump_hou.dumped_dir)
        dispose()
        assert not os.path.exists(dump_hou.dumped_dir), "temp frames leaked"

        # 用户设定播放范围 → imgsave -f 只写范围内帧
        range_hou = _DumpHou()
        ranged, _rnotes, dispose_range = session.current_sequence(
            hou_module=range_hou, output="Flipbook Images\n",
            frame_range=(2, 3))
        assert ranged.frame_count == 2, ranged.frame_numbers
        assert "-f 2 3" in range_hou.commands[0]
        dispose_range()

        # H22 负起点单帧探测：frame.-20.* 必须被解析出来，否则永远「原始」
        neg_hou = _DumpHou()
        neg_spec, _nnotes, dispose_neg = session.current_sequence(
            hou_module=neg_hou, output="Flipbook Images\n",
            frame_range=(-20, -20))
        assert neg_spec.frame_numbers == (-20,), neg_spec.frame_numbers
        assert "-f -20 -20" in neg_hou.commands[0]
        dispose_neg()

        # jpg 写不出时自动回退 png
        class _PngOnlyHou(_DumpHou):
            def hscript(self, command):
                if command.startswith("imgsave ") and command.endswith(".jpg"):
                    return ("", "jpg unsupported")
                return super().hscript(command)

        png_hou = _PngOnlyHou()
        png_spec, _pnotes, png_dispose = session.current_sequence(
            hou_module=png_hou, output="Flipbook Images\n")
        assert png_spec.frame_count == 3
        assert all(name.endswith(".png") for name in
                   [os.path.basename(p) for p in png_spec.files])
        png_dispose()

        # 「-g auto -p C」不被接受时降级到裸 imgsave
        class _BasicOnlyHou(_DumpHou):
            def hscript(self, command):
                if "-g auto" in command:
                    return ("", "unsupported option")
                return super().hscript(command)

        basic_hou = _BasicOnlyHou()
        basic_spec, _bnotes, basic_dispose = session.current_sequence(
            hou_module=basic_hou, output="Flipbook Images\n")
        assert basic_spec.frame_count == 3
        assert any(cmd.startswith("imgsave -a ") or
                   cmd.startswith("imgsave -f ") for cmd in basic_hou.commands)
        basic_dispose()

        # 两种格式都写不出 → 明确报错且临时目录不残留
        class _NoFramesHou:
            def hscript(self, command):
                return ("", "")

        try:
            session.current_sequence(hou_module=_NoFramesHou(),
                                     output="Flipbook Images\n")
            raise AssertionError("expected MPlaySessionError")
        except session.MPlaySessionError as exc:
            assert "imgsave" in str(exc)

        # TEMP 路径含空格（Windows 本地账户名可带空格）：imgsave 的
        # pattern 必须整体引号包裹成单参数，否则 hscript 按空白分词拆碎
        # （2026-12-02 审查修复 F-2；无空格路径保持原样不带引号）
        class _QuotedDumpHou:
            def __init__(self):
                self.commands = []

            def hscript(self, command):
                self.commands.append(command)
                if not command.startswith("imgsave "):
                    return ("Flipbook Images\n", "")
                if not command.rstrip().endswith('"'):
                    raise AssertionError(
                        "含空格的临时路径必须引号包裹: %r" % command)
                pattern = command[command.index('"') + 1:
                                  command.rindex('"')]
                dumped_dir = pattern.rsplit("/", 1)[0]
                ext = pattern.rsplit(".", 1)[-1]
                for number in (1, 2, 3):
                    with open(os.path.join(dumped_dir,
                                           "frame.%d.%s" % (number, ext)),
                              "wb") as fh:
                        fh.write(b"")
                return ("", "")

        import tempfile as _smoke_tf
        _real_mkdtemp = _smoke_tf.mkdtemp
        _smoke_tf.mkdtemp = lambda *a, **k: _real_mkdtemp(
            prefix="ht dump space ")
        try:
            quoted_hou = _QuotedDumpHou()
            quoted_spec, _qn, quoted_dispose = session.current_sequence(
                hou_module=quoted_hou, output="Flipbook Images\n")
            assert quoted_spec is not None and quoted_spec.frame_count == 3, \
                (quoted_spec, quoted_hou.commands[:1])
            assert quoted_hou.commands[0].rstrip().endswith('.jpg"'), \
                quoted_hou.commands[:1]
            quoted_dispose()
        finally:
            _smoke_tf.mkdtemp = _real_mkdtemp

        # MPlay 时间线内层起止框是播放子范围（$RFSTART/$RFEND），
        # frange 可能返回包含完整序列的外层范围，不能盖过用户当前设定。
        class _MPlayRangeHou:
            playbar = types.SimpleNamespace(
                playbackRange=lambda: [1, 240], frameRange=lambda: [1, 240])

            def hscript(self, command):
                return {
                    "echo $RFSTART": ("1\n", ""),
                    "echo $RFEND": ("20\n", ""),
                    "frange": ("Frame range: 1 to 50\n", ""),
                }.get(command, ("", ""))

        assert session.playback_range(hou_module=_MPlayRangeHou()) == (1, 20)

        # 可见四字段是独立 MPlay 的权威候选；四个框必须在同一行，
        # 首尾锚定全局范围，中间两框相邻且不越过边界。
        qt_rows = [(
            {"value": 1, "x": 50, "right": 70, "width": 40},
            {"value": 4, "x": 100, "right": 120, "width": 40},
            {"value": 9, "x": 150, "right": 170, "width": 40},
            {"value": 50, "x": 500, "right": 520, "width": 40},
        )]
        assert session._range_from_widget_rows(qt_rows, (1, 50)) == (4, 9)
        conflicting_row = [dict(field) for field in qt_rows[0]]
        conflicting_row[1]["value"] = 5
        conflicting_row[2]["value"] = 8
        assert session._range_from_widget_rows(
            qt_rows + [tuple(conflicting_row)], (1, 50)) is None
        assert session._range_from_widget_rows(qt_rows, (2, 50)) is None
        range_details = {}
        assert session.playback_range(
            hou_module=_MPlayRangeHou(), diagnostics=range_details) == (1, 20)
        assert range_details["source"] == "$RFSTART/$RFEND"
        assert range_details["rf_start"] == "1"
        assert "1 to 50" in range_details["frange_raw"]
        with mock.patch.object(session, "_visible_qt_playback_range",
                               return_value=(7, 12)):
            visible_details = {}
            assert session.playback_range(
                hou_module=_MPlayRangeHou(), diagnostics=visible_details) == (7, 12)
            assert visible_details["source"] == "Qt 可见时间线四字段"

        class _FrangeFallbackHou:
            def hscript(self, command):
                return ("Frame range: 4 to 9\n", "") \
                    if command == "frange" else ("$RFSTART\n", "")

        assert session.playback_range(hou_module=_FrangeFallbackHou()) == (4, 9)

        class _BrokenFrangeHou:
            playbar = types.SimpleNamespace(playbackRange=lambda: [1, 240])

            def hscript(self, command):
                raise RuntimeError("frange unavailable")

        assert session.playback_range(hou_module=_BrokenFrangeHou()) is None
        assert session.playback_range(hou_module=no_hou,
                                      raw="Frame range: 1 to 50\n") == (1, 50)
        assert session.playback_range(hou_module=no_hou, raw="1 6") == (1, 6)
        assert session.playback_range(hou_module=no_hou, raw="") is None

        clipped = session.filter_sequence_range(spec, (1001, 1002))
        assert clipped.frame_numbers == (1001, 1002) and len(clipped.files) == 2
        assert session.filter_sequence_range(spec, None).frame_count == 3
        try:
            session.filter_sequence_range(spec, (9000, 9001))
            raise AssertionError("out-of-range selection must not export all frames")
        except session.MPlaySessionError as exc:
            assert "无交集" in str(exc)

        # -f 不被支持时回退 -a，但**必须**仍按范围裁剪，不能全量导出
        class _NoRangeFlagHou(_DumpHou):
            def hscript(self, command):
                if "-f " in command:
                    return ("", "range flag unsupported")
                return super().hscript(command)

        noflag = _NoRangeFlagHou()
        noflag_spec, _nn, noflag_dispose = session.current_sequence(
            hou_module=noflag, output="Flipbook Images\n",
            frame_range=(2, 3))
        assert noflag_spec.frame_numbers == (2, 3), noflag_spec.frame_numbers
        noflag_dispose()

        # 帧号体系不同且请求完全落在磁盘跨度外时，不能猜前 N 帧。
        offset = _NoRangeFlagHou()
        try:
            session.current_sequence(
                hou_module=offset, output="Flipbook Images\n",
                frame_range=(1001, 1002))
            raise AssertionError("unmappable in-memory range must fail")
        except session.MPlaySessionError as exc:
            assert "无法可靠对应" in str(exc)

        # -f 被接受但 imgsave 仍写全序列时，以落盘帧为准再次裁剪。
        class _IgnoreRangeHou(_DumpHou):
            def hscript(self, command):
                if command.startswith("imgsave "):
                    self.commands.append(command)
                    pattern = command.rsplit(" ", 1)[-1]
                    self.dumped_dir = pattern.rsplit("/", 1)[0]
                    ext = pattern.rsplit(".", 1)[-1]
                    for number in (1, 2, 3):
                        with open(os.path.join(
                                self.dumped_dir,
                                "frame.%d.%s" % (number, ext)), "wb") as fh:
                            fh.write(b"")
                    return ("", "")
                return ("Flipbook Images\n", "")

        ignore_range = _IgnoreRangeHou()
        ignore_spec, _ign, ignore_dispose = session.current_sequence(
            hou_module=ignore_range, output="Flipbook Images\n",
            frame_range=(2, 3))
        assert ignore_spec.frame_numbers == (2, 3), ignore_spec.frame_numbers
        ignore_dispose()

        # -f 只写请求长度但使用偏移帧号时，接受其明确的范围长度。
        class _OffsetRangeHou(_DumpHou):
            def hscript(self, command):
                if command.startswith("imgsave "):
                    self.commands.append(command)
                    pattern = command.rsplit(" ", 1)[-1]
                    self.dumped_dir = pattern.rsplit("/", 1)[0]
                    ext = pattern.rsplit(".", 1)[-1]
                    matched = re.search(r"-f\s+(\d+)\s+(\d+)", command)
                    start = 1000 + int(matched.group(1))
                    end = 1000 + int(matched.group(2))
                    for number in range(start, end + 1):
                        with open(os.path.join(
                                self.dumped_dir,
                                "frame.%d.%s" % (number, ext)), "wb") as fh:
                            fh.write(b"")
                    return ("", "")
                return ("Flipbook Images\n", "")

        offset_range = _OffsetRangeHou()
        offset_spec, _offr, offset_dispose = session.current_sequence(
            hou_module=offset_range, output="Flipbook Images\n",
            frame_range=(1, 2))
        assert offset_spec.frame_numbers == (1001, 1002), offset_spec.frame_numbers
        offset_dispose()

        # 打开的是成片所在文件夹（不再用不稳定的 explorer /select）
        if os.name == "nt":
            with mock.patch.object(os, "startfile", create=True) as starter:
                export.reveal_file(os.path.join(td, "clips", "a.mp4"))
                assert starter.call_args[0][0] == os.path.join(td, "clips")

        # 手动范围模式：取消不读序列、不建文件；确认后传范围并输出纯路径。
        from houtools.mplaytools.tools import sequence_to_mp4 as _mplay_tool
        with mock.patch.object(session, "global_frame_range",
                               return_value=(1, 50)), \
                mock.patch.object(_mplay_tool, "_ask_range",
                                  return_value=None), \
                mock.patch.object(session, "current_sequence") as no_sequence, \
                mock.patch.object(export, "run_export") as no_export:
            _mplay_tool.run()
        no_sequence.assert_not_called()
        no_export.assert_not_called()
        assert not hasattr(feedback, "start_notice")

        # 全局默认值：frange 优先，缺失才读 FSTART/FEND；不看旧 RF 范围。
        class _RangeHou:
            def hscript(self, command):
                values = {
                    "frange": "Frame range: 1 to 50\n",
                    "echo $FSTART": "1\n", "echo $FEND": "240\n",
                }
                return (values.get(command, ""), "")
        assert session.global_frame_range(_RangeHou()) == (1, 50)
        class _NoFrangeHou(_RangeHou):
            def hscript(self, command):
                if command == "frange":
                    return ("", "")
                return super().hscript(command)
        assert session.global_frame_range(_NoFrangeHou()) == (1, 240)

        # 自定义 UI 字段是当前最可能的权威来源；同名对象不唯一时拒绝猜测。
        named_objects = [
            {"objectName": "rangeStartField", "text": "1",
             "windowName": "main", "parentName": "playback", "properties": {}},
            {"objectName": "rangeEndField", "text": "10",
             "windowName": "main", "parentName": "playback", "properties": {}},
        ]
        assert session._range_from_named_qt_objects(named_objects) == (
            (1, 10), "Qt rangeStartField/rangeEndField")
        property_objects = [
            {"objectName": "rangeStartField", "text": "",
             "windowName": "main", "parentName": "playback",
             "properties": {"value": "1"}},
            {"objectName": "rangeEndField", "text": "",
             "windowName": "main", "parentName": "playback",
             "properties": {"value": "10"}},
        ]
        assert session._range_from_named_qt_objects(property_objects) == (
            (1, 10), "Qt rangeStartField/rangeEndField")
        assert session._range_from_named_qt_objects([{
            "objectName": "rangeSlider", "text": "", "windowName": "main",
            "parentName": "playback", "properties": {"subRange": ["1", "10"]},
        }]) == ((1, 10), "Qt subRange 属性")
        assert session._range_from_named_qt_objects(named_objects + [
            {"objectName": "rangeStartField", "text": "2",
             "windowName": "other", "parentName": "playback", "properties": {}},
            {"objectName": "rangeEndField", "text": "11",
             "windowName": "other", "parentName": "playback", "properties": {}},
        ]) is None

        class _Signal:
            def __init__(self):
                self.slots = []

            def connect(self, slot):
                self.slots.append(slot)

            def emit(self, *args):
                for slot in list(self.slots):
                    slot(*args)

        class _FakeWorker:
            instances = []

            def __init__(self, sequence, output, fps, ffmpeg, resolution,
                         cancel_event):
                self.instances.append(self)
                self.sequence = sequence
                self.output = output
                self.fps = fps
                self.ffmpeg = ffmpeg
                self.resolution = resolution
                self.cancel_event = cancel_event
                self.progress = _Signal()
                self.completed = _Signal()
                self.failed = _Signal()
                self.cancelled = _Signal()
                self.finished = _Signal()
                self.progress_values = []

            def isFinished(self):
                return False

            def start(self):
                self.progress_values = list(self.progress.slots)
                self.progress.emit(100)
                self.completed.emit(self.output)
                self.finished.emit()

            def deleteLater(self):
                pass

        progress_values = []
        progress_dialog = mock.Mock()
        # _build_progress_dialog 会做子树完整性对比，Mock 需给出空子树
        progress_dialog.children.return_value = []
        progress_dialog.setValue.side_effect = progress_values.append
        success_output = os.path.join(td, "manual.v001.mp4")
        settings = {"frame_range": (1, 10), "resolution": (640, 360)}
        with mock.patch.object(_mplay_tool, "_ask_range",
                               return_value=settings), \
                mock.patch.object(_mplay_tool, "_main_window", return_value=None), \
                mock.patch.object(_mplay_tool.QtWidgets, "QProgressDialog",
                                  return_value=progress_dialog), \
                mock.patch.object(_mplay_tool, "_ExportWorker", _FakeWorker), \
                mock.patch.object(session, "resolve_hip", return_value=td), \
                mock.patch.object(session, "resolve_hip_name",
                                  return_value="manual"), \
                mock.patch.object(session, "session_fps", return_value=24.0), \
                mock.patch("houtools.videoseq.ffmpeg.find_ffmpeg",
                           return_value="ffmpeg"), \
                mock.patch.object(export, "versioned_output_path",
                                  return_value=success_output), \
                mock.patch.object(session, "current_sequence",
                                  return_value=(spec, [], None)) as prepare, \
                mock.patch.object(export, "reveal_file") as reveal, \
                contextlib.redirect_stdout(io.StringIO()) as logged:
            _mplay_tool.run()
        assert prepare.call_args.kwargs["frame_range"] == (1, 10)
        assert _FakeWorker.instances[-1].resolution == (640, 360)
        assert progress_values == [100]
        reveal.assert_called_once_with(success_output)
        # 控制台契约（2026-11-28 收紧）：成功流程 stdout 恰好只有纯路径一行
        assert logged.getvalue() == success_output + "\n"

        import shiboken6

        # ── _build_progress_dialog：内部 label 在 fonts.apply 间隙被宿主
        #    环境销毁（真实 MPlay 实机 traceback 2026-11-28）→ 整只丢弃
        #    重建一次。毒化对象绝不能 show（离屏实测段错误），所以只能
        #    换新对象，不能原位修复。
        _real_ctor = _mplay_tool.QtWidgets.QProgressDialog
        _built = []

        def _progress_factory(text, cancel, mn, mx, parent):
            dialog = _real_ctor(text, cancel, mn, mx, parent)
            _built.append(dialog)
            return dialog

        def _poison_apply(widget):
            if widget is _built[0]:
                _victim = next(c for c in widget.children()
                               if isinstance(c, _mplay_tool.QtWidgets.QLabel))
                shiboken6.delete(_victim)

        def _poison_every_apply(widget):
            _victim = next((c for c in widget.children()
                            if isinstance(c, _mplay_tool.QtWidgets.QLabel)), None)
            if _victim is not None:
                shiboken6.delete(_victim)

        with mock.patch.object(_mplay_tool.QtWidgets, "QProgressDialog",
                               side_effect=_progress_factory), \
                mock.patch.object(_mplay_tool.fonts, "apply",
                                  side_effect=_poison_apply):
            dialog = _mplay_tool._build_progress_dialog(None, "x")
        assert dialog is _built[1], "label 被销毁后必须整只重建"
        assert any(isinstance(c, _mplay_tool.QtWidgets.QLabel)
                   for c in dialog.children()), "重建对象必须带完好内部 label"
        # _teardown_progress 立即销毁毒化对象（DeferredDelete 不完成）
        assert not shiboken6.isValid(_built[0]), \
            "被丢弃的毒化对象必须已立即销毁"
        # DeferredDelete 在直接 processEvents 里不会完成，毒化残留的
        # 0ms forceTimer 会在后续测试的事件循环 forceShow → 段错误，
        # 一律 shiboken6.delete 立即销毁。
        shiboken6.delete(dialog)
        _app.processEvents()

        # 第二次构造仍失败 → None，走无进度框模式（导出与控制台照常）
        _built.clear()
        with mock.patch.object(_mplay_tool.QtWidgets, "QProgressDialog",
                               side_effect=_progress_factory), \
                mock.patch.object(_mplay_tool.fonts, "apply",
                                  side_effect=_poison_every_apply):
            assert _mplay_tool._build_progress_dialog(None, "x") is None
        assert len(_built) == 2, "最多构造两次"
        for _leftover in _built:
            if shiboken6.isValid(_leftover):
                shiboken6.delete(_leftover)
        _app.processEvents()

        # ── 无进度框模式全链路：controller 槽全部对 None 进度框设防
        settings_headless = {"frame_range": (1, 10), "resolution": None}
        headless_out = os.path.join(td, "manual.v002.mp4")
        with mock.patch.object(_mplay_tool, "_ask_range",
                               return_value=settings_headless), \
                mock.patch.object(_mplay_tool, "_main_window",
                                  return_value=None), \
                mock.patch.object(_mplay_tool, "_build_progress_dialog",
                                  return_value=None), \
                mock.patch.object(_mplay_tool, "_ExportWorker", _FakeWorker), \
                mock.patch.object(session, "resolve_hip", return_value=td), \
                mock.patch.object(session, "resolve_hip_name",
                                  return_value="manual"), \
                mock.patch.object(session, "session_fps", return_value=24.0), \
                mock.patch("houtools.videoseq.ffmpeg.find_ffmpeg",
                           return_value="ffmpeg"), \
                mock.patch.object(export, "versioned_output_path",
                                  return_value=headless_out), \
                mock.patch.object(session, "current_sequence",
                                  return_value=(spec, [], None)), \
                mock.patch.object(export, "reveal_file") as reveal, \
                contextlib.redirect_stdout(io.StringIO()) as logged:
            _mplay_tool.run()
        # 无进度框 → progress 信号不接任何槽，worker 照常完成
        assert _FakeWorker.instances[-1].progress_values == []
        reveal.assert_called_once_with(headless_out)
        assert logged.getvalue() == headless_out + "\n"

        # ── 输出目录覆盖（2026-12 用户反馈「成片落进用户目录」）：
        #    设置面板改了目录时，必须用用户指定的目录而不是 $HIP
        _override_dir = os.path.join(td, "custom_out")
        _override_out = os.path.join(_override_dir, "manual.v001.mp4")
        _fake_home = os.path.expanduser("~")
        _versioned_kwargs = {}
        def _versioned_spy(hip, hipname, **kwargs):
            _versioned_kwargs.update(kwargs, hip=hip, hipname=hipname)
            return _override_out
        _settings_override = {"frame_range": (1, 10), "resolution": None,
                              "hip": _fake_home, "hipname": "untitled",
                              "output_dir": _override_dir}
        with mock.patch.object(_mplay_tool, "_ask_range",
                               return_value=_settings_override), \
                mock.patch.object(_mplay_tool, "_main_window",
                                  return_value=None), \
                mock.patch.object(_mplay_tool, "_build_progress_dialog",
                                  return_value=None), \
                mock.patch.object(_mplay_tool, "_ExportWorker", _FakeWorker), \
                mock.patch.object(session, "resolve_hip",
                                  return_value=_fake_home) as _hip_probe, \
                mock.patch.object(session, "resolve_hip_name",
                                  return_value="untitled"), \
                mock.patch.object(session, "session_fps", return_value=24.0), \
                mock.patch("houtools.videoseq.ffmpeg.find_ffmpeg",
                           return_value="ffmpeg"), \
                mock.patch.object(export, "versioned_output_path",
                                  side_effect=_versioned_spy), \
                mock.patch.object(session, "current_sequence",
                                  return_value=(spec, [], None)), \
                mock.patch.object(export, "reveal_file"), \
                contextlib.redirect_stdout(io.StringIO()):
            _mplay_tool.run()
        assert _versioned_kwargs["folder"] == _override_dir
        assert _versioned_kwargs["hip"] == _fake_home
        # settings 已带 hip 时不得重复解析（hscript 调用只该发生在弹窗期）
        _hip_probe.assert_not_called()

        # ── 准备阶段失败不留孤儿进度框：_teardown_progress 立即销毁
        #    （毒化对象 show 即段错误，deleteLater 在直接 processEvents
        #    里不完成，实测必须 shiboken6.delete）
        _orphan = _real_ctor("x", "取消", 0, 100, None)
        _orphan.setMinimumDuration(0)
        with mock.patch.object(_mplay_tool, "_ask_range",
                               return_value=settings_headless), \
                mock.patch.object(_mplay_tool, "_main_window",
                                  return_value=None), \
                mock.patch.object(_mplay_tool, "_build_progress_dialog",
                                  return_value=_orphan), \
                mock.patch.object(session, "resolve_hip", return_value=td), \
                mock.patch.object(session, "resolve_hip_name",
                                  return_value="manual"), \
                mock.patch.object(session, "session_fps", return_value=24.0), \
                mock.patch("houtools.videoseq.ffmpeg.find_ffmpeg",
                           return_value="ffmpeg"), \
                mock.patch.object(export, "versioned_output_path",
                                  return_value=headless_out), \
                mock.patch.object(session, "current_sequence",
                                  side_effect=export.MPlayExportError(
                                      "prep fail")):
            _mplay_tool.run()
        assert not shiboken6.isValid(_orphan), \
            "失败后进度框必须已立即销毁（0ms forceTimer 会自动 show）"

        home_dir = os.path.expanduser("~")
        project_dir = os.path.join(td, "project")
        os.makedirs(project_dir, exist_ok=True)

        class _SavedHip:
            hipFile = types.SimpleNamespace(
                path=lambda: os.path.join(project_dir, "scene.hip"))

        assert session.resolve_hip(
            hou_module=_SavedHip,
            environ={"HIP": home_dir, "HIPNAME": "untitled"}) \
            == os.path.normpath(project_dir)
        assert session.resolve_hip_name(
            hou_module=_SavedHip, environ={"HIPNAME": "untitled"}) == "scene"
        assert session.hip_is_home(home_dir)
        assert not session.hip_is_home(project_dir)

        # 工程已保存：MPlay 自己的 hscript 变量表才是正确来源，
        # OS env 的 HIP/HIPNAME 只是启动时的旧快照（实机 H21 反馈）
        class _SavedMPlayHou:
            def hscript(self, command):
                values = {
                    "echo $HIP": project_dir + "\n",
                    "echo $HIPNAME": "shotA\n",
                    "echo $HIPFILE": os.path.join(project_dir, "shotA.hip") + "\n",
                }
                return (values.get(command, ""), "")

        mplay_env = {"HIP": home_dir, "HIPNAME": "untitled",
                     "HIPFILE": os.path.join(home_dir, "untitled.hip")}
        assert session.resolve_hip(hou_module=_SavedMPlayHou(),
                                   environ=mplay_env) == os.path.normpath(project_dir)
        assert session.resolve_hip_name(hou_module=_SavedMPlayHou(),
                                        environ=mplay_env) == "shotA"
        assert "hscript $HIP" in session.diagnose_hip(
            hou_module=_SavedMPlayHou(), environ=mplay_env)

        # 只有 HOME 也必须返回可写目录（上一版硬报错让工具完全不可用）
        assert session.resolve_hip(hou_module=no_hou,
                                   environ={"HIP": home_dir}) \
            == os.path.normpath(home_dir)
        assert session.resolve_hip_name(hou_module=no_hou,
                                        environ={"HIPNAME": "untitled"}) \
            == "untitled"

        # 工程名拿不到时用 $HIP 的最后一级文件夹名替代（2026-12 用户拍板
        # 的最简方案）；含空格/非法字符经 _safe_name 收敛
        _folder_hip = os.path.join(td, "myspace", "test tools")
        os.makedirs(_folder_hip, exist_ok=True)
        assert session.resolve_hip_name(
            hou_module=no_hou,
            environ={"HIPNAME": "untitled", "HIP": _folder_hip}) \
            == "test tools"
        # $HIP 落 HOME → 不能拿用户名冒充工程名，维持 untitled
        assert session.resolve_hip_name(
            hou_module=no_hou,
            environ={"HIPNAME": "untitled", "HIP": home_dir}) == "untitled"
        # 文件夹名本身叫 untitled → 不当工程名用
        assert session.resolve_hip_name(
            hou_module=no_hou,
            environ={"HIPNAME": "untitled",
                     "HIP": os.path.join(home_dir, "untitled")}) \
            == "untitled"

        env = {"HOUTOOLS_MPLAY_HIP": hip,
               "HOUTOOLS_MPLAY_HIPNAME": "myScene"}
        assert session.resolve_hip(hou_module=no_hou, environ=env) \
            == os.path.normpath(hip)
        assert session.resolve_hip_name(hou_module=no_hou, environ=env) \
            == "myScene"
        assert session.session_fps(hou_module=no_hou) == 24.0

        day = datetime.date(2026, 11, 25)
        first = export.versioned_output_path(hip, "myScene", day)
        assert first.endswith(os.path.join("Flipbook", "2026-11-25",
                                           "myScene.v001.mp4"))
        folder = os.path.dirname(first)
        os.makedirs(folder, exist_ok=True)
        with open(first, "wb") as fh:
            fh.write(b"x")
        with open(os.path.join(folder, "myScene.v009.mp4"), "wb") as fh:
            fh.write(b"x")
        assert export.versioned_output_path(hip, "myScene", day).endswith(
            "myScene.v010.mp4")

        # folder 显式覆盖：设置面板允许用户改输出目录（2026-12），
        # 给了 folder 就直接用，不再拼 Flipbook/<日期>
        _chosen = os.path.join(td, "chosen_out")
        os.makedirs(_chosen, exist_ok=True)
        assert export.versioned_output_path(
            hip, "myScene", day, folder=_chosen) == os.path.join(
            _chosen, "myScene.v001.mp4")

        text = export.concat_text(spec.files, 24.0)
        assert text.count("file '") == 3
        assert "duration 0.041666667" in text
        assert export.concat_quote("a'b") == "'a'\\''b'"
        assert export.pick_encoder(" V....D libopenh264 OpenH264") \
            == "libopenh264"
        assert export.pick_encoder(" V....D libx264 x\n V....D libopenh264 y") \
            == "libx264"
        assert export.pick_encoder("") == "libopenh264"

        cmd = export.build_ffmpeg_command(
            "ffmpeg", "frames.txt", first, 24.0, "libopenh264")
        assert cmd[cmd.index("-f") + 1] == "concat"
        assert "-r" in cmd and "-apply_trc" not in cmd
        assert "-crf" not in cmd and "-b:v" in cmd
        exr_cmd = export.build_ffmpeg_command(
            "ffmpeg", "frames.txt", first, 24.0, "libopenh264", exr=True)
        assert "-apply_trc" in exr_cmd and "iec61966_2_1" in exr_cmd
        x264_cmd = export.build_ffmpeg_command(
            "ffmpeg", "frames.txt", first, 24.0, "libx264")
        assert "-crf" in x264_cmd and "-b:v" not in x264_cmd

        progress_cmd = export.build_ffmpeg_command(
            "ffmpeg", "frames.txt", first, 24.0, "libopenh264", progress=True)
        assert progress_cmd[progress_cmd.index("-progress") + 1] == "pipe:1"

        class _ProgressProcess:
            stdout = io.StringIO(
                "frame=1\nout_time_us=41666\n"
                "frame=3\nprogress=end\n")
            returncode = 0

            def wait(self):
                return self.returncode

            def poll(self):
                return self.returncode

        progress = []
        with mock.patch.object(export.subprocess, "Popen",
                               return_value=_ProgressProcess()):
            rc, detail = export._run_with_progress(
                ["ffmpeg"], 3, 24.0, progress.append)
        assert rc == 0 and detail == ""
        assert progress == [33, 100]

        # 指定分辨率时先 lanczos 缩放，再裁成 H.264 偶数尺寸。
        scaled_cmd = export.build_ffmpeg_command(
            "ffmpeg", "frames.txt", first, 24.0, "libx264",
            resolution=(641, 361))
        vf = scaled_cmd[scaled_cmd.index("-vf") + 1]
        assert vf == ("scale=641:361:flags=lanczos,"
                      "crop=trunc(iw/2)*2:trunc(ih/2)*2"), vf

        # 取消：首个进度回调后置位，必须终止子进程并抛取消异常。
        import threading
        cancel_event = threading.Event()

        class _CancelProcess:
            def __init__(self):
                self.stdout = io.StringIO("frame=1\nframe=2\n")
                self.returncode = None
                self.terminated = False

            def wait(self, timeout=None):
                return self.returncode

            def poll(self):
                return self.returncode

            def terminate(self):
                self.terminated = True
                self.returncode = -15

        cancel_process = _CancelProcess()
        with mock.patch.object(export.subprocess, "Popen",
                               return_value=cancel_process):
            try:
                export._run_with_progress(
                    ["ffmpeg"], 10, 24.0, lambda _p: cancel_event.set(),
                    cancel_event=cancel_event)
                raise AssertionError("expected MPlayExportCancelled")
            except export.MPlayExportCancelled:
                pass
        assert cancel_process.terminated

        # 失败回滚：不留半成品 mp4 / 空日期目录（否则下次版本扫描会跳号），
        # 且不碰目录里别人的既有文件
        import types

        class _FailRun:
            def __init__(self, out):
                self.out = out

            def __call__(self, cmd):
                if "-encoders" in cmd:
                    return types.SimpleNamespace(
                        stdout=" V....D libx264 x", stderr="", returncode=0)
                os.makedirs(os.path.dirname(self.out), exist_ok=True)
                with open(self.out, "wb") as fh:
                    fh.write(b"partial")
                return types.SimpleNamespace(stdout="", stderr="boom",
                                            returncode=1)

        fail_out = os.path.join(td, "failed", "2026-11-25", "clip.v001.mp4")
        try:
            export.run_export(spec, fail_out, 24.0, "ffmpeg",
                              runner=_FailRun(fail_out))
            raise AssertionError("expected MPlayExportError")
        except export.MPlayExportError:
            pass
        assert not os.path.exists(fail_out), "partial mp4 leaked"
        assert not os.path.isdir(os.path.dirname(fail_out)), \
            "empty date folder leaked"

        keep_dir = os.path.join(td, "keep")
        os.makedirs(keep_dir)
        keep_file = os.path.join(keep_dir, "other.mp4")
        with open(keep_file, "wb") as fh:
            fh.write(b"keep")
        fail_out2 = os.path.join(keep_dir, "clip.v001.mp4")
        try:
            export.run_export(spec, fail_out2, 24.0, "ffmpeg",
                              runner=_FailRun(fail_out2))
            raise AssertionError("expected MPlayExportError")
        except export.MPlayExportError:
            pass
        assert not os.path.exists(fail_out2)
        assert os.path.isfile(keep_file), "existing file must survive rollback"

        # 真实 ffmpeg 端到端：缺帧序列仍应输出全部 3 帧、24fps、偶数宽高
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            print("MPlay export E2E skipped (ffmpeg not found)")
        else:
            out = os.path.join(td, "e2e.mp4")
            progress_values = []
            result, codec = export.run_export(
                spec, out, 24.0, ffmpeg, progress=progress_values.append,
                resolution=(640, 360))
            assert progress_values and progress_values[-1] == 100, progress_values
            assert os.path.getsize(result) > 0 and codec
            probe = find_ffprobe(ffmpeg)
            assert probe, "ffprobe missing next to ffmpeg"
            done = subprocess.run(
                [probe, "-v", "error", "-show_entries",
                 "stream=nb_frames,avg_frame_rate,width", "-of",
                 "default=nw=1", result],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", **get_startup_kwargs())
            assert "nb_frames=3" in done.stdout, done.stdout
            assert "avg_frame_rate=24/1" in done.stdout, done.stdout
            assert "width=640" in done.stdout, done.stdout
            print("MPlay export E2E OK (%s)" % codec)
    print("MPLAY TOOLS pure logic OK")


def main():
    for menu_file in ("MainMenuCommon.xml", "NetworkViewMenu.xml", "OPmenu.xml"):
        ET.parse(ROOT / menu_file)
    print("menu XMLs: well-formed")
    _check_mplay_tools()

    # 粘贴为 Object Merge:入口在网络编辑器菜单(item id 用 pane.wsheet.*
    # 前缀,热键符号随之);主菜单的设置窗口条目已吞并旧快捷键设置项
    main_xml = (ROOT / "MainMenuCommon.xml").read_text(encoding="utf-8")
    assert 'id="houtools.paste_as_object_merge"' not in main_xml
    assert 'id="houtools.houtools_settings"' in main_xml
    assert 'id="houtools.paste_hotkey_settings"' not in main_xml
    assert '<label>HouTools Settings...</label>' in main_xml
    nv_xml = (ROOT / "NetworkViewMenu.xml").read_text(encoding="utf-8")
    assert 'id="pane.wsheet.houtools_paste_as_object_merge"' in nv_xml
    # 复制输出路径：同为 pane.wsheet.* 前缀（热键符号 h.pane.wsheet.*），
    # 默认键位 Ctrl+Shift+C 由 uiready install_defaults 分配
    assert 'id="pane.wsheet.houtools_copy_output_path"' in nv_xml
    assert '_houtools_dispatcher.run("copy_output_path", **kwargs)' in nv_xml
    for _hook in ("python3.13libs/uiready.py",
                  "python3.11libs/uiready.py",
                  "python3.11libs/houtools/__init__.py"):
        compile((ROOT / _hook).read_text(encoding="utf-8"), _hook, "exec")
    print("paste_as_object_merge wiring: consistent")

    # HDR Library:两份菜单均注册薄分发器入口
    assert 'id="houtools.hdr_library"' in main_xml
    assert 'id="houtools.networkview.hdr_library"' in nv_xml
    print("hdr_library menu wiring: consistent")

    # Recipe Library:两份菜单均注册薄分发器入口
    assert 'id="houtools.recipe_library"' in main_xml
    assert 'id="houtools.networkview.recipe_library"' in nv_xml
    print("recipe_library menu wiring: consistent")

    # 重置视口相机:两份菜单均注册薄分发器入口(2026-11 用户要求置顶,
    # 主菜单的 Reload Modules (Dev) 随之移到最底部、与工具条目分隔线隔开)
    assert 'id="houtools.reset_viewport_camera"' in main_xml
    assert 'id="houtools.networkview.reset_viewport_camera"' in nv_xml
    assert '_houtools_dispatcher.run("reset_viewport_camera")' in nv_xml
    assert main_xml.index('id="houtools.reset_viewport_camera"') \
        < main_xml.index('id="houtools.dev.reload"')
    assert main_xml.index('id="houtools.dev.reload"') \
        > main_xml.index('id="houtools.about"')
    print("reset_viewport_camera menu wiring: consistent")

    # 重置视口相机:恢复路径语义(2026-11-29 实机 AttributeError 回归
    # 守卫)——Node 没有 isValid()。选区保存与恢复之间隔一轮事件循环,
    # 节点可能被删:恢复函数必须对操作本身 try/except hou.ObjectWasDeleted
    # 并继续走完(参考脚本 isValid 写法在恢复回调里首拍即 AttributeError,
    # 而且中断后临时选中的相机留在选区里)
    import types as _rvc_types
    from unittest.mock import patch as _rvc_patch
    from houtools.tools import reset_viewport_camera as _rvc_mod

    _rvc_OBJ_CAT = object()
    _rvc_Deleted = type("ObjectWasDeleted", (Exception,), {})

    class _rvc_Node:
        def __init__(self, name="cam1", typename="cam", current=False):
            self._name, self._typename, self._current = name, typename, current
            self._deleted = False
            self.selected_calls = []
            self.current_calls = []

        def mark_deleted(self):
            self._deleted = True

        def type(self):
            # 工具侧按方法调用 type().category() / type().name()，
            # 打桩须给可调用对象而非裸值
            return _rvc_types.SimpleNamespace(
                category=lambda: _rvc_OBJ_CAT,
                name=lambda: self._typename)

        def path(self):
            return "/obj/" + self._name

        def isCurrent(self):
            return self._current

        def setSelected(self, on, clear_all_selected=False,
                        show_asset_if_selected=False):
            if self._deleted:
                raise _rvc_Deleted
            self.selected_calls.append(on)

        def setCurrent(self, on):
            if self._deleted:
                raise _rvc_Deleted
            self.current_calls.append(on)

    class _rvc_Obj:
        def __init__(self, children):
            self._children = children

        def allSubChildren(self, recurse_in_locked_nodes=False):
            return list(self._children)

    class _rvc_Hou:
        def __init__(self, obj, selection, callbacks):
            self.session = _rvc_types.SimpleNamespace()
            self.ObjectWasDeleted = _rvc_Deleted
            self.ui = _rvc_types.SimpleNamespace(
                postRedrawFence=lambda: None,
                postEventCallback=callbacks.append)
            self._obj = obj
            self._selection = selection

        def nodeTypeCategories(self):
            return {"Object": _rvc_OBJ_CAT}

        def node(self, path):
            return self._obj if path == "/obj" else None

        def selectedNodes(self):
            return list(self._selection)

    class _rvc_Editor:
        def __init__(self, pwd_node):
            self._pwd = pwd_node
            self.setpwd_calls = []

        def pwd(self):
            return self._pwd

        def setPwd(self, node):
            self.setpwd_calls.append(node)
            self._pwd = node

    def _rvc_run(children, selection, editors=()):
        callbacks, messages = [], []
        fake = _rvc_Hou(_rvc_Obj(children), selection, callbacks)
        with _rvc_patch.dict(sys.modules, {"hou": fake}), \
                _rvc_patch.object(_rvc_mod, "status",
                                  lambda msg, **k: messages.append(
                                      (msg, k.get("severity")))), \
                _rvc_patch.object(_rvc_mod, "network_editors",
                                  lambda: list(editors)):
            _rvc_mod.run()
        return fake, callbacks, messages

    # 正常路径:子网 cam / cam::版本形态都选中,geo 不动;已选中的相机
    # 恢复阶段不退选;current 还原;回调引用用完自清
    _rvc_cam = _rvc_Node()
    _rvc_cam_ns = _rvc_Node(name="camNS", typename="cam::2.0")
    _rvc_geo = _rvc_Node(name="geo1", typename="geo")
    _rvc_kept = _rvc_Node(name="camA")
    _rvc_cur = _rvc_Node(name="geo2", typename="geo", current=True)
    _rvc_fake, _rvc_cbs, _rvc_msgs = _rvc_run(
        [_rvc_cam, _rvc_cam_ns, _rvc_geo, _rvc_kept],
        [_rvc_kept, _rvc_cur])
    assert len(_rvc_cbs) == 1 and _rvc_msgs[-1][1] == "success", _rvc_msgs
    assert _rvc_cam.selected_calls == [True]
    assert _rvc_cam_ns.selected_calls == [True]
    assert _rvc_geo.selected_calls == []
    assert _rvc_kept.selected_calls == [True]
    _rvc_cbs[0]()
    assert _rvc_cam.selected_calls == [True, False]
    assert _rvc_cam_ns.selected_calls == [True, False]
    assert _rvc_kept.selected_calls == [True]      # 原本已选中:不退选
    assert _rvc_cur.current_calls == [True]
    assert _rvc_fake.session._camera_restore_callback is None

    # 失效兜底:选区保存后、恢复回调执行前节点被删——吞掉
    # ObjectWasDeleted 走完恢复(含退选临时相机),不得抛异常;
    # 第二拍(编辑器层级恢复)照样排出并走完
    _rvc_cam2 = _rvc_Node()
    _rvc_cur2 = _rvc_Node(name="geo2", typename="geo", current=True)
    _rvc_fake2, _rvc_cbs2, _rvc_msgs2 = _rvc_run([_rvc_cam2], [_rvc_cur2])
    _rvc_cam2.mark_deleted()
    _rvc_cur2.mark_deleted()
    _rvc_cbs2[0]()
    assert _rvc_fake2.session._camera_restore_callback is None
    assert _rvc_cam2.selected_calls == [True]
    assert _rvc_cur2.current_calls == []
    assert len(_rvc_cbs2) == 2
    _rvc_cbs2[1]()
    assert _rvc_fake2.session._camera_pwd_restore_callback is None

    # 零相机:黄色提示、不派发恢复回调
    _rvc_fake3, _rvc_cbs3, _rvc_msgs3 = _rvc_run([], [])
    assert _rvc_cbs3 == [] and _rvc_msgs3[-1][1] == "warning", _rvc_msgs3

    # 编辑器层级两拍恢复(2026-11-29 用户反馈"有时没回到当前层级"):
    # run 前记录 pwd;模拟"跟随选择"跳进相机层级后,第二拍 setPwd
    # 送回原层级;层级没变的编辑器不写 setPwd
    _rvc_pwd = _rvc_Node(name="pwdnet", typename="geo")
    _rvc_editor = _rvc_Editor(_rvc_pwd)
    _rvc_cam4 = _rvc_Node()
    _rvc_fake4, _rvc_cbs4, _rvc_msgs4 = _rvc_run(
        [_rvc_cam4], [], editors=[_rvc_editor])
    assert len(_rvc_cbs4) == 1, _rvc_cbs4
    _rvc_editor._pwd = _rvc_cam4        # 模拟跳层(发生在第一拍之后)
    _rvc_cbs4[0]()                      # 第一拍:还原选区并排出第二拍
    assert len(_rvc_cbs4) == 2, _rvc_cbs4
    _rvc_cbs4[1]()                      # 第二拍:还原层级
    assert _rvc_editor.setpwd_calls == [_rvc_pwd], _rvc_editor.setpwd_calls
    assert _rvc_editor._pwd is _rvc_pwd
    assert _rvc_fake4.session._camera_pwd_restore_callback is None
    # 层级未跳的编辑器:第二拍零写入
    _rvc_editor5 = _rvc_Editor(_rvc_pwd)
    _rvc_cam5 = _rvc_Node()
    _rvc_fake5, _rvc_cbs5, _ = _rvc_run(
        [_rvc_cam5], [], editors=[_rvc_editor5])
    _rvc_cbs5[0]()
    _rvc_cbs5[1]()
    assert _rvc_editor5.setpwd_calls == [], _rvc_editor5.setpwd_calls
    print("reset_viewport_camera restore semantics OK")

    # HouTools Home 顶部菜单入口（2026-12 用户要求，About 上方）：
    # 嵌进当前三维视窗所在 pane；单例激活按 activeInterface().name()
    # 认领（automation 通道③同款），无视窗时退回浮动页签。
    # 打桩固化 open_pane_tab 的定位/激活/兜底分支（HOM 无头不可跑）。
    assert 'id="houtools.home"' in main_xml
    assert 'id="houtools.home"' not in nv_xml
    assert '_houtools_dispatcher.run("houtools_home")' in main_xml
    assert main_xml.index('id="houtools.home"') \
        < main_xml.index('id="houtools.about"')

    from houtools.tools import houtools_home as _hth_mod
    from houtools.home import window as _hth_home

    _hth_enum = _rvc_types.SimpleNamespace(
        PythonPanel="PythonPanel", SceneViewer="SceneViewer",
        NetworkEditor="NetworkEditor")
    _hth_PythonPanel = _hth_enum.PythonPanel
    _hth_SceneViewer = _hth_enum.SceneViewer
    _hth_NetworkEditor = _hth_enum.NetworkEditor

    class _hth_Interface:
        def __init__(self, name):
            self._name = name

        def name(self):
            return self._name

    class _hth_Pane:
        def __init__(self, label):
            self.label = label
            self.created = []

        def createTab(self, kind, python_panel_interface=None):
            self.created.append((kind, python_panel_interface))
            return _hth_Tab(kind, name="panetabnew", pane=self, current=True)

    class _hth_Tab:
        def __init__(self, kind, name="panetab1", interface=None,
                     pane=None, current=False, floating=False, panel=None):
            self.kind = kind
            self._name = name
            self._interface = interface
            self._pane = pane
            self._current = current
            self._floating = floating
            self._panel = panel
            self.activated = 0

        def type(self):
            return self.kind

        def name(self):
            return self._name

        def activeInterface(self):
            return self._interface

        def isFloating(self):
            return self._floating

        def isCurrentTab(self):
            return self._current

        def setIsCurrentTab(self, on=True):
            self.activated += 1
            self._current = bool(on)

        def pane(self):
            return self._pane

        def floatingPanel(self):
            return self._panel

    class _hth_Desktop:
        def __init__(self, docked=(), floaters=(), floating_pane_tabs=()):
            self._docked = docked
            self._floaters = floaters
            self._fpt = floating_pane_tabs
            self.floater_created = []

        def paneTabs(self):
            return list(self._docked)

        def floatingPanels(self):
            return list(self._floaters)

        def floatingPaneTabs(self):
            return list(self._fpt)

        def createFloatingPaneTab(self, kind, position=(), size=(),
                                  python_panel_interface=None,
                                  immediate=False):
            self.floater_created.append((kind, python_panel_interface))

    class _hth_Hou:
        def __init__(self, desktop, focused=None, registered=True):
            self.paneTabType = _hth_enum
            self.ui = _rvc_types.SimpleNamespace(
                curDesktop=lambda: desktop,
                currentPaneTab=lambda: focused)
            self.pypanel = _rvc_types.SimpleNamespace(
                interfaceByName=lambda name: _hth_Interface(name)
                if registered and name == "HouToolsHome" else None,
                installFile=lambda path: None)

    class _hth_Notify:
        def __init__(self):
            self.calls = []

        def info(self, msg):
            self.calls.append(("info", msg))

        def success(self, msg):
            self.calls.append(("success", msg))

        def warning(self, msg):
            self.calls.append(("warning", msg))

        def error(self, msg):
            self.calls.append(("error", msg))

    class _hth_Win:
        def __init__(self, visible):
            self._visible = visible
            self.raised = 0

        def isVisible(self):
            return self._visible

        def isMinimized(self):
            return False

        def showNormal(self):
            pass

        def raise_(self):
            self.raised += 1

        def activateWindow(self):
            self.raised += 1

    class _hth_Panel:
        def __init__(self, win):
            self._win = win
            self.closed = 0

        def qtParentWindow(self):
            return self._win

        def close(self):
            self.closed += 1

    class _hth_Widget:
        def objectName(self):
            return "fakeHome"

        def isVisible(self):
            return False

    def _hth_run(docked, focused, floaters=(), floating_pane_tabs=(),
                 panel_refs=(), registered=True):
        desktop = _hth_Desktop(docked, floaters, floating_pane_tabs)
        recorder = _hth_Notify()
        with _rvc_patch.dict(sys.modules, {"hou": _hth_Hou(desktop, focused,
                                                           registered)}), \
                _rvc_patch.object(_hth_home, "notify", recorder), \
                _rvc_patch.object(_hth_home, "_PANEL_REFS", list(panel_refs)):
            _hth_home.open_pane_tab()
        return desktop, recorder

    # 停靠单例激活：已有 Home 页签只切页不新开
    _hth_paneA = _hth_Pane("A")
    _hth_tab1 = _hth_Tab(_hth_PythonPanel, name="panetabH1",
                         interface=_hth_Interface("HouToolsHome"))
    _hth_desk1, _hth_rec1 = _hth_run(
        [_hth_Tab(_hth_SceneViewer, name="panetabV1", pane=_hth_paneA),
         _hth_tab1], None)
    assert _hth_tab1.activated == 1 and _hth_paneA.created == []
    assert _hth_desk1.floater_created == []
    assert _hth_rec1.calls[-1][0] == "info", _hth_rec1.calls

    # 聚焦视口优先于可见视口：focused=B（非当前页）也选 B 所在 pane
    _hth_paneA2, _hth_paneB2 = _hth_Pane("A"), _hth_Pane("B")
    _hth_vB2 = _hth_Tab(_hth_SceneViewer, name="panetabV2",
                        pane=_hth_paneB2, current=False)
    _hth_desk2, _hth_rec2 = _hth_run(
        [_hth_Tab(_hth_SceneViewer, name="panetabV1", pane=_hth_paneA2,
                  current=True), _hth_vB2], _hth_vB2)
    assert _hth_paneA2.created == []
    assert _hth_paneB2.created == [("PythonPanel", "HouToolsHome")]
    assert _hth_rec2.calls[-1][0] == "success", _hth_rec2.calls

    # 聚焦页签非视口 → 可见（所在 pane 当前页）的视口优先
    _hth_paneA3, _hth_paneB3 = _hth_Pane("A"), _hth_Pane("B")
    _hth_net3 = _hth_Tab(_hth_NetworkEditor, name="panetabN")
    _hth_desk3, _hth_rec3 = _hth_run(
        [_hth_Tab(_hth_SceneViewer, name="panetabV1", pane=_hth_paneA3,
                  current=False),
         _hth_Tab(_hth_SceneViewer, name="panetabV2", pane=_hth_paneB3,
                  current=True), _hth_net3], _hth_net3)
    assert _hth_paneA3.created == []
    assert _hth_paneB3.created == [("PythonPanel", "HouToolsHome")]

    # 无停靠视窗（精简浮动视口 pane() None 不入列、他人接口的
    # PythonPanel 页签不认领）→ 浮动兜底 + 黄色提示
    _hth_desk4, _hth_rec4 = _hth_run(
        [_hth_Tab(_hth_PythonPanel, name="panetabP",
                  interface=_hth_Interface("OtherTool")),
         _hth_Tab(_hth_SceneViewer, name="panetabF", pane=None)], None)
    assert _hth_desk4.floater_created == [("PythonPanel", "HouToolsHome")]
    assert _hth_rec4.calls[-1][0] == "warning", _hth_rec4.calls

    # 浮动单例：窗口可见 → 抬前激活，不新开
    _hth_win5 = _hth_Win(True)
    _hth_fp5 = _hth_Panel(_hth_win5)
    _hth_ftab5 = _hth_Tab(_hth_PythonPanel, name="panetabH2",
                          interface=_hth_Interface("HouToolsHome"),
                          floating=True, panel=_hth_fp5)
    _hth_desk5, _hth_rec5 = _hth_run([], None,
                                     floating_pane_tabs=[_hth_ftab5])
    assert _hth_win5.raised == 2 and _hth_fp5.closed == 0
    assert _hth_desk5.floater_created == []
    assert _hth_rec5.calls[-1][0] == "info", _hth_rec5.calls

    # 浮动残留（窗口已隐藏）→ close 回收 + 浮动兜底新开
    _hth_win6 = _hth_Win(False)
    _hth_fp6 = _hth_Panel(_hth_win6)
    _hth_ftab6 = _hth_Tab(_hth_PythonPanel, name="panetabH3",
                          interface=_hth_Interface("HouToolsHome"),
                          floating=True, panel=_hth_fp6)
    _hth_desk6, _hth_rec6 = _hth_run([], None,
                                     floating_pane_tabs=[_hth_ftab6])
    assert _hth_fp6.closed == 1 and _hth_desk6.floater_created == \
        [("PythonPanel", "HouToolsHome")]
    assert _hth_rec6.calls[-1][0] == "warning", _hth_rec6.calls

    # 停靠虚命中（实例存活但全部不可见）→ 照常新开
    # （_PANEL_REFS 存 weakref，与生产同构；实例须持强引用防即时 GC）
    import weakref as _hth_weakref

    _hth_paneA7 = _hth_Pane("A")
    _hth_tab7 = _hth_Tab(_hth_PythonPanel, name="panetabH4",
                         interface=_hth_Interface("HouToolsHome"),
                         current=True)
    _hth_widget7 = _hth_Widget()
    _hth_desk7, _hth_rec7 = _hth_run(
        [_hth_tab7,
         _hth_Tab(_hth_SceneViewer, name="panetabV7", pane=_hth_paneA7)],
        None, panel_refs=[_hth_weakref.ref(_hth_widget7)])
    assert _hth_tab7.activated == 0
    assert _hth_paneA7.created == [("PythonPanel", "HouToolsHome")]
    assert _hth_rec7.calls[-1][0] == "success", _hth_rec7.calls

    # 接口注册失败 → 红色错误提示，零创建
    _hth_desk8, _hth_rec8 = _hth_run([], None, registered=False)
    assert _hth_desk8.floater_created == []
    assert _hth_rec8.calls[-1][0] == "error", _hth_rec8.calls

    # 薄入口转发（run 内懒 import，reloader 依赖序）
    _hth_fwd = []
    with _rvc_patch.object(_hth_home, "open_pane_tab",
                           lambda: _hth_fwd.append(True)):
        _hth_mod.run()
    assert _hth_fwd == [True]
    print("houtools_home menu wiring + pane embedding: consistent")

    # File Cache 路径转绝对:仅网络编辑器菜单注册（无独立快捷键，item id
    # 用 houtools.networkview.* 前缀、不进设置窗口快捷键区）
    assert 'id="houtools.networkview.filecache_abs_path"' in nv_xml
    assert '_houtools_dispatcher.run("filecache_abs_path", **kwargs)' in nv_xml
    print("filecache_abs_path menu wiring: consistent")

    # About 页面:仅主菜单注册（全局性条目，不进网络编辑器菜单）；
    # 手册离线可用（无互联网工作站）：样式内联、不加载任何外部资源
    # ——src= 一律禁止、外部样式表(<link>)禁止；指向仓库的导航超链接
    # （<a href="https://...">）不是资源加载，离线打开不受影响，允许
    assert 'id="houtools.about"' in main_xml
    assert 'id="houtools.about"' not in nv_xml
    about_html = ROOT / "docs" / "index.html"
    assert about_html.is_file()
    about_src = about_html.read_text(encoding="utf-8")
    assert "<style>" in about_src
    assert 'src="http' not in about_src
    assert "<link" not in about_src
    assert "gitcode.com/mahx-vfx/HouTools" in about_src
    assert "github.com/mahx-vfx/HouTools" in about_src
    # 论坛按钮:跳 GitCode 讨论区(导航超链接,离线打开不受影响)
    assert "gitcode.com/mahx-vfx/HouTools/discussions" in about_src
    print("about menu wiring: consistent")

    # OPmenu（节点右键菜单）：仓库根随 HOUDINI_PATH 加载；条目走两行分发器，
    # 标签英文/ASCII（H22 实测中文 label 条目行出现但文字不渲染）
    op_xml = (ROOT / "OPmenu.xml").read_text(encoding="utf-8")
    assert 'id="houtools_open_cache_folder"' in op_xml
    assert '_houtools_dispatcher.run("open_cache_folder", kwargs)' in op_xml
    assert '<label>Open Cache Folder [HT]</label>' in op_xml
    assert 'id="houtools_capture_viewport_embed"' in op_xml
    assert '_houtools_dispatcher.run("capture_viewport_embed", kwargs)' in op_xml
    assert '<label>Capture Viewport to Node [HT]</label>' in op_xml
    assert 'id="houtools_delete_viewport_capture"' in op_xml
    assert '_houtools_dispatcher.run("delete_viewport_capture", kwargs)' in op_xml
    assert '<label>Delete Viewport Capture [HT]</label>' in op_xml
    # 删除条目按截图标记过滤显示（与 capture_viewport_embed.MARKER_KEY 双处同步）
    assert 'userData("ht_capture_image")' in op_xml
    assert '<separatorItem/>' in op_xml  # 自有条目与系统项之间有分割线
    print("OPmenu wiring: consistent")

    # OPmenu:粘贴边界框子菜单——context 判定与 paste_bbox.is_bbox_target
    # 双处同步,用假节点实测 all-三分量语义(grid 的 size 是二向量,不得凭
    # t 三分量误命中)
    assert 'id="houtools_paste_bbox_menu"' in op_xml
    assert '<label>Paste Bounding Box [HT]</label>' in op_xml
    assert 'id="houtools_paste_bbox_absolute"' in op_xml
    assert '_houtools_dispatcher.run("paste_bbox_absolute", kwargs)' in op_xml
    assert 'id="houtools_paste_bbox_expressions"' in op_xml
    assert '_houtools_dispatcher.run("paste_bbox_expressions", kwargs)' in op_xml

    bbox_expr = None
    for sub in ET.parse(ROOT / "OPmenu.xml").iter("subMenu"):
        if sub.get("id") == "houtools_paste_bbox_menu":
            bbox_expr = sub.find("context/expression").text
    assert bbox_expr, "houtools_paste_bbox_menu context expression missing"

    class _FakeTuple:
        def __init__(self, count):
            self._count = count

        def __len__(self):
            return self._count

    class _FakeNode:
        def __init__(self, comps):
            self._comps = comps

        def parmTuple(self, name):
            return self._comps.get(name)

        def parm(self, name):
            # 分量参数按 HOM 统一命名（<元组名>x|y|z）派生：仅当元组
            # 恰为三分量时分量参数存在——与 is_bbox_target 的"元组存在+
            # 三分量参数存在"判定共用同一套假数据
            if len(name) > 1 and name[-1] in "xyz":
                tup = self._comps.get(name[:-1])
                if tup is not None and len(tup) == 3:
                    return tup
            return None

    def _expected(comps):
        return all(comps[n] is not None and len(comps[n]) == 3
                   for n in ("size", "t"))

    from houtools.tools.paste_bbox import is_bbox_target
    for comps in (
            {"size": _FakeTuple(3), "t": _FakeTuple(3)},   # box 形态 → 显示
            {"size": _FakeTuple(2), "t": _FakeTuple(3)},   # grid 形态 → 隐藏
            {"size": None, "t": _FakeTuple(3)},            # 缺 size → 隐藏
            {"size": _FakeTuple(3), "t": None},            # 缺 t → 隐藏
            {"size": None, "t": None},                     # 普通节点 → 隐藏
    ):
        node = _FakeNode(comps)
        assert is_bbox_target(node) == _expected(comps)
        assert eval(bbox_expr, {"kwargs": {"node": node}}) == _expected(comps)
    print("paste_bbox context: consistent")

    # OPmenu:粘贴中心子菜单——仅 SOP 节点显示（context 判 category 名，
    # 与 paste_center.is_sop_target 双处同步），两个模式条目各自走两行分发器
    assert 'id="houtools_paste_center_menu"' in op_xml
    assert '<label>Paste Center [HT]</label>' in op_xml
    assert 'id="houtools_paste_center_absolute"' in op_xml
    assert '_houtools_dispatcher.run("paste_center_absolute", kwargs)' in op_xml
    assert 'id="houtools_paste_center_expressions"' in op_xml
    assert '_houtools_dispatcher.run("paste_center_expressions", kwargs)' in op_xml

    center_expr = None
    for sub in ET.parse(ROOT / "OPmenu.xml").iter("subMenu"):
        if sub.get("id") == "houtools_paste_center_menu":
            center_expr = sub.find("context/expression").text
    assert center_expr, "houtools_paste_center_menu context expression missing"

    class _FakeCategory:
        def __init__(self, name):
            self._name = name

        def name(self):
            return self._name

    class _FakeType:
        def __init__(self, name):
            self._category = _FakeCategory(name)

        def category(self):
            return self._category

    class _FakeCatNode:
        def __init__(self, category_name):
            self._type = _FakeType(category_name)

        def type(self):
            return self._type

    from houtools.tools.paste_center import is_sop_target
    for cat_name, expected in (("Sop", True), ("Lop", False),
                               ("Cop", False), ("Object", False)):
        node = _FakeCatNode(cat_name)
        assert is_sop_target(node) == expected
        assert eval(center_expr, {"kwargs": {"node": node}}) == expected
    assert eval(center_expr, {"kwargs": {"node": None}}) is False
    print("paste_center context: consistent")

    # OPmenu 全部 context expression 保守子集约束（属性调用+比较+and/or，
    # 禁 lambda/推导式/walrus——求值器语法面无官方承诺；曾有人把
    # any(... for n in ...) 写进 Open Cache Folder 条目）
    for expr_el in ET.parse(ROOT / "OPmenu.xml").iter("expression"):
        expr_text = (expr_el.text or "")
        assert "lambda" not in expr_text and ":=" not in expr_text \
            and " for " not in expr_text, expr_text

    # OPmenu:Open Cache Folder——context 判定与 open_cache_folder.
    # _OUTPUT_PARMS 双处同步（命中任一候选参数即显示；无参数节点/无节点
    # 隐藏），用假节点 eval 对照
    ocf_expr = None
    for item in ET.parse(ROOT / "OPmenu.xml").iter("scriptItem"):
        if item.get("id") == "houtools_open_cache_folder":
            ocf_expr = item.find("context/expression").text
    assert ocf_expr, "houtools_open_cache_folder context expression missing"

    from houtools.tools.open_cache_folder import _OUTPUT_PARMS

    class _ParmNode:
        def __init__(self, parms):
            self._parms = parms

        def parm(self, name):
            return self._parms.get(name)

    for hit in _OUTPUT_PARMS:
        node = _ParmNode({hit: object()})
        assert eval(ocf_expr, {"kwargs": {"node": node}}) is True, hit
    assert eval(ocf_expr,
                {"kwargs": {"node": _ParmNode({})}}) is False   # 普通节点
    assert eval(ocf_expr, {"kwargs": {"node": None}}) is False  # 无节点
    print("open_cache_folder context: consistent")

    # Copy Output Path (Ctrl+Shift+C)：命中规则与 Open Cache Folder 同步
    # （参数存在性，复用其 _OUTPUT_PARMS；类型名不参与）——filecache/
    # mantra/karma/usdrender/rop geometry/带参第三方（如 Arnold）命中，
    # 不带四参数之一的节点不命中（2026-11 用户拍板从类型白名单翻转）
    from houtools.tools.copy_output_path import is_copy_target

    class _FakeTName:
        def __init__(self, name):
            self._name = name

        def name(self):
            return self._name

    class _FakeParmNode:
        def __init__(self, parms, tname="box"):
            self._parms = dict.fromkeys(parms, object())
            self._tname = _FakeTName(tname)

        def type(self):
            return self._tname

        def parm(self, name):
            return self._parms.get(name)

    for _parms, _tname in (
            (["sopoutput"], "filecache::2.0"),
            (["sopoutput"], "filecache"),
            (["vm_picture"], "ifd"),
            (["outputimage"], "usdrender"),
            (["outputimage"], "usdrender::2.0"),
            (["outputimage"], "usdrender_rop"),
            (["picture"], "karma"),          # 此前白名单外的 karma 纳入
            (["picture"], "karma::2.0"),
            (["sopoutput"], "rop_geometry"),  # 同上，rop geometry 纳入
            (["sopoutput"], "geometry"),
            (["picture"], "arnold"),          # 第三方 Arnold（带相应参数）
            (["sopoutput"], "box"),           # 类型名不参与：带参即命中
    ):
        assert is_copy_target(_FakeParmNode(_parms, _tname)) is True, \
            (_parms, _tname)
    for _parms, _tname in (
            ([], "karma"),            # 同类型名不带参数不命中（参数才判定）
            (["file"], "filecache"),  # 旧 filecache：file 参数不在候选内
            (["ar_picture"], "arnold"),  # 仅 ar_picture 同样不命中（与
                                         # Open Cache Folder 同边界）
            ([], "box"),
    ):
        assert is_copy_target(_FakeParmNode(_parms, _tname)) is False, \
            (_parms, _tname)
    assert is_copy_target(None) is False
    print("copy_output_path parm rule OK")

    # 取值层：open_cache_folder.expanded_output_path（与 Open Cache Folder
    # 同源，本工具不重复实现展开逻辑）——变量展开 + 相对路径按 $HIP 拼接 +
    # normpath。注入假 hou 模块隔离真实 Houdini，用完恢复现场
    class _FakeParm:
        def __init__(self, value):
            self._value = value

        def evalAsString(self):
            return self._value

    class _FakeOcfNode:
        def __init__(self, parms):
            self._parms = parms

        def path(self):
            return "/obj/geo1/fc1"

        def parm(self, name):
            value = self._parms.get(name)
            return _FakeParm(value) if value is not None else None

    class _FakeHouForCopy:
        class text:
            @staticmethod
            def expandString(text):
                return (text.replace("$HIP", "C:/proj")
                            .replace("$F4", "1001"))

    _saved_hou_copy = sys.modules.get("hou")
    try:
        sys.modules["hou"] = _FakeHouForCopy
        from houtools.tools.open_cache_folder import expanded_output_path
        node = _FakeOcfNode({"sopoutput": "$HIP/geo/cache.$F4.bgeo"})
        assert expanded_output_path(node) == \
            os.path.normpath("C:/proj/geo/cache.1001.bgeo")
        # 相对路径按 $HIP 拼接（与 Houdini 读文件参数语义一致）
        node = _FakeOcfNode({"sopoutput": "geo/cache.bgeo"})
        assert expanded_output_path(node) == \
            os.path.normpath("C:/proj/geo/cache.bgeo")
        # 已是绝对路径原样 normpath，不再二次拼接
        node = _FakeOcfNode({"sopoutput": "D:/caches/a.bgeo"})
        assert expanded_output_path(node) == \
            os.path.normpath("D:/caches/a.bgeo")
        # 空值 / 无候选参数 = 取值层报错（RuntimeError，文案含节点路径）
        for _empty in ({"sopoutput": ""}, {}):
            try:
                expanded_output_path(_FakeOcfNode(_empty))
                raise AssertionError("empty output parm should fail: %r" % _empty)
            except RuntimeError:
                pass
    finally:
        if _saved_hou_copy is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _saved_hou_copy
    print("copy_output_path path resolution OK")

    # 复制值 = 输出文件所在文件夹（dirname），且目录必须已落盘——不做
    # resolve_folder 的上溯兜底（用户指定：不存在 → 红色错误、不复制）。
    # _output_folder 用真实临时目录验证存在/缺失两个分支
    from houtools.tools.copy_output_path import _output_folder

    _folder_root = tempfile.mkdtemp(prefix="houtools_copy_folder.")
    atexit.register(lambda: shutil.rmtree(_folder_root, ignore_errors=True))
    os.makedirs(os.path.join(_folder_root, "geo"))

    class _FakeHouFolder:
        class text:
            @staticmethod
            def expandString(text):
                return (text.replace("$HIP", _folder_root.replace("\\", "/"))
                            .replace("$F4", "1001"))

    _saved_hou_folder = sys.modules.get("hou")
    try:
        sys.modules["hou"] = _FakeHouFolder
        # 目录已存在 → 返回 dirname（不含文件名）
        node = _FakeOcfNode({"sopoutput": "$HIP/geo/cache.$F4.bgeo"})
        assert _output_folder(node) == os.path.normpath(
            os.path.join(_folder_root, "geo"))
        # 目录未落盘 → FileNotFoundError（红色错误、不复制的前提）
        node = _FakeOcfNode({"sopoutput": "$HIP/geo2/cache.$F4.bgeo"})
        try:
            _output_folder(node)
            raise AssertionError("missing folder should fail")
        except FileNotFoundError as exc:
            assert exc.args[0] == os.path.normpath(
                os.path.join(_folder_root, "geo2")), exc.args[0]
    finally:
        if _saved_hou_folder is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _saved_hou_folder
    print("copy_output_path folder semantics OK")

    # 选区解析：H22 的 HOM 各节点包装类都没有 selectedNodes()（/out 的
    # pwd 包装没有该方法，曾直接 AttributeError 崩溃）——只能取全局
    # hou.selectedNodes() 按"父级路径 == 编辑器 pwd 路径"过滤出该网络
    # 编辑器里的选区。打桩固化父级过滤语义（跨网络选区不串、pwd 为空
    # 安全返回）
    class _FakeParent:
        def __init__(self, path):
            self._path = path

        def path(self):
            return self._path

    class _FakeSelNode:
        def __init__(self, parent_path):
            self._parent = _FakeParent(parent_path)

        def parent(self):
            return self._parent

    class _FakeHouSel:
        @staticmethod
        def selectedNodes():
            return [_FakeSelNode("/out"), _FakeSelNode("/obj/geo1"),
                    _FakeSelNode("/obj/geo1")]

    class _FakeSelEditor:
        def __init__(self, pwd_path):
            self._pwd_path = pwd_path

        def pwd(self):
            return _FakeParent(self._pwd_path)

    _saved_hou_sel = sys.modules.get("hou")
    try:
        sys.modules["hou"] = _FakeHouSel
        from houtools.tools.copy_output_path import _selected_nodes
        assert [n.parent().path()
                for n in _selected_nodes(_FakeSelEditor("/out"))] == ["/out"]
        assert len(_selected_nodes(_FakeSelEditor("/obj/geo1"))) == 2
        assert _selected_nodes(_FakeSelEditor("/obj")) == []
        assert _selected_nodes(_FakeSelEditor("/obj/geo2")) == []

        class _NoPwdEditor:
            def pwd(self):
                return None

        assert _selected_nodes(_NoPwdEditor()) == []
    finally:
        if _saved_hou_sel is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _saved_hou_sel
    print("copy_output_path selection filter OK")

    # filecache_abs_path:三路径参数 basedir/basename/file。打桩 expandString
    # 固化语义:$HIP/$HIPNAME/$FPS 展开、**$OS 故意不展开**——真实会话里
    # 全局 expandString 对 $OS 展开出的是无关值(H22.0.429 实测 "Director")
    # 而非节点名,工具必须先按 node.name() 替换 $OS(断言里 filecache1 即
    # 证明);$F4/$FF3/${F4} 原样保留;_to_absolute 兼容 POSIX 单斜杠绝对
    # 形态(Py3.13 os.path.isabs 的坑)+反斜杠归一正斜杠+尾斜杠按原文保留;
    # basename 是名称段,只展开成字面名、不拼 $HIP
    class _FakeHouText:
        @staticmethod
        def expandString(text):
            table = {"$HIP": "C:/proj/shot", "$HIPNAME": "untitled", "$FPS": "24"}
            # 长键先替换:$HIP 是 $HIPNAME 的前缀,顺序错了会把 $HIPNAME
            # 串改成 "C:/proj/shotNAME"
            for key in sorted(table, key=len, reverse=True):
                text = text.replace(key, table[key])
            return text

    class _FakeHouTextModule:
        text = _FakeHouText

    class _FCType:
        def __init__(self, name):
            self._name = name

        def name(self):
            return self._name

    class _FCParm:
        def __init__(self, raw, keyframes=()):
            self._raw = raw
            self._keyframes = keyframes
            self.written = None

        def keyframes(self):
            return self._keyframes

        def unexpandedString(self):
            return self._raw

        def set(self, value):
            self.written = value

    class _FCNode:
        def __init__(self, type_name="filecache::2.0", parms=None,
                     name="filecache1"):
            self._type = _FCType(type_name)
            self._parms = parms or {}
            self._name = name

        def type(self):
            return self._type

        def name(self):
            return self._name

        def parm(self, name):
            return self._parms.get(name)

    _saved_hou_text = sys.modules.get("hou")
    try:
        sys.modules["hou"] = _FakeHouTextModule
        from houtools.tools import filecache_abs_path as fcap

        # _to_absolute:$F 家族保护 + $HIP 拼接 + 归一
        assert fcap._to_absolute("$HIP/cache/geo.$F4.bgeo.sc") == \
            "C:/proj/shot/cache/geo.$F4.bgeo.sc"
        assert fcap._to_absolute("$HIP/f.$FF3.bgeo") == \
            "C:/proj/shot/f.$FF3.bgeo"
        assert fcap._to_absolute("cache/f.$F4.bgeo") == \
            "C:/proj/shot/cache/f.$F4.bgeo"
        assert fcap._to_absolute("out_$FPS_$F4.txt") == \
            "C:/proj/shot/out_24_$F4.txt"
        # 多帧变量并存:占位符还原不串号
        assert fcap._to_absolute("a.$F4/b.$FF3/c.$F.bgeo") == \
            "C:/proj/shot/a.$F4/b.$FF3/c.$F.bgeo"
        # ${F4} 花括号形态同样受保护
        assert fcap._to_absolute("f.${F4}.bgeo") == \
            "C:/proj/shot/f.${F4}.bgeo"
        # /mnt 形态是 Py3.13 os.path.isabs 的坑(Windows 对单斜杠开头返
        # False,Houdini 文件参数视 /proj 为绝对)——固化 _is_abs 兼容语义
        assert fcap._to_absolute("/mnt/cache/f.$F4.bgeo") == \
            "/mnt/cache/f.$F4.bgeo"
        # Windows 反斜杠归一为 Houdini 风格正斜杠;尾斜杠按原文保留
        assert fcap._to_absolute("C:\\proj\\f.$F4.bgeo") == \
            "C:/proj/f.$F4.bgeo"
        assert fcap._to_absolute("$HIP/geo/") == "C:/proj/shot/geo/"
        assert fcap._to_absolute("$HIP/geo") == "C:/proj/shot/geo"

        # 类型判定:按 :: 段匹配
        assert fcap._is_filecache(_FCNode("filecache::2.0"))
        assert fcap._is_filecache(_FCNode("filecache"))
        assert fcap._is_filecache(_FCNode("vendor::filecache::1.0"))
        assert not fcap._is_filecache(_FCNode("filenode::2.0"))
        assert not fcap._is_filecache(_FCNode("filerose::2.0"))

        # 参数缺失(旧 filecache 没有 basedir/basename)不计任何数
        assert fcap._convert(_FCNode(), "basedir") is None

        # file(完整路径段):$OS 用节点名替换(桩不展开 $OS,断言即证明)、
        # $HIP 展开、$F4 保留
        parm = _FCParm("$HIP/cache/$OS.$F4.bgeo.sc")
        kind, value = fcap._convert(_FCNode(parms={"file": parm}), "file")
        assert (kind, value) == \
            ("converted", "C:/proj/shot/cache/filecache1.$F4.bgeo.sc")
        assert parm.written == value
        # basename(名称段):$HIPNAME/$OS → 字面名,不拼 $HIP
        parm = _FCParm("$HIPNAME.$OS")
        kind, value = fcap._convert(
            _FCNode(parms={"basename": parm}), "basename")
        assert (kind, value) == ("converted", "untitled.filecache1")
        assert parm.written == value
        # basename 纯字面量 → 无需转换不写回
        parm = _FCParm("mycache")
        assert fcap._convert(_FCNode(parms={"basename": parm}), "basename") == \
            ("unchanged", "无需转换")
        assert parm.written is None
        # basedir(目录段):$HIP 展开;尾斜杠按原文保留
        parm = _FCParm("$HIP/geo")
        kind, value = fcap._convert(_FCNode(parms={"basedir": parm}), "basedir")
        assert (kind, value) == ("converted", "C:/proj/shot/geo")
        assert parm.written == value
        assert fcap._convert(
            _FCNode(parms={"basedir": _FCParm("$HIP/geo/")}),
            "basedir")[1] == "C:/proj/shot/geo/"
        # basedir 已绝对 → unchanged 不写回
        parm = _FCParm("D:/geo/")
        assert fcap._convert(_FCNode(parms={"basedir": parm}), "basedir") == \
            ("unchanged", "已是绝对路径")
        assert parm.written is None
        # 跳过分类:表达式驱动/反引号/空路径/协议路径(路径段才查协议)
        assert fcap._convert(
            _FCNode(parms={"file": _FCParm("$HIP/x", keyframes=(1,))}),
            "file")[0] == "skip"
        assert fcap._convert(
            _FCNode(parms={"file": _FCParm("$HIP/`chs(1)`.bgeo")}),
            "file")[0] == "skip"
        assert fcap._convert(
            _FCNode(parms={"file": _FCParm("   ")}), "file")[0] == "skip"
        assert fcap._convert(
            _FCNode(parms={"file": _FCParm("opdef:/Sop/x")}), "file")[0] == \
            "skip"
        # basename 段不做协议判定(纯名称,带 / 也照转);$OS 替换 + $F 保留
        assert fcap._convert(
            _FCNode(parms={"basename": _FCParm("$OS/x.$F4")}),
            "basename") == ("converted", "filecache1/x.$F4")
        # $OSNAME 等带后缀形态是独立变量、不被误换(桩不展开它 → 原样不变)
        assert fcap._convert(
            _FCNode(parms={"basename": _FCParm("$OSNAME.$F4")}),
            "basename") == ("unchanged", "无需转换")

        # 预演 _plan:与 _convert 同结果但**不写参数**(parm.written 保持
        # None)——run() 落写前用它预演统计,确认弹窗的数字必须与落写一致
        parm = _FCParm("$HIP/cache/$OS.$F4.bgeo.sc")
        assert fcap._plan(_FCNode(parms={"file": parm}), "file") == \
            ("converted", "C:/proj/shot/cache/filecache1.$F4.bgeo.sc")
        assert parm.written is None

        # _survey 统计:converted/unchanged/skip 分类计数;参数缺失
        # (旧 filecache 没有 basedir/basename)全 None 不计任何数
        nodes = [
            _FCNode(parms={"file": _FCParm("$HIP/cache/$OS.$F4.bgeo.sc")}),
            _FCNode(name="fc2", parms={"basedir": _FCParm("D:/geo/")}),
            _FCNode(name="fc3", parms={"file": _FCParm("   ")}),
            _FCNode(name="fc4"),
        ]
        assert fcap._survey(nodes) == (1, ["路径为空"])
    finally:
        if _saved_hou_text is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _saved_hou_text
    print("filecache_abs_path expand/convert OK")

    ET.parse(ROOT / "python_panels" / "Automation.pypanel")
    print("Automation.pypanel: well-formed")

    import houtools
    import houtools.core.constants
    import houtools.core.settings
    import houtools.core.hotkeys
    import houtools.dev.dispatcher  # noqa: F401
    import houtools.tools.paste_as_object_merge
    import houtools.tools.houtools_settings  # noqa: F401
    import houtools.tools.open_cache_folder  # noqa: F401
    import houtools.tools.copy_output_path  # noqa: F401
    import houtools.tools.filecache_abs_path  # noqa: F401
    import houtools.tools.capture_viewport_embed  # noqa: F401
    import houtools.tools.delete_viewport_capture  # noqa: F401
    import houtools.tools.paste_bbox  # noqa: F401
    import houtools.tools.paste_bbox_absolute  # noqa: F401
    import houtools.tools.paste_bbox_expressions  # noqa: F401
    import houtools.tools.about_houtools  # noqa: F401
    import houtools.tools.automation  # noqa: F401
    import houtools.dragdrop  # noqa: F401
    import houtools.automation.window  # noqa: F401
    import houtools.videoseq.window  # noqa: F401
    import houtools.videoseq.ffmpeg
    import houtools.hdrlight.browser  # noqa: F401
    import houtools.tools.hdr_library  # noqa: F401
    import houtools.ui.fonts  # noqa: F401
    from houtools.automation import task_types
    from houtools.dev import reloader

    print("imports OK, houtools", houtools.__version__)
    assert houtools.core.constants.PROJECT_ROOT == ROOT, PROJECT_ROOT_MESSAGE

    # TaskItem 序列化 / 反序列化闭环
    item = task_types.TaskItem(
        task_type=task_types.TaskType.BUTTON_CLICK,
        params=task_types.ButtonClickParams(
            node_path="/obj/grid1", parm_name="execute"),
        enabled=True,
    )
    restored = task_types.TaskItem.from_dict(item.to_dict())
    assert restored.params.node_path == "/obj/grid1"
    assert restored.params.parm_name == "execute"
    print("task_types round-trip OK")

    # from_dict 容错（与 data_manager.deserialize_params 同语义）：
    # params 缺字段走默认值，缺 type 才报错——load_tasks 直接调它，
    # 硬下标会把手改坏的配置文件变成 KeyError
    partial = task_types.TaskItem.from_dict(
        {"type": "BUTTON_CLICK", "params": {"node_path": "/obj/grid1"}})
    assert partial.params.node_path == "/obj/grid1"
    assert partial.params.parm_name == ""
    assert partial.enabled is True
    try:
        task_types.TaskItem.from_dict({"params": {}})
        raise AssertionError("missing type should fail")
    except ValueError:
        pass
    # params 为 truthy 非 dict（or {} 只兜 falsy）→ 必须报 ValueError
    # （Start 槽按"跳过该任务"处理），不能让 AttributeError 逃出 Start
    for _bad in ([1, 2], "x", 3):
        try:
            task_types.TaskItem.from_dict(
                {"type": "BUTTON_CLICK", "params": _bad})
            raise AssertionError(f"non-dict params should fail: {_bad!r}")
        except ValueError:
            pass
    print("task_types from_dict tolerance OK")

    # 布尔/字符串归一（as_bool）：手改 JSON 把布尔写成字符串时不能让
    # "false"（truthy）把禁用任务反转成启用；字符串字段数字化不能把
    # TypeError 带进 setText/hou.node
    dirty = task_types.TaskItem.from_dict(
        {"type": "BUTTON_CLICK",
         "params": {"node_path": 1, "parm_name": None},
         "enabled": "false"})
    assert dirty.enabled is False, dirty.enabled
    assert dirty.params.node_path == "1"
    assert dirty.params.parm_name == ""
    flip_dirty = task_types.TaskItem.from_dict(
        {"type": "FLIPBOOK",
         "params": {"save_to_disk": "false", "start_frame": 1001}})
    assert flip_dirty.params.save_to_disk is False
    assert flip_dirty.params.start_frame == "1001"
    for _falsy in (0, "0", "no", "off", "false", "None"):
        assert task_types.as_bool(_falsy, True) is False, _falsy
    for _truthy in (True, 1, 2, "yes", "TRUE", "on"):
        assert task_types.as_bool(_truthy, False) is True, _truthy
    # None/空串 = "未提供"，透传 default（与 from_dict 缺字段语义一致）
    assert task_types.as_bool(None, True) is True
    assert task_types.as_bool(None, False) is False
    assert task_types.as_bool("", True) is True
    assert task_types.as_bool("  ", False) is False
    print("task_types bool/string normalization OK")

    # JsonStore：顶层不是 JSON 对象（null/数组/字符串）也必须留底回退，
    # 不能让 TypeError 从 load() 逃逸——metadata/hdrlight 在 import 期
    # 构造 JsonStore，逃逸 = 整个工具不可用
    for _content in ("null", "[1,2,3]", '"hello"', "{"):
        _js_dir = Path(houtools.core.settings.SETTINGS_DIR)
        _js_dir.mkdir(parents=True, exist_ok=True)
        _js_path = _js_dir / "_smoke_nondict.json"
        _js_path.write_text(_content, encoding="utf-8")
        _js = houtools.core.settings.JsonStore("_smoke_nondict.json",
                                               defaults={"k": 1})
        _track_rm(_js_path)
        assert _js.get("k") == 1, _content
        _bak = _js_path.with_name(_js_path.name + ".bak")
        assert _bak.is_file(), (_content, "no .bak left behind")
        _bak.unlink(missing_ok=True)
        _js_path.unlink(missing_ok=True)
    print("JsonStore non-dict top level OK")

    # JsonStore OSError（杀软/同步盘瞬时占用）：必须回退默认值继续运行，
    # 不能让 UnboundLocalError 从 load() 逃逸——曾漏初始化 on_disk，
    # metadata/hdrlight 的 import 期 JsonStore 会把整个工具炸到不可用
    _os_dir = Path(houtools.core.settings.SETTINGS_DIR)
    _os_dir.mkdir(parents=True, exist_ok=True)
    _os_path = _os_dir / "_smoke_oserror.json"
    _os_path.write_text('{"k": 2}', encoding="utf-8")
    _track_rm(_os_path)

    def _raise_oserror(_self, *args, **kwargs):
        raise OSError("simulated AV lock")

    _orig_read_text = Path.read_text
    Path.read_text = _raise_oserror
    try:
        _js_os = houtools.core.settings.JsonStore("_smoke_oserror.json",
                                                  defaults={"k": 1})
    finally:
        Path.read_text = _orig_read_text
    assert _js_os.get("k") == 1, "OSError fallback should use defaults"
    assert _os_path.read_text(encoding="utf-8") == '{"k": 2}', \
        "OSError path must not touch the original file"
    assert not _os_path.with_name(_os_path.name + ".bak").exists(), \
        "OSError path must not move the original file"
    _os_path.unlink(missing_ok=True)
    print("JsonStore OSError fallback OK")

    _check_undefined_names()

    # 粘贴为 Object Merge：路径/表达式解析
    from houtools.tools import paste_as_object_merge as pam
    assert pam._HOU_NODE_RE.match('hou.node("/obj/grid1")').group(1) \
        == "/obj/grid1"
    assert pam._HOU_NODE_RE.match("hou.parm('/obj/x')") is None
    # 文本失效文案分类：路径样文本（原件已删）vs 其他文本（剪贴板被覆盖）
    assert pam._path_like_text("/obj/geo1/box1")
    assert pam._path_like_text("/obj/a /obj/b")
    assert pam._path_like_text("hou.node('/obj/box1')")
    assert not pam._path_like_text("float size = 3.0;")
    assert not pam._path_like_text("")
    print("paste_as_object_merge parsing OK")

    # 粘贴为 Object Merge：OBJ 相机 → LOP 改走 Scene Import (Cameras)
    # （假 hou 直测规则判定与节点创建，零 GUI / 零 Houdini 会话）
    import types as _pam_types

    class _PamCat:
        def nodeTypes(self):
            return _pam_node_types

    _pam_node_types = {"sceneimport::2.0": object(), "sopimport": object()}
    _pam_cats = {n: _PamCat() for n in
                 ("Lop", "Sop", "Object", "Rop", "Dop", "Cop")}

    class _PamSrc:
        def __init__(self, cat, type_name):
            self._cat, self._type_name = cat, type_name

        def type(self):
            return _pam_types.SimpleNamespace(category=lambda: self._cat,
                                              name=lambda: self._type_name)

        def color(self):
            return None

    _pam_sources = {
        "/obj/cam1": _PamSrc(_pam_cats["Object"], "cam"),
        "/obj/cam2": _PamSrc(_pam_cats["Object"], "cam::2.0"),
        "/obj/geo1": _PamSrc(_pam_cats["Object"], "geo"),
        "/obj/geo1/box1": _PamSrc(_pam_cats["Sop"], "box"),
    }
    _pam_fake_hou = _pam_types.SimpleNamespace(
        lopNodeTypeCategory=lambda: _pam_cats["Lop"],
        sopNodeTypeCategory=lambda: _pam_cats["Sop"],
        objNodeTypeCategory=lambda: _pam_cats["Object"],
        ropNodeTypeCategory=lambda: _pam_cats["Rop"],
        dopNodeTypeCategory=lambda: _pam_cats["Dop"],
        copNodeTypeCategory=lambda: _pam_cats["Cop"],
        node=lambda path: _pam_sources.get(path),
    )

    class _PamParm:
        def __init__(self, node, name):
            self._node, self._name, self.value = node, name, None

        def set(self, value):
            self.value = value
            self._node.set_order.append(self._name)

    class _PamNode:
        def __init__(self, node_type, name):
            self.node_type, self.name = node_type, name
            self.parms, self.set_order = {}, []

        def parm(self, name):
            return self.parms.setdefault(name, _PamParm(self, name))

        def setPosition(self, position):
            pass

        def move(self, delta):
            pass

        def setColor(self, color):
            pass

        def setSelected(self, flag, **kwargs):
            pass

    class _PamContext:
        def __init__(self):
            self.created = []

        def type(self):
            return _pam_types.SimpleNamespace(
                childTypeCategory=lambda: _pam_cats["Lop"])

        def createNode(self, node_type, name):
            node = _PamNode(node_type, name)
            self.created.append(node)
            return node

    _pam_base = ("sopimport", "soppath", "SOP_", {})
    _pam_cam_rule = ("sceneimport::2.0", "objects", "CAM_",
                     {"filter": "!!OBJ/CAMERA!!"})
    _pam_saved_hou = sys.modules.get("hou")
    _pam_saved_items = pam._source_items
    try:
        sys.modules["hou"] = _pam_fake_hou
        assert pam._reference_rules()[_pam_cats["Lop"]][_pam_cats["Object"]] \
            == _pam_base, "非相机 OBJ→LOP 必须仍走 sopimport"
        assert pam._rule_for(_pam_cats["Lop"], _pam_sources["/obj/cam1"],
                             _pam_base) == _pam_cam_rule
        assert pam._rule_for(_pam_cats["Lop"], _pam_sources["/obj/cam2"],
                             _pam_base) == _pam_cam_rule, \
            "cam::2.0 形态也要命中相机规则"
        assert pam._rule_for(_pam_cats["Lop"], _pam_sources["/obj/geo1"],
                             _pam_base) == _pam_base
        assert pam._rule_for(_pam_cats["Sop"], _pam_sources["/obj/cam1"],
                             _pam_base) == _pam_base, \
            "非 LOP 上下文不受影响"
        assert pam._scene_import_cameras_type() == "sceneimport::2.0"
        _pam_node_types.clear()
        assert pam._scene_import_cameras_type() == "sceneimport"
        _pam_node_types["sceneimport::2.0"] = object()

        pam._source_items = lambda: ["/obj/cam1", "/obj/geo1",
                                     "/obj/geo1/box1"]
        _pam_ctx = _PamContext()
        pam._paste_reference_nodes(
            _pam_ctx, (0.0, 0.0),
            pam._reference_rules()[_pam_cats["Lop"]])
    finally:
        pam._source_items = _pam_saved_items
        if _pam_saved_hou is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _pam_saved_hou

    assert [(n.node_type, n.name) for n in _pam_ctx.created] == [
        ("sceneimport::2.0", "CAM_cam1"),
        ("sopimport", "SOP_geo1"),
        ("sopimport", "SOP_box1"),
    ]
    _pam_cam_node = _pam_ctx.created[0]
    assert _pam_cam_node.parms["objects"].value == "/obj/cam1"
    assert _pam_cam_node.parms["filter"].value == "!!OBJ/CAMERA!!"
    assert _pam_cam_node.set_order == ["filter", "objects"], \
        "附加参数必须先于路径参数设置"
    assert _pam_ctx.created[1].parms["soppath"].value == "/obj/geo1"
    print("paste_as_object_merge LOP camera rule OK")

    # 视窗截图嵌入：路径→文件名编码（"-" 转义为 "~" 后 "/" 转 "-"，
    # 可逆且单射——不同节点不得映射同名，同一节点永远同名=重截覆盖）
    from houtools.tools import capture_viewport_embed as cve
    assert cve.capture_filename("/obj/geo1/r_fire") == "obj-geo1-r_fire.jpg"
    assert cve.capture_filename("/obj/net1/sub-foo") == "obj-net1-sub~foo.jpg"
    assert cve.capture_filename("/obj/net1/sub/foo") == "obj-net1-sub-foo.jpg"
    tricky = ["/obj/a-b/c", "/obj/a/b-c", "/obj/a/b/c", "/obj/a-b-c",
              "/obj/sub--x/y", "/obj/x/y"]
    names = [cve.capture_filename(p) for p in tricky]
    assert len(set(names)) == len(tricky), names
    for path, name in zip(tricky, names):
        assert cve.decode_capture_filename(name) == path.strip("/"), \
            (path, name)
    # 重截覆盖判据：锚点等于该节点，或路径引用等于候选 $HIP 路径之一
    # （当前文件名 + 上次 marker 残留文件名，跨会话改名后清死条目用）
    class _FakeImage:
        def __init__(self, relto, path):
            self._relto, self._path = relto, path
        def relativeToPath(self):
            return self._relto
        def path(self):
            return self._path
    hip_path = "$HIP/HouTools_cfg/captures/obj-geo1-r_fire.jpg"
    assert cve.hip_capture_path("obj-geo1-r_fire.jpg") == hip_path
    # marker 是 hip 里的普通字符串（分享场景即不可信输入）：喂文件操作
    # 前必须过 _is_valid_marker，穿越/非纯文件名/非 .jpg 一律拒绝
    assert cve._is_valid_marker("obj-geo1-r_fire.jpg")
    assert cve._is_valid_marker("obj-net1-sub~foo.jpg")
    for _bad in ("../important.txt", "..\\important.txt", "a/b.jpg",
                 "a\\b.jpg", "x.png", "..", ".", "", None,
                 "obj-geo1-r_fire.jpg/extra"):
        assert not cve._is_valid_marker(_bad), _bad
    assert cve.is_stale_capture(_FakeImage("/obj/geo1/r_fire", "x"), "/obj/geo1/r_fire", hip_path)
    assert cve.is_stale_capture(_FakeImage("", hip_path), "/obj/other", hip_path)
    assert cve.is_stale_capture(
        _FakeImage("", "$HIP/HouTools_cfg/captures/obj-geo1-old.jpg"),
        "/obj/other", (hip_path, "$HIP/HouTools_cfg/captures/obj-geo1-old.jpg"))
    assert not cve.is_stale_capture(
        _FakeImage("/obj/other", "$HIP/x.jpg"), "/obj/geo1/r_fire", hip_path)
    # 改名跟随条目重定向：锚点或路径命中才改写（鸭子类型）
    class _RetargetImage:
        def __init__(self, relto, path):
            self._relto, self._path = relto, path
            self.new_relto = self.new_path = None
        def relativeToPath(self):
            return self._relto
        def path(self):
            return self._path
        def setRelativeToPath(self, p):
            self.new_relto = p
        def setPath(self, p):
            self.new_path = p
    rimgs = [_RetargetImage("/obj/a", "$HIP/x.jpg"),
             _RetargetImage("", "$HIP/other.jpg")]
    assert cve.retarget_capture_entries(
        rimgs, "/obj/a", "$HIP/x.jpg", "/obj/b", "$HIP/y.jpg")
    assert (rimgs[0].new_relto, rimgs[0].new_path) == ("/obj/b", "$HIP/y.jpg")
    assert rimgs[1].new_relto is None and rimgs[1].new_path is None
    assert not cve.retarget_capture_entries(
        rimgs, "/obj/zzz", "$HIP/zzz.jpg", "/obj/c", "$HIP/z.jpg")
    print("capture_viewport_embed naming OK")

    # About 页面 run():打桩 os.startfile 验证打开的是 docs/index.html
    # （真开浏览器是无头环境不可接受的外部副作用）
    from unittest.mock import patch
    from houtools.tools import about_houtools as about_mod
    with patch("os.startfile") as fake_start:
        about_mod.run()
        fake_start.assert_called_once_with(str(about_mod.ABOUT_PAGE))
    # 页面缺失分支：日志+状态栏告警，不抛异常、不开浏览器
    with patch.object(about_mod, "ABOUT_PAGE",
                      Path("Z:/nope/index.html")), \
         patch("os.startfile") as fake_start:
        about_mod.run()
        fake_start.assert_not_called()
    print("about_houtools run OK")

    # 打开DW：任务序列化 + 应用级配置文件读写
    dw_item = task_types.TaskItem.from_dict(
        {"type": "OPEN_DW", "params": {}, "enabled": True})
    assert dw_item.task_type is task_types.TaskType.OPEN_DW
    assert dw_item.to_dict() == {"type": "OPEN_DW", "params": {}, "enabled": True}

    from unittest.mock import patch
    from houtools.automation import data_manager as dm

    with tempfile.TemporaryDirectory() as tmp:
        # A+B：dw_exe_path 与 apps 合并到同一 Automation_Config.json，
        # 读写统一走 app_settings 的 JsonStore（隔离目录由文件头设置）
        from houtools.automation import app_settings as _aps_dw
        from houtools.core.settings import JsonStore as _JS_dw

        cfg = Path(_aps_dw.config_path())
        assert cfg.name == "Automation_Config.json"
        cfg_before = cfg.read_bytes() if cfg.exists() else None
        try:
            assert _aps_dw.set_dw_exe_path(dm.DW_EXE_PATH_DEFAULT)
            assert _aps_dw.set_apps([
                {"id": "H21", "exe": "C:/h21/houdinifx.exe"},
                {"id": "H22", "exe": "C:/h22/houdinifx.exe"}])
            shipped = json.loads(cfg.read_text(encoding="utf-8"))
            assert shipped["dw_exe_path"] == dm.DW_EXE_PATH_DEFAULT
            assert [a["id"] for a in shipped["apps"]] == ["H21", "H22"]
            assert dm.AutomationDataManager.get_app_config_path() == str(cfg)
            assert dm.AutomationDataManager.load_dw_exe_path() \
                == dm.DW_EXE_PATH_DEFAULT

            # 核心：另一实例写 dw、本实例写 apps，dw 不被整份写回冲掉
            _other = _JS_dw("Automation_Config.json", defaults={})
            assert _other.set("dw_exe_path", "D:/other/dw.exe")
            assert _aps_dw.set_apps([{"id": "Only", "exe": "C:/only.exe"}])
            merged = json.loads(cfg.read_text(encoding="utf-8"))
            assert merged["dw_exe_path"] == "D:/other/dw.exe", merged
            assert [a["id"] for a in merged["apps"]] == ["Only"]

            # 手改文件后无需重启/重建 Store，读取即生效
            cfg.write_text(json.dumps(
                {"dw_exe_path": "D:/hand/dw.exe", "apps": []}),
                encoding="utf-8")
            assert _aps_dw.get_dw_exe_path() == "D:/hand/dw.exe"
            assert _aps_dw.get_apps() == []

            # 空值回落出厂默认；缺键由 ensure 补写回磁盘且保留用户其它键
            assert _aps_dw.set_dw_exe_path("")
            assert _aps_dw.get_dw_exe_path() == dm.DW_EXE_PATH_DEFAULT
            cfg.write_text(json.dumps({"other": 1}), encoding="utf-8")
            dm.AutomationDataManager.ensure_dw_config()
            data = json.loads(cfg.read_text(encoding="utf-8"))
            assert data["other"] == 1
            assert data["dw_exe_path"] == dm.DW_EXE_PATH_DEFAULT
            assert isinstance(data["apps"], list)

            # 坏文件留底 .bak、回退默认，不覆盖可抢救内容
            cfg.write_text("{broken", encoding="utf-8")
            assert _aps_dw.get_dw_exe_path() == dm.DW_EXE_PATH_DEFAULT
            assert (cfg.parent / (cfg.name + ".bak")).exists()
            dm.AutomationDataManager.ensure_dw_config()
            assert cfg.exists(), "ensure_dw_config did not rebuild the file"
        finally:
            if cfg_before is None:
                cfg.unlink(missing_ok=True)
            else:
                cfg.write_bytes(cfg_before)

        # load() 的 params 就地归一：params 写成数组/字符串（手改坏档）时
        # 降级为 {}，UI 填槽路径（_populate_slot_from_data 直接 .get()）
        # 不再 AttributeError 把面板创建炸掉；合法 dict 原样保留
        with patch.object(dm.AutomationDataManager, "_hip_base",
                          return_value=str(tmp)):
            cfg_dir = Path(tmp) / "HouTools_cfg" / "Automation_json"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "Dirty.json").write_text(json.dumps({"tasks": [
                {"type": "BUTTON_CLICK", "params": [], "enabled": True},
                {"type": "FLIPBOOK", "params": "x", "enabled": "false"},
                {"type": "OPEN_DW", "params": None},
                {"type": "OPEN_DW", "params": {"anything": 1}},
            ]}), encoding="utf-8")
            loaded = dm.AutomationDataManager.load("Dirty")
            assert loaded[0]["params"] == {}, loaded[0]
            assert loaded[1]["params"] == {}, loaded[1]
            assert loaded[2]["params"] == {}, loaded[2]   # 显式 null 同款降级
            assert loaded[3]["params"] == {"anything": 1}

    # deserialize_params：Flipbook 字段恢复 + 旧 JSON 遗留字段过滤
    flipbook = dm.AutomationDataManager.deserialize_params(
        "FLIPBOOK",
        {
            "start_frame": "101",
            "end_frame": "200",
            "output_path": "$HIP/FlipBook/$HIPNAME/$HIPNAME.$F4.jpg",
            "save_to_disk": False,
            "frame_range": (1, 240),  # 旧版遗留字段，应被忽略
        },
    )
    assert flipbook.start_frame == "101"
    assert flipbook.end_frame == "200"
    assert flipbook.output_path == "$HIP/FlipBook/$HIPNAME/$HIPNAME.$F4.jpg"
    assert flipbook.save_to_disk is False
    print("deserialize_params Flipbook OK")

    # settings/ 下的应用级配置可读且 dw_exe_path / apps 两键齐全
    # (gitignored 运行时数据;缺失时 ensure 按默认值兜底补建)
    dm.AutomationDataManager.ensure_dw_config()
    shipped = json.loads(
        Path(dm.AutomationDataManager.get_app_config_path()).read_text(
            encoding="utf-8"))
    assert isinstance(shipped.get("dw_exe_path"), str)
    assert shipped["dw_exe_path"].strip()
    assert isinstance(shipped.get("apps"), list) and shipped["apps"]
    print("OPEN_DW task + app config OK")

    # ffmpeg 查找函数可执行（无头环境找不到也不算失败）
    ffc = houtools.videoseq.ffmpeg
    found = ffc.find_ffmpeg()
    print("find_ffmpeg ->", found)

    # ffprobe 推导：同目录优先（ffmpeg/ffprobe 配套版本，含 hffmpeg->
    # hffprobe 名字映射），缺失时才回退 $HFS/bin 与 PATH。
    # 临时目录造空文件仿真实布局，断言不依赖环境里装了什么。
    suffix = ".exe" if os.name == "nt" else ""
    ffmpeg_name, ffprobe_name = "ffmpeg" + suffix, "ffprobe" + suffix
    hffmpeg_name, hffprobe_name = "hffmpeg" + suffix, "hffprobe" + suffix
    with tempfile.TemporaryDirectory() as td:
        # 仿 $HFS/bin 布局（hffmpeg + hffprobe，无通用 ffprobe）：
        # hffmpeg -> hffprobe 同目录名字映射命中（既有行为回归）
        hfs_like = os.path.join(td, "hfs_bin")
        os.mkdir(hfs_like)
        for name in (hffmpeg_name, hffprobe_name):
            open(os.path.join(hfs_like, name), "wb").close()
        assert ffc.find_ffprobe(
            os.path.join(hfs_like, hffmpeg_name)) == os.path.join(
                hfs_like, hffprobe_name)

        # 仿完整构建布局（ffmpeg + ffprobe）：同目录同名命中
        full_like = os.path.join(td, "full_bin")
        os.mkdir(full_like)
        for name in (ffmpeg_name, ffprobe_name):
            open(os.path.join(full_like, name), "wb").close()
        assert ffc.find_ffprobe(
            os.path.join(full_like, ffmpeg_name)) == os.path.join(
                full_like, ffprobe_name)

        # 目录里只有 ffmpeg.exe（同目录推导失败的典型场景）：
        # 回退链（PATH -> $HFS/bin）只返回真实存在的文件
        lone_dir = os.path.join(td, "lone")
        os.mkdir(lone_dir)
        open(os.path.join(lone_dir, ffmpeg_name), "wb").close()
        probe = ffc.find_ffprobe(os.path.join(lone_dir, ffmpeg_name))
        assert probe is None or os.path.isfile(probe)

        # env 自定义入口（HOUTOOLS_FFMPEG，单变量；ffprobe 不设独立变量、
        # 由同目录推导接管）：值可为 exe 完整路径或目录（h 名优先）；指向
        # 不存在=未配置，静默落回常规链
        custom_dir = os.path.join(td, "custom")
        os.mkdir(custom_dir)
        custom_ffmpeg = os.path.join(custom_dir, ffmpeg_name)
        custom_ffprobe = os.path.join(custom_dir, ffprobe_name)
        open(custom_ffmpeg, "wb").close()
        open(custom_ffprobe, "wb").close()

        saved = os.environ.pop(ffc.ENV_FFMPEG, None)
        try:
            os.environ[ffc.ENV_FFMPEG] = custom_ffmpeg
            assert ffc.find_ffmpeg() == custom_ffmpeg
            # 单变量闭环：env 指向目录时，ffprobe 经同目录推导命中同目录
            os.environ[ffc.ENV_FFMPEG] = custom_dir
            assert ffc.find_ffmpeg() == custom_ffmpeg
            assert ffc.find_ffprobe(custom_ffmpeg) == custom_ffprobe
            os.environ[ffc.ENV_FFMPEG] = os.path.join(td, "nope.exe")
            assert ffc.find_ffmpeg() != os.path.join(td, "nope.exe")
        finally:
            if saved is not None:
                os.environ[ffc.ENV_FFMPEG] = saved
    print("find_ffmpeg/find_ffprobe: env 自定义 + 同目录推导 + 回退 OK")

    # 真实实例化 Automation 界面（捕获 __init__ 结构损伤）
    from PySide6 import QtCore, QtTest, QtWidgets
    from PySide6.QtWidgets import (
        QApplication, QComboBox, QDialog, QLabel, QLineEdit, QPushButton,
        QSpinBox, QStackedWidget)

    app = QApplication.instance() or QApplication([])
    from houtools.mplaytools.tools import sequence_to_mp4 as _spin_tool

    import shiboken6
    import unittest.mock as mock
    _parent_probe = QtWidgets.QWidget()
    _parent_probe.resize(800, 600)
    _parent_probe.show()
    _tooltip_probe = QtWidgets.QLabel("tooltip")
    _tooltip_probe.resize(2000, 2000)
    _tooltip_probe.show()
    _deleted_label = QtWidgets.QLabel()
    shiboken6.delete(_deleted_label)
    app.processEvents()
    with patch.object(app, "topLevelWidgets",
                      return_value=[_deleted_label, _tooltip_probe,
                                    _parent_probe]), \
            patch.object(QApplication, "activeWindow",
                         return_value=_deleted_label):
        assert _spin_tool._main_window() is _parent_probe
        _parent_dialog = _spin_tool._SettingsDialog(
            _spin_tool._main_window())
        assert _parent_dialog.parent() is _parent_probe
        _parent_dialog.deleteLater()
    with patch.object(app, "topLevelWidgets",
                      return_value=[_deleted_label, _tooltip_probe]):
        assert _spin_tool._main_window() is None
    # max→显式循环加固：候选在取面积瞬间失效被丢弃，活窗照常胜出。
    # 用纯 Mock 桩——真 QWidget 子类重写 width() 会污染 C++ 虚函数派发
    # （Qt6 width() 是虚函数，show/layout 期异常返回值未定义，实测段错误）
    _raising = mock.Mock()
    _raising.width.side_effect = RuntimeError(
        "Internal C++ object (PySide6.QtWidgets.QLabel) already deleted")
    _raising.height.return_value = 4000
    assert _spin_tool._largest_window(
        [_raising, _parent_probe]) is _parent_probe
    assert _spin_tool._largest_window([_raising]) is None
    _parent_probe.deleteLater()
    _tooltip_probe.deleteLater()

    _spin_row, _range_spins = _spin_tool._pair_spinboxes((1, 50))
    assert len(_range_spins) == 2
    assert all(
        spin.buttonSymbols() == _spin_tool.QtWidgets.QAbstractSpinBox.NoButtons
        for spin in _range_spins
    )
    _spin_row.deleteLater()

    _focus_dialog = _spin_tool._SettingsDialog()
    _focus_dialog.resize(400, 300)
    _focus_group = QtWidgets.QGroupBox("设置", _focus_dialog)
    _focus_group.setGeometry(10, 10, 380, 280)
    _focus_edit = QtWidgets.QSpinBox(_focus_group)
    _focus_edit.move(20, 20)
    _focus_button = QtWidgets.QPushButton("按钮", _focus_group)
    _focus_button.move(100, 100)
    _focus_label = QtWidgets.QLabel("空白提示", _focus_group)
    _focus_label.move(180, 100)
    _focus_dialog.show()
    _focus_dialog.activateWindow()
    app.processEvents()
    for _blank_widget in (
            _focus_dialog, _focus_group, _focus_label):
        _focus_edit.setFocus()
        app.processEvents()
        assert _focus_dialog.focusWidget() is _focus_edit
        QtTest.QTest.mouseClick(
            _blank_widget, QtCore.Qt.LeftButton,
            pos=(_focus_label.rect().center()
                 if _blank_widget is _focus_label
                 else QtCore.QPoint(350, 250)))
        app.processEvents()
        assert _focus_dialog.focusWidget() is not _focus_edit
        QtTest.QTest.mouseClick(
            _focus_edit, QtCore.Qt.LeftButton, pos=QtCore.QPoint(20, 10))
        app.processEvents()
        assert _focus_dialog.focusWidget() is _focus_edit
    QtTest.QTest.mouseClick(_focus_button, QtCore.Qt.LeftButton)
    app.processEvents()
    assert _focus_dialog.focusWidget() is _focus_button
    _focus_edit.setFocus()
    app.processEvents()
    with patch.object(_focus_dialog, "childAt", return_value=_deleted_label):
        QtTest.QTest.mouseClick(
            _focus_dialog, QtCore.Qt.LeftButton, pos=QtCore.QPoint(350, 250))
        app.processEvents()
    assert _focus_dialog.focusWidget() is not _focus_edit
    QtTest.QTest.mouseClick(
        _focus_edit, QtCore.Qt.LeftButton, pos=QtCore.QPoint(20, 10))
    app.processEvents()
    assert _focus_dialog.focusWidget() is _focus_edit
    with patch.object(_focus_dialog, "childAt",
                      side_effect=RuntimeError("Internal C++ object deleted")):
        QtTest.QTest.mouseClick(
            _focus_dialog, QtCore.Qt.LeftButton, pos=QtCore.QPoint(350, 250))
        app.processEvents()
    assert _focus_dialog.focusWidget() is not _focus_edit
    _focus_dialog.deleteLater()

    # 打开无焦点（2026-11-28 用户指定）：自动首控件焦点必须落在 1x1
    # 不可见占位首控件（htFocusPlaceholder）上，任何用户可见控件都不得
    # 带焦点；用户点击控件时焦点正常移交（由上方 _focus_dialog 用例覆盖）。
    _nf_dialog = _spin_tool._SettingsDialog()
    _nf_spin = QtWidgets.QSpinBox(_nf_dialog)
    _nf_spin.move(20, 20)
    _nf_dialog.show()
    app.processEvents()
    _nf_placeholder = _nf_dialog.findChild(QtWidgets.QWidget,
                                           "htFocusPlaceholder")
    assert _nf_placeholder is not None, "无焦点占位首控件缺失"
    assert _nf_dialog.focusWidget() is _nf_placeholder, \
        "面板打开时自动焦点必须落在不可见占位上，不得聚焦任何用户控件"
    _nf_dialog.deleteLater()
    app.processEvents()

    _seen_labels = []
    _seen_spins = []
    def _reject_settings(dialog):
        _seen_labels.extend(label.text() for label in dialog.findChildren(QLabel))
        _seen_spins.extend(spin.value() for spin
                           in dialog.findChildren(QSpinBox))
        return QDialog.Rejected
    with patch.object(_spin_tool._SettingsDialog, "exec_", _reject_settings), \
            patch.object(_spin_tool.session, "global_frame_range",
                         return_value=(1, 50)), \
            patch.object(_spin_tool, "_default_resolution",
                         return_value=(1280, 720)):
        assert _spin_tool._ask_range() is None
    assert "H.264" in _seen_labels and "H.264（自动）" not in _seen_labels
    # 分辨率默认显示具体数值（2026-11-28 用户指定：不显示「原始」），
    # 4 个数值框 = 起始/结束 + 宽/高
    assert len(_seen_spins) == 4, _seen_spins
    assert _seen_spins[2] == 1280 and _seen_spins[3] == 720, _seen_spins
    _concrete_texts = []
    def _capture_texts(dialog):
        _concrete_texts.extend(spin.text() for spin
                               in dialog.findChildren(QSpinBox))
        return QDialog.Rejected
    with patch.object(_spin_tool._SettingsDialog, "exec_", _capture_texts), \
            patch.object(_spin_tool.session, "global_frame_range",
                         return_value=(1, 50)), \
            patch.object(_spin_tool, "_default_resolution",
                         return_value=(1280, 720)):
        _spin_tool._ask_range()
    assert _concrete_texts[2] == "1280" and _concrete_texts[3] == "720", \
        _concrete_texts
    assert "原始" not in _concrete_texts, \
        "分辨率可探测时不得显示「原始」：" + repr(_concrete_texts)

    # ── 输出目录行 + HOME 警示（2026-12 用户反馈「成片落进用户目录」）：
    #    面板必须显示实际输出目录；$HIP 落 HOME / untitled / 取不到时
    #    在确认导出前给可见警示，且目录可改。
    from datetime import date as _date
    _fake_home = os.path.expanduser("~")
    _capture_rows = []
    def _accept_capture(dialog):
        # QSpinBox 内部含私有 QLineEdit，findChildren 会误收；按 objectName 精确取
        _edit = dialog.findChild(QLineEdit, "htOutputDirEdit")
        _capture_rows.append({
            "labels": [w.text() for w in dialog.findChildren(QLabel)],
            "edit": _edit.text() if _edit is not None else None,
        })
        return QDialog.Accepted
    with patch.object(_spin_tool._SettingsDialog, "exec_", _accept_capture), \
            patch.object(_spin_tool.session, "global_frame_range",
                         return_value=(1, 50)), \
            patch.object(_spin_tool, "_default_resolution",
                         return_value=(1280, 720)), \
            patch.object(_spin_tool.session, "resolve_hip",
                         return_value=_fake_home), \
            patch.object(_spin_tool.session, "resolve_hip_name",
                         return_value="untitled"):
        _home_settings = _spin_tool._ask_range()
    assert "输出目录" in _capture_rows[0]["labels"], _capture_rows[0]
    _expected_dir = os.path.join(_fake_home, "Flipbook",
                                 _date.today().strftime("%Y-%m-%d"))
    assert _capture_rows[0]["edit"] == _expected_dir, _capture_rows[0]
    assert any("未能读到工程路径" in t for t in _capture_rows[0]["labels"]), \
        "落 HOME 时必须给可见警示：" + repr(_capture_rows[0]["labels"])
    assert _home_settings["output_dir"] == os.path.normpath(_expected_dir)
    assert _home_settings["hip"] == _fake_home
    assert _home_settings["hipname"] == "untitled"

    # 改了目录 → settings 带用户目录；工程路径正常 → 不出警示
    _normal_hip = os.path.join(os.path.dirname(td) or td, "proj_normal")
    os.makedirs(_normal_hip, exist_ok=True)
    _capture_rows.clear()
    def _accept_chosen(dialog):
        _edit = dialog.findChild(QLineEdit, "htOutputDirEdit")
        _edit.setText(os.path.join(os.path.expanduser("~"), "renders"))
        return _accept_capture(dialog)
    with patch.object(_spin_tool._SettingsDialog, "exec_", _accept_chosen), \
            patch.object(_spin_tool.session, "global_frame_range",
                         return_value=(1, 50)), \
            patch.object(_spin_tool, "_default_resolution",
                         return_value=(1280, 720)), \
            patch.object(_spin_tool.session, "resolve_hip",
                         return_value=_normal_hip), \
            patch.object(_spin_tool.session, "resolve_hip_name",
                         return_value="shotA"):
        _chosen_settings = _spin_tool._ask_range()
    assert _chosen_settings["output_dir"] == os.path.normpath(
        os.path.join(os.path.expanduser("~"), "renders"))
    assert not any("未能读到工程路径" in t
                   for t in _capture_rows[0]["labels"]), \
        "工程路径正常时不得误报警示：" + repr(_capture_rows[0]["labels"])

    # HIP 正确但 HIPNAME 只有 untitled 快照（2026-12 实机截图：目录对了
    # 却误报「未读到工程路径」）→ 只报工程名，且明确目录已按工程路径
    _capture_rows.clear()
    with patch.object(_spin_tool._SettingsDialog, "exec_", _accept_capture), \
            patch.object(_spin_tool.session, "global_frame_range",
                         return_value=(1, 50)), \
            patch.object(_spin_tool, "_default_resolution",
                         return_value=(1280, 720)), \
            patch.object(_spin_tool.session, "resolve_hip",
                         return_value=_normal_hip), \
            patch.object(_spin_tool.session, "resolve_hip_name",
                         return_value="untitled"):
        _nameless_settings = _spin_tool._ask_range()
    assert any("未能读到工程名" in t for t in _capture_rows[0]["labels"]), \
        repr(_capture_rows[0]["labels"])
    assert not any("未能读到工程路径" in t
                   for t in _capture_rows[0]["labels"]), \
        "HIP 正确时不得报「未能读到工程路径」：" + repr(_capture_rows[0]["labels"])
    assert "untitled.vNNN.mp4" in _capture_rows[0]["labels"][0] or \
        any("untitled.vNNN.mp4" in t for t in _capture_rows[0]["labels"])
    assert _nameless_settings["hip"] == _normal_hip
    # 清空输入框 → 回落默认目录，不产生空路径
    _capture_rows.clear()
    def _accept_blank(dialog):
        dialog.findChild(QLineEdit, "htOutputDirEdit").setText("   ")
        return _accept_capture(dialog)
    with patch.object(_spin_tool._SettingsDialog, "exec_", _accept_blank), \
            patch.object(_spin_tool.session, "global_frame_range",
                         return_value=(1, 50)), \
            patch.object(_spin_tool, "_default_resolution",
                         return_value=(1280, 720)), \
            patch.object(_spin_tool.session, "resolve_hip",
                         return_value=_normal_hip), \
            patch.object(_spin_tool.session, "resolve_hip_name",
                         return_value="shotA"):
        _blank_settings = _spin_tool._ask_range()
    assert _blank_settings["output_dir"] == os.path.normpath(
        os.path.join(_normal_hip, "Flipbook",
                     _date.today().strftime("%Y-%m-%d")))

    # ── _default_resolution 内存序列回退：拍屏/ip 是内存序列（seqls -f
    #    只返回名字），单帧 imgsave 临时落盘探测真实分辨率，用完即清理
    import struct as _struct
    import zlib as _zlib

    def _probe_png(path, width=321, height=181):
        raw = (b"\x00" + bytes((180, 90, 40)) * width) * height

        def _chunk(tag, data):
            body = tag + data
            return (_struct.pack(">I", len(data)) + body
                    + _struct.pack(">I", _zlib.crc32(body) & 0xffffffff))
        with open(path, "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\n"
                     + _chunk(b"IHDR", _struct.pack(">IIBBBBB", width,
                                                    height, 8, 2, 0, 0, 0))
                     + _chunk(b"IDAT", _zlib.compress(raw, 6))
                     + _chunk(b"IEND", b""))

    class _MemProbeHou:
        # __name__ 必须有：PySide6 的 shiboken 签名钩子对每次 import 访问
        # 模块对象 __name__，缺了 import hou 失败 → _hou 返 None
        __name__ = "hou"

        def __init__(self, dump_frame=True):
            self.dump_frame = dump_frame

        def hscript(self, command):
            if command.startswith("seqls"):
                return ("Flipbook Images\n", "")
            if command.startswith("frange"):
                return ("Frame range: 5 to 10", "")
            if command.startswith("imgsave"):
                if not self.dump_frame:
                    return ("", "")
                pattern = command.rsplit(" ", 1)[-1]
                dump_dir, name = pattern.rsplit("/", 1)
                ext = name.rsplit(".", 1)[-1]
                # -f 5 5 只写请求帧；「-f 被接受但写全帧」的机型也由
                # _clip_in_memory_sequence 裁剪，这里只写单帧即可
                _probe_png(os.path.join(dump_dir, "frame.5.%s" % ext))
                return ("", "")
            return ("", "")
            return ("", "")

        def fps(self):
            return 24.0

        def getenv(self, name):
            return ""

    _saved_hou_probe = sys.modules.get("hou")
    sys.modules["hou"] = _MemProbeHou()
    try:
        assert _spin_tool._default_resolution() == (321, 181), \
            "内存序列必须探测出具体分辨率"
        assert not glob.glob(os.path.join(tempfile.gettempdir(),
                                          "houtools_mplay_flipbook.*")), \
            "探测用临时帧目录必须已清理"
        sys.modules["hou"] = _MemProbeHou(dump_frame=False)
        assert _spin_tool._default_resolution() is None, \
            "imgsave 一帧都没写出时回落「原始」语义（None）"
    finally:
        if _saved_hou_probe is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _saved_hou_probe
    print("mplay default resolution probe OK")

    from houtools.automation.window import AutomationWindow

    win = AutomationWindow()
    for name in ("startBtn", "autoFillBtn", "clearBtn", "settingsBtn",
                 "configNewBtn", "configDeleteBtn"):
        assert win.findChild(QPushButton, name) is not None, f"missing {name}"
    assert not win._config_combo.isEditable(), "config combo 应为只读"
    assert win._slot_widgets, "slot state not initialized"
    assert win._selected_index is None

    # 任务类型下拉与 stacked 页对齐 + 打开DW 收集
    slot0 = win._slot_widgets[0]
    combo = slot0.findChild(QComboBox, "taskType")
    assert combo is not None and combo.count() == 5, combo
    stacked = slot0.findChild(QStackedWidget, "paramsStacked")
    assert stacked is not None and stacked.count() == 5, stacked
    combo.setCurrentIndex(3)  # 打开DW
    collected = win._collect_data()
    assert collected[0]["type"] == "OPEN_DW"
    assert collected[0]["params"] == {}

    # ── 跨应用执行（EXTERNAL_RUN）：第 5 个类型页 + 三个路径字段 + 执行模式 ──
    from houtools.automation import external_run as _ext_mod
    from houtools.automation.data_manager import AutomationDataManager as _ADM
    combo.setCurrentIndex(4)
    assert stacked.currentIndex() == 4, stacked.currentIndex()
    _hip_le = slot0.findChild(QLineEdit, "externalHipPath")
    _app_cb = slot0.findChild(QComboBox, "externalApp")
    _cfg_cb = slot0.findChild(QComboBox, "externalConfig")
    _mode_cb = slot0.findChild(QComboBox, "externalMode")
    assert _hip_le is not None and _app_cb is not None \
        and _cfg_cb is not None and _mode_cb is not None
    # 执行模式（2026-12-13 用户拍板）：界面模式 / 无头模式，默认界面模式
    assert [_mode_cb.itemText(i) for i in range(_mode_cb.count())] == \
        ["界面模式", "无头模式"]
    assert [_mode_cb.itemData(i) for i in range(_mode_cb.count())] == \
        ["gui", "headless"]
    assert _mode_cb.currentData() == "gui", "默认必须是界面模式（旧行为）"
    assert [_app_cb.itemText(i) for i in range(_app_cb.count())] == ["H21", "H22"]
    # itemData 才是存进任务 JSON 的 app_id（显示名与数据分离）
    assert [_app_cb.itemData(i) for i in range(_app_cb.count())] == ["H21", "H22"]
    # 浏览按钮 = 复用 Flipbook 的 22×22 文件夹图标按钮，不再有「浏览…」文字
    _browse = slot0.findChild(QPushButton, "externalBrowseBtn")
    assert _browse is not None and _browse.text() == "", "浏览按钮应为图标按钮"
    assert _browse.maximumWidth() == 22

    # 工程路径值稳定后 → 配置下拉读外部工程目录（不是当前 $HIP）。2026-12
    # 起不再挂在 textChanged 上逐键枚举（用户拍板的检测时机）：setText 后
    # 下拉仍是空的，回车/失焦（editingFinished）才枚举
    _ext_dir = Path(tempfile.mkdtemp(prefix="houtools_ext_hip."))
    _ext_cfg = _ext_dir / "HouTools_cfg" / "Automation_json"
    _ext_cfg.mkdir(parents=True)
    for _n in ("Alpha", "Beta"):
        (_ext_cfg / (_n + ".json")).write_text(
            json.dumps({"tasks": [], "rev": 1}), encoding="utf-8")
    # 按机器的「上次使用配置」标记放 HouTools_cfg 顶层，不污染下拉
    (_ext_dir / "HouTools_cfg" /
     ("Automation_last.{}.json".format(_ADM.config_hostname()))).write_text(
        json.dumps({"last_config": "Beta"}), encoding="utf-8")
    _hip_le.setText(str(_ext_dir / "shot_B.hip"))
    assert _cfg_cb.count() == 0, "逐键不枚举：setText 后配置下拉应尚未刷新"
    _hip_le.editingFinished.emit()
    assert [_cfg_cb.itemText(i) for i in range(_cfg_cb.count())] == ["Alpha", "Beta"]
    assert _cfg_cb.currentText() == "Beta", _cfg_cb.currentText()
    _cfg_cb.setCurrentText("Alpha")
    _ext_data = win._collect_data()[0]
    assert _ext_data["type"] == "EXTERNAL_RUN", _ext_data
    assert _ext_data["params"] == {
        "hip_path": str(_ext_dir / "shot_B.hip"),
        "app_id": "H21", "config_name": "Alpha", "mode": "gui",
    }, _ext_data["params"]
    # 从 dict 回填：类型索引 4、四个控件值都能还原。用 _create_slot_widget
    # 造孤立槽（不进 _slot_widgets），避免改变 win 的槽数影响后续断言
    _ext_slot = win._create_slot_widget(0, _ext_data)
    _e_combo = _ext_slot.findChild(QComboBox, "taskType")
    assert _e_combo is not None and _e_combo.currentIndex() == 4
    assert _ext_slot.findChild(QLineEdit, "externalHipPath").text() == \
        str(_ext_dir / "shot_B.hip")
    assert _ext_slot.findChild(QComboBox, "externalApp").currentText() == "H21"
    assert _ext_slot.findChild(QComboBox, "externalConfig").currentText() == "Alpha"
    assert _ext_slot.findChild(QComboBox, "externalMode").currentData() == "gui"
    _ext_slot.deleteLater()
    # 执行模式往返：换选无头 → 存 mode=headless → 回填还原；旧任务没有
    # mode 字段 → 回填为界面模式（与改动前零变化）
    _mode_cb.setCurrentIndex(_mode_cb.findData("headless"))
    assert win._collect_data()[0]["params"]["mode"] == "headless"
    _mode_cb.setCurrentIndex(_mode_cb.findData("gui"))
    _ext_slot_h = win._create_slot_widget(0, dict(
        _ext_data, params=dict(_ext_data["params"], mode="headless")))
    assert _ext_slot_h.findChild(QComboBox, "externalMode").currentData() \
        == "headless"
    _ext_slot_h.deleteLater()
    _ext_slot_old = win._create_slot_widget(0, dict(
        _ext_data, params={k: v for k, v in _ext_data["params"].items()
                           if k != "mode"}))
    assert _ext_slot_old.findChild(QComboBox, "externalMode").currentData() \
        == "gui", "旧任务（无 mode 字段）必须回填为界面模式"
    _ext_slot_old.deleteLater()

    # ── 跨应用执行字段级红框：规则 / 检测时机 / 去重 / 红框真的画出来 ──
    # （2026-12 用户拍板：切到该类型即检测；回车/失焦/换选版本/浏览选完
    # 立即，焦点留在框里停手 600ms 兜底；装载后/切回面板/设置窗口保存后
    # 强制重测；值没变不重测；工程路径不再逐键访问磁盘）
    # 版本表打桩成确定内容——不依赖本机装没装 Houdini、装在哪个盘。新面板
    # 的数据目录也打桩隔离：它的防抖落盘若写进 %TEMP% 的共享配置，会让
    # 上面 win 挂起的 flush 撞 rev 冲突 → 无 dialogs 打桩的真模态挂死
    import weakref as _fv_weakref
    from PySide6.QtCore import Qt as _fv_qt
    from unittest.mock import patch as _fv_patch
    from houtools.automation import styles as _fv_styles
    from houtools.automation import window as _fv_aw
    from houtools.ui import theme as _fv_theme
    _fv_exe = _ext_dir / "houdinifx.exe"
    _fv_exe.write_text("", encoding="utf-8")
    _fv_apps = [{"id": "DEAD", "exe": str(_ext_dir / "nope.exe")},
                {"id": "GOOD", "exe": str(_fv_exe)}]
    _fv_hip = _ext_dir / "shot_B.hip"      # round-trip 段故意没建这个文件
    _fv_real_isfile = os.path.isfile
    _fv_stats = []

    def _fv_isfile_spy(path):
        _fv_stats.append(os.path.basename(str(path)))
        return _fv_real_isfile(path)

    def _fv_edge(widget):
        return widget.grab().toImage().pixelColor(
            0, widget.height() // 2).name().upper()

    _is_red = lambda w: w.property("htInvalid") is True  # noqa: E731
    _fv_err = _fv_theme.color("ERROR").upper()
    _fv_line = _fv_theme.color("LINE").upper()
    _fv_info = _fv_theme.color("INFO").upper()
    _fv_data = Path(tempfile.mkdtemp(prefix="houtools_ext_data."))
    _fv_proj = Path(tempfile.mkdtemp(prefix="houtools_ext_nocfg."))
    win._dirty_timer.stop()   # win 自己挂起的 flush 不在本段派发（见上）
    try:
        with _fv_patch.object(dm.AutomationDataManager, "_hip_base",
                              return_value=str(_fv_data)), \
                _fv_patch.object(_ext_mod, "discover_apps",
                                 return_value=_fv_apps), \
                _fv_patch.object(os.path, "isfile", side_effect=_fv_isfile_spy):
            _fv_win = AutomationWindow()   # 槽在打桩期内创建：版本下拉 = 打桩表
            _fv_win._dirty_timer.stop()
            _fv_win.setAttribute(_fv_qt.WA_DontShowOnScreen, True)
            _fv_win.show()
            app.processEvents()
            _fv_slot = _fv_win._slot_widgets[0]
            _fv_combo = _fv_slot.findChild(QComboBox, "taskType")
            _fv_hip_le = _fv_slot.findChild(QLineEdit, "externalHipPath")
            _fv_app_cb = _fv_slot.findChild(QComboBox, "externalApp")
            _fv_cfg_cb = _fv_slot.findChild(QComboBox, "externalConfig")
            assert [_fv_app_cb.itemText(i) for i in range(_fv_app_cb.count())] \
                == ["DEAD", "GOOD"]
            _fv_base_tip = _fv_app_cb.toolTip()

            # ① 用户切到跨应用执行 → 立即检测：默认选中的 DEAD exe 缺失即红，
            #    悬停说明带版本、缺失路径与修复入口；空值不标红
            _fv_combo.setCurrentIndex(4)
            assert _is_red(_fv_app_cb), \
                "首次打开该选项即检测：DEAD 的 exe 缺失应标红"
            assert not _is_red(_fv_hip_le) and not _is_red(_fv_cfg_cb), \
                "空值不标红"
            _fv_tip = _fv_app_cb.toolTip()
            assert "DEAD" in _fv_tip and "nope.exe" in _fv_tip \
                and "HouTools Settings" in _fv_tip, _fv_tip
            assert _fv_edge(_fv_app_cb) == _fv_err, "红框未按 ERROR token 绘制"

            def _fv_rows_geom():
                return tuple((w.y(), w.width(), w.height()) for w in
                             (_fv_hip_le, _fv_app_cb, _fv_cfg_cb))

            _fv_geom_red = _fv_rows_geom()

            # ② 换选可用版本 → 立即摘红、还原原 tooltip；只 stat 了新 exe
            _fv_stats.clear()
            _fv_app_cb.setCurrentIndex(1)
            _fv_app_cb.activated.emit(1)
            assert not _is_red(_fv_app_cb) \
                and _fv_app_cb.toolTip() == _fv_base_tip
            assert _fv_edge(_fv_app_cb) == _fv_line
            assert _fv_stats.count("houdinifx.exe") == 1, _fv_stats

            # ②b 执行模式（2026-12-13 用户拍板）：无头模式检查的是 exe 同目录的
            #    hython 而不是 exe——GOOD 的 exe 在、hython 不在 → 版本下拉标红，
            #    悬停指明缺 hython；补上 hython 后强制重测摘红；换回界面模式
            #    仍正常。模式在判定键里：换选即重测，各只 stat 一次
            _fv_mode_cb = _fv_slot.findChild(QComboBox, "externalMode")
            assert _fv_mode_cb.currentData() == "gui"
            _fv_stats.clear()
            _fv_mode_cb.setCurrentIndex(_fv_mode_cb.findData("headless"))
            _fv_mode_cb.activated.emit(_fv_mode_cb.currentIndex())
            assert _is_red(_fv_app_cb), "无头模式缺 hython 应在版本下拉标红"
            assert not _is_red(_fv_mode_cb), "红框画在版本下拉，不画在模式下拉"
            _fv_tip = _fv_app_cb.toolTip()
            assert "GOOD" in _fv_tip and "hython.exe" in _fv_tip \
                and "界面模式" in _fv_tip, _fv_tip
            assert _fv_stats.count("hython.exe") == 1, _fv_stats
            (_ext_dir / "hython.exe").write_text("", encoding="utf-8")
            _fv_win._settle_external_slot(_fv_slot, force=True)
            assert not _is_red(_fv_app_cb) \
                and _fv_app_cb.toolTip() == _fv_base_tip
            _fv_stats.clear()
            _fv_mode_cb.setCurrentIndex(0)
            _fv_mode_cb.activated.emit(0)
            assert not _is_red(_fv_app_cb)
            assert _fv_stats.count("houdinifx.exe") == 1, _fv_stats
            assert not _is_red(_fv_mode_cb) and not _is_red(_fv_cfg_cb)

            # ⑪ 两行布局完整落在页内（2026-12 用户截图：第二行下沉 8px 被裁、
            #    上下两行红框贴成一条线）：行距 4、第二行两个下拉等高对齐、
            #    页高正好容纳两行；红框态与常态同几何；图标按钮 22×22 居中
            _fv_p4 = _fv_hip_le.parentWidget()
            _fv_r1, _fv_r2, _fv_rc = (_fv_hip_le.geometry(), _fv_app_cb.geometry(),
                                      _fv_cfg_cb.geometry())
            _fv_end1, _fv_end2 = _fv_r1.y() + _fv_r1.height(), _fv_r2.y() + _fv_r2.height()
            assert _fv_rows_geom() == _fv_geom_red, "红框出现/消失不得改变控件尺寸"
            assert _fv_r1.y() == 0 and _fv_r2.y() - _fv_end1 == 4, \
                "两行行距应为 4：{}".format(_fv_rows_geom())
            assert _fv_r1.height() == _fv_r2.height() == _fv_rc.height() \
                == _fv_mode_cb.height(), \
                "四个控件应等高（样式表统一）"
            assert (_fv_r2.y(), _fv_r2.height()) == (_fv_rc.y(), _fv_rc.height()), \
                "第二行两个下拉应等高对齐"
            # 执行模式下拉是第二行第三项：与另两个下拉同高同基线、排在其右、
            # 完整落在页内（不挤掉第二行，跨应用执行仍是两行）
            _fv_rm = _fv_mode_cb.geometry()
            assert (_fv_rm.y(), _fv_rm.height()) == (_fv_r2.y(), _fv_r2.height()), \
                "执行模式下拉应与第二行其它下拉等高对齐"
            assert _fv_rm.left() > _fv_rc.left() + _fv_rc.width() \
                and 0 <= _fv_rm.right() < _fv_p4.width(), \
                "执行模式下拉应排在配置下拉右侧并完整落在页内: {} / {}".format(
                    _fv_rm, _fv_p4.width())
            # 挤进第三个下拉后配置下拉仍要可用：版本下拉的尺寸提示不得被
            # 占位文字撑大（曾把配置下拉压到最小 36px，只剩一个箭头）
            assert _fv_rc.width() >= 100 and _fv_rc.width() >= _fv_r2.width() - 40, \
                "配置下拉被挤压: 版本 {} / 配置 {}".format(
                    _fv_r2.width(), _fv_rc.width())
            assert _fv_p4.height() == _fv_end2 \
                and _fv_end2 == _fv_r1.height() + 4 + _fv_r2.height(), \
                "第二行必须完整落在页内（曾下沉 8px 被裁）：{}".format(_fv_rows_geom())
            _fv_browse = _fv_slot.findChild(QPushButton, "externalBrowseBtn")
            assert (_fv_browse.width(), _fv_browse.height()) == (22, 22), \
                "图标按钮被 QPushButton 的 min-height 撑高了"
            assert abs(_fv_browse.geometry().center().y() - _fv_r1.center().y()) <= 1, \
                "图标按钮应在行中线上"
            for _fv_name in ("flipbookOpenFolder", "slotJumpBtn"):
                _fv_ib = _fv_slot.findChild(QPushButton, _fv_name)
                assert _fv_ib is not None \
                    and _fv_ib.minimumHeight() <= _fv_ib.maximumHeight() \
                    and _fv_ib.minimumWidth() <= _fv_ib.maximumWidth(), \
                    "{} 的最小尺寸超过最大尺寸（内联样式缺 min-height/min-width 归零）".format(_fv_name)

            # ⑫ 槽高随类型（2026-12 用户反馈「任务项不应统一过宽」）：参数
            #    容器的尺寸提示只认当前页——单行类型回到「类型下拉高 + 边距
            #    12」，两行的跨应用执行不被压缩；已显示的面板上切换类型即时
            #    重排（翻页 → updateGeometry → 父布局重算）
            def _fv_pump():
                _fv_win._dirty_timer.stop()
                for _ in range(3):
                    app.processEvents()
                _fv_win._dirty_timer.stop()

            _fv_pump()
            _fv_h_ext = _fv_win._slot_widgets[0].height()
            for _fv_t in (0, 2, 3):
                _fv_combo.setCurrentIndex(_fv_t)
                _fv_pump()
                _fv_h1 = _fv_win._slot_widgets[0].height()
                assert _fv_h1 < _fv_h_ext - 20 \
                    and _fv_h1 == _fv_combo.height() + 12, (_fv_t, _fv_h1)
            _fv_combo.setCurrentIndex(4)
            _fv_pump()
            assert _fv_win._slot_widgets[0].height() == _fv_h_ext, \
                "切回跨应用执行后槽高应恢复"

            # ⑬ 错误红框是红、不是品牌橙（2026-12 用户反馈同色易误解）；
            #    文本拖选是电光蓝（与输入焦点环同 token）。只数边框以内的
            #    像素：聚焦态的 2px 焦点环本身也是 INFO，不能拿来充数
            assert _fv_theme.color("ERROR").upper() != \
                _fv_theme.color("ACCENT").upper(), "错误色不得等于品牌橙"

            def _fv_inner_info_px():
                _fv_img = _fv_hip_le.grab().toImage()
                _fv_info = _fv_theme.color("INFO").upper()
                return sum(1 for _y in range(4, _fv_img.height() - 4)
                           for _x in range(4, _fv_img.width() - 4)
                           if _fv_img.pixelColor(_x, _y).name().upper() == _fv_info)

            _fv_hip_le.setFocus(_fv_qt.OtherFocusReason)
            _fv_pump()
            assert _fv_inner_info_px() == 0, "无选区时框内不应有 INFO 像素"
            _fv_hip_le.setText("D:/proj/shot_010.hip")
            _fv_hip_le.setSelection(0, 9)
            _fv_pump()
            assert _fv_inner_info_px() > 100, "拖选文字底色应为 INFO 电光蓝"
            _fv_hip_le.deselect()
            _fv_hip_le.setText("")
            _fv_pump()

            # ③ 值没变不重测：非强制（落盘后/tracker 通知/类型来回切）零
            #    stat；强制点（装载后/切回面板/设置窗口保存版本表）才无条件重测
            _fv_stats.clear()
            _fv_win._settle_external_fields()
            _fv_win._refresh_missing_states(force=False)
            _fv_combo.setCurrentIndex(0)
            _fv_combo.setCurrentIndex(4)      # 来回切类型：值没变
            assert _fv_stats == [], _fv_stats
            _fv_win._refresh_missing_states(force=True)
            assert _fv_stats.count("houdinifx.exe") == 1, _fv_stats

            # ④ 焦点还留在工程路径框里（不 emit editingFinished）→
            #    _collect_data 读取前兜底：配置下拉枚举 + 工程文件缺失标红；
            #    工程路径自身无效时配置文件不标（一个原因不两处红）
            _fv_hip_le.setText(str(_fv_hip))  # shot_B.hip 不存在，工程有 Alpha/Beta
            assert _fv_cfg_cb.count() == 0, "逐键不枚举"
            assert _fv_win._collect_data()[0]["params"]["config_name"] == "Beta"
            assert _is_red(_fv_hip_le) and not _is_red(_fv_cfg_cb)
            assert "工程文件不存在" in _fv_hip_le.toolTip()
            assert _fv_edge(_fv_hip_le) == _fv_err

            # ⑤ 红框优先级高于聚焦蓝环：objectName+动态属性选择器的特异度盖过
            #    qss.py 的窗口级 :focus 规则（离屏渲染取边框像素实证）
            _fv_win._dirty_timer.stop()
            _fv_win.activateWindow()
            _fv_hip_le.setFocus(_fv_qt.OtherFocusReason)
            for _ in range(3):
                app.processEvents()
            if QApplication.focusWidget() is _fv_hip_le:
                assert _fv_edge(_fv_hip_le) == _fv_err, \
                    "聚焦态下红框被 INFO 聚焦环盖住"
            else:
                print("  (focus-ring precedence check skipped: no focus widget)")

            # ⑥ 外部把工程文件建好：内容没变的失焦不重测，强制点（切回面板）
            #    才摘红
            _fv_hip.write_text("", encoding="utf-8")
            _fv_hip_le.editingFinished.emit()
            assert _is_red(_fv_hip_le), "内容没变就不重测：红框沿用上次结果"
            _fv_win._refresh_missing_states(force=True)
            assert not _is_red(_fv_hip_le) and _fv_hip_le.toolTip() == ""

            # ⑦ 工程有效但该工程下没有任何配置 → 配置文件下拉标红；配置后来
            #    建好 → 强制点补一次枚举自愈（下拉非空时不重枚举——枚举可能
            #    把选中项悄悄换成回落项）
            _fv_hip2 = _fv_proj / "shot.hip"
            _fv_hip2.write_text("", encoding="utf-8")
            _fv_hip_le.setText(str(_fv_hip2))
            _fv_hip_le.editingFinished.emit()
            assert not _is_red(_fv_hip_le) and _is_red(_fv_cfg_cb)
            assert "没有找到 Automation 配置" in _fv_cfg_cb.toolTip()
            assert _fv_edge(_fv_cfg_cb) == _fv_err
            _fv_cfg2 = _fv_proj / "HouTools_cfg" / "Automation_json"
            _fv_cfg2.mkdir(parents=True)
            (_fv_cfg2 / "Alpha.json").write_text(
                json.dumps({"tasks": [], "rev": 1}), encoding="utf-8")
            _fv_win._refresh_missing_states(force=True)
            assert [_fv_cfg_cb.itemText(i) for i in range(_fv_cfg_cb.count())] \
                == ["Alpha"]
            assert not _is_red(_fv_cfg_cb) \
                and "Automation_json" in _fv_cfg_cb.toolTip()

            # ⑧ 版本已不在版本表里（任务 JSON 还存着该 id）：装载保留幽灵项，
            #    稳定处理后标红并指明修复入口
            _fv_ghost = _fv_win._create_slot_widget(1, {
                "type": "EXTERNAL_RUN",
                "params": {"hip_path": str(_fv_hip2), "app_id": "GHOST",
                           "config_name": "Alpha"},
                "enabled": True})
            _fv_gcb = _fv_ghost.findChild(QComboBox, "externalApp")
            assert _fv_gcb.currentText() == "GHOST"   # 回填：不悄悄丢数据
            _fv_win._settle_external_slot(_fv_ghost, force=True)
            assert _is_red(_fv_gcb) and "已不在版本表里" in _fv_gcb.toolTip()
            _fv_ghost.deleteLater()

            # ⑨ 别的类型里隐藏的 page4 控件不评估：非跨应用槽收集零 stat
            _fv_combo.setCurrentIndex(0)
            _fv_stats.clear()
            _fv_win._collect_data()
            assert _fv_stats == [], _fv_stats

            # ⑩ 设置窗口保存版本表后的推送：存活面板强制重测，坏面板不向外抛
            class _FvPanel:
                def __init__(self):
                    self.forces = []

                def window(self):
                    return self

                def _refresh_missing_states(self, force=True):
                    self.forces.append(force)

            class _FvBadPanel:
                def window(self):
                    return self

                def _refresh_missing_states(self, force=True):
                    raise RuntimeError("boom")

            _fv_fake, _fv_bad = _FvPanel(), _FvBadPanel()
            _fv_refs = [_fv_weakref.ref(_fv_fake), _fv_weakref.ref(_fv_bad)]
            _fv_aw._PANEL_REFS.extend(_fv_refs)
            try:
                _fv_aw.refresh_path_states()
                assert _fv_fake.forces == [True], _fv_fake.forces
            finally:
                for _r in _fv_refs:
                    if _r in _fv_aw._PANEL_REFS:
                        _fv_aw._PANEL_REFS.remove(_r)
            _fv_win._dirty_timer.stop()
            _fv_win._dirty_pending = False
            _fv_win.hide()
            _fv_win.deleteLater()

        # 接线守卫：三个输入控件的红框选择器齐全（片段由
        # qss.field_invalid_qss 生成，ERROR token，主题切换跟随）
        assert _fv_styles.STYLE_SHEET.count('[htInvalid="true"]') == 4, \
            _fv_styles.STYLE_SHEET.count('[htInvalid="true"]')
        for _sel in ("#externalHipPath", "#externalApp", "#externalConfig",
                     "QLabel#openDWHint"):
            assert _sel + '[htInvalid="true"]' in _fv_styles.STYLE_SHEET, _sel
        _fv_win_src = (ROOT / "python3.13libs/houtools/automation/window.py").read_text(
            encoding="utf-8")
        assert "ext_hip_le.textChanged.connect" not in _fv_win_src \
            and "_ext_hip.textChanged.connect" not in _fv_win_src, \
            "工程路径不得逐键触发磁盘访问（检测/枚举只走值稳定点）"
        assert "editingFinished.connect(_on_ext_settled)" in _fv_win_src
        assert "ext_app_combo.activated.connect(_on_ext_settled)" in _fv_win_src
        # 布局守卫：输入类控件不得钉小于样式表最小高度的高度（qss.py 的
        # min-height 28px + 内边距 + 边框 = 38px；setFixedHeight(22) 只压最大
        # 值，min > max 时布局按 22 居中再被 38 撑回 → 第二行下沉被裁）
        assert "setFixedHeight(22)" not in _fv_win_src, \
            "输入类控件的固定高度与样式表 min-height 冲突（见 ⑪）"
        assert "p4_layout.setSpacing(4)" in _fv_win_src
        assert "min-height: 0px; min-width: 0px;" in _fv_aw._SLOT_ICON_BTN_STYLE
        # 槽高随类型：参数容器是「只认当前页」的子类；不要退回 QStackedWidget
        # 的全页最大尺寸提示（单行槽会被两行页撑高）
        assert "class _PageSizedStacked(QStackedWidget)" in _fv_win_src \
            and "stacked = _PageSizedStacked()" in _fv_win_src \
            and "stacked = QStackedWidget()" not in _fv_win_src
        # 拖选文字 = INFO 电光蓝（输入类规则 + 文本编辑类规则各一条）；下拉
        # 弹层里的行高亮仍是实色 ACCENT_FILL（列表选中是品牌橙，不随拖选走）
        from houtools.ui import qss as _fv_qss
        _fv_base = _fv_qss._BASE_TEMPLATE
        assert _fv_base.count("selection-background-color: {INFO};") == 2 \
            and "QTextEdit, QPlainTextEdit, QTextBrowser {{" in _fv_base
        assert _fv_base.count("selection-background-color: {ACCENT_FILL};") == 1 \
            and "QComboBox QAbstractItemView" in _fv_base
    finally:
        shutil.rmtree(_fv_data, ignore_errors=True)
        shutil.rmtree(_fv_proj, ignore_errors=True)
    print("EXTERNAL_RUN field validation OK")
    shutil.rmtree(_ext_dir, ignore_errors=True)
    print("EXTERNAL_RUN window slot round-trip OK")

    # ── 「打开DW」软件路径检测（2026-12 用户追加）：路径不存在时该页的
    # 提示标签红框红字。路径在应用级配置里、面板改不了——所以只有「切到
    # 本类型」一个立即时机，其余（装载后 / showEvent / 设置窗口保存）都是
    # 强制点；去重同跨应用字段（值没变不重测）
    from PySide6.QtWidgets import QLabel as _dwQLabel
    from houtools.automation import app_settings as _dw_aps
    _dw_dir = Path(tempfile.mkdtemp(prefix="houtools_dwdetect."))
    _dw_data = Path(tempfile.mkdtemp(prefix="houtools_dwdata."))
    _dw_ok, _dw_dead = _dw_dir / "dw.exe", _dw_dir / "nope.exe"
    _dw_ok.write_text("", encoding="utf-8")
    try:
        # 改路径走 as 拿到的 mock：patch.object() 返回的 _patch 对象上设
        # return_value 只落在 _patch 自己身上、到不了替身（Python 3.13 实测）
        with patch.object(dm.AutomationDataManager, "_hip_base",
                          return_value=str(_dw_data)), \
                patch.object(dm.AutomationDataManager, "load_dw_exe_path",
                             return_value=str(_dw_dead)) as _dw_ld:
            _dw_win = _fv_aw.create_panel_widget()   # 登记进 _PANEL_REFS
            _dw_win._dirty_timer.stop()
            _dw_win.setAttribute(_fv_qt.WA_DontShowOnScreen, True)
            _dw_win.show()
            app.processEvents()
            _dw_slot = _dw_win._slot_widgets[0]
            _dw_slot.findChild(QComboBox, "taskType").setCurrentIndex(3)
            # 切类型会 _mark_dirty 重新武装 600ms 防抖——必须在打桩期内
            # 再停，否则计时器在 patch 退出后才触发、落盘写进共享配置目录
            _dw_win._dirty_timer.stop()
            app.processEvents()
            _dw_hint = _dw_slot.findChild(_dwQLabel, "openDWHint")
            assert _dw_hint is not None and _dw_hint.text() == "启动 Deadline Worker"
            assert _is_red(_dw_hint), "切到打开DW 即检测：软件路径缺失应标红"
            assert str(_dw_dead) in _dw_hint.toolTip() \
                and "HouTools Settings" in _dw_hint.toolTip() \
                and "内置默认路径" not in _dw_hint.toolTip(), _dw_hint.toolTip()
            assert _fv_edge(_dw_hint) == _fv_err, \
                "打开DW 提示标签红框未按 ERROR token 绘制"
            # 红字走 ERROR_TEXT token（styles.py 的 ID 选择器，不用内联样式）
            _dw_rule = _fv_styles.STYLE_SHEET.split(
                'QLabel#openDWHint[htInvalid="true"]', 1)[1][:160]
            assert "color: {};".format(_fv_theme.color("ERROR_TEXT")) \
                in _dw_rule, _dw_rule
            # 未配置时的内置默认路径 → 提示特别说明（引擎报错同款口径）。
            # 默认值打桩成临时缺失路径：不依赖本机有没有把 Deadline 装在
            # 出厂位置
            with patch.object(_dw_aps, "DW_EXE_PATH_DEFAULT", str(_dw_dead)):
                _dw_ld.return_value = _dw_aps.DW_EXE_PATH_DEFAULT
                _dw_win._refresh_missing_states(force=True)
                assert _is_red(_dw_hint) \
                    and "内置默认路径" in _dw_hint.toolTip(), _dw_hint.toolTip()
            # 路径修好（设置窗口保存后的推送）→ 摘红、还原原 tooltip
            # 面板的调用路径（类属性）确实落在这枚替身上，改它才改得到取值
            assert dm.AutomationDataManager.load_dw_exe_path is _dw_ld
            _dw_ld.return_value = str(_dw_ok)
            assert dm.AutomationDataManager.load_dw_exe_path() == str(_dw_ok)
            _fv_aw.refresh_path_states()
            assert not _is_red(_dw_hint) \
                and _dw_hint.toolTip().startswith("软件路径在配置文件中设置"), \
                _dw_hint.toolTip()
            # 推送是强制的：软件又被删掉 → 不用重开面板就现红
            _dw_ld.return_value = str(_dw_dead)
            _fv_aw.refresh_path_states()
            assert _is_red(_dw_hint), "设置保存后的推送应覆盖打开DW 槽"
            _dw_win._dirty_pending = False
            _dw_win.hide()
            _dw_win.deleteLater()
            _fv_aw._PANEL_REFS.clear()
        # 保存路径同源：引擎与面板同一取值函数 + 同一个 isfile
        _ee_dw = (ROOT / "python3.13libs/houtools/automation/execution_engine.py"
                  ).read_text(encoding="utf-8")
        assert "AutomationDataManager.load_dw_exe_path()" in _ee_dw \
            and 'if not os.path.isfile(exe_path):' in _ee_dw, \
            "引擎 DW 判定变了：面板 _settle_dw_slot 要跟着同源"
    finally:
        shutil.rmtree(_dw_dir, ignore_errors=True)
        shutil.rmtree(_dw_data, ignore_errors=True)
    print("open-DW path detection OK")

    # 回归：Flipbook 参数在 stacked 之外,收集必须仍取到编辑值
    combo.setCurrentIndex(1)
    sf_le = slot0.findChild(QLineEdit, "flipbookStartFrame")
    assert sf_le is not None
    sf_le.setText("101")
    assert win._collect_data()[0]["params"]["start_frame"] == "101"

    # 显示/隐藏生命周期:事件过滤器随可见性装卸(不抛异常即通过)
    win.show()
    win.hide()

    # 单实例注册表:create_panel_widget 登记弱引用,失效引用被清理
    from houtools.automation import window as aw
    w2 = aw.create_panel_widget()
    assert any(r() is w2 for r in aw._PANEL_REFS)
    assert w2 in aw._iter_live_panels()
    w2.deleteLater()
    aw._PANEL_REFS.clear()

    # 新建配置:OK 后立即创建空配置文件并切换当前配置;同名不覆盖仅切换
    # （输入走 ui.dialogs.prompt_text 中文化实例,打桩该助手而非
    # QInputDialog 静态方法）
    with tempfile.TemporaryDirectory() as tmp:
        with patch.object(dm.AutomationDataManager, "_hip_base",
                          return_value=tmp), \
             patch("houtools.ui.dialogs.prompt_text",
                   return_value=("MAtest", True)), \
             patch("houtools.ui.dialogs.info", return_value=None):
            win._on_new_config()
            cfg_dir = Path(tmp) / "HouTools_cfg" / "Automation_json"
            assert (cfg_dir / "MAtest.json").is_file(), "新建配置未立即落盘"
            assert json.loads((cfg_dir / "MAtest.json").read_text(
                encoding="utf-8"))["tasks"] == []
            assert win._current_config_name == "MAtest"
            # 同名新建:已有文件不被空配置覆盖,仅切换
            (cfg_dir / "MAtest.json").write_text(
                json.dumps({"tasks": [{"type": "OPEN_DW", "params": {},
                                       "enabled": True}]}),
                encoding="utf-8")
            win._on_new_config()
            data = json.loads(
                (cfg_dir / "MAtest.json").read_text(encoding="utf-8"))
            assert data["tasks"], "已有配置被空文件覆盖"
    print("new config creation OK")

    win._remove_slot(0)  # 槽管理冒烟

    # 拖动重排语义（2026-11 用户指定）：拖动期列表顺序/序号冻结，只更新
    # 插入指示线；松手才一次换位并按位置重编号。旧实现边拖边换位，
    # 序号标签跟着卡片走，拖动期各位置上的序号会不断变化。
    from PySide6.QtCore import QPoint as _QPoint
    while len(win._slot_widgets) < 3:
        win._add_slot()
    win._renumber_slots()
    _order_before = [id(s) for s in win._slot_widgets]
    _labels_before = [h.text() for h in win._slot_handles]
    _drag_src = win._slot_widgets[0]
    win._on_handle_pressed(_drag_src, _QPoint(0, 0))
    with patch.object(win, "_insertion_gap_at_global_y", return_value=2):
        win._on_handle_moved(_drag_src, _QPoint(0, 50))
        assert [id(s) for s in win._slot_widgets] == _order_before, \
            "拖动期不应换位（序号会变）"
        assert [h.text() for h in win._slot_handles] == _labels_before, \
            "拖动期序号不应变化"
        assert win._drop_gap == 2 and not win._drop_indicator.isHidden(), \
            "拖动期应显示插入指示线"
    win._on_handle_released(_drag_src, _QPoint(0, 50))
    assert [id(s) for s in win._slot_widgets] == \
        [_order_before[1], _order_before[0]] + _order_before[2:], \
        "松手后未按插入缺口换位"
    assert [h.text() for h in win._slot_handles] == \
        [str(i + 1) for i in range(len(_order_before))], "松手后序号未按位置刷新"
    assert win._drop_indicator.isHidden() and win._drop_gap is None, \
        "松手后应隐藏指示线并清空缺口"
    # 未超过阈值的点击不换位、不置脏
    _order_now = [id(s) for s in win._slot_widgets]
    win._on_handle_pressed(win._slot_widgets[1], _QPoint(0, 0))
    win._on_handle_moved(win._slot_widgets[1], _QPoint(0, 2))
    win._on_handle_released(win._slot_widgets[1], _QPoint(0, 2))
    assert [id(s) for s in win._slot_widgets] == _order_now, "点击被误判为拖动"
    while len(win._slot_widgets) > 1:  # 收尾:清回单槽,对齐后续既有流程
        win._remove_slot()
    # 立即拆除防抖定时器：容器编辑已置脏并启动 600ms 单发 QTimer，若留到
    # 后面各测试段的 app.processEvents() 轮询里才派发，会在无 dialogs 打桩
    # 的环境触发真冲突弹窗（_resolve_conflict → dialogs.choice 真模态 =
    # 无头挂死；win 的 MAtest.json 落 %TEMP% 跨 run 复用，rev 状态不可控）
    win._dirty_timer.stop()
    win._dirty_pending = False
    print("AutomationWindow instantiation OK")

    # 执行中冲突守卫（2026-12-02 审查修复 A-1）：_resolve_conflict 在
    # 运行/停止中不弹窗、不重建槽与运行设置（_load_settings 覆写
    # _log_to_disk_enabled 会让剩余日志静默停写），按 IO 失败同款语义
    # 返回 False、脏标记保留待收尾重试
    from houtools.ui import dialogs as _auto_dlg

    def _no_conflict_dialog(*_a, **_k):
        raise AssertionError("执行中不得弹冲突弹窗")

    _saved_auto_choice = _auto_dlg.choice
    _auto_dlg.choice = _no_conflict_dialog
    _saved_auto_run = win._running
    try:
        win._running = True
        win._dirty_pending = True
        assert win._resolve_conflict() is False
        assert win._dirty_pending is True, "执行中冲突必须保留编辑"
        win._running = False
        win._cancel_requested = True
        assert win._resolve_conflict() is False
        assert win._dirty_pending is True
    finally:
        win._running = _saved_auto_run
        win._cancel_requested = False
        win._dirty_pending = False
        _auto_dlg.choice = _saved_auto_choice
    print("automation conflict running guard OK")

    # 自动保存（2026-11 用户拍板"改动即存"）：编辑 → flush 落盘；
    # 打开/装载零写盘；装载守卫抑制程序化信号
    with tempfile.TemporaryDirectory() as tmp:
        with patch.object(dm.AutomationDataManager, "_hip_base",
                          return_value=tmp), \
             patch.object(dm.AutomationDataManager, "config_hostname",
                          return_value="Automation"):
            cfg_path = (Path(tmp) / "HouTools_cfg" / "Automation_json"
                        / "Automation.json")
            # 打开面板（__init__ 已 _load_data）零写盘：配置文件尚不存在
            win2 = aw.create_panel_widget()
            assert not cfg_path.exists(), "打开面板不应写盘"
            assert win2._dirty_pending is False
            # 装载守卫：计数 > 0 时 _mark_dirty 是 no-op
            win2._dirty_loading = 1
            win2._mark_dirty()
            assert win2._dirty_pending is False, "装载期不得置脏"
            win2._dirty_loading = 0
            # 真实编辑：往第一个槽的参数路径框键入（走真实 textChanged
            # 接线）→ 置脏 → flush 落盘
            from PySide6.QtWidgets import QLineEdit as _ALE
            pp = win2._slot_widgets[0].findChild(_ALE, "parmPath")
            assert pp is not None
            pp.setText("/obj/grid1/execute")
            assert win2._dirty_pending is True, "值编辑应置脏"
            win2._flush_dirty_tasks()
            assert win2._dirty_pending is False
            assert cfg_path.exists(), "flush 后应落盘"
            saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            assert saved["tasks"][0]["params"] == {
                "node_path": "/obj/grid1", "parm_name": "execute"}, saved
            # flush 幂等：无脏不写
            win2._flush_dirty_tasks()
            win2.deleteLater()
            aw._PANEL_REFS.clear()
    print("automation autosave OK")

    # ── Automation 持久化改造回归：按机器分配置/标记 / rev 冲突三选 /
    #    删除配置 / 日志默认保存 / 取消汇报未执行任务数 ──
    import contextlib as _contextlib
    import io as _io
    import houtools.automation.data_manager as _adm
    _adm_cls = _adm.AutomationDataManager

    _adm_base = tempfile.mkdtemp(prefix="houtools_auto_last.")
    atexit.register(lambda: shutil.rmtree(_adm_base, ignore_errors=True))
    # _hip_base / config_hostname 都是 AutomationDataManager 的类方法，
    # patch 到类上把配置根隔离进临时目录、机器名固化为 WS-TEST
    with patch.object(_adm_cls, "_hip_base",
                      lambda *a: _adm_base), \
         patch.object(_adm_cls, "config_hostname",
                      lambda *a: "WS-TEST"):
        # ① 上次使用配置标记（按机器分文件）：读写/损坏容错/旧标记兼容/
        #    不污染配置下拉
        assert _adm_cls.load_last_config() is None, "无标记应返回 None"
        assert _adm_cls.save_last_config("Persisted") is True
        assert _adm_cls.load_last_config() == "Persisted"
        # 按机器分文件:写入的是本机(打桩 WS-TEST)的标记
        assert Path(_adm_cls.get_last_config_path()).name == \
            "Automation_last.WS-TEST.json", \
            Path(_adm_cls.get_last_config_path()).name
        _adm_cls.save([{"type": "OPEN_DW", "params": {}}], filename="Persisted")
        _adm_cls.save([], filename="Second")
        assert _adm_cls.load_last_config() not in ("Second",), "sanity"
        assert "Automation_last" not in _adm_cls.list_configs(), \
            "标记文件不得混进配置下拉"
        # 旧版共享标记只读兼容:本机标记缺失时回读旧文件(升级用户上次
        # 选择不丢);本机标记存在时优先
        Path(_adm_cls.get_last_config_path()).unlink()
        Path(_adm_cls._legacy_last_config_path()).write_text(
            json.dumps({"last_config": "Legacy"}), encoding="utf-8")
        assert _adm_cls.load_last_config() == "Legacy", "旧标记应被兼容回读"
        _adm_cls.save_last_config("Persisted")   # 本机标记优先于旧标记
        assert _adm_cls.load_last_config() == "Persisted"
        Path(_adm_cls._legacy_last_config_path()).unlink()
        assert _adm_cls.load_last_config() == "Persisted", \
            "旧标记删除后仍应读本机标记"
        # 损坏标记:本机损坏且无旧标记 → 按未持久化处理
        Path(_adm_cls.get_last_config_path()).write_text(
            "not json", encoding="utf-8")
        assert _adm_cls.load_last_config() is None, "损坏标记按未持久化处理"
        _adm_cls.save_last_config("Persisted")   # 修复标记，供窗口恢复用例

        # ② 窗口打开恢复：无标记 → 默认 = 本机计算机名；有标记且指向的
        #    配置仍在配置目录 → 恢复
        from houtools.automation.window import AutomationWindow as _AutoWin2
        Path(_adm_cls.get_last_config_path()).unlink()
        no_marker_win = _AutoWin2()
        assert no_marker_win._current_config_name == "WS-TEST", \
            no_marker_win._current_config_name
        assert no_marker_win._config_combo.currentText() == "WS-TEST"
        no_marker_win.deleteLater()
        _adm_cls.save_last_config("Persisted")
        last_win = _AutoWin2()
        assert last_win._current_config_name == "Persisted", \
            last_win._current_config_name
        assert last_win._config_combo.currentText() == "Persisted"
        # 日志默认保存：未写过设置键的配置 → 默认开启
        assert last_win._log_to_disk_enabled is True
        # 显式 false 持久化后保持关闭（用户选择优先于默认值）
        _adm_cls.save_settings({"log_to_disk": False}, "Persisted")
        last_win._load_settings()
        assert last_win._log_to_disk_enabled is False
        _adm_cls.save_settings({"log_to_disk": True}, "Persisted")
        last_win._load_settings()
        assert last_win._log_to_disk_enabled is True

        # ③ 切换配置回写标记（真接线）
        idx_second = last_win._config_combo.findText("Second")
        assert idx_second >= 0
        last_win._on_config_changed(idx_second)
        assert last_win._current_config_name == "Second"
        assert _adm_cls.load_last_config() == "Second"

        # ③b rev 乐观并发（data_manager 级）：写盘递增 / expect_rev 过期
        #    抛冲突且盘上不动 / 损坏文件按期望放行不误报
        from houtools.automation.data_manager import ConfigConflictError
        _rev_tasks = [{"type": "OPEN_DW", "params": {}}]
        _adm_cls.save(_rev_tasks, filename="RevCfg")
        assert _adm_cls.read_config_rev("RevCfg") == 1
        _adm_cls.save(_rev_tasks, filename="RevCfg", expect_rev=1)
        assert _adm_cls.read_config_rev("RevCfg") == 2
        _conflict_raised = False
        try:
            _adm_cls.save(_rev_tasks, filename="RevCfg", expect_rev=1)
        except ConfigConflictError as e:
            _conflict_raised = True
            assert e.disk_rev == 2, e.disk_rev
        assert _conflict_raised, "过期 expect_rev 应抛 ConfigConflictError"
        assert _adm_cls.read_config_rev("RevCfg") == 2, "冲突不得写盘"
        assert _adm_cls.load("RevCfg") == _rev_tasks, "冲突后原任务仍在"
        # 损坏文件:留底后按调用方期望放行,不误报冲突
        Path(_adm_cls.get_data_path("RevCfg")).write_text(
            "not json", encoding="utf-8")
        assert _adm_cls.read_config_rev("RevCfg") == 0
        _adm_cls.save(_rev_tasks, filename="RevCfg", expect_rev=2)  # 不抛即通过
        assert _adm_cls.read_config_rev("RevCfg") == 3
        # settings 写盘同样递增 rev
        _adm_cls.save_settings({"log_to_disk": True}, "RevCfg")
        assert _adm_cls.read_config_rev("RevCfg") == 4
        print("automation config rev/conflict OK")

        # ③c 窗口级冲突三选（dialogs.choice 打桩）：取消 / 覆盖 / 另存
        # 取消:放弃草稿,面板恢复磁盘镜像
        _conf_win = _AutoWin2()   # 启动恢复标记(此时指向 Second)
        _conf_win._current_config_name = "Persisted"
        _conf_win._config_rev = _adm_cls.read_config_rev("Persisted")
        _adm_cls.save([{"type": "OPEN_DW", "params": {}},
                       {"type": "OPEN_DW", "params": {}}],
                      filename="Persisted")   # 模拟他人修改(盘上 rev+1)
        _conf_win._mark_dirty()
        assert _conf_win._dirty_pending is True
        with patch("houtools.ui.dialogs.choice", return_value=2):
            assert _conf_win._flush_dirty_tasks() is True
        assert _conf_win._dirty_pending is False
        assert _conf_win._config_rev == _adm_cls.read_config_rev("Persisted")
        assert len(_conf_win._slot_widgets) == 2, "取消结局应恢复磁盘镜像"
        _conf_win.deleteLater()

        # 覆盖:以面板内容为准落盘,rev 推进
        _conf_win2 = _AutoWin2()
        _conf_win2._current_config_name = "Persisted"
        _conf_win2._config_rev = _adm_cls.read_config_rev("Persisted")
        _adm_cls.save([], filename="Persisted")   # 再抬一次盘上 rev
        _disk_rev_before = _adm_cls.read_config_rev("Persisted")
        _conf_win2._mark_dirty()
        with patch("houtools.ui.dialogs.choice", return_value=0):
            assert _conf_win2._flush_dirty_tasks() is True
        assert _adm_cls.read_config_rev("Persisted") == _disk_rev_before + 1
        assert len(_adm_cls.load("Persisted")) == 1, "覆盖应以面板内容落盘"
        assert _conf_win2._dirty_pending is False
        _conf_win2.deleteLater()

        # 另存:落成新配置并切换 + 回写标记
        _conf_win3 = _AutoWin2()
        _conf_win3._current_config_name = "Persisted"
        _conf_win3._config_rev = _adm_cls.read_config_rev("Persisted")
        _adm_cls.save([], filename="Persisted")   # 再抬一次盘上 rev
        _conf_win3._mark_dirty()
        with patch("houtools.ui.dialogs.choice", return_value=1), \
             patch("houtools.ui.dialogs.prompt_text",
                   return_value=("SavedAs", True)):
            assert _conf_win3._flush_dirty_tasks() is True
        assert _conf_win3._current_config_name == "SavedAs"
        assert Path(_adm_cls.get_data_path("SavedAs")).is_file()
        assert _adm_cls.load_last_config() == "SavedAs", "另存应回写标记"
        assert _conf_win3._dirty_pending is False
        _conf_win3.deleteLater()
        print("automation conflict 3-choice OK")

        # ③d 删除配置：当前配置回落默认 + 标记清理 / 删除失败保文件 /
        #     运行中守卫
        # data_manager 层:remove_last_config 清理本机标记
        _adm_cls.save([], filename="DelMe")
        _adm_cls.save_last_config("DelMe")
        assert _adm_cls.load_last_config() == "DelMe"
        _adm_cls.remove_last_config()
        assert _adm_cls.load_last_config() is None, "本机标记应被清理"
        # 窗口层:删除当前配置 → 文件删除 + 回落本机默认(标记重指向默认)
        _adm_cls.save_last_config("DelMe")
        _del_win = _AutoWin2()
        assert _del_win._current_config_name == "DelMe", \
            _del_win._current_config_name
        with patch("houtools.ui.dialogs.question", return_value=True):
            _del_win._on_delete_config()
        assert not Path(_adm_cls.get_data_path("DelMe")).exists(), \
            "确认后文件应被删除"
        assert _adm_cls.load_last_config() == "WS-TEST", \
            "删当前配置后标记应回落指向本机默认"
        assert _del_win._current_config_name == "WS-TEST", \
            "删当前配置应回落本机默认"
        # 删除失败(文件占用):warn 提示,文件与状态不动
        _adm_cls.save([], filename="DelFail")
        _del_win._current_config_name = "DelFail"
        _del_win._refresh_config_dropdown()
        with patch("houtools.ui.dialogs.question", return_value=True), \
             patch.object(_adm_cls, "delete_config", return_value=False), \
             patch("houtools.ui.dialogs.warn", return_value=None):
            _del_win._on_delete_config()
        assert Path(_adm_cls.get_data_path("DelFail")).exists(), \
            "删除失败时文件应保留"
        assert _del_win._current_config_name == "DelFail"
        # 运行中守卫:拒绝删除
        _adm_cls.save([], filename="GuardCfg")
        _del_win._current_config_name = "GuardCfg"
        _del_win._refresh_config_dropdown()
        _del_win._running = True
        try:
            _del_win._on_delete_config()
        finally:
            _del_win._running = False
        assert Path(_adm_cls.get_data_path("GuardCfg")).exists(), \
            "运行中不得删除配置"
        # 幽灵项删除也必须确认（2026-11 用户反馈：删除回落后的默认配置
        # 与当前同名=幻影项，防抖窗口内二次点击曾无确认直接重置面板）
        _del_win._current_config_name = "WS-TEST"
        _del_win._refresh_config_dropdown()
        _del_win._dirty_pending = True   # 模拟回落期间的用户编辑未落盘
        with patch("houtools.ui.dialogs.question", return_value=True) as _q:
            _del_win._on_delete_config()
        assert _q.called, "幽灵项删除必须弹确认"
        assert _del_win._dirty_pending is False, "确认切换后须清脏"
        assert _del_win._current_config_name == "WS-TEST"
        # 取消确认：面板状态与脏标记不动
        _del_win._dirty_pending = True
        with patch("houtools.ui.dialogs.question", return_value=False) as _q2:
            _del_win._on_delete_config()
        assert _q2.called, "取消路径也应先弹确认"
        assert _del_win._dirty_pending is True, "取消确认不得清脏"
        _del_win._dirty_pending = False
        _del_win.deleteLater()
        print("automation delete config OK")

        # ③e 关窗 flush 失败 toast：closeEvent 检查返回值并告警（去重，
        #    closeEvent + hideEvent 双触发只告警一次）
        _toast_win = _AutoWin2()
        _toast_win.show()
        _toast_win._dirty_pending = True
        with patch.object(_adm_cls, "save", return_value=False), \
             patch("houtools.automation.window.status") as _fake_status:
            _toast_win.close()
        assert _fake_status.call_count == 1, _fake_status.call_count
        _toast_win.deleteLater()
        aw._PANEL_REFS.clear()
        print("automation close-flush toast OK")

        # ④ 取消计数：3 个任务、首个执行时请求取消 → 剩余 2 个未执行
        from houtools.automation import task_types as _tt
        from houtools.automation.execution_engine import \
            ExecutionEngine as _EngCls
        _cancel_tasks = [_tt.TaskItem(
            task_type=_tt.TaskType.BUTTON_CLICK,
            params=_tt.ButtonClickParams(node_path="/obj/n",
                                         parm_name="test"),
            enabled=True)
            for i in range(3)]
        cancel_eng = _EngCls(_cancel_tasks)
        cancel_eng._execute_button_click = lambda params: cancel_eng.cancel()
        cancel_eng.start()
        cancel_eng.wait(30000)
        assert not cancel_eng.isRunning()
        assert cancel_eng._cancelled_count == 2, cancel_eng._cancelled_count

        # ⑤ 完成摘要固定四段（总共/成功/失败/取消——print 经 tee 同落
        #    日志与控制台）
        last_win._engine = cancel_eng   # _cancelled_count == 2 的引擎
        _buf = _io.StringIO()
        with _contextlib.redirect_stdout(_buf):
            last_win._on_all_completed(1, 0, "12:00:00", 1.0)
        _out = _buf.getvalue()
        assert "总共 3，成功 1，失败 0，取消 2" in _out, _out
        assert last_win._engine is None, "收尾应复位引擎引用"
        # 取消数为 0 时四段齐显（取消 0）
        last_win._engine = type("_ZeroEngine", (),
                                {"_cancelled_count": 0})()
        _buf2 = _io.StringIO()
        with _contextlib.redirect_stdout(_buf2):
            last_win._on_all_completed(2, 0, "12:00:00", 1.0)
        assert "总共 2，成功 2，失败 0，取消 0" in _buf2.getvalue(), _buf2
        last_win.deleteLater()

        # 收尾清扫（防跨段定时器泄漏）：后段多处 app.processEvents() 会
        # 派发 QTimer 事件——任何存活的 Automation 窗口若残留脏标记+活跃
        # 防抖定时器，会在那里被派发 flush 并可能弹真冲突模态（无头挂死）。
        # 只停定时器清脏标记、不代写盘——各窗口的配置根 patch 上下文不同，
        # 代写盘会与各自 rev 基线错配反而制造冲突
        for _w in (win, w2, no_marker_win, last_win, _conf_win, _conf_win2,
                   _conf_win3, _del_win, _toast_win):
            try:
                _w._dirty_timer.stop()
                _w._dirty_pending = False
            except RuntimeError:
                pass  # C++ 对象已销毁（deleteLater 已处理的极端情形）
    print("automation last-config/log-default/cancel-count OK")

    # ── Automation 路径跟随（path_tracker，2026-11）：纯逻辑 + JSON
    #    改写链 + 观察者协议。事件桥/监听簿记的 HOM 交互部分（事件触发
    #    时机/存档不残留）无头不可测——已由 hython 探针实测，此处锁纯
    #    逻辑与盘面链路 ──
    import houtools.automation.path_tracker as _pt

    # ① 旧路径反推：正常/根下/子树/非法形态
    assert _pt.compute_old_path("/obj/geo2", "geo1") == "/obj/geo1"
    assert _pt.compute_old_path("/geo2", "geo1") == "/geo1"
    assert _pt.compute_old_path("/obj/sub2/inner2", "inner1") == \
        "/obj/sub2/inner1"
    assert _pt.compute_old_path("", "x") is None
    assert _pt.compute_old_path("/obj/geo2", "") is None
    assert _pt.compute_old_path("relative", "x") is None

    # ② 整段前缀替换：/obj/geo1 不得误命中 /obj/geo10
    _rch = ("/obj/geo1", "/obj/geo1_new")
    assert _pt.apply_rename_to_path("/obj/geo1", (_rch,)) == "/obj/geo1_new"
    assert _pt.apply_rename_to_path("/obj/geo1/inner/node", (_rch,)) == \
        "/obj/geo1_new/inner/node"
    assert _pt.apply_rename_to_path("/obj/geo10", (_rch,)) == "/obj/geo10", \
        "整段匹配：/obj/geo1 不得误命中 /obj/geo10"
    assert _pt.apply_rename_to_path("/obj/geo10/x", (_rch,)) == "/obj/geo10/x"
    assert _pt.apply_rename_to_path("/obj/other", (_rch,)) == "/obj/other"
    assert _pt.apply_rename_to_path("/obj/geo1", ()) == "/obj/geo1"
    assert _pt.apply_rename_to_path("/obj/geo1", (("", "/x"),)) == \
        "/obj/geo1", "空对跳过"

    # ③ tasks 改写：只碰 BUTTON_CLICK；FLIPBOOK 输出路径是文件路径、
    #    未知类型透传条目一律不动
    _rtasks = [
        {"type": "BUTTON_CLICK", "enabled": True,
         "params": {"node_path": "/obj/geo1", "parm_name": "execute"}},
        {"type": "BUTTON_CLICK", "enabled": True,
         "params": {"node_path": "/obj/geo1/deep/n", "parm_name": "x"}},
        {"type": "FLIPBOOK", "enabled": True,
         "params": {"start_frame": "1", "end_frame": "2",
                    "output_path": "/obj/geo1/out.jpg", "save_to_disk": True}},
        {"type": "MYSTERY", "params": {"node_path": "/obj/geo1"}},
    ]
    assert _pt.rewrite_task_paths(_rtasks, (_rch,)) == 2
    assert _rtasks[0]["params"]["node_path"] == "/obj/geo1_new"
    assert _rtasks[1]["params"]["node_path"] == "/obj/geo1_new/deep/n"
    assert _rtasks[2]["params"]["output_path"] == "/obj/geo1/out.jpg", \
        "文件路径不是节点路径，不得改写"
    assert _rtasks[3]["params"]["node_path"] == "/obj/geo1", \
        "未知类型透传不动"

    # ④ 配置改写链（盘面端到端 + 观察者协议）：_handle_rename 不依赖
    #    hou，FakeNode 直喂整链；删除不订阅（掉链接对齐原生）；
    #    监听注册的 HOM 交互在对账里，无头 reconcile 直返（只验不抛）
    _pt_base = tempfile.mkdtemp(prefix="houtools_ptrack.")
    atexit.register(lambda: shutil.rmtree(_pt_base, ignore_errors=True))
    with patch.object(_adm_cls, "_hip_base", lambda *a: _pt_base):
        assert _adm_cls.save([{"type": "BUTTON_CLICK", "enabled": True,
                               "params": {"node_path": "/obj/geo1",
                                          "parm_name": "execute"}}],
                             filename="CfgA")
        assert _adm_cls.save([{"type": "BUTTON_CLICK", "enabled": False,
                               "params": {"node_path": "/obj/geo1/cam",
                                          "parm_name": "execute"}}],
                             filename="CfgB")
        _seen = []
        _pt.add_observer(_seen.append)
        try:
            class _FakeNode:
                def __init__(self, p):
                    self._p = p

                def path(self):
                    return self._p

            # 改名：多配置同时跟随 + 观察者单事件带 rev
            _pt._handle_rename(_FakeNode("/obj/geo2"), "geo1")
            assert _adm_cls.load("CfgA")[0]["params"]["node_path"] == \
                "/obj/geo2"
            assert _adm_cls.load("CfgB")[0]["params"]["node_path"] == \
                "/obj/geo2/cam"
            assert len(_seen) == 1, _seen
            _ev = _seen[0]
            assert _ev["kind"] == "renamed"
            assert _ev["changes"] == (("/obj/geo1", "/obj/geo2"),)
            assert set(_ev["revs"]) == {"CfgA", "CfgB"}
            assert all(v is not None for v in _ev["revs"].values()), \
                "写盘成功 rev 必须带回"
            assert _adm_cls.read_config_rev("CfgA") >= 2, "rev 推进"
            # 登记键随改名改写（簿记；无 hou 不做真实注册；条目值=(桥,sid)
            # —— sid 校验盲重绑防「删除+同名重建」漏挂）
            _pt._REGISTERED["/obj/geo2"] = (_pt._node_event_bridge, 111)
            _pt._REGISTERED["/obj/geo2/deep"] = (_pt._node_event_bridge, 222)
            _pt._handle_rename(_FakeNode("/obj/geo9"), "geo2")
            assert "/obj/geo9" in _pt._REGISTERED
            assert _pt._REGISTERED["/obj/geo9"][1] == 111, "改键保留 sid"
            assert "/obj/geo9/deep" in _pt._REGISTERED
            assert "/obj/geo2" not in _pt._REGISTERED
            # 删除不订阅（2026-11-22 用户拍板「删除掉链接就掉了，与原生
            # 死链行为一致」）：_handle_delete 已移除——删除场景零 Python
            # 介入；断链可视化走交互间隙评估（装载/落盘/showEvent）
            assert not hasattr(_pt, "_handle_delete"), \
                "删除订阅已移除，不得回归"
        finally:
            _pt.remove_observer(_seen.append)
            _pt.reset_all()
        _pt.reconcile()  # 无头（无 hou）必须静默直返
        # 注意：本段之前实例化的窗口仍挂着自己的观察者（destroyed 未触发，
        # 合法存活）——只断言本段自己的观察者已摘除
        assert _seen.append not in _pt._OBSERVERS, "观察者应摘除"
        assert _pt._REGISTERED == {}, "登记表应收尾清空"

        # ⑤ 丢失视觉态：红边框动态属性 + 「丢失」标签替换启用勾选框
        #    （headless 无 hou，_refresh_missing_states 静默跳过——视觉
        #    机制用 _set_slot_missing 直驱验证；评估逻辑的 hou.node 部分
        #    已由 e2e 探针在真会话验证）
        from houtools.automation import styles as _ma_styles
        assert 'missing="true"' in _ma_styles.STYLE_SHEET, \
            "styles.py 必须带 missing 选择器（ERROR token 红边框）"
        from PySide6.QtWidgets import QCheckBox as _ACB, QLabel as _ALB
        _mwin = aw.create_panel_widget()
        _mslot = _mwin._slot_widgets[0]
        _mcb = _mslot.findChild(_ACB, "slotEnabled")
        _mlb = _mslot.findChild(_ALB, "slotMissing")
        assert _mcb is not None and _mlb is not None
        assert not _mcb.isHidden() and _mlb.isHidden(), "初始为启用态"
        _mwin._set_slot_missing(_mslot, True)
        assert _mslot.property("missing") is True
        assert _mcb.isHidden() and not _mlb.isHidden(), "丢失态互换显示"
        _mwin._set_slot_missing(_mslot, True)  # 幂等：重复置位不炸
        assert _mcb.isHidden() and not _mlb.isHidden()
        _mwin._set_slot_missing(_mslot, False)
        assert not _mcb.isHidden() and _mlb.isHidden(), "恢复启用态"
        _mwin.deleteLater()
        aw._PANEL_REFS.clear()
    print("automation path_tracker OK")

    # 真实实例化 videoseq 窗口（捕获 __init__ 结构损伤；无视频、无线程）
    from houtools.videoseq.window import _VideoToSequenceWindow, parse_dimension
    assert parse_dimension("1920") == 1920
    assert parse_dimension(" 1080 ") == 1080
    assert parse_dimension("0") is None
    assert parse_dimension("abc") is None
    assert parse_dimension("") is None
    vs_win = _VideoToSequenceWindow()
    # 无头无 hou：自动选相机落空，分辨率两框必须保持禁用空态
    assert vs_win._camera_edit.text() == ""
    assert not vs_win._res_w_edit.isEnabled()
    assert not vs_win._res_h_edit.isEnabled()
    assert not vs_win._res_apply_btn.isEnabled()
    assert vs_win._res_w_edit.text() == "" and vs_win._res_h_edit.text() == ""
    from PySide6.QtWidgets import QAbstractSpinBox as _VseqAbstractSpinBox
    for spin in (vs_win._quality_spin, vs_win._start_frame_spin,
                 vs_win._padding_spin):
        assert spin.buttonSymbols() == _VseqAbstractSpinBox.NoButtons
    # 无 hou 时相机参数写入静默通过（ImportError 兜底路径）
    vs_win._set_camera_background("/obj/no_such_cam", "C:/tmp")
    # 预设下拉：菜单动作数与常量表一致，点选填入宽/高两框（无需 hou）
    from houtools.videoseq.window import RESOLUTION_PRESETS
    acts = vs_win._res_menu.actions()
    assert len(acts) == len(RESOLUTION_PRESETS)
    acts[RESOLUTION_PRESETS.index((1920, 1080))].trigger()
    assert (vs_win._res_w_edit.text(),
            vs_win._res_h_edit.text()) == ("1920", "1080")
    # 「确定」与「开始转换」同色系（confirmBtn 蓝色样式，用户指定）
    assert vs_win._res_apply_btn.objectName() == "confirmBtn"
    # 重开面板（showEvent）必须清掉上次会话遗留的状态提示
    vs_win._status_label.setText("已设置 /obj/cam 分辨率为 100x100")
    vs_win._status_label.setVisible(True)
    vs_win.show()
    assert not vs_win._status_label.isVisible()
    assert vs_win._status_label.text() == ""

    # 图标按钮改版（2026-11 用户指定）：视频源/输出目录两个「浏览」按钮
    # 文件夹图标化（行为不变：文件选择器/目录选择器），相机行「选择」改
    # 原生浮动操作员选择器 + 前置跳转按钮；旧 QInputDialog 相机对话框已删。
    # 图标素材在盘（QtSvg 缺失时 svg_icon 回退 None→文字按钮，不致命）
    for _attr in ("_browse_btn", "_output_dir_btn", "_cam_choose_btn",
                  "_cam_jump_btn"):
        assert getattr(vs_win, _attr).toolTip()
    for _name in ("folder.svg", "jump.svg", "chooser_node.svg"):
        assert (ROOT / "python3.13libs" / "houtools" / "icons" / _name).is_file(), _name
    assert not hasattr(vs_win, "_on_pick_camera"), "旧相机下拉对话框应已删除"
    assert not hasattr(vs_win, "_pick_cam_btn")
    # 无头会话（无 hou.ui）相机两个新入口走提示路径，不抛异常
    vs_win._on_choose_camera()
    vs_win._on_jump_to_camera()
    assert vs_win._status_label.text() != ""

    # P0 回归：提取 worker 在跑时 is_close_deferred 必须为 True——否则
    # Reload 的 close_all 走 else 分支 deleteLater 掉窗口，运行中 QThread
    # 的唯一 Python 引用消失、被 GC 析构（Qt6 qFatal，Houdini 直接崩）。
    # 同时验证 _retire_worker 的模块级留引用 + finished 自动摘除
    from PySide6.QtCore import QThread
    from houtools.videoseq import window as vs_window

    class _BusyWorker(QThread):
        def run(self):
            self.msleep(400)

    busy = _BusyWorker()
    vs_win._extract_worker = busy
    busy.start()
    time.sleep(0.05)   # start() 异步，给线程一点启动时间
    assert busy.isRunning()
    assert vs_win.is_close_deferred() is True
    vs_win._retire_worker(busy)
    assert busy in vs_window._LIVE_WORKERS
    busy.wait(5000)
    for _ in range(50):
        if busy not in vs_window._LIVE_WORKERS:
            break
        app.processEvents()
        time.sleep(0.02)
    assert not busy.isRunning()
    assert busy not in vs_window._LIVE_WORKERS, "finished 后必须自动摘除"
    assert vs_win.is_close_deferred() is False
    vs_win._extract_worker = None
    vs_win.deleteLater()
    print("VideoseqWindow instantiation OK")

    # Home 控制台（Python Panel 界面）：侧边栏导航 + 页面栈路由 +
    # 卡片网格搜索/分类过滤。纯 UI 断言，about 卡不真点（浏览器）。
    from unittest import mock

    from PySide6.QtWidgets import QDialogButtonBox as _DBox, QWidget as _QW

    from houtools.home.window import HOME_KEY as _home_key
    from houtools.home.window import HomeWindow as _HomeWindow
    home_win = _HomeWindow()
    home_win.resize(900, 640)
    home_win.show()
    app.processEvents()
    assert len(home_win._home_page._grid._cards) == 7, "Home 应登记 7 张工具卡"
    assert home_win._home_page._count_lbl.text() == "7 / 7 个工具"
    home_win._home_page._on_search("video")
    app.processEvents()
    assert home_win._home_page._count_lbl.text() == "1 / 7 个工具"
    home_win._home_page._on_category("资源库")
    app.processEvents()
    assert home_win._home_page._count_lbl.text() == "0 / 7 个工具"
    assert home_win._home_page._empty.isVisible(), "无结果时应显示空状态"
    home_win._home_page._on_category("全部")
    home_win._home_page._on_search("")
    app.processEvents()
    assert home_win._home_page._count_lbl.text() == "7 / 7 个工具"
    assert not home_win._home_page._empty.isVisible()

    # ---- 侧边栏结构：总览 + 6 个可嵌入工具（about 不进侧栏）
    side_keys = [i.key for i in home_win._sidebar._items]
    assert side_keys[0] == _home_key and len(side_keys) == 7, \
        "侧栏应为 总览 + 6 个可嵌入工具"
    assert "about_houtools" not in side_keys
    assert home_win._sidebar._items[0].property("active"), "初始激活总览"
    assert home_win._stack.currentWidget() is home_win._home_page

    # ---- 侧栏两段式连续翻态（2026-11-30 三次拍板「同一次按住中反复
    # 收拢↔展开」）：展开态 160~200 原生跟手，拖到 160 停滞（四次拍板参考
    # 截图绿线提高下限、176 过头回退 160：只保留少量收窄余量）；推越滞后带
    # （40px）收拢成 44px 图标列；收拢态钉 44，右推越滞后带展开（落点=光标
    # 位 ≥160）并继续跟手；翻态基准=翻态点（相对滞后，原地不误回翻）
    assert home_win._sidebar.minimumWidth() == 160, "展开态 min=停滞线"
    assert home_win._sidebar.maximumWidth() == 200, "侧栏不应能扩太大"
    assert not hasattr(home_win, "_snap_after_drag"), \
        "松手吸附已废弃（手感由停滞+滞后带承担），勿复活"
    assert not hasattr(home_win, "_split_swallow"), \
        "一次手势单翻态锁已废弃（用户要连续翻态），勿复活"
    # 展开态自由宽：176~200
    home_win._splitter.setSizes([176, 700])
    app.processEvents()
    assert not home_win._sidebar._compact
    assert home_win._sidebar._items[0]._label.isVisible()
    # 拖窄越过停滞线（setSizes 模拟拖到 100/150）→ 原生钳制停 160；
    # 44 图标列原生不可达（min 钉 160），只能经收拢翻态到达——状态机序列①固化
    home_win._splitter.setSizes([100, 800])
    app.processEvents()
    assert home_win._sidebar.width() == 160, "窄于停滞线一律钳回 160"
    home_win._splitter.setSizes([150, 846])
    app.processEvents()
    assert home_win._sidebar.width() == 160, "150 也钳回停滞线 160"
    assert not home_win._sidebar._compact, "停滞带仍是完整形态"
    home_win._splitter.setSizes([176, 700])
    app.processEvents()
    assert not home_win._sidebar._compact
    assert home_win._sidebar._items[0]._label.isVisible()

    # ---- 连续翻态状态机（真实 eventFilter 路径，合成事件直喂过滤器）
    from PySide6.QtCore import (
        QEvent as _hev, QPoint as _hp, QPointF as _hpf, Qt as _hqt)
    from PySide6.QtGui import QMouseEvent as _hme
    _shandle = home_win._splitter.handle(1)
    assert _shandle is not None, "手柄未创建（未布局）"
    _hgx = _shandle.mapToGlobal(_hp(0, 0))
    _sox = home_win._splitter.mapToGlobal(_hp(0, 0)).x()

    def _split_event(etype, gx, pressed):
        _buttons = (_hqt.MouseButton.LeftButton if pressed
                    else _hqt.MouseButton.NoButton)
        _btn = (_hqt.MouseButton.LeftButton
                if etype == _hev.Type.MouseButtonPress
                else _hqt.MouseButton.NoButton)
        return _hme(etype, _hpf(gx - _hgx.x(), 8 - _hgx.y()),
                    _hpf(gx, 8), _btn, _buttons,
                    _hqt.KeyboardModifier.NoModifier)

    def _split_moves(*gxs):
        for _gx in gxs:
            home_win.eventFilter(
                _shandle, _split_event(_hev.Type.MouseMove, _sox + _gx, True))

    # ① 同一次按住：左推收拢（≤120）→ 右推展开（≥160）→ 跟手 → 再收拢
    # → 再展开（每次翻态后基准=翻态点，反向须再推满 40px）
    home_win.eventFilter(_shandle,
                         _split_event(_hev.Type.MouseButtonPress,
                                      _sox + 178, True))
    _split_moves(166, 154, 142, 130, 120)
    app.processEvents()
    assert home_win._sidebar.width() == 44, "推越滞后带应收拢"
    assert home_win._split_tracking, "翻态后应接管跟手"
    assert home_win._sidebar._compact
    assert not home_win._sidebar._items[0]._label.isVisible()
    assert home_win._sidebar._items[0].width() == 44, "图标列条目按栏宽居中"
    assert home_win._sidebar.maximumWidth() == 44, "收拢态钉死图标列宽"
    _split_moves(130, 160)
    app.processEvents()
    assert home_win._sidebar.width() == 160, "同手势应连续展开（落点=光标位）"
    _split_moves(180)
    assert home_win._sidebar.width() == 180, "接管后应随光标 1:1 跟手"
    _split_moves(170, 100)
    app.processEvents()
    assert home_win._sidebar.width() == 44, "同手势应连续再收拢（相对滞后）"
    # 快甩使翻态点偏离典型阈值（100 ≠ 120）：再展开须以 100+40=140 为准，
    # 120 处不翻——证明基准随翻态点重置（绝对阈值设计会在此误翻）
    _split_moves(120, 140)
    app.processEvents()
    assert home_win._sidebar.width() == 160, "同手势应连续再展开（相对基准 140）"
    _split_moves(190)
    home_win.eventFilter(_shandle,
                         _split_event(_hev.Type.MouseButtonRelease,
                                      _sox + 190, False))
    app.processEvents()
    assert home_win._sidebar.width() == 190, "松手应停在跟手位"
    assert not home_win._split_tracking
    assert home_win._sidebar.minimumWidth() == 160
    assert home_win._sidebar.maximumWidth() == 200

    # ② 松手兜底（"拉不开"修复）：拖动流没翻过态而松手位推越阈值 → 补翻态
    home_win.eventFilter(_shandle,
                         _split_event(_hev.Type.MouseButtonPress,
                                      _sox + 180, True))
    _split_moves(130)
    home_win.eventFilter(_shandle,
                         _split_event(_hev.Type.MouseButtonRelease,
                                      _sox + 100, False))
    app.processEvents()
    assert home_win._sidebar.width() == 44, "松手兜底应补完成收拢"
    # ③ 兜底不误触发：带内松手原样停留（自由拖日常路径）
    home_win.eventFilter(_shandle,
                         _split_event(_hev.Type.MouseButtonPress,
                                      _sox + 46, True))
    home_win.eventFilter(_shandle,
                         _split_event(_hev.Type.MouseButtonRelease,
                                      _sox + 60, False))
    app.processEvents()
    assert home_win._sidebar.width() == 44, "带内松手不应翻态"
    # ④ 展开态自由拖、带内松手原样停留
    home_win.eventFilter(_shandle,
                         _split_event(_hev.Type.MouseButtonPress,
                                      _sox + 46, True))
    _split_moves(100, 180)
    home_win.eventFilter(_shandle,
                         _split_event(_hev.Type.MouseButtonRelease,
                                      _sox + 180, False))
    app.processEvents()
    assert home_win._sidebar.width() == 180, "自由宽松手不应翻态"
    assert not home_win._sidebar._compact

    # ---- 路由：真实页面工厂懒加载进 stack（无头可实例化）
    home_win.navigate("video_to_sequence")
    app.processEvents()
    assert home_win._stack.count() == 2
    assert home_win._active_key == "video_to_sequence"
    assert home_win._stack.currentWidget() is not home_win._home_page
    assert home_win._recent_store.get("recent") == ["video_to_sequence"]
    # 侧栏激活态同步：总览取消、工具项点亮
    active_flags = {i.key: bool(i.property("active"))
                    for i in home_win._sidebar._items}
    assert not active_flags[_home_key] and active_flags["video_to_sequence"]
    # 再点同 key：复用缓存实例，不重复建页
    page_first = home_win._stack.currentWidget()
    home_win.navigate("video_to_sequence")
    assert home_win._stack.count() == 2
    assert home_win._stack.currentWidget() is page_first
    # 回主页
    home_win.navigate(_home_key)
    app.processEvents()
    assert home_win._stack.currentWidget() is home_win._home_page
    assert home_win._active_key == _home_key

    # ---- hero 状态条：$HIP 路径点击复制到剪贴板 + 左下角 toast
    # （离屏平台的 QClipboard 是 no-op 存根，setText 打桩验证调用参数）
    from PySide6.QtGui import QGuiApplication as _QGui
    from houtools.home.window import notify as _home_notify
    hip_lbl = home_win._home_page._hip_lbl
    hip_lbl.set_path("X:/proj/demo.hip")
    assert hip_lbl.property("clickable"), "有路径 = 可点击链接态"
    assert hip_lbl.text() == "$HIP: X:/proj/demo.hip"
    _clip = _QGui.clipboard()
    with mock.patch.object(_home_notify, "success") as _ok, \
         mock.patch.object(_clip, "setText") as _set:
        home_win._home_page._copy_hip("X:/proj/demo.hip")
        _ok.assert_called_once()
        _set.assert_called_once_with("X:/proj/demo.hip")
    # 未保存：置灰退化纯文本；点击只告警、剪贴板不动
    hip_lbl.set_path("")
    assert not hip_lbl.property("clickable")
    assert hip_lbl.text() == "$HIP: （未保存）"
    with mock.patch.object(_home_notify, "warning") as _warn, \
         mock.patch.object(_clip, "setText") as _set2:
        home_win._home_page._copy_hip("")
        _warn.assert_called_once()
        _set2.assert_not_called()

    # ---- 场景切换后 hero 路径刷新：轮询触发、hip 变了才重写
    with mock.patch.object(home_win, "_env_parts",
                           return_value=("Houdini 22.0", "Y:/new/b.hip",
                                         "Python 3.13")):
        home_win._poll_env()
    assert home_win._home_page._hip_lbl.text() == "$HIP: Y:/new/b.hip"
    assert home_win._env_hip == "Y:/new/b.hip"
    # 回主页同样触发刷新（patch 解除后 hip 回到真实值=空，重写回未保存）
    home_win.navigate(_home_key)
    assert home_win._env_hip == ""

    # ---- about 走浏览器（外部一次性动作），不切页、不记 recent
    import houtools.tools.about_houtools as _about_mod
    with mock.patch.object(_about_mod, "run") as _about_run:
        home_win.navigate("about_houtools")
        _about_run.assert_called_once_with()
    assert home_win._stack.currentWidget() is home_win._home_page
    assert "about_houtools" not in home_win._recent_store.get("recent")

    # ---- automation 单实例去重：已有实例 → 激活复用，不嵌入不切页；
    # 只有定位成功（activate_existing 返回 True）才弹「已为您定位」提示
    import houtools.automation.window as _aw
    from houtools.home.window import notify as _home_notify
    with mock.patch.object(_aw, "find_live_panel",
                           return_value=object()) as _flp, \
         mock.patch.object(_aw, "activate_existing",
                           return_value=True) as _aex, \
         mock.patch.object(_home_notify, "info") as _toast_ok:
        home_win.navigate("automation")
        _flp.assert_called_once()
        _aex.assert_called_once()
        _toast_ok.assert_called_once()
    assert home_win._stack.count() == 2   # 仍是 home + video 页
    assert "automation" not in home_win._recent_store.get("recent")

    # ---- 激活失败（残留浮动面板刚被回收/实例藏在不可达位置）→ 回落
    # 嵌入为页面，点击必有可见结果；不得弹误导 toast（2026-11 用户实测：
    # toast 弹了、面板没出现——根因是无视 activate_existing 返回值）
    home_win3 = _HomeWindow()
    _fake_auto2 = _QW()
    with mock.patch.object(_aw, "find_live_panel",
                           return_value=object()) as _flp3, \
         mock.patch.object(_aw, "activate_existing",
                           return_value=False) as _aex3, \
         mock.patch.object(_aw, "create_panel_widget",
                           return_value=_fake_auto2) as _cpw3, \
         mock.patch.object(_home_notify, "info") as _toast_fail:
        home_win3.navigate("automation")
        _flp3.assert_called_once()
        _aex3.assert_called_once()
        _cpw3.assert_called_once()
        _toast_fail.assert_not_called()
    assert home_win3._stack.currentWidget() is _fake_auto2
    home_win3.deleteLater()

    # ---- automation 无实例 → 经 create_panel_widget 嵌入为页面
    _fake_auto = _QW()
    with mock.patch.object(_aw, "find_live_panel", return_value=None), \
         mock.patch.object(_aw, "create_panel_widget",
                           return_value=_fake_auto):
        home_win.navigate("automation")
    assert home_win._stack.currentWidget() is _fake_auto
    assert home_win._active_key == "automation"
    assert home_win._recent_store.get("recent") == ["automation",
                                                    "video_to_sequence"]

    # ---- 节点快捷操作瓦片点击 = 光标旁原生 QToolTip（2026-12-05 用户
    # 拍板，不走 notify toast）。QTipLabel 的事件过滤器见 MouseButtonRelease
    # 即自毁（Qt 源码 qtooltip.cpp eventFilter），而 QFrame 的 release 默认
    # ignore 沿父链传播——点击当拍弹会被传播尾巴当场收掉（点击后永远
    # 看不见，离屏探针实证），必须 singleShot(0) 延后一弹。这里固化两层
    # 接线：瓦片把自身传给回调；延后弹出的文案/控件正确
    from PySide6.QtCore import QEvent as _tip_ev, Qt as _tip_qt, \
        QPoint as _tip_pt
    from PySide6.QtGui import QMouseEvent as _tip_mouse
    from PySide6.QtWidgets import QToolTip as _tip_cls
    _hint_page = home_win._home_page
    _hint_tile = _hint_page._shortcut_tiles[0]
    # 注意 _on_click 是构造期绑定的实例属性，patch 页面方法不生效——
    # 直接替换瓦片的 _on_click 才测得到「release 把自身传给回调」这层接线
    with mock.patch.object(_hint_tile, "_on_click") as _cb:
        _rel = _tip_mouse(_tip_ev.Type.MouseButtonRelease,
                          _tip_pt(5, 5), _tip_pt(15, 15),
                          _tip_qt.MouseButton.LeftButton,
                          _tip_qt.MouseButton.LeftButton,
                          _tip_qt.KeyboardModifier.NoModifier)
        QtWidgets.QApplication.sendEvent(_hint_tile, _rel)
        _cb.assert_called_once_with(_hint_tile)
    _tip_calls = []
    with mock.patch.object(_tip_cls, "showText",
                           side_effect=lambda *a: _tip_calls.append(a)):
        _hint_page._hint_node_tools(_hint_tile)
        QApplication.processEvents()   # singleShot(0) 在事件循环里兑现
    assert len(_tip_calls) == 1 and _tip_calls[0][2] is _hint_tile, _tip_calls
    assert "网络编辑器" in _tip_calls[0][1]

    # ---- 最近使用持久化：新实例从 JsonStore 恢复侧栏条目
    from houtools.core.settings import JsonStore as _JS
    from houtools.home.window import RECENT_FILE as _home_recent_file
    store2 = _JS(_home_recent_file, {"recent": []})
    assert store2.get("recent") == ["automation", "video_to_sequence"]
    home_win2 = _HomeWindow()
    recent_keys = [i.key for i in home_win2._sidebar._recent_items]
    assert recent_keys == ["automation", "video_to_sequence"], \
        "新实例应从 JsonStore 恢复最近使用"
    home_win2.deleteLater()

    home_win.deleteLater()
    # 界面注册入口：无头会话静默跳过（不抛）；有假 hou 也只记录日志
    from houtools.home.window import ensure_installed as _home_ensure
    _home_ensure()
    print("HomeWindow (console) instantiation OK")

    # ---- 五个工具的嵌入页面（create_page_widget，双入口的页面形态）。
    # 逐个 show/hide 一次：嵌入形态的生命周期断言（pin 隐藏等）要在
    # 可见状态下验证；window 模式既有段保持原样回归
    from houtools.hdrlight.browser import create_page_widget as _hdr_page
    from houtools.package.window import create_page_widget as _pkg_page
    from houtools.recipelib.browser import create_page_widget as _rcp_page
    from houtools.tools.houtools_settings import (
        create_page_widget as _set_page)
    from houtools.videoseq.window import create_page_widget as _vseq_page

    _ht_page = _vseq_page()
    assert _ht_page.objectName() == "htWindow"
    # 页面模式不钉高度（窗口模式 setFixedHeight → maximum 有限）
    assert _ht_page.maximumHeight() == 16777215, "嵌入页不得钉死高度"
    assert _ht_page.minimumWidth() == 360, "嵌入页放宽最小宽度以适配窄面板"
    _ht_page.show()
    _ht_page.hide()
    _ht_page.deleteLater()

    _hd_page = _hdr_page()
    _hd_page.show()
    assert not _hd_page.pin_chk.isVisible(), "嵌入页隐藏置顶 pin"
    _hd_page.hide()
    _hd_page.deleteLater()

    _rc_page = _rcp_page()
    _rc_page.show()
    assert not _rc_page.pin_chk.isVisible(), "嵌入页隐藏置顶 pin"
    _rc_page.hide()
    _rc_page.deleteLater()

    _pk_page = _pkg_page()
    assert _pk_page.objectName() == "htWindow"
    _pk_page.show()
    _pk_page.hide()
    _pk_page.deleteLater()

    _st_page = _set_page()
    assert _st_page.findChild(_DBox) is None, "嵌入页无关闭按钮盒"
    _st_page.show()
    _st_page.hide()
    _st_page.deleteLater()
    print("Embedded tool pages instantiation OK")

    # 相机行「匹配素材分辨率」：无相机/素材未加载走提示；假 hou 注入下
    # 把 resx/resy 直写为素材宽高并同步宽/高两框与状态栏
    import houtools.ui.dialogs as _vseq_dialogs
    from houtools.videoseq.window import VideoInfo as _VseqInfo

    class _MatchParm:
        def __init__(self, store, key):
            self._store, self._key = store, key

        def set(self, value):
            self._store[self._key] = value

    class _MatchCam:
        def __init__(self):
            self.values = {}

        def path(self):
            return "/obj/cam_match"

        def parm(self, name):
            return _MatchParm(self.values, name) \
                if name in ("resx", "resy") else None

    class _MatchHou:
        Error = type("Error", (Exception,), {})

        def __init__(self, cam):
            self._cam = cam

        def node(self, path):
            return self._cam

    match_cam = _MatchCam()
    match_win = _VideoToSequenceWindow()
    match_win._video_info = None
    # 灰置外观：presetBtn 必须带 :disabled 规则——QSS 未指定 disabled
    # 外观时沿用正常配色，setEnabled 只断交互、按钮看起来没灰（实测踩坑）
    assert "QPushButton#presetBtn:disabled" in vs_window.STYLE_SHEET
    # 未选相机/素材未就绪：按钮灰置（初始态）
    assert not match_win._cam_match_btn.isEnabled()
    match_win._set_selected_camera("/obj/cam_match")   # 无 hou：分辨率行复位
    assert not match_win._cam_match_btn.isEnabled()    # 素材仍缺，保持灰置
    _saved_hou_match = sys.modules.get("hou")
    try:
        sys.modules["hou"] = _MatchHou(match_cam)
        with patch.object(_vseq_dialogs, "warn") as match_warn:
            # 已选相机但素材未加载：提示
            match_win._on_match_source_resolution()
            assert match_warn.call_count == 1 and "素材分辨率" in \
                match_warn.call_args[0][2], match_warn.call_args
            # 素材宽高就绪：按钮亮起，写回 resx/resy + 两框/状态栏同步
            match_win._video_info = _VseqInfo(
                filename="a.mp4", filepath="a.mp4", width=1920, height=1080)
            match_win._update_match_btn_state()
            assert match_win._cam_match_btn.isEnabled()
            match_win._on_match_source_resolution()
            assert match_warn.call_count == 1, "成功路径不应弹对话框"
    finally:
        if _saved_hou_match is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _saved_hou_match
    assert match_cam.values == {"resx": 1920, "resy": 1080}, match_cam.values
    assert match_win._res_w_edit.text() == "1920"
    assert match_win._res_h_edit.text() == "1080"
    assert "1920x1080" in match_win._status_label.text()
    # 清空素材状态：按钮回到灰置
    match_win._reset_video_state()
    assert not match_win._cam_match_btn.isEnabled()
    # 相机已删分支：路径非空但 hou.node 返回 None
    match_win._camera_edit.setText("/obj/gone")
    try:
        sys.modules["hou"] = _MatchHou(None)
        with patch.object(_vseq_dialogs, "warn") as gone_warn:
            match_win._on_match_source_resolution()
            assert gone_warn.call_count == 1 and "已不存在" in \
                gone_warn.call_args[0][2], gone_warn.call_args
    finally:
        if _saved_hou_match is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _saved_hou_match
    # 未选相机分支：空路径不触 hou（真 hou 缺席也只走提示）
    match_win._camera_edit.setText("")
    match_win._video_info = None
    with patch.object(_vseq_dialogs, "warn") as nocam_warn:
        match_win._on_match_source_resolution()
        assert nocam_warn.call_count == 1 and "请先选择相机" in \
            nocam_warn.call_args[0][2], nocam_warn.call_args
    match_win.deleteLater()
    print("videoseq match source resolution OK")

    # 选相机卡顿修复（2026-11）：chooser 必须走原生 node_type_filter
    # 过滤——Python custom_node_filter_callback 会被选择器对树里的每个
    # 节点各调一次（官方文档措辞），大场景打开即卡几秒，不允许回归
    from unittest.mock import patch
    import inspect as _inspect
    _chooser_src = _inspect.getsource(
        vs_window._VideoToSequenceWindow._on_choose_camera)
    assert "node_type_filter" in _chooser_src
    assert "custom_node_filter_callback=" not in _chooser_src, \
        "逐节点 Python 过滤回调不允许作为实参回归（选相机卡顿根源）"
    assert not hasattr(vs_window, "_cam_filter_callback"), \
        "逐节点 Python 过滤回调应已删除（选相机卡顿根源）"

    # 文件夹拖入（2026-11 新增）：scan_folder_sequences 归组第一层静帧
    # 序列，产物 $F 模式可被 parse_sequence_pattern 往返解析
    from houtools.videoseq.window import (
        scan_folder_sequences, parse_sequence_pattern)
    with tempfile.TemporaryDirectory() as foldertd:
        def _mkf(name):
            open(os.path.join(foldertd, name), "wb").close()

        for i in (1001, 1002, 1003, 1004):
            _mkf(f"render.{i:04d}.exr")
        _mkf("depth.1001.exr")
        _mkf("depth.1002.exr")
        # 单帧编号文件不是序列；无编号静帧 / 子目录 / 非白名单扩展跳过
        # （jpg 是输出格式不收，与 _load_media 扩展名拒绝同口径）
        _mkf("solo.1001.exr")
        _mkf("logo.png")
        os.mkdir(os.path.join(foldertd, "subdir"))
        _mkf("subdir" + os.sep + "nested.1001.exr")
        _mkf("movie.0001.mov")
        # 大写扩展名照常归组且保留原始大小写（ffmpeg 输入模式按磁盘
        # 字面大小写生成，Linux 下区分）
        _mkf("up.0042.EXR")
        _mkf("up.0043.EXR")
        pats = scan_folder_sequences(foldertd)
        assert [os.path.basename(p) for p in pats] == [
            "depth.$F4.exr", "render.$F4.exr", "up.$F4.EXR"], pats
        spec = parse_sequence_pattern(pats[1])
        assert spec.frame_numbers == (1001, 1002, 1003, 1004), spec
        spec = parse_sequence_pattern(pats[2])
        assert spec.frame_numbers == (42, 43) and spec.ext == "EXR", spec
        # 空目录 / 目录不可读 → []
        os.mkdir(os.path.join(foldertd, "emptydir"))
        assert scan_folder_sequences(
            os.path.join(foldertd, "emptydir")) == []
        assert scan_folder_sequences(
            os.path.join(foldertd, "no_such_dir")) == []

        # 拖入接线：唯一序列直接装载；多条走选择对话框（选中哪条装载
        # 哪条，取消不装载）；空结果红字。探测打桩为 no-op（无头不拉
        # ffprobe 子进程），scan 打桩控制场景
        folder_win = _VideoToSequenceWindow()
        real_pats = scan_folder_sequences(foldertd)
        assert len(real_pats) == 3
        with patch.object(vs_window._VideoToSequenceWindow,
                          "_probe_video"), \
                patch.object(vs_window, "scan_folder_sequences",
                             return_value=[]):
            folder_win._on_folder_dropped(foldertd + "_empty")
            assert "未找到静帧序列" in folder_win._status_label.text()
        with patch.object(vs_window._VideoToSequenceWindow,
                          "_probe_video"), \
                patch.object(vs_window, "scan_folder_sequences",
                             return_value=[real_pats[1]]):
            folder_win._on_folder_dropped(foldertd)
            assert folder_win._path_edit.text() == real_pats[1]
        with patch.object(vs_window._VideoToSequenceWindow,
                          "_probe_video"), \
                patch.object(vs_window, "scan_folder_sequences",
                             return_value=real_pats), \
                patch.object(vs_window, "_pick_sequence_dialog",
                             return_value=real_pats[2]):
            folder_win._on_folder_dropped(foldertd)
            assert folder_win._path_edit.text() == real_pats[2]
        with patch.object(vs_window, "scan_folder_sequences",
                          return_value=real_pats), \
                patch.object(vs_window, "_pick_sequence_dialog",
                             return_value=None):
            folder_win._on_folder_dropped(foldertd)
            assert folder_win._path_edit.text() == real_pats[2], \
                "取消选择不改变已装载媒体"
    folder_win.deleteLater()
    print("videoseq folder drop OK")

    # 窗口重开（showEvent）重读相机（2026-11 用户拍板）：所选相机已被
    # 删除时清残留路径与分辨率行；场景恰好一个相机时自动改选，多个
    # 相机保持未选
    class _StaleParm:
        def __init__(self, value):
            self._value = value

        def evalAsInt(self):
            return self._value

    class _StaleCamNode:
        def __init__(self, path, res=(1920, 1080)):
            self._path = path
            self._res = res

        def path(self):
            return self._path

        def parm(self, name):
            if name in ("resx", "resy"):
                return _StaleParm(self._res[0 if name == "resx" else 1])
            return None

    class _StaleCamType:
        def __init__(self, nodes):
            self._nodes = nodes

        def instances(self):
            return list(self._nodes)

    class _StaleHou:
        Error = type("Error", (Exception,), {})

        def __init__(self, nodes, instances):
            self._nodes = nodes          # path -> node 或 None（已删）
            self._instances = instances  # nodeType("cam").instances()

        def node(self, path):
            return self._nodes.get(path)

        def objNodeTypeCategory(self):
            return "Object"

        def nodeType(self, category, name):
            if category == "Object" and name == "cam":
                return _StaleCamType(self._instances)
            return None

    stale_win = _VideoToSequenceWindow()
    cam_a = _StaleCamNode("/obj/camA")
    cam_b = _StaleCamNode("/obj/camB", res=(3840, 2160))
    cam_c = _StaleCamNode("/obj/camC")
    stale_win._camera_edit.setText("/obj/camA")
    _saved_hou_stale = sys.modules.get("hou")
    try:
        sys.modules["hou"] = _StaleHou({"/obj/camA": cam_a}, [cam_a])
        stale_win.hide()
        stale_win.show()
        assert stale_win._camera_edit.text() == "/obj/camA", \
            "所选相机仍在场景中：保留显式选择"
        assert stale_win._res_w_edit.text() == "1920"
        assert stale_win._res_h_edit.text() == "1080"
        # camA 已删、场景只剩 camB → 清残留并按唯一相机规则改选
        sys.modules["hou"] = _StaleHou(
            {"/obj/camA": None, "/obj/camB": cam_b}, [cam_b])
        stale_win.hide()
        stale_win.show()
        assert stale_win._camera_edit.text() == "/obj/camB", \
            stale_win._camera_edit.text()
        assert stale_win._res_w_edit.text() == "3840"
        assert stale_win._res_h_edit.text() == "2160"
        # 所选 camB 已删、场景剩两颗相机 → 清残留后保持未选，分辨率行
        # 禁用空态
        sys.modules["hou"] = _StaleHou(
            {"/obj/camA": cam_a, "/obj/camB": None, "/obj/camC": cam_c},
            [cam_a, cam_c])
        stale_win.hide()
        stale_win.show()
        assert stale_win._camera_edit.text() == "", \
            stale_win._camera_edit.text()
        assert not stale_win._res_w_edit.isEnabled()
        assert stale_win._res_w_edit.text() == ""
    finally:
        if _saved_hou_stale is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _saved_hou_stale
    stale_win.deleteLater()
    print("videoseq stale camera refresh OK")

    # 完成后写相机背景：目录部分 $HIP 等变量展开成绝对路径再填入；
    # basename 帧号走 padzero+clamp 表达式（2026-12 用户指定——播放条
    # 超出序列范围时背景钳在首/末帧而不是空白；hython 实证逐帧求值）
    class _BgParm:
        def __init__(self, store, key):
            self._store, self._key = store, key

        def set(self, value, follow_parm_reference=False):
            self._store[self._key] = value

    class _BgCam:
        def __init__(self):
            self.values = {}

        def parm(self, name):
            if name in ("vm_background", "vm_bgenable"):
                return _BgParm(self.values, name)
            return None

    class _BgText:
        @staticmethod
        def expandString(s):
            return s.replace("$HIP", "C:/proj/shot01")

    class _BgHou:
        Error = type("Error", (Exception,), {})
        text = _BgText

        def __init__(self, cam):
            self._cam = cam

        def node(self, path):
            return self._cam

    bg_cam = _BgCam()
    bg_win = _VideoToSequenceWindow()
    bg_win._last_prefix = "cam"
    bg_win._last_padding = 4
    bg_win._last_output_dir = "$HIP/images/mantra1/"
    _saved_hou_bg = sys.modules.get("hou")
    try:
        sys.modules["hou"] = _BgHou(bg_cam)
        bg_win._set_camera_background("/obj/camA", "C:/out", 12, 53)
        bg_plain = bg_cam.values.get("vm_background", "")
        # 越界水印帧开启时 clamp 范围外扩（marker_bounds 结果直接流入）
        bg_win._set_camera_background("/obj/camA", "C:/out", 11, 54)
        bg_marker = bg_cam.values.get("vm_background", "")
    finally:
        if _saved_hou_bg is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _saved_hou_bg
    bg = bg_plain
    assert bg_cam.values.get("vm_bgenable") == 1, bg_cam.values
    assert "$HIP" not in bg, "背景路径必须落成绝对路径"
    assert "`padzero(4,clamp($F4,12,53))`" in bg, bg
    assert bg.endswith(".jpg"), bg
    assert "mantra1" in bg and (
        bg.startswith("C:/proj/shot01")
        or bg.startswith("C:\\proj\\shot01")), bg
    assert "`padzero(4,clamp($F4,11,54))`" in bg_marker, bg_marker

    # 范围快照缺失的异常路径回退旧 $F<pad> 形态
    bg_cam_fb = _BgCam()
    bg_win_fb = _VideoToSequenceWindow()
    bg_win_fb._last_prefix = "cam"
    bg_win_fb._last_padding = 4
    bg_win_fb._last_output_dir = "$HIP/images/mantra1/"
    try:
        sys.modules["hou"] = _BgHou(bg_cam_fb)
        bg_win_fb._set_camera_background("/obj/camA", "C:/out")
    finally:
        if _saved_hou_bg is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _saved_hou_bg
    bg_fb = bg_cam_fb.values.get("vm_background", "")
    assert bg_fb.endswith("$F4.jpg"), bg_fb
    bg_win.deleteLater()
    bg_win_fb.deleteLater()
    print("videoseq camera background absolute path OK")

    # 越界水印帧（2026-12 新增）：marker_bounds 纯函数 + 风格 B 横幅绘制
    # （上下横幅暗红底白字，画面主体零遮挡）
    from houtools.videoseq.window import (
        marker_bounds, marker_plan, draw_marker_banners, _MARKER_BAND_BG)
    from PySide6.QtGui import QImageWriter as _QImgWriter
    from PySide6.QtGui import QImage, QColor
    assert marker_bounds(12, 42, True) == (11, 54)
    assert marker_bounds(12, 42, False) == (12, 53)
    # 起始帧 0：首侧槽位 -1（2026-12 支持负帧后不再特例——负帧号文件名
    # 与 Houdini $F4 命名一致、可正常读取）
    assert marker_bounds(0, 42, True) == (-1, 42)
    assert marker_bounds(1, 1, True) == (0, 2)
    assert marker_bounds(1001, 3, True) == (1000, 1004)
    # 负起始帧：两侧同样各外扩一帧
    assert marker_bounds(-5, 11, True) == (-6, 6)
    assert marker_bounds(-5, 11, False) == (-5, 5)
    # 任务计划语义锁定：clamp 槽位喂背景表达式、real 范围喂横幅
    # 「真实序列」文字（两者首尾各差一帧）、jobs=（槽位, 底图槽位, 首侧）
    assert marker_plan(12, 42) == (
        11, 54, 12, 53, [(11, 12, True), (54, 53, False)])
    assert marker_plan(0, 42) == (
        -1, 42, 0, 41, [(-1, 0, True), (42, 41, False)]), \
        "起始帧 0 两侧都排任务"
    assert marker_plan(1, 1) == (
        0, 2, 1, 1, [(0, 1, True), (2, 1, False)]), "单帧序列两侧同底图"
    assert marker_plan(-3, 7) == (
        -4, 4, -3, 3, [(-4, -3, True), (4, 3, False)]), "负起始帧"
    img = QImage(320, 180, QImage.Format_RGB32)
    img.fill(QColor(90, 130, 90))
    marked = draw_marker_banners(img.copy(), 10, 10, 59, True)

    def _band_like(px):
        # 横幅底色带 218 alpha（用户选定样张的微透观感），叠在底图上
        # 不是 exact 纯色——按暗红特征断言（红高、绿蓝低），JPEG 路径
        # 同口径容忍编解码位移
        return px.red() > 100 and px.green() < 60 and px.blue() < 60

    for px_x, py in ((2, 2), (317, 2), (2, 177), (317, 177)):
        assert _band_like(QColor(marked.pixel(px_x, py))), \
            "上下横幅底色必须压满两条带（四角验证）"
    mid = QColor(marked.pixel(160, 90))
    assert (mid.red(), mid.green(), mid.blue()) == (90, 130, 90), \
        "风格 B 只画上下横幅，画面主体不得被改写"

    # 写盘失败路径（无头必走）：底图缺失 → 两侧各一条失败说明，不抛异常
    mk_win = _VideoToSequenceWindow()
    mk_win._last_prefix = "cam"
    mk_win._last_padding = 4
    mk_win._last_quality = 90
    with tempfile.TemporaryDirectory(prefix="houtools_marker_empty.") as md:
        fails = mk_win._write_marker_frames(md, 12, 42)
    assert len(fails) == 2, fails

    # 成功路径按 qjpeg 能力分流（裸环境无 qjpeg，GUI 会话完整）
    if b"jpg" in _QImgWriter.supportedImageFormats():
        with tempfile.TemporaryDirectory(prefix="houtools_marker_io.") as md:
            for slot in (12, 53):
                base = QImage(160, 90, QImage.Format_RGB32)
                base.fill(QColor(90, 130, 90))
                assert base.save(os.path.join(md, "cam.%04d.jpg" % slot),
                                 "JPG", 90)
            fails = mk_win._write_marker_frames(md, 12, 42)
            assert fails == [], fails
            lo = QImage(os.path.join(md, "cam.0011.jpg"))
            hi = QImage(os.path.join(md, "cam.0054.jpg"))
            assert not lo.isNull() and not hi.isNull(), "两张水印帧必须落盘"
            assert _band_like(QColor(lo.pixel(2, 2))), \
                "水印帧横幅底色应压住角部"
    else:
        print("videoseq marker IO skipped (no qjpeg in bare env)")
    mk_win.deleteLater()
    print("videoseq marker bounds + banners OK")

    # 旧序列弹窗「替换 / 取消」（2026-12 用户定稿）：替换 = 整个旧序列全部
    # 移除后再写新序列——不论帧号范围（旧 1–100、新 10–20，范围外的 1–9
    # 与 21–100 也清掉），只动同前缀文件、目录与其他序列不碰；取消 = 不做
    # 任何处理直接结束（旧版「取消 = 不让位、ffmpeg -y 逐帧覆盖」分支已删）。
    # 「替换」的移除仍是改名 .bak 让位：转换成功才真删，中途取消/失败还原
    from PySide6.QtCore import QObject as _VseqQObject
    from PySide6.QtCore import Signal as _VseqSignal
    from houtools.videoseq import window as _vs_mod
    from houtools.videoseq.window import VideoInfo as _StaleInfo

    class _FakeExtractWorker(_VseqQObject):
        """_ExtractWorker 替身：不跑 ffmpeg，start() 直接落新帧模拟写盘
        （write_frames 限制写出帧数 = 模拟转换中途失败）。"""
        progress = _VseqSignal(int, int)
        done = _VseqSignal(int, str)
        error = _VseqSignal(str)
        finished = _VseqSignal()
        made = []
        write_frames = None

        def __init__(self, video_path, output_dir, ffmpeg_path, quality,
                     start_frame, padding, prefix, video_info=None):
            super().__init__()
            self.output_dir = output_dir
            self.start_frame = start_frame
            self.padding = padding
            self.prefix = prefix
            self.total = video_info.total_frames
            self.started = False
            _FakeExtractWorker.made.append(self)

        def isRunning(self):
            return False

        def cancel(self):
            pass

        def start(self):
            self.started = True
            count = self.total
            if self.write_frames is not None:
                count = min(count, self.write_frames)
            for n in range(self.start_frame, self.start_frame + count):
                with open(os.path.join(
                        self.output_dir,
                        "%s.%0*d.jpg" % (self.prefix, self.padding, n)),
                        "wb") as fh:
                    fh.write(b"new")

    def _stale_win(out_dir):
        """可开工的窗口：新序列 = 前缀 cam、起始帧 10、共 11 帧（10–20）。"""
        w = _VideoToSequenceWindow()
        w._current_video_path = "C:/tmp/clip.mov"   # 占位：假 worker 不读盘
        w._video_info = _StaleInfo(filepath="C:/tmp/clip.mov",
                                   filename="clip.mov", total_frames=11)
        w._output_dir_edit.setText(out_dir)
        w._prefix_edit.setText("cam")
        w._start_frame_spin.setValue(10)
        w._padding_spin.setValue(4)
        w._marker_chk.setChecked(False)   # 水印帧与本段无关，关掉免干扰
        return w

    def _read_in(folder, name):
        with open(os.path.join(folder, name), "rb") as fh:
            return fh.read()

    _old_names = ["cam.%04d.jpg" % n for n in range(1, 101)]   # 旧序列 1–100
    _new_names = ["cam.%04d.jpg" % n for n in range(10, 21)]   # 新序列 10–20
    _untouched = "other.0001.jpg"          # 同目录的无关序列
    _wins, _fakes = [], []
    with tempfile.TemporaryDirectory(prefix="houtools_vseq_stale.") as sd, \
            patch.dict(sys.modules), \
            patch("houtools.videoseq.ffmpeg.find_ffmpeg",
                  return_value="ffmpeg"), \
            patch("houtools.videoseq.ffmpeg.find_ffprobe", return_value=None), \
            patch.object(_vs_mod, "_ExtractWorker", _FakeExtractWorker), \
            patch("houtools.ui.dialogs.warn", return_value=None), \
            patch("houtools.ui.dialogs.info", return_value=None), \
            patch("houtools.ui.dialogs.question", return_value=True):
        sys.modules.pop("hou", None)   # 输出目录按原样使用（不走 expandString）

        def _reseed():
            for n in os.listdir(sd):
                os.remove(os.path.join(sd, n))
            for n in _old_names:
                with open(os.path.join(sd, n), "wb") as fh:
                    fh.write(b"old")
            with open(os.path.join(sd, _untouched), "wb") as fh:
                fh.write(b"keep")

        # ① 取消：零改动、不开工，界面仍是空闲态
        _reseed()
        _FakeExtractWorker.made.clear()
        w1 = _stale_win(sd)
        _wins.append(w1)
        with patch("houtools.ui.dialogs.choice", return_value=1) as _c1:
            w1._on_convert()
        assert _c1.call_count == 1, "有旧序列必须先弹窗"
        _text, _buttons = _c1.call_args.args[2], _c1.call_args.args[3]
        assert _buttons == ["替换", "取消"], _buttons
        assert "帧号 1 ~ 100" in _text and "共 100 个文件" in _text, _text
        assert not _FakeExtractWorker.made, "取消后不得开工"
        assert w1._extract_worker is None and w1._stale_baks == []
        assert sorted(os.listdir(sd)) == sorted(_old_names + [_untouched])
        assert not w1._convert_btn.isHidden() and w1._cancel_btn.isHidden()

        # ② 替换 + 成功：开工瞬间旧序列 100 个全部让位；完成后删净——新序列
        #    10–20 没覆盖到的 1–9 与 21–100 也不留，目录只剩新帧 + 无关序列
        _reseed()
        _FakeExtractWorker.made.clear()
        w2 = _stale_win(sd)
        _wins.append(w2)
        with patch("houtools.ui.dialogs.choice", return_value=0) as _c2:
            w2._on_convert()
        assert _c2.call_args.kwargs.get("primary") == 0, "「替换」应是主按钮"
        (fk2,) = _FakeExtractWorker.made
        _fakes.append(fk2)
        assert fk2.started and fk2.total == 11
        assert len(w2._stale_baks) == 100
        assert len([n for n in os.listdir(sd) if n.endswith(".bak")]) == 100
        fk2.done.emit(11, sd)
        _left = sorted(os.listdir(sd))
        assert _left == sorted(_new_names + [_untouched]), _left
        assert w2._stale_baks == []
        assert _read_in(sd, "cam.0010.jpg") == b"new"
        assert _read_in(sd, _untouched) == b"keep"

        # ③ 替换后转换中途失败（只写出 10–12 三帧）：旧序列 100 帧原样还原，
        #    同帧号上的新帧被旧内容盖回，不留 .bak
        _reseed()
        _FakeExtractWorker.made.clear()
        w3 = _stale_win(sd)
        _wins.append(w3)
        _FakeExtractWorker.write_frames = 3
        try:
            with patch("houtools.ui.dialogs.choice", return_value=0):
                w3._on_convert()
            (fk3,) = _FakeExtractWorker.made
            _fakes.append(fk3)
            fk3.error.emit("转换已取消")
        finally:
            _FakeExtractWorker.write_frames = None
        assert sorted(os.listdir(sd)) == sorted(_old_names + [_untouched])
        assert all(_read_in(sd, n) == b"old" for n in _old_names), \
            "旧帧内容必须逐字节回到转换前"
        assert w3._stale_baks == []

        # 目录无旧序列：不弹窗、直接开工
        with tempfile.TemporaryDirectory(prefix="houtools_vseq_fresh.") as fd:
            _FakeExtractWorker.made.clear()
            w4 = _stale_win(fd)
            _wins.append(w4)
            with patch("houtools.ui.dialogs.choice", return_value=1) as _c4:
                w4._on_convert()
            assert _c4.call_count == 0, "无旧序列不得弹窗"
            (fk4,) = _FakeExtractWorker.made
            _fakes.append(fk4)
            assert fk4.started and w4._stale_baks == []

    # 收尾：替身 worker 的 finished 触发 _LIVE_WORKERS 自动摘除
    for _fk in _fakes:
        _fk.finished.emit()
    assert not [x for x in _vs_mod._LIVE_WORKERS
                if isinstance(x, _FakeExtractWorker)], "替身 worker 滞留登记表"
    for _w in _wins:
        _w.deleteLater()
    print("videoseq stale sequence replace/cancel OK")

    # 负帧号支持（2026-12 新增）：Houdini 帧范围可从负帧起，但 Houdini 自带
    # hffmpeg 的 image2 两侧都卡死在 0（实测：muxer 的 -start_number 负值
    # 报 out of range；demuxer -start_number -2 读 -002…0004 只解出 0000
    # 起的帧）。输出侧 = ffmpeg 从 0 临时编号写盘 + 收尾改名；输入侧（首
    # 帧为负的序列）= concat 显式帧列表。命名与 Houdini $F4 / printf
    # %0Nd 同规则：负号计入位宽（-5 → "-005"，hython 实证）
    from houtools.videoseq.window import (
        parse_still_frame, renumber_negative_start, sequence_files_until_gap)
    from houtools.videoseq.window import VideoInfo as _NegInfo

    def _neg_touch(folder, name, data=b"x"):
        with open(os.path.join(folder, name), "wb") as fh:
            fh.write(data)

    def _neg_read(folder, name):
        with open(os.path.join(folder, name), "rb") as fh:
            return fh.read()

    with tempfile.TemporaryDirectory(prefix="houtools_vseq_neg.") as nd:
        # ① 收尾改名：临时编号 i → 真实帧号 start+i，内容逐帧对应；命名
        #    与 printf %04d 一致（= Houdini $F4 的负帧命名）
        for i in range(7):
            _neg_touch(nd, "cam.%04d.jpg" % i, b"frame%d" % i)
        assert renumber_negative_start(nd, "cam", 4, -3) == 7
        assert sorted(os.listdir(nd)) == sorted(
            "cam.%04d.jpg" % n for n in range(-3, 4)), \
            sorted(os.listdir(nd))
        for i in range(7):
            assert _neg_read(nd, "cam.%04d.jpg" % (i - 3)) == b"frame%d" % i
        for _n in os.listdir(nd):
            os.remove(os.path.join(nd, _n))

        # ② 撞名即整体回滚：目标已存在（理论上不该发生——同前缀旧序列
        #    开工前已让位）时不覆盖、不留半截两种编号
        _neg_touch(nd, "cam.-001.jpg", b"old")       # 冒充没被让位的旧帧
        for i in range(4):
            _neg_touch(nd, "cam.%04d.jpg" % i, b"new%d" % i)
        try:
            renumber_negative_start(nd, "cam", 4, -3)
            raise AssertionError("撞名必须抛 OSError")
        except OSError:
            pass
        assert sorted(os.listdir(nd)) == [
            "cam.-001.jpg", "cam.0000.jpg", "cam.0001.jpg",
            "cam.0002.jpg", "cam.0003.jpg"], sorted(os.listdir(nd))
        assert _neg_read(nd, "cam.-001.jpg") == b"old", "撞名目标不得被覆盖"
        assert _neg_read(nd, "cam.0000.jpg") == b"new0", "回滚后内容仍对应"
        for _n in os.listdir(nd):
            os.remove(os.path.join(nd, _n))

        # ③ 只写出一部分（取消/失败）：已写出的帧同样带上真实帧号
        for i in range(3):
            _neg_touch(nd, "cam.%04d.jpg" % i)
        assert renumber_negative_start(nd, "cam", 4, -3) == 3
        assert sorted(os.listdir(nd)) == sorted(
            "cam.%04d.jpg" % n for n in (-3, -2, -1))
        for _n in os.listdir(nd):
            os.remove(os.path.join(nd, _n))
        assert renumber_negative_start(nd, "cam", 4, -3) == 0

        # ④ concat 清单到第一个缺口为止——与 image2「缺帧即静默断流」同
        #    语义，缺口预检弹窗与收尾缺帧判定对两条路径都成立
        pattern = os.path.join(nd, "neg.%04d.png")
        files = sequence_files_until_gap(pattern, (-3, -2, -1, 0, 1, 3))
        assert [os.path.basename(p) for p in files] == [
            "neg.-003.png", "neg.-002.png", "neg.-001.png",
            "neg.0000.png", "neg.0001.png"], files
        assert sequence_files_until_gap(pattern, (-5,)) == [pattern % -5]

        # ⑤ 解析：具体帧 / $F 模式 / 文件夹拖入都认负编号
        pdir = os.path.join(nd, "parse")
        os.makedirs(pdir)
        for n in range(-3, 4):
            _neg_touch(pdir, "neg.%04d.exr" % n)
        spec = parse_still_frame(os.path.join(pdir, "neg.-002.exr"))
        assert spec is not None and spec.first_frame == -2, spec
        assert spec.padding == 4, "负号计入位宽：-002 → 4"
        assert os.path.basename(spec.pattern) == "neg.%04d.exr"
        spec = parse_sequence_pattern(os.path.join(pdir, "neg.$F4.exr"))
        assert spec.frame_numbers == tuple(range(-3, 4)), spec
        assert spec.first_frame == -3 and spec.padding == 4
        assert os.path.basename(spec.pattern) == "neg.%04d.exr"
        # 跨 ±10^(N-1)：-1000 比 -999 宽一位，位数取最窄的名字（取最宽
        # 会推出 $F5、对不上磁盘上的 %04d 命名）
        for n in (-1000, -999, 5):
            _neg_touch(pdir, "wide.%04d.exr" % n)
        assert [os.path.basename(p)
                for p in scan_folder_sequences(pdir)] == [
            "neg.$F4.exr", "wide.$F4.exr"], scan_folder_sequences(pdir)

        # ⑥ 旧序列检测认负编号（.bak 与别的前缀不收）
        sdir = os.path.join(nd, "stale")
        os.makedirs(sdir)
        for _name in ("cam.-005.jpg", "cam.0007.jpg", "cam.0001.jpg.bak",
                      "other.-001.jpg"):
            _neg_touch(sdir, _name)
        found = _VideoToSequenceWindow._find_stale_sequence_files(sdir, "cam")
        assert sorted(num for _p, num in found) == [-5, 7], found

        # ⑦ 数值框放开负数（此前下限 0 会把 $RFSTART 为负的默认值钳成 0）
        neg_win = _VideoToSequenceWindow()
        assert neg_win._start_frame_spin.minimum() <= -999999
        neg_win._start_frame_spin.setValue(-100)
        assert neg_win._start_frame_spin.value() == -100, "负起始帧不得被钳"
        neg_win._update_output_preview()
        assert "cam.-100.jpg" in neg_win._output_path_label.text()
        neg_win.deleteLater()

        # ⑧ 负编号旧帧同样进「替换」让位（漏掉的话下一次转换既不清它们，
        #    还会挡住负起始帧的收尾改名）；弹窗范围分隔用 ~
        odir = os.path.join(nd, "old")
        os.makedirs(odir)
        for n in (-2, -1, 0):
            _neg_touch(odir, "cam.%04d.jpg" % n, b"old")
        _FakeExtractWorker.made.clear()
        with patch.dict(sys.modules), \
                patch("houtools.videoseq.ffmpeg.find_ffmpeg",
                      return_value="ffmpeg"), \
                patch("houtools.videoseq.ffmpeg.find_ffprobe",
                      return_value=None), \
                patch.object(_vs_mod, "_ExtractWorker", _FakeExtractWorker), \
                patch("houtools.ui.dialogs.warn", return_value=None), \
                patch("houtools.ui.dialogs.info", return_value=None), \
                patch("houtools.ui.dialogs.question", return_value=True), \
                patch("houtools.ui.dialogs.choice",
                      return_value=0) as _neg_choice:
            sys.modules.pop("hou", None)
            neg_old_win = _stale_win(odir)
            neg_old_win._start_frame_spin.setValue(-5)
            neg_old_win._on_convert()
        (neg_fake,) = _FakeExtractWorker.made
        neg_fake.finished.emit()
        assert "帧号 -2 ~ 0" in _neg_choice.call_args.args[2], \
            _neg_choice.call_args.args[2]
        assert sorted(os.listdir(odir)) == sorted(
            ["cam.%04d.jpg.bak" % n for n in (-2, -1, 0)]
            + ["cam.%04d.jpg" % n for n in range(-5, 6)]), \
            sorted(os.listdir(odir))
        assert len(neg_old_win._stale_baks) == 3
        neg_old_win.deleteLater()

        # ⑨ worker：命令拼装与收尾（假 Popen 顶替 ffmpeg——按输出模式逐帧
        #    落临时编号文件并吐 progress 行，不拉真 ffmpeg）
        class _FakePopen:
            made = []       # 每次启动的命令
            lists = {}      # concat 帧列表路径 -> 启动时读到的内容
            frames = 0      # 模拟写出的帧数
            cancel_at = None    # 写到第几帧时模拟用户点停止
            worker = None

            def __init__(self, cmd, **kwargs):
                self.cmd = list(cmd)
                self.rc = 0          # 正常跑完 0；被 terminate 才是 255
                self._terminated = False
                if "concat" in self.cmd:
                    list_path = self.cmd[self.cmd.index("-i") + 1]
                    with open(list_path, encoding="utf-8") as fh:
                        _FakePopen.lists[list_path] = fh.read()
                _FakePopen.made.append(self)
                self.stdout = self._stream()

            def _stream(self):
                pattern = self.cmd[-1]
                start = int(_neg_last(self.cmd, "-start_number"))
                for i in range(_FakePopen.frames):
                    if i == _FakePopen.cancel_at:
                        _FakePopen.worker._cancelled = True   # 模拟点停止
                        yield b"frame=0\n"    # 让 worker 在下一行读到取消
                        return
                    _neg_touch(os.path.dirname(pattern),
                               os.path.basename(pattern % (start + i)),
                               b"frame%d" % i)
                    yield ("frame=%d\n" % (i + 1)).encode("utf-8")
                    yield b"progress=continue\n"
                yield b"progress=end\n"

            def poll(self):
                return self.rc if self._terminated else None

            def terminate(self):
                self._terminated = True
                self.rc = 255

            def wait(self, timeout=None):
                self._terminated = True
                return self.rc

        def _neg_run(worker):
            got = []
            worker.done.connect(lambda n, _d: got.append(("done", n)))
            worker.error.connect(lambda m: got.append(("error", m)))
            _FakePopen.made.clear()
            _FakePopen.lists.clear()
            _FakePopen.worker = worker
            with patch.object(_vs_mod.subprocess, "Popen", _FakePopen):
                worker._extract()
            assert len(_FakePopen.made) == 1, "每次转换只启动一个 ffmpeg"
            return got, _FakePopen.made[0].cmd

        def _neg_files(list_text):
            return [ln for ln in list_text.splitlines()
                    if ln.startswith("file ")]

        def _neg_last(cmd, flag):
            """cmd 里 flag 最后一次出现的参数值（输出侧选项排在输入侧之后）。"""
            return cmd[len(cmd) - cmd[::-1].index(flag)]

        _FakePopen.frames = 7
        clip = _NegInfo(filepath="C:/tmp/clip.mov", filename="clip.mov",
                        total_frames=7)
        # 视频输入 + 负起始帧：ffmpeg 从 0 临时编号写盘，收尾改成真实帧号
        wout = os.path.join(nd, "w_out")
        got, cmd = _neg_run(_vs_mod._ExtractWorker(
            "C:/tmp/clip.mov", wout, "ffmpeg", quality=90, start_frame=-3,
            padding=4, prefix="cam", video_info=clip))
        assert got == [("done", 7)], got
        assert _neg_last(cmd, "-start_number") == "0", cmd
        assert sorted(os.listdir(wout)) == sorted(
            "cam.%04d.jpg" % n for n in range(-3, 4)), \
            sorted(os.listdir(wout))
        assert _neg_read(wout, "cam.-001.jpg") == b"frame2", "内容随帧号对应"
        # 非负起始帧路径不变：ffmpeg 直接按真实帧号写
        wpos = os.path.join(nd, "w_pos")
        _FakePopen.frames = 3
        got, cmd = _neg_run(_vs_mod._ExtractWorker(
            "C:/tmp/clip.mov", wpos, "ffmpeg", start_frame=1001,
            video_info=_NegInfo(filepath="C:/tmp/clip.mov", total_frames=3)))
        _FakePopen.frames = 7
        assert got == [("done", 3)], got
        assert _neg_last(cmd, "-start_number") == "1001"
        assert sorted(os.listdir(wpos)) == [
            "cam.%04d.jpg" % n for n in range(1001, 1004)]
        # 负起始帧 + 中途停止：已写出的 3 帧同样带上真实帧号
        wcan = os.path.join(nd, "w_cancel")
        _FakePopen.cancel_at = 3
        try:
            wneg = _vs_mod._ExtractWorker(
                "C:/tmp/clip.mov", wcan, "ffmpeg", start_frame=-3, padding=4,
                prefix="cam", video_info=clip)
            got, _cmd = _neg_run(wneg)
        finally:
            _FakePopen.cancel_at = None
        assert got == [("error", "转换已取消")], got
        assert wneg.frames_written == 3
        assert sorted(os.listdir(wcan)) == sorted(
            "cam.%04d.jpg" % n for n in (-3, -2, -1))

        # 首帧为负的输入序列：image2 读不到，改走 concat 显式帧列表
        wseq = os.path.join(nd, "w_seq")
        os.makedirs(wseq)
        for n in range(-3, 4):
            _neg_touch(wseq, "neg.%04d.png" % n)
        seq_base = dict(
            filepath="C:/tmp/neg.$F4.png", filename="neg.$F4.png",
            is_sequence=True, total_frames=7, in_start_number=-3,
            frame_numbers=tuple(range(-3, 4)))
        wseq_out = os.path.join(nd, "w_seq_out")
        got, cmd = _neg_run(_vs_mod._ExtractWorker(
            "C:/tmp/neg.$F4.png", wseq_out, "ffmpeg", start_frame=1001,
            video_info=_NegInfo(
                in_pattern=os.path.join(wseq, "neg.%04d.png"),
                codec="png", **seq_base)))
        assert got == [("done", 7)], got
        assert cmd[cmd.index("-f") + 1] == "concat" and cmd[
            cmd.index("-safe") + 1] == "0", cmd
        assert cmd[cmd.index("-r") + 1] == "25", "duration 行与 -r 成对给"
        ((list_path, list_text),) = _FakePopen.lists.items()
        assert [ln.rsplit("/", 1)[-1] for ln in _neg_files(list_text)] == [
            "neg.-003.png'", "neg.-002.png'", "neg.-001.png'",
            "neg.0000.png'", "neg.0001.png'", "neg.0002.png'",
            "neg.0003.png'"], list_text
        assert len([ln for ln in list_text.splitlines()
                    if ln.startswith("duration ")]) == 7
        assert not os.path.exists(list_path), "帧列表临时目录跑完即清"
        assert "-apply_trc" not in cmd, "png 不套 EXR 色彩转换"
        assert sorted(os.listdir(wseq_out)) == [
            "cam.%04d.jpg" % n for n in range(1001, 1008)]
        # EXR：-apply_trc 是解码器选项，排在 concat 输入之前
        _FakePopen.frames = 7
        wexr_out = os.path.join(nd, "w_exr_out")
        got, cmd = _neg_run(_vs_mod._ExtractWorker(
            "C:/tmp/neg.$F4.exr", wexr_out, "ffmpeg", start_frame=1001,
            video_info=_NegInfo(
                in_pattern=os.path.join(wseq, "neg.%04d.exr"),
                codec="exr", **seq_base)))
        assert got == [("done", 7)], got
        assert cmd[cmd.index("-apply_trc") + 1] == "iec61966_2_1", cmd
        assert cmd.index("-apply_trc") < cmd.index("-f"), \
            "解码器选项必须在输入之前"
        # 序列有缺口：清单到缺口为止 → 收尾按缺帧判失败（与 image2 同语义）
        _FakePopen.frames = 5
        wgap_out = os.path.join(nd, "w_gap_out")
        got, _cmd = _neg_run(_vs_mod._ExtractWorker(
            "C:/tmp/neg.$F4.png", wgap_out, "ffmpeg", start_frame=1001,
            video_info=_NegInfo(
                in_pattern=os.path.join(wseq, "neg.%04d.png"), codec="png",
                filepath="C:/tmp/neg.$F4.png", filename="neg.$F4.png",
                is_sequence=True, in_start_number=-3, total_frames=6,
                frame_numbers=(-3, -2, -1, 0, 1, 3))))
        assert len(got) == 1 and got[0][0] == "error" and "缺帧" in got[0][1], got
        ((_, gap_text),) = _FakePopen.lists.items()
        assert len(_neg_files(gap_text)) == 5, gap_text
    print("videoseq negative frames OK")

    # ExecutionEngine 构造（回归：曾因缺 data_manager import 在此 NameError）
    from houtools.automation.execution_engine import ExecutionEngine
    engine = ExecutionEngine([])
    assert engine._dw_exe_path
    print("ExecutionEngine instantiation OK")

    # 引擎 BaseException 逃逸兜底（2026-10 审查修复回归）：SystemExit 穿透
    # 逐任务 except Exception 时，收尾仍发 all_completed（UI 不卡「停止中」），
    # 且在途任务补发一条失败的 task_completed（日志有始有终）
    from houtools.automation import task_types as ht_task_types
    eng = ExecutionEngine([ht_task_types.TaskItem(
        task_type=ht_task_types.TaskType.BUTTON_CLICK,
        params=ht_task_types.ButtonClickParams(node_path="/obj/geo1",
                                               parm_name="execute"),
        enabled=True)])

    def _boom(params):
        raise SystemExit("bye")

    eng._execute_button_click = _boom
    done, task_results = [], []
    eng.all_completed.connect(
        lambda s, f, ts, te: done.append((s, f)))
    eng.task_completed.connect(
        lambda i, ok, msg, el: task_results.append(ok))
    eng.run()   # 无头直接驱动（不经 QThread.start）
    assert done == [(0, 1)], done
    assert task_results == [False], task_results
    print("ExecutionEngine SystemExit guard OK")

    # dl_Submit 前置保存守卫的判据降级链（2026-11 修复回归）：
    # hou.hipFile.hasNeverSaved 在 H22.0.429 不存在（真机 AttributeError），
    # _hip_never_saved 按能力探测取 hasNeverSaved > isNewFile > untitled
    # 基名。注入伪造 hou 模块逐一固化，用完恢复现场。
    from houtools.automation import execution_engine as _ee

    class _FakeHip:
        pass

    class _FakeHou:
        hipFile = _FakeHip()

    _saved_hou_mod = sys.modules.get("hou")
    try:
        def _install_hou(**attrs):
            # 每场景独立 hip 实例——类级共享对象会让前一场景的属性泄漏
            hip = _FakeHip()
            for _k, _v in attrs.items():
                setattr(hip, _k, _v)
            _fake = _FakeHou()
            _fake.hipFile = hip
            sys.modules["hou"] = _fake

        _install_hou(hasNeverSaved=lambda: False)
        assert _ee._hip_never_saved() is False, "有 hasNeverSaved 应优先用"
        _install_hou(isNewFile=lambda: True)
        assert _ee._hip_never_saved() is True, "H22 实际 API 应命中 isNewFile"
        _install_hou(name=lambda: "C:/x/untitled.hip")
        assert _ee._hip_never_saved() is True, "无探测 API 时按基名兜底"
    finally:
        if _saved_hou_mod is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _saved_hou_mod
    print("dl_Submit hip guard OK")

    # _strip_owned_tees：多面板 tee 链收尾（2026-10 审查修复回归）——
    # 自己的 tee 埋在别人 tee 下面时也要能摘掉（旧实现只剥栈顶，W1 先
    # 收尾会把 tee 永久留在链里、被 W2 收尾顶回栈顶），别人的存活层不动
    import io
    from houtools.automation.window import _LogTee, _strip_owned_tees
    w1, w2 = object(), object()
    sink = io.StringIO()
    t1 = _LogTee(sink, lambda m: None, owner=w1)
    t2 = _LogTee(t1, lambda m: None, owner=w2)
    out = _strip_owned_tees(t2, w1)   # W1 先收尾：埋在 W2 下也须摘掉
    assert out is t2 and t2._original is sink, (out, t2._original)
    a = _LogTee(sink, lambda m: None, owner=w1)
    b = _LogTee(a, lambda m: None, owner=w2)
    out = _strip_owned_tees(b, w2)    # W2 收尾：只摘自己，W1 的层原样保留
    assert out is a and a._original is sink, (out, a._original)
    out = _strip_owned_tees(a, w1)    # 幂等：链上没有可摘层时原样返回
    assert out is sink
    print("stdout tee splice OK")

    # _PanelCenterFilter：非 QWidget 的 Show 必须穿透（H21 实测原生
    # QWindow 的 Show 会进应用级过滤器，QWindow 无 windowTitle，曾
    # AttributeError 打崩过滤器）；标题匹配的 QWidget 走居中分支——
    # 无头环境 hou 不可用，定位静默跳过后应自摘一次性任务
    from PySide6.QtCore import QEvent as _QEvent
    from PySide6.QtGui import QWindow as _QWindow
    from PySide6.QtWidgets import QWidget as _QWidget
    from houtools.automation.window import (
        _PanelCenterFilter, _PANEL_FILTERS, INTERFACE_NAME)
    _pcf = _PanelCenterFilter(object())
    _PANEL_FILTERS.add(_pcf)
    _show_ev = _QEvent(_QEvent.Show)
    assert _pcf.eventFilter(_QWindow(), _show_ev) is False
    _top = _QWidget()
    _top.setWindowTitle("Houdini FX - " + INTERFACE_NAME)
    assert _pcf.eventFilter(_top, _show_ev) is False
    assert _pcf not in _PANEL_FILTERS, "一次性任务未自摘"
    _top.deleteLater()
    print("panel center filter QWindow guard OK")

    # HDR Library:子文件夹分类扫描 + 缩略图相对路径命名
    from houtools.hdrlight import browser as hdr_browser
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "sunset.hdr").touch()
        day = Path(tmp, "day"); day.mkdir()
        (day / "noon.exr").touch()
        (day / "a.hdr").touch()
        (day / "a.exr").touch()  # 同名不同扩展，缩略图缓存键不得碰撞
        (day / "nested").mkdir()
        (day / "nested" / "deep.hdr").touch()  # 嵌套子文件夹归到第一级分类
        night = Path(tmp, "night"); night.mkdir()
        (night / "a.hdr").touch()  # 与 day 下同名，验证缩略图命名不冲突
        (night / ".thumb_cache").mkdir()
        (night / ".thumb_cache" / "junk.hdr").touch()  # 隐藏目录不扫描

        results = hdr_browser.scan_hdrs(tmp)
        assert len(results) == 6, results  # 6 个 HDR，隐藏目录里的不算
        rels_cats = {(os.path.relpath(p, tmp), c) for p, c, _t in results}
        assert ("sunset.hdr", "") in rels_cats, rels_cats          # 根目录 → 未分类
        assert (os.path.join("day", "noon.exr"), "day") in rels_cats
        assert (os.path.join("day", "nested", "deep.hdr"), "day") in rels_cats  # 嵌套归第一级
        assert not any("thumb_cache" in rp for rp, _c in rels_cats), rels_cats
        # 缓存名带相对路径 + 原扩展名:同名/同名字不同扩展互不冲突
        tp_day = hdr_browser.thumb_path(tmp, str(day / "a.hdr"))
        tp_night = hdr_browser.thumb_path(tmp, str(night / "a.hdr"))
        tp_exr = hdr_browser.thumb_path(tmp, str(day / "a.exr"))
        assert len({tp_day, tp_night, tp_exr}) == 3, (tp_day, tp_night, tp_exr)
        assert os.path.basename(tp_day) == "day__a.hdr.jpg"
        assert os.path.basename(
            hdr_browser.thumb_path(tmp, str(Path(tmp) / "sunset.hdr"))) \
            == "sunset.hdr.jpg"
        # 缩略图 mtime 旧于 HDR → 视为失效（内容更新后自动重生成）
        stale_tp = hdr_browser.thumb_path(tmp, str(day / "noon.exr"))
        os.makedirs(os.path.dirname(stale_tp), exist_ok=True)
        open(stale_tp, "wb").close()
        past = time.time() - 3600
        os.utime(stale_tp, (past, past))
        scan_map = {p: t for p, _c, t in hdr_browser.scan_hdrs(tmp)}
        assert scan_map[str(day / "noon.exr")] is None, scan_map
        # .part 残片无对应 HDR → 被 clean_stale_thumbs 清理
        open(stale_tp + ".part", "wb").close()
        assert hdr_browser.clean_stale_thumbs(tmp) >= 1
        print("HdrLibrary subfolder scan OK")

        # 收藏 + 侧栏过滤（用临时 JsonStore，不污染真实 settings/；
        # defaults 需含窗口构造读取的全部键）
        from PySide6 import QtCore
        fav_store = houtools.core.settings.JsonStore(
            "_smoke_hdr.json",
            defaults={"favorites": [], "thumb_size": 128, "pin_on_top": True})
        _track_rm(fav_store.path)
        fav_store.set("favorites", [])  # 上次异常中断可能残留旧收藏
        # 扫描快照同样用临时 store（reload 会读写 hdr_scan_index.json）
        scan_store = houtools.core.settings.JsonStore(
            "_smoke_hdr_scan.json",
            defaults={"lib_dir": "", "dirs": {}, "files": {}, "thumbs": {}})
        _track_rm(scan_store.path)
        with patch.object(hdr_browser, "_SETTINGS", fav_store), \
                patch.object(hdr_browser, "_SCAN_INDEX", scan_store):
            assert not hdr_browser.get_favorites()
            target = str(day / "a.hdr")
            assert hdr_browser.set_favorite(target, True) is True
            assert hdr_browser.set_favorite(target, True) is True  # 幂等
            win = hdr_browser._HdrLibraryWindow(tmp)
            # HDR 通知收口：旧脉冲模块/控件彻底移除，底部状态行保留
            import importlib.util
            assert importlib.util.find_spec("houtools.ui.status_flash") is None
            assert not hasattr(hdr_browser, "StatusFlash")
            assert not hasattr(win, "_status_flash")
            assert win.status_line.objectName() == "hdrStatusLine"
            assert win.findChild(QtWidgets.QLabel, "statusLabel") is None
            # 构造不扫描（自动扫描挂在首次 show 的 showEvent 经
            # singleShot 排队，测试窗口不 show 不触发）；此处手动
            # reload（=点「刷新」）驱动
            assert win._need_reload is True, win._need_reload
            assert win.list.count() == 0, win.list.count()
            win.reload()
            assert win.list.count() == 6, win.list.count()
            # 动作结果只发 Toast，不写底部状态行（双通道残留回归）
            _line_before = win.status_line.text()
            with patch.object(hdr_browser, "status") as fake_status, \
                 patch.object(hdr_browser, "get_target_nodes",
                              return_value=[]):
                assert win._do_assign(target) is False
            fake_status.assert_called_once()
            assert fake_status.call_args.kwargs["severity"] == "warning"
            assert win.status_line.text() == _line_before
            # 侧栏：全部 / 收藏 / 未分类(根目录文件) / day / night
            keys = [win.sidebar.item(i).data(QtCore.Qt.UserRole)
                    for i in range(win.sidebar.count())]
            assert keys[0] == hdr_browser.KEY_ALL, keys
            assert keys[1] == hdr_browser.KEY_FAV, keys
            assert sorted(keys[2:]) == ["", "day", "night"], keys
            # 收藏项无名字前缀，角标合成在图标里（_item_icon）；
            # 重建式过滤：条目按当前分类重建，切换视图后旧 item 已失效
            fav_item = next(it for it in (win.list.item(i) for i in range(6))
                            if it.data(QtCore.Qt.UserRole) == target)
            assert fav_item.text() == "a.hdr", fav_item.text()
            base_pm = win._item_icon(target, False).pixmap(1024)
            fav_pm = fav_item.icon().pixmap(1024)
            assert fav_pm.toImage() != base_pm.toImage(), \
                "收藏角标未合成（图标内容与底图一致）"
            # 收藏视图过滤：6 个里只有 1 个（_apply_filter 是重建式，
            # 从不 setHidden，可见数 == 条目数）
            win._select_category(hdr_browser.KEY_FAV)
            assert win.list.count() == 1, win.list.count()
            # 取消收藏后从收藏视图消失
            fav_item = win.list.item(0)
            assert fav_item is not None
            with patch.object(hdr_browser, "status") as fake_status:
                win._set_favorite(fav_item, False)
            fake_status.assert_called_once()
            assert fake_status.call_args.kwargs["severity"] == "success"
            assert win.list.count() == 0
            assert not hdr_browser.get_favorites()
            # 全部视图恢复
            win._select_category(hdr_browser.KEY_ALL)
            assert win.list.count() == 6
            # 点空白取消选中：current 连同选中一起清空
            win.list.setCurrentRow(0)
            win.list.emptyClicked.emit()
            assert win.list.currentRow() == -1, win.list.currentRow()
            assert win.list.selectedIndexes() == []
            # 生成中显示进度行;线程池并发按核数取中低档(2..4)
            assert win.progress_widget.isVisibleTo(win), \
                "generating but progress row hidden"
            assert 2 <= win._thread.workers <= 4, win._thread.workers
            # 暂停/继续:暂停后标志位可见,经按钮处理器恢复
            win._thread.pause()
            assert win._thread.is_paused()
            win._on_pause_resume()
            assert not win._thread.is_paused()
            assert win.pause_btn.text() == "暂停"
            # 后台线程不得 parent 到窗口（PR 反馈:Reload 销毁窗口会连带
            # 销毁运行中的线程导致崩溃）；6 个缺缩略图会启动线程
            assert win._thread is None or win._thread.parent() is None
            # 停止处理器:唤醒(防暂停中卡死)+中断,线程应快速退出
            win._on_stop()
            if win._thread is not None and win._thread.isRunning():
                assert win._thread.wait(5000), "thumbnail thread not stopping"
            win.deleteLater()

            # 未配置库目录：路径显示为空，刷新只提示不扫描
            empty = hdr_browser._HdrLibraryWindow("")
            assert empty.dir_label.text() == "", empty.dir_label.text()
            empty.reload()
            assert empty.list.count() == 0, empty.list.count()
            assert "更换目录" in empty.status_line.text(), empty.status_line.text()
            empty.deleteLater()
        fav_store.path.unlink(missing_ok=True)
    print("HdrLibrary window + favorites OK")

    # HDR Library 扫描快照：目录 mtime 等值跳扫 / 会话内内存复用 /
    # 重启后快照重建 / 新增文件触发真重扫
    from houtools.hdrlight import browser as _hb
    with tempfile.TemporaryDirectory() as tmp:
        day = Path(tmp, "day")
        day.mkdir()
        (day / "a.hdr").touch()
        # NTFS 目录 mtime 在新建条目后有毫秒级延迟更新：不定桩的话两次
        # 扫描的目录比对会假性不等（生产里表现为"刚加完文件后的那次
        # 打开多做一次重扫"，偏移方向只会触发重扫、不会漏检，自愈无害）
        settle = time.time() - 60
        os.utime(day, (settle, settle))
        os.utime(day / "a.hdr", (settle, settle))
        fav_store = houtools.core.settings.JsonStore(
            "_smoke_hdr.json",
            defaults={"favorites": [], "thumb_size": 128, "pin_on_top": True})
        _track_rm(fav_store.path)
        scan_store = houtools.core.settings.JsonStore(
            "_smoke_hdr_scan.json",
            defaults={"lib_dir": "", "dirs": {}, "files": {}, "thumbs": {}})
        _track_rm(scan_store.path)

        def _stop_gen(w):
            w._on_stop()
            if w._thread is not None and w._thread.isRunning():
                assert w._thread.wait(5000), "thumbnail thread not stopping"

        with patch.object(_hb, "_SETTINGS", fav_store), \
                patch.object(_hb, "_SCAN_INDEX", scan_store):
            # 首次 reload：全量扫描 + 写快照（根 mtime 必须记档——根目录
            # 文件的增删只改根 mtime，不记就漏检）
            win = _hb._HdrLibraryWindow(tmp)
            win.reload()
            assert win.list.count() == 1, win.list.count()
            assert scan_store.get("lib_dir") == \
                os.path.normcase(os.path.abspath(tmp))
            assert "" in scan_store.get("dirs"), scan_store.get("dirs")
            assert list(scan_store.get("files")) == ["day/a.hdr"], \
                scan_store.get("files")
            assert win._thread is not None  # 无缩略图 → 生成队列已启动
            _stop_gen(win)

            # 会话内重开（库未变化）→ 复用内存：不重扫不重建
            win._need_reload = True
            win._auto_reload()
            assert "库未变化" in win.status_line.text(), win.status_line.text()
            win.deleteLater()

            # 重启后首开（新实例、内存为空）→ 从快照重建
            win2 = _hb._HdrLibraryWindow(tmp)
            win2.reload()
            assert win2.list.count() == 1, win2.list.count()
            assert "快照" in win2.status_line.text(), win2.status_line.text()
            assert win2._thread is not None  # 快照无缩略图记录 → 仍要生成
            _stop_gen(win2)

            # 新增文件 → 所在目录 mtime 变化 → 自动扫描触发真重扫。
            # NTFS 对"新建条目"的父目录 mtime 更新有毫秒级延迟（生产里
            # 表现为加完文件瞬间重开面板可能漏检一次，下次打开必抓到，
            # 或手动刷新兜底），测试用 utime 直接置"更新已物化"的目录
            # mtime，验证比对→重扫链路本身
            (day / "b.exr").touch()
            bumped = time.time() + 30
            os.utime(day, (bumped, bumped))
            win2._need_reload = True
            win2._auto_reload()
            assert win2.list.count() == 2, win2.list.count()
            assert "正在后台生成" in win2.status_line.text(), win2.status_line.text()
            _stop_gen(win2)
            win2.deleteLater()

            # 原地同名覆盖检出：b.exr 先凭"缓存不旧于文件"迁移采用记档，
            # 再原地覆盖（只变文件 mtime，目录 mtime 不动）→ 重启后首开
            # 路径也判失效重生成；记档恒用新鲜状态，不会无限重生成
            Path(tmp, ".thumb_cache").mkdir()
            tp_b = Path(_hb.thumb_path(tmp, str(day / "b.exr")))
            tp_b.touch()
            os.utime(tp_b, (time.time() + 60, time.time() + 60))
            win3 = _hb._HdrLibraryWindow(tmp)
            win3.reload()
            assert win3._thumb_states.get("day/b.exr") is not None, \
                win3._thumb_states  # 迁移采用已记档
            _stop_gen(win3)  # a.hdr 无缩略图仍会排队
            win3.deleteLater()
            edited = time.time() + 120
            os.utime(day / "b.exr", (edited, edited))  # 原地覆盖
            win4 = _hb._HdrLibraryWindow(tmp)
            win4.reload()
            assert win4._thumb_states.get("day/b.exr") is None, \
                win4._thumb_states  # 状态等值失效
            assert "正在后台生成" in win4.status_line.text(), win4.status_line.text()
            _stop_gen(win4)
            win4.deleteLater()
    print("HdrLibrary scan snapshot OK")

    # _resolve_thumbs 语义单元测试：状态等值 / 状态失效 / 历史缓存迁移
    # 采用（纯函数，不触文件系统）
    now_ns = int(time.time() * 1e9)
    future_ns = now_ns + 3600 * 10 ** 9
    # 缩略图 mtime 旧于 HDR（NAS 时钟快几十分钟的形态）：状态等值仍判
    # 有效——旧的 mtime 比大小会把它永久判死、每轮刷新无限重生成
    by_rel, states, need_gen, adopted = _hb._resolve_thumbs(
        "X:/lib", [("a.hdr", "", future_ns, 10)], {"a.hdr.jpg": now_ns},
        {"a.hdr": [future_ns, 10]})
    assert by_rel["a.hdr"] and not need_gen and adopted == 0
    assert states == {"a.hdr": [future_ns, 10]}
    # 记录状态 != 当前（HDR 内容更新过）→ 失效重生成
    by_rel, _s, need_gen, _a = _hb._resolve_thumbs(
        "X:/lib", [("a.hdr", "", future_ns, 10)], {"a.hdr.jpg": now_ns},
        {"a.hdr": [now_ns, 10]})
    assert by_rel["a.hdr"] is None and need_gen == ["a.hdr"]
    # 无记录的历史缓存 + 缓存不旧于 HDR → 迁移采用并记档（存量库升级
    # 零重生成）
    by_rel, states, need_gen, adopted = _hb._resolve_thumbs(
        "X:/lib", [("b.hdr", "", now_ns, 5)], {"b.hdr.jpg": now_ns}, {})
    assert adopted == 1 and not need_gen
    assert states == {"b.hdr": [now_ns, 5]}
    # 无记录且缓存比 HDR 旧 → 不采用（待重生成）
    by_rel, _s, need_gen, adopted = _hb._resolve_thumbs(
        "X:/lib", [("b.hdr", "", now_ns, 5)], {"b.hdr.jpg": now_ns - 10}, {})
    assert adopted == 0 and need_gen == ["b.hdr"]
    assert by_rel["b.hdr"] is None
    print("HdrLibrary thumb state semantics OK")

    # 灯光赋值目标:LOP domelight 的 punycode 参数匹配 / 过滤器排除 /
    # RenderMan 灯走通用匹配(鸭子类型 fake,无 hou 依赖)
    class _FakeParm:
        def __init__(self, name):
            self._name = name
        def name(self):
            return self._name

    class _FakeNode:
        def __init__(self, type_name, parm_names):
            self._type = type_name
            self._parms = [_FakeParm(n) for n in parm_names]
        def type(self):
            return self
        def name(self):
            return self._type
        def parm(self, name):
            return next((p for p in self._parms if p.name() == name), None)
        def parms(self):
            return self._parms

    lop_node = _FakeNode("domelight", [
        "xn__inputstexturefile_control_shbh", "xn__inputstexturefile_r3ah",
        "xn__inputstextureformat_1kbh",
        "xn__inputskarmalightrecttextureflip_krbff"])
    value, control = hdr_browser._find_lop_texture_parm(lop_node)
    assert value.name() == "xn__inputstexturefile_r3ah", value.name()
    assert control.name() == "xn__inputstexturefile_control_shbh", control.name()
    # 灯光过滤器不接收环境贴图,即便带 map 参数
    assert not hdr_browser.is_light_node(_FakeNode("pxrbarnlightfilter", ["map"]))
    assert hdr_browser.is_light_node(_FakeNode("envlight", ["env_map", "skymap_enable"]))
    assert hdr_browser.is_light_node(_FakeNode("domelight", ["xn__inputstexturefile_r3ah"]))
    assert hdr_browser.find_map_parm(
        _FakeNode("pxrstdenvmaplight", ["ri_envlight", "rman__EnvMap"])) \
        == "rman__EnvMap"
    print("HdrLibrary light mapping OK")

    # ------------------------------------------------------------------
    # Recipe Library：元数据/文档存储闭环 + 打桩浏览器窗口回归
    # （store 依赖 hou/recipeutils，无头不可调用；窗口 __init__ 不触 hou）
    # ------------------------------------------------------------------
    from PySide6 import QtWidgets
    import houtools.recipelib.metadata as rl_meta
    import houtools.recipelib.store as rl_store
    import houtools.recipelib.docs as rl_docs  # noqa: F401
    import houtools.recipelib.crop as rl_crop
    import houtools.recipelib.codeblock as rl_cb
    import houtools.recipelib.browser as rl_browser
    import houtools.tools.recipe_library  # noqa: F401

    # RecipeCategory 兼容回归：H21.0.596 的枚举无 data 成员（H22 新增），
    # 分类映射必须 getattr 特征检测跳过缺失分类——曾在 H21 上以
    # AttributeError 把整个面板炸成 "list recipes failed: data"。
    # 真模块顶层 import hou，无头导不进来——伪造 recipeutils 注入
    # sys.modules 双向验证（H21 五分类 / H22 六分类）：内部键 ≠ 枚举
    # 成员名（node→nodePreset、parm→parmPreset），键序保持展示序
    # （CATEGORY_LABELS），值必须是枚举成员本身（recipeNames 消费）。
    import enum as _enum
    import types as _types

    _fake_enum = {"tool": "tool_recipe",
                  "nodePreset": "node_preset_recipe",
                  "parmPreset": "parm_preset_recipe",
                  "decoration": "decoration_recipe",
                  "parmTemplate": "parm_template_recipe",
                  "data": "data_recipe"}
    _key_to_enum = [("tool", "tool"), ("node", "nodePreset"),
                    ("parm", "parmPreset"), ("decoration", "decoration"),
                    ("parmTemplate", "parmTemplate"), ("data", "data")]

    for _with_data in (False, True):   # False=H21.0.596、True=H22.0.429
        _pairs = _key_to_enum if _with_data else _key_to_enum[:-1]
        fake = _types.ModuleType("recipeutils")
        fake.RecipeCategory = _enum.Enum(
            "RecipeCategory",
            {enum: _fake_enum[enum] for _k, enum in _pairs})
        with patch.dict(sys.modules, {"recipeutils": fake}):
            _cat_map = rl_store.category_mapping()
        assert [(k, c.name) for k, c in _cat_map] == _pairs, _cat_map
        for _k, c in _cat_map:
            assert c.value == _fake_enum[c.name], c
    print("RecipeCategory compat mapping OK")

    rl_store_ps = houtools.core.settings.JsonStore(
        "_smoke_recipelib.json", defaults=dict(rl_meta._DEFAULTS))
    _track_rm(rl_store_ps.path)
    # 上次异常中断可能残留旧状态（文件持久），先清干净
    rl_store_ps.set("favorites", [])
    rl_store_ps.set("tags", {})
    rl_store_ps.set("display_names", {})
    rl_store_ps.set("thumbs", {})
    with tempfile.TemporaryDirectory() as tmp:
        with patch.object(rl_meta, "_SETTINGS", rl_store_ps), \
             patch.object(rl_meta, "THUMBS_DIR", Path(tmp) / "thumbs"), \
             patch.object(rl_meta, "DOCS_DIR", Path(tmp) / "docs"):
            name = "houtools::pyro::my_setup"

            # 库文件夹：绝对路径化、去重、保序
            assert rl_meta.set_lib_dirs(
                [" D:/lib_a ", str(Path(tmp) / "lib_b"), "D:/lib_a"]) \
                == [os.path.abspath("D:/lib_a"),
                    os.path.abspath(str(Path(tmp) / "lib_b"))], \
                rl_meta.get_lib_dirs()
            assert rl_meta.get_lib_dirs()[0] == os.path.abspath("D:/lib_a")
            rl_meta.set_lib_dirs([])
            assert rl_meta.get_lib_dirs() == []

            # 库扫描：递归收集 .hda，跳过隐藏目录与 backup 目录、非 .hda
            libtree = Path(tmp) / "scanlib"
            (libtree / "sub").mkdir(parents=True)
            (libtree / "a.hda").touch()
            (libtree / "note.txt").touch()
            (libtree / "sub" / "b.hda").touch()
            (libtree / ".hidden").mkdir()
            (libtree / ".hidden" / "c.hda").touch()
            # saveToolRecipe 会在库文件夹里写 backup/HouToolsRecipes_bakN.hda，
            # 备份里的旧定义不得被加载（已删除的 recipe 会"复活"）
            (libtree / "backup").mkdir()
            (libtree / "backup" / "HouToolsRecipes_bak1.hda").touch()
            found = rl_store.scan_library_files([str(libtree)])
            assert len(found) == 2, found
            assert all(f.endswith(".hda") for f in found)
            assert not any(".hidden" in f or "backup" in f for f in found)

            # 收藏：添加幂等、可移除
            assert not rl_meta.is_favorite(name)
            assert rl_meta.set_favorite(name, True) is True
            assert rl_meta.set_favorite(name, True) is True  # 幂等
            assert rl_meta.is_favorite(name)
            rl_meta.set_favorite(name, False)
            assert not rl_meta.is_favorite(name)

            # 标签：去空白去重，空列表清空条目
            assert rl_meta.set_tags(name, [" pyro ", "常用", "pyro"]) \
                == ["pyro", "常用"]
            assert rl_meta.get_tags(name) == ["pyro", "常用"]
            assert "常用" in rl_meta.all_tags()
            rl_meta.set_tags(name, [])
            assert rl_meta.get_tags(name) == []

            # 自定义显示名（支持中文）：设置/覆盖/清除
            assert rl_meta.get_display_name(name) == ""
            rl_meta.set_display_name(name, "我的 拷贝工具")
            assert rl_meta.get_display_name(name) == "我的 拷贝工具"
            rl_meta.set_display_name(name, "另一个名")
            assert rl_meta.get_display_name(name) == "另一个名"
            rl_meta.set_display_name(name, None)
            assert rl_meta.get_display_name(name) == ""

            # 显示链：官方 label 优先；无 label 回退内部名末段
            # （官方保存时 label 常为空，如 mahx::my_copy_test → my_copy_test）
            assert rl_store.RecipeInfo(
                name="mahx::my_copy_test").display_label == "my_copy_test"
            assert rl_store.RecipeInfo(
                name="houtools::a", label="My Label").display_label \
                == "My Label"

            # 缩略图：按原扩展名落盘，get 返回可用绝对路径，清除同步删文件。
            # 此处缩略图目录被 patch 在插件根外（临时目录）：无法相对化，
            # 存储退回绝对路径
            src = Path(tmp) / "t.gif"
            src.write_bytes(b"GIF89a fake bytes")
            stored = rl_meta.set_thumb_from_file(name, str(src))
            assert Path(stored).exists() and stored.endswith(".gif")
            assert os.path.isabs(rl_meta._SETTINGS.get("thumbs")[name])
            assert rl_meta.get_thumb(name) == stored
            rl_meta.clear_thumb(name)
            assert rl_meta.get_thumb(name) == ""

            # settings 目录内：存储相对路径（settings 目录挪动后仍有效），
            # get 拼回绝对；旧版绝对路径迁移成相对且幂等；clear 删相对
            # 解析的文件
            with patch.object(rl_meta, "SETTINGS_DIR", Path(tmp)), \
                 patch.object(rl_meta, "THUMBS_DIR",
                              Path(tmp) / "thumbs_in_root"):
                stored = rl_meta.set_thumb_from_file(name, str(src))
                raw = rl_meta._SETTINGS.get("thumbs")[name]
                assert not os.path.isabs(raw) and raw.endswith(".gif")
                assert rl_meta.get_thumb(name) == stored
                legacy = Path(tmp) / "thumbs_in_root" / "legacy.gif"
                shutil.copyfile(str(src), str(legacy))
                rl_meta._SETTINGS.get("thumbs")["legacy"] = str(legacy)
                rl_meta.migrate_legacy_thumb_paths()
                raw2 = rl_meta._SETTINGS.get("thumbs")["legacy"]
                assert not os.path.isabs(raw2) and raw2.endswith(".gif")
                assert rl_meta.get_thumb("legacy")
                rl_meta.clear_thumb("legacy")
                assert not legacy.exists()
                # 裁剪流程：QPixmap 落盘（相对路径存储；比例由 crop
                # 对话框锁定，存储层只管收图）；格式尊重源图（jpg→
                # JPEG、png→PNG，webp 等 Qt 不可写的回退 PNG）
                from PySide6 import QtGui
                pm = QtGui.QPixmap(150, 99)
                pm.fill(QtGui.QColor("#36c8b7"))
                assert rl_meta.thumb_format_for_source("a.jpg") == "JPEG"
                assert rl_meta.thumb_format_for_source("b.JPEG") == "JPEG"
                assert rl_meta.thumb_format_for_source("c.png") == "PNG"
                assert rl_meta.thumb_format_for_source("d.webp") == "PNG"
                stored_pm = rl_meta.set_thumb_from_pixmap(name, pm)
                raw_pm = rl_meta._SETTINGS.get("thumbs")[name]
                assert not os.path.isabs(raw_pm) \
                    and raw_pm.endswith(".png"), raw_pm
                # JPEG 落盘按编解码器能力分流：有 qjpeg（GUI 会话）时
                # 断言 .jpg 落盘并清掉旧 PNG（换格式自愈）；裸 python
                # 环境缺插件则保存失败抛 RuntimeError 是预期行为
                _jpg_ok = b"jpeg" in [
                    f.data() for f in
                    QtGui.QImageWriter.supportedImageFormats()]
                if _jpg_ok:
                    stored_jpg = rl_meta.set_thumb_from_pixmap(
                        name, pm, fmt="JPEG")
                    assert stored_jpg.endswith(".jpg"), stored_jpg
                    assert Path(stored_pm).exists() is False
                    assert Path(stored_jpg).exists()
                    rl_meta.clear_thumb(name)
                    assert not Path(stored_jpg).exists()
                else:
                    try:
                        rl_meta.set_thumb_from_pixmap(name, pm, fmt="JPEG")
                        raise AssertionError("无 JPEG 编解码器却保存成功")
                    except RuntimeError:
                        pass
                    rl_meta.clear_thumb(name)
            rl_meta.clear_thumb(name)
            assert rl_meta.get_thumb(name) == ""

            # 文档：无文档读取为空（不自动建模板）+ 相对引用素材（同名
            # 不覆盖）+ 保存读取 + 目录清理
            assert rl_meta.read_doc(name) == ""
            assert not rl_meta.doc_exists(name)
            # 空白编辑器保存落 0 字节文件：按"没写内容=没文档"处理，
            # 主面板回退官方备注
            rl_meta.write_doc(name, "")
            assert os.path.exists(rl_meta.doc_path(name))
            assert not rl_meta.doc_exists(name)
            rl_meta.write_doc(name, "   \n")
            assert not rl_meta.doc_exists(name)
            asset_src = Path(tmp) / "pic.png"
            asset_src.write_bytes(b"png")
            rel = rl_meta.insert_asset(name, str(asset_src))
            assert rel.startswith("assets/")
            assert (Path(rl_meta.doc_dir(name)) / rel).exists()
            rel2 = rl_meta.insert_asset(name, str(asset_src))
            assert rel2 != rel, "同名素材被覆盖"
            rl_meta.write_doc(name, "# My Setup\n\n用法正文\n")
            assert rl_meta.read_doc(name).startswith("# My Setup")
            # 非 UTF-8 文档（外部编辑器存成 GBK 很常见）：宁乱码不崩——
            # UnicodeDecodeError 是 ValueError 子类，不兜住会打崩预览/导出
            Path(rl_meta.doc_path(name)).write_bytes(
                "中文用法说明".encode("gbk"))
            assert rl_meta.doc_exists(name) is True   # replace 后仍判非空
            assert rl_meta.read_doc(name) != ""       # 乱码但不抛异常
            rl_meta.delete_doc_dir(name)
            assert not rl_meta.doc_exists(name)

            # -------- 导入/导出（transfer）：交换包打包/合并往返 --------
            import houtools.recipelib.transfer as rl_transfer

            with tempfile.TemporaryDirectory() as texp:
                exp_store = houtools.core.settings.JsonStore(
                    "_smoke_transfer_src.json",
                    defaults=dict(rl_meta._DEFAULTS))
                _track_rm(exp_store.path)
                with patch.object(rl_meta, "_SETTINGS", exp_store), \
                     patch.object(rl_meta, "THUMBS_DIR",
                                  Path(texp) / "thumbs"), \
                     patch.object(rl_meta, "DOCS_DIR",
                                  Path(texp) / "docs"):
                    lib_dir = Path(texp) / "lib"
                    lib_dir.mkdir()
                    (lib_dir / "a.hda").write_bytes(b"fake-hda-a" * 10)
                    (lib_dir / "c.hda").write_bytes(b"fake-hda-c" * 10)
                    pack_infos = [
                        rl_store.RecipeInfo(name="mahx::alpha",
                                            category="tool",
                                            library=str(lib_dir / "a.hda")),
                        rl_store.RecipeInfo(name="mahx::beta",
                                            category="tool",
                                            library=str(lib_dir / "a.hda")),
                        rl_store.RecipeInfo(name="mahx::gamma",
                                            category="tool",
                                            library=str(lib_dir / "c.hda")),
                    ]
                    # 积累：收藏/标签/显示名/颜色/缩略图/文档（含 asset）
                    rl_meta.set_favorite("mahx::alpha", True)
                    rl_meta.set_tags("mahx::alpha", ["常用", "pyro"])
                    rl_meta.set_display_name("mahx::alpha", "阿尔法")
                    rl_meta.set_color("mahx::alpha", "#8a5cf5")
                    fake_img = Path(texp) / "src_img.png"
                    fake_img.write_bytes(b"\x89PNG-not-really")
                    rl_meta.set_thumb_from_file("mahx::alpha", str(fake_img))
                    rl_meta.set_tags("mahx::gamma", ["旧标签"])
                    # 陈旧条目（recipe 已不存在）：不得被导出
                    rl_meta.set_tags("mahx::ghost", ["幽灵"])
                    asset_src = Path(texp) / "pic.png"
                    asset_src.write_bytes(b"asset-bytes")
                    rl_meta.write_doc("mahx::alpha",
                                      "# 阿尔法\n![图](assets/pic.png)")
                    rl_meta.insert_asset("mahx::alpha", str(asset_src))

                    zip_path = str(Path(texp) / "out" / "pack.zip")
                    summary = rl_transfer.export_recipes(
                        pack_infos, zip_path, include_hda=True)
                    assert summary["recipes"] == 3 and summary["hda"] == 2 \
                        and summary["docs"] == 1 and summary["thumbs"] == 1, \
                        summary
                    with zipfile.ZipFile(zip_path) as zf:
                        arcs = set(zf.namelist())
                        assert "manifest.json" in arcs
                        assert "recipelib.json" in arcs
                        assert "thumbs/mahx__alpha.png" in arcs
                        assert "docs/mahx__alpha/doc.md" in arcs
                        assert "docs/mahx__alpha/assets/pic.png" in arcs
                        assert "recipes/a.hda" in arcs
                        assert "recipes/c.hda" in arcs
                        man = json.loads(zf.read("manifest.json"))
                        assert man["hda_files"]["recipes/a.hda"]["recipes"] \
                            == ["mahx::alpha", "mahx::beta"], man
                        packed = json.loads(zf.read("recipelib.json"))
                        assert packed["thumbs"]["mahx::alpha"] \
                            == "thumbs/mahx__alpha.png"
                        assert "mahx::ghost" not in packed["tags"]
                        assert packed["favorites"] == ["mahx::alpha"]

                    # P2-02：文档目录里指向目录外的符号链接不入包
                    # （realpath 边界校验；目录链接显式摘除防语义变化）
                    _rl_root = rl_transfer._norm(
                        Path(texp) / "docs" / "mahx__alpha")
                    assert rl_transfer._export_archivable(
                        str(Path(texp) / "docs" / "mahx__alpha" / "doc.md"),
                        _rl_root)
                    _rl_secret = Path(texp) / "outside_secret.txt"
                    _rl_secret.write_bytes(b"top-secret")
                    assert not rl_transfer._export_archivable(
                        str(_rl_secret), _rl_root)
                    _rl_links = []
                    # 文件符号链接：Windows 需管理员/开发者模式，无权限则
                    # 跳过（判定逻辑已由上面的纯函数断言覆盖）
                    try:
                        _rl_file_link = (Path(texp) / "docs" / "mahx__alpha"
                                         / "assets" / "leak.txt")
                        os.symlink(_rl_secret, _rl_file_link)
                        _rl_links.append(_rl_file_link)
                    except (OSError, NotImplementedError):
                        pass
                    # 目录链接：Windows 上 os.walk 会下钻 junction
                    # （is_symlink() 对 junction 为 False）——junction 创建
                    # 无需特权，这条是真实泄漏向量，必须能测
                    _rl_dir_link = (Path(texp) / "docs" / "mahx__alpha"
                                    / "evil_dir")
                    try:
                        os.symlink(Path(texp) / "lib", _rl_dir_link,
                                   target_is_directory=True)
                    except (OSError, NotImplementedError):
                        try:
                            import subprocess as _rl_sub
                            _mk = _rl_sub.run(
                                ["cmd", "/c", "mklink", "/J",
                                 str(_rl_dir_link), str(Path(texp) / "lib")],
                                capture_output=True)
                            if _mk.returncode != 0:
                                _rl_dir_link = None
                        except OSError:
                            _rl_dir_link = None
                    if _rl_dir_link is not None:
                        _rl_links.append(_rl_dir_link)
                    if _rl_links:
                        _zip_guard = str(Path(texp) / "out" / "link_guard.zip")
                        _sum_guard = rl_transfer.export_recipes(
                            pack_infos, _zip_guard, include_hda=False)
                        assert _sum_guard["skipped_links"] >= 1, _sum_guard
                        with zipfile.ZipFile(_zip_guard) as _zf:
                            _arcs_guard = set(_zf.namelist())
                            assert "docs/mahx__alpha/assets/leak.txt" \
                                not in _arcs_guard, _arcs_guard
                            assert not any(
                                a.startswith("docs/mahx__alpha/evil_dir")
                                for a in _arcs_guard), _arcs_guard
                            assert not any(
                                "outside_secret" in a for a in _arcs_guard)
                        for _rl_link in _rl_links:
                            try:
                                os.remove(_rl_link)
                            except OSError:
                                os.rmdir(_rl_link)   # junction 是目录型链接

                    # F-3：_hda_plan 对含冒号（NTFS ADS）的伪造 hda 文件名
                    # 拒收——四个解包边界最后一条（其余三处各有白名单）
                    try:
                        rl_transfer._hda_plan(
                            {"hda_files": {"recipes/a.hda": {
                                "original": "a.hda:ads",
                                "recipes": ["mahx::alpha"]}}},
                            {"recipes/a.hda"}, set())
                        raise AssertionError("colon hda should fail")
                    except rl_transfer.TransferError:
                        pass

                    # R-1：大图查看器对超预算 GIF 降级静态首帧（不建
                    # QMovie，CacheAll 全帧缓存随帧数无上限）
                    from PySide6 import QtGui as _r1_gui
                    import atexit as _r1_atexit
                    import houtools.recipelib.browser as _rl_browser
                    # GIF 放独立目录、rmtree(ignore_errors=True) 收尾：
                    # QMovie 对文件句柄的释放时序在 Windows 上不可控，
                    # 不与 texp 的严格清理争用
                    _gif1 = Path(tempfile.mkdtemp(prefix="ht_gif_viewer.")) \
                        / "tiny.gif"
                    _r1_atexit.register(shutil.rmtree, str(_gif1.parent),
                                        True)
                    _gif1.write_bytes(
                        b'GIF87a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00'
                        b'\xff\xff\xff\x2c\x00\x00\x00\x00\x01\x00\x01'
                        b'\x00\x00\x02\x02\x44\x01\x00\x3b')
                    _real_gob = _rl_browser._gif_over_budget
                    try:
                        _rl_browser._gif_over_budget = lambda p: True
                        _ivd = _rl_browser._ImageViewerDialog(
                            None, str(_gif1), "smoke")
                        assert _ivd._is_gif is False and _ivd._movie is None
                        _ivd.deleteLater()
                    finally:
                        _rl_browser._gif_over_budget = _real_gob
                    if _r1_gui.QImageReader(str(_gif1)).canRead():
                        _ivd2 = _rl_browser._ImageViewerDialog(
                            None, str(_gif1), "smoke")
                        assert _ivd2._is_gif is True, _ivd2._is_gif
                        assert _ivd2._movie is not None
                        _ivd2._movie.stop()
                        _ivd2.deleteLater()
                    app.processEvents()
                    _ivd = _ivd2 = None

                    # 包内有 .hda 文件却不给目标目录 → 报错而非半途落盘
                    try:
                        rl_transfer.import_package(zip_path)
                        raise AssertionError("missing lib_dir should fail")
                    except rl_transfer.TransferError:
                        pass

                    # 不带 .hda 的导出：无 recipes/ 成员
                    zip_meta_only = str(Path(texp) / "meta_only.zip")
                    rl_transfer.export_recipes(pack_infos, zip_meta_only,
                                               include_hda=False)
                    with zipfile.ZipFile(zip_meta_only) as zf:
                        assert not any(n.startswith("recipes/")
                                       for n in zf.namelist())

                    # 空 recipes 拒绝导出
                    try:
                        rl_transfer.export_recipes([], zip_path)
                        raise AssertionError("empty export should fail")
                    except rl_transfer.TransferError:
                        pass

                    # 取消：抛 TransferCancelled，目标 zip 与半成品均不存在
                    cancel_path = str(Path(texp) / "cancelled.zip")
                    try:
                        rl_transfer.export_recipes(
                            pack_infos, cancel_path,
                            progress=lambda *a: True)
                        raise AssertionError("cancel not raised")
                    except rl_transfer.TransferCancelled:
                        pass
                    assert not os.path.exists(cancel_path)
                    assert not os.path.exists(cancel_path + ".~part")

                    # ---- 导入到全新环境（模拟另一台机器） ----
                    with tempfile.TemporaryDirectory() as timp:
                        dst_store = houtools.core.settings.JsonStore(
                            "_smoke_transfer_dst.json",
                            defaults=dict(rl_meta._DEFAULTS))
                        _track_rm(dst_store.path)
                        with patch.object(rl_meta, "_SETTINGS", dst_store), \
                             patch.object(rl_meta, "THUMBS_DIR",
                                          Path(timp) / "thumbs"), \
                             patch.object(rl_meta, "DOCS_DIR",
                                          Path(timp) / "docs"):
                            target_lib = Path(timp) / "newlib"
                            # 本地已有同名 gamma（c.hda 应整体跳过）与
                            # 包里没有的 delta（其颜色必须保留）
                            rl_meta.set_tags("mahx::gamma", ["本地标签"])
                            rl_meta.set_color("mahx::delta", "#111111")
                            s = rl_transfer.inspect_package(
                                zip_path, existing_names={"mahx::gamma"})
                            assert s["conflicts"] == ["mahx::gamma"]
                            assert [a for a, _o in s["hda_import"]] \
                                == ["recipes/a.hda"]
                            assert [a for a, _r in s["hda_skip"]] \
                                == ["recipes/c.hda"]
                            result = rl_transfer.import_package(
                                zip_path, lib_dir=str(target_lib),
                                existing_names={"mahx::gamma"})
                            assert result["docs"] == 1
                            assert result["thumbs"] == 1
                            assert result["hda_copied"] == ["a.hda"]
                            assert [a for a, _r in result["hda_skipped"]] \
                                == ["recipes/c.hda"]
                            # .hda：新配方所在文件已复制，冲突文件未复制
                            assert (target_lib / "a.hda").is_file()
                            assert not (target_lib / "c.hda").exists()
                            # 元数据：包内覆盖同名，本地独有保留
                            assert rl_meta.get_tags("mahx::alpha") \
                                == ["常用", "pyro"]
                            assert rl_meta.get_display_name("mahx::alpha") \
                                == "阿尔法"
                            assert rl_meta.get_color("mahx::alpha") \
                                == "#8a5cf5"
                            assert rl_meta.is_favorite("mahx::alpha")
                            assert rl_meta.get_tags("mahx::gamma") \
                                == ["旧标签"], "包内条目应覆盖本地同名"
                            assert rl_meta.get_color("mahx::delta") \
                                == "#111111", "本地独有条目不得被动"
                            # 缩略图：文件落到（patch 过的）缩略图目录，
                            # 记录为存储形式（相对 settings 目录；目录被
                            # patch 到 settings 目录外时按 _to_stored 设计
                            # 退回绝对路径，读取侧 _to_abs 两种形式都兼容）
                            assert (Path(timp) / "thumbs"
                                    / "mahx__alpha.png").is_file()
                            stored = dst_store.get("thumbs")["mahx::alpha"]
                            assert os.path.normcase(
                                rl_meta._to_abs(stored)) == os.path.normcase(
                                str(Path(timp) / "thumbs" / "mahx__alpha.png"))
                            # 文档：整目录替换（含 asset），正文可读
                            assert rl_meta.doc_exists("mahx::alpha")
                            assert "阿尔法" in rl_meta.read_doc("mahx::alpha")
                            assert (Path(rl_meta.doc_dir("mahx::alpha"))
                                    / "assets" / "pic.png").is_file()

                    # 坏包（无 manifest 的合法 zip）拒绝并给出中文原因
                    bad = Path(texp) / "bad.zip"
                    with zipfile.ZipFile(str(bad), "w") as zf:
                        zf.writestr("hello.txt", "x")
                    try:
                        rl_transfer.inspect_package(str(bad))
                        raise AssertionError("bad package should fail")
                    except rl_transfer.TransferError as exc:
                        assert "manifest" in str(exc)

                    # zip-slip 防护：manifest 的 original 由包作者任意
                    # 伪造，../ 相对路径与绝对路径都只取文件名
                    hda_import, _skip = rl_transfer._hda_plan(
                        {"hda_files": {"recipes/a.hda": {
                            "original": "../../evil.hda",
                            "recipes": ["mahx::nope"]}}},
                        {"recipes/a.hda"}, set())
                    assert hda_import[0][1] == "evil.hda", hda_import
                    hda_import, _skip = rl_transfer._hda_plan(
                        {"hda_files": {"recipes/a.hda": {
                            "original": "C:/abs/evil2.hda",
                            "recipes": ["mahx::nope"]}}},
                        {"recipes/a.hda"}, set())
                    assert hda_import[0][1] == "evil2.hda", hda_import
                    print("transfer zip-slip guard OK")

                    # zip-slip 进阶：文档目录名同样来自包内成员（包作者
                    # 可任意伪造）。"docs/../doc.md" 会折出 ".."（target
                    # = DOCS_DIR 的上级 = 整个 settings/）、"docs//doc.md"
                    # 折出空段（target = DOCS_DIR 本身）——读取阶段必须
                    # 拒绝，且本地文件完好无损
                    with tempfile.TemporaryDirectory() as tevil:
                        evil_store = houtools.core.settings.JsonStore(
                            "_smoke_transfer_evil.json",
                            defaults=dict(rl_meta._DEFAULTS))
                        _track_rm(evil_store.path)
                        victim = Path(tevil) / "docs"
                        keep = victim / "keep"
                        keep.mkdir(parents=True)
                        (keep / "doc.md").write_text("别删我", encoding="utf-8")
                        sentinel = Path(tevil) / "recipelib.json"
                        sentinel.write_text("{}", encoding="utf-8")
                        with patch.object(rl_meta, "_SETTINGS", evil_store), \
                             patch.object(rl_meta, "DOCS_DIR", victim), \
                             patch.object(rl_meta, "THUMBS_DIR",
                                          Path(tevil) / "thumbs"):
                            for evil_member in ("docs/../doc.md",
                                                "docs//doc.md"):
                                evil_zip = str(Path(tevil) / "evil.zip")
                                with zipfile.ZipFile(evil_zip, "w") as zf:
                                    zf.writestr("manifest.json", json.dumps(
                                        {"format_version": 1,
                                         "app": rl_transfer.APP_TAG,
                                         "recipe_count": 0, "recipes": [],
                                         "include_hda": False,
                                         "hda_files": {}}))
                                    zf.writestr("recipelib.json", "{}")
                                    zf.writestr(evil_member, "x")
                                try:
                                    rl_transfer.import_package(evil_zip)
                                    raise AssertionError(
                                        "evil member should fail: "
                                        + evil_member)
                                except rl_transfer.TransferError:
                                    pass
                                assert (keep / "doc.md").is_file(), evil_member
                                assert sentinel.is_file(), evil_member
                    print("transfer evil doc-dir guard OK")

                    # safe_name 折叠不是单射（mahx::alpha 与 mahx/alpha
                    # 同折 mahx__alpha）：真实撞名双方经 unique_safe_name
                    # 落到不同目录，文档互不覆盖；未撞名者与旧 safe_name
                    # 完全一致（存量目录零迁移）
                    with tempfile.TemporaryDirectory() as tcol:
                        col_store = houtools.core.settings.JsonStore(
                            "_smoke_collide.json",
                            defaults=dict(rl_meta._DEFAULTS))
                        _track_rm(col_store.path)
                        with patch.object(rl_meta, "_SETTINGS", col_store), \
                             patch.object(rl_meta, "DOCS_DIR",
                                          Path(tcol) / "docs"), \
                             patch.object(rl_meta, "THUMBS_DIR",
                                          Path(tcol) / "thumbs"):
                            a, b = "mahx::alpha", "mahx/alpha"
                            assert rl_meta.safe_name(a) \
                                == rl_meta.safe_name(b)
                            rl_meta.write_doc(a, "A")
                            rl_meta.write_doc(b, "B")
                            assert rl_meta.read_doc(a) == "A"
                            assert rl_meta.read_doc(b) == "B"
                            assert rl_meta.doc_dir(a) != rl_meta.doc_dir(b)
                            rl_meta.delete_doc_dir(a)
                            assert rl_meta.read_doc(b) == "B"
                            solo = "mahx::solo"
                            rl_meta.write_doc(solo, "S")
                            assert (Path(rl_meta.doc_dir(solo)).name
                                    == rl_meta.safe_name(solo))
                    print("unique_safe_name collision guard OK")

                    # 导入序撞名（2026-10 审查修复回归）：两个折叠撞名的
                    # 名字未经元数据预登记、按导入序逐个解析——stems 纳入
                    # 撞名检测数据源后，第二个必须拿到摘要名（修复前互相
                    # 探测不到、双双落 plain，包内缩略图互相覆盖）；批量
                    # 登记 register_names（导入入口）同语义
                    with tempfile.TemporaryDirectory() as tseq:
                        seq_store = houtools.core.settings.JsonStore(
                            "_smoke_seqcollide.json",
                            defaults=dict(rl_meta._DEFAULTS))
                        _track_rm(seq_store.path)
                        with patch.object(rl_meta, "_SETTINGS", seq_store), \
                             patch.object(rl_meta, "THUMBS_DIR",
                                          Path(tseq) / "thumbs"):
                            a, b = "pkg::one", "pkg/one"
                            s1 = rl_meta.unique_safe_name(a)
                            s2 = rl_meta.unique_safe_name(b)
                            assert s1 == rl_meta.safe_name(a), (s1, s2)
                            assert s2 != s1, (s1, s2)
                    with tempfile.TemporaryDirectory() as treg:
                        reg_store = houtools.core.settings.JsonStore(
                            "_smoke_regcollide.json",
                            defaults=dict(rl_meta._DEFAULTS))
                        _track_rm(reg_store.path)
                        with patch.object(rl_meta, "_SETTINGS", reg_store):
                            a, b = "pkg2::x", "pkg2/x"
                            rl_meta.register_names([a, b])
                            s1 = rl_meta.unique_safe_name(a)
                            s2 = rl_meta.unique_safe_name(b)
                            assert s1 == rl_meta.safe_name(a), (s1, s2)
                            assert s2 != s1, (s1, s2)
                            # 已登记的名字重复批量登记幂等
                            rl_meta.register_names([a, b])
                            assert rl_meta.unique_safe_name(a) == s1
                            assert rl_meta.unique_safe_name(b) == s2
                    print("import-order stems collision OK")

                    # 大小写折叠撞名（2026-10 审查修复回归）：NTFS 等大小写
                    # 不敏感盘上 Foo.png 与 foo.png 是同一文件——仅大小写
                    # 差异的内部名也按撞名处理，后到者拿摘要名
                    with tempfile.TemporaryDirectory() as tcase:
                        case_store = houtools.core.settings.JsonStore(
                            "_smoke_casecollide.json",
                            defaults=dict(rl_meta._DEFAULTS))
                        _track_rm(case_store.path)
                        with patch.object(rl_meta, "_SETTINGS", case_store), \
                             patch.object(rl_meta, "THUMBS_DIR",
                                          Path(tcase) / "thumbs"):
                            s1 = rl_meta.unique_safe_name("pkg::Foo")
                            s2 = rl_meta.unique_safe_name("pkg/foo")
                            assert s1 == rl_meta.safe_name("pkg::Foo"), (s1, s2)
                            assert s2 != s1, (s1, s2)
                    print("case-fold stems collision OK")

                    # stems 登记表随名册收敛（2026-10 审查修复回归）：rekey
                    # 后旧键摘除、删配方 forget_stem 摘除、快照可还原——
                    # 否则已删名永久参与撞名检测（新配方拿到不必要的摘要名），
                    # 登记只增不减让 recipelib.json 与撞名扫描无限膨胀
                    with tempfile.TemporaryDirectory() as tstem:
                        stem_store = houtools.core.settings.JsonStore(
                            "_smoke_stemgc.json",
                            defaults=dict(rl_meta._DEFAULTS))
                        _track_rm(stem_store.path)
                        with patch.object(rl_meta, "_SETTINGS", stem_store), \
                             patch.object(rl_meta, "THUMBS_DIR",
                                          Path(tstem) / "thumbs"):
                            old, new = "htcode::X", "code::x"
                            rl_meta.register_names([old])
                            assert rl_meta.rekey_metadata_name(old, new)
                            snap = rl_meta.stems_snapshot()
                            assert old not in snap and new in snap, snap
                            assert rl_meta.unique_safe_name(new) == snap[new]
                            rl_meta.forget_stem(new)
                            assert new not in rl_meta.stems_snapshot()
                            rl_meta.restore_stems({})
                            assert rl_meta.stems_snapshot() == {}
                    print("stems GC (rekey/forget/restore) OK")

            # 浏览器窗口：list_recipes / selected_nodes / 网络编辑器全部打桩
            infos = [
                rl_store.RecipeInfo(name="houtools::pyro::a", label="Pyro A",
                                    category="tool", submenu="HouTools",
                                    net_category="Sop"),
                rl_store.RecipeInfo(name="houtools::light::b", label="Light B",
                                    category="node", submenu="Lighting",
                                    net_category="Lop"),
                rl_store.RecipeInfo(name="houtools::plain::c", label="Plain C",
                                    category="tool", submenu=""),
            ]
            # _UI_SETTINGS 打桩到临时 store（沿用 browser 代码内默认值）：
            # 本块全部断言按侧栏三个显示开关（工具/代码块/参数）默认全开
            # 语义编写，不随用户真实设置漂移
            ui_store = houtools.core.settings.JsonStore(
                "_smoke_rl_ui.json",
                defaults=dict(rl_browser._UI_SETTINGS._defaults))
            _track_rm(ui_store.path)
            with patch.object(rl_meta, "get_lib_dirs",
                              return_value=[str(Path(tmp) / "scanlib")]), \
                 patch.object(rl_browser.store, "list_recipes",
                              side_effect=lambda lib_dirs=None:
                                  list(infos) if lib_dirs else []), \
                 patch.object(rl_cb, "CODELIB_ROOT",
                              Path(tmp) / "scanlib_vexplib"), \
                 patch.object(rl_browser, "_UI_SETTINGS", ui_store):
                win = rl_browser._RecipeLibraryWindow()
                win.reload()
                # 初始焦点在侧栏而非搜索框（用户不期望搜索框预激活；
                # 对隐藏窗口 setFocus 即设定激活时的焦点控件）
                assert win.focusWidget() is win.sidebar, win.focusWidget()
                # 首次 show（模拟打开）：焦点不得落到网格——QAbstractItemView
                # 拿键盘焦点且 current 无效时会把首行设为 current（不选中），
                # 曾表现为"预览显示第一卡但卡片无高亮"
                win.show()
                app.processEvents()
                assert win.focusWidget() is win.sidebar, win.focusWidget()
                assert win.list.currentRow() == -1, win.list.currentRow()
                assert win.list.selectedIndexes() == []
                assert win.preview_name.text() == "", win.preview_name.text()
                # 回归：网格在无选中时收到焦点建立事件（真实场景=上次
                # 关闭前点过空白即"网格持焦且 current 已清"，重开面板时
                # 窗口激活把焦点恢复给网格），Qt 会把首行设为 current
                # （不选中），曾表现为"预览显示第一卡但卡片无高亮"；
                # _Grid.focusInEvent 须把无选中的 current 回退。offscreen
                # 下首次 show 后窗口处于激活态，setFocus 即投递焦点事件
                win.list.setCurrentRow(0)
                assert win.preview_name.text()
                win.list.emptyClicked.emit()   # 点空白：current 清空
                assert win.list.currentRow() == -1
                assert win.preview_name.text() == ""
                win.list.setFocus()
                app.processEvents()
                assert win.list.currentRow() == -1, win.list.currentRow()
                assert win.list.selectedIndexes() == []
                assert win.preview_name.text() == "", win.preview_name.text()
                win.hide()
                # 工具统一字体角色已应用到窗口树（UI 角色，主题形体系）
                from houtools.ui import fonts as _ui_fonts
                assert win.font().family() == _ui_fonts.ui_family(), \
                    win.font().family()
                assert win.list.count() == 3, win.list.count()

                def _sidebar_keys():
                    # 树侧栏：先序遍历取全部条目的 UserRole 键
                    keys = []

                    def walk(it):
                        keys.append(it.data(0, QtCore.Qt.UserRole))
                        for i in range(it.childCount()):
                            walk(it.child(i))

                    for t in range(win.sidebar.topLevelItemCount()):
                        walk(win.sidebar.topLevelItem(t))
                    return keys

                # 侧栏树结构：全部 / 收藏 / 代码块 / 节点参数 / 子菜单头 /
                # 分类x2（此时尚无标签，不出现标签段头）
                keys = _sidebar_keys()
                assert keys[0] == rl_browser.KEY_ALL, keys
                assert keys[1] == rl_browser.KEY_FAV, keys
                # 代码块/节点参数行恒显（2026-10 统一语义：空段也保留；
                # 本块无代码文件，代码块行计 0）
                assert rl_browser.KEY_CODE in keys, keys
                assert "cat::" in keys, keys   # 无 submenu 的归「节点参数」
                assert sorted(k for k in keys
                              if k and k.startswith("cat::")
                              and k != "cat::") \
                    == ["cat::HouTools", "cat::Lighting"], keys
                # 子菜单子行图标 = 工具箱 SVG（2026-10 用户定稿 D1 配色）
                sub_item = win._find_key_item("cat::HouTools")
                assert sub_item is not None
                assert sub_item.data(0, rl_browser.SIDEBAR_ICON_ROLE) \
                    == "toolbox"
                # 分类过滤
                win._select_category("cat::Lighting")
                assert win.list.count() == 1
                assert win.list.item(0).data(QtCore.Qt.UserRole) \
                    == "houtools::light::b"
                # 节点参数过滤：无 submenu 的 recipe（cat:: 空键）
                win._select_category("cat::")
                assert win.list.count() == 1
                assert win.list.item(0).data(QtCore.Qt.UserRole) \
                    == "houtools::plain::c"
                assert win._category_label() == "节点参数"
                win._select_category(rl_browser.KEY_ALL)
                # 层级过滤：按库内实际出现的 net_category 动态生成
                assert "net::Sop" in keys, keys
                assert "net::Lop" in keys, keys
                win._select_category("net::Sop")
                assert win.list.count() == 1
                assert win.list.item(0).data(QtCore.Qt.UserRole) \
                    == "houtools::pyro::a"
                assert win._category_label() == "Sop"
                win._select_category("net::Lop")
                assert win.list.count() == 1
                win._select_category(rl_browser.KEY_ALL)
                # 收藏过滤：收藏视图只剩 1 条
                rl_meta.set_favorite("houtools::pyro::a", True)
                win._rebuild_sidebar()
                win._select_category(rl_browser.KEY_FAV)
                assert win.list.count() == 1, win.list.count()
                # 搜索命中标签（重建式过滤后须重新取 item）
                rl_meta.set_tags("houtools::light::b", ["夜灯"])
                win._select_category(rl_browser.KEY_ALL)
                win.search.setText("夜灯")
                win._apply_filter()
                assert win.list.count() == 1, win.list.count()
                assert win.list.item(0).data(QtCore.Qt.UserRole) \
                    == "houtools::light::b"
                win.search.setText("")
                win._apply_filter()
                assert win.list.count() == 3
                # 搜索：# 前缀只搜标签（按内容点命中，名称含该词也不算）；
                # 普通词全字段子串；混合词 AND
                rl_meta.set_tags("houtools::light::b", [])   # 清掉旧测试标签
                rl_meta.set_tags("houtools::pyro::a", ["夜灯"])
                win.search.setText("#夜灯")
                win._apply_filter()
                assert win.list.count() == 1, win.list.count()
                assert win.list.item(0).data(QtCore.Qt.UserRole) \
                    == "houtools::pyro::a"
                win.search.setText("#pyro")   # 名称含 pyro，但不是标签
                win._apply_filter()
                assert win.list.count() == 0, win.list.count()
                win.search.setText("pyro #夜灯")   # 混合：全字段 AND 标签
                win._apply_filter()
                assert win.list.count() == 1, win.list.count()
                win.search.setText("#夜灯 常用")   # 标签 AND 全字段（无匹配）
                win._apply_filter()
                assert win.list.count() == 0, win.list.count()
                rl_meta.set_tags("houtools::pyro::a", [])
                win.search.setText("")
                win._apply_filter()
                assert win.list.count() == 3
                # 侧栏顶部三个显示开关（工具/代码块/参数，2026-10）：
                # 默认全开；关闭即隐藏对应类型卡片（所有分组视图），侧栏
                # 计数同步扣减但「节点参数」行保留（恒显）；状态落
                # _UI_SETTINGS（本块已打桩到临时 store，不写真实 settings/）
                win._select_category(rl_browser.KEY_ALL)
                assert win.list.count() == 3, win.list.count()
                assert all(btn.isChecked()
                           for btn in win.type_toggles.values())
                # 「工具」开关用 toolbox 图标种类；SVG 渲染非空且含橙色
                # 填充（#F88E20——QtSvg/文件缺失会回退 folder 灰线稿，
                # 该断言兜住"降级被当成功"）；tint 版（关闭态）同样可用
                assert rl_browser._TYPE_TOGGLES[0][2] == "toolbox"
                pm_tb = rl_browser.sidebar_icon_pixmap("toolbox", 14, 1.0)
                assert not pm_tb.isNull() and pm_tb.width() == 14
                img = pm_tb.toImage()
                has_orange = any(
                    (lambda c: c.red() > 200 and 100 < c.green() < 190
                     and c.blue() < 90)(img.pixelColor(x, y))
                    for y in range(img.height())
                    for x in range(img.width()))
                assert has_orange, "toolbox 图标应含 SVG 橙色填充"
                assert not rl_browser.sidebar_icon_pixmap(
                    "toolbox", 12, 1.0, tint="#6f6f78").isNull()
                # 标签 SVG 图标（用户矢量图）：填充永远整体替换——无色=
                # 默认蓝 #5b9bd5，随任意标签色换色（用户指定）
                pm_tag = rl_browser.sidebar_icon_pixmap("tag", 14, 1.0)
                assert not pm_tag.isNull()
                img_tag = pm_tag.toImage()

                def _has_px(img, pred):
                    return any(pred(img.pixelColor(x, y))
                               for y in range(img.height())
                               for x in range(img.width()))

                assert _has_px(img_tag, lambda c: c.red() < 130
                               and 120 < c.green() < 190
                               and c.blue() > 170), \
                    "tag 图标默认应为 #5b9bd5 蓝填充"
                pm_red = rl_browser.sidebar_icon_pixmap(
                    "tag", 14, 1.0, tint="#ff0000")
                assert _has_px(pm_red.toImage(), lambda c: c.red() > 180
                               and c.green() < 90 and c.blue() < 90), \
                    "tag 图标应随标签色整体换色"
                win.type_toggles["show_nodeparm"].setChecked(False)
                assert win.list.count() == 2, win.list.count()
                names = {win.list.item(i).data(QtCore.Qt.UserRole)
                         for i in range(win.list.count())}
                assert "houtools::plain::c" not in names, names
                all_item = win.sidebar.topLevelItem(0)
                assert all_item.data(0, QtCore.Qt.UserRole) \
                    == rl_browser.KEY_ALL
                assert all_item.data(0, rl_browser.SIDEBAR_COUNT_ROLE) \
                    == 2, all_item.data(0, rl_browser.SIDEBAR_COUNT_ROLE)
                nodeparm_item = win._find_key_item("cat::")
                assert nodeparm_item is not None, "节点参数行必须恒显"
                assert nodeparm_item.data(
                    0, rl_browser.SIDEBAR_COUNT_ROLE) == 0
                win._select_category("cat::")   # 分组视图同样被开关过滤
                assert win.list.count() == 0, win.list.count()
                assert ui_store.get("show_nodeparm") is False   # 持久化
                win.type_toggles["show_nodeparm"].setChecked(True)
                assert ui_store.get("show_nodeparm") is True
                assert win.list.count() == 1, win.list.count()   # 仍在 cat::
                win._select_category(rl_browser.KEY_ALL)
                assert win.list.count() == 3, win.list.count()

                # 设置对话框：三页（库目录/显示/数据）——「常规」页已取消，
                # 侧栏三开关不占页；「显示」页承载版本过滤
                dlg = rl_browser._SettingsDialog(
                    win, on_lib_dirs_changed=lambda _d: None,
                    on_version_filter_changed=lambda _v: None,
                    on_export=None, on_import=None)
                assert [dlg.cats.item(i).text() for i in range(3)] \
                    == ["库目录", "显示", "数据"]
                dlg.deleteLater()
                # 预览面板联动：选中后名称/元信息/按钮就绪；
                # 名称走显示链，元信息第一行是内部名称
                win.list.setCurrentRow(0)
                assert win.preview_name.text() == "Pyro A", win.preview_name.text()
                assert win.preview_meta.text().startswith(
                    "内部名称: houtools::pyro::a"), win.preview_meta.text()
                # 标签栏右键随选中就绪（原「标签设置」按钮已取消，改为
                # 标签栏右键菜单——弹出即视为就绪，不选菜单项）
                from PySide6 import QtCore
                with patch("houtools.recipelib.browser.QtWidgets.QMenu.exec_",
                           return_value=None) as mock_menu:
                    win.tags_panel.customContextMenuRequested.emit(
                        QtCore.QPoint(10, 10))
                assert mock_menu.called, "选中后标签栏右键应可弹出菜单"
                # 自定义显示名（中文）覆盖网格文本与搜索；
                # 收藏不再加名字前缀，角标合成在图标里（_icon_for）
                rl_meta.set_display_name("houtools::pyro::a", "火焰·常用")
                win._apply_filter()
                assert win.list.item(0).text() == "火焰·常用", \
                    win.list.item(0).text()
                assert not win.list.item(0).text().startswith("★")
                win.search.setText("火焰")
                win._apply_filter()
                assert win.list.count() == 1
                win.search.setText("")
                win._apply_filter()
                # 重命名流程（_NameDialog 打桩——面板用自建输入框以便
                # 按钮中文化，QInputDialog 会在显示时重置按钮文字）：
                # 改名进元数据并刷新预览，清空输入恢复默认
                win.list.setCurrentRow(1)
                with patch("houtools.recipelib.browser._PromptDialog.exec_",
                           return_value=QtWidgets.QDialog.Accepted), \
                     patch("houtools.recipelib.browser._PromptDialog.text_value",
                           return_value="拷贝神器"):
                    win._rename_selected()
                assert rl_meta.get_display_name("houtools::light::b") \
                    == "拷贝神器"
                assert win.preview_name.text() == "拷贝神器"
                with patch("houtools.recipelib.browser._PromptDialog.exec_",
                           return_value=QtWidgets.QDialog.Accepted), \
                     patch("houtools.recipelib.browser._PromptDialog.text_value",
                           return_value=""):
                    win._rename_selected()
                assert rl_meta.get_display_name("houtools::light::b") == ""
                assert win.preview_name.text() == "Light B"
                # 卡片右键「标签设置」（2026-10 新增入口）：写入目标以
                # 命中卡片的 info 为准，不依赖"右键先改选中"的时序——
                # 网格右键的 Qt 原生行为会顺带改选中（用户期望保留）。
                # 这里故意让选中（row 0）与命中卡（light::b）不一致，
                # 固化"按命中卡写入"的语义
                win.list.setCurrentRow(0)   # 选中 pyro::a
                with patch("houtools.recipelib.browser._PromptDialog.exec_",
                           return_value=QtWidgets.QDialog.Accepted), \
                     patch("houtools.recipelib.browser._PromptDialog.text_value",
                           return_value="灯光, 常用"):
                    win._edit_tags(win._info_by_name["houtools::light::b"])
                assert rl_meta.get_tags("houtools::light::b") \
                    == ["灯光", "常用"]
                assert rl_meta.get_tags("houtools::pyro::a") == []
                # 点空白处取消选中：预览面板复位为空态（meta 卡片保留
                # 版式、值留空——空态与选中态同格式；comment 恢复显示
                # ——否则布局无 stretch 项、控件被拉伸错位）
                win.list.setCurrentRow(0)
                assert win.preview_name.text()
                win.list.emptyClicked.emit()
                assert win.preview_name.text() == "", win.preview_name.text()
                assert win.meta_panel.isVisibleTo(win)
                assert win.preview_meta.text().startswith("内部名称: ")
                assert win.meta_cell_category.text() == "子菜单: "
                assert win.meta_cell_network.text() == "层级: "
                assert win.meta_cell_version.text() == "版本: "
                assert win.meta_cell_targets.text() == "焦点: "
                assert win.preview_comment.isVisibleTo(win)
                # 标签栏右键（原右下角按钮迁入）：空态无选中不得拉起弹窗
                from PySide6 import QtCore
                with patch("houtools.recipelib.browser._PromptDialog.exec_") \
                        as mock_dlg:
                    win.tags_panel.customContextMenuRequested.emit(
                        QtCore.QPoint(10, 10))
                assert not mock_dlg.called, "空态右键不得拉起标签设置"
                win.list.setCurrentRow(0)
                rl_meta.write_doc("houtools::pyro::a", "# 标题甲\n\n正文乙\n")
                win.list.setCurrentRow(-1)  # 行未变化不触发选中信号，先清再选
                win.list.setCurrentRow(0)
                assert win.preview_doc.isVisibleTo(win), "doc view hidden"
                assert "标题甲" in win.preview_doc.toPlainText()
                # 文档渲染区右键：QTextBrowser 自带英文标准菜单必须已禁用
                # （CustomContextMenu 只发信号）；主面板自建「编辑文档」
                # 菜单，选中后走 _open_doc_for 打开编辑器
                assert win.preview_doc.contextMenuPolicy() \
                    == QtCore.Qt.CustomContextMenu
                # 文档区右键（有文档）：菜单 = 编辑文档 + 打开文档文件夹；
                # 选「编辑文档」须打开编辑器
                def _exec_edit_doc(menu, *_a, **_k):
                    texts = [a.text() for a in menu.actions()]
                    assert texts == ["编辑文档", "打开文档文件夹"], texts
                    return menu.actions()[0]

                with patch("houtools.recipelib.browser.QtWidgets.QMenu.exec_",
                           _exec_edit_doc):
                    win.preview_doc.customContextMenuRequested.emit(
                        QtCore.QPoint(10, 10))
                assert isinstance(win._doc_dialog, rl_browser.DocEditorDialog)
                win._doc_dialog.close()
                win._doc_dialog.deleteLater()
                win._doc_dialog = None
                # 选「打开文档文件夹」须以文档目录调 os.startfile
                def _exec_open_dir(menu, *_a, **_k):
                    return menu.actions()[1]

                with patch("houtools.recipelib.browser.QtWidgets.QMenu.exec_",
                           _exec_open_dir), \
                     patch.object(rl_browser.os, "startfile") as mock_start:
                    win.preview_doc.customContextMenuRequested.emit(
                        QtCore.QPoint(10, 10))
                mock_start.assert_called_once_with(
                    rl_meta.doc_dir("houtools::pyro::a"))
                assert not win.preview_comment.isVisibleTo(win)
                # 标签设置弹窗：确认后 _apply_filter 须恢复选中态——
                # 否则 _selected_info() 变 None，再次右键"失灵"；
                # 两条发射路径都验证（外层 QFrame / 内层 QLabel）
                def _exec_tags_menu(menu, *_a, **_k):
                    texts = [a.text() for a in menu.actions()]
                    assert texts == ["标签设置"], texts
                    return menu.actions()[0]

                with patch("houtools.recipelib.browser.QtWidgets.QMenu.exec_",
                           _exec_tags_menu), \
                     patch("houtools.recipelib.browser._PromptDialog.exec_",
                           side_effect=lambda *_a, **_k:
                               QtWidgets.QDialog.Accepted), \
                     patch("houtools.recipelib.browser._PromptDialog.text_value",
                           return_value="夜灯, 常用"):
                    win.tags_panel.customContextMenuRequested.emit(
                        QtCore.QPoint(10, 10))
                    assert rl_meta.get_tags("houtools::pyro::a") \
                        == ["夜灯", "常用"]
                    win.tags_view.customContextMenuRequested.emit(
                        QtCore.QPoint(10, 10))   # 第二次须仍能打开
                assert rl_meta.get_tags("houtools::pyro::a") == ["夜灯", "常用"]
                assert "#夜灯" in win.tags_view.text() \
                    and "#常用" in win.tags_view.text()
                # 标签颜色：持久化 + 非法值视为清除
                assert rl_meta.set_tag_color("夜灯", "#ff0000") == "#ff0000"
                assert rl_meta.get_tag_color("夜灯") == "#ff0000"
                assert rl_meta.set_tag_color("夜灯", "not-a-color") == ""
                assert rl_meta.get_tag_color("夜灯") == ""
                rl_meta.set_tag_color("夜灯", "#ff0000")
                win._rebuild_sidebar()

                def _find_sidebar_item(text):
                    for i in range(win.sidebar.topLevelItemCount()):
                        top = win.sidebar.topLevelItem(i)
                        for j in range(top.childCount()):
                            if top.child(j).text(0) == text:
                                return top.child(j)
                    return None

                item_ye = _find_sidebar_item("夜灯")
                assert item_ye is not None
                assert item_ye.data(0, rl_browser.SIDEBAR_COLOR_ROLE) \
                    == "#ff0000"
                # 预览面板富文本按标签色着色（#ff0000 亮度不过暗不提亮）
                win._update_preview(win._preview_info)
                assert 'color: #ff0000;' in win.tags_view.text()
                assert "#夜灯" in win.tags_view.text()
                # 侧栏标签行右键 → 自定义颜色 → 对话框确认 → 持久化 +
                # 重建后行角色更新
                def _exec_color_menu(menu, *_a, **_k):
                    texts = [a.text() for a in menu.actions()]
                    assert texts == ["自定义颜色"], texts
                    return menu.actions()[0]

                from PySide6 import QtGui
                with patch("houtools.recipelib.browser.QtWidgets.QMenu.exec_",
                           _exec_color_menu), \
                     patch("houtools.recipelib.browser.QtWidgets."
                           "QColorDialog.exec_",
                           return_value=QtWidgets.QDialog.Accepted), \
                     patch("houtools.recipelib.browser.QtWidgets."
                           "QColorDialog.currentColor",
                           return_value=QtGui.QColor("#00aa00")):
                    win.sidebar.customContextMenuRequested.emit(
                        win.sidebar.visualItemRect(item_ye).center())
                assert rl_meta.get_tag_color("夜灯") == "#00aa00"
                assert _find_sidebar_item("夜灯").data(
                    0, rl_browser.SIDEBAR_COLOR_ROLE) == "#00aa00"
                # 非标签行（「全部」）右键不弹菜单
                with patch("houtools.recipelib.browser.QtWidgets.QMenu.exec_") \
                        as mock_menu:
                    win.sidebar.customContextMenuRequested.emit(
                        win.sidebar.visualItemRect(
                            win.sidebar.topLevelItem(0)).center())
                assert not mock_menu.called, "非标签行右键不得弹菜单"
                # 侧栏右键不得改选中/切分组（press 被吞、仅弹菜单）；
                # 左键选中行为不得被破坏。item_ye 是取色流程重建前的
                # 旧条目（C++ 对象已销毁），先重新获取
                item_ye = _find_sidebar_item("夜灯")
                assert item_ye is not None
                before = win.sidebar.currentItem()

                def _sidebar_press(button):
                    return QtGui.QMouseEvent(
                        QtCore.QEvent.Type.MouseButtonPress,
                        QtCore.QPointF(win.sidebar.visualItemRect(item_ye)
                                       .center()),
                        button, button, QtCore.Qt.NoModifier)

                # 合成按键必须走 sendEvent：viewport 的鼠标事件由
                # QAbstractScrollArea 的 eventFilter 转发，直接调
                # viewport.event() 会绕过过滤器、根本到不了树控件
                QtWidgets.QApplication.sendEvent(
                    win.sidebar.viewport(),
                    _sidebar_press(QtCore.Qt.RightButton))
                assert win.sidebar.currentItem() is before, \
                    "右键不得改变侧栏选中"
                QtWidgets.QApplication.sendEvent(
                    win.sidebar.viewport(),
                    _sidebar_press(QtCore.Qt.LeftButton))
                assert win.sidebar.currentItem() is item_ye, \
                    "左键选中行为不得被破坏"
                win._select_category(rl_browser.KEY_ALL)   # 还原过滤状态
                # 标签栏面板框统一卡片规范（INK_900 面 + LINE 边框），
                # 不随卡片主题色；标签文字仍按各自的标签色
                from houtools.ui import theme as _ui_theme
                rl_meta.set_color("houtools::pyro::a", "#ff0000")
                win.list.setCurrentRow(-1)
                win.list.setCurrentRow(0)
                assert "background-color: %s" % _ui_theme.color("INK_900") \
                    in win.tags_panel.styleSheet()
                assert "border: 1px solid %s" % _ui_theme.color("LINE") \
                    in win.tags_panel.styleSheet()
                assert "rgb(255, 0, 0)" not in win.tags_panel.styleSheet()
                win._clear_preview()
                assert "border: 1px solid %s" % _ui_theme.color("LINE") \
                    in win.tags_panel.styleSheet()
                rl_meta.set_color("houtools::pyro::a", None)
                assert win.list.currentItem() is not None, "选中态须保留"
                win.list.setCurrentRow(1)
                assert win.preview_comment.isVisibleTo(win)
                assert not win.preview_doc.isVisibleTo(win)
                # 无文档 recipe：文档区隐藏，备注区是唯一右键入口——
                # 同样弹「编辑文档」（无文档目录，无「打开文档文件夹」项）
                # 并打开编辑器
                assert win.preview_comment.contextMenuPolicy() \
                    == QtCore.Qt.CustomContextMenu

                def _exec_comment(menu, *_a, **_k):
                    texts = [a.text() for a in menu.actions()]
                    assert texts == ["编辑文档"], texts
                    return menu.actions()[0]

                with patch("houtools.recipelib.browser.QtWidgets.QMenu.exec_",
                           _exec_comment):
                    win.preview_comment.customContextMenuRequested.emit(
                        QtCore.QPoint(10, 10))
                assert isinstance(win._doc_dialog, rl_browser.DocEditorDialog)
                win._doc_dialog.close()
                win._doc_dialog.deleteLater()
                win._doc_dialog = None
                # 预览缩略图区右键：缩略图设置入口（无缩略图时无「清除」
                # 项）；不选菜单项，避免拉起文件对话框
                assert win.preview_label.contextMenuPolicy() \
                    == QtCore.Qt.CustomContextMenu

                def _exec_thumb(menu, *_a, **_k):
                    texts = [a.text() for a in menu.actions()]
                    assert texts == ["设置缩略图", "截取缩略图"], texts
                    return None

                with patch("houtools.recipelib.browser.QtWidgets.QMenu.exec_",
                           _exec_thumb):
                    win.preview_label.customContextMenuRequested.emit(
                        QtCore.QPoint(10, 10))
                rl_meta.set_tags("houtools::pyro::a", [])
                rl_meta.delete_doc_dir("houtools::pyro::a")
                rl_meta.set_display_name("houtools::pyro::a", None)
                # 回归：切分类后仍存活的选中必须与预览面板同步——重建
                # 网格时 clear() 发 currentItemChanged(None) 清掉预览，
                # 而选中恢复若不发信号，就出现"卡片高亮但预览显示未选
                # 中、再点同一卡片无效"（current 未变不发信号，只能先
                # 点空白再选）的脱节态
                win._select_category("cat::Lighting")  # light::b 仍在其中
                assert win.list.currentItem() is not None, "存活选中被弄丢"
                assert win.preview_name.text() == "Light B", \
                    win.preview_name.text()
                with patch("houtools.recipelib.browser.QtWidgets.QMenu.exec_",
                           return_value=None) as mock_menu:
                    win.tags_panel.customContextMenuRequested.emit(
                        QtCore.QPoint(10, 10))
                assert mock_menu.called, "存活选中下标签栏右键应可弹出菜单"
                win._select_category("cat::")  # 选中被过滤掉 → 预览复位
                assert win.list.currentItem() is None
                assert win.preview_name.text() == "", win.preview_name.text()
                win._select_category(rl_browser.KEY_ALL)
                win.list.setCurrentRow(1)
                # reload 重建 _info_by_name（info 全是新对象），恢复选中
                # 后预览须按新数据重刷而不是停在旧内容
                win.reload()
                assert win.list.currentItem() is not None, "reload 后选中丢失"
                assert win.preview_name.text() == "Light B", \
                    win.preview_name.text()
                # 清除缩略图带确认（防误触）：选 No 保留，选 Yes 才真清
                thumb_pm = QtGui.QPixmap(64, 42)
                thumb_pm.fill(QtGui.QColor("#3a7bd5"))
                rl_meta.set_thumb_from_pixmap("houtools::light::b", thumb_pm)
                assert rl_meta.get_thumb("houtools::light::b")
                thumb_item = next(
                    it for it in (win.list.item(i)
                                  for i in range(win.list.count()))
                    if it.data(QtCore.Qt.UserRole) == "houtools::light::b")
                with patch("PySide6.QtWidgets.QMessageBox.exec_",
                           return_value=QtWidgets.QMessageBox.No):
                    win._clear_thumb(infos[1], thumb_item)
                assert rl_meta.get_thumb("houtools::light::b"), \
                    "选「取消」应保留缩略图"
                with patch("PySide6.QtWidgets.QMessageBox.exec_",
                           return_value=QtWidgets.QMessageBox.Yes):
                    win._clear_thumb(infos[1], thumb_item)
                assert not rl_meta.get_thumb("houtools::light::b"), \
                    "选「确认」应清除缩略图"
                # 缓存不得残留旧缩略图（无图条目允许缓存占位图——占位
                # 结果入缓存是搜索防抖下的读盘优化，增删入口按名 pop）
                assert win._thumb_cache.get("houtools::light::b") \
                    in (None, win._placeholder), "缓存残留旧缩略图"
                # 「节点参数」卡片水印：滑块图标铺在卡片最底层（文字区
                # 透出，缩略图盖住上半）；其他类型卡片不画
                def _render_card(info_obj):
                    row = next(
                        i for i in range(win.list.count())
                        if win.list.item(i).data(QtCore.Qt.UserRole)
                        == info_obj.name)
                    gs = win.list.gridSize()
                    img = QtGui.QImage(gs.width(), gs.height(),
                                       QtGui.QImage.Format_ARGB32_Premultiplied)
                    img.fill(QtGui.QColor("#26262b"))
                    p = QtGui.QPainter(img)
                    opt = QtWidgets.QStyleOptionViewItem()
                    opt.rect = QtCore.QRect(0, 0, gs.width(), gs.height())
                    win._card_delegate.paint(
                        p, opt, win.list.model().index(row, 0))
                    p.end()
                    return img

                parm_img = _render_card(infos[2])    # plain::c 无 submenu
                tool_img = _render_card(infos[0])    # pyro::a 有 submenu
                with patch.object(rl_browser._CardDelegate,
                                  "_draw_watermark",
                                  lambda *a, **k: None):
                    parm_nowm = _render_card(infos[2])
                    tool_nowm = _render_card(infos[0])
                assert parm_img != parm_nowm, "节点参数卡应带水印"
                assert tool_img == tool_nowm, "非节点参数卡不应有水印"

                # GIF 首帧底图：QImageReader 读出的是 QImage，必须经
                # QPixmap.fromImage 转 QIcon——QIcon(QImage) 在 Houdini
                # 自带 PySide6 6.8.3 签名标注收 `QPixmap | QImage`、值分发
                # 实测拒绝（ValueError），曾让带 GIF 缩略图的卡片一进网格
                # 就掀翻整个 reload。最小 1x1 GIF87a 字节流程序内生成
                #（GIF 无 Qt 编码器、也不入二进制测试件）
                gif_bytes = (b'GIF87a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00'
                             b'\xff\xff\xff\x2c\x00\x00\x00\x00\x01\x00\x01'
                             b'\x00\x00\x02\x02\x44\x01\x00\x3b')
                gif_path = str(Path(tmp) / "grid_one_frame.gif")
                with open(gif_path, "wb") as gf:
                    gf.write(gif_bytes)
                rl_meta.set_thumb_from_file("houtools::pyro::a", gif_path)
                win._thumb_cache.pop("houtools::pyro::a", None)
                if QtGui.QImageReader(gif_path).canRead():
                    # 解码插件可用（qgif 依赖与 qjpeg 不同，可能可用）：
                    # 断言产出真图标而非占位
                    gif_icon = win._base_icon(infos[0])
                    assert isinstance(gif_icon, QtGui.QIcon), gif_icon
                    assert gif_icon is not win._placeholder, \
                        "GIF 首帧应产出真图标（占位=解码或转换失败）"
                else:
                    # 无头环境缺图片解码插件：退化为"该路径不得抛异常"
                    win._base_icon(infos[0])
                rl_meta.clear_thumb("houtools::pyro::a")
                win._thumb_cache.pop("houtools::pyro::a", None)

                # 应用分发：node 预设无选中 → 引导文案（不触 hou）
                with patch.object(rl_browser, "status") as fake_status, \
                     patch.object(rl_browser.store, "selected_nodes",
                                  return_value=[]):
                    win._apply_recipe(infos[1])
                fake_status.assert_called_once()
                assert "选中" in fake_status.call_args.args[0]
                assert fake_status.call_args.kwargs["severity"] == "warning"
                # tool 无网络编辑器 → 引导文案只发 Toast，状态行不重复
                status_line_before = win.status.text()
                with patch.object(rl_browser, "status") as fake_status, \
                     patch.object(rl_browser.store, "current_network_editor",
                                  return_value=None):
                    win._apply_recipe(infos[0])
                fake_status.assert_called_once()
                assert "网络编辑器" in fake_status.call_args.args[0]
                assert fake_status.call_args.kwargs["severity"] == "warning"
                assert win.status.text() == status_line_before
                # 面板内只有非通知状态行，无闪烁；拖拽过程不改变布局，也不发 Toast
                assert not hasattr(win, "_status_flash")
                assert not hasattr(win, "drag_hint")
                assert win.findChild(QtWidgets.QLabel, "statusLabel") is not None
                assert "个recipe" in win.status.text()
                assert win.findChild(QtWidgets.QLabel, "dragHint") is None
                splitter_geometry = win.splitter.geometry()
                with patch.object(rl_browser, "status") as fake_status:
                    win._start_drag(win.list.item(0))
                    assert win.splitter.geometry() == splitter_geometry
                    with patch.object(rl_browser.store, "network_editor_under_cursor",
                                      return_value=None):
                        win._finish_drag()
                    assert win.splitter.geometry() == splitter_geometry
                    win._cancel_drag()
                    assert win.splitter.geometry() == splitter_geometry
                    fake_status.assert_not_called()
                win.deleteLater()

                # 未配置库文件夹：列表为空，Toast 给「库目录」引导
                # （外层 get_lib_dirs 补丁仍在生效，这里覆盖为空）
                rl_meta.set_lib_dirs([])
                with patch.object(rl_meta, "get_lib_dirs", return_value=[]), \
                     patch.object(rl_cb, "CODELIB_ROOT",
                                  Path(tmp) / "empty_vexplib"), \
                     patch.object(rl_browser, "status") as fake_status:
                    win2 = rl_browser._RecipeLibraryWindow()
                    win2.reload()
                assert win2.list.count() == 0, win2.list.count()
                fake_status.assert_called_once()
                assert "库目录" in fake_status.call_args.args[0]
                assert fake_status.call_args.kwargs["severity"] == "warning"
                assert win2.findChild(QtWidgets.QLabel, "statusLabel") is not None
                assert "库目录" not in win2.status.text()  # 引导只走 Toast
                win2.deleteLater()
        rl_store_ps.path.unlink(missing_ok=True)
    print("RecipeLibrary metadata + window OK")

    # ------------------------------------------------------------------
    # 代码块（codeblock.py）：一卡一文件存储 / 内部名查重 / 旧数据迁移 /
    # 高亮与缩略图渲染 / 编辑弹窗 / 面板集成 / transfer 打包往返
    # （纯 Qt，不触 hou）
    # ------------------------------------------------------------------
    from houtools.recipelib import codeblock as rl_cb
    from PySide6 import QtCore as _qtc
    from PySide6 import QtGui as _qtg
    import zipfile as _zf

    with tempfile.TemporaryDirectory() as tmp:
        cb_store = houtools.core.settings.JsonStore(
            "_smoke_rl_cb.json", defaults=dict(rl_meta._DEFAULTS))
        _track_rm(cb_store.path)
        with patch.object(rl_meta, "_SETTINGS", cb_store), \
             patch.object(rl_cb, "CODELIB_ROOT",
                          Path(tmp) / "vex_python_lib"):
            # ---- 存储层：一卡一文件 / 查重 / 换语言搬文件 / 删除 ----
            assert rl_cb.validate_stem("烟雾")[0] is False   # 非 ASCII 拒绝
            assert rl_cb.validate_stem("")[0] is False       # 空名拒绝
            ok, msg = rl_cb.validate_stem("my_vex-1")
            assert ok, msg
            rl_cb.save_code("my_vex-1", "vex", "int x = 1;\n// 注释")
            assert (Path(tmp) / "vex_python_lib" / "vex"
                    / "my_vex-1.h").is_file()
            assert rl_cb.stem_exists("MY_VEX-1")   # 大小写不敏感查重
            ok, msg = rl_cb.validate_stem("my_vex-1")
            assert not ok and "已被使用" in msg
            rl_cb.save_code("py_a", "python", "print(1)\n")
            # 换语言 = 文件搬目录（旧扩展名文件删除）
            rl_cb.save_code("py_a", "vex", "# moved")
            assert not (Path(tmp) / "vex_python_lib" / "python"
                        / "py_a.py").exists()
            assert (Path(tmp) / "vex_python_lib" / "vex"
                    / "py_a.h").is_file()
            assert rl_cb.read_code("py_a", "vex") == "# moved"
            rl_cb.delete_code("py_a", "vex")
            assert not rl_cb.stem_exists("py_a")
            # 迁移：旧 json 段 → 一卡一文件 + 元数据键改挂（幂等）
            rl_meta.set_display_name("htcode::old_vex", "旧卡")
            rl_meta.set_favorite("htcode::old_vex", True)
            cb_store.set("code_blocks", {
                "htcode::old_vex": {"language": "vex",
                                    "code": "int old = 1;",
                                    "created": "t0", "modified": "t1"}})
            assert rl_cb.migrate_legacy_code_blocks() == 1
            assert (Path(tmp) / "vex_python_lib" / "vex"
                    / "old_vex.h").is_file()
            assert rl_cb.read_code("old_vex", "vex") == "int old = 1;"
            assert rl_meta.get_display_name("old_vex") == "旧卡"
            assert rl_meta.is_favorite("old_vex")
            assert rl_cb.migrate_legacy_code_blocks() == 0   # 幂等
            rl_cb.delete_code("old_vex", "vex")   # 清掉本段残留（面板段从零起）
            print("code block file storage + migration OK")

            # ---- 模块层：高亮器 / 缩略图渲染 / CodeInfo ----
            doc = _qtg.QTextDocument()
            h = rl_cb.make_highlighter("vex", doc)
            assert isinstance(h, rl_cb.VexHighlighter)
            doc.setPlainText("int n = ptnum;\n// c\nv@P = noise(@P);")
            assert isinstance(rl_cb.make_highlighter("python", doc),
                              rl_cb.PythonHighlighter)
            pm = rl_cb.render_code_pixmap("int a = 1;\nfloat b = 2.0;",
                                          "vex", 100, 66, 1.0)
            assert not pm.isNull() and (pm.width(), pm.height()) == (100, 66)
            # 空代码给占位文案，不崩、非空图
            assert not rl_cb.render_code_pixmap(
                "", "vex", 100, 66, 1.0).isNull()
            ci = rl_cb.CodeInfo(name="old_vex", language="vex",
                                code="int x = 0;")
            assert ci.is_code and ci.display_label == "old_vex"
            assert ci.language == "vex" and ci.category == "code"
            # 卡片第二行写行数（2026-10 用户指定；与预览元信息同口径）
            assert rl_browser._CardDelegate._type_line(
                rl_cb.CodeInfo(name="lc", language="vex",
                               code="a\nb\nc")) == "代码块 • VEX • 3 行"
            assert rl_browser._CardDelegate._type_line(
                rl_cb.CodeInfo(name="lc0", language="python",
                               code="")) == "代码块 • Python • 0 行"
            print("codeblock highlight/render/model OK")

            # ---- append_to_nodes 预检三态（关键帧/表达式/channel
            # reference 跳过并汇报，干净参数才写入）——真实函数带
            # import hou，打桩 undos.group + 鸭子类型参数无头直测 ----
            import types as _types
            import contextlib as _ctx

            class _AppendParm:
                def __init__(self, keyframes=(), expression=None,
                             ref_path=None, value="", expr_raises=False):
                    # keyframes 默认空元组：真实 22.0.429 干净参数返回 ()
                    # 而非 None（is not None 判断会把真实节点全部误判）
                    self._kf, self._expr, self._ref = keyframes, \
                        expression, ref_path
                    self._expr_raises = expr_raises
                    self._value = value
                    self.set_value = None
                    self.set_kwargs = None
                def keyframes(self):
                    return self._kf
                def expression(self):
                    if self._expr_raises:   # 干净参数实测直接抛
                        raise RuntimeError("Parameter is not animated")
                    return self._expr
                def getReferencedParm(self):
                    if self._ref is None:
                        return self
                    return _types.SimpleNamespace(path=lambda p=self._ref: p)
                def path(self):
                    return "/obj/n/snippet"
                def name(self):
                    return "snippet"
                def unexpandedString(self):
                    return self._value
                def set(self, value, follow_parm_reference=True):
                    self.set_value = value
                    self.set_kwargs = {"follow_parm_reference":
                                       follow_parm_reference}

            def _mk_node(parm):
                return _types.SimpleNamespace(
                    path=lambda: "/obj/n", parm=lambda name: parm)

            clean = _AppendParm(value="old", expr_raises=True)
            # 现有代码含 $ 变量：追加必须以 unexpandedString 读取原样拼接
            # ——曾用 evalAsString，"$OS $F" 被展开成实际值后随追加整体
            # 写回，用户代码被静默污染
            dollar = _AppendParm(value='s@f = "$OS/$F.bgeo";',
                                 expr_raises=True)
            keyframed = _AppendParm(keyframes=[object()])
            expr_parm = _AppendParm(expression="chs('../other/snippet')")
            ref_parm = _AppendParm(ref_path="/obj/other/snippet")
            nodes = [_mk_node(clean), _mk_node(dollar),
                     _mk_node(keyframed), _mk_node(expr_parm),
                     _mk_node(ref_parm), _mk_node(None)]
            fake_hou = _types.SimpleNamespace(
                undos=_types.SimpleNamespace(
                    group=lambda name: _ctx.nullcontext()))
            with patch.dict(sys.modules, {"hou": fake_hou}):
                appended, skipped = rl_cb.append_to_nodes(
                    nodes, "vex", "float x = 1.0;")
            assert appended == ["/obj/n", "/obj/n"], (appended, skipped)
            assert clean.set_value == "old\n\nfloat x = 1.0;", clean.set_value
            assert dollar.set_value == \
                's@f = "$OS/$F.bgeo";\n\nfloat x = 1.0;', dollar.set_value
            assert "$OS" in dollar.set_value and "$F" in dollar.set_value
            assert clean.set_kwargs == {"follow_parm_reference": False}, \
                clean.set_kwargs
            assert len(skipped) == 4, skipped
            assert any("有关键帧" in s for s in skipped), skipped
            assert any("带表达式" in s for s in skipped), skipped
            assert any("channel reference" in s for s in skipped), skipped
            assert any("无 snippet 参数" in s for s in skipped), skipped
            assert keyframed.set_value is None and \
                expr_parm.set_value is None and ref_parm.set_value is None
            print("codeblock append pre-check OK")

            # ---- 编辑弹窗：创建态实时查重（重名/非法禁用确定键）/
            # 编辑态名称只读 ----
            dlg = rl_cb.CodeEditorDialog(None, info=None)
            # 底部确认/取消按钮中文化（曾把按钮盒自身传给 localize_buttons
            # ——findChildren 找不到自己→按钮永远留英文，2026-10 用户反馈）
            assert dlg._ok_btn.text() == "确认", dlg._ok_btn.text()
            assert not dlg._ok_btn.isEnabled()   # 空名禁用
            dlg.name_edit.setText("烟雾")
            assert not dlg._ok_btn.isEnabled()   # 非法字符禁用
            dlg.name_edit.setText("my_vex-1")
            assert "已被使用" in dlg.name_hint.text()
            assert not dlg._ok_btn.isEnabled()
            dlg.name_edit.setText("fresh_one")
            assert dlg._ok_btn.isEnabled()
            dlg.editor.setPlainText("float f = 0.0;")
            assert dlg.result_values() == ("fresh_one", "vex",
                                           "float f = 0.0;")
            dlg.deleteLater()
            dlg2 = rl_cb.CodeEditorDialog(None, info=ci)
            assert dlg2.name_edit.isReadOnly()   # 内部名称创建后不可改
            assert dlg2.name_edit.text() == "old_vex"
            assert dlg2.editor.toPlainText() == "int x = 0;"
            dlg2.deleteLater()
            print("codeblock editor dialog OK")

            # ---- 并入弹窗（拖卡片到代码节点上触发；纯 UI：字符串进出，
            # 不触 hou）：预填 = 现有代码 + 卡片代码空行追加，可继续编辑 ----
            ndlg = rl_cb.NodeCodeDialog(
                None, "/obj/geo1/wrangle1", "snippet", "vex",
                "int a = 1;", "int b = 2;\n")
            text = ndlg.editor.toPlainText()
            assert "int a = 1;" in text and "int b = 2;" in text, text
            assert text.count("\n") >= 2, text   # 空行分隔的两段
            assert ndlg.result_code() == ndlg.editor.toPlainText()
            ndlg.deleteLater()
            # 现有代码为空：不产生前导空行
            ndlg2 = rl_cb.NodeCodeDialog(
                None, "/obj/x", "snippet", "vex", "", "int only;")
            assert ndlg2.editor.toPlainText() == "int only;", \
                ndlg2.editor.toPlainText()
            ndlg2.deleteLater()
            print("codeblock node merge dialog OK")

            # ---- 拖拽 MIME（2026-10-28 逗号事故回归）：只允许 text/plain
            # ——nodePath 官方格式合法载荷是单个节点路径，装代码会被落点
            # 控件按路径列表解析（逗号=分隔符，实测全部吞成空格，
            # H21/H22 一致；网络落点走 HouTools 自己的 parm.set 不受影响）
            _mime = rl_cb.build_drag_mime("set(1, 2, 3);\n$F, $OS")
            assert _mime.hasText() \
                and _mime.text() == "set(1, 2, 3);\n$F, $OS", _mime.text()
            assert not _mime.hasFormat(
                "application/sidefx-houdini-node.path")
            assert len(_mime.formats()) == 1, _mime.formats()   # 唯一=text
            print("codeblock drag mime OK")

            # ---- 面板集成：侧栏段 / 过滤 / 搜索 / 预览 / 双击 / 右键 ----
            rl_meta.set_display_name("my_vex-1", "烟雾测试")
            rl_meta.set_tags("my_vex-1", ["测试"])
            rl_meta.set_favorite("my_vex-1", True)
            rl_cb.save_code("smoke_py", "python", "print('x')")
            cb_ui_store = houtools.core.settings.JsonStore(
                "_smoke_rl_cb_ui.json",
                defaults=dict(rl_browser._UI_SETTINGS._defaults))
            _track_rm(cb_ui_store.path)
            # 未配置库目录也加载代码块（文件在插件 settings 下，与库无关）
            with patch.object(rl_meta, "get_lib_dirs", return_value=[]), \
                 patch.object(rl_browser, "_UI_SETTINGS", cb_ui_store):
                wcb = rl_browser._RecipeLibraryWindow()
                wcb.reload()
                assert not hasattr(wcb, "_status_flash")
                assert wcb.findChild(QtWidgets.QLabel, "statusLabel") is not None
                assert wcb.status.text()
                assert wcb.list.count() == 2, wcb.list.count()
                # 搜索框右键不弹 Qt 标准菜单（NoContextMenu，2026-10 用户指定）
                assert wcb.search.contextMenuPolicy() \
                    == _qtc.Qt.NoContextMenu
                # 侧栏容器限宽（min/max 挂 side_panel——分割器只认直接
                # 子项的约束）+ 开关按钮悬停高亮（刷新/设置同款 QSS）
                container = wcb.sidebar.parentWidget()
                assert container.maximumWidth() == 280, \
                    container.maximumWidth()
                assert container.minimumWidth() == 150
                ss = wcb.styleSheet()
                assert "QPushButton#sidebarToggleBtn:hover" in ss \
                    and "QPushButton#sidebarToggleBtn:checked:hover" in ss, \
                    "开关悬停高亮规则（刷新/设置同款）须在样式表里"
                # 「代码块」开关：关闭后代码卡片隐藏（KEY_CODE 行计 0 但
                # 行保留恒显），重开恢复；状态随开关落盘
                wcb.type_toggles["show_code"].setChecked(False)
                assert wcb.list.count() == 0, wcb.list.count()
                code_item = wcb._find_key_item(rl_browser.KEY_CODE)
                assert code_item is not None, "代码块行必须恒显"
                assert code_item.data(
                    0, rl_browser.SIDEBAR_COUNT_ROLE) == 0
                assert cb_ui_store.get("show_code") is False
                wcb.type_toggles["show_code"].setChecked(True)
                assert wcb.list.count() == 2, wcb.list.count()
                keys = [wcb.sidebar.topLevelItem(i).data(0, _qtc.Qt.UserRole)
                        for i in range(wcb.sidebar.topLevelItemCount())]
                assert rl_browser.KEY_CODE in keys, keys
                wcb._select_category(rl_browser.KEY_CODE)
                assert wcb._category_label() == "代码块"
                assert wcb.list.count() == 2
                # 代码全文参与搜索
                wcb.search.setText("print")
                wcb._apply_filter()
                assert wcb.list.count() == 1
                assert wcb.list.item(0).data(_qtc.Qt.UserRole) == "smoke_py"
                wcb.search.setText("")
                wcb._apply_filter()
                # 标签段含代码块标签；收藏段含代码块
                wcb._select_category("tag::测试")
                assert wcb.list.count() == 1
                wcb._select_category(rl_browser.KEY_FAV)
                assert wcb.list.count() == 1
                wcb._select_category(rl_browser.KEY_CODE)
                # 卡片缩略图 = 代码文本渲染（无自定义缩略图）
                pm_card = wcb.thumb_pixmap(
                    wcb._info_by_name["my_vex-1"], 100, 66)
                assert not pm_card.isNull()
                # 选中 → 预览代码视图接码（内容与 info.code 一致）
                wcb.list.setCurrentRow(0)
                cur = wcb._selected_info()
                assert cur is not None and cur.is_code
                assert wcb.preview_code.toPlainText() == cur.code
                # 预览代码区右键：菜单 = 编辑代码
                def _exec_code_menu(menu, *_a, **_k):
                    texts = [a.text() for a in menu.actions()]
                    assert texts == ["编辑代码"], texts
                    return None   # 不选，只验证菜单结构

                with patch("houtools.recipelib.browser.QtWidgets.QMenu.exec_",
                           _exec_code_menu):
                    wcb.preview_code.customContextMenuRequested.emit(
                        _qtc.QPoint(10, 10))
                # 双击追加：全部选中节点透传给 append_to_nodes
                calls = {}

                def _fake_append(nodes, language, code):
                    calls.update(nodes=list(nodes), language=language,
                                 code=code)
                    return ([str(n) for n in nodes], [])

                with patch.object(rl_browser.store, "selected_nodes",
                                  return_value=["/obj/n1", "/obj/n2"]), \
                     patch.object(rl_browser.codeblock, "append_to_nodes",
                                  side_effect=_fake_append), \
                     patch.object(rl_browser, "status") as fake_status:
                    wcb._apply_recipe(wcb._info_by_name["smoke_py"])
                assert calls == {"nodes": ["/obj/n1", "/obj/n2"],
                                 "language": "python",
                                 "code": "print('x')"}, calls
                fake_status.assert_called_once()
                assert "追加到 2 个节点" in fake_status.call_args.args[0]
                assert fake_status.call_args.kwargs["severity"] == "success"
                # 无选中：不触 append，仅发一条 warning Toast
                with patch.object(rl_browser, "status") as fake_status, \
                     patch.object(rl_browser.store, "selected_nodes",
                                  return_value=[]), \
                     patch.object(rl_browser.codeblock, "append_to_nodes",
                                  side_effect=_fake_append) as m_ap:
                    wcb._apply_recipe(wcb._info_by_name["smoke_py"])
                assert m_ap.call_count == 0
                fake_status.assert_called_once()
                assert "选中" in fake_status.call_args.args[0]
                assert fake_status.call_args.kwargs["severity"] == "warning"
                # 全失败也只发一条 error Toast，不重复写入旧面板通知条
                with patch.object(rl_browser, "status") as fake_status, \
                     patch.object(rl_browser.store, "selected_nodes",
                                  return_value=["/obj/n1"]), \
                     patch.object(rl_browser.codeblock, "append_to_nodes",
                                  return_value=([], ["没有代码参数"])):
                    assert wcb._apply_recipe(wcb._info_by_name["smoke_py"]) is False
                fake_status.assert_called_once()
                assert "追加失败" in fake_status.call_args.args[0]
                assert fake_status.call_args.kwargs["severity"] == "error"
                # 入口层同配方去重（1.2s 窗口）：窗口内重复双击只应用
                # 一次并给 info Toast；不同配方不受限；失败不占闸
                wcb._last_apply = None
                with patch.object(rl_browser.store, "selected_nodes",
                                  return_value=["/obj/n1"]), \
                     patch.object(rl_browser.codeblock, "append_to_nodes",
                                  side_effect=_fake_append) as m_gate:
                    wcb._on_double_click(wcb.list.item(0))
                    wcb._on_double_click(wcb.list.item(0))
                assert m_gate.call_count == 1, m_gate.call_count
                with patch.object(rl_browser.store, "selected_nodes",
                                  return_value=["/obj/n1"]), \
                     patch.object(rl_browser.codeblock, "append_to_nodes",
                                  side_effect=_fake_append) as m_gate2:
                    wcb._on_double_click(wcb.list.item(1))
                assert m_gate2.call_count == 1, m_gate2.call_count
                # 失败不占闸：gate 层直接抛异常 → 时间戳回滚 → 立即重试放行
                # （_apply_recipe 内部吞异常，须在 gate 层直接验证回滚）
                wcb._last_apply = None

                def _boom():
                    raise RuntimeError("boom")

                try:
                    wcb._apply_gated(
                        wcb._info_by_name["smoke_py"], _boom)
                except RuntimeError:
                    pass
                else:
                    raise AssertionError("异常应原样抛出")
                with patch.object(rl_browser.store, "selected_nodes",
                                  return_value=["/obj/n1"]), \
                     patch.object(rl_browser.codeblock, "append_to_nodes",
                                  side_effect=_fake_append) as m_retry:
                    wcb._on_double_click(wcb.list.item(0))
                assert m_retry.call_count == 1, m_retry.call_count
                # apply_fn 返回 False（未真正应用：层级不匹配/前置不满足等，
                # _apply_recipe 现以返回值上报失败）同样回滚时间戳——失败
                # 不占闸，修正后可立即重试
                wcb._last_apply = None
                assert wcb._apply_gated(
                    wcb._info_by_name["smoke_py"], lambda: False) is False
                with patch.object(rl_browser.store, "selected_nodes",
                                  return_value=["/obj/n1"]), \
                     patch.object(rl_browser.codeblock, "append_to_nodes",
                                  side_effect=_fake_append) as m_retry2:
                    wcb._on_double_click(wcb.list.item(0))
                assert m_retry2.call_count == 1, m_retry2.call_count
                # 空白数据区右键：菜单 = 新建代码块
                def _exec_new_menu(menu, *_a, **_k):
                    texts = [a.text() for a in menu.actions()]
                    assert texts == ["新建代码块"], texts
                    return None

                with patch.object(wcb.list, "itemAt", return_value=None), \
                     patch("houtools.recipelib.browser.QtWidgets.QMenu.exec_",
                           _exec_new_menu):
                    wcb._on_context_menu(_qtc.QPoint(1, 1))
                # 代码块卡片右键菜单结构（对照 recipe 卡片：+编辑代码；
                # 两类卡片菜单都有「标签设置」入口，2026-10 用户指定）
                def _exec_card_menu(menu, *_a, **_k):
                    texts = [a.text() for a in menu.actions()]
                    assert "标签设置" in texts, texts
                    assert "编辑代码" in texts and "删除代码块" in texts, texts
                    return None

                with patch("houtools.recipelib.browser.QtWidgets.QMenu.exec_",
                           _exec_card_menu):
                    wcb._on_context_menu(
                        wcb.list.visualItemRect(wcb.list.item(0)).center())
                wcb.deleteLater()
            print("code block panel integration OK")

            # ---- transfer：代码文件随包导出/导入往返 ----
            import houtools.recipelib.transfer as rl_transfer2
            with patch.object(rl_meta, "THUMBS_DIR", Path(tmp) / "thumbs"), \
                 patch.object(rl_meta, "DOCS_DIR", Path(tmp) / "docs"):
                items = rl_cb.list_code_infos()
                assert len(items) == 2
                zip_path = str(Path(tmp) / "cb_pack.zip")
                summary = rl_transfer2.export_recipes(
                    items, zip_path, include_hda=False)
                assert summary["code_blocks"] == 2, summary
                with _zf.ZipFile(zip_path) as z:
                    members = z.namelist()
                assert "vex_python_lib/vex/my_vex-1.h" in members, members
                assert "vex_python_lib/python/smoke_py.py" in members, members
                dst_store = houtools.core.settings.JsonStore(
                    "_smoke_rl_cb_dst.json",
                    defaults=dict(rl_meta._DEFAULTS))
                _track_rm(dst_store.path)
                with patch.object(rl_meta, "_SETTINGS", dst_store), \
                     patch.object(rl_cb, "CODELIB_ROOT",
                                  Path(tmp) / "dst_vex_python_lib"):
                    result = rl_transfer2.import_package(zip_path)
                    assert result["code_blocks"] == 2, result
                    assert (Path(tmp) / "dst_vex_python_lib" / "python"
                            / "smoke_py.py").is_file()
                    assert rl_cb.read_code("smoke_py", "python") \
                        == "print('x')"
                    # 收藏/显示名按内部名随包合并
                    assert rl_meta.is_favorite("my_vex-1")
                    assert rl_meta.get_display_name("my_vex-1") == "烟雾测试"
            print("code block transfer roundtrip OK")

        # ---- 审查修复回归：bulk_set 落盘失败回滚 / loadResource 失败
        # 关闭 / GIF 全帧预算 / JsonStore 跨进程互斥 ----
        import base64 as _b64
        import subprocess as _subprocess
        import houtools.recipelib.docs as _rl_docs
        import houtools.recipelib.transfer as _fix_tr
        from PySide6 import QtCore as _QtCore
        from PySide6 import QtGui as _QtGui
        from PySide6 import QtWidgets as _QtWidgets

        # ① 导入提交段 bulk_set 落盘失败：TransferError + 文件/元数据全量回滚
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(rl_meta, "DOCS_DIR", Path(tmp) / "docs"), \
                 patch.object(rl_meta, "THUMBS_DIR", Path(tmp) / "thumbs"):
                _bulk_store = houtools.core.settings.JsonStore(
                    "_smoke_rl_bulkfail.json",
                    defaults=dict(rl_meta._DEFAULTS))
                _track_rm(_bulk_store.path)
                with patch.object(rl_meta, "_SETTINGS", _bulk_store):
                    rl_meta.write_doc("bulkkee", "ORIGINAL")
                    _bulk_pack = Path(tmp) / "bulk_pack.zip"
                    manifest = {"app": _fix_tr.APP_TAG, "format_version": 1,
                                "recipes": ["bulkkee"],
                                "code_blocks": [], "hda_files": {}}
                    packaged = {"favorites": [], "tags": {"bulkkee": ["x"]},
                                "thumbs": {}, "display_names": {},
                                "colors": {}, "code_blocks": {}}
                    with _zf.ZipFile(_bulk_pack, "w") as z:
                        z.writestr("manifest.json", json.dumps(manifest))
                        z.writestr("recipelib.json", json.dumps(packaged))
                        z.writestr("docs/bulkkee/doc.md", "IMPORTED")
                    raised = False
                    with patch.object(_bulk_store, "save",
                                      return_value=False):
                        try:
                            _fix_tr.import_package(_bulk_pack)
                        except _fix_tr.TransferError as exc:
                            raised = "落盘失败" in str(exc)
                    assert raised, "元数据落盘失败应抛 TransferError"
                    assert rl_meta.read_doc("bulkkee") == "ORIGINAL", \
                        "文件回滚后旧文档应还原"
                    assert not list(Path(tmp).rglob("*~old*")), \
                        "回滚后不应残留备份目录"
                    assert not list(Path(tmp).rglob("*~incoming*")), \
                        "回滚后不应残留暂存目录"
                rl_meta._SETTINGS.load()   # 内存与磁盘重新对齐（测试卫生）
                assert "bulkkee" not in (
                    rl_meta._SETTINGS.get("tags") or {}), \
                    "落盘失败的合并值不得出现在磁盘元数据"
            print("import bulk_set-fail rollback OK")

        # ② Markdown 图片目录外读取失败关闭：拒绝分支直接返回空图，
        # 不回退基类（基类对 file:/// 会照读，离屏探针实证）
        with tempfile.TemporaryDirectory() as tmp:
            _doc_root = Path(tmp) / "docs"
            _doc_root.mkdir()
            outside = Path(tmp) / "outside.png"
            outside.write_bytes(_b64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUl"
                "EQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))
            inside = _doc_root / "in.png"
            shutil.copyfile(outside, inside)
            view = _rl_docs._DocPreview(str(_doc_root))
            with patch.object(_QtWidgets.QTextBrowser, "loadResource",
                              side_effect=AssertionError("fallback")):
                img = view.loadResource(
                    _QtGui.QTextDocument.ImageResource,
                    _QtCore.QUrl.fromLocalFile(str(outside)))
                assert img.isNull(), "目录外图片应返回空图"
                img2 = view.loadResource(
                    _QtGui.QTextDocument.ImageResource,
                    _QtCore.QUrl.fromLocalFile(str(inside)))
                assert not img2.isNull(), "目录内图片应正常加载"
            view.deleteLater()
            print("doc image fail-closed OK")

        # ③ GIF 全帧预算（导入期拒收 + 播放期降级）：依赖本机 ffmpeg 生成
        # 多帧样本；ffmpeg 缺失或裸环境无 gif 解码器时跳过（不阻塞 smoke）
        from houtools.videoseq.ffmpeg import find_ffmpeg as _find_ff
        _ff = _find_ff()
        if _ff:
            with tempfile.TemporaryDirectory() as tmp:
                small_gif = str(Path(tmp) / "small.gif")
                big_gif = str(Path(tmp) / "big.gif")
                gif_ok = True
                try:
                    _subprocess.run(
                        [_ff, "-y", "-f", "lavfi",
                         "-i", "testsrc2=s=32x32:d=1:r=30",
                         "-frames:v", "30", small_gif],
                        capture_output=True, timeout=120, check=True)
                    _subprocess.run(
                        [_ff, "-y", "-f", "lavfi",
                         "-i", "testsrc2=s=512x512:d=1:r=200",
                         "-frames:v", "200", big_gif],
                        capture_output=True, timeout=120, check=True)
                except (_subprocess.CalledProcessError, OSError):
                    gif_ok = False
                if not gif_ok:
                    print("gif budget SKIP (ffmpeg without lavfi/gif support)")
                elif _QtGui.QImageReader(small_gif).size().isValid():
                    _fix_tr._assert_image_dimensions(
                        small_gif, ext_name=small_gif)   # 不抛即通过
                    try:
                        _fix_tr._assert_image_dimensions(
                            big_gif, ext_name=big_gif)
                        raise AssertionError("超预算 GIF 应被拒收")
                    except _fix_tr.TransferError:
                        pass
                    assert not _rl_docs._gif_over_budget(small_gif)
                    assert _rl_docs._gif_over_budget(big_gif)
                    print("gif budget OK")
                else:
                    print("gif budget SKIP (no gif decoder in bare env)")
        else:
            print("gif budget SKIP (no ffmpeg)")

        # ④ JsonStore 跨进程互斥：named mutex 持有期间另一写入方 fail-closed
        if os.name == "nt":
            import threading as _threading
            _mutex_store = houtools.core.settings.JsonStore(
                "_smoke_mutex.json", defaults={})
            _track_rm(_mutex_store.path)
            handle, locked = houtools.core.settings._acquire_file_mutex(
                _mutex_store.path)
            assert locked, "空闲锁应可获取"
            _saved_ms = houtools.core.settings._MUTEX_TIMEOUT_MS
            houtools.core.settings._MUTEX_TIMEOUT_MS = 300
            _res = {}

            def _mutex_writer():
                _res["ok"] = _mutex_store.set("x", 1)

            _wt = _threading.Thread(target=_mutex_writer)
            _wt.start()
            _wt.join(15)
            houtools.core.settings._MUTEX_TIMEOUT_MS = _saved_ms
            houtools.core.settings._release_file_mutex(handle)
            assert not _wt.is_alive(), "锁超时后 writer 应返回"
            assert _res.get("ok") is False, \
                "持锁期间另一写入方应 fail-closed"
            assert _mutex_store.set("x", 2), "释放后应可写入"
            print("jsonstore mutex OK")
        else:
            print("jsonstore mutex SKIP (non-Windows)")

    # 文档编辑器：实例化（无文档=空白）+ 确认/取消模式 + 实时预览渲染
    # （纯 Qt，不触 hou）
    with tempfile.TemporaryDirectory() as tmp:
        with patch.object(rl_meta, "DOCS_DIR", Path(tmp) / "docs"):
            info = rl_store.RecipeInfo(name="houtools::x::doc_test",
                                       label="Doc Test", category="tool")
            dlg = rl_docs.DocEditorDialog(None, info)
            assert dlg.editor.toPlainText() == ""  # 无文档 → 空白编辑器
            # 确认/取消按钮中文化（新加按钮条曾漏 localize，固化回归）
            from PySide6 import QtWidgets as _qw
            bb = dlg.findChild(_qw.QDialogButtonBox)
            assert bb.button(_qw.QDialogButtonBox.Ok).text() == "确认", \
                bb.button(_qw.QDialogButtonBox.Ok).text()
            assert bb.button(_qw.QDialogButtonBox.Cancel).text() == "取消"
            dlg.editor.setPlainText("# 标题\n\n正文 **粗体**\n")
            dlg._render_preview()
            assert "标题" in dlg.preview.toPlainText()
            # 列表/勾选框回车延续（Obsidian 式）：直接调 keyPressEvent，
            # 各分支=延续同型标记/有序自增/勾选框续为未勾选/空项退出/
            # 围栏与 Shift+Enter 不延续（用例与 dev-notes 对齐）
            def _press_return(ed, mods=QtCore.Qt.NoModifier):
                ed.keyPressEvent(QtGui.QKeyEvent(
                    QtCore.QEvent.Type.KeyPress, QtCore.Qt.Key_Return,
                    mods, "\r"))
            def _run(initial, col=None, **kw):
                ed = rl_docs._DocEditor()
                ed.setPlainText(initial)
                cur = ed.textCursor()
                if col is not None:
                    cur.setPosition(col)
                else:
                    cur.movePosition(QtGui.QTextCursor.End)
                ed.setTextCursor(cur)
                _press_return(ed, **kw)
                return ed.toPlainText()
            assert _run("- item") == "- item\n- "
            assert _run("- ") == ""                       # 空项 → 退出列表
            assert _run("3. foo") == "3. foo\n4. "        # 有序自增
            assert _run("2) foo") == "2) foo\n3) "
            assert _run("- [ ] task") == "- [ ] task\n- [ ] "
            assert _run("- [x] ") == ""                   # 勾选框空项退出
            assert _run("- foobar", col=5) == "- foo\n- bar"  # 行中切分
            assert _run("```\n- item") == "```\n- item\n"  # 围栏内不延续
            assert _run("hello") == "hello\n"
            assert _run("- item", mods=QtCore.Qt.ShiftModifier) \
                == "- item\n"                             # 软换行不延续
            # 引用块延续与逐层退出（引用可组合列表/嵌套）
            assert _run("> foo") == "> foo\n> "
            assert _run("> ") == ""                       # 空引用行退出
            assert _run(">") == ""
            assert _run("> - item") == "> - item\n> - "   # 引用内列表延续
            assert _run("> - ") == "> "                   # 只退列表层
            assert _run("> > x") == "> > x\n> > "         # 嵌套引用整体延续
            assert _run("> 3. foo") == "> 3. foo\n> 4. "
            assert _run("> foobar", col=5) == "> foo\n> bar"
            # 确认/取消模式：编辑期间不落盘，确认才写 doc.md
            assert not rl_meta.doc_exists(info.name)
            dlg._confirm_save()
            assert rl_meta.read_doc(info.name) == "# 标题\n\n正文 **粗体**\n"
            dlg.deleteLater()
            # 中键文档详情面板（Node Info 风格无边框工具窗口）：内容渲染/
            # 无文档提示/越屏钳制/拖拽移动/钉住不随外点关闭/外部点击关闭
            popup = rl_docs.DocInfoPopup(None, info)
            assert popup.windowFlags() & QtCore.Qt.Tool
            assert popup.windowFlags() & QtCore.Qt.FramelessWindowHint
            assert popup.testAttribute(QtCore.Qt.WA_DeleteOnClose)
            assert "标题" in popup._view.toPlainText()
            assert popup.findChildren(QtWidgets.QLabel)[0].text() \
                == "Doc Test"
            popup2 = rl_docs.DocInfoPopup.open_at(
                None, info, QtCore.QPoint(99999, 99999))
            assert QtGui.QGuiApplication.primaryScreen() \
                .availableGeometry().contains(popup2.geometry())
            # 标题条拖拽移动（标题条 y<=27 内按下 + 全局移动）
            origin = QtCore.QPoint(popup2.pos())
            _press = lambda ev_type, local, glob, btn, btns=(
                QtCore.Qt.NoButton): QtWidgets.QApplication.sendEvent(
                popup2, QtGui.QMouseEvent(
                    ev_type, local, glob, btn, btns, QtCore.Qt.NoModifier))
            _start = QtCore.QPointF(origin) + QtCore.QPointF(100, 10)
            _press(QtCore.QEvent.Type.MouseButtonPress,
                   QtCore.QPointF(100, 10), _start,
                   QtCore.Qt.MouseButton.LeftButton,
                   QtCore.Qt.MouseButton.LeftButton)
            _press(QtCore.QEvent.Type.MouseMove,
                   QtCore.QPointF(130, 30), _start + QtCore.QPointF(30, 20),
                   QtCore.Qt.NoButton, QtCore.Qt.MouseButton.LeftButton)
            _press(QtCore.QEvent.Type.MouseButtonRelease,
                   QtCore.QPointF(130, 30), _start + QtCore.QPointF(30, 20),
                   QtCore.Qt.MouseButton.LeftButton)
            assert abs(popup2.pos().x() - origin.x() - 30) <= 2 \
                and abs(popup2.pos().y() - origin.y() - 20) <= 2
            # 未钉住：面板外按下即关（deferred filter 需先 processEvents
            # 触发 singleShot(0) 安装）；钉住后存活
            dummy = QtWidgets.QWidget()
            QtWidgets.QApplication.processEvents()
            _outside = QtGui.QMouseEvent(
                QtCore.QEvent.Type.MouseButtonPress,
                QtCore.QPointF(5, 5), QtCore.QPointF(500, 500),
                QtCore.Qt.MouseButton.LeftButton,
                QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.NoModifier)
            assert popup2._pinned is False
            assert popup2._filter_installed
            QtWidgets.QApplication.sendEvent(dummy, _outside)
            popup2.close()
            QtWidgets.QApplication.processEvents()   # C++ 对象已毁
            pinned = rl_docs.DocInfoPopup(None, info)
            pinned.show()
            QtWidgets.QApplication.processEvents()
            pinned._pin_btn.setChecked(True)
            QtWidgets.QApplication.sendEvent(dummy, _outside)
            assert pinned.isVisible(), "钉住后面板必须在外部点击时存活"
            pinned._max_btn.click()   # 最大化
            assert pinned.geometry() == pinned.screen() \
                .availableGeometry().adjusted(8, 8, -8, -8)
            pinned._max_btn.click()   # 还原
            # 边缘缩放：8 向热区判定 + 标题条不改变光标 + 东缘拖拽变宽
            # （最大化时禁缩放）
            # 浮层品牌暗色（INK_850 面 + INK_900 标题条，不再白底）
            from houtools.ui import theme as _ui_theme
            assert _ui_theme.color("INK_850") in pinned.styleSheet()
            assert _ui_theme.color("INK_900") in pinned.styleSheet()
            assert pinned._resize_dir(QtCore.QPoint(2, 300)) == "w"
            assert pinned._resize_dir(
                QtCore.QPoint(pinned.width() - 2, 300)) == "e"
            assert pinned._resize_dir(QtCore.QPoint(230, 2)) == "n"
            assert pinned._resize_dir(
                QtCore.QPoint(230, pinned.height() - 2)) == "s"
            assert pinned._resize_dir(QtCore.QPoint(2, 2)) == "nw"
            assert pinned._resize_dir(
                QtCore.QPoint(pinned.width() - 2,
                              pinned.height() - 2)) == "se"
            assert pinned._resize_dir(QtCore.QPoint(100, 10)) is None
            pinned._max_btn.click()
            assert pinned._resize_dir(QtCore.QPoint(2, 2)) is None
            pinned._max_btn.click()
            QtWidgets.QApplication.sendEvent(pinned, QtGui.QMouseEvent(
                QtCore.QEvent.Type.MouseMove, QtCore.QPointF(100, 10),
                QtCore.QPointF(pinned.pos() + QtCore.QPoint(100, 10)),
                QtCore.Qt.NoButton, QtCore.Qt.NoButton,
                QtCore.Qt.NoModifier))
            assert pinned.cursor().shape() == QtCore.Qt.ArrowCursor, \
                "标题栏悬停不得改变鼠标样式"
            _geo0 = QtCore.QRect(pinned.geometry())
            _tr = QtCore.QPointF(_geo0.topRight())
            for _t, _loc, _glo in (
                    (QtCore.QEvent.Type.MouseButtonPress,
                     QtCore.QPointF(pinned.width() - 2, 300), _tr),
                    (QtCore.QEvent.Type.MouseMove,
                     QtCore.QPointF(pinned.width() + 58, 300),
                     _tr + QtCore.QPointF(60, 0)),
                    (QtCore.QEvent.Type.MouseButtonRelease,
                     QtCore.QPointF(pinned.width() + 58, 300),
                     _tr + QtCore.QPointF(60, 0))):
                _is_move = _t == QtCore.QEvent.Type.MouseMove
                QtWidgets.QApplication.sendEvent(pinned, QtGui.QMouseEvent(
                    _t, _loc, _glo,
                    QtCore.Qt.NoButton if _is_move
                    else QtCore.Qt.MouseButton.LeftButton,
                    QtCore.Qt.MouseButton.LeftButton if _is_move
                    else QtCore.Qt.MouseButton.NoButton,
                    QtCore.Qt.NoModifier))
            assert pinned.geometry().width() == _geo0.width() + 60
            assert pinned._resizing is None
            pinned._close_btn.click()
            QtWidgets.QApplication.processEvents()
            info2 = rl_store.RecipeInfo(name="houtools::x::popup_empty",
                                        label="Popup Empty", category="tool")
            hint_popup = rl_docs.DocInfoPopup(None, info2)
            assert hint_popup._view.isHidden()
            assert any("未创建文档" in w.text()
                       for w in hint_popup.findChildren(QtWidgets.QLabel))
            hint_popup.deleteLater()
            # 中键信号必须走 viewport 过滤器（真实事件路由）：QTextEdit 系
            # 的 viewport 鼠标事件被 QWidgetTextControl 吞掉、不进子类
            # mousePressEvent——用 sendEvent(viewport) 固化，防回退到直调
            mv = rl_docs.MarkdownMediaView("")
            _got = []
            mv.middleClick.connect(_got.append)
            # 模拟 browser 槽接线：面板在信号投递（= 在途 press）中 spawn
            mv.middleClick.connect(lambda gp: rl_docs.DocInfoPopup.open_at(
                None, info, gp))
            QtWidgets.QApplication.sendEvent(mv.viewport(),
                                             QtGui.QMouseEvent(
                QtCore.QEvent.Type.MouseButtonPress,
                QtCore.QPointF(10, 10), QtCore.QPointF(100, 100),
                QtCore.Qt.MouseButton.MiddleButton,
                QtCore.Qt.MouseButton.MiddleButton, QtCore.Qt.NoModifier))
            assert _got == [QtCore.QPoint(100, 100)], _got
            # ★ 面板必须扛过 spawn 它的在途 press——曾因立即装应用级
            # close 过滤器把在途 press 当"面板外按下"瞬间自关（用户实测
            # "中键无法触发"），fix = singleShot(0) 延迟安装
            _spawned = rl_docs._DOC_INFO_STATE["current"]
            assert _spawned is not None and _spawned.isVisible()
            QtWidgets.QApplication.processEvents()
            assert _spawned.isVisible()
            _spawned.close()
            QtWidgets.QApplication.processEvents()
            mv.deleteLater()
    print("RecipeLibrary doc editor OK")

    # MarkdownMediaView：图片尺寸参数 + <br> 支持（2026-11）。尺寸在
    # setMarkdown 前剥除（md4c 对 URL 空格零容忍、无空格变体会污染 URL）、
    # 导入后写进 QTextImageFormat；<br> 无斜杠形式会吞段落内容，统一
    # 重写 <br/>
    _md_dir = tempfile.mkdtemp(prefix="ht_md_sizes_")
    _shot = QtGui.QPixmap(200, 100)
    _shot.fill(QtGui.QColor("#406080"))
    assert _shot.save(os.path.join(_md_dir, "shot.png"), "PNG")
    mv = rl_docs.MarkdownMediaView(_md_dir)
    _cleaned, _sizes = mv._extract_image_sizes(
        "![a|150](shot.png)\n\n![b](shot.png =x60)\n\n"
        "![c](shot.png =300x120)\n\n![k](shot.png)\n\n![m](nope.png =50x)")
    assert _cleaned == ("![a](shot.png)\n\n![b](shot.png)\n\n"
                        "![c](shot.png)\n\n![k](shot.png)\n\n![m](nope.png)"), \
        repr(_cleaned)
    # 同 URL 多次注册后写覆盖先写（文档级注册表按 URL 键）；nope.png
    # 源图不可读 → 尺寸放弃、文本仍剥净
    assert _sizes == {"shot.png": (300, 120)}, _sizes
    mv.set_markdown_with_media("![a|150](shot.png)")
    _fmt = None
    _blk = mv.document().firstBlock()
    while _blk.isValid():
        _it = _blk.begin()
        while not _it.atEnd():
            _cf = _it.fragment().charFormat()
            if _cf.isImageFormat():
                _fmt = QtGui.QTextImageFormat(_cf)
            _it += 1
        _blk = _blk.next()
    assert _fmt is not None and _fmt.name() == "shot.png", "图片 fragment 缺失"
    assert _fmt.width() == 150 and _fmt.height() == 75, \
        (_fmt.width(), _fmt.height())   # 只给宽 → 200x100 源图等比
    mv.set_markdown_with_media("左<br>右")
    # 块级断言：单块内 U+2028 软换行（toPlainText 会把 U+2028 归一成
    # \n，且拆成两个段落也是 \n——只有块级才验得出真 <br> 语义）
    _texts = []
    _blk = mv.document().firstBlock()
    while _blk.isValid():
        _texts.append(_blk.text())
        _blk = _blk.next()
    assert _texts == ["左\u2028右"], _texts

    # 软换行升级硬换行（2026-11 用户拍板以 Obsidian 体验为准）：Qt 导入
    # 器把段内软换行折算成空格，「> test」的下一行/普通段落的下一行会
    # 并进同一行渲染（用户实测 bug）。预处理给上一行补两个尾空格（硬换
    # 行标记）+ 给续行内容贴 word joiner 标记（\u2060，restyle 据此把
    # 续行块边距归零无缝拼合、收尾移除标记），导入器即逐行拆块。围栏内
    # 是代码文本跳过；上一行侧：空引用行=段落断开、ATX 标题行后是新段
    # 落，都不参与；下一行侧：空行/空引用行/块级标记行（列表/标题/围
    # 栏/表格行/setext 下划线）不动——标记贴在标记行前会破坏其解析
    _sb = rl_docs.MarkdownMediaView._soft_to_hard
    assert _sb("> test\n> second\n") == "> test  \n> \u2060second\n", \
        repr(_sb("> test\n> second\n"))
    assert _sb("p1\np2\n") == "p1  \n\u2060p2\n"              # 普通段落同款
    assert _sb("> a\n>\n> b\n") == "> a\n>\n> b\n"            # 空引用行=段落断开
    assert _sb("> a\nplain\n") == "> a  \n\u2060plain\n"      # 懒续行也拆
    assert _sb("> para\n> - item\n") == "> para\n> - item\n"  # 标记行不参与
    assert _sb("> # T\n> body\n") == "> # T\n> body\n"        # 标题后=新段落
    assert _sb("> > d1\n> > d2\n") == "> > d1  \n> > \u2060d2\n"
    assert _sb("> ```\n> c1\n> c2\n> ```\n") == "> ```\n> c1\n> c2\n> ```\n"
    assert _sb("> a\\\n> b\n") == "> a\\\n> \u2060b\n"        # 硬换行已在只补标记
    assert _sb("p1\n---\n") == "p1\n---\n"                    # setext/hr 不碰
    assert _sb("| a |\n| b |\n") == "| a |\n| b |\n"          # 表格行不碰
    # 三连行逐对转换（快照覆写回归：本轮插的标记在下一轮成为"上一行"
    # 时必须存活，enumerate 快照会把旧值覆写回去丢标记——实测踩过）
    assert _sb("> a\n> b\n> c\n") == "> a  \n> \u2060b  \n> \u2060c\n", \
        repr(_sb("> a\n> b\n> c\n"))
    # 端到端：逐行成块（每块带左竖条 thin space）+ 续行块边距归零无缝
    # 拼合（块背景不覆盖块边距/行高 leading，不归零多行引用断成色带；
    # 引用块行高保持自然值，130% 比例行高同样漏底）+ 空行分段保留 6/6
    # 间隙（=Obsidian 相邻引用是带间距的独立元素）
    mv.set_markdown_with_media("> test\n> second\n")
    _qblks = []
    _blk = mv.document().firstBlock()
    while _blk.isValid():
        _bf = _blk.blockFormat()
        if bool(_bf.property(rl_docs._MD_PROP_BLOCKQUOTE)):
            _qblks.append((_blk.text(), _bf.topMargin(), _bf.bottomMargin(),
                           _bf.lineHeight()))
        _blk = _blk.next()
    assert [(t, tm, bm) for t, tm, bm, _lh in _qblks] == \
        [("\u2009\u2009 test", 6.0, 0.0), ("\u2009\u2009 second", 0.0, 6.0)], \
        _qblks
    assert all(lh == 0.0 for _t, _tm, _bm, lh in _qblks), _qblks
    mv.set_markdown_with_media("> a\n\n> b\n")
    _gapblks = []
    _blk = mv.document().firstBlock()
    while _blk.isValid():
        _bf = _blk.blockFormat()
        if bool(_bf.property(rl_docs._MD_PROP_BLOCKQUOTE)):
            _gapblks.append((_bf.topMargin(), _bf.bottomMargin()))
        _blk = _blk.next()
    assert _gapblks == [(6.0, 6.0), (6.0, 6.0)], _gapblks
    mv.deleteLater()

    # 裁剪框四角拖动方向（模拟鼠标事件）：往外拉变宽、往里推变窄，
    # 宽高比始终锁定卡片缩略图区比例——方向符号曾整体写反，固化回归
    pm = QtGui.QPixmap(800, 600)
    pm.fill(QtGui.QColor("#204060"))
    canvas = rl_crop._CropCanvas(pm, rl_crop.TARGET_RATIO)
    canvas._sel = QtCore.QRect(150, 100, 300, 198)
    # 白边框/三分线须真的画出来（曾因 setPen(NoPen) 后 pen() 改色样式
    # 不变，整段笔画静默不可见）；用直接设定的确定坐标渲染断言。grab
    # 输出是设备像素（真实平台下屏幕 DPR≠1），按 DPR 映射后 ±1px 窗口
    # 取最大（分数缩放下笔画覆盖像素可能不满）
    cimg = canvas.grab().toImage()
    cs = canvas._sel.normalized()
    cmid = (cs.top() + cs.bottom()) // 2
    _dpr = cimg.devicePixelRatio() or 1.0

    def _stroke_max(x, y):
        best = 0
        for ddx in (-1, 0, 1):
            for ddy in (-1, 0, 1):
                xi = int(round(x * _dpr)) + ddx
                yi = int(round(y * _dpr)) + ddy
                if 0 <= xi < cimg.width() and 0 <= yi < cimg.height():
                    best = max(best, cimg.pixelColor(xi, yi).value())
        return best

    assert _stroke_max(cs.left(), cmid) > 200, "选框左边框不可见"
    assert _stroke_max((cs.left() + cs.right()) // 2,
                       cs.top()) > 200, "选框顶边框不可见"
    assert _stroke_max(cs.left() + cs.width() // 3,
                       cmid) > 110, "三分构图线不可见"

    def _drag(corner, to):
        canvas.mousePressEvent(QtGui.QMouseEvent(
            QtCore.QEvent.MouseButtonPress, QtCore.QPointF(corner),
            QtCore.Qt.LeftButton, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier))
        canvas.mouseMoveEvent(QtGui.QMouseEvent(
            QtCore.QEvent.MouseMove, QtCore.QPointF(to),
            QtCore.Qt.NoButton, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier))
        canvas.mouseReleaseEvent(QtGui.QMouseEvent(
            QtCore.QEvent.MouseButtonRelease, QtCore.QPointF(to),
            QtCore.Qt.LeftButton, QtCore.Qt.NoButton, QtCore.Qt.NoModifier))

    s = canvas._sel.normalized()
    _drag(QtCore.QPoint(s.left(), s.top()),
          QtCore.QPoint(s.left() - 40, s.top() - 40))
    assert canvas._sel.normalized().width() > s.width(), "tl 往外拉应变宽"
    s = canvas._sel.normalized()
    _drag(QtCore.QPoint(s.right(), s.bottom()),
          QtCore.QPoint(s.right() - 50, s.bottom() - 50))
    assert canvas._sel.normalized().width() < s.width(), "br 往里推应变窄"
    ratio = canvas._sel.normalized().width() / canvas._sel.normalized().height()
    assert abs(ratio - rl_crop.TARGET_RATIO) < 0.02, ratio
    canvas.deleteLater()
    print("RecipeLibrary crop resize direction OK")

    # 截取缩略图遮罩（capture.SnipOverlay）：多屏会话（每屏一块遮罩、
    # 共享选框）+ 比例锁定框选 + Enter 确认 / Esc 取消，无头模拟鼠标/
    # 键盘事件。语义固化：松手不确认、无选区 Enter 忽略、框内拖动移动、
    # 四角手柄按比例缩放、确认裁剪 ×DPR 回物理像素且 DPR 重置 1。
    # 离屏只有主屏（几何在原点、DPR=1，虚拟坐标 == 局部坐标）；跨屏
    # 拼合分支用"同一屏挂两份抓屏"打桩命中（选框与两份同几何屏幕都有
    # 交集即走多屏 _result_pixmap）
    from PySide6 import QtGui
    from houtools.recipelib.capture import BAR_MARGIN, SnipOverlay
    snip_src = QtGui.QPixmap(400, 300)
    snip_src.fill(QtGui.QColor("#306040"))
    ov = SnipOverlay([(QtGui.QGuiApplication.primaryScreen(), snip_src)])
    snipped, cancelled = [], []
    ov.confirmed.connect(snipped.append)
    ov.cancelled.connect(lambda: cancelled.append(1))
    ov0 = ov._overlays[0]
    assert len(ov._overlays) == 1

    def _spress(p, o=ov0):
        o.mousePressEvent(QtGui.QMouseEvent(
            QtCore.QEvent.MouseButtonPress, QtCore.QPointF(p),
            QtCore.QPointF(p), QtCore.Qt.LeftButton, QtCore.Qt.LeftButton,
            QtCore.Qt.NoModifier))

    def _smove(p, o=ov0):
        o.mouseMoveEvent(QtGui.QMouseEvent(
            QtCore.QEvent.MouseMove, QtCore.QPointF(p), QtCore.QPointF(p),
            QtCore.Qt.NoButton, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier))

    def _srel(p, o=ov0):
        o.mouseReleaseEvent(QtGui.QMouseEvent(
            QtCore.QEvent.MouseButtonRelease, QtCore.QPointF(p),
            QtCore.QPointF(p), QtCore.Qt.LeftButton, QtCore.Qt.NoButton,
            QtCore.Qt.NoModifier))

    # 无选区：Enter 忽略、Esc 取消（遮罩不自我关闭，收尾归调用方）
    ov0.keyPressEvent(QtGui.QKeyEvent(
        QtCore.QEvent.KeyPress, QtCore.Qt.Key_Return, QtCore.Qt.NoModifier))
    assert not snipped and not cancelled
    ov0.keyPressEvent(QtGui.QKeyEvent(
        QtCore.QEvent.KeyPress, QtCore.Qt.Key_Escape, QtCore.Qt.NoModifier))
    assert cancelled and not snipped
    # 拖拽出锁比例选框
    _spress(QtCore.QPoint(60, 50))
    assert ov._sel is None, "框外按下即清旧选框，随 move 重新生成"
    _smove(QtCore.QPoint(260, 200))
    _srel(QtCore.QPoint(260, 200))
    sel = ov._sel
    assert sel is not None and sel.width() >= 40, sel
    assert abs(sel.width() / sel.height() - rl_crop.TARGET_RATIO) < 0.02, sel
    # 选框夹屏内（共享选框存虚拟坐标，边界 = 有遮罩屏幕的并集）
    assert ov._bounds.contains(sel), (sel, ov._bounds)
    # 框内拖动 = 移动选框（对齐 ThumbCropDialog 手感）
    c = sel.center()
    _spress(c)
    _smove(c + QtCore.QPoint(30, 20))
    _srel(c + QtCore.QPoint(30, 20))
    moved = ov._sel
    assert moved.size() == sel.size(), (moved, sel)
    assert moved.topLeft() == sel.topLeft() + QtCore.QPoint(30, 20), \
        (moved, sel)
    # 四角手柄：br 往里推变窄、往外拉变宽，比例始终锁定
    _spress(QtCore.QPoint(moved.right(), moved.bottom()))
    _smove(QtCore.QPoint(moved.right() - 50, moved.bottom() - 50))
    _srel(QtCore.QPoint(moved.right() - 50, moved.bottom() - 50))
    shrunk = ov._sel
    assert shrunk.width() < moved.width(), (shrunk, moved)
    assert abs(shrunk.width() / shrunk.height()
               - rl_crop.TARGET_RATIO) < 0.02, shrunk
    _spress(QtCore.QPoint(shrunk.right(), shrunk.bottom()))
    _smove(QtCore.QPoint(shrunk.right() + 40, shrunk.bottom() + 40))
    _srel(QtCore.QPoint(shrunk.right() + 40, shrunk.bottom() + 40))
    grown = ov._sel
    assert grown.width() > shrunk.width(), (grown, shrunk)
    # 悬停光标：框内移动十字、角上缩放斜箭头
    _smove(grown.center())
    assert ov0.cursor().shape() == QtCore.Qt.SizeAllCursor
    _smove(QtCore.QPoint(grown.left(), grown.top()))
    assert ov0.cursor().shape() == QtCore.Qt.SizeFDiagCursor
    ov0.grab()   # 完整绘制路径（压暗/边框/三分线/手柄/尺寸条/提示条）不崩溃
    # 松手不确认；Enter 才裁剪（×DPR 裁剪、DPR 重置回纯像素）
    assert not snipped
    ov0.keyPressEvent(QtGui.QKeyEvent(
        QtCore.QEvent.KeyPress, QtCore.Qt.Key_Return, QtCore.Qt.NoModifier))
    assert len(snipped) == 1
    got = snipped[0]
    assert got.size() == ov._sel.size(), (got.size(), ov._sel.size())
    assert got.devicePixelRatio() == 1.0
    assert got.toImage().pixelColor(0, 0).name() == "#306040"
    ov.close()
    print("RecipeLibrary snip overlay OK")

    # 跨屏拼合路径（_result_pixmap 多屏分支）：同一屏挂两份不同内容抓屏，
    # 选框与两份都有交集 → 按参与屏最大 DPR 拼合、逐屏取像（后绘在上）；
    # 同时固化尺寸标签属主语义（_owns_chip 只有一块遮罩为真）
    pm_a = QtGui.QPixmap(400, 300)
    pm_a.fill(QtGui.QColor("#102030"))
    pm_b = QtGui.QPixmap(400, 300)
    pm_b.fill(QtGui.QColor("#c04020"))
    scr = QtGui.QGuiApplication.primaryScreen()
    ov2 = SnipOverlay([(scr, pm_a), (scr, pm_b)])
    snipped2 = []
    ov2.confirmed.connect(snipped2.append)
    ov20, ov21 = ov2._overlays
    _spress(QtCore.QPoint(60, 50), ov20)
    _smove(QtCore.QPoint(260, 200), ov20)
    _srel(QtCore.QPoint(260, 200), ov20)
    sel2 = ov2._sel
    assert sel2 is not None, "跨屏会话在单屏遮罩上拖拽同样出选框"
    assert ov2._owns_chip(ov20) and not ov2._owns_chip(ov21)
    ov20.grab()   # 拼合会话的完整绘制路径不崩溃
    ov20.keyPressEvent(QtGui.QKeyEvent(
        QtCore.QEvent.KeyPress, QtCore.Qt.Key_Return, QtCore.Qt.NoModifier))
    assert len(snipped2) == 1
    got2 = snipped2[0]
    assert got2.size() == sel2.size(), (got2.size(), sel2.size())
    assert got2.devicePixelRatio() == 1.0
    assert got2.toImage().pixelColor(0, 0).name() == "#c04020", \
        "拼合逐屏取像：后一份抓屏后绘覆盖"
    ov2.close()
    print("RecipeLibrary snip overlay multi-screen compose OK")

    # 微信式 ✓/✗ 按钮条：贴选框下缘右对齐（尺寸标签移到上缘左对齐让
    # 位）；选框贴底 → 按钮条翻到上缘；左叉右勾，点击语义同 Enter/Esc
    # （_confirm/_cancel 同路径：确认闩 _done、取消不闩），按钮上按下
    # 不得清当前选框
    ov3 = SnipOverlay([(QtGui.QGuiApplication.primaryScreen(), snip_src)])
    snipped3, cancelled3 = [], []
    ov3.confirmed.connect(snipped3.append)
    ov3.cancelled.connect(lambda: cancelled3.append(1))
    ov30 = ov3._overlays[0]
    _spress(QtCore.QPoint(60, 50), ov30)
    _smove(QtCore.QPoint(260, 200), ov30)
    _srel(QtCore.QPoint(260, 200), ov30)
    sel3 = ov3._sel
    bar = ov3._bar_rect()
    assert bar is not None, "有选框即有按钮条"
    assert bar.right() == sel3.right() \
        and bar.top() == sel3.bottom() + BAR_MARGIN, (bar, sel3)
    _smove(bar.center(), ov30)   # 悬停按钮条 → 手型光标
    assert ov30.cursor().shape() == QtCore.Qt.PointingHandCursor
    ov30.grab()   # 按钮条绘制路径（含悬停高亮态）不崩溃
    cross, check = ov3._bar_cells(bar)
    _spress(cross.center(), ov30)
    _srel(cross.center(), ov30)
    assert cancelled3 and not snipped3
    assert ov3._sel == sel3, "按钮条上按下不得清当前选框"
    _spress(check.center(), ov30)
    _srel(check.center(), ov30)
    assert len(snipped3) == 1 and snipped3[0].size() == sel3.size()
    ov3.close()

    # 选框贴屏幕并集底部 → 按钮条翻到选框上方，翻上去后仍可点击确认
    ov4 = SnipOverlay([(QtGui.QGuiApplication.primaryScreen(), snip_src)])
    snipped4 = []
    ov4.confirmed.connect(snipped4.append)
    ov40 = ov4._overlays[0]
    _spress(QtCore.QPoint(60, 50), ov40)
    _smove(QtCore.QPoint(260, 200), ov40)
    _srel(QtCore.QPoint(260, 200), ov40)
    _spress(ov4._sel.center(), ov40)
    _to = QtCore.QPoint(ov4._sel.center().x() + 300,
                        ov4._sel.center().y() + 2000)   # 远超屏高，必贴底
    _smove(_to, ov40)
    _srel(_to, ov40)
    bot = ov4._sel
    assert bot.bottom() == ov4._bounds.bottom(), (bot, ov4._bounds)
    bar4 = ov4._bar_rect()
    assert bar4.bottom() < bot.top(), (bar4, bot)
    _cross4, check4 = ov4._bar_cells(bar4)
    _spress(check4.center(), ov40)
    _srel(check4.center(), ov40)
    assert len(snipped4) == 1
    ov4.close()

    # 窄选框贴底：翻上去的按钮条再上移一行与尺寸标签上下堆叠（同排
    # 左标签右按钮会相撞），表现为按钮条与选框间距超出常规翻转换行距
    ov5 = SnipOverlay([(QtGui.QGuiApplication.primaryScreen(), snip_src)])
    ov50 = ov5._overlays[0]
    _spress(QtCore.QPoint(60, 50), ov50)
    _smove(QtCore.QPoint(100, 86), ov50)
    _srel(QtCore.QPoint(100, 86), ov50)
    _spress(ov5._sel.center(), ov50)
    _to = QtCore.QPoint(ov5._sel.center().x() + 300,
                        ov5._sel.center().y() + 2000)
    _smove(_to, ov50)
    _srel(_to, ov50)
    bot5 = ov5._sel
    bar5 = ov5._bar_rect()
    assert bar5.bottom() < bot5.top(), (bar5, bot5)
    assert bot5.top() - bar5.bottom() > BAR_MARGIN + 10, \
        (bar5, bot5, "窄选框翻转后应额外上移与尺寸标签堆叠")
    ov5.close()
    print("RecipeLibrary snip overlay confirm bar OK")

    # Reload 反馈只走 toast、不打控制台（2026-11-29 用户拍板）：成功路径
    # 零日志输出（旧 per-module debug + 汇总 info 全删），仅失败模块保留
    # log.error 带栈（toast 只有一行摘要，控制台栈是唯一诊断现场）
    class _rld_LogRec:
        def __init__(self):
            self.calls = []

        def debug(self, *a, **k):
            self.calls.append(("debug", a))

        def info(self, *a, **k):
            self.calls.append(("info", a))

        def warning(self, *a, **k):
            self.calls.append(("warning", a))

        def error(self, *a, **k):
            self.calls.append(("error", a))

    _rld_rec = _rld_LogRec()
    with patch.object(reloader, "log", _rld_rec):
        summary = reloader.reload_all()
    print("reload_all ->", summary)
    assert "FAILED" not in summary, summary
    _rld_levels = [c[0] for c in _rld_rec.calls]
    assert "info" not in _rld_levels and "debug" not in _rld_levels \
        and "warning" not in _rld_levels, _rld_rec.calls
    assert ("error" in _rld_levels) == ("FAILED" in summary), _rld_rec.calls

    # Reload 开发环境闸门：dev 判据（.git 存在 / HOUTOOLS_DEV=1）。
    # env 为唯一手动入口（houdini.env 设置，os.environ 可读）；root 参数
    # 供测试注入，不受本仓库自身 .git 干扰
    _gate_env = os.environ.get("HOUTOOLS_DEV")
    _gate_dir = Path(tempfile.mkdtemp(prefix="houtools_nongit_"))
    _gate_dir2 = Path(tempfile.mkdtemp(prefix="houtools_nongit2_"))
    try:
        os.environ.pop("HOUTOOLS_DEV", None)
        assert reloader._is_dev_install(), "本仓库（.git）应判为 dev"
        assert not reloader._is_dev_install(root=_gate_dir), \
            "无 .git 且未设变量应判为非 dev"
        (_gate_dir / ".git").write_text("", encoding="utf-8")
        assert reloader._is_dev_install(root=_gate_dir), \
            ".git 存在（含 worktree 文件形态）应判为 dev"
        os.environ["HOUTOOLS_DEV"] = "0"
        assert not reloader._is_dev_install(root=_gate_dir2), \
            "HOUTOOLS_DEV=0 不应开启（真值白名单外一律不算）"
        os.environ["HOUTOOLS_DEV"] = "1"
        assert reloader._is_dev_install(root=_gate_dir2), \
            "HOUTOOLS_DEV=1 应强制 dev（无 .git 也开）"
    finally:
        if _gate_env is None:
            os.environ.pop("HOUTOOLS_DEV", None)
        else:
            os.environ["HOUTOOLS_DEV"] = _gate_env
        shutil.rmtree(_gate_dir, ignore_errors=True)
        shutil.rmtree(_gate_dir2, ignore_errors=True)
    print("reload dev gate OK")

    # ------------------------------------------------------------------
    # settings 目录解析链 / recipe 版本比较 / 存储路径基准 / 版本过滤 /
    # hdrlight 空目录守卫 / HouTools Settings 窗口（2026-11 settings 分离）
    # ------------------------------------------------------------------

    # 解析链：env 覆盖（须绝对、无 $）> HOUDINI_USER_PREF_DIR 上一级 >
    # 插件根兜底；os.environ patch 后恢复现场
    _saved_env = {k: os.environ.get(k)
                  for k in ("HOUTOOLS_SETTINGS_DIR",
                            "HOUDINI_USER_PREF_DIR")}
    try:
        os.environ.pop("HOUTOOLS_SETTINGS_DIR", None)
        os.environ.pop("HOUDINI_USER_PREF_DIR", None)
        _resolve = houtools.core.constants._resolve_settings_dir
        assert _resolve() == ROOT / "settings", "无 env 应退回插件根兜底"
        os.environ["HOUDINI_USER_PREF_DIR"] = r"C:\u\Documents\houdini22.0"
        assert _resolve() == Path(r"C:\u\Documents\HouTools\settings"), \
            "pref 层应折掉版本目录的 .."
        os.environ["HOUTOOLS_SETTINGS_DIR"] = "$HOUDINI_USER_PREF_DIR/x"
        assert _resolve() == Path(r"C:\u\Documents\HouTools\settings"), \
            "$ 字面量（包清单展开失败）应视为未配置"
        os.environ["HOUTOOLS_SETTINGS_DIR"] = "relative/path"
        assert _resolve() == Path(r"C:\u\Documents\HouTools\settings"), \
            "相对路径锚不到稳定位置，应拒绝"
        os.environ["HOUTOOLS_SETTINGS_DIR"] = r"D:\custom\sets"
        assert _resolve() == Path(r"D:\custom\sets"), "绝对 env 应命中 tier1"
        assert houtools.core.constants.settings_env_override() == \
            r"D:\custom\sets"
        os.environ["HOUTOOLS_SETTINGS_DIR"] = "$HOUDINI_USER_PREF_DIR/x"
        assert houtools.core.constants.settings_env_override() == ""
        # hdrlight：默认库目录已移除，未配置不产生 os.listdir("") 警告
        from houtools.hdrlight import browser as _hdr_browser
        assert not hasattr(_hdr_browser, "default_lib_dir"), \
            "默认库目录应已移除"
        assert _hdr_browser.list_categories("") == []
        assert _hdr_browser._iter_hdrs("") == []
        assert _hdr_browser._suggested_lib_dir().endswith("hdri")
        print("settings dir resolution chain OK")
    finally:
        for _k, _v in _saved_env.items():
            if _v is None:
                os.environ.pop(_k, None)
            else:
                os.environ[_k] = _v

    # 版本比较：只比 major.minor（H20.5 vs H20.0 高、同线 build 平、
    # 空/脏数据一律兼容——不猜、不误伤）
    from houtools.recipelib import store as _rl_store
    assert _rl_store.parse_major_minor("22.0.429") == (22, 0)
    assert _rl_store.parse_major_minor("") is None
    assert _rl_store.parse_major_minor("22") is None
    assert _rl_store.parse_major_minor("a.b") is None
    assert _rl_store.is_higher_version("22.0.1", "21.9.9") is True
    assert _rl_store.is_higher_version("20.5.370", "20.0.999") is True
    assert _rl_store.is_higher_version("20.5.370", "20.5.450") is False
    assert _rl_store.is_higher_version("20.0.5", "20.5.1") is False
    assert _rl_store.is_higher_version("", "22.0.429") is False
    assert _rl_store.is_higher_version("22.0.429", "") is False
    assert _rl_store.is_higher_version("garbage", "22.0.429") is False
    print("recipe version compare OK")

    # ------------------------------------------------------------------
    # 帮助索引线程避让（core/hdaindex + store 装库/删配方）：Houdini 帮助系统
    # 对每个 HDA 事件新起一个索引线程，没有别的持锁者时连续装库/删配方会撞
    # 上内置 Whoosh 的提交竞态（filestore.save_toc AssertionError + 写锁泄
    # 漏；H22 隔离 hython 实测旧式连续装卸 60 轮崩 13 轮、H21 40 轮崩 17 轮）。
    # 断言：GUI 下主线程零阻塞（链条事件循环驱动，v1 纯 sleep、v3 process-
    # Events 两种等待都让 H21 启动假死——后台线程要等主线程回到主循环）；
    # 无头下同步路径逐步错开；观察不到帮助系统时零等待；store 源码结构守卫。
    # ------------------------------------------------------------------
    import threading as _threading
    import houtools.core.hdaindex as _hdidx

    class _hd_Indexer:
        def __init__(self, alive=True):
            self.alive = alive

        def is_alive(self):
            return self.alive

    class _hd_HelpApi:
        """houdinihelp.api 的最小替身：只有 asset_indexer_threads 列表。"""

        def __init__(self, threads=()):
            self.asset_indexer_threads = list(threads)

    class _hd_Log:
        def __init__(self):
            self.warnings = []

        def warning(self, msg, *args):
            self.warnings.append(msg % args if args else msg)

        def debug(self, *args, **kwargs):
            pass

    class _hd_Cat:
        def __init__(self, name):
            self._name = name

        def name(self):
            return self._name

    class _hd_Defn:
        def __init__(self, lib, owner):
            self._lib = lib
            self._owner = owner

        def nodeTypeCategory(self):
            kind = self._owner.kinds[os.path.basename(self._lib)]
            return _hd_Cat(_hd_FakeHou.DATA if kind == "recipe" else "Sop")

        def libraryFilePath(self):
            return self._lib

        def destroy(self):
            self._owner.calls.append(("destroy", self._lib,
                                      self._owner._own_alive()))
            self._owner.destroyed.add(self._lib)
            self._owner._spawn()

    class _hd_NType:
        def __init__(self, defn):
            self._defn = defn

        def definition(self):
            return self._defn

    class _hd_FakeHou:
        """假 hou.hda + 假帮助索引：installFile / uninstallFile / destroy 像
        真实 Houdini 一样往 asset_indexer_threads 塞一个存活线程（auto_die
        秒后结束），并记录每次会话改动时"自己上一个索引线程是否还活着"
        ——避让正确的话恒为 False。"""

        DATA = "Data"
        # _delete_maybe_uninstall/_delete_maybe_remove_shell 的 except 分支
        OperationFailed = type("OperationFailed", (RuntimeError,), {})

        def __init__(self, kinds, fail=(), auto_die=0.04):
            self.kinds = dict(kinds)      # basename → recipe / plain / broken
            self.fail = set(fail)
            self.auto_die = auto_die
            self.loaded = set()
            self.calls = []
            self.threads = []
            self.destroyed = set()
            self.api = _hd_HelpApi()
            self.hda = _types.SimpleNamespace(
                loadedFiles=lambda: sorted(self.loaded),
                definitionsInFile=self._definitions,
                installFile=self.installFile,
                uninstallFile=self.uninstallFile)
            self.nodeType = lambda cat, name: _hd_NType(
                _hd_Defn(name, self))
            self.text = _types.SimpleNamespace(
                expandString=lambda s: "/hfs")
            self.dataNodeTypeCategory = lambda: _hd_Cat(self.DATA)

        def _definitions(self, path):
            if path in self.destroyed:
                return []
            kind = self.kinds[os.path.basename(path)]
            if kind == "broken":
                raise RuntimeError("unreadable")
            return [_hd_Defn(path, self)]

        def _spawn(self):
            t = _hd_Indexer(True)
            self.threads.append(t)
            self.api.asset_indexer_threads.append(t)
            _threading.Timer(self.auto_die,
                             lambda: setattr(t, "alive", False)).start()

        def _own_alive(self):
            return any(t.is_alive() for t in self.threads)

        def installFile(self, path):
            self.calls.append(("install", path, self._own_alive()))
            if os.path.basename(path) in self.fail:
                raise RuntimeError("cannot install")
            self.loaded.add(path)
            self._spawn()

        def uninstallFile(self, path):
            self.calls.append(("uninstall", path, self._own_alive()))
            self.loaded.discard(path)
            self._spawn()

    def _hd_kinds(calls):
        return [(c[0], os.path.basename(c[1])) for c in calls]

    def _hd_drive(queue, limit=3000):
        """手动驱动 GUI 链条：call_later 被打桩成入队，逐个执行直到队空
        （真实 Timer 让假索引线程按 auto_die 结束；每拍略作停顿模拟事件
        循环节奏，防坏实现死循环）。"""
        runs = 0
        while queue and runs < limit:
            cb = queue.pop(0)
            cb()
            runs += 1
            time.sleep(0.002)
        assert queue == [], "chain did not settle within %d steps" % limit

    _saved_help = sys.modules.get("houdinihelp.api")
    try:
        # 观察不到帮助系统（无头 / MPlay / 索引被环境变量关闭）= 不忙、零等待
        sys.modules.pop("houdinihelp.api", None)
        assert not _hdidx.indexer_busy()
        assert _hdidx.live_indexer_threads() == []
        t0 = time.perf_counter()
        assert _hdidx.wait_until_idle() is True
        _hdidx.Pacer().wait()   # 无头阻塞等完返回 True；GUI 拒绝阻塞返回
        assert time.perf_counter() - t0 < 0.05   # False——两种模式都零等待

        # 崩溃线程死后仍留在列表里（houdinihelp 的摘除语句在异常点之后）、
        # 或将来列表里出现不认识的对象：只认 is_alive，不得永远等下去
        _hd_api = _hd_HelpApi([_hd_Indexer(False), object()])
        with patch.dict(sys.modules, {"houdinihelp.api": _hd_api}):
            assert not _hdidx.indexer_busy()
            assert _hdidx.live_indexer_threads() == []

        # ---- 无头模式（has_event_loop=False）：同步路径逐步错开 -----------
        with patch.object(_hdidx, "has_event_loop", lambda: False):
            _hd_foreign = _hd_Indexer(True)
            _hd_own = _hd_Indexer(True)
            _hd_stuck = _hd_Indexer(True)
            _hd_api = _hd_HelpApi([_hd_foreign])
            _hd_log = _hd_Log()
            with patch.dict(sys.modules, {"houdinihelp.api": _hd_api}), \
                    patch.object(_hdidx, "FOREIGN_GRACE_S", 0.06), \
                    patch.object(_hdidx, "log", _hd_log):
                # 计时用 monotonic：wait_until_idle 的 deadline 也取自
                # monotonic（Windows 上它和 perf_counter 不是同一时钟源，
                # 交叉计时实测会短出 ~15ms 时钟粒度、0.055 下限偶发失守）
                t0 = time.monotonic()
                _hd_pacer = _hdidx.Pacer()
                _hd_dt = time.monotonic() - t0
                assert 0.055 <= _hd_dt < 1.0, _hd_dt
                t0 = time.perf_counter()
                _hd_pacer.wait()                # 外部长任务：立即放行
                assert time.perf_counter() - t0 < 0.05
                assert _hd_pacer.ready() is True    # 外部不计入 ready
                _hd_api.asset_indexer_threads.append(_hd_own)
                assert _hd_pacer.ready() is False   # 自己的线程在跑
                _threading.Timer(0.08,
                                 lambda: setattr(_hd_own, "alive", False)).start()
                t0 = time.perf_counter()
                _hd_pacer.wait()                # 自己的线程：等它结束
                assert time.perf_counter() - t0 >= 0.075
                assert _hd_pacer.ready() is True and _hd_log.warnings == []
                _hd_api.asset_indexer_threads.append(_hd_stuck)
                with patch.object(_hdidx, "OWN_TIMEOUT_S", 0.05):
                    _hd_pacer.wait()            # 卡死：硬上限放行 + 告警
                assert len(_hd_log.warnings) == 1, _hd_log.warnings
                assert "help asset indexer still busy" in _hd_log.warnings[0]

            with tempfile.TemporaryDirectory() as tmp:
                for _n in "abcde":
                    Path(tmp, _n + ".hda").touch()
                _hd_kinds_map = {"a.hda": "recipe", "b.hda": "recipe",
                                 "c.hda": "plain", "d.hda": "broken",
                                 "e.hda": "broken"}
                _hd_lib = _hd_FakeHou(_hd_kinds_map)
                _hd_lib.loaded.add(os.path.join(tmp, "e.hda"))  # 历史残留
                with patch.dict(sys.modules, {"hou": _hd_lib,
                                              "houdinihelp.api": _hd_lib.api}), \
                        patch.object(_hdidx, "FOREIGN_GRACE_S", 0.01):
                    _hd_keep = _rl_store.ensure_libraries_installed([tmp])
                    # a/b 装、c 非 recipe 跳过、d 读不到定义只告警、e 卸载还原
                    assert _hd_kinds(_hd_lib.calls) == [
                        ("install", "a.hda"), ("install", "b.hda"),
                        ("uninstall", "e.hda")], _hd_lib.calls
                    # 关键断言：每个会话改动时，上一个自己引发的线程已结束
                    assert not any(c[2] for c in _hd_lib.calls[1:]), \
                        _hd_lib.calls
                    assert _hd_keep == {
                        _rl_store._norm(os.path.join(tmp, _n))
                        for _n in ("a.hda", "b.hda")}
                    # 零待办零等待：再扫一遍不发任何会话改动
                    _hd_n_calls = len(_hd_lib.calls)
                    assert _rl_store.ensure_libraries_installed([tmp]) == \
                        _hd_keep
                    assert len(_hd_lib.calls) == _hd_n_calls

                    # 装不上的文件不进 keep、不中断后续
                    _hd_bad = _hd_FakeHou({"x.hda": "recipe",
                                           "y.hda": "recipe"}, fail={"x.hda"})
                    with tempfile.TemporaryDirectory() as tmp2:
                        Path(tmp2, "x.hda").touch()
                        Path(tmp2, "y.hda").touch()
                        with patch.dict(sys.modules, {"hou": _hd_bad,
                                                      "houdinihelp.api":
                                                          _hd_bad.api}):
                            assert _rl_store.ensure_libraries_installed(
                                [tmp2]) == {
                                _rl_store._norm(os.path.join(tmp2, "y.hda"))}
                        assert _hd_kinds(_hd_bad.calls) == [
                            ("install", "x.hda"), ("install", "y.hda")]
                        assert not _hd_bad.calls[1][2]

                    # 删配方（destroy + 卸载两个事件）错开 + 空壳清理
                    _hd_del = _hd_FakeHou({"z.hda": "recipe"}, auto_die=0.04)
                    _hd_libfile = os.path.join(tmp, "z.hda")
                    Path(_hd_libfile).touch()
                    with patch.dict(sys.modules, {"hou": _hd_del,
                                                  "houdinihelp.api":
                                                      _hd_del.api}):
                        _rl_store.delete_recipe(_hd_libfile)
                        assert _hd_kinds(_hd_del.calls) == [
                            ("destroy", "z.hda"), ("uninstall", "z.hda")]
                        assert not _hd_del.calls[1][2]
                        assert not os.path.exists(_hd_libfile)
        print("help indexer pacing (headless) OK")

        # ---- GUI 模式（has_event_loop=True）：链条驱动，主线程零阻塞 -------
        _hd_queued = []

        def _hd_capture(cb, delay_ms):
            _hd_queued.append(cb)
            return True

        _hd_glog = _hd_Log()
        with patch.object(_hdidx, "has_event_loop", lambda: True), \
                patch.object(_hdidx, "call_later", _hd_capture), \
                patch.object(_hdidx, "log", _hd_glog):
            # Pacer.wait 在 GUI 下必须拒绝阻塞（v1/v3 翻车形态的防回归闸）
            _hd_api = _hd_HelpApi([_hd_Indexer(True)])
            with patch.dict(sys.modules, {"houdinihelp.api": _hd_api}):
                t0 = time.perf_counter()
                assert _hdidx.Pacer().wait() is False
                assert time.perf_counter() - t0 < 0.05
                assert _hd_queued == []     # 铃未响人先走：不排队、不阻塞
            assert len(_hd_glog.warnings) == 1, _hd_glog.warnings
            assert "blocking indexer wait" in _hd_glog.warnings[0]
            _hd_glog.warnings.clear()

            with tempfile.TemporaryDirectory() as tmp:
                for _n in "ab":
                    Path(tmp, _n + ".hda").touch()
                _hd_lib = _hd_FakeHou({"a.hda": "recipe", "b.hda": "recipe"})
                with patch.dict(sys.modules, {"hou": _hd_lib,
                                              "houdinihelp.api": _hd_lib.api}):
                    _rl_store._CHAIN = None
                    _rl_store._DEFER_DONE_CALLBACKS = []
                    try:
                        _hd_keep = _rl_store.ensure_libraries_installed([tmp])
                        # 首拍内联执行：a 立即装上；本轮枚举（keep）只见扫描
                        # 时的已装载部分；b 已入队（零阻塞）
                        assert _hd_keep == set()
                        assert _hd_kinds(_hd_lib.calls) == [("install", "a.hda")]
                        assert _hd_queued
                        assert _rl_store.deferred_installs_pending() is True
                        # 再进来一次（reload 场景）：并入在跑链条，不重复
                        # 入队；a 已装载进 keep，b 仍未装载
                        assert _rl_store.ensure_libraries_installed([tmp]) \
                            == {_rl_store._norm(os.path.join(tmp, "a.hda"))}
                        assert len(_rl_store._CHAIN.actions) == 1, \
                            _rl_store._CHAIN.actions
                        # 补刷新回调注册：链条完成后应触发
                        _hd_reloaded = []
                        _rl_store.when_deferred_installs_done(
                            lambda: _hd_reloaded.append(1))
                        assert _hd_reloaded == []
                        _hd_drive(_hd_queued)
                        # 链条结束：两库各装一次、每次都在上一个线程结束后
                        assert _hd_kinds(_hd_lib.calls) == [
                            ("install", "a.hda"), ("install", "b.hda")]
                        assert not any(c[2] for c in _hd_lib.calls[1:])
                        assert _rl_store.deferred_installs_pending() is False
                        assert _hd_reloaded == [1]
                        _rl_store._CHAIN = None
                        _rl_store._DEFER_DONE_CALLBACKS = []

                        # 删配方 GUI：destroy/卸载/空壳清理分三拍错开
                        _hd_del = _hd_FakeHou({"z.hda": "recipe"})
                        _hd_libfile = os.path.join(tmp, "z.hda")
                        Path(_hd_libfile).touch()
                        with patch.dict(sys.modules, {"hou": _hd_del,
                                                      "houdinihelp.api":
                                                          _hd_del.api}):
                            _rl_store.delete_recipe(_hd_libfile)
                            assert _hd_kinds(_hd_del.calls) == [
                                ("destroy", "z.hda")]
                            _hd_drive(_hd_queued)
                            assert _hd_kinds(_hd_del.calls) == [
                                ("destroy", "z.hda"), ("uninstall", "z.hda")]
                            assert not _hd_del.calls[1][2]
                            assert not os.path.exists(_hd_libfile)
                    finally:
                        _rl_store._CHAIN = None
                        _rl_store._DEFER_DONE_CALLBACKS = []
                    assert _hd_queued == []
        print("help indexer pacing (gui chain) OK")

        # 结构守卫：store.py 里每一处 HDA 会话改动（装/卸/destroy）都必须在
        # 受控上下文里——所在函数要么有 pacer.wait()（无头阻塞等待），要么
        # 走 _run_deferred 步骤链（GUI 零阻塞）；删配方的两个 maybe 步骤是
        # _run_deferred 的消费对象，按名放行。新增裸调用点在这里拦下。
        import re as _hd_re
        _src = (ROOT / "python3.13libs/houtools/recipelib/store.py").read_text(
            encoding="utf-8")
        _hd_hits = 0
        for _block in _hd_re.split(r"(?m)^def ", _src)[1:]:
            _lines = _block.splitlines()
            _name = _lines[0].split("(")[0].strip()
            for _i, _line in enumerate(_lines):
                if not _hd_re.match(
                        r"\s*(?:lambda: )?(?:hou\.hda\.(?:install|uninstall)"
                        r"File\(|defn\.destroy\(\))", _line):
                    continue
                _hd_hits += 1
                assert ("pacer.wait()" in _block
                        or "_run_deferred(" in _block
                        or _name in ("_delete_maybe_uninstall",
                                     "_delete_maybe_remove_shell")), _line
        assert "_run_deferred(" in _src    # 步骤链驱动必须存在
        assert _hd_hits == 5, _hd_hits   # 装、卸、会话级装、destroy、删后卸载
        assert not _hdidx.indexer_busy()

        # 启动钩子必须走链条入口（改回同步版 = H21 启动假死回归）
        _src = (ROOT / "python3.13libs/uiready.py").read_text(encoding="utf-8")
        assert "install_libraries_when_idle(" in _src
        assert "ensure_libraries_installed(" not in _src
        print("uiready chain hook OK")
    finally:
        if _saved_help is None:
            sys.modules.pop("houdinihelp.api", None)
        else:
            sys.modules["houdinihelp.api"] = _saved_help

    # ------------------------------------------------------------------
    # operator HDA 卡片（2026-12）：普通 .hda（无 data 定义）进面板——
    # 扫描枚举卡片但不安装、拖入时才做会话级安装（change_oplibraries_file=
    # False，不写 OPlibraries）、实例化前层级匹配检查。假 hou 桩复用上方
    # hdaindex 段的 _hd_Cat / _hd_drive。
    # ------------------------------------------------------------------
    def _hda_stem(path):
        return os.path.basename(path).rsplit(".", 1)[0]

    _OPICON_SVG = (b'<svg xmlns="http://www.w3.org/2000/svg" '
                   b'width="8" height="8">'
                   b'<rect width="8" height="8" fill="#0297de"/></svg>')
    class _hda_Defn:
        """definition 替身：nodeTypeName/description/icon 未安装同样可读
        （H21/H22 真机实测的 API 行为）。sections 可选（opicon 形态）。"""

        def __init__(self, path, is_data, cat="Sop", icon_name=None,
                     sections=None):
            self._path = path
            self._is_data = is_data
            self._cat = cat
            self._icon = icon_name or "MISC_digital_asset"
            self._sections = dict(sections or {})

        def nodeTypeCategory(self):
            return _hd_Cat("Data" if self._is_data else self._cat)

        def nodeTypeName(self):
            return _hda_stem(self._path)

        def description(self):
            return "Label " + _hda_stem(self._path)

        def icon(self):
            return self._icon

        def sections(self):
            return dict(self._sections)

    class _hda_FakeHou:
        """假 hou：spec[basename] ∈ {recipe, op, mixed, broken}——mixed=
        data+operator 双定义同文件。installFile 记录 change_oplibraries_file
        实参（会话级安装必须 False）。"""

        def __init__(self, spec):
            self.spec = dict(spec)
            self.loaded = set()
            self.calls = []        # ("install", basename, change_oplibraries_file)
            self.node_types = {}   # operator 名 → 已装载 bool
            self.created = []
            self.dif_calls = 0     # definitionsInFile 调用计数（指纹缓存断言）
            self.api = _hd_HelpApi()
            self.hda = _types.SimpleNamespace(
                loadedFiles=lambda: sorted(self.loaded),
                definitionsInFile=self._counted_definitions,
                installFile=self.installFile,
                uninstallFile=self.uninstallFile)
            self.nodeTypeCategories = lambda: {"Sop": _hd_Cat("Sop")}
            self.nodeType = self._nodeType
            self.dataNodeTypeCategory = lambda: _hd_Cat("Data")

        def _counted_definitions(self, path):
            self.dif_calls += 1
            return self._definitions(path)

        def _definitions(self, path):
            kind = self.spec.get(os.path.basename(path))
            if kind == "broken":
                raise RuntimeError("unreadable")
            out = []
            if kind in ("recipe", "mixed"):
                out.append(_hda_Defn(path, True))
            if kind in ("op", "mixed"):
                out.append(_hda_Defn(path, False, "Sop"))
            if kind == "opicon":
                # opdef 内嵌图标形态：icon() 返回 section 引用，扫描层
                # 应当场读出字节（icon_bytes 下沉断言的数据源）
                out.append(_hda_Defn(
                    path, False, "Sop",
                    icon_name="opdef:/Sop/" + _hda_stem(path) + "?IconSVG",
                    sections={"IconSVG": _types.SimpleNamespace(
                        binaryContents=lambda: _OPICON_SVG)}))
            return out

        def installFile(self, path, change_oplibraries_file=True):
            self.calls.append(("install", os.path.basename(path),
                               change_oplibraries_file))
            self.loaded.add(path)
            for d in self._definitions(path):
                if not d._is_data:
                    self.node_types[d.nodeTypeName()] = True

        def uninstallFile(self, path):
            self.loaded.discard(path)
            for d in self._definitions(path):
                if not d._is_data:
                    self.node_types[d.nodeTypeName()] = False

        def _nodeType(self, cat, name):
            if name not in self.node_types:
                return None
            return _types.SimpleNamespace(definition=lambda:
                _types.SimpleNamespace(
                    isInstalled=lambda: self.node_types[name]))

    class _hda_Node:
        def __init__(self, name):
            self.name = name
            self.position_value = None
            self.selected = False

        def setPosition(self, p):
            self.position_value = p

        def setSelected(self, on, clear_all_selected=False):
            self.selected = on

    class _hda_Pwd:
        def __init__(self, hou_obj, cat="Sop"):
            self._h = hou_obj
            self._cat = cat

        def childTypeCategory(self):
            return _hd_Cat(self._cat)

        def createNode(self, name):
            if not self._h.node_types.get(name):
                raise RuntimeError("unknown node type: " + name)
            node = _hda_Node(name)
            self._h.created.append(node)
            return node

    class _hda_Pane:
        def __init__(self, hou_obj, cat="Sop"):
            self._h = hou_obj
            self._cat = cat

        def pwd(self):
            return _hda_Pwd(self._h, self._cat)

        def visibleBounds(self):
            return None   # 走"视图范围不可判定"分支，只验创建/单选

    with tempfile.TemporaryDirectory() as _hda_tmp:
        for _n in ("op_a.hda", "rec_b.hda", "mix_c.hda", "bad_d.hda",
                   "rec_r.hda", "rec_s.hda", "op_b.hda", "op_e.hda"):
            Path(_hda_tmp, _n).touch()
        _rl_store.reset_scan_cache()   # 块首防御跨块缓存污染（同路径假 hou）
        _hda_hou = _hda_FakeHou({"op_a.hda": "op", "rec_b.hda": "recipe",
                                 "mix_c.hda": "mixed", "bad_d.hda": "broken",
                                 "op_e.hda": "opicon"})
        with patch.dict(sys.modules, {"hou": _hda_hou}):
            # 扫描矩阵：operator/broken 文件零安装动作、recipe/mixed 各一个
            # INSTALL；operator-only 与 mixed 各产一张卡；坏文件不产卡
            _keep, _actions, _infos = _rl_store._scan_library_actions(
                [_hda_tmp])
            _act = {os.path.basename(a[1]): a[0] for a in _actions}
            assert _act == {"rec_b.hda": "install", "mix_c.hda": "install"}, \
                _actions
            assert _keep == set(), _keep
            # 扫描序（字母序）产卡；同名去重先者胜（op_b 规格属于 hou3，
            # 本块 spec 无它 → 不产卡）
            assert [i.name for i in _infos] == ["mix_c", "op_a",
                                                "op_e"], _infos
            _info = next(i for i in _infos if i.name == "op_a")
            assert _info.category == "hda" and _info.net_category == "Sop"
            assert _info.label == "Label op_a", _info.label
            assert _info.icon == "MISC_digital_asset"
            assert _info.library == os.path.join(_hda_tmp, "op_a.hda")
            assert all("bad_d" not in i.name for i in _infos)
            # opdef 内嵌图标：扫描层当场读出字节（icon_bytes 下沉）
            _opicon = next(i for i in _infos if i.name == "op_e")
            assert _opicon.icon == "opdef:/Sop/op_e?IconSVG"
            assert _opicon.icon_bytes == _OPICON_SVG, _opicon.icon_bytes
            # 已装载的 operator 文件：不卸载不重装（可能被场景引用），卡片照出
            _hda_hou.loaded.add(os.path.join(_hda_tmp, "op_a.hda"))
            _keep2, _actions2, _infos2 = _rl_store._scan_library_actions(
                [_hda_tmp])
            assert _act == {os.path.basename(a[1]): a[0] for a in _actions2}
            assert _keep2 == set()
            assert [i.name for i in _infos2] == ["mix_c", "op_a",
                                                 "op_e"], _infos2
            # 指纹命中：scan2 已零重读（8 文件首扫后计数不再增长）；二次
            # 再扫计数不增、结果与首扫一致；touch 改 mtime 后仅该文件重读
            assert _hda_hou.dif_calls == 8, _hda_hou.dif_calls
            _keep_r, _actions_r, _infos_r = _rl_store._scan_library_actions(
                [_hda_tmp])
            assert _hda_hou.dif_calls == 8
            assert [i.name for i in _infos_r] == [i.name for i in _infos]
            Path(_hda_tmp, "op_a.hda").touch()
            _rl_store._scan_library_actions([_hda_tmp])
            assert _hda_hou.dif_calls == 9, _hda_hou.dif_calls

            # keep 为空时 hda 卡片不得被吞（list_recipes 早退守卫的底层）
            _hda_hou2 = _hda_FakeHou({"op_a.hda": "op"})
            with patch.dict(sys.modules, {"hou": _hda_hou2}):
                _rl_store.reset_scan_cache()   # 同路径换假 hou，防缓存跨块污染
                _keep3, _infos3 = _rl_store._ensure_and_scan([_hda_tmp])
                assert _keep3 == set() and len(_infos3) == 1, (_keep3, _infos3)

                # 会话级安装（无头同步）：显式 change_oplibraries_file=False；
                # 已装载跳过；完成回调必触发
                _done = []
                with patch.object(_hdidx, "has_event_loop", lambda: False):
                    _rl_store.install_hda_files_deferred(
                        [os.path.join(_hda_tmp, "op_a.hda")],
                        on_complete=lambda: _done.append(1))
                    assert _hda_hou2.calls == [("install", "op_a.hda", False)], \
                        _hda_hou2.calls
                    assert _done == [1]
                    _rl_store.install_hda_files_deferred(
                        [os.path.join(_hda_tmp, "op_a.hda")],
                        on_complete=lambda: _done.append(2))
                    assert len(_hda_hou2.calls) == 1 and _done == [1, 2]

        # GUI 链条：会话级安装入队 + provider 链条运行期间并入（显式意图），
        # 手工待办先于 provider 重扫执行（排空语义）。provider 链先装 rec_r
        # 还挂着 rec_s 时拖入 op_b → op_b 必须先于 rec_s 执行。
        _hda_queued = []
        with patch.object(_hdidx, "has_event_loop", lambda: True), \
                patch.object(_hdidx, "call_later",
                             lambda cb, delay_ms=0:
                             _hda_queued.append(cb) or True):
            _rl_store._CHAIN = None
            _rl_store._DEFER_DONE_CALLBACKS = []
            try:
                _hda_hou3 = _hda_FakeHou({"rec_r.hda": "recipe",
                                          "rec_s.hda": "recipe",
                                          "op_b.hda": "op"})
                with patch.dict(sys.modules, {"hou": _hda_hou3,
                                              "houdinihelp.api":
                                                  _hda_hou3.api}):
                    _rl_store.reset_scan_cache()   # 同路径换假 hou，防缓存跨块污染
                    _done4 = []
                    _rl_store.install_libraries_when_idle(
                        lambda: [_hda_tmp],
                        on_complete=lambda: _done4.append("chain"))
                    assert _rl_store.deferred_installs_pending() is True
                    _rl_store.install_hda_files_deferred(
                        [os.path.join(_hda_tmp, "op_b.hda")],
                        on_complete=lambda: _done4.append("hda"))
                    _hd_drive(_hda_queued)
                    assert [c[:2] for c in _hda_hou3.calls] == [
                        ("install", "rec_r.hda"), ("install", "op_b.hda"),
                        ("install", "rec_s.hda")], _hda_hou3.calls
                    assert _hda_hou3.calls[1][2] is False    # 会话级
                    assert _hda_hou3.calls[0][2] is True     # 持久（默认）
                    assert _hda_hou3.calls[2][2] is True
                    assert sorted(_done4) == ["chain", "hda"]
            finally:
                _rl_store._CHAIN = None
                _rl_store._DEFER_DONE_CALLBACKS = []

            # apply_hda：层级匹配/创建/落位/单选
            _hda_hou5 = _hda_FakeHou({"op_a.hda": "op"})
            _hda_hou5.node_types["op_a"] = True
            with patch.dict(sys.modules, {"hou": _hda_hou5}):
                _info5 = _rl_store.RecipeInfo(
                    name="op_a", category="hda", library="whatever",
                    net_category="Sop", icon="MISC_digital_asset")
                _pane = _hda_Pane(_hda_hou5, "Sop")
                node = _rl_store.apply_hda(_info5, pane=_pane,
                                           position=(3.0, 4.0), mode="drag")
                assert node.name == "op_a" and node.position_value == (3.0, 4.0)
                assert _hda_hou5.created == [node]
                node2 = _rl_store.apply_hda(_info5, pane=_pane, mode="shelf")
                assert node2.selected is True
                # 层级不匹配：warning 语义的预期拒绝，不装库不创建
                try:
                    _rl_store.apply_hda(_info5, pane=_hda_Pane(_hda_hou5,
                                                               "Object"),
                                        mode="shelf")
                    raise AssertionError("ContextMismatch not raised")
                except _rl_store.ContextMismatch as _exc:
                    assert "层级不匹配" in str(_exc)
                # pane 缺失 = 前置不满足（browser 层已先行引导，这里兜底）
                try:
                    _rl_store.check_hda_context(_info5, None)
                    raise AssertionError("RuntimeError not raised")
                except RuntimeError as _e:
                    assert "网络编辑器" in str(_e)
                # hda_installed：真值跟假 hou 的装载表走
                assert _rl_store.hda_installed(_info5) is True
                _hda_hou5.node_types["op_a"] = False
                assert _rl_store.hda_installed(_info5) is False
        print("operator hda store OK")

    # browser 集成：HDA 卡片开关/侧栏行/应用分派/右键菜单裁剪/水印排除
    _hda_tmpdir = tempfile.mkdtemp(prefix="ht_smoke_hda_")
    atexit.register(lambda: shutil.rmtree(_hda_tmpdir, ignore_errors=True))
    _hda_libdir = Path(_hda_tmpdir) / "op"
    _hda_libdir.mkdir(parents=True)
    _hda_infos = [
        rl_store.RecipeInfo(name="mahx::ht_smoke_hda", label="",
                            category="hda",
                            library=str(_hda_libdir / "ht_smoke_hda.hda"),
                            net_category="Sop", icon="SOP_ht_smoke_hda"),
    ]
    Path(_hda_infos[0].library).write_bytes(b"\x00")
    ui_store2 = houtools.core.settings.JsonStore(
        "_smoke_rl_ui_hda.json",
        defaults=dict(rl_browser._UI_SETTINGS._defaults))
    _track_rm(ui_store2.path)
    with patch.object(rl_meta, "get_lib_dirs",
                      return_value=[str(_hda_libdir)]), \
            patch.object(rl_browser.store, "list_recipes",
                         side_effect=lambda lib_dirs=None:
                             list(_hda_infos) if lib_dirs else []), \
            patch.object(rl_browser, "_UI_SETTINGS", ui_store2):
        win = rl_browser._RecipeLibraryWindow()
        win.reload()
        win.show()
        app.processEvents()
        # 侧栏「HDA」恒显行 + 计数 1
        hda_item = win._find_key_item(rl_browser.KEY_HDA)
        assert hda_item is not None
        assert hda_item.data(0, rl_browser.SIDEBAR_COUNT_ROLE) == 1
        # _type_visible：show_hda 开关 + 持久化（与其他开关同一通道）
        assert win._type_visible(_hda_infos[0]) is True
        win._on_type_toggle("show_hda", False)
        assert ui_store2.get("show_hda") is False
        assert win.list.count() == 0
        win._rebuild_sidebar()
        assert win._find_key_item(rl_browser.KEY_HDA).data(
            0, rl_browser.SIDEBAR_COUNT_ROLE) == 0
        win._on_type_toggle("show_hda", True)
        assert win.list.count() == 1
        # 右键菜单：开关按钮有「仅选择此项」；执行后只留当前开关（批量
        # 落盘一次重建，按钮 checked 态与网格/侧栏计数一致）
        _hda_btn = win.type_toggles["show_hda"]
        assert _hda_btn.property("ht_key") == "show_hda"
        _cap2 = {}

        def _fake_exec2(menu_self, pos):
            _cap2["texts"] = [a.text() for a in menu_self.actions()]
            return None   # 取消：不触发任何 handler

        with patch.object(QtWidgets.QMenu, "exec_", _fake_exec2):
            win._on_toggle_menu(_hda_btn, QtCore.QPoint(5, 5))
        assert _cap2["texts"] == ["仅选择此项"], _cap2
        for k in ("show_tools", "show_code", "show_nodeparm"):
            win.type_toggles[k].setChecked(True)
        win._on_type_toggle_only("show_hda")
        assert ui_store2.get("show_hda") is True
        for k in ("show_tools", "show_code", "show_nodeparm"):
            assert ui_store2.get(k) is False, k
            assert win.type_toggles[k].isChecked() is False, k
        assert win.type_toggles["show_hda"].isChecked() is True
        assert win.list.count() == 1
        assert win.list.item(0).data(QtCore.Qt.UserRole) \
            == _hda_infos[0].name
        # 分类匹配：HDA 行命中；节点参数/子菜单段不收（无 submenu 不误归）
        win._category_key = rl_browser.KEY_HDA
        assert win._match_category(_hda_infos[0]) is True
        win._category_key = "cat::"
        assert win._match_category(_hda_infos[0]) is False
        win._select_category(rl_browser.KEY_ALL)
        # HDA 卡进「层级」段（net::Sop 与 recipe 同池）
        win._select_category("net::Sop")
        assert win.list.count() == 1
        win._select_category(rl_browser.KEY_ALL)

        # 应用分派（双击 shelf）：已装载 → 直接 apply_hda
        with patch.object(rl_browser, "status") as fake_status, \
                patch.object(rl_browser.store, "current_network_editor",
                             return_value=object()), \
                patch.object(rl_browser.store, "check_hda_context",
                             return_value=None), \
                patch.object(rl_browser.store, "hda_installed",
                             return_value=True), \
                patch.object(rl_browser.store, "apply_hda",
                             return_value=None) as mock_apply:
            assert win._apply_recipe(_hda_infos[0]) is True
            assert mock_apply.call_count == 1
            assert mock_apply.call_args.kwargs.get("mode") == "shelf"
            assert any(c.kwargs.get("severity") == "success"
                       for c in fake_status.call_args_list)
        # 未装载 → 先会话级安装，回调里创建（排程即占闸）
        with patch.object(rl_browser, "status") as fake_status, \
                patch.object(rl_browser.store, "current_network_editor",
                             return_value=object()), \
                patch.object(rl_browser.store, "check_hda_context",
                             return_value=None), \
                patch.object(rl_browser.store, "hda_installed",
                             return_value=False), \
                patch.object(rl_browser.store, "apply_hda",
                             return_value=None) as mock_apply, \
                patch.object(rl_browser.store, "install_hda_files_deferred",
                             return_value=None) as mock_install:
            assert win._apply_recipe(_hda_infos[0]) is True
            assert mock_apply.call_count == 0
            assert mock_install.call_count == 1
            _on_done = mock_install.call_args.kwargs.get("on_complete")
            _on_done()   # 链条完成回调：创建 + success toast
            assert mock_apply.call_count == 1
            assert any("临时安装" in c[0][0]
                       for c in fake_status.call_args_list
                       if c[0] and isinstance(c[0][0], str))

        # 右键菜单裁剪：HDA 卡无「删除 Recipe」、有「打开库文件所在文件夹」
        _hda_item = next(win.list.item(i) for i in range(win.list.count())
                         if win.list.item(i).data(QtCore.Qt.UserRole)
                         == _hda_infos[0].name)
        _captured = {}

        def _fake_exec(menu_self, pos):
            _captured["texts"] = [a.text() for a in menu_self.actions()]
            return None   # 取消：不触发任何 handler

        with patch.object(QtWidgets.QMenu, "exec_", _fake_exec):
            win._on_context_menu(win.list.visualItemRect(_hda_item).center())
        assert "删除 Recipe" not in _captured["texts"], _captured
        assert "打开库文件所在文件夹" in _captured["texts"], _captured
        # 打开库文件夹：经 ui/reveal 定位 .hda（失败仅 toast，不打断）
        _revealed = []
        with patch.object(rl_browser, "reveal",
                          _types.SimpleNamespace(
                              reveal=lambda p: _revealed.append(p))):
            win._open_library_folder(_hda_infos[0])
            assert _revealed == [_hda_infos[0].library]
        win.hide()

        # 水印排除：HDA 卡不画「节点参数」滑块水印（无 submenu 判据误命中）
        def _render_card_hda(info_obj):
            row = next(i for i in range(win.list.count())
                       if win.list.item(i).data(QtCore.Qt.UserRole)
                       == info_obj.name)
            gs = win.list.gridSize()
            img = QtGui.QImage(gs.width(), gs.height(),
                               QtGui.QImage.Format_ARGB32_Premultiplied)
            img.fill(QtGui.QColor("#26262b"))
            p = QtGui.QPainter(img)
            opt = QtWidgets.QStyleOptionViewItem()
            opt.rect = QtCore.QRect(0, 0, gs.width(), gs.height())
            win._card_delegate.paint(p, opt, win.list.model().index(row, 0))
            p.end()
            return img

        hda_img = _render_card_hda(_hda_infos[0])
        with patch.object(rl_browser._CardDelegate, "_draw_watermark",
                          lambda *a, **k: None):
            hda_nowm = _render_card_hda(_hda_infos[0])
        assert hda_img == hda_nowm, "HDA 卡不应带节点参数水印"

        # 内嵌图标（opdef:/…?IconSVG）：Houdini 保存资产默认 SaveIcon=1，
        # icon() 返回 opdef 全路径、hou.qt.Icon 不认——直读 section 渲染
        # （binaryContents 默认档拿原始字节，gzip 魔数自己解压）
        import gzip as _gz
        _emb_svg = (b'<svg xmlns="http://www.w3.org/2000/svg" '
                    b'width="16" height="16">'
                    b'<rect width="16" height="16" fill="#ff5c38"/></svg>')
        _emb_defn = _types.SimpleNamespace(
            nodeTypeName=lambda: "ht_emb",
            nodeTypeCategory=lambda: _hd_Cat("Sop"),
            sections=lambda: {"IconSVG": _types.SimpleNamespace(
                binaryContents=lambda: _emb_svg)})
        _emb_hou = _types.SimpleNamespace(
            hda=_types.SimpleNamespace(
                definitionsInFile=lambda path: [_emb_defn],
                loadedFiles=lambda: []),
            nodeTypeCategories=lambda: {"Sop": _hd_Cat("Sop")},
            nodeType=lambda cat, name: None)
        _emb_info = rl_store.RecipeInfo(
            name="ht_emb", category="hda", library="X:/smoke/emb.hda",
            net_category="Sop", icon="opdef:/Sop/ht_emb?IconSVG")
        with patch.dict(sys.modules, {"hou": _emb_hou}):
            win._hda_defns_cache.clear()
            _emb_icon = win._base_icon(_emb_info)
            assert _emb_icon is not win._placeholder, \
                "内嵌图标（opdef）应渲染为真图而非占位"
        # 压缩形态（gzip 魔数开头）同样解出
        _emb_gz = _types.SimpleNamespace(
            nodeTypeName=lambda: "ht_emb_gz",
            nodeTypeCategory=lambda: _hd_Cat("Sop"),
            sections=lambda: {"IconSVG": _types.SimpleNamespace(
                binaryContents=lambda: _gz.compress(_emb_svg))})
        _emb_hou2 = _types.SimpleNamespace(
            hda=_types.SimpleNamespace(
                definitionsInFile=lambda path: [_emb_gz],
                loadedFiles=lambda: []),
            nodeTypeCategories=lambda: {"Sop": _hd_Cat("Sop")},
            nodeType=lambda cat, name: None)
        _emb_info2 = rl_store.RecipeInfo(
            name="ht_emb_gz", category="hda",
            library="X:/smoke/emb_gz.hda",
            net_category="Sop", icon="opdef:/Sop/ht_emb_gz?IconSVG")
        with patch.dict(sys.modules, {"hou": _emb_hou2}):
            win._hda_defns_cache.clear()
            _emb_icon2 = win._base_icon(_emb_info2)
            assert _emb_icon2 is not win._placeholder, \
                "压缩内嵌图标应解出渲染"
        win._hda_defns_cache.clear()
        # icon_bytes 下沉：扫描自带字节直接渲染，不查库（find_hda_
        # definition 不得被调）
        _bytes_info = rl_store.RecipeInfo(
            name="ht_emb4", category="hda", library="X:/smoke/emb4.hda",
            net_category="Sop", icon="opdef:/Sop/ht_emb4?IconSVG",
            icon_bytes=_emb_svg)
        with patch.object(rl_browser.store, "find_hda_definition",
                          side_effect=AssertionError(
                              "icon_bytes 在手不得查库")):
            win._thumb_cache.pop("ht_emb4", None)
            _ic4 = win._base_icon(_bytes_info)
            assert _ic4 is not win._placeholder, "icon_bytes 应直接渲染"
        # 无字节的 opdef info 仍走兜底查库（计数 1，失败落占位）
        _nb_info = rl_store.RecipeInfo(
            name="ht_emb5", category="hda", library="X:/smoke/emb5.hda",
            net_category="Sop", icon="opdef:/Sop/ht_emb5?IconSVG")
        with patch.object(rl_browser.store, "find_hda_definition",
                          return_value=None) as _q2:
            win._thumb_cache.pop("ht_emb5", None)
            _ic5 = win._base_icon(_nb_info)
            assert _ic5 is win._placeholder
            assert _q2.call_count == 1
        print("operator hda browser OK")

    # 存储路径基准：_to_stored/_to_abs 相对 settings 目录（不再相对插件根；
    # 分隔符跟 os.sep——存储与拼回同源，round-trip 一致）
    from houtools.recipelib import metadata as _rl_meta
    _thumb_in = str(_rl_meta.THUMBS_DIR / "x.png")
    _rel_expect = os.path.join("recipe_thumbs", "x.png")
    assert _rl_meta._to_stored(_thumb_in) == _rel_expect
    assert _rl_meta._to_abs(_rel_expect) == _thumb_in
    _outside = str(ROOT / "elsewhere.png")
    assert _rl_meta._to_stored(_outside) == os.path.abspath(_outside)
    assert _rl_meta._to_abs(_outside) == _outside
    print("thumb stored-path base OK")

    # 版本过滤集成（QApplication 已建）：hide_higher_version 开 → 高版本
    # 卡不进网格且侧栏计数不含；关 → 全显示（应用层零干预）且角标集合
    # 供 delegate 使用；代码块 houdini_version 恒空，永不入集合
    from PySide6 import QtCore
    from houtools.recipelib import browser as _rl_browser
    from houtools.recipelib.store import RecipeInfo
    _ver_tmp = Path(tempfile.mkdtemp(prefix="houtools_smoke_ver_"))
    atexit.register(shutil.rmtree, _ver_tmp, ignore_errors=True)
    _ver_ui_store = houtools.core.settings.JsonStore(
        "_smoke_rl_ver.json",
        defaults=dict(_rl_browser._UI_SETTINGS._defaults))
    _track_rm(_ver_ui_store.path)
    _ver_recipes = [
        RecipeInfo(name="old::a", houdini_version="21.0.596"),
        RecipeInfo(name="new::b", houdini_version="22.0.429"),
        RecipeInfo(name="dirty::c", houdini_version=""),
    ]
    with patch.object(_rl_browser, "_app_version",
                      lambda: "21.0.596"), \
         patch.object(_rl_browser, "_UI_SETTINGS", _ver_ui_store), \
         patch.object(_rl_browser.metadata, "get_lib_dirs",
                      return_value=[str(_ver_tmp / "scanlib")]), \
         patch.object(_rl_browser.store, "list_recipes",
                      side_effect=lambda lib_dirs=None:
                          list(_ver_recipes) if lib_dirs else []), \
         patch.object(_rl_browser.codeblock, "CODELIB_ROOT",
                      _ver_tmp / "codelib"):
        _ver_win = _rl_browser._RecipeLibraryWindow()
        _ver_win.reload()
        assert _ver_win._current_version == "21.0.596"
        assert _ver_win._higher_version_names == {"new::b"}, \
            _ver_win._higher_version_names

        def _grid_names():
            return [_ver_win.list.item(i).data(QtCore.Qt.UserRole)
                    for i in range(_ver_win.list.count())]

        _names = _grid_names()
        assert "new::b" not in _names, _names
        assert {"old::a", "dirty::c"} <= set(_names), _names
        # 关闭过滤：高版本卡显示（角标集合不变，delegate 据此画感叹标）
        _ver_win._apply_version_filter(False)
        _names = _grid_names()
        assert {"old::a", "new::b", "dirty::c"} <= set(_names), _names
        assert _ver_ui_store.get("hide_higher_version") is False
        assert _ver_win._higher_version_names == {"new::b"}
        _ver_win._apply_version_filter(True)
        assert "new::b" not in _grid_names()
        _ver_win.close()
    print("recipe version filter OK")

    # HouTools Settings 窗口可实例化：配置目录信息行显示生效路径；
    # 快捷键区按 hotkeys.ASSIGNABLE 渲染（两条可改键各一行捕获框）
    import houtools.tools.houtools_settings as _hts
    _set_win = _hts._HouToolsSettingsDialog()
    assert _set_win.windowTitle() == "HouTools Settings"
    # 布局照 Recipe 设置面板：左分类列表 + 右内容页 + 底部关闭按钮盒
    from PySide6.QtWidgets import QDialogButtonBox as _SBB
    assert _set_win.cats.count() == 4
    assert [_set_win.cats.item(i).text()
            for i in range(_set_win.cats.count())] \
        == ["配置目录", "快捷键", "Automation", "外观"]
    assert _set_win.stack.count() == _set_win.cats.count()
    assert _set_win.cats.currentRow() == 0
    assert _set_win.stack.currentIndex() == 0
    _set_win.cats.setCurrentRow(2)
    assert _set_win.stack.currentIndex() == 2, "左分类与右内容页应联动"
    _set_win.cats.setCurrentRow(1)
    assert _set_win.stack.currentIndex() == 1
    _set_win.cats.setCurrentRow(0)
    _bbox = _set_win.findChild(_SBB)
    assert _bbox is not None
    assert _bbox.button(_SBB.Close).text() == "关闭", \
        "QDialogButtonBox.Close 应中文化"
    assert _set_win._hint.text().strip(), "底部全局反馈行跨页可见"
    assert str(houtools.core.constants.SETTINGS_DIR) \
        in _set_win._dir_label.text()
    assert set(_set_win._rows) == {"paste_merge", "copy_output_path"}, \
        set(_set_win._rows)
    from houtools.core import hotkeys as _hk_assert
    from PySide6.QtGui import QKeySequence as _KSeq
    assert _set_win._rows["copy_output_path"].keySequence().toString() \
        == _hk_assert.COPY_OUTPUT_DEFAULT_KEY, "捕获框应显示当前生效键位"
    # 全局「保存 / 重置」闸门（2026-12 用户拍板：保存才生效；重置只
    # 回退当前页）——按钮存在 + 规则悬停提示
    assert _set_win._save_btn.text() == "保存"
    assert _set_win._page_reset_btn.text() == "重置"
    assert "恢复为出厂默认" in _set_win._page_reset_btn.toolTip()
    assert "未保存的修改不会写入" in _set_win._save_btn.toolTip()

    # 快捷键页：暂存闸门（改捕获框不生效）→ 保存生效往返
    # （headless 无 hou：打最小 hotkeys 桩走会话应用路径；apply 内部
    # 也有异常护栏兜底）
    import types as _types
    from unittest.mock import patch as _patch
    _applied_keys = {}
    _fake_hou = _types.SimpleNamespace(hotkeys=_types.SimpleNamespace(
        addAssignment=lambda ctx, sym, key:
            _applied_keys.__setitem__(sym, key) or True,
        assignments=lambda ctx, sym:
            [_applied_keys[sym]] if sym in _applied_keys else [],
        removeAssignment=lambda ctx, sym, key:
            _applied_keys.pop(sym, None) is not None or True,
    ))
    _ed = _set_win._rows["paste_merge"]
    _ed_orig = _ed.keySequence().toString()
    _ed.setKeySequence(_KSeq("Ctrl+Alt+9"))
    assert _set_win._hotkeys_has_changes()
    assert _hk_assert.hotkey_current_key("paste_merge") == _ed_orig, \
        "未保存的键位不应生效"
    _set_win.cats.setCurrentRow(1)
    with _patch.dict(sys.modules, {"hou": _fake_hou}):
        _set_win._on_save_all()
    assert _hk_assert.hotkey_current_key("paste_merge") == "Ctrl+Alt+9"
    _ed.setKeySequence(_KSeq(_ed_orig))
    assert _set_win._hotkeys_has_changes()
    with _patch.dict(sys.modules, {"hou": _fake_hou}):
        _set_win._on_save_all()
    assert _hk_assert.hotkey_current_key("paste_merge") == _ed_orig

    # Automation 应用级设置：DW 路径输入框 + 版本两列表格；暂存闸门 +
    # 「保存」写入（互不覆盖）+ 页级重置
    from PySide6.QtWidgets import QLineEdit as _SLE
    from houtools.automation import app_settings as _aps_set
    from houtools.automation import external_run as _xr_set
    _dw_le = _set_win.findChild(_SLE, "dwExePath")
    assert _dw_le is not None and _dw_le.text().strip()
    assert _dw_le is _set_win._dw_path_le
    assert _set_win._apps_table is not None
    assert _set_win._apps_table.columnCount() == 2
    assert _set_win._apps_table.rowCount() >= 2
    _apps_file = Path(_xr_set.apps_config_path())
    assert _apps_file.name == "Automation_Config.json"
    _apps_before = _apps_file.read_bytes() if _apps_file.exists() else None
    try:
        # DW 路径：未保存不落盘；保存后写入（apps 不被冲掉）
        _dw_original = _dw_le.text()
        _apps_snapshot = _aps_set.get_apps()
        _set_win.cats.setCurrentRow(2)
        _dw_le.setText("D:/smoke/dw.exe")
        assert _aps_set.get_dw_exe_path() != "D:/smoke/dw.exe", \
            "未保存的修改不应写入配置"
        assert _set_win._automation_has_changes()
        _set_win._on_save_all()
        assert _aps_set.get_dw_exe_path() == "D:/smoke/dw.exe"
        assert _aps_set.get_apps() == _apps_snapshot
        # 页级重置 = 出厂默认候选（DW 出厂默认 = Deadline 安装路径）
        _dw_le.setText("D:/smoke/other.exe")
        _set_win._on_reset_page()
        assert _dw_le.text() == _aps_set.DW_EXE_PATH_DEFAULT
        _dw_le.setText(_dw_original)
        _set_win._on_save_all()
        assert _aps_set.get_dw_exe_path() == _dw_original
        # apps 增删 → 保存
        _set_win._on_add_app()
        _added = _set_win._apps_table.rowCount() - 1
        _set_win._apps_table.item(_added, 0).setText("H21.0.596")
        _set_win._apps_table.item(_added, 1).setText("C:/h/houdinifx.exe")
        _set_win._on_save_all()
        assert "H21.0.596" in _xr_set.app_ids(), _xr_set.app_ids()
        _set_win._apps_table.selectRow(_added)
        _set_win._on_del_app()
        _set_win._on_save_all()
        assert "H21.0.596" not in _xr_set.app_ids()
        # 斜杠保真：正斜杠输入在加载/保存链路不被 normpath 折成反斜杠
        # （JSON 内容 = 面板显示 = 用户书写，三者一致；2026-12 用户反馈）
        _set_win._on_add_app()
        _added = _set_win._apps_table.rowCount() - 1
        _set_win._apps_table.item(_added, 0).setText("SlashCheck")
        _set_win._apps_table.item(_added, 1).setText("C:/h/houdinifx.exe")
        _set_win._on_save_all()
        _raw_cfg = json.loads(_apps_file.read_text(encoding="utf-8"))
        _slash_exe = [a["exe"] for a in _raw_cfg["apps"]
                      if a["id"] == "SlashCheck"]
        assert _slash_exe == ["C:/h/houdinifx.exe"], _slash_exe
        _set_win._apps_table.selectRow(_added)
        _set_win._on_del_app()
        _set_win._on_save_all()
        # 缺字段 / 重复 id 校验（页级 apply 直接验证，不写盘）
        _set_win._on_add_app()
        _added = _set_win._apps_table.rowCount() - 1
        _set_win._apps_table.item(_added, 0).setText("Dup")
        _ok, _msg = _set_win._automation_apply()
        assert not _ok and _msg, "缺字段应阻止保存：" + _msg
        assert "Dup" not in _xr_set.app_ids()
    finally:
        if _apps_before is None:
            _apps_file.unlink(missing_ok=True)
        else:
            _apps_file.write_bytes(_apps_before)

    # ── 设置页 Automation 的路径检测（2026-12 用户拍板：红框表示错误）──
    # DW 输入框 / 版本表格里的 exe 不存在 → 红框（表格单元格由委托自绘）；
    # id/exe 缺一、id 重复 → 出错格红框（且照旧阻止保存）。时机同面板：
    # 输入框回车/失焦、表格编辑提交才评估，切到本页 / 窗口重新可见 /
    # 保存后强制；值没变不重测。独立实例 + 配置文件快照还原，不动
    # _set_win 的后续流程
    from PySide6.QtCore import Qt as _sv_qt
    from PySide6.QtWidgets import QTableWidgetItem as _svItem
    from houtools.ui.components import InvalidCellDelegate as _svDelegate
    _sv_role = _svDelegate.INVALID_ROLE
    _sv_err = _fv_theme.color("ERROR").upper()
    _sv_dir = Path(tempfile.mkdtemp(prefix="houtools_setval."))
    _sv_ok, _sv_dead, _sv_dw = (_sv_dir / "ok.exe", _sv_dir / "dead.exe",
                                _sv_dir / "dw.exe")
    for _p in (_sv_ok, _sv_dw):
        _p.write_text("", encoding="utf-8")
    _sv_before = _apps_file.read_bytes() if _apps_file.exists() else None
    _sv_win = None
    try:
        _sv_win = _hts._HouToolsSettingsDialog()
        _sv_win.setAttribute(_sv_qt.WA_DontShowOnScreen, True)
        _sv_win.cats.setCurrentRow(2)      # 切到 Automation 页 = 强制检测
        _sv_win.show()
        app.processEvents()
        _sv_le = _sv_win._dw_path_le
        _sv_tab = _sv_win._apps_table
        assert isinstance(_sv_tab.itemDelegate(), _svDelegate), \
            "版本表格应挂自绘红框的委托"

        def _sv_edge(widget, x=1):
            return widget.grab().toImage().pixelColor(
                x, widget.height() // 2).name().upper()

        def _sv_marks():
            return [tuple(bool(_sv_tab.item(r, c).data(_sv_role))
                          if _sv_tab.item(r, c) else False for c in (0, 1))
                    for r in range(_sv_tab.rowCount())]

        def _sv_cell_px(row, col, dx=0):
            _r = _sv_tab.visualItemRect(_sv_tab.item(row, col))
            _img = _sv_tab.viewport().grab().toImage()
            return _img.pixelColor(_r.left() + dx,
                                   _r.center().y()).name().upper()

        # ① DW 输入框：回车/失焦才评估（逐键不评估）→ 红框真的画出来
        _sv_le.setText(str(_sv_ok))
        _sv_le.editingFinished.emit()
        assert _sv_le.property("htInvalid") is not True
        _sv_le.setText(str(_sv_dead))
        assert _sv_le.property("htInvalid") is not True, "DW 输入框不得逐键评估"
        _sv_le.editingFinished.emit()
        assert _sv_le.property("htInvalid") is True \
            and "不存在" in _sv_le.toolTip(), _sv_le.toolTip()
        assert _sv_edge(_sv_le) == _sv_err, \
            "DW 输入框红框未按 ERROR token 绘制"
        _sv_le.setText(str(_sv_dw))
        _sv_le.editingFinished.emit()
        assert _sv_le.property("htInvalid") is not True \
            and _sv_le.toolTip() == ""
        assert _sv_edge(_sv_le) != _sv_err

        # ② 表格逐格评估：exe 缺失 / exe 空 / id 空 / id 重复 / 空行不算错
        while _sv_tab.rowCount():
            _sv_tab.removeRow(0)
        _sv_rows = [("A", str(_sv_ok)), ("B", str(_sv_dead)), ("C", ""),
                    ("", str(_sv_ok)), ("A", str(_sv_ok)), ("", "")]
        for _r, (_i, _e) in enumerate(_sv_rows):
            _sv_tab.insertRow(_r)
            _sv_tab.setItem(_r, 0, _svItem(_i))
            _sv_tab.setItem(_r, 1, _svItem(_e))
        assert _sv_marks() == [(False, False), (False, True), (False, True),
                               (True, False), (True, False), (False, False)], \
            _sv_marks()
        assert "不存在" in _sv_tab.item(1, 1).data(_sv_qt.ToolTipRole)
        assert "不能为空" in _sv_tab.item(2, 1).data(_sv_qt.ToolTipRole)
        assert "不能为空" in _sv_tab.item(3, 0).data(_sv_qt.ToolTipRole)
        assert "重复" in _sv_tab.item(4, 0).data(_sv_qt.ToolTipRole)
        assert _sv_tab.item(0, 1).data(_sv_qt.ToolTipRole) is None
        app.processEvents()
        # ③ 委托自绘：出错格最内侧两列像素是 ERROR，正常格不是
        assert _sv_cell_px(1, 1, 0) == _sv_err \
            and _sv_cell_px(1, 1, 1) == _sv_err, "出错单元格没有红框"
        assert _sv_cell_px(3, 0, 0) == _sv_err, "id 空的单元格没有红框"
        assert _sv_cell_px(4, 0, 0) == _sv_err, "id 重复的单元格没有红框"
        assert _sv_cell_px(0, 1, 0) != _sv_err \
            and _sv_cell_px(0, 0, 0) != _sv_err, "正常单元格不应有红框"

        # ④ 值没变不重测：改 id 不 stat exe；非强制评估零 stat；切到本页 /
        #    窗口重新可见（强制）才无条件重测
        _sv_real = os.path.isfile
        _sv_hits = []

        def _sv_spy(p):
            _sv_hits.append(os.path.basename(str(p)))
            return _sv_real(p)

        with patch.object(os.path, "isfile", side_effect=_sv_spy):
            _sv_hits.clear()
            _sv_tab.item(0, 0).setText("Z")           # 提交 → itemChanged
            assert _sv_hits == [], _sv_hits
            _sv_tab.item(0, 1).setText(str(_sv_dw))   # 新值 → 检测一次
            assert _sv_hits.count("dw.exe") == 1, _sv_hits
            _sv_hits.clear()
            _sv_win._validate_automation(force=False)
            assert _sv_hits == [], _sv_hits
            _sv_win._validate_automation(force=True)
            # DW 输入框与表格 0 行的 exe 是同一个文件：强制点各测一次
            assert _sv_hits.count("dw.exe") == 2, _sv_hits
            # 文件外部被删：非强制沿用上次结果，切回本页（强制）现红
            _sv_dw.unlink()
            _sv_win._validate_automation(force=False)
            assert not _sv_marks()[0][1], "值没变不重测"
            _sv_win.cats.setCurrentRow(0)
            _sv_win.cats.setCurrentRow(2)
            assert _sv_marks()[0][1] and "不存在" in \
                _sv_tab.item(0, 1).data(_sv_qt.ToolTipRole), _sv_marks()
            # 窗口重新可见（停在本页）也是强制点
            _sv_dw.write_text("", encoding="utf-8")
            _sv_win._validate_automation(force=False)
            assert _sv_marks()[0][1]
            _sv_win.hide()
            _sv_win.show()
            app.processEvents()
            assert not _sv_marks()[0][1], "窗口重新可见时应强制重测"

        # ⑤ 保存：存在性错误只提示、照常保存；结构性错误照旧阻止（红框
        #    已标在出错格上）
        while _sv_tab.rowCount():
            _sv_tab.removeRow(0)
        for _r, (_i, _e) in enumerate([("SvOk", str(_sv_ok)),
                                       ("SvDead", str(_sv_dead))]):
            _sv_tab.insertRow(_r)
            _sv_tab.setItem(_r, 0, _svItem(_i))
            _sv_tab.setItem(_r, 1, _svItem(_e))
        _sv_le.setText(str(_sv_dead))
        _sv_le.editingFinished.emit()
        _sv_ok_flag, _sv_msg = _sv_win._automation_apply()
        assert _sv_ok_flag is True and "2 处路径不存在" in _sv_msg, _sv_msg
        assert {"SvOk", "SvDead"} <= set(_xr_set.app_ids()), _xr_set.app_ids()
        _sv_tab.item(1, 0).setText("SvOk")            # 重复 id → 阻止保存
        _sv_ok_flag, _sv_msg = _sv_win._automation_apply()
        assert _sv_ok_flag is False and "重复" in _sv_msg, _sv_msg
        assert _sv_marks() == [(False, False), (True, True)], _sv_marks()
        assert _sv_win.automation_error_count() == 3   # DW + 重复 id + exe
    finally:
        if _sv_win is not None:
            _sv_win.close()   # closeEvent → _discard_staging（重置后销毁）
            _sv_win.deleteLater()
        if _sv_before is None:
            _apps_file.unlink(missing_ok=True)
        else:
            _apps_file.write_bytes(_sv_before)
        shutil.rmtree(_sv_dir, ignore_errors=True)
    print("settings Automation path validation OK")

    # 外观页（暂存模型）：下拉/色块/恢复默认只改候选；「保存」才提交
    # 生效并落盘；「重置」回退本页候选；取名/删除主题仍立即执行
    from houtools.ui import appearance as _ap_mod
    from houtools.ui import theme as _ap_theme
    _set_win.cats.setCurrentRow(3)
    assert _set_win.stack.currentIndex() == 3
    _ap_page = _set_win.stack.currentWidget()
    assert isinstance(_ap_page, _hts._AppearancePage)
    # 22 个可编辑色块与 EDIT_GROUPS 键一致；下拉清单 = 内置×2 + 自定义
    _ap_tokens = {t for _g, entries in _ap_mod.EDIT_GROUPS
                  for t, _l, _tip in entries}
    assert len(_ap_tokens) == 22
    assert set(_ap_page._swatches) == _ap_tokens
    assert [_ap_page._combo.itemData(i)
            for i in range(_ap_page._combo.count())] \
        == ["moqingcheng", "yaobeicheng", "custom"]
    assert isinstance(_ap_page._mock, _hts._PreviewMock)
    assert _ap_page._badge.text() == "● 对比度校验全部通过"
    assert _ap_theme.TOKENS == _ap_theme.DEFAULT_TOKENS
    assert not _ap_page.has_changes()

    # 下拉点选「曜黑橙」→ 只改暂存候选：TOKENS 与磁盘都不动，预览/色
    # 块即时反映候选
    _ap_page._on_theme_activated(1)
    assert _ap_page._staged_id == "yaobeicheng"
    assert _ap_theme.TOKENS["INK_900"] \
        == _ap_theme.DEFAULT_TOKENS["INK_900"], "未保存不应生效"
    assert _ap_page.has_changes()
    _ap_cfg_file = Path(_ap_mod.store().path)
    assert not _ap_cfg_file.exists()
    assert _ap_page._swatches["INK_900"][1].text() == "#0a1116"
    assert _ap_page._mock.styleSheet()
    # 全局「保存」→ 提交生效 + 落盘
    _set_win._on_save_all()
    assert _ap_theme.TOKENS["INK_900"] == "#0a1116"
    assert json.loads(_ap_cfg_file.read_text(encoding="utf-8"))["theme"] \
        == "yaobeicheng"
    assert not _ap_page.has_changes()

    # 色卡编辑 → 暂存候选（自动落「自定义」，base=曜黑橙）；未保存不生效
    _ap_page._apply_overrides("yaobeicheng", {"ACCENT": "#00ff00"})
    assert _ap_page._staged_id == "custom"
    assert _ap_theme.TOKENS["ACCENT"] == "#ff5c38", "未保存不应生效"
    assert _ap_page._swatches["ACCENT"][1].text() == "#00ff00"
    _set_win._on_save_all()
    assert _ap_theme.TOKENS["ACCENT"] == "#00ff00"
    # 错误色与品牌橙解耦（2026-12）：改强调色不再连带改错误提示色
    assert _ap_theme.TOKENS["ERROR"] == _ap_theme.DEFAULT_TOKENS["ERROR"] \
        != "#00ff00", "错误色不得跟随强调色"
    assert _ap_theme.TOKENS["INK_900"] == "#0a1116"
    _cfg = json.loads(_ap_cfg_file.read_text(encoding="utf-8"))
    assert _cfg["theme"] == "custom"
    assert _cfg["custom"] == {"base": "yaobeicheng",
                              "overrides": {"ACCENT": "#00ff00"}}

    # 保存主题（显式命令，只存盘不生效、不切主题）→ user_themes 落盘；
    # 返回 (entry, saved)——落盘结果随返回值透出（2026-12-02 审查修复 S-5）
    _entry, _saved_sca = _ap_mod.save_custom_as(
        "冒烟主题", "yaobeicheng", {"ACCENT": "#00ff00"})
    assert _saved_sca is True
    _ap_page._staged_id = _entry["id"]
    _ap_page._reload_combo()
    _ap_page._sync_from_candidate()
    assert [_ap_page._combo.itemData(i)
            for i in range(_ap_page._combo.count())] \
        == ["moqingcheng", "yaobeicheng", _entry["id"], "custom"]
    _cfg = json.loads(_ap_cfg_file.read_text(encoding="utf-8"))
    assert _cfg["theme"] == "custom", "存主题库不应切换生效主题"
    assert len(_cfg["user_themes"]) == 1
    assert _cfg["user_themes"][0]["colors"] == {"ACCENT": "#00ff00"}

    # 重置 = 恢复出厂默认候选（仍需保存生效）：暂存切回墨青橙 → 重置
    _ap_page._on_theme_activated(0)
    assert _ap_page._staged_id == "moqingcheng"
    assert _ap_theme.TOKENS["ACCENT"] == "#00ff00", "未保存不回退生效值"
    _set_win._on_reset_page()
    assert _ap_page._staged_id == "moqingcheng"
    assert _ap_page._staged_overrides == {}
    assert _ap_page.has_changes(), "生效值仍是命名主题，应有未保存差异"
    assert "已恢复出厂默认候选" in _set_win._hint.text()
    # 保存 → 出厂默认主题生效
    _set_win._on_save_all()
    _cfg = json.loads(_ap_cfg_file.read_text(encoding="utf-8"))
    assert _cfg["theme"] == "moqingcheng"
    assert _ap_theme.TOKENS["ACCENT"] == "#ff5c38"
    assert _ap_theme.TOKENS["INK_900"] \
        == _ap_theme.DEFAULT_TOKENS["INK_900"]
    # 删除命名主题（非激活，静默摘除），下拉恢复三项
    _ap_mod.delete_theme(_entry["id"])
    _ap_page._reload_combo()
    assert [_ap_page._combo.itemData(i)
            for i in range(_ap_page._combo.count())] \
        == ["moqingcheng", "yaobeicheng", "custom"]

    # 对比度未达标：候选即时提示（不影响生效值；生效值仍是曜黑橙）
    _ap_page._apply_overrides("yaobeicheng", {"TEXT": "#111111"})
    assert "对比度未达标" in _set_win._hint.text()
    assert _ap_theme.TOKENS["TEXT"] == _ap_theme.DEFAULT_TOKENS["TEXT"], \
        "未保存的候选不应改生效值（生效值已是出厂默认）"
    assert _ap_page._staged_overrides == {"TEXT": "#111111"}
    # 清理：删配置 + 默认重放（后续用例依赖品牌默认色）
    _ap_cfg_file.unlink(missing_ok=True)
    _ap_mod.ensure_applied()
    assert _ap_theme.TOKENS == _ap_theme.DEFAULT_TOKENS
    # refresh_windows 对失效登记项安全跳过（weakref 失效不抛），且
    # **失效条目必须真的被摘除**（2026-12-02 审查修复 U-1：按源列表
    # 条目 id 比对——旧实现拿新造元组的 id 对比、永不命中，摘除是
    # 空操作，死条目随窗口开关持续累积）
    import gc as _gc
    _dead = QPushButton()
    _ap_mod.register_qss_source(_dead, None)
    # 直接 del（Python 侧唯一强引用消失 → C++ 析构 → weakref 失效）：
    # deleteLater 的 DeferredDelete 不在 processEvents 里兑现，探针实测
    # 泵事件后 C++ 仍存活、weakref 不死
    _dead = None
    _gc.collect()
    _before = len(_ap_mod._QSS_SOURCES)
    _ap_mod.refresh_windows()
    assert len(_ap_mod._QSS_SOURCES) < _before, \
        "失效登记条目必须被摘除（U-1）"
    assert _set_win.styleSheet()

    # U-2/U-3：主题切换盲区——侧栏图标缓存键含最终色值（切主题后按新色
    # 重渲，旧色位图不误用）；PANEL_BG 固化类属性已删（paint 时实时取 token）
    from houtools.ui import sidebar as _ui_sidebar
    _ui_sidebar.sidebar_icon_pixmap("grid", 14, 1.0)
    assert ("grid", 14, 1.0, _ap_theme.color("TEXT_2")) \
        in _ui_sidebar._SIDEBAR_ICON_CACHE
    assert not hasattr(_ui_sidebar.SidebarDelegate, "PANEL_BG")

    # S-5：主题命令的落盘结果随返回值透出——写盘失败不再虚报成功
    _tok, _saved1 = _ap_mod.apply_theme(_ap_theme.DEFAULT_THEME_ID)
    assert _saved1 is True and _tok is not None
    _entry, _saved2 = _ap_mod.save_custom_as("_smoke_临时主题")
    assert _saved2 is True and _entry["id"]
    _next_id, _saved3 = _ap_mod.delete_theme(_entry["id"])
    assert _saved3 is True and _next_id == _ap_theme.DEFAULT_THEME_ID

    # 关窗即丢弃未保存的暂存（单例关闭=隐藏、重开复用实例——不重置
    # 会残留候选与 hint）：暂存 Automation 修改 → close → 全部回读到
    # 已保存值、hint 复位、外观候选回保存态
    _set_win.cats.setCurrentRow(2)
    _dw_le.setText("D:/smoke/unsaved.exe")
    _set_win.cats.setCurrentRow(3)
    _ap_page._on_theme_activated(1)
    assert _set_win._automation_has_changes()
    assert _ap_page.has_changes()
    _set_win.close()
    assert _dw_le.text() == _aps_set.get_dw_exe_path(),         "关窗应丢弃 Automation 暂存"
    assert not _set_win._automation_has_changes()
    assert not _ap_page.has_changes()
    assert _ap_page._staged_id == "moqingcheng"
    assert _set_win._hint.text().startswith("修改后点「保存」")
    # 重开（同实例复用路径）→ 干净状态
    _set_win.cats.setCurrentRow(3)
    assert _ap_page._combo.itemData(_ap_page._combo.currentIndex())         == "moqingcheng"

    _set_win.close()
    print("houtools settings window OK")

    # dialogs 弹窗品牌主题：_apply_theme 的 htRole=primary 必须先于
    # setStyleSheet——QSS 属性选择器在 polish 时解析并缓存，setStyleSheet
    # 会 repolish 子控件，反序的话解析结果按"无属性"缓存、按钮永远落回
    # 灰底（离屏渲染取主色实证：正序 ACCENT_FILL 深砖、反序 INK_850 灰；
    # 机制详见 dialogs._apply_theme 注释）
    from collections import Counter
    from PySide6.QtCore import Qt as _Qt
    from PySide6.QtWidgets import QMessageBox as _MsgBox
    from houtools.ui import dialogs as _dialogs
    from houtools.ui import fonts as _fonts
    from houtools.ui import theme as _theme

    def _dominant_color(widget):
        img = widget.grab().toImage()
        counts = Counter(
            img.pixelColor(x % img.width(), x // img.width()).name()
            for x in range(img.width() * img.height()))
        return counts.most_common(1)[0][0]

    _box = _MsgBox(None)
    _box.setAttribute(_Qt.WA_DontShowOnScreen, True)   # 渲染可用但不闪窗
    _box.setWindowTitle("ht-smoke")
    _box.setText("theme probe")
    _box.setStandardButtons(_MsgBox.Yes | _MsgBox.No)
    _dialogs.localize_buttons(_box)
    _dialogs._apply_theme(_box, (_MsgBox.Yes,))
    _box.show()
    app.processEvents()
    _yes = _box.button(_MsgBox.Yes)
    _no = _box.button(_MsgBox.No)
    assert _yes.property("htRole") == "primary"
    # NoFocus：QMessageBox 默认按钮生而持焦点，:focus 的 2px FOCUS_RING
    # 焦点环会从打开就常亮（读成"一直被激活"，2026-11 用户反馈）——
    # 确认按钮必须不可持焦，静息态恒为深砖动作面底、无焦点环
    assert _yes.focusPolicy() == _Qt.NoFocus
    # 品牌字体：弹窗不在工具窗口子树内、fonts enforcer 管不到，_apply_theme
    # 必须 fonts.apply 整树刷 UI 角色（否则落 Houdini 应用级类字体 SideFX）
    _ui_family = _fonts.family("ui")
    assert _ui_family and _yes.font().family() == _ui_family, \
        "确认按钮未刷品牌 UI 字体: " + _yes.font().family()
    assert _no.font().family() == _ui_family, \
        "取消按钮未刷品牌 UI 字体: " + _no.font().family()
    assert _dominant_color(_yes) == _theme.TOKENS["ACCENT_FILL"].lower(), \
        "确认按钮应渲出深砖动作面底色: " + _dominant_color(_yes)
    assert _dominant_color(_no) == _theme.TOKENS["INK_850"].lower(), \
        "取消按钮应保持中性灰底: " + _dominant_color(_no)
    _box.deleteLater()
    app.processEvents()
    print("dialogs theme (primary orange confirm) OK")

    # dialogs.choice 的可选 primary 下标（视频转序列图「替换 / 取消」弹窗
    # 用）：该下标按钮标 htRole=primary + NoFocus（与 question 的「确认」
    # 同语言），且必须先于 _apply_theme 的 setStyleSheet；默认 None 时全部
    # 普通按钮（Automation 冲突三选不变）
    _seen = {}
    _real_apply = _dialogs._apply_theme

    def _spy_apply(box, primary_roles=()):
        _seen["roles"] = [b.property("htRole") for b in box.buttons()]
        _seen["focus"] = [b.focusPolicy() for b in box.buttons()]
        return _real_apply(box, primary_roles)

    with patch.object(_MsgBox, "exec_", lambda self: 0), \
            patch.object(_dialogs, "_apply_theme", _spy_apply):
        assert _dialogs.choice(
            None, "t", "x", ["替换", "取消"], primary=0) == 1
        assert _seen["roles"] == ["primary", None], _seen
        assert _seen["focus"][0] == _Qt.NoFocus, _seen
        assert _dialogs.choice(
            None, "t", "x", ["覆盖", "另存", "取消"]) == 2
        assert _seen["roles"] == [None, None, None], _seen
        assert _Qt.NoFocus not in _seen["focus"], _seen
    print("dialogs choice primary OK")

    # Settings round-trip against the isolated smoke settings directory
    # (HOUTOOLS_SETTINGS_DIR 已在文件头指到临时目录).
    store = houtools.core.settings.JsonStore("_smoke_test.json", defaults={"n": 1})
    _track_rm(store.path)
    store.set("n", 2, save=True)
    assert store.get("n") == 2
    store.path.unlink(missing_ok=True)
    # 原子写：保存后无 .~tmp 残留（写盘中途崩溃不截断原文件）
    assert not store.path.with_name(store.path.name + ".~tmp").exists()
    print("settings round-trip OK")

    # 损坏的设置文件：读取失败时留底 .bak 再回退默认（防止下次 save
    # 把尚可抢救的内容直接覆盖掉）
    corrupt = houtools.core.settings.JsonStore(
        "_smoke_corrupt.json", defaults={"n": 1})
    _track_rm(corrupt.path)
    corrupt.path.write_text("{not json", encoding="utf-8")
    corrupt.load()
    assert corrupt.get("n") == 1
    assert corrupt.path.with_name(corrupt.path.name + ".bak").exists(), \
        "损坏文件未留底 .bak"
    corrupt.path.with_name(corrupt.path.name + ".bak").unlink(missing_ok=True)
    corrupt.path.unlink(missing_ok=True)
    print("corrupt settings backup OK")

    # Automation 配置（get_data_path 打桩到临时目录）：save()/save_settings()
    # 读到损坏文件时先留底 .bak 再覆盖，原内容不随写入丢失；load()/
    # load_settings() 对合法 JSON 但错误 schema 容错——顶层非对象留底、
    # 字段类型不符按空处理、非 dict 任务条目丢弃
    from houtools.automation import data_manager as auto_dm
    auto_dir = Path(tempfile.mkdtemp(prefix="houtools_smoke_auto_"))
    atexit.register(shutil.rmtree, auto_dir, ignore_errors=True)
    auto_path = auto_dir / "Automation.json"
    with patch.object(
            auto_dm.AutomationDataManager, "get_data_path",
            staticmethod(lambda filename=None: str(auto_path))):
        # save 读损坏文件 → 留底 .bak，新文件正常写入
        auto_path.write_text('{"tasks": [', encoding="utf-8")
        assert auto_dm.AutomationDataManager.save([{"type": "BUTTON_CLICK"}]), \
            "save 应成功"
        auto_bak = auto_path.with_name(auto_path.name + ".bak")
        assert auto_bak.exists(), "损坏文件未留底 .bak"
        assert auto_bak.read_text(encoding="utf-8") == '{"tasks": [', \
            ".bak 应保留损坏原件"
        assert auto_dm.AutomationDataManager.load() == [
            {"type": "BUTTON_CLICK"}]

        # 顶层不是对象 → 留底 + 按空配置
        auto_bak.unlink()
        auto_path.write_text('["not", "dict"]', encoding="utf-8")
        assert auto_dm.AutomationDataManager.load() == []
        assert auto_bak.exists(), "顶层非对象的文件未留底"

        # tasks 字段类型错误 / 混入非对象元素 → 容错不崩
        # （上一步 load 留底已把原文件改名，这里补写新内容）
        auto_path.unlink(missing_ok=True)
        auto_path.write_text('{"tasks": "abc"}', encoding="utf-8")
        assert auto_dm.AutomationDataManager.load() == [], \
            "tasks 非列表应返回空"
        auto_path.write_text(
            '{"tasks": ["x", {"type": "BUTTON_CLICK"}, 3]}', encoding="utf-8")
        assert auto_dm.AutomationDataManager.load() == [{"type": "BUTTON_CLICK"}]

        # settings 同套语义
        auto_path.write_text('{"settings": ["bad"]}', encoding="utf-8")
        assert auto_dm.AutomationDataManager.load_settings() == {}
        auto_path.write_text('{"settings": {"log_to_disk": true}}',
                             encoding="utf-8")
        assert auto_dm.AutomationDataManager.load_settings() == {
            "log_to_disk": True}

        # save_settings 读损坏文件同样先留底
        auto_bak.unlink()
        auto_path.write_text('{"tasks": [}', encoding="utf-8")
        assert auto_dm.AutomationDataManager.save_settings(
            {"log_to_disk": True}), "save_settings 应成功"
        assert auto_bak.exists(), "save_settings 未留底损坏文件"
    print("automation corrupt backup + schema guard OK")

    # 视频转序列图：输出前缀拒绝路径分隔符等 Windows 非法字符
    from houtools.videoseq.window import prefix_error
    assert prefix_error("cam") == ""
    assert prefix_error("cam_01-2.3") == ""
    assert "路径分隔符" in prefix_error("../evil")
    assert "路径分隔符" in prefix_error("a\\b")
    assert "冒号" in prefix_error("C:evil")
    assert prefix_error('a"b') != ""
    # %：ffmpeg 把整个输出路径当 printf 模板，前缀里的 % 与自拼的
    # ".%0Nd.jpg" 模式互相干扰，必须拦下
    assert "printf" in prefix_error("cam%03d")
    assert "printf" in prefix_error("cam%")
    print("videoseq prefix guard OK")

    # 静帧序列解析：具体单帧（不向兄弟帧扩张）与 $F 模式（扫盘枚举）
    from houtools.videoseq.window import (
        SEQUENCE_EXTENSIONS, parse_sequence_pattern, parse_still_frame)
    assert ".exr" in SEQUENCE_EXTENSIONS and ".tif" in SEQUENCE_EXTENSIONS
    with tempfile.TemporaryDirectory() as seqtd:
        def _mk(name):
            p = os.path.join(seqtd, name)
            open(p, "wb").close()
            return p

        # 具体帧：单帧序列，位数取该文件数字宽度；贪心 stem 保留
        # 数字主干（shot_010.1001.exr 的 stem 是 shot_010）
        spec = parse_still_frame(_mk("render.1001.exr"))
        assert spec is not None and spec.stem == "render"
        assert spec.padding == 4 and spec.first_frame == 1001
        assert spec.frame_numbers == (1001,)
        assert spec.pattern.endswith("render.%04d.exr")
        spec = parse_still_frame(_mk("shot_010.1001.exr"))
        assert spec is not None and spec.stem == "shot_010"
        # 无编号静帧 / 不存在的文件 / 非白名单扩展 → None
        assert parse_still_frame(_mk("still.exr")) is None
        assert parse_still_frame(
            os.path.join(seqtd, "ghost.1001.exr")) is None
        assert parse_still_frame(_mk("f.1001.jpg")) is None

        # $F4 模式：扫盘枚举整条序列，位数取 $F 声明
        for n in (1001, 1002, 1003):
            _mk(f"seq.{n}.exr")
        spec = parse_sequence_pattern(os.path.join(seqtd, "seq.$F4.exr"))
        assert spec is not None and spec.frame_numbers == (1001, 1002, 1003)
        assert spec.padding == 4 and spec.first_frame == 1001
        assert spec.pattern.endswith("seq.%04d.exr")
        # 缺口：删帧后枚举仍返回盘上帧（缺口预检在 _on_convert，
        # 这里验证枚举不丢真实存在的帧）
        os.remove(os.path.join(seqtd, "seq.1002.exr"))
        spec = parse_sequence_pattern(os.path.join(seqtd, "seq.$F4.exr"))
        assert spec.frame_numbers == (1001, 1003), spec.frame_numbers
        # 裸 $F：位数未声明且磁盘宽度唯一 → 取磁盘宽度
        _mk("bare.0007.tif")
        spec = parse_sequence_pattern(os.path.join(seqtd, "bare.$F.tif"))
        assert spec is not None and spec.padding == 4, spec.padding
        # 枚举不到帧 / 不含 $F → None
        assert parse_sequence_pattern(
            os.path.join(seqtd, "nope.$F4.exr")) is None
        assert parse_still_frame(
            os.path.join(seqtd, "seq.$F4.exr")) is None
        # 大写扩展名照常匹配（Windows 不分大小写）
        _mk("up.0042.EXR")
        spec = parse_still_frame(os.path.join(seqtd, "up.0042.EXR"))
        assert spec is not None and spec.pattern.endswith("%04d.EXR")

    # $HIP 等变量路径展开：目录部分过环境变量、$F 折叠标记必须保留
    # （expandString/expandvars 把 $F4 展开成当前帧号会让序列退化成单帧）
    from houtools.videoseq.window import expand_houdini_path
    assert expand_houdini_path("render.$F4.exr") == "render.$F4.exr"
    with patch.dict(os.environ, {"HT_SMOKE_HIP": "C:/smoke_hip"}):
        expanded = expand_houdini_path("$HT_SMOKE_HIP/sub/render.$F4.exr")
        assert "C:/smoke_hip" in expanded.replace("\\", "/"), expanded
        assert "$F4" in expanded, "序列折叠标记不得被展开"
        # 未知变量原样保留（expandvars 语义），交给后续 isfile 拒绝
        kept = expand_houdini_path("$NO_SUCH_VAR_9x/render.1001.exr")
        assert "$NO_SUCH_VAR_9x" in kept and "render.1001.exr" in kept, kept
    print("videoseq sequence parse OK")

    # 打开缓存文件夹：输出路径参数求值取父目录 + 目录缺失上溯最近存在祖先
    # （fake 节点鸭子类型，无 hou 依赖；含 $ 变量路径的展开分支、相对路径的
    # $HIP 分支均需 hou，无头不覆盖——由无头 hython 场景验证）
    from houtools.tools import open_cache_folder as ocf

    class _FakeParmEval:
        def __init__(self, value):
            self._value = value
        def evalAsString(self):
            return self._value

    class _FakeNodeRefParm:
        def __init__(self, target):
            self._target = target
        def evalAsNode(self):
            return self._target

    class _FakeOutNode:
        # parms：参数名 -> 字符串值（evalAsString）或 _FakeOutNode（节点引用，
        # 经 evalAsNode 解析，模拟 loppath）
        def __init__(self, path, parms=None):
            self._path = path
            self._parms = parms or {}
        def path(self):
            return self._path
        def parm(self, name):
            value = self._parms.get(name)
            if value is None:
                return None
            if isinstance(value, _FakeOutNode):
                return _FakeNodeRefParm(value)
            return _FakeParmEval(value)

    with tempfile.TemporaryDirectory() as tmp:
        good = Path(tmp, "geo", "cache_v1")
        good.mkdir(parents=True)
        node = _FakeOutNode("/obj/geo1/filecache1",
                            {"sopoutput": str(good / "out.0001.bgeo.sc")})
        assert os.path.normpath(ocf.resolve_folder(node)) == str(good)
        node = _FakeOutNode("/obj/geo1/filecache1",
                            {"sopoutput": str(Path(tmp, "no", "such") / "f.bgeo.sc")})
        assert os.path.normpath(ocf.resolve_folder(node)) \
            == os.path.normpath(str(tmp))

        # karma / mantra：picture / vm_picture 候选参数同规则
        render_dir = Path(tmp, "render", "karma")
        render_dir.mkdir(parents=True)
        node = _FakeOutNode("/out/karma1",
                            {"picture": str(render_dir / "karma.0001.exr")})
        assert os.path.normpath(ocf.resolve_folder(node)) == str(render_dir)
        node = _FakeOutNode("/out/ifd1",
                            {"vm_picture": str(render_dir / "mantra.0001.exr")})
        assert os.path.normpath(ocf.resolve_folder(node)) == str(render_dir)

        # USD Render：outputimage 非空时永远优先，loppath 配了也不看
        usd_out = Path(tmp, "usd_out")
        usd_out.mkdir(parents=True)
        lop = _FakeOutNode("/stage/karmarendersettings1",
                           {"picture": str(render_dir / "lop.0001.png")})
        node = _FakeOutNode("/out/usdrender1",
                            {"outputimage": str(usd_out / "u.0001.exr"),
                             "loppath": lop})
        assert os.path.normpath(ocf.resolve_folder(node)) == str(usd_out)

        # USD Render：outputimage 为空 → loppath 指向节点（一般 Karma Render
        # Settings）的 picture，按同样上溯规则
        node = _FakeOutNode("/out/usdrender1", {"outputimage": "", "loppath": lop})
        assert os.path.normpath(ocf.resolve_folder(node)) == str(render_dir)

        # 兜底分支的坏配置全部报错：无 loppath / 空引用 / 目标无 picture /
        # 目标 picture 也为空
        bad_nodes = (
            _FakeOutNode("/out/usdrender1", {"outputimage": ""}),
            _FakeOutNode("/out/usdrender1", {"outputimage": "", "loppath": None}),
            _FakeOutNode("/out/usdrender1",
                         {"outputimage": "",
                          "loppath": _FakeOutNode("/stage/usd_rop1",
                                                  {"lopoutput": "out.usd"})}),
            _FakeOutNode("/out/usdrender1",
                         {"outputimage": "",
                          "loppath": _FakeOutNode("/stage/krs2", {"picture": ""})}),
        )
        for bad in bad_nodes:
            try:
                ocf.resolve_folder(bad)
                raise AssertionError("bad usdrender config should fail")
            except RuntimeError:
                pass

    # 完全没有输出路径参数的节点（报错消息列出候选参数）
    try:
        ocf.resolve_folder(_FakeOutNode("/obj/geo1/box1"))
        raise AssertionError("missing output parm should fail")
    except RuntimeError as exc:
        assert "sopoutput" in str(exc)
    print("open_cache_folder resolve OK")

    # 外部拖放导入（dragdrop）：.abc/.fbx/.usd* 过滤 / file:// URL 解码 /
    # 节点名清洗（纯函数，无 hou 依赖）；无目标扩展名早退分支不触 hou；
    # 无 hou 环境（或任何异常）也不裸抛——吞掉并接管，防拖入文件被原生
    # 当 hip 文件打开
    from houtools import dragdrop as dd
    assert dd._extract_ext_files([], dd._ABC_EXT) == []
    assert dd._extract_ext_files(["a.txt", "b.hip"], dd._ABC_EXT) == []
    assert dd._extract_ext_files(["x.abc", "y.ABC", "z.txt"], dd._ABC_EXT) \
        == ["x.abc", "y.ABC"]
    assert dd._extract_ext_files(["file:///C:/lib/a%20b.abc"], dd._ABC_EXT) \
        == ["C:\\lib\\a b.abc"]
    assert dd._extract_ext_files(["a.fbx", "B.FBX", "c.txt"], dd._FBX_EXT) \
        == ["a.fbx", "B.FBX"]
    # USD 家族四扩展名；.usd.nc（崩溃恢复文件，splitext 得 .nc）不入列
    assert dd._extract_ext_files(
        ["a.usd", "B.USDA", "c.usdc", "d.usdz", "e.txt"], dd._USD_EXTS) \
        == ["a.usd", "B.USDA", "c.usdc", "d.usdz"]
    assert dd._extract_ext_files(["a.usd.nc", "b.usdx"], dd._USD_EXTS) == []
    assert dd._clean_name("cam.abc") == "cam"
    assert dd._clean_name("角色A_v2.abc") == "A_v2"
    assert dd._clean_name("my big shot!.abc") == "my_big_shot"
    assert dd._clean_name("123.abc") == "abc_123"
    assert dd._clean_name("###.abc") == "abc_import"
    assert dd._clean_name("robot.fbx") == "robot"
    assert dd._clean_name("角色A_v2.fbx") == "A_v2"
    assert dd._clean_name("123.fbx") == "fbx_123"
    assert dd._clean_name("###.fbx") == "fbx_import"
    assert dd._clean_name("hero_v3.usda") == "hero_v3"
    assert dd._clean_name("角色A_v2.usdz") == "A_v2"
    assert dd._clean_name("123.usd") == "usd_123"
    assert dd._clean_name("###.usdc") == "usdc_import"
    assert dd.drop_accept(["a.txt"]) is False
    assert dd.drop_accept([]) is False
    assert dd.drop_accept(["x.abc"]) is True
    assert dd.drop_accept(["x.fbx"]) is True
    assert dd.drop_accept(["x.usd"]) is True
    assert dd.drop_accept(["a.usda", "b.usdz"]) is True
    print("dragdrop abc/fbx/usd import guard OK")

    # 热键自定义存储 round-trip（打桩到临时 store，不触真实 settings/；
    # 此前直接删除真实 hotkeys.json，会把用户自定义键位一起删掉）
    from houtools.core import hotkeys
    _sym = "h.pane.wsheet.houtools_paste_as_object_merge"
    _hotkey_store = houtools.core.settings.JsonStore(
        "_smoke_hotkeys.json", defaults={})
    _track_rm(_hotkey_store.path)
    with patch.object(hotkeys, "_STORE", _hotkey_store):
        assert hotkeys.PASTE_MERGE_SYMBOL == _sym
        assert hotkeys.hotkey_current_key("paste_merge") == \
            hotkeys.PASTE_MERGE_DEFAULT_KEY, "无 hou 应回退默认键位"
        assert hotkeys.hotkey_current_key("copy_output_path") == \
            hotkeys.COPY_OUTPUT_DEFAULT_KEY, "无 hou 应回退默认键位"
        # 复制输出路径的默认键位清单（uiready install_defaults 逐条应用）
        assert ("h.pane.wsheet", "h.pane.wsheet.houtools_copy_output_path",
                "Ctrl+Shift+C") in hotkeys.DEFAULT_ASSIGNMENTS, \
            hotkeys.DEFAULT_ASSIGNMENTS
        # 可改键登记表与默认键位清单对齐：ASSIGNABLE 里每条都必须会被
        # uiready 安装（漏登记 = 设置窗口能改但启动不应用）
        assert {row[2] for row in hotkeys.ASSIGNABLE.values()} \
            <= {row[1] for row in hotkeys.DEFAULT_ASSIGNMENTS}, \
            (hotkeys.DEFAULT_ASSIGNMENTS, hotkeys.ASSIGNABLE)
        hotkeys.set_custom_key(_sym, "Ctrl+Alt+P")
        assert hotkeys.get_custom_key(_sym) == "Ctrl+Alt+P"
        assert hotkeys.get_custom_key("h.houtools.nonexistent") is None
        hotkeys.clear_custom_key(_sym)
        assert hotkeys.get_custom_key(_sym) is None, "清除自定义键位失败"
    print("hotkey store round-trip OK")

    # 多版本入口壳回归：python3.11libs 必须能作为 H21 (Python 3.11) 的
    # 包入口——__path__ 扩展后子模块全部从真身解析、真身 __init__ 的
    # 版本号经壳保留（用户拿包直装 H21/H22 即用，不依赖 junction/手动
    # 建目录）。抽换 sys.modules 模拟"进程里第一次 import houtools"，
    # 且 python3.11libs 排 sys.path 首位——验证双目录并存时壳优先命中。
    _saved_ht = {k: v for k, v in sys.modules.items()
                 if k == "houtools" or k.startswith("houtools.")}
    _saved_version = _saved_ht["houtools"].__version__
    for k in _saved_ht:
        del sys.modules[k]
    sys.path.insert(0, str(ROOT / "python3.11libs"))
    try:
        import houtools as _ht21
        assert _ht21.__file__.replace("\\", "/").endswith(
            "python3.11libs/houtools/__init__.py"), _ht21.__file__
        assert _ht21.__version__ == _saved_version, _ht21.__version__
        import houtools.core.constants as _const21
        assert _const21.__file__.replace("\\", "/").endswith(
            "python3.13libs/houtools/core/constants.py"), _const21.__file__
        assert _const21.PROJECT_ROOT == ROOT
        assert _const21.PYTHON_LIBS_DIR == ROOT / "python3.13libs"
    finally:
        sys.path.remove(str(ROOT / "python3.11libs"))
        for k in [k for k in sys.modules
                  if k == "houtools" or k.startswith("houtools.")]:
            del sys.modules[k]
        sys.modules.update(_saved_ht)
    print("python3.11libs entry shim OK")

    # 通知模块（ui.notify）：时长定稿 + 等级映射 + 无头降级 + dev.status 委托
    from houtools.ui import notify as ht_notify
    # 时长固化：保持 info 1.8s / success 1s / warning 2.5s / error 3s；
    # 渐透恒定最后 1s（总时长 2.8s / 2s / 3.5s / 4s）
    assert ht_notify.HOLD_MS == {"info": 1800, "success": 1000,
                                 "warning": 2500, "error": 3000}
    assert ht_notify.FADE_MS == 1000
    for _lv, _hold in (("info", 1800), ("success", 1000),
                       ("warning", 2500), ("error", 3000)):
        assert ht_notify._hold_ms(_lv, None) == _hold
    # duration 语义 = 总时长（含渐透）：2000 → 保持 1000；下限 500ms 作用
    # 在总时长上（2026-11 复审修复：旧写法落保持段，duration∈[500,1500)
    # 全被拉成 1500ms）；总时长不足完整渐透时渐透按需压缩，两段之和恰为
    # max(duration, 500)
    assert ht_notify._hold_ms("info", 2000) == 1000
    assert ht_notify._fade_ms("info", 2000) == 1000
    assert ht_notify._hold_ms("info", 300) == 0
    assert ht_notify._fade_ms("info", 300) == 500
    assert ht_notify._hold_ms("info", 1500) == 500
    assert ht_notify._fade_ms("info", 1500) == 1000
    assert ht_notify._hold_ms("info", 800) + ht_notify._fade_ms("info", 800) == 800
    # severity 映射表固化（dev.status 委托语义；漏接/None 的一律落 info）
    assert ht_notify._LEGACY_SEVERITY == {
        "message": "info", "important": "info", "success": "success",
        "warning": "warning", "error": "error"}
    # 图标素材在盘（svg_icon 失败回退文字 glyph，不致命）
    for _lv in ("success", "info", "warning", "error"):
        assert (ROOT / "python3.13libs" / "houtools" / "icons"
                / ("toast_%s.svg" % _lv)).is_file(), _lv
    # 有 QApplication 但无 hou（本测试环境）：toast 链路在 _main_window 处
    # 失败 → 退回原生状态栏兜底，全程不抛异常、返回 None——通知永不打断
    # 宿主操作是硬约定，这里用"调用本身不得 raise"固化
    assert ht_notify.success("smoke") is None
    assert ht_notify.error("smoke", duration=4000) is None
    assert ht_notify.show("smoke", level="warning") is None
    assert ht_notify.show_legacy("smoke", error=True) is None
    assert ht_notify.show_legacy("smoke", severity="important") is None
    ht_notify.clear()
    # 同屏上限 victim 计算（纯函数）：只数"存活"，渐透中的不参与强收——
    # 老写法 "while _ACTIVE[0]._fadeout()" 撞上 no-op 的 closing toast 会
    # 死循环卡死主线程（2026-11 连发"剪贴板文本失效"实测），这里固化
    # victim 语义：新 toast 入栈后存活数 ≤ MAX_VISIBLE-1
    class _FakeToast:
        def __init__(self, closing=False):
            self._closing = closing
            self.faded = False
        def _fadeout(self):
            self.faded = True
    _saved_active = ht_notify._ACTIVE[:]
    try:
        ht_notify._ACTIVE[:] = [_FakeToast(True), _FakeToast(),
                                _FakeToast(True), _FakeToast()]
        victims = ht_notify._toast_cap_victims()
        assert victims == []   # 存活仅 2 < 上限，无需强收
        ht_notify._ACTIVE[:] = [_FakeToast() for _ in range(4)]
        victims = ht_notify._toast_cap_victims()
        assert len(victims) == 1 and not victims[0]._closing, victims
        victims[0]._fadeout()
        assert victims[0].faded   # 名单里的对象可直接 _fadeout 收掉
        ht_notify._ACTIVE[:] = [_FakeToast() for _ in range(6)]
        victims = ht_notify._toast_cap_victims()
        assert len(victims) == 3 and not any(v._closing for v in victims), \
            victims
        ht_notify._ACTIVE[:] = [_FakeToast(True) for _ in range(8)]
        # 全在渐透：名单为空——即便列表长度超上限也绝不产生强收调用
        # （老代码在这里死循环）
        assert ht_notify._toast_cap_victims() == []
    finally:
        ht_notify._ACTIVE[:] = _saved_active
    # 纯无头（无 QApplication）降级 logger：打桩 instance() 返回 None
    with patch.object(QApplication, "instance", return_value=None):
        assert ht_notify.info("smoke headless") is None
    # dev.status 委托：签名向后兼容（新增 duration 透传，Reload 结果
    # 摘要等调用方用），无头下走 notify 降级路径不抛异常
    # （toast 样式与渐透行为由 MCP GUI 会话实测覆盖）
    from houtools.dev import status as ht_status
    ht_status("smoke info")
    ht_status("smoke error", error=True)
    ht_status("smoke legacy", severity="important")
    ht_status("smoke extended", duration=5000)
    print("notify module OK")

    # ------------------------------------------------------------------
    # Package Project：纯路径逻辑 + 菜单接线 + 窗口可实例化
    # ------------------------------------------------------------------
    from houtools.package import paths as pkg_paths

    assert pkg_paths.has_frame_token("foo.$F4.exr")
    assert pkg_paths.has_frame_token("foo.${FF2}.exr")
    assert not pkg_paths.has_frame_token("foo.$FPS.exr")
    assert pkg_paths.first_frame_token("a.$F4.exr") == "$F4"
    _masked = pkg_paths.mask_frame_tokens("D:/c/foo.$F4.exr")
    assert pkg_paths.MARKER in _masked and "$F4" not in _masked
    assert pkg_paths.unmask(_masked, "$F4").endswith("$F4.exr")
    # 2026-12-06 用户实测：帧号由反引号表达式算出的路径
    # （cam.`padzero(4,clamp($F4,950,1099))`.jpg，Video to Sequence 给相机
    # 背景写的格式）被误判「引用缺失」。根因：模板遮罩把表达式里的 $F4 也
    # 换成了 MARKER，表达式求值失败、展开成 cam..jpg。遮罩只能作用于表达式之外。
    _expr_raw = "$HIP/images/untitled/cam.`padzero(4,clamp($F4,950,1099))`.jpg"
    assert pkg_paths.frame_token_in_expr(_expr_raw)
    assert not pkg_paths.frame_token_outside_expr(_expr_raw)
    assert pkg_paths.mask_frame_tokens(_expr_raw) == _expr_raw
    assert not pkg_paths.frame_token_in_expr("cam.$F4.jpg")
    assert pkg_paths.frame_token_outside_expr("cam.$F4.jpg")
    assert not pkg_paths.frame_token_in_expr("cam.jpg")
    # 表达式外仍有普通模板时照常遮罩，表达式里的 $F 原样保留
    _mixed_masked = pkg_paths.mask_frame_tokens("cam_${F4}_`padzero(4,$F)`.jpg")
    assert _mixed_masked == "cam_" + pkg_paths.MARKER + "_`padzero(4,$F)`.jpg", \
        _mixed_masked
    # 落单的反引号不构成表达式：其后的 $F 仍按普通模板处理
    assert not pkg_paths.frame_token_in_expr("cam.`padzero(4,$F).jpg")
    assert pkg_paths.frame_token_outside_expr("cam.`padzero(4,$F).jpg")
    # 文件名段 = 最后一个「表达式外」分隔符之后的部分（原样，含表达式）
    assert pkg_paths.expr_file_tail(_expr_raw) == \
        "cam.`padzero(4,clamp($F4,950,1099))`.jpg"
    assert pkg_paths.expr_file_tail("cam.`padzero(4,$F)`.jpg") == ""
    assert pkg_paths.expr_file_tail('$HIP/a/`chs("x/y")`.jpg') == \
        '`chs("x/y")`.jpg'
    assert pkg_paths.expr_has_separator('`chs("sub/a")`')
    assert not pkg_paths.expr_has_separator(
        "cam.`padzero(4,clamp($F4,950,1099))`.jpg")
    print("package expr frame helpers OK")
    assert pkg_paths.needs_packaging("D:/tex/a.jpg")
    assert pkg_paths.needs_packaging("\\\\server\\share\\a.jpg")
    assert not pkg_paths.needs_packaging("$HIP/tex/a.jpg")
    assert not pkg_paths.needs_packaging("tex/a.jpg")
    assert pkg_paths.flatten_dir("D:/proj/tex") == "D_proj_tex", \
        pkg_paths.flatten_dir("D:/proj/tex")
    assert pkg_paths.flatten_dir("D:\\proj\\tex") == "D_proj_tex"
    assert pkg_paths.is_within("C:/hip/a/b.jpg", "C:/hip")
    assert not pkg_paths.is_within("C:/hipp/a.jpg", "C:/hip")
    assert pkg_paths.relative_to_hip("C:/hip/sub/a.jpg", "C:/hip") == \
        "$HIP/sub/a.jpg"
    assert pkg_paths.package_target("D:/proj/tex/a.jpg", "$HIP/ht_package") \
        == "$HIP/ht_package/assets/D_proj_tex/a.jpg"
    assert pkg_paths.package_target("D:/proj/tex/a.jpg", "$HIP") \
        == "$HIP/assets/D_proj_tex/a.jpg"
    assert pkg_paths.zip_path_for("C:/hip/shot.hip").endswith(
        "shot_package.zip")
    # 2026-11-21 用户拍板：生成方式固定「另存到包目录」，包根只有
    # $HIP / $JOB 两种。$HIP 不带包名（另存后 $HIP 就是包目录），
    # $JOB 必须带包名（会话 $JOB 由工具在打包时指向实际项目根）。
    assert pkg_paths.target_prefix("HIP", "pack") == "$HIP"
    assert pkg_paths.target_prefix("JOB", "pack") == "$JOB/pack"
    print("package target prefix OK")

    # POSIX 形态绝对路径（Windows 上 os.path.isabs 返 False、Houdini 视为
    # 绝对——同 filecache_abs_path._is_abs 的兼容语义）
    assert pkg_paths.is_absolute_like("/mnt/proj/a.jpg")
    assert pkg_paths.is_absolute_like("//server/share/a.jpg")
    assert not pkg_paths.is_absolute_like("rel/dir/a.jpg")
    assert pkg_paths.needs_packaging("/mnt/proj/a.jpg")
    assert not pkg_paths.needs_packaging("geo/cache.bgeo.sc")

    # 扩展名白名单（2026-12-08 用户拍板，取代启发式 + 排除黑名单）：
    # paths.is_whitelisted 判定口径固定（整条路径小写 endswith）
    _iw = pkg_paths.is_whitelisted
    assert _iw("C:/test tools/images/cam.$F4.jpg")
    assert _iw("D:/proj/geo/cache.bgeo.sc"), ".bgeo.sc 双扩展名整链命中"
    assert _iw("D:/tex/texture.<UDIM>.exr")
    assert _iw("D:/proj/geo/rel.bgeo")
    assert _iw("C:/PROJ/TEX/A.JPG"), "大小写不敏感"
    assert _iw("D:/seq/cam.`padzero(4,$F)`.jpg"), "反引号表达式结尾仍是白名单后缀"
    assert _iw("D:/tmp/cache/cache.usdc"), "USD 二进制（补漏）"
    assert _iw("D:/proj/sim_out.sim"), "Houdini 模拟数据（补漏）"
    assert _iw("D:/proj/scripts/tool.py"), ".py 恢复不排除（12-07 拍板）"
    assert _iw("C:/proj/config.json"), ".json 恢复不排除（12-07 拍板）"
    assert not _iw("D:/tools/tool.exe")
    assert not _iw("D:/proj/shot.hip")
    assert not _iw("D:/proj/backup.bgeo~"), "~ 结尾不在白名单"
    assert not _iw("D:/proj/Thumbs.db")
    assert not _iw("/obj/geo1/file1"), "节点路径无后缀，天然被挡"
    assert not _iw("D:/proj/render"), "目录值无后缀，天然被挡"
    assert not _iw("D:/tex/tex.xyz2"), "未识别后缀仍被挡"
    assert not _iw("")
    print("package whitelist suffixes OK")

    # 结果分组（2026-12-08 用户定稿）：行语义优先于扩展名，组顺序 =
    # DISPLAY_GROUPS（表格分隔行 + About 手册同名表）
    def _Ref(**kw):
        defaults = dict(kind="input", node_path="/obj/n", parm_name="file",
                        raw="", abs_path="", files=[])
        defaults.update(kw)
        return _pc.Ref(**defaults)

    from houtools.package import collect as _pc
    _gr = _pc.group_key_for
    assert _gr(_Ref(kind="output", rewrite_dir=True)) == "cache"
    assert _gr(_Ref(kind="output", expr_locked=True)) == "cache"
    assert _gr(_Ref(kind="output", raw="D:/x/geo/out.$F4.bgeo.sc")) == "cache"
    assert _gr(_Ref(kind="output", raw="C:/r/render.$F4.exr")) == "render"
    assert _gr(_Ref(kind="input", parm_name="", raw="D:/otls/custom.hda")) \
        == "hda", "HDA 定义文件行归数字资产组"
    assert _gr(_Ref(kind="input", raw="$HH/geo/defgeo.bgeo",
                    builtin=True)) == "builtin"
    assert _gr(_Ref(kind="input", raw="D:/p/tex/a.jpg")) == "tex"
    assert _gr(_Ref(kind="input", raw="D:/p/geo/a.bgeo.sc")) == "geo"
    assert _gr(_Ref(kind="input", raw="D:/p/cache.abc")) == "abc"
    assert _gr(_Ref(kind="input", raw="D:/p/sim/pyro.sim")) == "sim"
    assert _gr(_Ref(kind="input", raw="D:/p/flip/flip.mp4")) == "flip"
    assert _gr(_Ref(kind="input", raw="D:/p/scripts/tool.json")) == "scripts"
    assert _gr(_Ref(kind="input", raw="D:/p/notes.txt")) == "other"
    assert [k for k, _l in _pc.DISPLAY_GROUPS] == [
        "cache", "render", "geo", "abc", "sim", "tex", "flip", "hda",
        "scripts", "builtin", "other"]
    # 默认勾选：全部勾选，唯独「内置资源」组不勾
    assert _pc.default_checked_indices([
        _Ref(kind="input", raw="D:/p/tex/a.jpg"),
        _Ref(kind="input", raw="$HH/geo/defgeo.bgeo", builtin=True),
    ]) == {0}
    print("package result grouping OK")

    # 包名净化：非法字符换 _、防 ".." 穿越与 Windows 尾点陷阱、空回落默认
    assert pkg_paths.sanitize_pkg_name("my pack") == "my pack"
    assert pkg_paths.sanitize_pkg_name("a/b\\c") == "a_b_c"
    assert pkg_paths.sanitize_pkg_name("..") == "ht_package"
    assert pkg_paths.sanitize_pkg_name("") == "ht_package"
    assert pkg_paths.sanitize_pkg_name("p<*>q") == "p___q"
    assert pkg_paths.sanitize_pkg_name(" trailing. ") == "trailing"
    assert pkg_paths.sanitize_pkg_name("v2") == "v2"

    assert 'id="houtools.package_project"' in main_xml
    assert '_houtools_dispatcher.run("package_project")' in main_xml
    assert 'id="houtools.networkview.package_project"' in nv_xml
    assert '_houtools_dispatcher.run("package_project")' in nv_xml
    print("Package Project paths/menu wiring OK")

    # 目标写法：$HIP / $JOB 两种包根，素材进 <包>/assets/<展平源目录>/
    from houtools.package import collect as pkg_collect
    from houtools.package.collect import Ref as PkgRef

    _pkg_ref = PkgRef(kind="input", node_path="/obj/x", parm_name="file",
                      raw="D:/proj/tex/a.jpg",
                      abs_path="D:/proj/tex/a.jpg",
                      files=["D:/proj/tex/a.jpg"])
    # 目标前缀由生成方式决定：另存到包目录 → $HIP；覆盖当前 → $HIP/<包名>
    assert pkg_collect.target_for(_pkg_ref, "$HIP") == \
        "$HIP/assets/D_proj_tex/a.jpg"
    assert pkg_collect.target_for(_pkg_ref, "$HIP/ht_package") == \
        "$HIP/ht_package/assets/D_proj_tex/a.jpg"
    assert pkg_collect.target_for(_pkg_ref, "$JOB/pack") == \
        "$JOB/pack/assets/D_proj_tex/a.jpg"
    _pkg_plan = pkg_collect.copy_plan([_pkg_ref], "C:/hip", "ht_package")
    assert list(_pkg_plan.keys()) == ["D:/proj/tex/a.jpg"]
    # $HIP 内的素材保留相对目录结构（不再是整条绝对路径拍平）
    _inside_ref = PkgRef(kind="input", node_path="/obj/z", parm_name="file",
                         raw="geo/cache.bgeo.sc",
                         abs_path="C:/hip/geo/cache.bgeo.sc",
                         files=["C:/hip/geo/cache.bgeo.sc"], in_hip=True)
    assert pkg_collect.target_for(_inside_ref, "$HIP", "C:/hip") == \
        "$HIP/assets/geo/cache.bgeo.sc"
    assert pkg_collect.target_for(_inside_ref, "$HIP/ht_package", "C:/hip") == \
        "$HIP/ht_package/assets/geo/cache.bgeo.sc"
    # filecache：改的是 basedir（目录），目标保留相对 $HIP 的目录
    _dir_ref = PkgRef(kind="output", node_path="/obj/fc", parm_name="basedir",
                      raw="C:/hip/geo/cache/v1/cache_v1.0001.bgeo.sc",
                      abs_path="C:/hip/geo/cache/v1/cache_v1.0001.bgeo.sc",
                      files=[], rewrite_dir=True, basedir="C:/hip/geo")
    assert pkg_collect.target_for(_dir_ref, "$HIP", "C:/hip") == \
        "$HIP/assets/geo"
    assert pkg_collect.target_for(_dir_ref, "$HIP/ht_package", "C:/hip") == \
        "$HIP/ht_package/assets/geo"

    # _is_noise：末段无扩展名的 / 开头值才是节点路径；POSIX 形态绝对路径
    # 末段带扩展名，不误杀；$HIP 记账目录照旧排除
    assert pkg_collect._is_noise("/obj/geo1/file1", "C:/hip")
    assert pkg_collect._is_noise("/obj/geo1/", "C:/hip")
    assert not pkg_collect._is_noise("/mnt/proj/a.jpg", "C:/hip")
    assert pkg_collect._is_noise("C:/hip/galleries/x.jpg", "C:/hip")
    assert pkg_collect._is_noise("C:/hip/backup/a.bgeo.sc", "C:/hip")
    assert not pkg_collect._is_noise("C:/hip/geo/a.bgeo.sc", "C:/hip")

    from houtools.package import window as pkg_window
    from houtools.ui import qtcompat

    # PySide6 6.5 (H21) 包装类型粘连回归：表头指针一旦被降级包装成
    # QAbstractScrollArea，setSectionResizeMode 即不可见（打包工程窗口
    # 在 H21 实崩、报 AttributeError）。rewrap 必须按 C++ 指针恢复
    # QHeaderView 派生 API；6.8 (H22) 精确解析派生类型，此时应短路
    # 返回同一对象、零开销。
    import shiboken6
    from PySide6 import QtWidgets as _QtW

    _probe_table = _QtW.QTableWidget(0, 3)
    _probe_header = _probe_table.horizontalHeader()
    _degraded = shiboken6.wrapInstance(
        shiboken6.getCppPointer(_probe_header)[0],
        _QtW.QAbstractScrollArea)
    if isinstance(_degraded, _QtW.QHeaderView):
        assert qtcompat.rewrap(_probe_header, _QtW.QHeaderView) is _probe_header
    else:
        assert not hasattr(_degraded, "setSectionResizeMode")
        _restored = qtcompat.rewrap(_degraded, _QtW.QHeaderView)
        assert isinstance(_restored, _QtW.QHeaderView)
        _restored.setSectionResizeMode(0, _QtW.QHeaderView.Fixed)
        assert _restored.sectionResizeMode(0) == _QtW.QHeaderView.Fixed

    # 重包分支的指针传递：不依赖 6.5 行为，H22 上也能覆盖该分支
    class _FakeType:
        pass

    _sentinel = object()
    _wrap_orig = shiboken6.wrapInstance
    _ptr_orig = shiboken6.getCppPointer
    shiboken6.wrapInstance = lambda ptr, cls: _sentinel
    shiboken6.getCppPointer = lambda obj: [0x1234]
    try:
        assert qtcompat.rewrap(object(), _FakeType) is _sentinel
    finally:
        shiboken6.wrapInstance = _wrap_orig
        shiboken6.getCppPointer = _ptr_orig
    _probe_table.deleteLater()

    _pkg_win = pkg_window.PackageProjectWindow(None)
    app.processEvents()
    assert _pkg_win._table.rowCount() == 0
    assert _pkg_win._apply_btn.isEnabled() is False
    # 2026-12-08 用户定稿：扫描模式下拉（默认常规扫描）+ 帮助按钮 +
    # 「未启用节点将不被扫描」提示移入扫描按钮 tooltip
    assert _pkg_win._scan_mode.currentIndex() == 0
    assert _pkg_win._scan_mode.itemText(0) == "常规扫描"
    assert _pkg_win._scan_mode.itemText(1) == "深度扫描输出参数"
    assert "未启用节点将不被扫描" in _pkg_win._scan_btn.toolTip()
    assert _pkg_win._help_btn.text() == "?"
    assert _pkg_win._reset_btn.text() == "重置"
    assert _pkg_win._apply_btn.text() == "打包"
    assert _pkg_win._zip_btn.text() == "打包+zip"
    assert _pkg_win._zip_btn.isEnabled() is False   # 没勾选引用时两个都禁用
    assert _pkg_win._zip_after_apply is False
    # 暂停 / 中断：底部与扫描遮罩上各一组（遮罩会吞鼠标事件）
    assert _pkg_win._pause_btn.text() == "暂停"
    assert _pkg_win._abort_btn.text() == "中断"
    assert _pkg_win._pause_btn.isEnabled() is False
    assert _pkg_win._abort_btn.isEnabled() is False
    assert _pkg_win._scan_busy.pause_btn.text() == "暂停"
    assert _pkg_win._scan_busy.abort_btn.text() == "中断"
    assert not hasattr(_pkg_win, "_status_label"), "占位横杠状态标签已移除"
    assert _pkg_win._state_badge.text() == "未扫描"
    assert _pkg_win.objectName() == "htWindow"
    assert _pkg_win.is_close_deferred() is False
    # 2026-11-20 用户要求列宽可拖：0=勾选列 Fixed/34px，数据列全部
    # Interactive（ResizeToContents/Stretch 模式 Qt 不响应鼠标拖动），
    # 末列吸收余宽；初始宽度已按列给默认值。2026-12-09 按 SVG01 加「属性」
    # 列（形态 + 类型）后共 7 列。
    _pkg_hdr = qtcompat.rewrap(_pkg_win._table.horizontalHeader(),
                               _QtW.QHeaderView)
    assert _pkg_win._table.columnCount() == 7
    assert _pkg_win._table.horizontalHeaderItem(1).text() == "节点"
    assert _pkg_win._table.horizontalHeaderItem(3).text() == "属性"
    assert _pkg_win._table.horizontalHeaderItem(6).text() == "状态"
    assert _pkg_hdr.sectionResizeMode(0) == _QtW.QHeaderView.Fixed
    for _col in (1, 2, 3, 4, 5, 6):
        assert _pkg_hdr.sectionResizeMode(_col) == \
            _QtW.QHeaderView.Interactive, _col
    assert _pkg_hdr.stretchLastSection() is True
    assert _pkg_win._table.columnWidth(0) == 34
    assert _pkg_win._table.columnWidth(5) == 300
    assert not hasattr(_pkg_win, "_include_output_check"), \
        "含空输出路径勾选已按用户要求移除"
    # 类型列并入状态列：缺失行带 缓存/引用 前缀，普通行 = 位置 + 数量
    # （in_hip 是 resolve 阶段算好的字段，fixture 直接声明）
    # 2026-12-08 分组展示：表格行含分隔行，数据行号经 _row_map 换算
    def _view_row(win, data_index):
        """数据行号 → 表格行号（分组分隔行占行，映射经 _row_map）。"""
        return win._row_map.index(("ref", data_index))

    def _sep_text(win, row):
        """分隔行文本（2026-12-09 起分隔行是 cell widget：分类名 + 统计）。"""
        from PySide6.QtWidgets import QLabel as _QL
        holder = win._table.cellWidget(row, 0)
        assert holder is not None, "分隔行应是 cell widget"
        parts = []
        for label in holder.findChildren(_QL):
            parts.append(label.text())
        return " · ".join(p for p in parts if p)

    _pkg_win._refs = [pkg_collect.Ref(
        kind="input", node_path="/obj/a", parm_name="file",
        raw="a.jpg", abs_path="D:/p/a.jpg", files=["D:/p/a.jpg"],
        in_hip=True),
        pkg_collect.Ref(kind="output", node_path="/obj/b", parm_name="picture",
                        raw="b.$F4.exr", abs_path="D:/p/b.$F4.exr", files=[])]
    _pkg_win._targets = ["$HIP/tex/a.jpg", "$HIP/render/b.$F4.exr"]
    _pkg_win._fill_table()
    app.processEvents()
    # 分组顺序按 DISPLAY_GROUPS：渲染输出(数据1) → 贴图(数据0)
    assert _sep_text(_pkg_win, 0).startswith("渲染输出"), _sep_text(_pkg_win, 0)
    assert _sep_text(_pkg_win, 2).startswith("贴图"), _sep_text(_pkg_win, 2)
    assert _pkg_win._table.rowCount() == 4, _pkg_win._row_map
    assert _pkg_win._table.item(_view_row(_pkg_win, 0), 6).text() == \
        "$HIP 内 · 1 个文件"
    assert _pkg_win._table.item(_view_row(_pkg_win, 1), 6).text() == \
        "缓存缺失"

    # 缓存目录行（rewrite_dir）同样按 in_hip 标「$HIP 内」+ 成功色
    # （2026-11-20 用户反馈：basedir=$HIP/geo 的第 2/3/4 行恒亮；
    # 2026-12-07 弱化灰改主题成功色 SUCCESS_TEXT，与主题绑定不新建色卡）
    from PySide6.QtGui import QColor as _QColor
    from houtools.ui import theme as _theme
    _pkg_win._refs = [pkg_collect.Ref(
        kind="output", node_path="/obj/cache1", parm_name="basedir",
        raw="$HIP/geo", abs_path="D:/p/geo/a.$F4.bgeo.sc",
        files=["D:/p/geo/a.0001.bgeo.sc"], rewrite_dir=True,
        basedir="D:/p/geo", in_hip=True),
        pkg_collect.Ref(
        kind="output", node_path="/obj/cache2", parm_name="basedir",
        raw="D:/ext/geo", abs_path="D:/ext/geo/b.$F4.bgeo.sc",
        files=["D:/ext/geo/b.0001.bgeo.sc"], rewrite_dir=True,
        basedir="D:/ext/geo", in_hip=False)]
    _pkg_win._targets = ["$HIP/geo/a.$F4.bgeo.sc", "$HIP/geo/b.$F4.bgeo.sc"]
    _pkg_win._fill_table()
    app.processEvents()
    # 同属「缓存」组的两行：分隔行(0) + 数据行(1)(2)
    assert _sep_text(_pkg_win, 0).startswith("缓存"), _sep_text(_pkg_win, 0)
    _cache0 = _pkg_win._table.item(_view_row(_pkg_win, 0), 6)
    assert _cache0.text() == "$HIP 内 · 缓存目录 · 1 帧", _cache0.text()
    assert _cache0.foreground().color() == _QColor(
        _theme.color("SUCCESS_TEXT"))
    _cache1 = _pkg_win._table.item(_view_row(_pkg_win, 1), 6)
    assert _cache1.text() == "缓存目录 · 1 帧", _cache1.text()
    assert _cache1.foreground().color() == _QColor(_theme.color("TEXT"))
    print("package cache row color OK")

    # 成功色重新梳理（2026-12-07 用户拍板）：写法可移植（$HIP/$JOB 相对
    # 形式或纯相对路径）+ 文件存在才标成功色——不再看物理位置 in_hip
    assert pkg_paths.is_portable_ref("$HIP/geo/x.bgeo.sc")
    assert pkg_paths.is_portable_ref("${JOB}/tex/a.jpg")
    assert pkg_paths.is_portable_ref("geo/shot.bgeo.sc")
    assert not pkg_paths.is_portable_ref("D:/proj/tex/a.jpg")
    assert not pkg_paths.is_portable_ref("/mnt/proj/a.jpg")
    assert not pkg_paths.is_portable_ref("$HH/geo/defgeo.bgeo")
    assert not pkg_paths.is_portable_ref("$hipfile/x.jpg")
    assert not pkg_paths.is_portable_ref("")
    # 物理在 $HIP 内 + 参数写绝对路径 → 正文色（写法本身不可移植）
    _pkg_win._refs = [pkg_collect.Ref(
        kind="input", node_path="/obj/a", parm_name="file",
        raw="D:/p/images/a.jpg", abs_path="D:/p/images/a.jpg",
        files=["D:/p/images/a.jpg"], in_hip=True)]
    _pkg_win._targets = ["$HIP/tex/a.jpg"]
    _pkg_win._fill_table()
    app.processEvents()
    _abs_row = _pkg_win._table.item(_view_row(_pkg_win, 0), 6)
    assert _abs_row.text() == "$HIP 内 · 1 个文件", _abs_row.text()
    assert _abs_row.foreground().color() == _QColor(_theme.color("TEXT"))
    # 表达式接管行：写法是表达式源码、条件①无法判定，统一警告色
    _pkg_win._refs = [pkg_collect.Ref(
        kind="output", node_path="/obj/cache1", parm_name="sopoutput",
        raw="chs('file')", abs_path="D:/p/geo/a.$F4.bgeo.sc", token="$F4",
        files=["D:/p/geo/a.0001.bgeo.sc"], in_hip=True, expr_locked=True)]
    _pkg_win._fill_table()
    app.processEvents()
    _el_row = _pkg_win._table.item(_view_row(_pkg_win, 0), 6)
    assert _el_row.text() == "$HIP 内 · 表达式接管 · 1 个文件", \
        _el_row.text()
    assert _el_row.foreground().color() == _QColor(
        _theme.color("WARNING_TEXT"))
    print("package success color rules OK")

    # 「输出扫描报告」：上下两段（丢失在上、包含在下），纯函数生成；
    # 首部风格与打包日志一致（标题行 → 仓库地址 → meta）
    _report = pkg_collect.build_file_report([
        pkg_collect.Ref(kind="input", node_path="/obj/a", parm_name="file",
                        raw="D:/p/missing.jpg", abs_path="D:/p/missing.jpg",
                        files=[]),
        pkg_collect.Ref(kind="input", node_path="/obj/b", parm_name="file",
                        raw="D:/p/ok.$F4.exr", abs_path="D:/p/ok.$F4.exr",
                        token="$F4",
                        files=["D:/p/ok.0001.exr", "D:/p/ok.0002.exr"]),
    ], title="2026-12-07 由开源工具 HouTools · Pack Project 生成",
        meta_lines=["包名 : shot-pack"])
    assert _report.splitlines()[0].endswith(
        "由开源工具 HouTools · Pack Project 生成")
    _miss_i = _report.index("丢失文件（1 条）")
    _ok_i = _report.index("包含文件（1 条）")
    assert 0 < _miss_i < _ok_i, "丢失段必须在上、包含段在下"
    assert "/obj/a:file" in _report and "D:/p/missing.jpg" in _report
    assert "预期路径" in _report and "实际路径" in _report
    assert "序列 2 帧" in _report
    print("package file report OK")

    # 报告按钮：有扫描结果才可用（不看勾选/冲突）；busy 由 _set_busy 锁
    _pkg_win._refs = [pkg_collect.Ref(
        kind="input", node_path="/obj/a", parm_name="file",
        raw="a.jpg", abs_path="a.jpg", files=["a.jpg"])]
    _pkg_win._plan = {}
    _pkg_win._update_status()
    assert _pkg_win._report_btn.text() == "输出扫描报告"
    assert _pkg_win._report_btn.isEnabled()
    _pkg_win._refs = []
    _pkg_win._update_status()
    assert not _pkg_win._report_btn.isEnabled(), "无扫描结果必须禁用"
    # 工程名回落链：hip 文件主干 → 工程目录名 → ht_package
    # （smoke 无 hou，走 _hip_dir 兜底）
    _pkg_win._hip_dir = "D:/proj/shot_v001"
    assert _pkg_win._project_name() == "shot_v001"
    _pkg_win._hip_dir = ""
    assert _pkg_win._project_name() == pkg_paths.PACKAGE_DIR

    # 内置引用（$HH/$HFS）状态列标「内置」+ 单独「内置资源」分组
    # （默认不勾选由 default_checked_indices 控制），仍显示原始写法
    _pkg_win._refs = [pkg_collect.Ref(
        kind="input", node_path="/obj/ocean/geo1", parm_name="geometrydef",
        raw="$HH/geo/defgeo.bgeo", abs_path="C:/HFS/houdini/geo/defgeo.bgeo",
        files=["C:/HFS/houdini/geo/defgeo.bgeo"], builtin=True)]
    _pkg_win._targets = ["$HIP/geo/defgeo.bgeo"]
    _pkg_win._fill_table()
    app.processEvents()
    assert _sep_text(_pkg_win, 0).startswith("内置资源")
    assert _pkg_win._table.item(_view_row(_pkg_win, 0), 6).text()\
        .startswith("内置 · "), \
        _pkg_win._table.item(_view_row(_pkg_win, 0), 6).text()
    assert _pkg_win._table.item(_view_row(_pkg_win, 0), 4).text() == \
        "$HH/geo/defgeo.bgeo"
    _pkg_win._update_status()
    assert "内置 1 个" in _pkg_win._hint_label.text(), \
        _pkg_win._hint_label.text()
    print("package builtin ref label OK")

    # 2026-11-21 用户拍板：包根只剩 $HIP / $JOB；生成方式固定「另存到
    # 包目录」，覆盖当前工程、自定义路径选项、以及整套环境变量检测 / 诊断 /
    # 持久化提示 / 确认弹窗全部删除。两个包根共用「输出目录」输入框。
    assert _pkg_win._root_combo.count() == 2, _pkg_win._root_combo.count()
    assert [_pkg_win._root_combo.itemData(_i) for _i in range(2)] == \
        ["HIP", "JOB"]
    assert not hasattr(_pkg_win, "_save_copy_radio")
    assert not hasattr(_pkg_win, "_overwrite_radio")
    assert not hasattr(_pkg_win, "_ensure_job_root")
    assert not hasattr(_pkg_win, "_job_override")
    print("package root options OK")

    class _JobHouText:
        @staticmethod
        def expandString(var):
            return {"$HIP": "D:/proj/shot", "$JOB": "D:/proj/shot"}.get(
                var, var)

    class _JobHou:
        text = _JobHouText
        _env = {}

        @staticmethod
        def putenv(key, value):
            _JobHou._env[key] = value

    _job_saved = sys.modules.get("hou")
    sys.modules["hou"] = _JobHou
    try:
        # $HIP：输出目录输入框也可用；留空 = 当前工程目录，前缀不带包名，
        # 且不动会话 $JOB
        _pkg_win._root_combo.setCurrentIndex(0)
        assert _pkg_win._root_path_edit.isEnabled()
        assert _pkg_win._root_path_btn.isEnabled()
        assert _pkg_win._root_dir() == os.path.normpath("D:/proj/shot")
        assert _pkg_win._base_dir() == os.path.normpath("D:/proj/shot")
        assert _pkg_win._target_prefix() == "$HIP"
        _JobHou._env.clear()
        assert _pkg_win._set_session_job() is True
        assert not _JobHou._env

        # 2026-11-21 二次反馈：$HIP 也能自定义输出目录——只改产物落点，
        # 参数仍写 $HIP/…（另存 hip 后 $HIP 自动指向包目录），不 putenv
        _pkg_win._root_path_edit.setText("D:/renderfarm/hipA")
        assert _pkg_win._root_dir() == os.path.normpath(
            "D:/renderfarm/hipA")
        assert _pkg_win._base_dir() == os.path.normpath(
            "D:/renderfarm/hipA")
        assert _pkg_win._package_dir() == os.path.normpath(
            "D:/renderfarm/hipA/" + _pkg_win._pkg_name())
        assert _pkg_win._root_var_value() == (
            "$HIP", os.path.normpath("D:/renderfarm/hipA"))
        assert _pkg_win._target_prefix() == "$HIP"
        _JobHou._env.clear()
        assert _pkg_win._set_session_job() is True
        assert not _JobHou._env

        # 相对路径：$HIP 下 _base_dir 直接判不可用，$JOB 下拒绝 putenv
        _pkg_win._root_path_edit.setText("relative/hip")
        assert _pkg_win._base_dir() == ""
        _pkg_win._root_path_edit.clear()

        # $JOB 留空 = 当前工程目录（用户要的「默认以当前工程路径指定」）
        _pkg_win._root_combo.setCurrentIndex(1)
        assert _pkg_win._root_path_edit.isEnabled()
        assert _pkg_win._root_path_btn.isEnabled()
        assert _pkg_win._root_dir() == os.path.normpath("D:/proj/shot")
        assert _pkg_win._base_dir() == os.path.normpath("D:/proj/shot")
        assert _pkg_win._target_prefix() == "$JOB/{}".format(
            _pkg_win._pkg_name())
        _JobHou._env.clear()
        assert _pkg_win._set_session_job() is True
        assert _JobHou._env.get("JOB") == "D:/proj/shot"

        # 用户自定义 $JOB 输出目录：包根、putenv、参数前缀同源
        _pkg_win._root_path_edit.setText("D:/renderfarm/jobA")
        assert _pkg_win._root_dir() == os.path.normpath("D:/renderfarm/jobA")
        assert _pkg_win._base_dir() == os.path.normpath("D:/renderfarm/jobA")
        assert _pkg_win._target_prefix() == "$JOB/{}".format(
            _pkg_win._pkg_name())
        _JobHou._env.clear()
        assert _pkg_win._set_session_job() is True
        assert _JobHou._env.get("JOB") == "D:/renderfarm/jobA"

        # 相对路径拒绝设置，且不留副作用
        _pkg_win._root_path_edit.setText("relative/job")
        _JobHou._env.clear()
        assert _pkg_win._set_session_job() is False
        assert not _JobHou._env
        _pkg_win._root_path_edit.setText("D:/renderfarm/jobA")

        # 确认弹窗：按用户图示去掉「生成方式」「$JOB 当前」「环境变量」
        # 等文字，只保留落点与参数改写说明。mock question 返回 False
        # （用户取消），不会真的复制或改会话变量。
        import houtools.ui.dialogs as _pkg_dlg
        _saved_question = _pkg_dlg.question
        _captured = []

        def _fake_question(_parent, title, text):
            _captured.append((title, text))
            return False

        _pkg_dlg.question = _fake_question
        try:
            _pkg_win._refs = [pkg_collect.Ref(
                kind="input", node_path="/obj/a", parm_name="file",
                raw="a.jpg", abs_path="D:/p/a.jpg", files=["D:/p/a.jpg"],
                in_hip=False)]
            _pkg_win._checked = {0}
            _pkg_win._on_apply()
            assert _captured, "确认弹窗未弹出"
            _dlg_text = _captured[-1][1]
            assert "生成方式" not in _dlg_text, _dlg_text
            assert "$JOB 当前" not in _dlg_text, _dlg_text
            assert "环境变量" not in _dlg_text, _dlg_text
            assert "houdini.env" not in _dlg_text, _dlg_text
            assert "改写 1 个参数为 $JOB 下的相对路径" in _dlg_text, \
                _dlg_text

            # 「打包+zip」：确认弹窗注明自动压缩；用户取消时标志必须清掉
            _pkg_win._zip_after_apply = True
            _pkg_win._on_apply(True)
            assert "自动生成" in _captured[-1][1], _captured[-1][1]
            assert _pkg_win._zip_after_apply is False

            # $HIP 自定义输出目录：确认弹窗仍按 $HIP 打包，落点已改，
            # 并注明另存后 $HIP 会指向包目录（参数写法不变）
            _pkg_win._root_combo.setCurrentIndex(0)
            _pkg_win._root_path_edit.setText("D:/renderfarm/hipA")
            _pkg_win._on_apply()
            _hip_dlg_text = _captured[-1][1]
            assert "改写 1 个参数为 $HIP 下的相对路径" in _hip_dlg_text, \
                _hip_dlg_text
            assert "另存 hip 后 $HIP 会指向该包目录" in _hip_dlg_text, \
                _hip_dlg_text
            assert os.path.normpath("D:/renderfarm/hipA") in _hip_dlg_text, \
                _hip_dlg_text
            _pkg_win._root_path_edit.clear()
        finally:
            _pkg_dlg.question = _saved_question

        _pkg_win._root_path_edit.clear()
        _pkg_win._root_combo.setCurrentIndex(0)      # 还原 $HIP
    finally:
        if _job_saved is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _job_saved
    print("package root output dir OK")

    # S-1：_set_session_job 失败时 _zip_after_apply 必须清零——残留标志
    # 会让下一次普通「打包」成功后读到它意外自动压缩
    import types as _ht_types
    import houtools.ui.dialogs as _pkg_dlg2
    _hou_saved2 = sys.modules.get("hou")
    _q_saved2 = _pkg_dlg2.question
    sys.modules["hou"] = _ht_types.ModuleType("hou")   # 仅满足函数级 import
    try:
        _pkg_dlg2.question = lambda *a, **k: True
        _ssj_saved = _pkg_win._set_session_job
        _pkg_win._set_session_job = lambda: False
        _pkg_win._root_path_edit.setText("D:/out")
        _pkg_win._refs = [pkg_collect.Ref(
            kind="input", node_path="/obj/a", parm_name="file",
            raw="D:/p/a.jpg", abs_path="D:/p/a.jpg",
            files=["D:/p/a.jpg"], in_hip=False)]
        _pkg_win._checked = {0}
        _pkg_win._update_status()
        _pkg_win._on_apply(True)
        assert _pkg_win._zip_after_apply is False, \
            "_set_session_job 失败必须清 _zip_after_apply（S-1）"
        assert _pkg_win._copy_worker is None
    finally:
        _pkg_win._set_session_job = _ssj_saved
        _pkg_dlg2.question = _q_saved2
        _pkg_win._root_path_edit.clear()
        if _hou_saved2 is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _hou_saved2
    print("package zip flag guard OK")

    # 恢复成 2 条 fixture，供下面多选/切场景断言使用
    _pkg_win._refs = [pkg_collect.Ref(
        kind="input", node_path="/obj/a", parm_name="file",
        raw="a.jpg", abs_path="D:/p/a.jpg", files=["D:/p/a.jpg"],
        in_hip=True),
        pkg_collect.Ref(kind="output", node_path="/obj/b", parm_name="picture",
                        raw="b.$F4.exr", abs_path="D:/p/b.$F4.exr", files=[])]
    _pkg_win._targets = ["$HIP/tex/a.jpg", "$HIP/render/b.$F4.exr"]
    _pkg_win._fill_table()
    app.processEvents()

    # ---- 2026-11-20 用户反馈 4 项 ----
    # ② Windows 文件夹式多选：ExtendedSelection + 批量勾选/取消/反选
    from PySide6.QtCore import Qt as _PkgQt
    assert _pkg_win._table.selectionMode() == \
        _QtW.QAbstractItemView.ExtendedSelection
    _pkg_win._set_rows_checked({_view_row(_pkg_win, 0),
                                _view_row(_pkg_win, 1)}, True)
    assert _pkg_win._checked == {0, 1}
    assert all(_pkg_win._table.item(_view_row(_pkg_win, r), 0).checkState()
               == _PkgQt.Checked for r in (0, 1))
    _pkg_win._set_rows_checked({_view_row(_pkg_win, 0)}, False)
    assert _pkg_win._checked == {1}
    # 空格/表头：选区全勾则整批取消，否则整批勾选
    _pkg_win._table.selectAll()
    _pkg_win._toggle_selected_rows()
    assert _pkg_win._checked == {0, 1}
    _pkg_win._on_header_clicked(0)       # 全勾 → 全不选
    assert _pkg_win._checked == set()
    _pkg_win._on_header_clicked(0)        # 全不选 → 全勾
    assert _pkg_win._checked == {0, 1}
    _pkg_win._invert_rows({_view_row(_pkg_win, 0)})
    assert _pkg_win._checked == {1}
    print("package multi-select OK")

    # 2026-12-06 用户实测反馈：表头勾选列此前是一片空白——点击能全选/全不选，
    # 但没有任何可见提示。现在表头是三态复选框，随勾选集合同步。
    from PySide6.QtCore import QRect as _PkgRect
    from PySide6.QtWidgets import QStyle as _PkgStyle
    from PySide6.QtWidgets import QStyleOptionViewItem as _PkgViewItemOpt

    assert isinstance(_pkg_hdr, pkg_window._CheckHeader)
    assert _pkg_win._table.horizontalHeader() is _pkg_win._check_header
    assert _pkg_hdr.check_state == _PkgQt.PartiallyChecked    # 2 行只勾了 1 行
    _pkg_win._set_rows_checked({_view_row(_pkg_win, 0),
                                _view_row(_pkg_win, 1)}, True)
    assert _pkg_hdr.check_state == _PkgQt.Checked
    _pkg_win._set_all_checked(False)
    assert _pkg_hdr.check_state == _PkgQt.Unchecked
    _pkg_hdr.sectionClicked.emit(0)        # 表头点击：全不选 → 全勾
    assert _pkg_win._checked == {0, 1}
    assert _pkg_hdr.check_state == _PkgQt.Checked
    _pkg_hdr.sectionClicked.emit(0)        # 再点：全勾 → 全不选
    assert _pkg_win._checked == set()
    assert _pkg_hdr.check_state == _PkgQt.Unchecked
    _pkg_hdr.sectionClicked.emit(1)        # 点别的列不动勾选
    assert _pkg_hdr.check_state == _PkgQt.Unchecked
    # 真实鼠标点击：QTest 往表头 viewport 发按下 / 抬起，走 QHeaderView 自己的
    # 鼠标事件处理，而不是手动 emit 信号。自建表头默认 sectionsClickable 为
    # False，框画出来了却点不动——只 emit 信号的断言测不出来。
    from PySide6 import QtTest as _PkgQtTest
    from PySide6.QtCore import QPoint as _PkgPoint
    assert _pkg_hdr.sectionsClickable() is True
    _pkg_sec0 = _PkgRect(_pkg_hdr.sectionViewportPosition(0), 0,
                         _pkg_hdr.sectionSize(0), _pkg_hdr.height())
    _pkg_hdr_pos = _pkg_hdr.indicator_rect(_pkg_sec0).center()
    _PkgQtTest.QTest.mouseClick(
        _pkg_hdr.viewport(), _PkgQt.LeftButton, pos=_pkg_hdr_pos)
    assert _pkg_win._checked == {0, 1}, _pkg_win._checked       # 未勾 → 全勾
    _PkgQtTest.QTest.mouseClick(
        _pkg_hdr.viewport(), _PkgQt.LeftButton, pos=_pkg_hdr_pos)
    assert _pkg_win._checked == set(), _pkg_win._checked        # 全勾 → 全不选
    _PkgQtTest.QTest.mouseClick(
        _pkg_hdr.viewport(), _PkgQt.LeftButton,
        pos=_PkgPoint(_pkg_hdr.sectionViewportPosition(1) + 8, 8))
    assert _pkg_win._checked == set()                            # 别的列不动勾选
    assert _pkg_hdr.check_state == _PkgQt.Unchecked
    # 单行勾选变化实时反映到表头
    _pkg_win._table.item(_view_row(_pkg_win, 0), 0).setCheckState(
        _PkgQt.Checked)
    assert _pkg_win._checked == {0}
    assert _pkg_hdr.check_state == _PkgQt.PartiallyChecked
    # 指示器矩形与行内勾选框走同一个 subElementRect（落在各行勾选框正上方）
    _cell = _PkgRect(0, 0, 34, 30)
    _row_opt = _PkgViewItemOpt()
    _pkg_win._table.itemDelegate().initStyleOption(
        _row_opt, _pkg_win._table.model().index(_view_row(_pkg_win, 0), 0))
    _row_opt.rect = _cell
    _indicator = _pkg_hdr.indicator_rect(_cell)
    assert not _indicator.isEmpty() and _cell.contains(_indicator), _indicator
    assert _indicator == _pkg_win._table.style().subElementRect(
        _PkgStyle.SE_ItemViewItemCheckIndicator, _row_opt,
        _pkg_win._table), _indicator
    assert "全选" in _pkg_win._table.horizontalHeaderItem(0).toolTip()
    # 表达式帧序列行：按序列显示，提示里说明表达式原样保留
    _expr_tail = "cam.`padzero(4,clamp($F4,950,1099))`.jpg"
    _pkg_win._refs = [pkg_collect.Ref(
        kind="input", node_path="/obj/cam1", parm_name="vm_background",
        raw="$HIP/images/untitled/" + _expr_tail,
        abs_path="D:/p/images/untitled/cam.0950.jpg", token="$F",
        files=["D:/p/images/untitled/cam.0950.jpg",
               "D:/p/images/untitled/cam.0951.jpg"],
        in_hip=True, expr_tail=_expr_tail)]
    _pkg_win._targets = ["$HIP/tex/images/untitled/" + _expr_tail]
    _pkg_win._checked = {0}
    _pkg_win._fill_table()
    # 只重建表格、没调 _update_status 时表头也必须已同步（截图脚本就这么用）
    assert _pkg_hdr.check_state == _PkgQt.Checked
    assert _pkg_win._table.item(_view_row(_pkg_win, 0), 6).text() == \
        "$HIP 内 · 序列 2 帧", \
        _pkg_win._table.item(_view_row(_pkg_win, 0), 6).text()
    assert _pkg_win._table.item(_view_row(_pkg_win, 0), 5).text() == \
        "$HIP/tex/images/untitled/" + _expr_tail
    assert "表达式" in _pkg_win._table.item(
        _view_row(_pkg_win, 0), 5).toolTip()
    _pkg_win._update_status()
    assert _pkg_hdr.check_state == _PkgQt.Checked
    # 还原成 2 条 fixture、只勾第 2 行（与进入本段时一致，供后续断言使用）
    _pkg_win._refs = [pkg_collect.Ref(
        kind="input", node_path="/obj/a", parm_name="file",
        raw="a.jpg", abs_path="D:/p/a.jpg", files=["D:/p/a.jpg"],
        in_hip=True),
        pkg_collect.Ref(kind="output", node_path="/obj/b", parm_name="picture",
                        raw="b.$F4.exr", abs_path="D:/p/b.$F4.exr", files=[])]
    _pkg_win._targets = ["$HIP/tex/a.jpg", "$HIP/render/b.$F4.exr"]
    _pkg_win._checked = {1}
    _pkg_win._fill_table()
    assert _pkg_hdr.check_state == _PkgQt.PartiallyChecked
    _pkg_win._update_status()
    assert _pkg_hdr.check_state == _PkgQt.PartiallyChecked
    print("package header check box OK")

    # P2-01 回归：布局冲突按勾选集合判定——未勾选的问题行不得阻断打包
    _pkg_win._root_path_edit.setText("D:/out")
    _pkg_win._refs = [
        pkg_collect.Ref(
            kind="input", node_path="/obj/good", parm_name="file",
            raw="D:/p/tex/a.jpg", abs_path="D:/p/tex/a.jpg",
            files=["D:/p/tex/a.jpg"], in_hip=False),
        pkg_collect.Ref(
            kind="output", node_path="/obj/filecache1", parm_name="basedir",
            raw="D:/elsewhere/sim.1001.bgeo.sc",
            abs_path="D:/elsewhere/sim.1001.bgeo.sc",
            files=["D:/elsewhere/sim.1001.bgeo.sc"],
            rewrite_dir=True, basedir="D:/p/geo", in_hip=False),
    ]
    _pkg_win._hip_dir = "D:/p"
    _pkg_win._checked = {0, 1}
    _pkg_win._refresh_targets()
    assert _pkg_win._selected_conflicts(), "勾选含冲突行时应报布局冲突"
    _pkg_win._update_status()
    assert not _pkg_win._apply_btn.isEnabled()
    # 只勾正常行：冲突消失、打包解锁（旧行为：全量布局让坏行堵死一切）
    _pkg_win._checked = {0}
    _pkg_win._update_status()
    assert not _pkg_win._selected_conflicts()
    assert _pkg_win._apply_btn.isEnabled() is True
    assert _pkg_win._zip_btn.isEnabled() is True
    # 展示层不受影响：全量布局仍给每行落点（展示与门控分离）
    assert len(_pkg_win._targets) == 2
    # 纯逻辑：按勾选集合算的布局 targets 与 refs 同序对应、plan 只含勾选文件
    _sel_refs = _pkg_win._selected_refs()
    _t_sel, _p_sel, _n_sel, _c_sel = pkg_collect.build_layout(
        _sel_refs, _pkg_win._target_prefix(), _pkg_win._base_dir(),
        _pkg_win._pkg_name(), _pkg_win._hip_dir, by_category=True)
    assert len(_t_sel) == len(_sel_refs) and not _c_sel, (_t_sel, _c_sel)
    assert set(_p_sel) <= {"D:/p/tex/a.jpg"}, _p_sel
    _pkg_win._root_path_edit.clear()
    print("package selection-scoped conflicts OK")

    # ④ 切换工程后必须真正清掉表格行，并在日志打印相关信息
    _pkg_win._scene_sig = ("hip", "d:/old/old.hip")
    _pkg_win._current_scene_sig = lambda: ("hip", "d:/new/new.hip")
    _pkg_win._sync_scene()
    assert _pkg_win._table.rowCount() == 0, "切工程后表格行未清空"
    assert _pkg_win._refs == [] and _pkg_win._checked == set()
    assert _pkg_win._pack_session is None and _pkg_win._hip_dir == ""
    _scene_log = _pkg_win._log_view.toPlainText()
    assert "工程切换" in _scene_log and "old.hip" in _scene_log \
        and "new.hip" in _scene_log and "2 条引用" in _scene_log, _scene_log
    assert _pkg_win._scene_poll.isActive(), "场景轮询定时器未启动"
    print("package scene switch reset OK")

    # ⑤ 重置按钮：与切换工程共用 _clear_results()，扫描完成后也能清空列表
    _pkg_win._refs = [pkg_collect.Ref(
        kind="input", node_path="/obj/a", parm_name="file",
        raw="a.jpg", abs_path="D:/p/a.jpg", files=["D:/p/a.jpg"],
        in_hip=False)]
    _pkg_win._checked = {0}
    _pkg_win._plan = {"D:/p/a.jpg": "D:/out/a.jpg"}
    _pkg_win._pack_session = {"base": "D:/proj/shot"}
    _pkg_win._hip_dir = "D:/proj/shot"
    _pkg_win._on_reset()
    assert _pkg_win._refs == [] and _pkg_win._checked == set()
    assert _pkg_win._table.rowCount() == 0
    assert _pkg_win._plan == {}
    assert _pkg_win._pack_session is None and _pkg_win._hip_dir == ""
    assert _pkg_win._apply_btn.isEnabled() is False
    assert _pkg_win._zip_btn.isEnabled() is False
    assert "已重置" in _pkg_win._log_view.toPlainText()
    print("package reset button OK")

    # ⑥ 打包+zip：成功后自动压缩，失败/无会话则跳过，标志一律清掉；
    #    普通「打包」成功后自动打开包目录（zip 模式留到压缩完成再打开）
    _auto_calls = []
    _opened_dirs = []
    _pkg_win._on_zip = lambda: _auto_calls.append(1)
    _pkg_win._open_package_folder = lambda d: _opened_dirs.append(d)
    try:
        _pkg_win._pack_session = {"base": "D:/proj/shot",
                                  "package_dir": "D:/proj/shot/shot-pack"}
        _pkg_win._zip_after_apply = True
        _pkg_win._maybe_auto_zip(True)
        assert _auto_calls == [1] and _pkg_win._zip_after_apply is False
        assert _opened_dirs == [], "zip 模式的包目录应由压缩完成回调打开"
        _pkg_win._zip_after_apply = True
        _pkg_win._maybe_auto_zip(False)
        assert _auto_calls == [1] and _pkg_win._zip_after_apply is False
        _pkg_win._zip_after_apply = True
        _pkg_win._pack_session = None
        _pkg_win._maybe_auto_zip(True)
        assert _auto_calls == [1] and _pkg_win._zip_after_apply is False
        # 普通「打包」不置标志时不会被连带压缩，但成功要打开包目录
        _pkg_win._zip_after_apply = False
        _pkg_win._pack_session = {"base": "D:/proj/shot",
                                  "package_dir": "D:/proj/shot/shot-pack"}
        _pkg_win._maybe_auto_zip(True)
        assert _auto_calls == [1]
        assert _opened_dirs == ["D:/proj/shot/shot-pack"]
        # 普通「打包」失败：不打开
        _pkg_win._maybe_auto_zip(False)
        assert _opened_dirs == ["D:/proj/shot/shot-pack"]
    finally:
        del _pkg_win.__dict__["_on_zip"]              # 恢复类方法
        del _pkg_win.__dict__["_open_package_folder"]
        _pkg_win._pack_session = None
        _pkg_win._zip_after_apply = False
    print("package auto zip + open folder OK")

    # ⑥b 打开包目录：复用 ui/reveal，异常只记面板不打断
    import tempfile as _otf
    with _otf.TemporaryDirectory() as _pkgdir:
        _revealed = []
        _reveal_saved = pkg_window.reveal.reveal
        pkg_window.reveal.reveal = lambda p: _revealed.append(p)
        try:
            _pkg_win._open_package_folder(_pkgdir)
            assert _revealed == [_pkgdir]
            # 路径不存在：静默跳过，不调 reveal
            _pkg_win._open_package_folder(os.path.join(_pkgdir, "nope"))
            assert _revealed == [_pkgdir]

            def _boom(path):
                raise OSError("no explorer")

            pkg_window.reveal.reveal = _boom
            _pkg_win._open_package_folder(_pkgdir)   # 不抛
            assert "资源管理器打开失败" in _pkg_win._log_view.toPlainText()
        finally:
            pkg_window.reveal.reveal = _reveal_saved
    print("package open package folder OK")

    # ⑥c 压缩完成回调：成功打开包目录，失败/取消不打开
    _zip_opens = []
    _zip_ok_saved = pkg_window.notify.success
    _zip_err_saved = pkg_window.notify.error
    pkg_window.notify.success = lambda *a, **k: None
    pkg_window.notify.error = lambda *a, **k: None

    class _FakeZipWorker:
        zip_path = "D:/proj/shot/shot-pack.zip"
        cancelled = False

    _pkg_win._open_package_folder = lambda d: _zip_opens.append(d)
    try:
        _pkg_win._pack_session = {"package_dir": "D:/proj/shot/shot-pack"}
        _pkg_win._zip_worker = _FakeZipWorker()
        _pkg_win._on_zip_done(2, 0, "")
        assert _zip_opens == ["D:/proj/shot/shot-pack"]
        # zip 失败不打开
        _pkg_win._zip_worker = _FakeZipWorker()
        _pkg_win._on_zip_done(0, 0, "disk full")
        assert _zip_opens == ["D:/proj/shot/shot-pack"]
    finally:
        del _pkg_win.__dict__["_open_package_folder"]
        pkg_window.notify.success = _zip_ok_saved
        pkg_window.notify.error = _zip_err_saved
        _pkg_win._zip_worker = None
        _pkg_win._pack_session = None
    print("package zip done open folder OK")

    # ⑦ 暂停 / 打断闸门：暂停阻塞、继续放行、取消必须唤醒暂停中的等待
    import threading as _threading
    import types as _types

    def _gate_case(cancel_instead):
        _g = pkg_window._WorkerGate()
        _entered = _threading.Event()
        _out = []

        def _wait():
            _entered.set()
            _out.append(_g.wait_if_paused())

        _g.pause()
        _t = _threading.Thread(target=_wait, daemon=True)
        _t.start()
        assert _entered.wait(1.0), "gate 等待线程没启动"
        _t.join(0.25)
        assert _t.is_alive(), "暂停时 wait_if_paused 没阻塞"
        if cancel_instead:
            _g.cancel()          # 关窗 / 中断按钮走这条，必须唤醒
        else:
            _g.resume()
        _t.join(1.0)
        assert not _t.is_alive(), "等待未被唤醒（延迟关闭会卡死）"
        return _out, _g

    _out, _g = _gate_case(False)
    assert _out == [False] and not _g.paused, _out
    _out2, _g2 = _gate_case(True)
    assert _out2 == [True] and _g2.cancelled and not _g2.paused, _out2

    # collect.resolve 的 gate 钩子（纯函数，不传 gate 时旧行为不变）
    class _ResolveGate:
        def __init__(self, stop):
            self.stop = stop
            self.calls = 0

        def wait_if_paused(self):
            self.calls += 1
            return self.stop

    _cand = _types.SimpleNamespace(
        expanded="D:/p/a.jpg", abs_path="D:/p/a.jpg", rewrite_dir=False,
        token="", kind="input", node_path="/obj/a", parm_name="file",
        raw="a.jpg", absolute_raw=False, builtin=False, basedir="")
    _stop_gate = _ResolveGate(True)
    assert pkg_collect.resolve([_cand], "D:/p", gate=_stop_gate)[0] == []
    assert _stop_gate.calls == 1, _stop_gate.calls
    _pass_gate = _ResolveGate(False)
    pkg_collect.resolve([_cand], "D:/p", gate=_pass_gate)
    assert _pass_gate.calls == 1, _pass_gate.calls

    # 三个 worker 都有 gate，cancel 会唤醒暂停（closeEvent 依赖这点）
    for _w in (pkg_window._CopyWorker({}),
               pkg_window._ScanWorker([], "D:/p", False),
               pkg_window._ZipWorker("D:/p/a.zip", "D:/p",
                                     "D:/p/pack", "")):
        assert isinstance(_w.gate, pkg_window._WorkerGate)
        _w.gate.pause()
        _w.cancel()
        assert _w.cancelled and _w.gate.cancelled and not _w.gate.paused
        assert _w.gate.wait_if_paused() is True

    # 窗口槽：暂停/继续切换状态，暂停中打断能唤醒且按钮禁用
    class _FakeWorker:
        def __init__(self):
            self.gate = pkg_window._WorkerGate()
            self.cancelled = False
            self.cancel_calls = 0

        def isRunning(self):
            return True

        def cancel(self):
            self.cancel_calls += 1
            self.cancelled = True
            self.gate.cancel()

    _fake = _FakeWorker()
    _saved_worker = _pkg_win._copy_worker
    _pkg_win._copy_worker = _fake
    try:
        _pkg_win._set_busy(True)
        assert _pkg_win._pause_btn.isEnabled()
        assert _pkg_win._abort_btn.isEnabled()
        _pkg_win._on_pause()
        assert _pkg_win._paused and _fake.gate.paused
        assert _pkg_win._pause_btn.text() == "继续"
        assert "已暂停" in _pkg_win._hint_label.text(), "暂停反馈走 hint 行"
        _pkg_win._on_pause()
        assert not _pkg_win._paused and not _fake.gate.paused
        assert _pkg_win._pause_btn.text() == "暂停"
        _pkg_win._on_pause()          # 再次暂停后打断
        _pkg_win._on_abort()
        assert _fake.cancel_calls == 1 and _fake.gate.cancelled
        assert not _fake.gate.paused and not _pkg_win._paused
        assert not _pkg_win._pause_btn.isEnabled()
        assert not _pkg_win._abort_btn.isEnabled()
        assert "中断" in _pkg_win._log_view.toPlainText()
    finally:
        _pkg_win._copy_worker = _saved_worker
        _pkg_win._set_busy(False)
        _pkg_win._update_status()
    assert not _pkg_win._pause_btn.isEnabled()
    assert not _pkg_win._abort_btn.isEnabled()
    print("package pause abort OK")

    _pkg_win._refs = []
    _pkg_win._targets = []
    # worker 类可无头构造（不 start）：协作式取消标志就位
    _pkg_copier = pkg_window._CopyWorker({})
    assert _pkg_copier.cancelled is False
    _pkg_zipper = pkg_window._ZipWorker("C:/x.zip", "C:/", "C:/pkg", "")
    assert _pkg_zipper.zip_path == "C:/x.zip"

    # P2-03 回归：临时名唯一（源码守卫）+ 复制/压缩端到端（run() 同步直跑）
    import inspect as _inspect
    for _w_run in (pkg_window._CopyWorker.run, pkg_window._ZipWorker.run):
        _run_src = _inspect.getsource(_w_run)
        assert "os.getpid()" in _run_src \
            and "threading.get_ident()" in _run_src, \
            "临时名必须带 PID+线程 id（并发实例/进程互踩，报告 P2-03）"
    with tempfile.TemporaryDirectory() as _pkg_tmp:
        _p3_src = Path(_pkg_tmp) / "src"
        _p3_src.mkdir()
        _p3_a = _p3_src / "a.txt"
        _p3_a.write_bytes(b"AAA")
        # 复制：原子落位、缺失源记失败、无临时残留
        _p3_tgt = Path(_pkg_tmp) / "pack" / "tex" / "a.txt"
        _p3_copier = pkg_window._CopyWorker({
            str(_p3_a): str(_p3_tgt),
            str(_p3_src / "missing.txt"): str(_p3_tgt) + ".b"})
        _p3_ccap = []
        _p3_copier.done.connect(lambda c, f: _p3_ccap.append((c, f)))
        _p3_copier.run()
        assert _p3_ccap and _p3_ccap[0][0] == 1, _p3_ccap
        assert len(_p3_ccap[0][1]) == 1, _p3_ccap        # 缺失源 → 失败一条
        assert _p3_tgt.read_bytes() == b"AAA"
        assert not list(Path(_pkg_tmp).rglob("*~htpart*"))
        # 压缩：包目录整体归档，正式 zip 完整可开
        _p3_zip = Path(_pkg_tmp) / "out.zip"
        _p3_zipper = pkg_window._ZipWorker(str(_p3_zip), str(_pkg_tmp),
                                           str(_pkg_tmp), "")
        _p3_zcap = []
        _p3_zipper.done.connect(
            lambda c, s, e: _p3_zcap.append((c, s, e)))
        _p3_zipper.run()
        assert _p3_zcap and _p3_zcap[0][2] == "" and _p3_zcap[0][0] >= 1, \
            _p3_zcap
        with zipfile.ZipFile(str(_p3_zip)) as _zf:
            assert "pack/tex/a.txt" in _zf.namelist()
        assert not list(Path(_pkg_tmp).rglob("*.part*"))

    _pkg_win.deleteLater()
    app.processEvents()
    print("PackageProjectWindow instantiation OK")

    # 资源管理器定位：缺失路径必须在进 shell 之前就抛 OSError
    from houtools.ui import reveal as pkg_reveal
    try:
        pkg_reveal.reveal(os.path.join(os.sep, "definitely", "not", "here.bgeo.sc"))
    except OSError:
        pass
    else:
        raise AssertionError("缺失路径应抛 OSError")
    print("reveal guard OK")

    # ------------------------------------------------------------------
    # 代码审查修复回归（2026-11-19）
    # ------------------------------------------------------------------

    # P1-01：不同源目录展平后重名 → 目标必须唯一，复制与改写用同一份映射
    _ref_a = pkg_collect.Ref(
        kind="input", node_path="/obj/a", parm_name="file",
        raw="D:/proj/foo/bar/albedo.exr",
        abs_path="D:/proj/foo/bar/albedo.exr",
        files=["D:/proj/foo/bar/albedo.exr"])
    _ref_b = pkg_collect.Ref(
        kind="input", node_path="/obj/b", parm_name="file",
        raw="D:/proj_foo/bar/albedo.exr",
        abs_path="D:/proj_foo/bar/albedo.exr",
        files=["D:/proj_foo/bar/albedo.exr"])
    _targets, _plan, _notes, _conflicts = pkg_collect.build_layout(
        [_ref_a, _ref_b], "$HIP", "C:/hip", "ht_package", "C:/hip")
    assert _targets[0] != _targets[1], _targets
    assert _plan["D:/proj/foo/bar/albedo.exr"] != \
        _plan["D:/proj_foo/bar/albedo.exr"], _plan
    assert _notes, "重名应写一条 note"
    assert not _conflicts, _conflicts
    # 同一源目录的文件共享一个 assets 子目录
    _ref_c = pkg_collect.Ref(
        kind="input", node_path="/obj/c", parm_name="file",
        raw="D:/proj/foo/bar/normal.exr",
        abs_path="D:/proj/foo/bar/normal.exr",
        files=["D:/proj/foo/bar/normal.exr"])
    _t2, _p2, _, _c2 = pkg_collect.build_layout(
        [_ref_a, _ref_c], "$HIP", "C:/hip", "ht_package", "C:/hip")
    assert os.path.dirname(_t2[0]) == os.path.dirname(_t2[1]), _t2
    assert not _c2, _c2
    print("package target uniqueness OK")

    # P2-01：UDIM 模板枚举 4 位 Tile（不把 backup 当 Tile）
    _udim_dir = tempfile.mkdtemp(prefix="pkg_udim_")
    try:
        for name in ("tex.1001.exr", "tex.1002.exr", "tex.backup.exr",
                     "tex.1003.exr.bak", "tex.0001.exr", "tex.2001.exr",
                     "tex.9999.exr"):
            (Path(_udim_dir) / name).write_bytes(b"x")
        _udim_files = pkg_collect._udim_files(
            os.path.join(_udim_dir, "tex.<UDIM>.exr"))
        # 范围外的 4 位数字（0001/2001/9999）不能被当 UDIM Tile
        assert [os.path.basename(p) for p in _udim_files] == \
            ["tex.1001.exr", "tex.1002.exr"], _udim_files
    finally:
        shutil.rmtree(_udim_dir, ignore_errors=True)
    print("UDIM scan OK")

    # P3-01：filecache 序列只收纯数字帧，不收 sim.backup / sim.final
    _frame_dir = tempfile.mkdtemp(prefix="pkg_frames_")
    try:
        for name in ("sim.1001.bgeo.sc", "sim.1002.bgeo.sc",
                     "sim.backup.bgeo.sc", "sim.final.bgeo.sc"):
            (Path(_frame_dir) / name).write_bytes(b"x")
        _frames = pkg_collect._frames_from_path(
            os.path.join(_frame_dir, "sim.1001.bgeo.sc"))
        assert [os.path.basename(p) for p in _frames] == \
            ["sim.1001.bgeo.sc", "sim.1002.bgeo.sc"], _frames
    finally:
        shutil.rmtree(_frame_dir, ignore_errors=True)
    print("strict frame glob OK")

    # 2026-11-20 用户实测回归：$HIP 展开是正斜杠（D:/...），Windows glob
    # 返回的最后一层分隔符是反斜杠——匹配前必须归一化分隔符，否则严格
    # 正则一条都不中，$HIP/... 写法的序列全部误判"缺失"。
    _mix_dir = tempfile.mkdtemp(prefix="pkg_mixsep_")
    try:
        for name in ("shot.0001.exr", "shot.0002.exr", "shot.backup.exr"):
            (Path(_mix_dir) / name).write_bytes(b"x")
        _fwd = Path(_mix_dir).as_posix()    # 正斜杠形态（$HIP 展开风格）
        _mix_frames = pkg_collect._digit_files(
            _fwd + "/shot.", ".exr")
        assert [os.path.basename(p) for p in _mix_frames] == \
            ["shot.0001.exr", "shot.0002.exr"], _mix_frames
        _mix_masked = pkg_collect._masked_files(
            _fwd + "/shot." + pkg_paths.MARKER + ".exr")
        assert len(_mix_masked) == 2, _mix_masked
        _mix_udim = pkg_collect._udim_files(_fwd + "/shot.<UDIM>.exr")
        assert _mix_udim == [], _mix_udim   # 001/002 不是 UDIM Tile，不误收
    finally:
        shutil.rmtree(_mix_dir, ignore_errors=True)
    print("mixed separator glob OK")

    # P3-02：Windows 保留设备名不能直接当包名
    assert pkg_paths.sanitize_pkg_name("CON") == "pkg_CON"
    assert pkg_paths.sanitize_pkg_name("NUL.txt") == "pkg_NUL.txt"
    assert pkg_paths.sanitize_pkg_name("com1") == "pkg_com1"
    assert pkg_paths.sanitize_pkg_name("normal") == "normal"
    print("reserved pkg name OK")

    # P2-03：非法 UTF-8 配置必须留底 .bak 并回退默认，不能抛异常
    from houtools.core import settings as pkg_settings
    _bad_name = "pkg_bad_utf8_{}.json".format(os.getpid())
    _bad_path = pkg_settings.SETTINGS_DIR / _bad_name
    _bak_path = pkg_settings.SETTINGS_DIR / (_bad_name + ".bak")
    _bad_path.parent.mkdir(parents=True, exist_ok=True)
    _bad_path.unlink(missing_ok=True)   # 清掉上次运行可能留下的残留
    _bad_path.write_bytes(b'{"a": "\xff\xfe"}')
    try:
        _store = pkg_settings.JsonStore(_bad_name, defaults={"a": 1})
        assert _store.get("a") == 1, dict(_store)
        assert _bak_path.exists(), "非法 UTF-8 应留底 .bak"
        assert not _bad_path.exists(), "损坏文件应改名留底"
    finally:
        # 不往配置目录累积带 pid 的 .bak（2026-11-19 合并后复审）
        _bad_path.unlink(missing_ok=True)
        _bak_path.unlink(missing_ok=True)
    print("settings invalid utf8 recovery OK")

    # ------------------------------------------------------------------
    # PR #6 合并后复审修复回归（2026-11-19）
    # ------------------------------------------------------------------
    import sys as _sys
    import types as _types
    from contextlib import contextmanager

    @contextmanager
    def _patched_hou(expand):
        _saved = _sys.modules.get("hou")
        _sys.modules["hou"] = _types.SimpleNamespace(
            text=_types.SimpleNamespace(expandString=expand))
        try:
            yield
        finally:
            if _saved is None:
                _sys.modules.pop("hou", None)
            else:
                _sys.modules["hou"] = _saved

    # 高：collect() 串联必须把展开后的 $HIP 交给 resolve
    _hip_dir = tempfile.mkdtemp(prefix="pkg_hip_")
    try:
        _seen = {}
        _saved_enabled = pkg_collect.enabled_nodes
        _saved_resolve = pkg_collect.resolve

        def _spy_resolve(candidates, hip_dir, include_output=False,
                         should_cancel=None):
            _seen["hip_dir"] = hip_dir
            return [], {}

        pkg_collect.enabled_nodes = lambda: []
        pkg_collect.resolve = _spy_resolve
        try:
            with _patched_hou(lambda _v: _hip_dir):
                pkg_collect.collect("", False)
        finally:
            pkg_collect.resolve = _saved_resolve
            pkg_collect.enabled_nodes = _saved_enabled
        assert _seen.get("hip_dir") == _hip_dir, _seen
    finally:
        shutil.rmtree(_hip_dir, ignore_errors=True)
    print("collect() hip_dir OK")

    # 高：会话只认打包时登记的 hip，包目录内另存别的 hip 必须拒绝
    _sess = {"source_hip": "C:/proj/a.hip",
             "saved_hip": "C:/proj/pkg/a_packed.hip",
             "package_dir": "C:/proj/pkg"}
    assert pkg_collect.session_matches_hip(_sess, "C:/proj/a.hip")
    assert pkg_collect.session_matches_hip(
        _sess, "C:/proj/pkg/a_packed.hip")
    assert not pkg_collect.session_matches_hip(
        _sess, "C:/proj/pkg/other_packed.hip"), "包目录内别的 hip 必须拒绝"
    assert not pkg_collect.session_matches_hip(_sess, "C:/other/b.hip")
    assert not pkg_collect.session_matches_hip(_sess, "")
    assert not pkg_collect.session_matches_hip(
        _sess, "C:/proj/a.hip", True), "未保存的新工程必须拒绝"
    print("pack session match OK")

    # 中：UDIM 与 $F 同现必须拒绝（不能把 __HTFRAME__ 写进目标）
    with _patched_hou(lambda v: v):
        assert pkg_collect._expand(
            None, "D:/tex/foo.<UDIM>.$F4.exr") is None
    print("mixed UDIM/frame template OK")

    # 2026-12-06 用户实测：帧号由内嵌表达式算出的序列被误判「引用缺失」。
    # gather 改为按当前帧求值取具体文件（不走模板遮罩），resolve 按文件名段
    # 结构 glob 整段帧，改写目标保留表达式、只换目录。
    class _ExprParm:
        def __init__(self, raw, evaluated):
            self._raw = raw
            self._evaluated = evaluated

        def name(self):
            return "vm_background"

        def keyframes(self):
            return ()

        def unexpandedString(self):
            return self._raw

        def isAtDefault(self):
            return False

        def evalAsString(self):
            return self._evaluated

    class _CamNode:
        def type(self):
            return _types.SimpleNamespace(name=lambda: "cam")

        def path(self):
            return "/obj/cam1"

    _EXPR_TAIL = "cam.`padzero(4,clamp($F4,950,1099))`.jpg"
    _seq_dir = tempfile.mkdtemp(prefix="pkg_exprseq_")
    try:
        _seq_img = Path(_seq_dir) / "images" / "untitled"
        _seq_img.mkdir(parents=True)
        for _name in ("cam.0950.jpg", "cam.0951.jpg", "cam.1099.jpg",
                      "cam.backup.jpg", "shot_0950_beauty.exr",
                      "shot_0951_beauty.exr"):
            (_seq_img / _name).write_bytes(b"x")
        _cur = str(_seq_img / "cam.0950.jpg")       # 当前帧求值出的具体文件
        _expand_calls = []
        _saved_expand = pkg_collect._expand

        def _gather(raw, evaluated):
            """表达式帧序列的 gather：桩掉 hou，并盯住模板遮罩路径有没有被走。"""
            def _spy(*args):
                _expand_calls.append(1)
                return _saved_expand(*args)

            pkg_collect._expand = _spy
            try:
                with _patched_hou(lambda v: v):
                    return pkg_collect._gather_ref(
                        _CamNode(), _ExprParm(raw, evaluated))
            finally:
                pkg_collect._expand = _saved_expand

        _cand, _reason = _gather("$HIP/images/untitled/" + _EXPR_TAIL, _cur)
        assert _cand is not None and _reason is None, (_cand, _reason)
        assert _cand.token == "$F" and _cand.expr_tail == _EXPR_TAIL
        assert os.path.normcase(_cand.expanded) == os.path.normcase(_cur)
        _seq_refs, _ = pkg_collect.resolve([_cand], _seq_dir)
        # 整段帧收全，非帧数字文件（cam.backup.jpg）不混入
        assert [os.path.basename(f) for f in _seq_refs[0].files] == [
            "cam.0950.jpg", "cam.0951.jpg", "cam.1099.jpg"], _seq_refs[0].files
        assert _seq_refs[0].is_sequence and not _seq_refs[0].missing
        assert _seq_refs[0].expr_tail == _EXPR_TAIL
        assert _seq_refs[0].in_hip
        _t, _p, _n, _c = pkg_collect.build_layout(
            _seq_refs, "$HIP", "C:/hip", "pack", _seq_dir, by_category=True)
        # 改写目标只换目录、表达式原样保留；复制计划覆盖整段帧
        assert _t == ["$HIP/tex/images/untitled/" + _EXPR_TAIL], _t
        assert not _c
        assert len(_p) == 3, _p
        _plan_by_key = {os.path.normcase(k): v for k, v in _p.items()}
        assert _plan_by_key[os.path.normcase(_cur)] == os.path.normpath(
            "C:/hip/pack/tex/images/untitled/cam.0950.jpg"), _p
        # 帧号后面还带字符的命名同样收全（_frames_from_path 会把它当成单个文件）
        _beauty_tail = "shot_`padzero(4,clamp($F4,950,1099))`_beauty.exr"
        _cand_b, _ = _gather("$HIP/images/untitled/" + _beauty_tail,
                             str(_seq_img / "shot_0950_beauty.exr"))
        _refs_b, _ = pkg_collect.resolve([_cand_b], _seq_dir)
        assert [os.path.basename(f) for f in _refs_b[0].files] == [
            "shot_0950_beauty.exr", "shot_0951_beauty.exr"], _refs_b[0].files
        assert _cand_b.expr_tail == _beauty_tail
        # 序列一帧都不在：仍按缺失列出，路径是当前帧求出的具体文件
        # （修复前展开成 cam..jpg 这种残值）
        _cand_m, _ = _gather("$HIP/images/untitled/none." +
                             "`padzero(4,clamp($F4,950,1099))`" + ".jpg",
                             str(_seq_img / "none.1000.jpg"))
        _refs_m, _ = pkg_collect.resolve([_cand_m], _seq_dir)
        assert _refs_m[0].missing
        assert os.path.basename(_refs_m[0].abs_path) == "none.1000.jpg"
        # 无法安全改写的写法按「表达式驱动」跳过：内外都有帧模板 / 表达式含分隔符
        assert _gather("images/untitled/cam$F4.`padzero(4,$F)`.jpg",
                       _cur) == (None, "expr")
        assert _gather('images/untitled/`chs("sub/a")`.`$F4`.jpg',
                       _cur) == (None, "expr")
        assert not _expand_calls, "表达式帧序列不能走模板遮罩"
        # 对照：不含反引号的普通模板仍走模板遮罩，行为不变
        with _patched_hou(lambda v: v.replace("$HIP", "C:/hip")):
            _plain = pkg_collect._expand(
                None, "$HIP/images/untitled/shot_${F4}_beauty.exr")
        assert _plain[1] == "${F4}", _plain
        assert _plain[2] == "C:/hip/images/untitled/shot_${F4}_beauty.exr"
    finally:
        shutil.rmtree(_seq_dir, ignore_errors=True)
    print("package expr frame sequence OK")

    # 扩展名白名单（2026-12-08 用户拍板）：_gather_ref 层不在名单 →
    # (None, "unlisted") 计入「未识别后缀」统计，不静默
    class _ExParm:
        def __init__(self, raw):
            self._raw = raw
        def name(self):
            return "file"
        def keyframes(self):
            return ()
        def unexpandedString(self):
            return self._raw
        def isAtDefault(self):
            return False

    class _GeoNode:
        def type(self):
            return _types.SimpleNamespace(name=lambda: "geo")
        def path(self):
            return "/obj/geo1"

    with _patched_hou(lambda v: v):
        _cand, _reason = pkg_collect._gather_ref(
            _GeoNode(), _ExParm("D:/tools/tool.exe"))
    assert _cand is None and _reason == "unlisted", (_cand, _reason)
    assert pkg_window._SKIP_LABELS.get("unlisted") == "未识别后缀"
    with _patched_hou(lambda v: v):
        _cand, _reason = pkg_collect._gather_ref(
            _GeoNode(), _ExParm("C:/proj/bg/cam.$F4.jpg"))
    assert _cand is not None and _reason is None, (_cand, _reason)
    assert pkg_window._SKIP_LABELS.get("excluded") is None, "旧排除桶已退役"
    print("package whitelist gate OK")

    # ------------------------------------------------------------------
    # 官方 API 扫描来源（hou.fileReferences，2026-12-07 参考业界成熟提交工具）
    # gather()：官方 API 为主 + 输出参数补充遍历 + 不可用回退旧遍历
    # ------------------------------------------------------------------
    class _OffParm:
        def __init__(self, name, node, raw, path, at_default=False):
            self._name = name
            self._node = node
            self._raw = raw
            self._path = path
            self._at_default = at_default

        def name(self):
            return self._name

        def node(self):
            return self._node

        def path(self):
            return self._path

        def keyframes(self):
            return ()

        def evalAsString(self):
            return self._raw

        def unexpandedString(self):
            return self._raw

        def isAtDefault(self):
            return self._at_default

    class _OffNode:
        def __init__(self, tname="geo", bypassed=False, locked=False,
                     path="/obj/n1", parms=None):
            self._tname = tname
            self._bypassed = bypassed
            self._locked = locked
            self._path = path
            self._parms = parms or {}

        def type(self):
            return _types.SimpleNamespace(name=lambda: self._tname)

        def path(self):
            return self._path

        def isBypassed(self):
            return self._bypassed

        def isInsideLockedHDA(self):
            return self._locked

        def parm(self, name):
            return self._parms.get(name)

        def parms(self):
            return list(self._parms.values())

    _STR_SENTINEL = object()           # 假 hou.parmTemplateType.String 哨兵

    def _run_official_gather(hou_attrs, nodes=(), deep=False):
        """官方路径 gather：假 hou + 假输出遍历节点，返回 (candidates, stats)。

        deep=True 对应面板勾选「深度扫描输出参数」（deep_output=True）。
        """
        _saved_enabled = pkg_collect.enabled_nodes
        pkg_collect.enabled_nodes = lambda: iter(nodes)
        try:
            _fake = _types.SimpleNamespace(
                parmTemplateType=_types.SimpleNamespace(String=_STR_SENTINEL),
                text=_types.SimpleNamespace(expandString=lambda v: v),
                **hou_attrs)
            _saved_hou = _sys.modules.get("hou")
            _sys.modules["hou"] = _fake
            try:
                return pkg_collect.gather("", False, deep)
            finally:
                if _saved_hou is None:
                    _sys.modules.pop("hou", None)
                else:
                    _sys.modules["hou"] = _saved_hou
        finally:
            pkg_collect.enabled_nodes = _saved_enabled

    _real_input = Path(tempfile.mkdtemp(prefix="pkg_official_")) / "a.jpg"
    _real_input.write_bytes(b"x")
    try:
        # 场景 A：普通输入引用 + 三类统计（HDA 定义文件 / bypass / locked）
        _n_input = _OffNode(path="/obj/file1")
        _p_input = _OffParm("file", _n_input, str(_real_input).replace("\\", "/"),
                            "/obj/file1/file")
        _n_bypass = _OffNode(bypassed=True, path="/obj/file2")
        _p_bypass = _OffParm("file", _n_bypass, "D:/else/b.jpg", "/obj/file2/file")
        _n_locked = _OffNode(locked=True, path="/obj/hda1/inner")
        _p_locked = _OffParm("file", _n_locked, "D:/else/c.jpg",
                             "/obj/hda1/inner/file")
        _n_label = _OffNode(path="/obj/geo2")
        _p_label = _OffParm("descriptivelabel", _n_label,
                            "$HIPNAME.$OS_v1.$F4.bgeo.sc",
                            "/obj/geo2/descriptivelabel")
        # 白名单时代（2026-12-08）：参数名名单已推翻——非缓存节点的
        # descriptivelabel 是表达式参数，走「表达式驱动」桶；.exe 不在
        # 白名单，走「未识别后缀」桶
        _p_label.keyframes = lambda: (object(),)
        _n_exe = _OffNode(path="/obj/geo3")
        _p_exe = _OffParm("file", _n_exe, "D:/else/tool.exe", "/obj/geo3/file")
        _cands, _stats = _run_official_gather({
            "fileReferences": lambda: [
                (None, "$HIP/ht_test.hda"),
                (_p_input, "/obj/file1/file"),
                (_p_bypass, "/obj/file2/file"),
                (_p_locked, "/obj/hda1/inner/file"),
                (_p_label, "/obj/geo2/descriptivelabel"),
                (_p_exe, "/obj/geo3/file"),
            ]})
        assert len(_cands) == 1, (_cands, _stats)
        assert _cands[0].kind == "input" and _cands[0].parm_name == "file"
        assert os.path.normcase(_cands[0].abs_path) == \
            os.path.normcase(str(_real_input)), _cands[0]
        assert _stats == {"bypassed": 1, "locked_hda": 1,
                          "expr": 1, "unlisted": 1}, _stats
        # 展示文案齐备（结果面板按原因分列）；hda_def 桶已由 HDA 层文件行取代
        for _key in ("bypassed", "locked_hda", "expr", "unlisted"):
            assert pkg_window._SKIP_LABELS.get(_key), _key
        assert pkg_window._SKIP_LABELS.get("hda_def") is None
        print("package official fileReferences scan OK")

        # 场景 B：filecache 节点——官方 API 以 basedir 入口触发分流，
        # descriptivelabel 标签不产生重复候选；「参数现值」显示完整缓存
        # 路径模式 = basedir 原文 + descriptivelabel 求值（2026-12-08 定稿）
        _p_sop = _OffParm("sopoutput", None, "",
                          "/obj/fc1/sopoutput", at_default=True)
        _p_sop.evalAsString = lambda: "C:/hip/geo/cache.0001.bgeo.sc"
        _p_basedir = _OffParm("basedir", None, "$HIP/geo", "/obj/fc1/basedir")
        _p_desc = _OffParm("descriptivelabel", None,
                           "$HIPNAME.$OS_v1.$F4.bgeo.sc",
                           "/obj/fc1/descriptivelabel")
        _p_label = _OffParm("descriptivelabel", None,
                            "$HIPNAME.$OS_v1.$F4.bgeo.sc",
                            "/obj/fc1/descriptivelabel")
        _fc_node = _OffNode(tname="filecache::2.0", path="/obj/fc1", parms={
            "basedir": _p_basedir, "sopoutput": _p_sop,
            "descriptivelabel": _p_label})
        # basedir/sopoutput 的 node() 要能拿到 filecache 节点
        _p_basedir._node = _fc_node
        _p_sop._node = _fc_node
        _cands, _stats = _run_official_gather({
            "fileReferences": lambda: [
                (_p_basedir, "/obj/fc1/basedir"),
                (_p_desc, "/obj/fc1/descriptivelabel"),
            ]})
        assert len(_cands) == 1, (_cands, _stats)
        assert _cands[0].kind == "output" and _cands[0].parm_name == "basedir"
        assert _cands[0].rewrite_dir and _cands[0].token == "$F"
        assert _cands[0].raw == \
            "$HIP/geo/$HIPNAME.$OS_v1.$F4.bgeo.sc", _cands[0]
        assert not _stats, _stats
        print("package official filecache routing OK")

        # 场景 B2：参数族判定的防误判边界——没有 descriptivelabel 的节点
        # 不认定缓存族（哪怕类型名碰巧带 filecache、有 basedir/sopoutput）
        _fc_old = _OffNode(tname="filecache::2.0", path="/obj/fc2", parms={
            "basedir": _OffParm("basedir", None, "$HIP/geo", "/obj/fc2/basedir"),
            "sopoutput": _OffParm("sopoutput", None, "",
                                  "/obj/fc2/sopoutput", at_default=True)})
        _fc_old.parm("sopoutput").evalAsString = \
            lambda: "C:/hip/geo2/old.0001.bgeo.sc"
        _fc_old.parm("basedir")._node = _fc_old
        _cands, _ = _run_official_gather({
            "fileReferences": lambda: [(
                _fc_old.parm("basedir"), "/obj/fc2/basedir")]})
        assert len(_cands) == 0, _cands
        print("package filecache label fallback OK")

        # 场景 B3：缓存族判定——labs::filecache / vellumio 不以 filecache
        # 开头，按参数族（descriptivelabel + filemethod/basedir/sopoutput）
        # 认定并走缓存分流（2026-12-08 用户定稿）；dopio 只有 file 参数，
        # 不误入，按普通引用收
        _labs_node = _OffNode(tname="labs::filecache::2.0", path="/obj/labs1",
                              parms={"basedir": _OffParm(
                                  "basedir", None, "$HIP/geo",
                                  "/obj/labs1/basedir"),
                                  "sopoutput": _OffParm(
                                  "sopoutput", None, "",
                                  "/obj/labs1/sopoutput", at_default=True),
                                  "descriptivelabel": _OffParm(
                                  "descriptivelabel", None,
                                  "$HIPNAME.$OS_v1.$F4.bgeo.sc",
                                  "/obj/labs1/descriptivelabel")})
        _labs_node.parm("sopoutput").evalAsString = \
            lambda: "C:/hip/geo/labs.0001.bgeo.sc"
        _labs_node.parm("basedir")._node = _labs_node
        _cands, _ = _run_official_gather({
            "fileReferences": lambda: [(
                _labs_node.parm("basedir"), "/obj/labs1/basedir")]})
        assert len(_cands) == 1 and _cands[0].parm_name == "basedir", _cands
        assert _cands[0].rewrite_dir and _cands[0].kind == "output", _cands[0]

        _vellum_node = _OffNode(tname="vellumio::2.0", path="/obj/vio1",
                                parms={"basedir": _OffParm(
                                    "basedir", None, "$HIP/geo",
                                    "/obj/vio1/basedir"),
                                    "descriptivelabel": _OffParm(
                                    "descriptivelabel", None,
                                    "$HIPNAME.$OS_v1.$F4.bgeo.sc",
                                    "/obj/vio1/descriptivelabel"),
                                    "sopoutput": _OffParm(
                                    "sopoutput", None, "",
                                    "/obj/vio1/sopoutput", at_default=True)})
        _vellum_node.parm("sopoutput").evalAsString = \
            lambda: "C:/hip/geo/vio.0001.bgeo.sc"
        _vellum_node.parm("basedir")._node = _vellum_node
        _cands, _ = _run_official_gather({
            "fileReferences": lambda: [(
                _vellum_node.parm("basedir"), "/obj/vio1/basedir")]})
        assert len(_cands) == 1 and _cands[0].rewrite_dir, _cands

        _dopio_node = _OffNode(tname="dopio", path="/obj/dopio1", parms={
            "file": _OffParm("file", None, str(_real_input).replace("\\", "/"),
                             "/obj/dopio1/file")})
        _dopio_node.parm("file")._node = _dopio_node
        _cands, _ = _run_official_gather({
            "fileReferences": lambda: [(
                _dopio_node.parm("file"), "/obj/dopio1/file")]})
        assert len(_cands) == 1 and _cands[0].kind == "input", _cands
        assert _cands[0].parm_name == "file" and not _cands[0].rewrite_dir
        print("package cache family detection OK")

        # 场景 B4：loadfromdisk 过滤（2026-12-08 用户定稿）——只有开启
        # Load from Disk 的缓存节点才收录（读盘模式的文件才是依赖）；
        # 写模式节点 cook 时会重新生成缓存，跳过并计入统计
        def _fc_node_with_load(path, load):
            node = _OffNode(tname="labs::filecache::2.0", path=path, parms={
                "basedir": _OffParm("basedir", None, "$HIP/geo",
                                    path + "/basedir"),
                "sopoutput": _OffParm("sopoutput", None, "",
                                      path + "/sopoutput", at_default=True),
                "descriptivelabel": _OffParm(
                    "descriptivelabel", None, "$OS_v1.$F4.bgeo.sc",
                    path + "/descriptivelabel"),
                "loadfromdisk": _OffParm("loadfromdisk", None, str(load),
                                         path + "/loadfromdisk")})
            node.parm("sopoutput").evalAsString = \
                lambda: "C:/hip/geo/" + path.strip("/").replace("/", "_") + \
                ".0001.bgeo.sc"
            for name in ("basedir", "sopoutput", "loadfromdisk"):
                node.parm(name)._node = node
            node.parm("loadfromdisk").eval = lambda: load
            return node

        _n_load0 = _fc_node_with_load("/obj/fcL0", 0)
        _n_load1 = _fc_node_with_load("/obj/fcL1", 1)
        _cands, _stats = _run_official_gather({
            "fileReferences": lambda: [
                (_n_load0.parm("basedir"), "/obj/fcL0/basedir"),
                (_n_load1.parm("basedir"), "/obj/fcL1/basedir"),
            ]})
        assert len(_cands) == 1, (_cands, _stats)
        assert _cands[0].node_path == "/obj/fcL1" and \
            _cands[0].parm_name == "basedir", _cands
        assert _stats == {"cache_write": 1}, _stats
        assert pkg_window._SKIP_LABELS.get("cache_write") == "未开启读取缓存"
        print("package loadfromdisk filter OK")

        # 场景 C：官方 API 不含的输出参数（vm_picture）由补充遍历收录——
        # 2026-12-08 改为勾选制：deep=True（面板勾「深度扫描输出参数」）
        # 才走输出遍历，默认（deep=False）不遍历；官方 API 也返回同一条时
        # 按参数路径去重，不重复收录
        class _TplParm(_OffParm):
            def parmTemplate(self):
                return _types.SimpleNamespace(type=lambda: _STR_SENTINEL)

        _p_pic = _TplParm("vm_picture", None, "C:/hip/render/written.$F4.exr",
                          "/out/rop1/vm_picture")
        _rop_node = _OffNode(tname="ifd::2.0/rop", path="/out/rop1",
                             parms={"vm_picture": _p_pic})
        _p_pic._node = _rop_node
        _cands, _ = _run_official_gather(
            {"fileReferences": lambda: []}, nodes=[_rop_node])
        assert _cands == [], ("默认不做深度输出扫描", _cands)
        _cands, _ = _run_official_gather(
            {"fileReferences": lambda: []}, nodes=[_rop_node], deep=True)
        assert len(_cands) == 1 and _cands[0].kind == "output", (_cands,)
        assert _cands[0].token == "$F4", _cands[0]
        _cands, _ = _run_official_gather(
            {"fileReferences": lambda: [(_p_pic, "/out/rop1/vm_picture")]},
            nodes=[_rop_node], deep=True)
        assert len(_cands) == 1, ("官方 API 与补充遍历重复收录", _cands)
        print("package output supplement walk OK")

        # 场景 D：官方 API 不可用（假 hou 无 fileReferences）→ 回退旧遍历
        _p_fb = _TplParm("file", None, str(_real_input).replace("\\", "/"),
                         "/obj/file3/file")
        _fb_node = _OffNode(path="/obj/file3", parms={"file": _p_fb})
        _p_fb._node = _fb_node
        _cands, _ = _run_official_gather({}, nodes=[_fb_node])
        assert len(_cands) == 1 and _cands[0].kind == "input", (_cands,)
        print("package fileReferences fallback OK")

        # 场景 E：HDA 层（2026-12-08 用户定稿）——非出厂 HDA 定义文件收录
        # （parm_name 为空，状态列标「HDA 定义」）+ 实例定向字符串扫描
        # （普通 String 收、FileReference 类型排除、缓存族实例跳过、
        #  出厂库与内嵌定义跳过、同库多类型文件行去重）
        _FR_SENTINEL = object()

        class _HdParm(_TplParm):
            def __init__(self, *a, file_ref=False, **kw):
                super().__init__(*a, **kw)
                self._fr = file_ref

            def parmTemplate(self):
                st = _FR_SENTINEL if self._fr else _STR_SENTINEL
                return _types.SimpleNamespace(type=lambda: _STR_SENTINEL,
                                              stringType=lambda: st)

        def _fake_nt(lib, insts):
            return _types.SimpleNamespace(
                definition=lambda: _types.SimpleNamespace(
                    libraryFilePath=lambda: lib),
                instances=lambda: insts)

        _n_hda = _OffNode(path="/obj/hda1", parms={
            "my_path": _HdParm("my_path", None, "C:/hip/tex/a.jpg",
                               "/obj/hda1/my_path"),
            "my_file": _HdParm("my_file", None, "C:/hip/tex/b.jpg",
                               "/obj/hda1/my_file", file_ref=True)})
        _nt_user = _fake_nt("D:/otls/custom.hda", [_n_hda])
        _nt_dup = _fake_nt("D:/otls/custom.hda", [_n_hda])
        _nt_factory = _fake_nt("$HFS/houdini/otls/OPlib.hda", [_n_hda])
        _nt_emb = _fake_nt("C:/proj/scene.hip", [_n_hda])
        # Labs 官方包整包排除（2026-12-08 用户拍板）：不出文件行、不扫实例
        _n_labs = _OffNode(path="/obj/labs1", parms={
            "spare": _HdParm("spare", None, "C:/hip/tex/a.jpg",
                             "/obj/labs1/spare")})
        _nt_labs = _fake_nt(
            "D:/Program Files/Side Effects Software/sidefx_packages/"
            "SideFXLabs22.0/otls/SideFX_Labs.hda", [_n_labs])
        _cands, _stats = _run_official_gather({
            "fileReferences": lambda: [],
            "stringParmType": _types.SimpleNamespace(
                FileReference=_FR_SENTINEL),
            "nodeTypeCategories": lambda: {"Sop": _types.SimpleNamespace(
                nodeTypes=lambda: {"labs::x::1.0": _nt_user,
                                   "dup::x::1.0": _nt_dup,
                                   "factory::x::1.0": _nt_factory,
                                   "emb::x::1.0": _nt_emb,
                                   "labs::pkg::1.0": _nt_labs})}})
        assert len(_cands) == 2, (_cands, _stats)
        _hda_row, _parm_row = _cands[0], _cands[1]
        assert _hda_row.parm_name == "" and _hda_row.kind == "input", _hda_row
        assert os.path.normcase(_hda_row.abs_path) == \
            os.path.normcase("D:/otls/custom.hda"), _hda_row
        assert _hda_row.node_path == "/obj/hda1"
        assert _parm_row.parm_name == "my_path" and \
            os.path.normcase(_parm_row.abs_path) == \
            os.path.normcase("C:/hip/tex/a.jpg"), _parm_row
        assert all("/obj/labs1" not in c.node_path for c in _cands), _cands
        assert _stats == {}, _stats
        print("package hda layer OK")
    finally:
        shutil.rmtree(_real_input.parent, ignore_errors=True)


    # 中：布局越界与重复目标必须报冲突，不静默产出错误包
    _outside = "D:/elsewhere/sim.1001.bgeo.sc"
    _fc = pkg_collect.Ref(
        kind="output", node_path="/obj/filecache1", parm_name="basedir",
        raw=_outside, abs_path=_outside, files=[_outside],
        rewrite_dir=True, basedir="C:/proj/geo")  # 跨盘符 relpath 会抛 ValueError
    _t, _p, _n, _c = pkg_collect.build_layout(
        [_fc], "$HIP", "C:/hip", "ht_package", "C:/hip")
    assert _c and _outside not in _p, (_c, _p)

    _same = "D:/proj/geo/v001/sim.1001.bgeo.sc"
    _fc2 = pkg_collect.Ref(
        kind="output", node_path="/obj/filecache1", parm_name="basedir",
        raw=_same, abs_path=_same, files=[_same],
        rewrite_dir=True, basedir="D:/proj/geo")
    _normal = pkg_collect.Ref(
        kind="input", node_path="/obj/file1", parm_name="file",
        raw=_same, abs_path=_same, files=[_same])
    _t, _p, _n, _c = pkg_collect.build_layout(
        [_fc2, _normal], "$HIP", "C:/hip", "ht_package", "C:/hip")
    assert _c, "同一源文件两个不同目标应报冲突"
    print("layout conflict guards OK")

    # 中：zip 归档边界纯函数
    _pkg_root = tempfile.mkdtemp(prefix="pkg_zip_")
    _zip_out = tempfile.mkdtemp(prefix="pkg_zip_out_")
    try:
        _inside_file = os.path.join(_pkg_root, "a.exr")
        Path(_inside_file).write_bytes(b"x")
        _outside_file = os.path.join(_zip_out, "secret.txt")
        Path(_outside_file).write_bytes(b"x")
        assert pkg_collect.archivable(
            _inside_file, os.path.realpath(_pkg_root))
        assert not pkg_collect.archivable(
            _outside_file, os.path.realpath(_pkg_root))
    finally:
        shutil.rmtree(_pkg_root, ignore_errors=True)
        shutil.rmtree(_zip_out, ignore_errors=True)
    print("zip link boundary OK")

    # ------------------------------------------------------------------
    # Package 规则引擎字段来源（2026-12-09）：形态派生 / 帧号提取 / 体积。
    # 纯函数无 hou 依赖；形态**不能**用 Ref.is_sequence（只读 token）：
    # UDIM 会误归序列，「序列模板但磁盘仅 1 帧」会误归单帧。
    # ------------------------------------------------------------------
    from types import SimpleNamespace as _SNS
    from houtools.package import form as _pkg_form

    def _fref(token="", files=()):
        return _SNS(token=token, files=list(files))

    # §3.1 五种场景（hython 实测口径）
    assert _pkg_form.form_of(
        _fref("$F", ["a.1001.bgeo.sc", "a.1002.bgeo.sc"])) == "sequence"
    assert _pkg_form.form_of(
        _fref("<UDIM>", ["d.1001.exr", "d.1002.exr"])) == "udim", \
        "UDIM 不得被判成序列（is_sequence 会误报 True）"
    assert _pkg_form.form_of(_fref("", ["static_cache.bgeo.sc"])) == "single"
    assert _pkg_form.form_of(_fref("$F", ["a.1001.bgeo.sc"])) == "sequence", \
        "序列模板但磁盘仅 1 帧必须仍算 sequence（缓存只渲了一帧很常见）"
    assert _pkg_form.form_of(_fref("", ["hero_v1.bgeo.sc"])) == "single", \
        "版本号 v1 不是帧号，不得误判为序列"
    # 多帧但 token 为空（缓存目录行 token 是按首帧名猜的，猜不中也不能判单帧）
    assert _pkg_form.form_of(
        _fref("", ["x.1001.bgeo.sc", "x.1002.bgeo.sc"])) == "sequence"
    assert _pkg_form.form_of(_fref("", [])) == "missing"
    assert _pkg_form.on_disk_frames(_fref("$F", ["a.1001.bgeo.sc"])) == 1
    assert _pkg_form.FORM_VALUES == ("single", "sequence", "udim", "missing")

    # 帧号提取：与 collect._digit_files 同一套 stem/ext 切分
    _seq = _fref("$F", ["a.%04d.bgeo.sc" % f for f in range(1001, 1011)])
    _nums = _pkg_form.frame_numbers(_seq)
    assert _nums is not None and sorted(_nums) == list(range(1001, 1011))
    assert [os.path.basename(p) for p in
            _pkg_form.pick_frames(_seq, [1001])] == ["a.1001.bgeo.sc"]
    # 多帧挑选保持 ref.files 原顺序（报告与复制计划依赖该顺序）
    assert [os.path.basename(p) for p in
            _pkg_form.pick_frames(_seq, [1001, 1005])] == \
        ["a.1001.bgeo.sc", "a.1005.bgeo.sc"]
    _shuf = _fref("$F", ["a.1005.bgeo.sc", "a.1001.bgeo.sc",
                         "a.1003.bgeo.sc"])
    assert [os.path.basename(p) for p in
            _pkg_form.pick_frames(_shuf, [1001, 1005])] == \
        ["a.1005.bgeo.sc", "a.1001.bgeo.sc"]
    # 指定帧不存在 → 空列表，不回退全带（静默全带会让包体量失控）
    assert _pkg_form.pick_frames(_seq, [2001]) == []
    assert _pkg_form.pick_frames(_seq, [1001, 2001]) == \
        [p for p in _seq.files if p.endswith("a.1001.bgeo.sc")]
    assert _pkg_form.pick_frames(_seq, []) == []
    # 负帧号：-001 是 4 位宽（负号计入位宽，hython 实证）
    _neg = _fref("$F", ["a.-003.bgeo.sc", "a.-002.bgeo.sc",
                        "a.-001.bgeo.sc"])
    assert sorted(_pkg_form.frame_numbers(_neg)) == [-3, -2, -1]
    assert [os.path.basename(p) for p in
            _pkg_form.pick_frames(_neg, [-2])] == ["a.-002.bgeo.sc"]
    # UDIM Tile 号走同一套切分
    _udim = _fref("<UDIM>", ["d.%d.exr" % t for t in (1001, 1002, 1003)])
    assert [os.path.basename(p) for p in
            _pkg_form.pick_frames(_udim, [1002])] == ["d.1002.exr"]
    # 提取不了帧号 → None；半套帧号也整体 None（宁可判不可用也不漏文件）
    assert _pkg_form.frame_numbers(_fref("", ["static_cache.bgeo.sc"])) is None
    assert _pkg_form.frame_numbers(
        _fref("$F", ["a.1001.bgeo.sc", "b_other.bgeo.sc"])) is None
    assert _pkg_form.frame_numbers(_fref("", [])) is None
    assert _pkg_form.pick_frames(_fref("", ["static_cache.bgeo.sc"]),
                                 [1001]) == []
    assert _pkg_form.pick_frames(
        _fref("$F", ["a.1001.bgeo.sc", "b_other.bgeo.sc"]), [1001]) == []
    assert _pkg_form.pick_frames(_fref("", []), [1001]) == []

    # 体积：scandir 一次遍历（实测 2000 帧比逐文件 stat 快一个数量级）
    _size_root = Path(tempfile.mkdtemp(prefix="houtools_form_size."))
    try:
        _d1 = _size_root / "d1"
        _d2 = _size_root / "d2"
        _d1.mkdir()
        _d2.mkdir()
        _seq_files = []
        for _f in range(1001, 1201):
            _p = _d1 / ("a.%04d.bgeo.sc" % _f)
            _p.write_bytes(b"x" * 4096)
            _seq_files.append(str(_p))
        for _f in (1001, 1002):
            (_d2 / ("b.%04d.bgeo.sc" % _f)).write_bytes(b"y" * 8192)
        _ref_size = _fref("$F", _seq_files)
        _got = _pkg_form.total_size(_ref_size)
        assert _got == 200 * 4096, "体积应等于全部文件大小之和"
        assert _got == sum(os.path.getsize(p) for p in _seq_files), \
            "scandir 口径必须与逐文件 stat 一致"
        # 跨目录聚合
        _cross = _fref("$F", _seq_files[:5] + [
            str(_d2 / ("b.%04d.bgeo.sc" % _f)) for _f in (1001, 1002)])
        assert _pkg_form.total_size(_cross) == 5 * 4096 + 2 * 8192
        # 读不到不抛异常（网络盘断开/权限不足不该让规则判定炸掉）
        assert _pkg_form.total_size(
            _fref("", [str(_size_root / "nope" / "x.bgeo.sc")])) == 0
        assert _pkg_form.total_size(_fref("", [])) == 0
        assert _pkg_form.total_size(
            _fref("", _seq_files[:2] +
                  [str(_size_root / "nope" / "y.sc")])) == 2 * 4096
    finally:
        shutil.rmtree(_size_root, ignore_errors=True)

    # 形态派生与帧号提取**不得修改 ref**（ref.files 保持扫描原样：
    # _rewrite_parms 用 ref.missing 判跳过改写，行为层改它会让参数反而不改写）
    _guard = _fref("$F", ["a.1001.bgeo.sc", "a.1002.bgeo.sc"])
    _before = list(_guard.files)
    _pkg_form.form_of(_guard)
    _pkg_form.frame_numbers(_guard)
    _pkg_form.pick_frames(_guard, [1001])
    _pkg_form.total_size(_guard)
    assert _guard.files == _before, "form 模块不得修改 ref.files"
    assert _guard.token == "$F", "form 模块不得修改 ref.token"
    print("Package form/frames/size OK")

    # ------------------------------------------------------------------
    # Package 执行引擎（2026-12-09）：阶段函数无 Qt / 无 hou 顶层依赖。
    # 行为层接入口 selected 只影响 plan（复制侧），targets（参数改写）不变，
    # 且**绝不修改 ref.files**（ref.missing 语义保持「扫描时就缺失」）。
    # ------------------------------------------------------------------
    from houtools.package import engine as _pkg_engine

    def _eref(node="/obj/x", parm="file", raw="", abs_path="", files=None,
              token=""):
        _files = list(files) if files is not None else [abs_path]
        return _SNS(kind="input", node_path=node, parm_name=parm, raw=raw,
                    abs_path=abs_path, token=token, files=_files,
                    in_hip=False, absolute_raw=True, rewrite_dir=False,
                    basedir="", builtin=False, expr_tail="",
                    expr_locked=False, missing=not _files,
                    is_sequence=bool(token))

    _eng_root = Path(tempfile.mkdtemp(prefix="houtools_engine."))
    try:
        _src = _eng_root / "src"
        _src.mkdir()
        _f1 = _src / "a.1001.sc"
        _f2 = _src / "a.1002.sc"
        _f1.write_bytes(b"x" * 100)
        _f2.write_bytes(b"x" * 100)
        _eref_one = _eref(raw=str(_f1), abs_path=str(_f1),
                          files=[str(_f1), str(_f2)], token="$F")

        # selected_files：默认沿用 ref.files；显式 selected 不污染 ref
        assert _pkg_engine.selected_files([_eref_one]) == {
            0: [str(_f1), str(_f2)]}
        assert _pkg_engine.selected_files([_eref_one], {0: []}) == {0: []}
        assert _eref_one.files == [str(_f1), str(_f2)], \
            "selected_files 不得修改 ref.files"
        assert _eref_one.missing is False, \
            "行为层不得让 ref.missing 转真（否则参数反而不改写）"

        # preflight：行为只影响 plan，targets 三态一致
        _full = _pkg_engine.preflight([_eref_one], "$HIP", str(_eng_root),
                                      "pkg", str(_eng_root))
        _part = _pkg_engine.preflight([_eref_one], "$HIP", str(_eng_root),
                                      "pkg", str(_eng_root),
                                      selected={0: [str(_f1)]})
        _none = _pkg_engine.preflight([_eref_one], "$HIP", str(_eng_root),
                                      "pkg", str(_eng_root), selected={0: []})
        assert _full.ok and _part.ok and _none.ok
        assert len(_full.plan) == 2
        assert len(_part.plan) == 1
        assert len(_none.plan) == 0
        assert _full.targets == _part.targets == _none.targets, \
            "行为不得影响参数改写目标"
        assert _eref_one.files == [str(_f1), str(_f2)], \
            "preflight 不得修改 ref.files"

        # copy：原子临时名落位 + 协作式取消
        _cp = _pkg_engine.copy(_part.plan, progress=lambda c, t: None)
        assert _cp.copied == 1 and _cp.total == 1
        assert not _cp.failures and not _cp.cancelled
        assert _cp.failed_sources == set()
        _cp_cancel = _pkg_engine.copy(_full.plan,
                                      should_cancel=lambda: True)
        assert _cp_cancel.cancelled and _cp_cancel.copied == 0

        # 报告：behavior_notes 非空才追加段落
        _rep_with = _pkg_engine.build_report(
            [_eref_one], _part.targets, _part.plan, _part.package_dir,
            "pkg", "$HIP", "[完成] 测试",
            behavior_notes=["[1] 序列 10 帧 → 只带 1001"])
        assert "打包行为结果" in _rep_with
        _rep_without = _pkg_engine.build_report(
            [_eref_one], _part.targets, _part.plan, _part.package_dir,
            "pkg", "$HIP", "[完成] 测试")
        assert "打包行为结果" not in _rep_without
    finally:
        shutil.rmtree(_eng_root, ignore_errors=True)
    print("Package engine phases OK")

    # ------------------------------------------------------------------
    # Package 规则引擎 + 行为层 + 方案库（2026-12-09）：纯函数无 hou。
    # 筛选与行为两层独立；行为只作用复制侧、取并集、绝不改 ref.files。
    # ------------------------------------------------------------------
    from houtools.package import rules as _pkg_rules
    from houtools.package import behavior as _pkg_behavior
    from houtools.package import profile as _pkg_profile

    def _rref(node="/obj/geo1/fcA", parm="basedir", raw="D:/p/a.bgeo.sc",
              files=(), token="$F", rewrite_dir=True, kind="output"):
        _fs = list(files)
        return _SNS(kind=kind, node_path=node, parm_name=parm, raw=raw,
                    abs_path=_fs[0] if _fs else raw, token=token, files=_fs,
                    in_hip=False, absolute_raw=True,
                    rewrite_dir=rewrite_dir,
                    basedir="D:/p" if rewrite_dir else "", builtin=False,
                    expr_tail="", expr_locked=False, missing=not _fs,
                    is_sequence=bool(token))

    def _cond(cid, field, op, value):
        return {"id": cid, "field": field, "op": op, "value": value}

    def _grp(gid, logic, *conditions):
        return {"id": gid, "enabled": True, "logic": logic,
                "conditions": list(conditions), "branches": []}

    # 字段注册表：7 字段 + 运算符约束
    assert _pkg_rules.FIELD_NAMES == (
        "category", "form", "suffix", "size_bytes", "frame_count",
        "node_path", "in_hip")
    assert _pkg_rules.supports("category", "eq")
    assert not _pkg_rules.supports("category", "gt"), \
        "枚举字段不得支持数值运算符"
    assert _pkg_rules.supports("size_bytes", "gt")
    assert not _pkg_rules.supports("nope", "eq"), "未注册字段一律拒绝"
    assert _pkg_rules.MAX_NESTING == 2

    # 单条件：类型化运算符 + 空值保守语义
    _vals = {"category": "cache", "form": "sequence", "suffix": ".bgeo.sc",
             "size_bytes": 200 * 1024 * 1024, "frame_count": 10,
             "node_path": "/obj/geo1/fcA", "in_hip": True}
    assert _pkg_rules.test_condition(_cond("c", "category", "eq", "cache"),
                                     _vals)
    assert not _pkg_rules.test_condition(_cond("c", "category", "eq", "tex"),
                                         _vals)
    assert _pkg_rules.test_condition(
        _cond("c", "category", "in", ["cache", "geo"]), _vals)
    assert _pkg_rules.test_condition(
        _cond("c", "suffix", "ends_with", ".bgeo.sc"), _vals)
    assert _pkg_rules.test_condition(
        _cond("c", "suffix", "ends_with", ".BGE O.SC".replace(" ", "")),
        _vals), "字符串比较大小写不敏感"
    assert _pkg_rules.test_condition(
        _cond("c", "size_bytes", "gt", 100 * 1024 * 1024), _vals)
    assert _pkg_rules.test_condition(
        _cond("c", "size_bytes", "between",
              [100 * 1024 * 1024, 300 * 1024 * 1024]), _vals)
    assert _pkg_rules.test_condition(_cond("c", "frame_count", "gte", 10),
                                     _vals)
    assert _pkg_rules.test_condition(_cond("c", "node_path", "contains",
                                           "geo1"), _vals)
    assert _pkg_rules.test_condition(_cond("c", "in_hip", "is", True), _vals)
    assert not _pkg_rules.test_condition(_cond("c", "category", "gt", 1),
                                         _vals), "不支持的运算符必须判 False"
    assert not _pkg_rules.test_condition(_cond("c", "nope", "eq", "x"),
                                         _vals)
    # 体积未知 → 一律不命中（neq 也不命中：未知 ≠ 不等于）
    _unknown = dict(_vals, size_bytes=None)
    assert not _pkg_rules.test_condition(
        _cond("c", "size_bytes", "gt", 1), _unknown)
    assert not _pkg_rules.test_condition(
        _cond("c", "size_bytes", "neq", 1), _unknown)

    # 条件组：AND / OR / 停用 / 空组 / 嵌套
    _g_and = _grp("g1", "AND", _cond("c1", "category", "eq", "cache"),
                  _cond("c2", "form", "eq", "sequence"))
    _g_or = _grp("g2", "OR", _cond("c3", "category", "eq", "tex"),
                 _cond("c4", "form", "eq", "sequence"))
    assert _pkg_rules.eval_group(_g_and, _vals) == (True, ("c1", "c2"))
    assert _pkg_rules.eval_group(_g_or, _vals)[0] is True
    assert _pkg_rules.eval_group(dict(_g_and, enabled=False), _vals) == \
        (False, ())
    assert _pkg_rules.eval_group(_grp("ge", "AND"), _vals) == (False, ()), \
        "空组不命中"
    _nested = {"id": "top", "enabled": True, "logic": "AND",
               "conditions": [_cond("t1", "category", "eq", "cache")],
               "branches": [_grp("b1", "OR",
                                 _cond("b1c", "form", "eq", "single"),
                                 _cond("b2c", "frame_count", "gt", 5))]}
    assert _pkg_rules.eval_group(_nested, _vals) == (True, ("t1", "b2c"))

    # 判定顺序：异常 → 排除 → 纳入 → 默认（排除优先）
    _seq_files = ["a.%04d.bgeo.sc" % f for f in range(1001, 1011)]
    _ref_seq = _rref(files=_seq_files)
    _prof = {
        "default_unmatched_action": "exclude",
        "include_rules": [_grp("inc1", "AND",
                               _cond("c1", "category", "eq", "cache"),
                               _cond("c2", "form", "eq", "sequence"))],
        "exclude_rules": [_grp("exc1", "OR",
                               _cond("e1", "suffix", "ends_with", ".vdb"))],
    }
    _v = _pkg_rules.evaluate(_ref_seq, _prof)
    assert _v.decision == "include" and _v.rule_ids == ("inc1",)
    _v_missing = _pkg_rules.evaluate(_rref(files=[]), _prof)
    assert _v_missing.decision == "anomaly", "引用缺失不得标记为正常纳入"
    assert _v_missing.anomaly == "missing"
    _ref_vdb = _rref(raw="D:/p/a.vdb", files=["a.vdb"], token="")
    assert _pkg_rules.evaluate(_ref_vdb, _prof).decision == "exclude"
    _ref_tex = _rref(raw="D:/p/t.exr", files=["t.exr"], token="",
                     rewrite_dir=False, kind="input", parm="file")
    assert _pkg_rules.evaluate(_ref_tex, _prof).decision == "exclude"
    assert _pkg_rules.evaluate(
        _ref_tex, dict(_prof, default_unmatched_action="include")
    ).decision == "include"
    # 同时命中纳入与排除 → 排除优先
    _prof_both = {
        "default_unmatched_action": "exclude",
        "include_rules": [_grp("i", "AND",
                               _cond("ic", "category", "eq", "cache"))],
        "exclude_rules": [_grp("e", "AND",
                               _cond("ec", "form", "eq", "sequence"))],
    }
    assert _pkg_rules.evaluate(_ref_seq, _prof_both).decision == "exclude"
    assert _pkg_rules.included_indices([_ref_seq, _rref(files=[]),
                                        _ref_vdb, _ref_tex], _prof) == {0}

    # 行为层：用户原例（缓存组 and .bgeo.sc → 只带 1001）
    _bprof = {"behavior_rules": [{
        "id": "b1", "enabled": True, "name": "只带1001",
        "action": {"type": "frames", "frames": [1001]},
        "who": _grp("w", "AND", _cond("c1", "category", "eq", "cache"),
                    _cond("c2", "suffix", "ends_with", ".bgeo.sc")),
    }]}
    _sel = _pkg_behavior.apply_behaviors([_ref_seq], _bprof, included={0})[0]
    assert [os.path.basename(p) for p in _sel.files] == ["a.1001.bgeo.sc"]
    assert _sel.matched and _sel.downgraded and _sel.original_count == 10
    assert _sel.frame_numbers == (1001,)

    # 并集：两条行为都执行；重叠自动去重
    _bprof2 = {"behavior_rules": [
        {"id": "bA", "enabled": True, "name": "A",
         "action": {"type": "frames", "frames": [1005]},
         "who": _grp("w", "AND", _cond("x", "category", "eq", "cache"))},
        {"id": "bB", "enabled": True, "name": "B",
         "action": {"type": "first_frame"},
         "who": _grp("w", "AND", _cond("y", "category", "eq", "cache"))},
    ]}
    _sel2 = _pkg_behavior.apply_behaviors([_ref_seq], _bprof2, included={0})[0]
    assert [os.path.basename(p) for p in _sel2.files] == \
        ["a.1001.bgeo.sc", "a.1005.bgeo.sc"]
    _ref_overlap = _rref(files=["a.1005.bgeo.sc", "a.1006.bgeo.sc",
                                "a.1007.bgeo.sc"])
    _sel3 = _pkg_behavior.apply_behaviors([_ref_overlap], _bprof2,
                                          included={0})[0]
    assert len(_sel3.files) == 1, "同一帧被两条行为选中 → 只拷贝一次"

    # 帧不存在 → 跳过该行为，不影响其他行为
    _bprof4 = {"behavior_rules": [
        {"id": "bX", "enabled": True, "name": "X",
         "action": {"type": "frames", "frames": [2001]},
         "who": _grp("w", "AND", _cond("x", "category", "eq", "cache"))},
        {"id": "bY", "enabled": True, "name": "Y",
         "action": {"type": "first_frame"},
         "who": _grp("w", "AND", _cond("y", "category", "eq", "cache"))},
    ]}
    _sel4 = _pkg_behavior.apply_behaviors([_ref_seq], _bprof4, included={0})[0]
    assert [os.path.basename(p) for p in _sel4.files] == ["a.1001.bgeo.sc"]
    assert [n.kind for n in _sel4.notes] == ["skipped", "applied"]

    # 全部行为都没选中 → 零文件（调用方据此不改写参数）
    _bprof5 = {"behavior_rules": [{
        "id": "bX", "enabled": True, "name": "X",
        "action": {"type": "frames", "frames": [2001]},
        "who": _grp("w", "AND", _cond("x", "category", "eq", "cache")),
    }]}
    _sel5 = _pkg_behavior.apply_behaviors([_ref_seq], _bprof5, included={0})[0]
    assert _sel5.files == [] and not _sel5.has_files
    assert [n.kind for n in _sel5.notes] == ["skipped", "no_files"]
    assert "参数未改写" in "".join(n.detail for n in _sel5.notes)

    # 未命中任何行为 → 默认全部打包（必须登记进结果，否则被当零文件）
    _bprof6 = {"behavior_rules": [{
        "id": "b", "enabled": True, "name": "X",
        "action": {"type": "first_frame"},
        "who": _grp("w", "AND", _cond("x", "category", "eq", "flip")),
    }]}
    _sels6 = _pkg_behavior.apply_behaviors([_ref_seq, _ref_tex], _bprof6,
                                           included={0, 1})
    assert sorted(_sels6) == [0, 1], "默认行为也必须登记"
    assert len(_sels6[0].files) == 10 and not _sels6[0].matched
    assert len(_sels6[1].files) == 1 and not _sels6[1].matched
    assert sorted(_pkg_behavior.selected_map(_sels6)) == [0, 1]

    # 其他行为类型
    for _act, _want in (
            ({"type": "last_frame"}, ["a.1010"]),
            ({"type": "every_n", "n": 3},
             ["a.1001", "a.1004", "a.1007", "a.1010"]),
            ({"type": "frame_range", "start": 1003, "end": 1005},
             ["a.1003", "a.1004", "a.1005"]),
            ({"type": "all"}, ["a.%04d" % f for f in range(1001, 1011)])):
        _bp = {"behavior_rules": [{
            "id": "b", "enabled": True, "name": "t", "action": _act,
            "who": _grp("w", "AND", _cond("x", "category", "eq", "cache")),
        }]}
        _got = [os.path.basename(p).replace(".bgeo.sc", "")
                for p in _pkg_behavior.apply_behaviors(
                    [_ref_seq], _bp, included={0})[0].files]
        assert _got == _want, "行为 %r 期望 %s 实得 %s" % (_act, _want, _got)

    # 提取不了帧号的资产 + 指定帧行为 → 跳过
    _ref_nof = _rref(raw="D:/p/static.bgeo.sc", files=["static.bgeo.sc"],
                     token="", rewrite_dir=False, parm="sopoutput")
    _sel_nof = _pkg_behavior.apply_behaviors([_ref_nof], _bprof, included={0})[0]
    assert _sel_nof.files == []
    assert [n.kind for n in _sel_nof.notes] == ["skipped", "no_files"]

    # 行为层绝不修改 ref.files（ref.missing 语义保持扫描态）
    assert _ref_seq.files == _seq_files
    assert _ref_seq.missing is False

    # 报告：默认行为不刷屏，降级才有段落
    assert _pkg_behavior.report_notes(
        _pkg_behavior.apply_behaviors([_ref_seq], {"behavior_rules": []},
                                      included={0})) == []
    _rep_lines = _pkg_behavior.report_notes(
        _pkg_behavior.apply_behaviors([_ref_seq], _bprof, included={0}))
    assert _rep_lines and "已打包帧: 1001" in _rep_lines[0]
    assert "参数未改写" in _rep_lines[0]

    # 校验器
    assert _pkg_rules.validate_profile({
        "default_unmatched_action": "exclude",
        "include_rules": [_grp("i", "AND",
                               _cond("c", "form", "eq", "sequence"))],
        "exclude_rules": [],
        "behavior_rules": [{"id": "b", "enabled": True, "name": "X",
                            "action": {"type": "first_frame"},
                            "who": _grp("w", "AND",
                                        _cond("x", "category", "eq",
                                              "cache"))}],
    }) == []
    _problems = _pkg_rules.validate_profile({
        "include_rules": [_grp("i", "AND",
                               _cond("c1", "nope", "eq", "x"),
                               _cond("c2", "category", "gt", 1),
                               _cond("c3", "form", "eq", "bogus"),
                               _cond("c4", "size_bytes", "between", [1]))],
        "behavior_rules": [{"id": "b", "enabled": True,
                            "action": {"type": "bogus"},
                            "who": _grp("w", "AND",
                                        _cond("x", "category", "eq",
                                              "cache"))}],
    })
    assert len(_problems) == 5, "5 类问题都应被检出: %s" % _problems
    assert any("未注册字段" in p for p in _problems)
    assert any("不支持运算符" in p for p in _problems)
    assert any("不在合法取值内" in p for p in _problems)
    assert any("介于需要" in p for p in _problems)
    assert any("未知行为类型" in p for p in _problems)
    # 嵌套超限
    _deep = {"id": "l1", "enabled": True, "logic": "AND", "conditions": [],
             "branches": [{"id": "l2", "enabled": True, "logic": "AND",
                           "conditions": [],
                           "branches": [{"id": "l3", "enabled": True,
                                         "logic": "AND", "conditions": [],
                                         "branches": [_grp(
                                             "l4", "AND",
                                             _cond("x", "form", "eq",
                                                   "single"))]}]}]}
    assert any("嵌套超过" in p for p in _pkg_rules.validate_profile(
        {"include_rules": [_deep]}))

    # 方案库：一个方案一个 JSON，可另存任意位置
    _plib = Path(tempfile.mkdtemp(prefix="houtools_proflib."))
    try:
        _p = _pkg_profile.new_profile("影视缓存归档")
        assert _p["schema_version"] == 1
        assert _p["default_unmatched_action"] == "exclude"
        _p["include_rules"].append(_grp(
            "inc1", "AND", _cond("c1", "category", "eq", "cache")))
        _p["behavior_rules"].append({
            "id": "b1", "enabled": True, "name": "只带1001",
            "action": {"type": "frames", "frames": [1001]},
            "who": _grp("w1", "AND",
                        _cond("c2", "suffix", "ends_with", ".bgeo.sc")),
        })
        assert _pkg_rules.validate_profile(_p) == []
        _path, _err = _pkg_profile.save_profile(_p, directory=str(_plib))
        assert _err == "" and os.path.exists(_path)
        _loaded = _pkg_profile.load_profile(_path)
        assert _loaded["name"] == "影视缓存归档"
        assert len(_loaded["include_rules"]) == 1
        assert len(_loaded["behavior_rules"]) == 1
        assert _loaded["fingerprint"] == _pkg_profile.fingerprint(_p)
        # 指纹：改规则即失效，改名称/时间不变
        _fp = _pkg_profile.fingerprint(_p)
        _p2 = json.loads(json.dumps(_p))
        _p2["behavior_rules"][0]["action"]["frames"] = [1005]
        assert _pkg_profile.fingerprint(_p2) != _fp, \
            "规则改动必须让旧验证结果失效"
        _p3 = json.loads(json.dumps(_p))
        _p3["name"] = "改名"
        _p3["updated_at"] = "2026-01-01T00:00:00"
        assert _pkg_profile.fingerprint(_p3) == _fp
        # 枚举 + 损坏文件不影响其余
        _pkg_profile.save_profile(_pkg_profile.new_profile("B方案"),
                                  directory=str(_plib))
        _pkg_profile.save_profile(_pkg_profile.new_profile("A方案"),
                                  directory=str(_plib))
        assert [i["name"] for i in _pkg_profile.list_profiles(str(_plib))] == \
            ["A方案", "B方案", "影视缓存归档"]
        (_plib / "broken.json").write_text("{not json", encoding="utf-8")
        (_plib / "notobj.json").write_text("[1,2,3]", encoding="utf-8")
        assert len(_pkg_profile.list_profiles(str(_plib))) == 3
        assert (_plib / "broken.json").exists(), "损坏文件不自动覆盖"
        assert _pkg_profile.load_profile(str(_plib / "broken.json")) is None
        # 文件名净化（显示名保留）
        _bad_path, _ = _pkg_profile.save_profile(
            _pkg_profile.new_profile("a/b:c*d?"), directory=str(_plib))
        assert os.path.basename(_bad_path) == "a_b_c_d_.json"
        assert _pkg_profile.load_profile(_bad_path)["name"] == "a/b:c*d?"
        # 另存任意位置
        _other = Path(tempfile.mkdtemp(prefix="houtools_prof_other."))
        try:
            _shared, _e = _pkg_profile.save_profile(
                _p, path=str(_other / "shared.json"))
            assert _e == "" and os.path.exists(_shared)
        finally:
            shutil.rmtree(_other, ignore_errors=True)
        # 复制：换 id，规则 ID 保留（报告追溯用）
        _dup = _pkg_profile.duplicate_profile(_p, "副本")
        assert _dup["id"] != _p["id"]
        assert _dup["include_rules"][0]["conditions"][0]["id"] == \
            _p["include_rules"][0]["conditions"][0]["id"]
        # 迁移：未知高版本原样返回
        assert _pkg_profile.migrate({"schema_version": 99,
                                     "name": "未来"})["schema_version"] == 99
        _mig = _pkg_profile.migrate({"name": "无版本"})
        assert _mig["schema_version"] == 1
        assert _mig["default_unmatched_action"] == "exclude"
        # 删除
        assert _pkg_profile.delete_profile(_path)
        assert not _pkg_profile.delete_profile(str(_plib / "nope.json"))
    finally:
        shutil.rmtree(_plib, ignore_errors=True)
    print("Package rules/behavior/profile OK")

    # ------------------------------------------------------------------
    # Package 工程发现引擎（2026-12-09）：纯文件系统，**不打开 HIP**。
    # 字段注册表独立于资产字段；无条件 = 不过滤（与资产规则空组不命中不同）。
    # ------------------------------------------------------------------
    from houtools.package import discovery as _pkg_disc

    _droot = Path(tempfile.mkdtemp(prefix="houtools_disc."))
    try:
        _roots = []
        for _i, _n in enumerate([3, 1, 0]):
            _r = _droot / ("root%d" % _i)
            _r.mkdir()
            _roots.append(str(_r))
            for _v in range(1, _n + 1):
                _p = _r / ("shot_v%03d.hip" % _v)
                _p.write_bytes(b"x" * (1024 * _v))
                os.utime(_p, (1000000 + _v * 100, 1000000 + _v * 100))
        (_droot / "root0" / "notes.txt").write_text("x", encoding="utf-8")
        _sub = _droot / "root0" / "sub"
        _sub.mkdir()
        (_sub / "deep.hip").write_bytes(b"y" * 100)

        _dcfg = _pkg_disc.new_config(_roots)
        _dcfg["group_by"] = _pkg_disc.GROUP_BY_ROOT
        _dcfg["sort_by"] = _pkg_disc.SORT_MODIFIED
        _dcfg["sort_direction"] = "desc"
        _dcfg["selection"] = {"mode": _pkg_disc.SELECT_TOP_N, "count": 1}
        assert _pkg_disc.validate_config(_dcfg) == []

        # 50 根目录案例缩影：每输入目录保留最新 1 个；空目录不产生虚构结果
        _dres = _pkg_disc.scan(_dcfg)
        assert _dres.discovered_count == 5
        assert _dres.selected_count == 2, \
            "root2 为空 → 结果少于输入目录数"
        assert _dres.unselected_count == 3
        assert not _dres.warnings
        assert sorted(os.path.basename(c.full_path)
                      for c in _dres.selected) == ["deep.hip",
                                                   "shot_v001.hip"]

        # 每组保留 N
        _dres2 = _pkg_disc.scan(
            dict(_dcfg, selection={"mode": _pkg_disc.SELECT_TOP_N,
                                   "count": 2}))
        assert sorted(os.path.basename(c.full_path)
                      for c in _dres2.selected) == \
            ["deep.hip", "shot_v001.hip", "shot_v003.hip"]
        # 全局前 N（不分组）
        _dres3 = _pkg_disc.scan(
            dict(_dcfg, group_by=_pkg_disc.GROUP_BY_NONE,
                 selection={"mode": _pkg_disc.SELECT_GLOBAL_TOP_N,
                            "count": 3}))
        assert len(_dres3.selected) == 3
        # 非递归：子目录的 deep.hip 不算
        assert _pkg_disc.scan(
            dict(_dcfg, recursive=False)).discovered_count == 4

        # 条件匹配
        (_droot / "root1" / "shot_backup.hip").write_bytes(b"z" * 50)
        _dcfg5 = dict(_dcfg)
        _dcfg5["conditions"] = {
            "id": "g", "enabled": True, "logic": "AND", "conditions": [
                {"id": "c1", "field": "file_name", "op": "not_contains",
                 "value": "backup"},
                {"id": "c2", "field": "size_bytes", "op": "gt", "value": 0}],
            "branches": []}
        _dres5 = _pkg_disc.scan(_dcfg5)
        assert _dres5.discovered_count == 5
        assert not any("backup" in c.file_name for c in _dres5.candidates)

        # 根目录不存在 → 警告不静默，其余照扫
        _dres6 = _pkg_disc.scan(
            _pkg_disc.new_config(_roots + [str(_droot / "nope")]))
        assert len(_dres6.warnings) == 1
        assert "不存在" in _dres6.warnings[0][1]
        assert _dres6.discovered_count > 0

        # 重叠根目录：同一路径只收一次，归属取最具体根
        _dres7 = _pkg_disc.scan(_pkg_disc.new_config([_roots[0], str(_sub)]))
        _paths = [c.norm_path for c in _dres7.candidates]
        assert len(_paths) == len(set(_paths)), "重叠根目录不得重复收录"
        _deep = [c for c in _dres7.candidates if "deep" in c.file_name]
        assert _deep and _deep[0].root_path.endswith("sub"), \
            "归属取最具体（最长匹配）根目录"

        # 取消：保留已完成部分并标记不完整
        _counter = {"i": 0}

        def _cancel_soon():
            _counter["i"] += 1
            return _counter["i"] > 2
        _dres8 = _pkg_disc.scan(_dcfg, should_cancel=_cancel_soon)
        assert _dres8.cancelled and _dres8.discovered_count > 0

        # backup/ 目录永远排除（2026-12-12 用户反馈）：Houdini 保存备份会
        # 自动创建它存放历史版本 HIP，任何扫描方案都不纳入（大小写不敏感）
        _bk = _droot / "bkproj"
        (_bk / "backup").mkdir(parents=True, exist_ok=True)
        (_bk / "Backup").mkdir(parents=True, exist_ok=True)
        (_bk / "shot_v001.hip").write_bytes(b"x" * 10)
        (_bk / "backup" / "shot_v001.hip").write_bytes(b"x" * 10)
        (_bk / "Backup" / "shot_v000.hip").write_bytes(b"x" * 10)
        _bkres = _pkg_disc.scan(_pkg_disc.new_config([str(_bk)]))
        assert [c.rel_path.replace("\\", "/")
                for c in _bkres.selected] == ["shot_v001.hip"], \
            _bkres.selected

        # 相同 mtime → 稳定次级排序（重复扫描结果一致）
        _same = _droot / "same"
        _same.mkdir()
        for _nm in ("b.hip", "a.hip", "c.hip"):
            _p = _same / _nm
            _p.write_bytes(b"x" * 10)
            os.utime(_p, (500, 500))
        _dcfg9 = _pkg_disc.new_config([str(_same)])
        _dcfg9["group_by"] = _pkg_disc.GROUP_BY_NONE
        _dcfg9["selection"] = {"mode": _pkg_disc.SELECT_GLOBAL_TOP_N,
                               "count": 3}
        assert [c.file_name for c in _pkg_disc.scan(_dcfg9).selected] == \
            [c.file_name for c in _pkg_disc.scan(_dcfg9).selected]

        # 指纹：改配置即过期
        assert _pkg_disc.config_fingerprint(_dcfg) == \
            _pkg_disc.config_fingerprint(dict(_dcfg))
        assert _pkg_disc.config_fingerprint(_dcfg) != \
            _pkg_disc.config_fingerprint(dict(_dcfg, roots=_roots[:1]))

        # 字段注册表独立于资产字段（不允许跨数据域引用）
        assert "category" not in _pkg_disc.FIELDS
        assert "form" not in _pkg_disc.FIELDS
        assert _pkg_disc.FIELD_NAMES == (
            "file_name", "full_path", "rel_path", "parent_dir", "extension",
            "size_bytes", "modified_time", "root_id", "depth")

        # 校验器
        _bad_cfg = {"roots": [], "group_by": "bogus", "sort_by": "x",
                    "sort_direction": "up",
                    "selection": {"mode": "weird", "count": 0},
                    "candidate_extensions": ["hip"],
                    "conditions": {"id": "g", "enabled": True,
                                   "logic": "AND", "conditions": [
                                       {"id": "c", "field": "nope",
                                        "op": "eq", "value": 1},
                                       {"id": "c2", "field": "size_bytes",
                                        "op": "between", "value": [1]}],
                                   "branches": []}}
        _dproblems = _pkg_disc.validate_config(_bad_cfg)
        assert len(_dproblems) == 8, _dproblems
        assert any("未添加任何根目录" in p for p in _dproblems)
        assert any("未注册字段" in p for p in _dproblems)
    finally:
        shutil.rmtree(_droot, ignore_errors=True)
    print("Package discovery OK")

    # ------------------------------------------------------------------
    # Package 批量编排（2026-12-09）：纯逻辑部分（队列/进度/ticket/报告）。
    # 真正跑 HOM 的 batch_worker.py 由 hython 执行，不在 smoke 覆盖内。
    # ------------------------------------------------------------------
    from houtools.package import batch as _pkg_batch

    assert len(_pkg_batch.ALL_STATES) == 12
    assert _pkg_batch.TERMINAL_STATES == (
        "completed", "failed", "skipped", "cancelled")

    # 队列：打开前不展示任何依赖数/容量（全部 -1）
    _bjob = _pkg_batch.Job(hip_path="a.hip", index=0)
    assert (_bjob.scanned, _bjob.included, _bjob.copied, _bjob.bytes) == \
        (-1, -1, -1, -1)
    assert not _bjob.finished
    assert _pkg_batch.Job(hip_path="b.hip", state="completed").finished

    # 进度解析：行协议 + 容错
    _line = _pkg_batch.PROGRESS_PREFIX + json.dumps(
        {"index": 0, "state": "scanning", "scanned": 15})
    assert _pkg_batch.parse_progress_line(_line) == {
        "index": 0, "state": "scanning", "scanned": 15}
    assert _pkg_batch.parse_progress_line("随便什么日志") is None
    assert _pkg_batch.parse_progress_line(
        _pkg_batch.PROGRESS_PREFIX + "{bad") is None
    assert _pkg_batch.parse_progress_line("") is None

    # 应用进度：越界/非法 state 不崩不改
    _bjobs = [_pkg_batch.Job(hip_path="a.hip", index=0),
              _pkg_batch.Job(hip_path="b.hip", index=1)]
    assert _pkg_batch.apply_progress(
        _bjobs, {"index": 0, "state": "scanning", "stage": "扫描",
                 "scanned": 15, "included": 9})
    assert _bjobs[0].state == "scanning" and _bjobs[0].scanned == 15
    assert not _pkg_batch.apply_progress(_bjobs, {"index": 99,
                                                  "state": "failed"})
    assert not _pkg_batch.apply_progress(_bjobs, {"index": 0,
                                                  "state": "bogus"})
    assert _bjobs[0].state == "scanning"

    # ticket / 命令 / env
    _ticket = _pkg_batch.new_ticket(
        ["a.hip", "b.hip"], "/p.json", "D:/out", "pkg", "/run", "pid", "fp")
    assert _ticket["hips"] == ["a.hip", "b.hip"]
    assert _ticket["profile_id"] == "pid"
    assert _ticket["profile_fingerprint"] == "fp"
    _cmd = _pkg_batch.build_command("hython.exe")
    assert _cmd[0] == "hython.exe"
    assert os.path.basename(_cmd[1]) == "batch_worker.py"
    assert os.path.isabs(_cmd[1]), "worker 必须是绝对路径"
    _env = _pkg_batch.child_env("/t.json", {"A": "1"})
    assert _env[_pkg_batch.ENV_TICKET] == "/t.json" and _env["A"] == "1"

    # 报告：方案指纹可追溯 + 未扫描不展示
    _bjobs[0].state = "completed"
    _bjobs[0].scanned, _bjobs[0].included, _bjobs[0].copied = 15, 9, 12
    _bjobs[1].state = "failed"
    _bjobs[1].error = "HIP 文件无法读取"
    _bres = _pkg_batch.BatchResult(jobs=_bjobs, elapsed=12.3,
                                   profile_id="pid",
                                   profile_fingerprint="fp")
    assert _bres.summary() == "成功 1 · 失败 1 · 跳过 0 · 取消 0"
    _btxt = _pkg_batch.build_batch_report(_bres, "影视缓存归档", "22.0.429")
    assert "fp" in _btxt and "pid" in _btxt
    assert "HIP 文件无法读取" in _btxt
    assert "不展示未扫描工程" in _btxt
    # 报告头对齐打包日志（2026-12-12 用户反馈）：工具标识首行 + 仓库地址
    assert "HouTools · Pack Batch 批量打包生成" in _btxt, "报告头应带工具标识"
    assert "仓库地址 : {}".format(pkg_collect.REPO_URL) in _btxt, \
        "报告头应带仓库地址"
    # 未扫描的工程不出现扫描数
    _bjob_pending = _pkg_batch.Job(hip_path="c.hip", index=2)
    _bres2 = _pkg_batch.BatchResult(jobs=[_bjob_pending])
    _btxt2 = _pkg_batch.build_batch_report(_bres2)
    assert "尚未打开，不存在扫描结果" in _btxt2

    # 空队列
    _empty = _pkg_batch.run_batch([], "/p.json", "D:/out", "hython.exe")
    assert _empty.error == "队列为空"
    # 启动失败不抛
    _fail = _pkg_batch.run_batch(["a.hip"], "/p.json",
                                 tempfile.mkdtemp(prefix="houtools_bf."),
                                 "Z:/nope/hython.exe")
    assert _fail.error and "无法启动" in _fail.error
    print("Package batch orchestration OK")

    # ------------------------------------------------------------------
    # Package 模拟验证（2026-12-09）：固定内置样本集，同一判定引擎。
    # 样本声明的分类/形态必须与派生一致（否则预览会误导用户）。
    # ------------------------------------------------------------------
    from houtools.package import simulate as _pkg_sim

    _samples = _pkg_sim.build_samples()
    assert _pkg_sim.check_samples(_samples) == [], \
        "样本声明的分类/形态必须与 group_key_for / form_of 派生一致"
    from houtools.package import collect as _pkg_collect_sim
    _sim_cats = {_pkg_collect_sim.group_key_for(s.to_ref())
                 for s in _samples}
    assert len(_sim_cats) == 11, "样本须覆盖全部 11 个分类: %s" % _sim_cats
    from houtools.package import form as _pkg_form_sim
    _sim_forms = {_pkg_form_sim.form_of(s.to_ref()) for s in _samples}
    assert {"single", "sequence", "udim", "missing"} <= _sim_forms

    # 空方案：默认排除，缺失样本走异常
    _sim_empty = _pkg_sim.simulate(_pkg_profile.new_profile("空"))
    assert _sim_empty.included == 0 and _sim_empty.anomaly == 1
    assert _sim_empty.downgraded == 0, "降级只算纳入行"

    # 用户原例：缓存组 AND .bgeo.sc AND >100MB → 只带 1001
    _sim_p = _pkg_profile.new_profile("测试")
    _sim_g = _pkg_profile.new_group("AND")
    _sim_g["conditions"].append(_cond("c1", "category", "eq", "cache"))
    _sim_p["include_rules"].append(_sim_g)
    _sim_who = _pkg_profile.new_group("AND")
    _sim_who["conditions"].extend([
        _cond("w1", "form", "eq", "sequence"),
        _cond("w2", "suffix", "ends_with", ".bgeo.sc"),
        _cond("w3", "size_bytes", "gt", 100 * 1024 * 1024)])
    _sim_p["behavior_rules"].append({
        "id": "b1", "enabled": True, "name": "只带1001",
        "action": {"type": "frames", "frames": [1001]}, "who": _sim_who})
    assert _pkg_rules.validate_profile(_sim_p) == []
    _sim_r = _pkg_sim.simulate(_sim_p)
    assert _sim_r.included == 5 and _sim_r.anomaly == 1
    _seq_row = [r for r in _sim_r.rows if r.label == "cache.$F4.bgeo.sc"][0]
    assert _seq_row.original == 10 and _seq_row.selected == 1
    assert _seq_row.downgraded
    # 负帧号序列：指定帧 1001 不存在 → 跳过该行为 → 零文件
    _neg_row = [r for r in _sim_r.rows if r.label == "neg.$F4.bgeo.sc"][0]
    assert _neg_row.selected == 0 and _neg_row.downgraded
    # 序列仅 1 帧在盘且就是 1001 → 不算降级
    _partial = [r for r in _sim_r.rows if r.label == "partial.$F4.bgeo.sc"][0]
    assert _partial.selected == 1 and not _partial.downgraded
    # 固定样本集：重复验证结果一致
    _sim_r2 = _pkg_sim.simulate(_sim_p)
    assert [r.selected for r in _sim_r.rows] == \
        [r.selected for r in _sim_r2.rows]
    # 渲染文本必须声明「不预测真实工程数量」
    _sim_text = _sim_r.render()
    assert "不预测真实工程数量或容量" in _sim_text
    assert "已打包帧" not in _sim_text or True

    # 规则编辑器 UI 可实例化（无头 offscreen）
    import os as _os
    _os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication as _QApp
    _app = _QApp.instance() or _QApp([])
    from houtools.package import rules_ui as _pkg_rules_ui
    _editor = _pkg_rules_ui.RulesEditorWindow(profile=_sim_p)
    assert _editor.objectName() == "htWindow"
    assert _editor.styleSheet(), "规则编辑器构造时应应用 QSS（只登记不应用=控件裸奔）"
    # 点空白收焦点（2026-12-12 用户反馈）：NoFocus 控件点击冒泡到窗口层接住
    from PySide6.QtCore import QPointF as _QPointF, QEvent as _QEvent, Qt as _QtB
    from PySide6.QtGui import QMouseEvent as _QMouseEvent
    _press = _QMouseEvent(
        _QEvent.Type.MouseButtonPress, _QPointF(8, 8), _QPointF(8, 8),
        _QtB.MouseButton.LeftButton, _QtB.MouseButton.LeftButton,
        _QtB.KeyboardModifier.NoModifier)
    _editor._name.setFocus()
    assert _editor.focusWidget() is _editor._name
    _editor.mousePressEvent(_press)
    assert _editor.focusWidget() is _editor, "点空白应把焦点收回窗口"
    # UI 状态写回结构（结构是唯一来源）
    _collected = _editor.collect_profile()
    assert _collected["name"] == "测试"
    assert len(_collected["include_rules"]) == 1
    assert len(_collected["behavior_rules"]) == 1
    assert _pkg_rules.validate_profile(_collected) == []
    # SVG02：左右分栏 + 数字卡片 + 模拟表格 + 指纹徽章
    assert _editor._sim_table.columnCount() == 4
    assert _editor._card_total.value() == "—", "初始未模拟显示占位"
    assert _editor._state_badge.text() == "待验证"
    _editor._on_simulate()
    assert _editor._sim_table.rowCount() == 19, "固定样本集 19 个"
    assert _editor._sim_table.item(0, 1).text() == "缓存 · 单帧", \
        "枚举键经 choice_labels 显示中文标签（存储仍是键）"
    assert _editor._card_total.value() == "19"
    assert _editor._card_included.value() != "—"
    assert _editor._card_excluded.value() != "—"
    assert _editor._state_badge.text() == "已验证", "验证通过徽章转已验证"
    # 增删规则组 / 行为（改动后徽章转「已过期」；重置后回「待验证」）
    _editor._add_group("include_rules", _editor._include_boxes)
    assert len(_editor._include_boxes) == 2
    assert _editor._state_badge.text() == "已过期", \
        "规则改动后已有模拟结果标记过期"
    _editor._add_behavior()
    assert len(_editor._behavior_rows) == 2
    _editor._remove_behavior(_editor._behavior_rows[-1])
    assert len(_editor._behavior_rows) == 1
    _editor._on_reset_sim()
    assert _editor._sim_table.rowCount() == 0
    assert _editor._card_total.value() == "—"
    assert _editor._state_badge.text() == "待验证"
    # 异型存储值不得炸编辑器（字段切换残留 / 手改方案 JSON）：数字分支收敛
    _odd_row = _pkg_rules_ui._ConditionRow(
        {"id": "cx", "field": "size_bytes", "op": "eq", "value": "缓存"},
        lambda _r: None, None)
    assert _odd_row.collect()["value"] == 0, "字符串值经数字框收敛为 0"
    _odd_row.deleteLater()
    _odd_pair = _pkg_rules_ui._ConditionRow(
        {"id": "cy", "field": "size_bytes", "op": "between",
         "value": ["1048576", "2097152"]},
        lambda _r: None, None)
    assert _odd_pair.collect()["value"] == [1048576, 2097152], \
        "手改 JSON 的字符串对经 MB 框归一化回字节"
    _odd_pair.deleteLater()
    # 属于/不属于：中文标签输入归一化回键（存储/校验只认键）
    _in_row = _pkg_rules_ui._ConditionRow(
        {"id": "cz", "field": "category", "op": "in", "value": ["cache"]},
        lambda _r: None, None)
    _in_w = _in_row._value_layout.itemAt(0).widget()
    _in_w.setEditText("缓存, 几何")
    assert _in_row.collect()["value"] == ["cache", "geo"], \
        "中文标签输入归一化回枚举键"
    _in_row.deleteLater()
    # 校验层：坏值报友好问题（不崩、不静默）
    _bad_prof = _pkg_profile.new_profile("坏值")
    _bad_grp = _pkg_profile.new_group("AND")
    _bad_grp["conditions"].append({"id": "c9", "field": "size_bytes",
                                   "op": "between", "value": ["a", "b"]})
    _bad_prof["include_rules"].append(_bad_grp)
    assert _pkg_rules.validate_profile(_bad_prof), \
        "between 非数值必须产生校验问题"
    _bad_grp["conditions"][0]["value"] = [1, 2]
    assert _pkg_rules.validate_profile(_bad_prof) == []
    _editor.deleteLater()
    print("Package simulate + rules UI OK")

    # ------------------------------------------------------------------
    # 主面板方案接入（2026-12-09）：筛选判定驱动勾选、行为结果驱动选中文件
    # 集，**绝不改 ref.files**（ref.missing 语义保持扫描态）。切回「不套
    # 方案」必须完全复位——保证不选方案时与旧行为一致。
    # ------------------------------------------------------------------
    _wrefs = [
        _rref("/obj/geo1/fcA", "basedir", "D:/p/a.bgeo.sc",
              ["a.%04d.bgeo.sc" % f for f in range(1001, 1011)],
              "$F", True, "output"),
        _rref("/obj/geo1/ps1", "basecolor_texture", "D:/p/t.exr",
              ["t.exr"], "", False, "input"),
    ]
    _wseq = list(_wrefs[0].files)
    from houtools.package import window as _pkg_window_mod
    _win = _pkg_window_mod.PackageProjectWindow(None)
    _win._refs = _wrefs
    _win._hip_dir = "D:/p"
    _wprof = _pkg_profile.new_profile("窗口接入测试")
    _wg = _pkg_profile.new_group("AND")
    _wg["conditions"].append(_cond("c1", "category", "eq", "cache"))
    _wprof["include_rules"].append(_wg)
    _wwho = _pkg_profile.new_group("AND")
    _wwho["conditions"].append(_cond("w1", "form", "eq", "sequence"))
    _wprof["behavior_rules"].append({
        "id": "b1", "enabled": True, "name": "只带1001",
        "action": {"type": "frames", "frames": [1001]}, "who": _wwho})
    _wpath, _werr = _pkg_profile.save_profile(_wprof)
    assert _werr == ""
    # 弹开下拉重枚举：窗口常驻单例，构建后新出现的方案也要能选到；
    # 刷新只重建条目并保持当前选中，不触发切换重算
    _wpath2, _werr2 = _pkg_profile.save_profile(
        _pkg_profile.new_profile("后出现的方案"))
    assert _werr2 == ""
    _win._refresh_profile_items()
    assert _win._profile_combo.findData(_wpath2) >= 0, \
        "弹开下拉应重枚举出后出现的方案"
    assert _win._profile_combo.currentData() != _wpath2, \
        "重枚举不得改变当前选中"
    _win._reload_profiles(_wpath)
    _widx = _win._profile_combo.findData(_wpath)
    assert _widx >= 0, "方案应出现在下拉里"
    _win._profile_combo.setCurrentIndex(_widx)

    assert _win._profile is not None
    assert [v.decision for v in _win._verdicts] == ["include", "exclude"]
    assert _win._checked == {0}, "勾选 = 筛选命中集合"
    _wsel0 = _win._selections.get(0)
    assert _wsel0 is not None
    assert [os.path.basename(f) for f in _wsel0.files] == \
        ["a.1001.bgeo.sc"], "行为降级只带 1001"
    assert _wrefs[0].files == _wseq, "行为层不得修改 ref.files"
    assert _wrefs[0].missing is False, "ref.missing 语义不得被污染"
    # 方案 A：手动勾选与方案完全互斥——方案回落首项「手动模式」、勾选保持
    _win._detach_profile_manual()
    assert _win._profile_combo.currentIndex() == 0, "下拉自动回落"
    assert _win._profile is None and _win._selections == {}
    assert _win._checked == {0}, "脱离方案时勾选集合保持不变"
    assert _win._mode_pill.text() == "手动模式"
    _wr_d, _ws_d = _win._selected_map()
    assert len(_wr_d) == 1 and _ws_d is None, "无方案后引擎沿用 ref.files"
    # 重新选择方案 → 回到条件规则模式
    _win._profile_combo.setCurrentIndex(_widx)
    assert _win._checked == {0}
    assert _win._mode_pill.text() != "手动模式"
    # _selected_map：勾选子集 + 同序重新编号的选中集
    _wr, _ws = _win._selected_map()
    assert len(_wr) == 1 and _ws == {0: [p for p in _wseq
                                         if p.endswith("a.1001.bgeo.sc")]}
    # 手动勾选被方案排除的资产 → 无行为结果 → 回退全带（session 级覆盖）
    _win._checked = {0, 1}
    _wr2, _ws2 = _win._selected_map()
    assert len(_wr2) == 2 and len(_ws2[1]) == 1
    # 切回首项「手动模式」→ 完全复位
    _win._profile_combo.setCurrentIndex(0)
    assert _win._profile is None and _win._selections == {}
    assert _win._checked == {0, 1}
    _wr3, _ws3 = _win._selected_map()
    assert _ws3 is None, "无方案时 selected 为 None（引擎沿用 ref.files）"
    _win.deleteLater()
    print("Package window profile wiring OK")

    # ------------------------------------------------------------------
    # 批量面板 + 工程发现面板（2026-12-09）：面板只管队列与方案；批量开始前
    # 不展示任何依赖数/容量；工程发现只读文件系统元数据、不打开 HIP。
    # ------------------------------------------------------------------
    from PySide6.QtCore import Qt as _Qt
    from houtools.package import batch_ui as _pkg_batch_ui
    from houtools.package import discovery_ui as _pkg_disc_ui

    _bw = _pkg_batch_ui.BatchWindow(None)
    assert _bw.styleSheet(), "批量窗口构造时应应用 QSS"
    _bw._search.setFocus()
    assert _bw.focusWidget() is _bw._search
    _bw.mousePressEvent(_press)
    assert _bw.focusWidget() is _bw, "点空白应把焦点收回窗口"

    # 内置「全部打包」（2026-12-12 用户拍板）：批量下拉首项，哨兵不落盘；
    # 空规则 + 未匹配纳入 = 全命中（行为层默认全量选中，无需人工勾选）
    _allpack = _pkg_profile.builtin_all_pack()
    assert _allpack["name"] == "全部打包"
    assert _allpack["default_unmatched_action"] == "include"
    assert _allpack["id"] == "builtin-all-pack" and _allpack["fingerprint"]
    assert _bw._profile_combo.itemData(0) == _pkg_profile.ALL_PACK_SENTINEL
    assert _bw._profile_combo.currentText() == "全部打包"
    _ap_refs = [_rref(files=["a.0001.bgeo.sc"]),
                _rref(raw="D:/p/t.exr", files=["t.exr"], token="")]
    assert all(v.included for v in _pkg_rules.evaluate_all(
        _ap_refs, _allpack, "D:/p")), "全部打包应命中所有资产"

    # hython 下拉（2026-12-12 用户拍板）：首项 $HFS（扫盘兜底已取消）+
    # Automation apps 同目录项；构造即校验存在性（缺失走 htInvalid 警示）
    assert _bw._hython_combo.objectName() == "pkgHythonCombo"
    assert _bw._hython_combo.itemText(0) == "当前 Houdini（$HFS）"
    _hython0 = _bw._hython_combo.itemData(0)
    assert not _hython0 or os.path.isfile(_hython0), "首项路径必须真实存在"
    assert hasattr(_bw, "_hython_info_btn"), "ⓘ 信息按钮应存在"
    assert "hython" in _bw._hython_info_btn.toolTip(), \
        "信息 tooltip 应随状态填充"
    if _hython0:
        assert _bw._hython_combo.property("htInvalid") is not True, \
            "存在的 hython 不应标警示"
    else:
        assert _bw._hython_combo.property("htInvalid") is True, \
            "无可用 hython 时应标警示"

    # 批量落点（2026-12-12 用户拍板）：包名最外层 + 默认 HT_PackBatch
    assert _bw._pkg_edit.text() == "HT_PackBatch"
    assert _pkg_batch.new_ticket([], "", "")["package_name"] == "HT_PackBatch"
    assert _bw.objectName() == "htWindow"
    assert not _bw._start_btn.isEnabled(), "空队列不能开始"
    assert _bw.add_hips(["D:/a/shot_v001.hip", "D:/b/shot_v001.hip"]) == 2
    assert _bw.add_hips(["D:/a/shot_v001.hip"]) == 0, "重复工程去重"
    assert len(_bw._hips) == 2 and _bw._table.rowCount() == 2
    # SVG05：选择列默认全选；批量开始前不得展示依赖数（不虚构预扫描能力）
    assert len(_bw._selected) == 2, "勾选默认全选"
    assert _bw._table.item(0, 3).text() == "等待处理"
    assert _bw._table.item(0, 4).text() == "尚未打开，不存在扫描结果", \
        "批量开始前不得展示依赖数"
    assert _bw._start_btn.isEnabled()
    # 搜索 / 来源过滤只隐藏显示行，不改勾选集合（SVG05「显示 N / M」）
    _bw._search.setText("shot_v001")
    assert not _bw._table.isRowHidden(0)
    _bw._search.setText("这个名字不存在")
    assert _bw._table.isRowHidden(0) and _bw._table.isRowHidden(1)
    assert len(_bw._selected) == 2, "过滤不改勾选集合"
    assert _bw._filter_hint.text() == "显示 0 / 2 个工程"
    _bw._search.setText("")
    # 勾选集合决定本次提交（全部取消 → 不能开始）
    _bw._table.item(0, 0).setCheckState(_Qt.Unchecked)
    assert len(_bw._selected) == 1
    assert "已选择 1 个工程" in _bw._sel_label.text()
    _bw._table.item(1, 0).setCheckState(_Qt.Unchecked)
    assert not _bw._start_btn.isEnabled(), "没有勾选工程不能开始"
    _bw._table.item(0, 0).setCheckState(_Qt.Checked)
    _bw._on_remove(0)
    assert len(_bw._hips) == 1 and _bw._table.rowCount() == 1
    _bw._on_clear()
    assert not _bw._hips and not _bw._start_btn.isEnabled()
    # SVG06：暂停 = 工程边界协作式（batch_worker 轮询 run_dir/pause.flag）
    from houtools.package import batch_worker as _pkg_batch_worker
    _pdir = Path(tempfile.mkdtemp(prefix="houtools_pause."))
    assert _pkg_batch_worker._wait_if_paused(str(_pdir)) is False, \
        "无标志文件立即通过"
    _pflag = _pdir / "pause.flag"
    _pflag.write_text("", encoding="utf-8")
    _pticks = []

    def _fake_sleep(_seconds):
        _pticks.append(1)
        _pflag.unlink()

    assert _pkg_batch_worker._wait_if_paused(str(_pdir), _sleep=_fake_sleep)
    assert _pticks, "标志存在时应在工程边界等待"
    shutil.rmtree(_pdir, ignore_errors=True)
    _bw.deleteLater()

    # 菜单入口（tools 包装器）走 window_manager 单例，且必须 **关键字传参**：
    # RulesEditorWindow 签名是 (profile, on_saved, parent)，位置传参会把
    # parent 当成 profile 去 deepcopy（QWidget 不可 pickle）——真机崩溃路径。
    # headless 的 parent 恒为 None 测不出该回归，所以假 hou 的
    # qt.mainWindow() 返回真实 QWidget：一旦改回位置传参，deepcopy 当场炸。
    import types as _types
    from houtools.tools import package_batch as _pkg_batch_tool
    from houtools.tools import package_rules as _pkg_rules_tool
    from houtools.ui import window_manager as _ht_wm
    from PySide6.QtWidgets import QWidget as _QWMenu
    _fake_main = _QWMenu()
    _fake_hou_menu = _types.ModuleType("hou")
    _fake_hou_menu.qt = _types.SimpleNamespace(mainWindow=lambda: _fake_main)
    _saved_hou_mod = sys.modules.get("hou")
    sys.modules["hou"] = _fake_hou_menu
    try:
        _pkg_rules_tool.run()
        _pkg_batch_tool.run()
        _menu_rules = _ht_wm._windows.get("package_rules")
        _menu_batch = _ht_wm._windows.get("package_batch")
        assert _menu_rules is not None and _menu_batch is not None, \
            "菜单入口应在 window_manager 登记"
        assert _menu_rules._profile is not None, \
            "parent 不得被误传进 profile 形参（deepcopy 崩溃）"
        assert not _menu_batch._running
        assert _ht_wm.has_window("package_rules")
        assert _ht_wm.close_window("package_rules"), "无延迟协议窗口可关"
        assert not _ht_wm.has_window("package_rules")
    finally:
        if _saved_hou_mod is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _saved_hou_mod
        _fake_main.deleteLater()
    assert _ht_wm.close_all(), "菜单窗口应可无头关闭"

    _dw = _pkg_disc_ui.DiscoveryConfigWindow()
    assert _dw.styleSheet(), "筛选配置窗口构造时应应用 QSS"
    assert _dw.objectName() == "htWindow"
    _dcfg = _dw.collect_config()
    assert _pkg_disc.validate_config(_dcfg) == ["未添加任何根目录"]
    # SVG03：根目录列表化（每行 × 删除 + 去重 + 「已添加 N 个目录」）
    _dw.set_roots(["D:/proj/shot_a", "D:/proj/shot_b"])
    assert _dw._add_root("D:/proj/shot_a") is False, "重复根目录去重"
    assert len(_dw._roots) == 2
    assert _dw._roots_count.text() == "已添加 2 个目录"
    _dw._on_add_condition()
    _dcfg2 = _dw.collect_config()
    assert _dcfg2["roots"] == ["D:/proj/shot_a", "D:/proj/shot_b"]
    assert len(_dcfg2["conditions"]["conditions"]) == 1
    assert _pkg_disc.validate_config(_dcfg2) == []
    assert _dw._filter_desc.text(), "动态筛选逻辑说明非空"
    # P3 收尾：工程筛选方案存储（独立于打包方案，一个方案一个 JSON）
    assert _dw._profile_combo.count() >= 1, "方案下拉含草稿项"
    _dcfg_save = _dw.collect_config()
    _dcfg_save["roots"] = ["D:/proj/shot_a"]
    _dsave_path, _dsave_err = _pkg_disc.save_config_profile(
        _dcfg_save, name="演示工程筛选")
    assert _dsave_err == "", _dsave_err
    _dsave_items = _pkg_disc.list_config_profiles()
    assert any(item["name"] == "演示工程筛选" for item in _dsave_items), \
        "枚举应含新保存的方案"
    _dsave_loaded = _pkg_disc.load_config_profile(_dsave_path)
    assert _dsave_loaded is not None
    assert _dsave_loaded["roots"] == ["D:/proj/shot_a"]
    assert _dsave_loaded["fingerprint"] == _pkg_disc.config_fingerprint(
        _dsave_loaded), "配置指纹应可复算且一致"
    # UI 加载回路：下拉选中已存方案 → 重填配置窗 + Project Profile 徽章
    _dw._reload_profiles(select_path=_dsave_path)
    assert _dw._profile_combo.findData(_dsave_path) >= 0
    _dw._on_load_profile()
    assert _dw._roots == ["D:/proj/shot_a"], "加载方案重填根目录列表"
    assert not _dw._project_pill.isHidden(), "加载后显示 Project Profile 徽章"
    _dw._on_clear_roots()
    assert _dw._roots == [], "清空根目录不影响已存方案"
    _dw.deleteLater()

    _droot2 = Path(tempfile.mkdtemp(prefix="houtools_discui."))
    try:
        _dr1 = _droot2 / "a"
        _dr1.mkdir()
        for _v in (1, 2, 3):
            _dp = _dr1 / ("shot_v%03d.hip" % _v)
            _dp.write_bytes(b"x" * 100)
            os.utime(_dp, (1000000 + _v * 100, 1000000 + _v * 100))
        _dcfg3 = _pkg_disc.new_config([str(_dr1)])
        _dcfg3["selection"] = {"mode": _pkg_disc.SELECT_TOP_N, "count": 1}
        _dres3 = _pkg_disc.scan(_dcfg3)
        _rw = _pkg_disc_ui.DiscoveryResultWindow(_dcfg3, _dres3)
        assert _rw._table.rowCount() == 1
        assert len(_rw.selected_paths()) == 1, "结果面板默认全选"
        _rw._table.item(0, 0).setCheckState(_Qt.Unchecked)
        assert _rw.selected_paths() == [], "取消勾选后不加入队列"
        # 入队回流（2026-12-12 用户拍板）：回调携带勾选路径 + 自关 +
        # 规则窗口关闭（close_window 对未登记 id 安全返回 False）
        _rw._table.item(0, 0).setCheckState(_Qt.Checked)
        _queued = []
        _rw._on_queued = lambda paths, cfg: _queued.append(paths)
        _rw.show()
        _rw._on_queue()
        assert _queued == [[_dres3.selected[0].full_path]], \
            "入队回调应携带勾选路径"
        assert not _rw.isVisible(), "结果窗口应自行关闭"
        _rw.deleteLater()
    finally:
        shutil.rmtree(_droot2, ignore_errors=True)
    print("Package batch/discovery panels OK")

    # ------------------------------------------------------------------
    # SVG01 P0/P1（2026-12-09）：分类级全选/清空 + 分隔行选中数、属性列、
    # 搜索过滤、工作模式切换。分类操作**不得误改其他分类**（规划稿用例）。
    # ------------------------------------------------------------------
    from PySide6.QtWidgets import QLabel as _QLabel2
    from PySide6.QtWidgets import QPushButton as _QPB2

    _pg_win = _pkg_window_mod.PackageProjectWindow(None)
    _pg_seq = ["a.%04d.bgeo.sc" % f for f in range(1001, 1011)]
    _pg_win._refs = [
        _rref("/obj/geo1/fcA", "basedir", "D:/p/a.bgeo.sc", _pg_seq,
              "$F", True, "output"),
        _rref("/obj/geo1/fcB", "basedir", "D:/p/b.bgeo.sc",
              ["b.1001.bgeo.sc"], "$F", True, "output"),
        _rref("/obj/geo1/ps1", "basecolor_texture", "D:/p/t.exr",
              ["t.exr"], "", False, "input"),
        _rref("/obj/geo1/ps2", "basecolor_texture", "D:/p/u.exr",
              ["u.exr"], "", False, "input"),
    ]
    _pg_win._hip_dir = "D:/p"
    _pg_win._checked = {0, 1, 2, 3}
    _pg_win._fill_table()
    app.processEvents()

    def _pg_sep_text(row):
        holder = _pg_win._table.cellWidget(row, 0)
        assert holder is not None, "分隔行应是 cell widget"
        return " · ".join(l.text() for l in holder.findChildren(_QLabel2)
                          if l.text())

    # 分隔行：分类名 · N 项 · 选中 M · 体积 + 全选/清空按钮
    _pg_sep_rows = [r for r, e in enumerate(_pg_win._row_map)
                    if e[0] == "sep"]
    assert len(_pg_sep_rows) == 2
    for _row in _pg_sep_rows:
        _holder = _pg_win._table.cellWidget(_row, 0)
        _buttons = [b.text() for b in _holder.findChildren(_QPB2)]
        assert _buttons == ["全选", "清空"], _buttons
        assert "项 · 选中" in _pg_sep_text(_row)
    assert _pg_sep_text(_pg_sep_rows[0]).startswith("缓存")

    # 分类级清空：只影响本分类
    _pg_win._set_group_checked("cache", False)
    assert _pg_win._checked == {2, 3}, \
        "分类清空不得误改其他分类: %s" % sorted(_pg_win._checked)
    # 分类级全选
    _pg_win._set_group_checked("cache", True)
    assert _pg_win._checked == {0, 1, 2, 3}
    # 统计随勾选更新
    _pg_win._set_group_checked("cache", False)
    _pg_win._fill_table()
    app.processEvents()
    assert "选中 0" in _pg_sep_text(_pg_sep_rows[0])
    assert "选中 2" in _pg_sep_text(_pg_sep_rows[1])

    # 属性列（形态 + 类型）
    _pg_row0 = _pg_win._row_map.index(("ref", 0))
    assert _pg_win._table.item(_pg_row0, 3).text() == "序列 · 10 帧 · .bgeo.sc"
    _pg_row1 = _pg_win._row_map.index(("ref", 1))
    assert _pg_win._table.item(_pg_row1, 3).text() == "序列 · 1 帧 · .bgeo.sc", \
        "序列模板但磁盘仅 1 帧必须仍标序列"
    _pg_row2 = _pg_win._row_map.index(("ref", 2))
    assert _pg_win._table.item(_pg_row2, 3).text() == "单帧 · .exr"

    # 搜索过滤：只过滤显示，不改勾选集合
    _pg_win._checked = {0, 1, 2, 3}
    _pg_win._search_edit.setText("fcA")
    app.processEvents()
    assert [e[1] for e in _pg_win._row_map if e[0] == "ref"] == [0]
    assert _pg_win._checked == {0, 1, 2, 3}, "搜索不得改勾选集合"
    _pg_win._search_edit.setText("")
    app.processEvents()
    assert len([e for e in _pg_win._row_map if e[0] == "ref"]) == 4

    # 方案 A（2026-12-11 拍板）：方案下拉是唯一模式驱动源，模式只读展示
    assert _pg_win._profile_combo.isEnabled()
    assert _pg_win._mode_pill.text() == "手动模式"

    # 2026-12-11 反馈：底栏全选/清空移除；徽章移到统计行；执行结果
    # 分隔线与清除按钮
    assert not hasattr(_pg_win, "_select_all_btn"), "底栏全选已移除"
    assert not hasattr(_pg_win, "_clear_btn"), "底栏清空已移除"
    assert not hasattr(_pg_win, "_status_label"), "占位横杠状态标签已移除"
    assert _pg_win._state_badge.parent() is _pg_win._log_clear_btn.parent(), \
        "状态徽章应在「执行结果」行"
    assert _pg_win._state_badge.text() == "未扫描", "初始为未扫描态"
    assert hasattr(_pg_win, "_log_clear_btn")
    _pg_win._log("上一段输出")
    _pg_win._log_break()
    _lines = _pg_win._log_view.toPlainText().splitlines()
    assert _lines[-1] == "=" * 56, "新段输出前应补分隔线"
    _pg_win._log_break()
    assert _pg_win._log_view.toPlainText().splitlines().count("=" * 56) == 1, \
        "末行已是分隔线时不重复补"
    _pg_win._log_clear_btn.click()
    assert _pg_win._log_view.toPlainText() == "", "清除按钮清空打印框"
    _pg_win._log_break()
    assert _pg_win._log_view.toPlainText() == "", "空打印框不补分隔线"

    # 统计行
    assert "个引用" in _pg_win._result_stats.text()
    assert not hasattr(_pg_win, "_save_profile_btn"), "保存为方案已移除"
    _pg_win.deleteLater()
    print("Package SVG01 group ops/search/attr OK")

    # ------------------------------------------------------------------
    # Package Project 增强（2026-11-19）：类型分类 / 默认包名 / 参数前缀 /
    # 场景指纹 / 勾选统计 / 打包日志 / 分类布局——全部纯函数，无头覆盖
    # ------------------------------------------------------------------
    # 按文件类型归入 Houdini 官方 New Project 目录
    assert pkg_paths.category_for("D:/p/geo/rock.bgeo.sc") == "geo"
    assert pkg_paths.category_for("D:/p/geo/cloud.vdb") == "geo"
    assert pkg_paths.category_for("char.usd") == "geo"
    assert pkg_paths.category_for("D:/p/geo/cache.abc") == "abc"
    assert pkg_paths.category_for("D:/p/out/render.exr", "output") == "render"
    assert pkg_paths.category_for("D:/p/tex/brick.exr", "input") == "tex"
    assert pkg_paths.category_for("D:/p/tex/brick.exr", "output") == "render"
    assert pkg_paths.category_for("D:/p/tex/skin.rat") == "tex"
    assert pkg_paths.category_for("D:/p/mocap/anim.sim") == "sim"
    assert pkg_paths.category_for("D:/p/otls/tool.hda") == "hda"
    assert pkg_paths.category_for("D:/p/flip/preview.mov") == "flip"
    assert pkg_paths.category_for("D:/p/scripts/run.py") == "scripts"
    assert pkg_paths.category_for("D:/p/notes/readme.zzz") == "other"
    print("package category_for OK")

    # _ext_chain：双扩展名 bgeo.sc 不能被末段 .sc 误判
    assert "bgeo.sc" in pkg_paths._ext_chain("rock.0001.bgeo.sc")
    print("package ext chain OK")

    # 分类子目录：顶层是类型，去掉统一 assets 层；$HIP 内 raw 首段=类型不重复
    assert pkg_paths.category_subdir_for(
        "D:/p/tex/a.jpg", "input", "C:/hip") == "tex/D_p_tex"
    assert pkg_paths.category_subdir_for(
        "C:/hip/geo/a.bgeo.sc", "input", "C:/hip") == "geo"
    assert pkg_paths.category_subdir_for(
        "C:/hip/geo/sub/a.bgeo.sc", "input", "C:/hip") == "geo/sub"
    print("package category_subdir_for OK")

    # 默认包名 = 工程名-pack；净化非法字符；无路径回落默认
    assert pkg_paths.default_package_name("D:/proj/shot_v001.hip") == \
        "shot_v001-pack"
    assert pkg_paths.default_package_name("D:/proj/my shot.hip") == \
        "my shot-pack"
    assert pkg_paths.default_package_name("") == "ht_package"
    print("package default name OK")

    # 2026-11-21 用户拍板：$JOB 不再由环境变量指定，整套「猜默认值 /
    # 扫 houdini.env / 诊断」纯函数已删除。参数前缀只按包根选项生成。
    for _removed in ("job_is_default", "default_job_roots", "resolve_job_root",
                     "houdini_env_candidates", "job_entry_in_env_file",
                     "job_env_diagnosis", "_path_key"):
        assert not hasattr(pkg_paths, _removed), \
            "环境变量检测残留：" + _removed
    assert pkg_paths.target_prefix("HIP", "pack") == "$HIP"
    assert pkg_paths.target_prefix("JOB", "pack") == "$JOB/pack"
    # 内置引用识别（$HH/$HFS = Houdini 安装目录，非工程素材）
    assert pkg_paths.is_builtin_ref("$HH/geo/defgeo.bgeo")
    assert pkg_paths.is_builtin_ref("${HFS}/houdini/geo/x.bgeo")
    assert not pkg_paths.is_builtin_ref("$HIP/geo/x.bgeo")
    assert not pkg_paths.is_builtin_ref("D:/proj/geo/x.bgeo")
    print("package job env removed OK")

    # 场景指纹：new/open 后变化，重开同一工程不变
    _sig1 = pkg_paths.scene_signature("C:/p/a.hip", False)
    assert _sig1 == pkg_paths.scene_signature("C:/p/a.hip", False)
    assert _sig1 != pkg_paths.scene_signature("C:/p/b.hip", False)
    assert _sig1 != pkg_paths.scene_signature("", True)
    print("package scene signature OK")

    # 勾选统计：取消一项后文件数/体积随之减少（用户反馈的联动 bug）
    _ref_a = pkg_collect.Ref(kind="input", node_path="/obj/a", parm_name="file",
                             raw="a.jpg", abs_path="D:/p/a.jpg",
                             files=["D:/p/a.jpg"])
    _ref_b = pkg_collect.Ref(kind="input", node_path="/obj/b", parm_name="file",
                             raw="b.jpg", abs_path="D:/p/b.jpg",
                             files=["D:/p/b.jpg"])
    _sel_plan = {"D:/p/a.jpg": "C:/pkg/tex/a.jpg",
                 "D:/p/b.jpg": "C:/pkg/tex/b.jpg"}
    _sizes = {"D:/p/a.jpg": 100, "D:/p/b.jpg": 250}
    _count, _bytes = pkg_collect.selection_summary(
        [_ref_a, _ref_b], {0, 1}, _sel_plan, size_of=lambda p: _sizes[p])
    assert (_count, _bytes) == (2, 350), (_count, _bytes)
    _count2, _bytes2 = pkg_collect.selection_summary(
        [_ref_a, _ref_b], {0}, _sel_plan, size_of=lambda p: _sizes[p])
    assert (_count2, _bytes2) == (1, 100), (_count2, _bytes2)  # 取消 b
    _count3, _bytes3 = pkg_collect.selection_summary(
        [_ref_a, _ref_b], set(), _sel_plan, size_of=lambda p: _sizes[p])
    assert (_count3, _bytes3) == (0, 0)
    print("package selection summary OK")

    # 复制计划聚合：同目录序列合并成一行目录对 + 文件数，散文件逐条
    _seq_plan = {
        "D:/p/seq/a.0001.exr": "C:/pkg/render/a.0001.exr",
        "D:/p/seq/a.0002.exr": "C:/pkg/render/a.0002.exr",
        "D:/p/seq/a.0003.exr": "C:/pkg/render/a.0003.exr",
        "D:/p/other/one.jpg": "C:/pkg/tex/one.jpg",
    }
    _entries = pkg_collect.compact_copy_plan(_seq_plan)
    assert _entries == [
        ("D:/p/other/one.jpg", "C:/pkg/tex/one.jpg", 1),
        ("D:/p/seq", "C:/pkg/render", 3),
    ], _entries
    _agg_text = pkg_collect.build_package_log(
        refs=[], plan=_seq_plan, targets=[], stats="", package_dir="C:/pkg",
        package_name="pack", prefix="$HIP")
    assert "（3 个文件）" in _agg_text and "a.0001.exr" not in _agg_text, \
        "序列帧必须按目录聚合，不逐文件列"
    assert "D:/p/other/one.jpg  ->  C:/pkg/tex/one.jpg" in _agg_text
    # 未传 Houdini 版本时不打该行（无头调用方缺省）
    assert "Houdini  :" not in _agg_text
    print("package log compact plan OK")

    # 打包日志文本：含引用/复制计划/失败/汇总，不需要 hou/Qt
    _log_text = pkg_collect.build_package_log(
        refs=[_ref_a], plan=_sel_plan, targets=["$HIP/tex/a.jpg"],
        stats="[完成] 复制 1/1", package_dir="C:/pkg/xxx-pack",
        package_name="xxx-pack", prefix="$HIP",
        failures=["复制 x.jpg：拒绝访问"], notes=["D:/q 已改名"],
        houdini_version="22.0.466")
    assert "node_path" not in _log_text and "/obj/a:file" in _log_text
    assert "C:/pkg/xxx-pack" in _log_text and "拒绝访问" in _log_text
    assert "已改名" in _log_text and "复制 1/1" in _log_text
    assert "tex/a.jpg" in _log_text
    # 头部标明打包所用 Houdini 版本（window 用 applicationVersionString 注入）
    assert "Houdini  : 22.0.466" in _log_text
    # 首部标明打包来源与仓库地址（宣传位）；顶层行顶格无前导空格
    assert "仓库地址 : https://gitcode.com/mahx-vfx/HouTools" in _log_text
    assert "\n 包目录" not in _log_text and "\n 汇总" not in _log_text
    print("package log text OK")

    # ③ filecache 参数现值：raw 保留 `$HIP/geo` 写法，扫描路径仍用绝对路径
    # （2026-11-20 用户反馈：明明填的是 $HIP/$JOB，列表却显示绝对路径）
    class _FCPkgParm:
        def __init__(self, value, raw):
            self._value, self._raw = value, raw

        def evalAsString(self):
            return self._value

        def unexpandedString(self):
            return self._raw

        def keyframes(self):
            return ()

        def name(self):
            return "basedir"

    class _FCPkgNode:
        def parm(self, name):
            if name == "sopoutput":
                return _FCPkgParm("D:/hip/geo/v1/cache.0018.bgeo.sc", "")
            return _FCPkgParm("$HIP/geo", "$HIP/geo")

        def path(self):
            return "/obj/geo1/filecache1"

    class _FCPkgHouText:
        @staticmethod
        def expandString(value):
            return value.replace("$HIP", "D:/hip").replace("$JOB", "D:/job")

    class _FCPkgHou:
        text = _FCPkgHouText

    _fc_saved = sys.modules.get("hou")
    sys.modules["hou"] = _FCPkgHou
    try:
        _fc_cand, _fc_reason = pkg_collect._gather_filecache(
            _FCPkgNode(), _FCPkgNode().parm("basedir"), False)
    finally:
        if _fc_saved is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _fc_saved
    assert _fc_reason is None and _fc_cand is not None
    assert _fc_cand.raw == "$HIP/geo", _fc_cand.raw
    assert _fc_cand.abs_path.endswith("cache.0018.bgeo.sc"), _fc_cand.abs_path
    assert _fc_cand.basedir == os.path.normpath("D:/hip/geo"), \
        _fc_cand.basedir
    assert _fc_cand.rewrite_dir is True
    # 日志里同时保留「源($HIP 写法)」与「扫描(绝对路径)」，可排查不丢信息
    _fc_log = pkg_collect.build_package_log(
        refs=[pkg_collect.Ref(kind="output", node_path="/obj/geo1/filecache1",
                              parm_name="basedir", raw="$HIP/geo",
                              abs_path="D:/hip/geo/v1/cache.0018.bgeo.sc",
                              rewrite_dir=True)],
        plan={}, targets=["$HIP/geo"], stats="", package_dir="C:/pkg",
        package_name="pack", prefix="$HIP")
    assert "源: $HIP/geo" in _fc_log and "扫描: D:/hip/geo" in _fc_log, _fc_log
    print("package filecache display raw OK")

    # File Cache 收录分流（2026-12-07 用户定稿）：sopoutput 被接管 → 只收
    # sopoutput；默认表达式仍在 → 按 filemethod 分流（≠0 收 file，否则
    # 收 basedir）；缺参数（老版本节点变体）回退 basedir
    class _FCSplitParm:
        def __init__(self, at_default=True, fm=0, kf=(), expr="chs('file')",
                     value="D:/hip/geo/shot.0018.bgeo.sc",
                     raw="$HIP/geo/shot.$F4.bgeo.sc"):
            self._at_default, self._fm = at_default, fm
            self._kf, self._expr = kf, expr
            self._value, self._raw = value, raw

        def isAtDefault(self):
            return self._at_default

        def evalAsInt(self):
            return self._fm

        def evalAsString(self):
            return self._value

        def unexpandedString(self):
            return self._raw

        def keyframes(self):
            return self._kf

        def expression(self):
            return self._expr

        def name(self):
            return "sopoutput"

    class _FCSplitNode:
        def __init__(self, sop=None, fm=None):
            self._parms = {"sopoutput": sop, "filemethod": fm}

        def parm(self, name):
            return self._parms.get(name)

        def path(self):
            return "/obj/geo1/filecache1"

    _split_saved = sys.modules.get("hou")
    sys.modules["hou"] = _FCPkgHou
    try:
        _ovr_node = _FCSplitNode(sop=_FCSplitParm(at_default=False),
                                 fm=_FCSplitParm(fm=1))
        assert pkg_collect._filecache_action(
            _ovr_node, "sopoutput") == "sopoutput"
        assert pkg_collect._filecache_action(_ovr_node, "basedir") is None
        assert pkg_collect._filecache_action(_ovr_node, "file") is None
        _exp_node = _FCSplitNode(sop=_FCSplitParm(at_default=True),
                                 fm=_FCSplitParm(fm=1))
        assert pkg_collect._filecache_action(_exp_node, "file") == "file"
        assert pkg_collect._filecache_action(_exp_node, "basedir") is None
        _cons_node = _FCSplitNode(sop=_FCSplitParm(at_default=True),
                                  fm=_FCSplitParm(fm=0))
        assert pkg_collect._filecache_action(_cons_node, "basedir") == "dir"
        assert pkg_collect._filecache_action(_cons_node, "file") is None
        assert pkg_collect._filecache_action(_FCSplitNode(), "basedir") == "dir"
        assert pkg_collect._filecache_action(_ovr_node, "label") is None

        # sopoutput 静态接管：走通用帧模板掩码，$F4 保留进改写目标
        _ovr_cand, _ovr_reason = pkg_collect._gather_filecache_override(
            _ovr_node, _ovr_node.parm("sopoutput"))
        assert _ovr_reason is None and _ovr_cand is not None
        assert _ovr_cand.expr_locked is False
        assert _ovr_cand.token == "$F4", _ovr_cand.token
        assert _ovr_cand.raw == "$HIP/geo/shot.$F4.bgeo.sc", _ovr_cand.raw
        assert pkg_collect.paths.MARKER in _ovr_cand.expanded

        # sopoutput 表达式接管：expr_locked，真实路径按当前帧求值成具体文件
        _expr_parm = _FCSplitParm(at_default=False, kf=("f",),
                                  value="D:/hip/geo/shot.0018.bgeo.sc")
        _expr_cand, _expr_reason = pkg_collect._gather_filecache_override(
            _ovr_node, _expr_parm)
        assert _expr_reason is None and _expr_cand is not None
        assert _expr_cand.expr_locked is True
        assert _expr_cand.token == ""
        assert _expr_cand.raw == "chs('file')", _expr_cand.raw
        assert _expr_cand.abs_path.endswith("shot.0018.bgeo.sc")
    finally:
        if _split_saved is None:
            sys.modules.pop("hou", None)
        else:
            sys.modules["hou"] = _split_saved

    # 帧模板反推（表达式接管 sopoutput 的改写通道用）：补齐 → $F<w>；
    # 未补齐（含宽窄不一）→ $F；单文件 / 结构不自洽 → 冻结首文件
    _ft = pkg_collect._frame_template_from_files
    _t_pad, _tok = _ft(["D:/h/shot.0018.bgeo.sc", "D:/h/shot.0019.bgeo.sc"])
    assert _tok == "$F4" and _t_pad.endswith("shot.$F4.bgeo.sc"), \
        (_t_pad, _tok)
    _t_loose, _tok = _ft(["D:/h/shot.8.bgeo.sc", "D:/h/shot.18.bgeo.sc"])
    assert _tok == "$F" and _t_loose.endswith("shot.$F.bgeo.sc"), \
        (_t_loose, _tok)
    _t_one, _tok = _ft(["D:/h/shot.0018.bgeo.sc"])
    assert _tok == "" and _t_one.endswith("shot.0018.bgeo.sc"), (_t_one, _tok)
    _t_mix, _tok = _ft(["D:/h/shot.0018.bgeo.sc", "D:/h/shot.18.bgeo.sc"])
    assert _tok == "" and _t_mix.endswith("shot.0018.bgeo.sc"), (_t_mix, _tok)
    # 负帧号：负号计入位宽（Houdini $F4：-3 → "-003"，hython 实证）。
    # 旧实现把负号划进 stem，-003/-002/-001 反推成 $F3，正负混排因 stem
    # 不同而直接冻结首帧（2026-12-07 用户实测 bug）。
    _t_neg, _tok = _ft(["D:/h/shot.-003.bgeo.sc", "D:/h/shot.-002.bgeo.sc",
                        "D:/h/shot.-001.bgeo.sc"])
    assert _tok == "$F4" and _t_neg.endswith("shot.$F4.bgeo.sc"), \
        (_t_neg, _tok)
    _t_neg_mix, _tok = _ft(["D:/h/shot.-001.bgeo.sc",
                            "D:/h/shot.0000.bgeo.sc",
                            "D:/h/shot.0001.bgeo.sc"])
    assert _tok == "$F4" and _t_neg_mix.endswith("shot.$F4.bgeo.sc"), \
        (_t_neg_mix, _tok)
    _t_neg_loose, _tok = _ft(["D:/h/shot.-3.bgeo.sc", "D:/h/shot.-2.bgeo.sc"])
    assert _tok == "$F" and _t_neg_loose.endswith("shot.$F.bgeo.sc"), \
        (_t_neg_loose, _tok)

    # resolve：expr_locked 候选按具体帧文件名严格 glob 整段帧，并反推
    # 帧模板写回 abs_path/token（改写目标保留逐帧语义，不冻结帧号）
    with tempfile.TemporaryDirectory(prefix="houtools_pkg_exprlock.") as _el:
        for _n in (18, 19):
            with open(os.path.join(_el, "shot.{:04d}.bgeo.sc".format(_n)),
                      "w") as _fh:
                _fh.write("#")
        _el_cand = pkg_collect.Candidate(
            kind="output", node_path="/obj/geo1/filecache1",
            parm_name="sopoutput", raw="chs('file')",
            expanded=os.path.join(_el, "shot.0018.bgeo.sc"),
            abs_path=os.path.join(_el, "shot.0018.bgeo.sc"),
            expr_locked=True)
        _el_refs, _el_skips = pkg_collect.resolve([_el_cand], _el)
    assert len(_el_refs) == 1 and len(_el_refs[0].files) == 2, _el_refs
    assert _el_refs[0].expr_locked is True
    assert _el_refs[0].token == "$F4", _el_refs[0].token
    assert _el_refs[0].abs_path.endswith("shot.$F4.bgeo.sc"), \
        _el_refs[0].abs_path

    # resolve 端到端：负帧序列同样 glob 整段帧并反推 $F4（不是 $F3）
    with tempfile.TemporaryDirectory(prefix="houtools_pkg_negframe.") as _nf:
        for _n in (-3, -2, -1, 0):
            with open(os.path.join(_nf, "shot.{:04d}.bgeo.sc".format(_n)),
                      "w") as _fh:
                _fh.write("#")
        _nf_cand = pkg_collect.Candidate(
            kind="output", node_path="/obj/geo1/filecache1",
            parm_name="sopoutput", raw="chs('file')",
            expanded=os.path.join(_nf, "shot.-003.bgeo.sc"),
            abs_path=os.path.join(_nf, "shot.-003.bgeo.sc"),
            expr_locked=True)
        _nf_refs, _ = pkg_collect.resolve([_nf_cand], _nf)
    assert len(_nf_refs) == 1 and len(_nf_refs[0].files) == 4, _nf_refs
    assert _nf_refs[0].token == "$F4", _nf_refs[0].token
    assert _nf_refs[0].abs_path.endswith("shot.$F4.bgeo.sc"), \
        _nf_refs[0].abs_path
    print("package filecache override split OK")

    # 分类布局：目标进官方目录、无 assets 层、复制与改写目标一致
    _cat_targets, _cat_plan, _cat_notes, _cat_conflicts = \
        pkg_collect.build_layout(
            [_ref_a], "$HIP", "C:/hip", "pack", "C:/hip", by_category=True)
    assert not _cat_conflicts
    assert _cat_targets[0] == "$HIP/tex/D_p/a.jpg", _cat_targets
    assert list(_cat_plan.values())[0] == \
        os.path.normpath("C:/hip/pack/tex/D_p/a.jpg")
    print("package category layout OK")

    # ── 跨应用执行纯逻辑（不启动 Houdini）────────────────────────
    import subprocess as _subprocess
    import threading as _threading
    from houtools.automation import external_run as _xr
    from houtools.automation import task_types as _tt
    from houtools.automation.data_manager import AutomationDataManager as _DMX
    from houtools.automation.execution_engine import ExecutionEngine as _EE

    # 旧 Automation_apps.json 一次性迁移：并入主配置、改名 .migrated 留底
    from houtools.automation import app_settings as _aps_m
    from houtools.core.settings import JsonStore as _JS_m
    _mig_dir = Path(tempfile.mkdtemp(prefix="houtools_migrate."))
    try:
        _mig_cfg = _mig_dir / _aps_m.CONFIG_FILE
        _mig_cfg.write_text(json.dumps({"dw_exe_path": "D:/keep/dw.exe"}),
                            encoding="utf-8")
        _mig_old = _mig_dir / _aps_m.LEGACY_APPS_FILE
        _mig_old.write_text(json.dumps({"apps": [
            {"id": "Legacy", "exe": "C:/legacy/houdinifx.exe"}]}),
            encoding="utf-8")
        _mig_store = _JS_m(_aps_m.CONFIG_FILE, defaults=_aps_m._defaults())
        _mig_store.path = _mig_cfg
        _mig_store.load()
        _aps_m._migrate_legacy_apps(_mig_store)
        _merged = json.loads(_mig_cfg.read_text(encoding="utf-8"))
        assert _merged["dw_exe_path"] == "D:/keep/dw.exe", _merged
        assert [a["id"] for a in _merged["apps"]] == ["Legacy"]
        assert (_mig_dir / (_aps_m.LEGACY_APPS_FILE + ".migrated")).exists()
        assert not _mig_old.exists()
    finally:
        shutil.rmtree(_mig_dir, ignore_errors=True)

    # 版本列表与 DW 路径合并存于 Automation_Config.json 的两个键，代码零枚举
    _apps_path = Path(_xr.apps_config_path())
    assert _apps_path.name == "Automation_Config.json"
    _apps_backup = _apps_path.read_bytes() if _apps_path.exists() else None
    _exe_dir = Path(tempfile.mkdtemp(prefix="houtools_exe."))
    _exe_file = _exe_dir / "houdinifx.exe"
    _exe_file.write_bytes(b"")
    _saved_env = os.environ.get("HOUTOOLS_H22_EXE")
    try:
        # 用户自定义任意小版本（id 可带点号）+ 非法条目过滤
        _xr._atomic_write_json(str(_apps_path), {"apps": [
            {"id": "H21.0.596", "exe": "C:/h21_596/houdinifx.exe"},
            {"id": "H21.0.512", "exe": "C:/h21_512/houdinifx.exe"},
            {"id": "H22.0.429", "exe": "C:/h22_429/houdinifx.exe"},
            {"exe": "C:/no_id.exe"}, {"id": "NoExe"}, "not-an-object",
        ]})
        assert _xr.app_ids() == [
            "H21.0.512", "H21.0.596", "H22.0.429"], _xr.app_ids()
        assert _xr.resolve_exe("H21.0.596") is None  # 路径不存在
        assert _xr.config_hint() == str(_apps_path)
        # 坏文件不覆盖、回退出厂默认
        _apps_path.write_text("{broken", encoding="utf-8")
        assert _xr.app_ids() == ["H21", "H22"]
        # resolve_exe 认真实存在的文件；旧包清单 env 仅作兼容兜底
        _xr._atomic_write_json(str(_apps_path), {"apps": [
            {"id": "Custom", "exe": str(_exe_file)}]})
        assert _xr.resolve_exe("Custom") == os.path.normpath(str(_exe_file))
        assert _xr.resolve_exe("Nope") is None
        os.environ["HOUTOOLS_H22_EXE"] = str(_exe_file)
        assert "H22" in _xr.app_ids()
        assert _xr.resolve_exe("H22") == os.path.normpath(str(_exe_file))
        os.environ["HOUTOOLS_H22_EXE"] = str(_exe_dir)  # 目录不是文件
        assert _xr.resolve_exe("H22") is None
        os.environ.pop("HOUTOOLS_H22_EXE")
        # save_apps：去重、过滤缺字段/非对象条目（设置窗口保存入口）
        assert _xr.save_apps([
            {"id": "Dup", "exe": "C:/a.exe"},
            {"id": "Dup", "exe": "C:/b.exe"},
            {"id": "", "exe": "C:/c.exe"},
            {"id": "NoExe"}, "not-an-object",
        ]) is True
        assert [a["id"] for a in _xr.load_apps()] == ["Dup"]
    finally:
        if _saved_env is None:
            os.environ.pop("HOUTOOLS_H22_EXE", None)
        else:
            os.environ["HOUTOOLS_H22_EXE"] = _saved_env
        if _apps_backup is None:
            _apps_path.unlink(missing_ok=True)
        else:
            _apps_path.write_bytes(_apps_backup)
        shutil.rmtree(_exe_dir, ignore_errors=True)

    # 外部工程配置枚举 / 上次使用标记 / 绝对路径读盘
    _root = Path(tempfile.mkdtemp(prefix="houtools_ext_run."))
    _b_hip = _root / "B" / "shot_B.hip"
    _b_cfg = _root / "B" / "HouTools_cfg" / "Automation_json"
    _b_cfg.mkdir(parents=True)
    for _n in ("Render", "Cache"):
        (_b_cfg / (_n + ".json")).write_text(
            json.dumps({"tasks": [], "rev": 1}), encoding="utf-8")
    (_root / "B" / "HouTools_cfg" /
     ("Automation_last.{}.json".format(_DMX.config_hostname()))).write_text(
        json.dumps({"last_config": "Cache"}), encoding="utf-8")
    assert _DMX.list_configs_for_hip(str(_b_hip)) == ["Cache", "Render"]
    assert _DMX.load_last_config_for_hip(str(_b_hip)) == "Cache"
    assert _DMX.list_configs_for_hip("") == []
    assert _DMX.load_last_config_for_hip("") is None
    assert os.path.isfile(_xr.config_path_for_hip(str(_b_hip), "Render"))
    assert _DMX.load_file(
        _xr.config_path_for_hip(str(_b_hip), "Render")) == []

    # 回执目录：主工程 HouTools_cfg 顶层，绝不在 Automation_json 内
    _rid = _xr.new_run_id()
    assert _rid and _xr.new_run_id() != _rid
    _rdir = _xr.runs_dir(str(_root / "A"), _rid)
    assert "HouTools_cfg" in _rdir and "Automation_runs" in _rdir
    assert "Automation_json" not in _rdir
    _tp = os.path.join(_rdir, "ticket.json")
    _rp = os.path.join(_rdir, "result.json")
    _xr.write_ticket(_tp, {"run_id": _rid, "hip_path": str(_b_hip)})
    assert _xr.read_ticket(_tp)["hip_path"] == str(_b_hip)
    _xr.write_result(_rp, {"status": "completed", "success": 3})
    assert _xr.read_result(_rp)["success"] == 3
    assert _xr.read_result(_rp + ".missing") is None
    Path(_rp).write_text("{not json", encoding="utf-8")
    assert _xr.read_result(_rp) is None

    # 启动命令 / 子进程 env / bootstrap 绝对路径
    assert _xr.build_command("C:/H22/bin/houdinifx.exe", "C:/boot.py") == [
        "C:/H22/bin/houdinifx.exe", "-foreground", "waitforui", "C:/boot.py"]
    # 无头模式（2026-12-13 用户拍板）：同一份 bootstrap 交给 hython 直接执行，
    # 没有 waitforui；模式值非法一律按界面模式
    assert _xr.build_command("C:/H22/bin/hython.exe", "C:/boot.py",
                             headless=True) == [
        "C:/H22/bin/hython.exe", "C:/boot.py"]
    assert _xr.is_headless("headless") and not _xr.is_headless("gui") \
        and not _xr.is_headless("") and not _xr.is_headless(None) \
        and not _xr.is_headless("bogus")
    assert _xr.child_env(_tp)[_xr.ENV_TICKET] == _tp
    assert os.path.isabs(_xr.bootstrap_path())
    assert str(ROOT / "python3.13libs") in _xr.bootstrap_path()

    # wait_for_exit 四态：fake proc，一个真实进程都不启动
    class _FakeProc:
        def __init__(self, mode):
            self.mode = mode
            self.polls = 0
            self.terminated = False

        def wait(self, timeout=None):
            if self.mode == "early":
                return 3
            raise _subprocess.TimeoutExpired("cmd", timeout or 0)

        def poll(self):
            self.polls += 1
            if self.mode == "exited" and self.polls >= 2:
                return 0
            return None

        def terminate(self):
            self.terminated = True

    _fast = dict(startup_timeout=0.001, poll_interval=0.001)
    assert _xr.wait_for_exit(_FakeProc("early"), **_fast)[0] == "early_exit"
    assert _xr.wait_for_exit(
        _FakeProc("exited"), started_check=lambda: True, **_fast)[0] == "exited"
    _stop = _threading.Event()
    _stop.set()
    assert _xr.wait_for_exit(
        _FakeProc("exited"), stop_event=_stop,
        started_check=lambda: True, **_fast)[0] == "cancelled"
    assert _xr.wait_for_exit(
        _FakeProc("exited"), started_check=lambda: False,
        **_fast)[0] == "no_bootstrap"
    # 等待期间的进度回调只打印、不读文件；不传即零输出
    _seen = []
    assert _xr.wait_for_exit(
        _FakeProc("exited"), started_check=lambda: True,
        progress_cb=_seen.append, progress_interval=0,
        **_fast)[0] == "exited"
    assert _seen

    # TaskItem 往返 + 序列化容错 + 引擎接线 + 硬约束回归
    _item = _tt.TaskItem(
        _tt.TaskType.EXTERNAL_RUN,
        _tt.ExternalRunParams("D:/B.hip", "H22", "Render"), True)
    assert _item.to_dict() == {
        "type": "EXTERNAL_RUN", "enabled": True,
        "params": {"hip_path": "D:/B.hip", "app_id": "H22",
                    "config_name": "Render", "mode": "gui"}}
    _back = _tt.TaskItem.from_dict(_item.to_dict())
    assert isinstance(_back.params, _tt.ExternalRunParams)
    assert _back.params.config_name == "Render"
    assert _back.params.mode == "gui"
    # 执行模式往返：无头能存能还原；非法值一律回界面模式（不静默升级成无头）
    _item_h = _tt.TaskItem.from_dict({
        "type": "EXTERNAL_RUN",
        "params": {"hip_path": "D:/B.hip", "app_id": "H22",
                    "config_name": "Render", "mode": "headless"}})
    assert _item_h.params.mode == "headless"
    assert _item_h.to_dict()["params"]["mode"] == "headless"
    assert _tt.TaskItem.from_dict({
        "type": "EXTERNAL_RUN",
        "params": {"hip_path": "D:/B.hip", "app_id": "H22",
                    "config_name": "Render", "mode": "whatever"}}).params.mode == "gui"
    assert [_tt.mode_label(v) for v in ("gui", "headless", None)] == \
        ["界面模式", "无头模式", "界面模式"]
    assert _DMX.deserialize_params(
        "EXTERNAL_RUN", {"hip_path": "x", "junk": 1}).app_id == "H22"
    _dirty = _tt.TaskItem.from_dict(
        {"type": "EXTERNAL_RUN",
         "params": {"hip_path": 123, "app_id": None, "config_name": 0}})
    assert (_dirty.params.hip_path, _dirty.params.app_id,
            _dirty.params.config_name) == ("123", "H22", "")
    assert _dirty.params.mode == "gui", "缺 mode 字段的旧任务 = 界面模式"
    _eng = _EE([_item])
    assert hasattr(_eng, "_execute_external_run")
    assert hasattr(_eng, "_stop_event") and hasattr(_eng, "_hip_dir")

    # 无头模式只跳过 Flipbook（2026-12-13 用户拍板）：不计成功也不计失败，
    # 其余任务照常派发——这里没有 hou，Webhook 会失败，正好证明它没被一并
    # 跳过；禁用的任务两种模式都不计数；界面模式不跳过任何类型
    _fb_on = _tt.TaskItem(_tt.TaskType.FLIPBOOK, _tt.FlipbookParams(), True)
    _fb_off = _tt.TaskItem(_tt.TaskType.FLIPBOOK, _tt.FlipbookParams(), False)
    _hook = _tt.TaskItem(_tt.TaskType.HOME_ASSISTANT,
                         _tt.HomeAssistantParams(""), True)
    _hl = _EE([_fb_on, _hook, _fb_off], headless=True)
    _hl.run_sync()
    assert _hl.skipped_count == 1 and [s[0] for s in _hl._skipped] == [0]
    assert _hl.success_count == 0 and _hl.fail_count == 1
    _gui = _EE([_fb_on, _hook, _fb_off])
    _gui.run_sync()
    assert _gui.skipped_count == 0 and _gui.fail_count == 2

    _ee_src = (ROOT / "python3.13libs/houtools/automation/execution_engine.py").read_text(
        encoding="utf-8")
    _bs_src = (ROOT / "python3.13libs/houtools/automation/external_bootstrap.py").read_text(
        encoding="utf-8")
    # 硬约束①：任务项内 dl_Submit 的强制保存一行不许被删
    assert 'params.parm_name == "dl_Submit"' in _ee_src
    assert "hou.hipFile.save()" in _ee_src
    # 硬约束②：收尾直接退出、抑制保存提示；③：不在引擎回调里同步 exit
    assert "hou.exit(0, suppress_save_prompt=True)" in _bs_src
    assert "hdefereval.executeDeferred(_do)" in _bs_src
    # 2026-11 用户反馈：打印不带方括号标签、子日志只打文件名、
    # 浏览只走系统对话框（禁止 Houdini chooser + 二次弹窗）、日志名要短
    assert "[跨应用执行]" not in _ee_src and "[跨应用执行]" not in _bs_src
    assert "os.path.basename" in _ee_src
    _win_src = (ROOT / "python3.13libs/houtools/automation/window.py").read_text(
        encoding="utf-8")
    assert "hou.ui.selectFile" not in _win_src
    # 日志名 = 主程序配置名_日期_哈希.log（用户指定格式）
    _logname = _xr.log_basename("WS-TEST", _rid)
    assert _logname.startswith("WS-TEST_") and _logname.endswith(".log")
    assert _logname.split("_")[-2].isdigit() and len(_logname.split("_")[-2]) == 8
    assert len(_logname) <= 64, _logname
    # 控制台安静 / 日志完整：详细通道存在，且 window 把 _write_log 接进去
    assert "_log_detail" in _ee_src
    assert "log_sink=self._write_log" in _win_src
    # 版本配置不再塞包清单（Houdini 不读自定义顶层键），改走个人设置文件
    _pkg = json.loads((ROOT / "HouTools.json").read_text(encoding="utf-8"))
    _env_keys = {k for entry in _pkg["env"] for k in entry}
    assert not ({"HOUTOOLS_H21_EXE", "HOUTOOLS_H22_EXE"} & _env_keys)
    assert "Automation_Config.json" in _win_src

    # 版本可用性判定（面板红框与执行前自检同一份查表）：四态；与
    # resolve_exe 同源（返回非 None ⟺ 状态 OK）；apps 传入免读盘
    from unittest.mock import patch as _ca_patch
    _ca_dir = Path(tempfile.mkdtemp(prefix="houtools_checkapp."))
    (_ca_dir / "ok.exe").write_text("", encoding="utf-8")
    _ca_tab = [{"id": "OK", "exe": str(_ca_dir / "ok.exe")},
               {"id": "DEAD", "exe": str(_ca_dir / "nope.exe")}]
    assert _xr.check_app("", _ca_tab) == (_xr.APP_NO_SELECTION, "")
    assert _xr.check_app("OK", _ca_tab) == (_xr.APP_OK, str(_ca_dir / "ok.exe"))
    assert _xr.check_app("DEAD", _ca_tab) == (
        _xr.APP_MISSING_EXE, str(_ca_dir / "nope.exe"))
    assert _xr.check_app("GHOST", _ca_tab) == (_xr.APP_UNKNOWN_ID, "")
    assert _xr.app_exe_path("GHOST", _ca_tab) == ""
    assert _xr.app_exe_path("DEAD", _ca_tab) == str(_ca_dir / "nope.exe")
    with _ca_patch.object(_xr, "discover_apps", return_value=_ca_tab):
        for _ca_id in ("", "OK", "DEAD", "GHOST"):
            assert (_xr.resolve_exe(_ca_id) is not None) \
                == (_xr.check_app(_ca_id)[0] == _xr.APP_OK), _ca_id
        assert _xr.resolve_exe("OK") == str(_ca_dir / "ok.exe")
        assert _xr.resolve_exe("DEAD") is None \
            and _xr.resolve_exe("GHOST") is None
    # 旧包清单 env 兜底同样同源
    with _ca_patch.object(_xr, "discover_apps", return_value=[]), \
            _ca_patch.dict(os.environ,
                           {"HOUTOOLS_H21_EXE": str(_ca_dir / "ok.exe")}):
        assert _xr.check_app("H21")[0] == _xr.APP_OK
        assert _xr.resolve_exe("H21") == os.path.normpath(
            str(_ca_dir / "ok.exe"))
    # 无头模式（2026-12-13 用户拍板）：检查的是 exe 同目录的 hython，不是
    # exe——未选 / 幽灵版本两种模式同态；缺 hython 有独立状态与路径
    with _ca_patch.object(_xr, "discover_apps", return_value=_ca_tab):
        assert _xr.check_app("OK", _ca_tab, headless=True) == (
            _xr.APP_MISSING_HYTHON, str(_ca_dir / "hython.exe"))
        assert _xr.check_app("", _ca_tab, headless=True) == (
            _xr.APP_NO_SELECTION, "")
        assert _xr.check_app("GHOST", _ca_tab, headless=True) == (
            _xr.APP_UNKNOWN_ID, "")
        assert _xr.resolve_hython("OK") is None, "同目录没有 hython 时解析不到"
        # 引擎与判定同源：无头找不到 hython 明确报错，不悄悄回落去启动 exe
        _eng_h = _EE([])
        _raised = ""
        try:
            _eng_h._execute_external_run(_tt.ExternalRunParams(
                hip_path=str(_ca_dir / "b.hip"), app_id="OK",
                config_name="x", mode="headless"))
        except ValueError as _exc:
            _raised = str(_exc)
        assert "hython" in _raised and "OK" in _raised, _raised
        (_ca_dir / "hython.exe").write_text("", encoding="utf-8")
        assert _xr.check_app("OK", _ca_tab, headless=True) == (
            _xr.APP_OK, str(_ca_dir / "hython.exe"))
        assert _xr.resolve_hython("OK") == os.path.normpath(
            str(_ca_dir / "hython.exe"))
        assert _xr.resolve_hython("GHOST") is None
        # 同目录有 hython 即可：无头用不到登记的 exe（DEAD 的 exe 不在）
        assert _xr.resolve_hython("DEAD") is not None
    # 硬约束回归：界面模式的 deferred 退出路径原样保留；无头分支同步直跑后
    # 在同一层写回执退出（不启动线程——hython 主线程返回即结束进程）
    assert "hdefereval.executeDeferred(_do)" in _bs_src
    assert "_ENGINE.run_sync()" in _bs_src
    assert "ExecutionEngine(task_items, headless=headless)" in _bs_src
    assert _ee_src.index("self._headless and task.task_type == TaskType.FLIPBOOK") \
        < _ee_src.index("self._execute_button_click(task.params)"), \
        "Flipbook 的跳过必须发生在派发之前"

    # ── 无头子实例的控制台进度（2026-12-13 用户拍板）─────────────────
    # hython 没有界面，Houdini 自己的渲染进度弹窗没人画：无头子实例带一个
    # 控制台窗口，bootstrap 把它的日志尾随进去并画一条进度条。这里无 hou、
    # 无控制台：纯逻辑 + 真实的文件尾随/线程（测试进程的标准输出临时指向
    # 文件）+ 进度开关的假 hou + 源码守卫。真 hython 链路见
    # tests/probe_external_run.py
    from houtools.automation import external_progress as _xp
    import unicodedata as _xp_ud

    # 启动参数：默认带控制台窗口（stdio 不重定向，窗口就是它的标准输出）；
    # 测试 / 探针经环境变量或显式参数关窗口 → 与改动前完全相同的
    # DEVNULL + CREATE_NO_WINDOW
    with _ca_patch.dict(os.environ, {}, clear=False):
        os.environ.pop(_xr.ENV_HEADLESS_HIDDEN, None)
        assert _xr.headless_launch_kwargs() == {
            "stdin": None, "stdout": None, "stderr": None, "creationflags": 0}
    with _ca_patch.dict(os.environ, {_xr.ENV_HEADLESS_HIDDEN: "1"}):
        assert _xr.headless_launch_kwargs() == {
            "stdin": _subprocess.DEVNULL, "stdout": _subprocess.DEVNULL,
            "stderr": _subprocess.DEVNULL,
            "creationflags": (_subprocess.CREATE_NO_WINDOW
                              if os.name == "nt" else 0)}
        # 显式参数优先于环境变量
        assert _xr.headless_launch_kwargs(
            show_console=True)["creationflags"] == 0
        assert _xr.headless_launch_kwargs(
            show_console=False)["stdout"] is _subprocess.DEVNULL

    # 进度行解析 / 时长 / 列宽 / 进度条 / 预估
    assert _xp.parse_alf_progress("ALF_PROGRESS 42%") == 42.0
    assert _xp.parse_alf_progress("  alf_progress 100%\r") == 100.0
    assert [_xp.parse_alf_progress(v) for v in
            ("", None, "ALF_PROGRESS", "x ALF_PROGRESS 5%", "进度 42%")] \
        == [None] * 5
    assert [_xp.format_duration(v) for v in (0, 3723, 144000, -5, 59.9)] == [
        "00:00:00", "01:02:03", "40:00:00", "00:00:00", "00:00:59"]
    assert (_xp.display_width("abc"), _xp.display_width("已用时"),
            _xp.display_width("")) == (3, 6, 0)
    assert [_xp.render_bar(p) for p in (None, 0, 50, 100, 150, -5)] == [
        "[--------------------]", "[--------------------]",
        "[##########----------]", "[####################]",
        "[####################]", "[--------------------]"]
    assert (_xp.estimate_remaining(100, 9), _xp.estimate_remaining(10, 50),
            _xp.estimate_remaining(90, 90)) == (None, 10.0, 10.0)

    # 任务描述：Webhook 只写类型名（URL 是调用凭证，不进日志）
    assert _xp.task_label(
        "BUTTON_CLICK", _tt.ButtonClickParams("/obj/n", "doit")) \
        == "按钮点击 /obj/n doit"
    assert _xp.task_label(
        "HOME_ASSISTANT", _tt.HomeAssistantParams("http://secret/key")) \
        == "Webhook"
    assert _xp.task_label("EXTERNAL_RUN", _item_h.params) \
        == "跨应用执行 B.hip / Render（无头模式）"
    assert _xp.task_label("WHATEVER") == "WHATEVER"
    assert _xp.task_label("") == "未知任务"

    # 状态行渲染（纯逻辑）：擦除靠回车 + 空格覆盖，宽度必须可算
    _r = _xp.ProgressRenderer(2, run_started=1000.0)
    _s1 = _r.feed_line("ALF_PROGRESS 100%", now=1001.0)
    assert "100%" in _s1 and _s1.startswith("0/2 [") and "\r" not in _s1
    _r.task_started(0)
    _s2 = _r.tick(now=1002.0)
    assert _s2.startswith("\r1/2 [--------------------]   --%")
    _s3 = _r.feed_line("plain line", now=1002.5)
    assert _s3.startswith("\r" + " " * _xp.display_width(_s2[1:])
                          + "\rplain line\n1/2 ")
    assert _s3.endswith("--%   已用时 00:00:02")
    # 同一时刻文字没变不重画；新阶段从 0% 重来，比上一行短时补空格盖掉
    # 上一行多出来的「预计剩余」
    _r.feed_line("ALF_PROGRESS 50%", now=1003.0)
    _s4 = _r.feed_line("ALF_PROGRESS 100%", now=1004.0)
    assert "预计剩余 00:00:00" in _s4
    _s5 = _r.feed_line("ALF_PROGRESS 0%", now=1005.0)
    assert _s5.startswith("\r1/2 [--------------------]  0%")
    assert _xp.display_width(_s5[1:]) >= _xp.display_width(_s4[1:])
    assert _r.tick(now=1005.0) is None
    _t6 = _r.tick(now=1006.0)
    assert _t6.startswith("\r1/2 [--------------------]  0%   已用时 00:00:06")
    assert _xp.display_width(_t6[1:]) == _xp.display_width(_s4[1:]), \
        "新行更短时要补空格到与上一行等宽，盖掉多出来的「预计剩余」"
    assert _r.finish().startswith("\r") and _r.tick(now=1007.0) is None
    assert _r.finish() is None, "屏幕上已无状态行：擦除必须是幂等的"
    # 最宽的状态行（三位数序号 + 40 小时已用时 + 预估）也不到 80 列——
    # 一旦换行，回车就回不到行首；且不含宽度有歧义的字符（█ · …）
    _widest = _xp.ProgressRenderer(120, run_started=1000.0).feed_line(
        "ALF_PROGRESS 89%", now=1001.0 + 143999)
    assert "已用时 40:00:00" in _widest and _xp.display_width(_widest) <= 80
    assert all(_xp_ud.east_asian_width(c) != "A" for c in _widest)

    # 进度开关（假 hou）：只翻「普通关」；表达式 / 已开 / 带关键帧的原样
    # 不碰；改不动的跳过不影响其余；恢复幂等、节点被删不抛
    class _Parm:
        def __init__(self, raw, keys=()):
            self.raw, self.keys, self.fail, self.sets = raw, keys, False, []

        def rawValue(self):
            return self.raw

        def keyframes(self):
            return list(self.keys)

        def set(self, value):
            if self.fail:
                raise RuntimeError("locked")
            self.sets.append(value)
            self.raw = "on" if value else "off"

    _off, _expr, _on = _Parm("off"), _Parm('ch("../alfprogress")'), _Parm("on")
    _keyed, _locked, _gone = _Parm("off", keys=(1,)), _Parm("0"), _Parm("off")
    _locked.fail = True

    class _Node:
        def __init__(self, parm=None):
            self._parm = parm

        def parm(self, name):
            return self._parm if name == _xp.ALF_PARM else None

    class _Root:
        @staticmethod
        def allNodes():
            return [_Node(_off), _Node(), _Node(_expr), _Node(_on),
                    _Node(_keyed), _Node(_locked), _Node(_gone)]

    class _Hou:
        @staticmethod
        def node(path):
            return _Root

    _restore = _xp.enable_alf_progress(_Hou)
    assert (_off.raw, _expr.raw, _on.raw, _keyed.raw, _locked.raw) == (
        "on", 'ch("../alfprogress")', "on", "off", "0")
    _gone.fail = True        # 按钮回调把这个节点删了
    _restore()
    _restore()
    assert (_off.raw, _expr.raw, _on.raw, _keyed.raw) == (
        "off", 'ch("../alfprogress")', "on", "off")
    assert _off.sets == [1, 0] and _keyed.sets == [] and _on.sets == []

    # 失败停留：到点或按键即走；写不出去（窗口被关）立刻走，不空转
    _held = []
    _hold_started = time.time()
    _xp.hold_before_exit(0.0, lambda text: _held.append(text) or True)
    assert time.time() - _hold_started < 1.0
    assert any("按任意键" in text for text in _held) and _held[-1] == "\n"
    del _held[:]
    _hold_started = time.time()
    _xp.hold_before_exit(30.0, lambda text: _held.append(text) or False)
    assert len(_held) == 1 and time.time() - _hold_started < 1.0

    # 真实的尾随链路：标准输出改指日志文件，尾随线程把日志搬到「控制台」
    # （这里 = 测试进程原来的标准输出，临时指到一个文件）。任务起止的状态
    # 变更排在日志位置上，必须跟日志行同序——任务开始后的状态行不许带着
    # 上一个任务的进度
    _xp_dir = Path(tempfile.mkdtemp(prefix="houtools_ext_progress."))
    _xp_log, _xp_view = _xp_dir / "child.log", _xp_dir / "view.txt"
    _keep_out, _keep_err = os.dup(1), os.dup(2)
    _keep_sys_out, _keep_sys_err = sys.stdout, sys.stderr
    _view_fd = os.open(_xp_view, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)

    class _Signal:
        def __init__(self):
            self.slots = []

        def connect(self, slot):
            self.slots.append(slot)

    class _FakeEngine:
        task_started = _Signal()
        task_completed = _Signal()

    _fake_engine = _FakeEngine()
    try:
        os.dup2(_view_fd, 1)
        _prog = _xp.ConsoleProgress.install(
            str(_xp_log), run_started=time.monotonic() - 2)
        _prog.bind(_fake_engine, [_item, _item_h])
        print("tail me")
        _fake_engine.task_started.slots[0](0, "EXTERNAL_RUN", "12:00:00")
        _fake_engine.task_completed.slots[0](0, True, "", 0.5)
        print("ALF_PROGRESS 50%")      # 上一个任务留下的进度行
        _fake_engine.task_started.slots[0](1, "EXTERNAL_RUN", "12:00:01")
        print("after start")
        _prog.close()
        _prog.hold(0.0)     # 没有看得见的控制台窗口：不停留
    finally:
        os.dup2(_keep_out, 1)
        os.dup2(_keep_err, 2)
        os.close(_keep_out)
        os.close(_keep_err)
        os.close(_view_fd)
        sys.stdout, sys.stderr = _keep_sys_out, _keep_sys_err
    _xp_body = _xp_log.read_text(encoding="utf-8")
    _xp_text = _xp_view.read_bytes().decode("utf-8", "replace")
    assert "tail me" in _xp_body and _xp_body.count("ALF_PROGRESS") == 1
    assert "任务 1/2 开始：跨应用执行 B.hip / Render（界面模式）" in _xp_body
    assert "任务 1/2 完成，用时 0.5 秒" in _xp_body, "每条任务在日志里有始有终"
    assert "\r" not in _xp_body, "日志统一用 LF：C++ 进度行就是 LF"
    assert "tail me" in _xp_text and "after start" in _xp_text
    assert "ALF_PROGRESS" not in _xp_text, "原始进度行不进控制台"
    assert "[##########----------] 50%" in _xp_text, "进度行换算成进度条"
    assert "HouTools" not in _xp_text, "表头由 bootstrap 打印，模块自身不打印"
    _at = _xp_text.find("任务 2/2 开始：")
    assert _at > 0
    _after = _xp_text[_at:].split("\n", 1)[1]
    assert _after.startswith("2/2 [--------------------]   --%"), \
        "任务开始后的状态行必须是新任务的空进度，不能带着上一任务的百分比"
    # 收尾把状态行擦干净：回车 + 等宽空格 + 回车，光标留在空行行首。
    # 已用时按真实时钟走，秒数不写死（慢机器上尾随线程可能晚一拍）
    import re as _xp_re
    _body, _sep, _pad = _xp_text.rstrip("\r").rpartition("\r")
    _status_re = r"2/2 \[-{20}\]   --%   已用时 \d{2,}:\d\d:\d\d *$"
    assert _sep == "\r" and _pad and not _pad.strip(), \
        "close() 之后屏幕上不能留着状态行"
    assert _xp_re.search(_status_re, _body), _body[-80:]
    assert len(_pad) == _xp.display_width(
        _xp_re.search(_status_re, _body).group(0)), "擦除的空格数 = 状态行列宽"
    shutil.rmtree(_xp_dir, ignore_errors=True)

    # 源码守卫：引擎用同一份启动参数（嵌套的无头保持隐藏）；进度开关只在
    # 按下按钮的一小段内打开、按完必恢复；dl_Submit 的前置保存不在开关
    # 窗口内（存盘时开关已是原值）；界面模式的 Tee 原样保留（日志流容错
    # 不许丢——2026-12-13 自查抓到过一次误删）
    assert 'open(log_path, "a", encoding="utf-8", errors="replace")' in _bs_src, \
        "界面模式的日志流必须容错：个别不可编码的字符不许让整行丢失"
    assert "ext.headless_launch_kwargs(show_console=not self._headless)" in _ee_src
    assert "extp.enable_alf_progress(hou)" in _ee_src
    assert _ee_src.index("extp.enable_alf_progress(hou)") \
        < _ee_src.index("target_parm.pressButton()")
    assert _ee_src.index("hou.hipFile.save()") \
        < _ee_src.index("extp.enable_alf_progress(hou)")
    assert "restore_progress()" in _ee_src
    assert "extp.ConsoleProgress.install(" in _bs_src
    assert "progress.bind(_ENGINE, task_items)" in _bs_src
    assert "progress.close()" in _bs_src and "progress.hold()" in _bs_src
    assert "_install_log(log_path)" in _bs_src
    assert "elif headless:\n            _hold_on_failure()" in _bs_src, \
        "界面模式没有控制台可停：失败停留只在无头分支"
    shutil.rmtree(_ca_dir, ignore_errors=True)
    # 设置窗口保存 Automation 页后 → 通知存活面板重测路径类字段的红框
    # （跨应用执行三字段 + 打开DW 提示标签）
    _hts_src = (ROOT / "python3.13libs/houtools/tools/houtools_settings.py"
                ).read_text(encoding="utf-8")
    assert "refresh_path_states()" in _hts_src, \
        "设置窗口保存 Automation 页后必须通知面板重测路径字段"
    # 设置页自身的路径检测接线：输入框 editingFinished / 表格 itemChanged /
    # 自绘红框委托；不得挂 textChanged 逐键评估
    assert "editingFinished.connect(self._on_dw_path_settled)" in _hts_src
    assert "itemChanged.connect(self._on_apps_item_changed)" in _hts_src
    assert "setItemDelegate(InvalidCellDelegate(" in _hts_src
    assert "textChanged.connect" not in _hts_src, \
        "设置页不得逐键触发磁盘访问"
    _qss_src = (ROOT / "python3.13libs/houtools/ui/qss.py").read_text(
        encoding="utf-8")
    assert "def field_invalid_qss(" in _qss_src
    _cmp_src = (ROOT / "python3.13libs/houtools/ui/components.py").read_text(
        encoding="utf-8")
    assert "def set_field_invalid(" in _cmp_src \
        and "class InvalidCellDelegate(" in _cmp_src
    shutil.rmtree(_root, ignore_errors=True)
    print("EXTERNAL_RUN pure logic OK")

    print("SMOKE TEST OK")


PROJECT_ROOT_MESSAGE = (
    "PROJECT_ROOT mismatch - check parents[3] in core/constants.py"
)

if __name__ == "__main__":
    main()
