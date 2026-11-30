"""Headless probe: drive the real sidebar two-stage gesture with synthetic
QMouseEvents through the REAL eventFilter path (smoke test only calls the
transitions directly). Reproduces the reported "collapsed rail can't be
pulled open" flow and prints a full trace.

Run:  python tests/probe_sidebar_pull.py
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python3.13libs"))

os.environ.setdefault("HOUTOOLS_SETTINGS_DIR",
                      str(Path(os.environ.get("TEMP", "/tmp"))
                            / "houtools_probe_cfg"))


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

from PySide6.QtCore import (QEvent, QObject, QPoint, QPointF, Qt)  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from houtools.home import window as hw  # noqa: E402

app = QApplication.instance() or QApplication([])
win = hw.HomeWindow()
win.resize(900, 700)
win.show()
app.processEvents()

handle = win._splitter.handle(1)
assert handle is not None, "handle(1) 不存在（未布局）"
print("filter installed:", win._split_handle is handle)

origin_x = win._splitter.mapToGlobal(QPoint(0, 0)).x()
hg = handle.mapToGlobal(QPoint(0, 0))
hcx = hg.x() + handle.width() / 2.0
hcy = hg.y() + handle.height() / 2.0


class Spy(QObject):
    """安装在 HomeWindow 过滤器之后 → 先于它收到事件，记录全部事件流。"""

    def __init__(self):
        super().__init__()
        self.seen = {}

    def eventFilter(self, obj, event):
        t = event.type()
        self.seen[t] = self.seen.get(t, 0) + 1
        if t in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                 QEvent.Type.MouseMove, QEvent.Type.HoverMove,
                 QEvent.Type.MouseMove):
            info = ""
            if t == QEvent.Type.MouseMove:
                info = f" buttons={int(event.buttons())}"
            print(f"  [ev] {t.name}{info}")
        return False


_spy = Spy()
handle.installEventFilter(_spy)

_orig_step = hw.HomeWindow._split_step


def _spy_step(self, desired):
    r = _orig_step(self, desired)
    print(f"  [step] desired={desired:.1f} regime={self._split_regime}"
          f" fire_base={self._split_fire_desired} tracking={self._split_tracking}"
          f" -> fired={r}")
    return r


hw.HomeWindow._split_step = _spy_step


def send(etype, gx, pressed):
    """忠实模拟真实投递链序：对象事件过滤器先于目标 handler。

    （直接 QApplication.sendEvent 的 MouseMove 会绕过对象过滤器——实测
    Press/Release 走过滤器而 MouseMove 不走，无法用于模拟真实链序。）"""
    gp = QPointF(gx, hcy)
    lp = QPointF(gx - hg.x(), hcy - hg.y())
    buttons = Qt.MouseButton.LeftButton if pressed else Qt.MouseButton.NoButton
    btn = (Qt.MouseButton.LeftButton
           if etype == QEvent.Type.MouseButtonPress else Qt.MouseButton.NoButton)
    ev = QMouseEvent(etype, lp, gp, btn, buttons, Qt.KeyboardModifier.NoModifier)
    consumed = win.eventFilter(handle, ev)      # HomeWindow 的过滤器
    if not consumed:
        handle.event(ev)                        # 未消费 → 目标自身处理
    app.processEvents()
    return win._sidebar.width()


def state(tag):
    print(f"  == {tag}: width={win._sidebar.width()} "
          f"sizes={win._splitter.sizes()} max={win._sidebar.maximumWidth()} "
          f"compact={win._sidebar._compact} "
          f"regime={getattr(win, '_split_regime', '?')} "
          f"fire_base={getattr(win, '_split_fire_desired', '?')} "
          f"tracking={getattr(win, '_split_tracking', '?')}")


print("\n=== A. 展开态 → 左推收拢 ===")
state("init")
w = send(QEvent.Type.MouseButtonPress, hcx, True)
state("press")
gx = hcx
step = 12.0
while gx > origin_x + 90:
    gx -= step
    w = send(QEvent.Type.MouseMove, gx, True)
state("drag-to-90")
send(QEvent.Type.MouseButtonRelease, gx, False)
state("release (期望 44 图标列)")

print("\n=== B. 同手势反向试探（不松手右拉，应无翻态）===")

print("\n=== C. 重新按下 → 右拉展开 ===")
state("pre-press")
w = send(QEvent.Type.MouseButtonPress, origin_x + 46, True)
state("press(在图标列手柄)")
gx = origin_x + 46
for target in (60, 70, 80, 90, 100, 110):
    gx = origin_x + target
    w = send(QEvent.Type.MouseMove, gx, True)
    print(f"  width after move to +{target}: {w}")
state("drag-to-110 (期望中途翻 176)")
send(QEvent.Type.MouseButtonRelease, gx, False)
state("release (期望停在 176)")

print("\n=== D. 连续翻态：收拢 → 同手势右拉展开 → 再收拢（一次按住往复）===")
send(QEvent.Type.MouseButtonPress, origin_x + 176 + 2, True)
gx = origin_x + 178
while gx > origin_x + 90:
    gx -= 20
    send(QEvent.Type.MouseMove, gx, True)
state("collapsed")
gx = origin_x + 90
while gx < origin_x + 160:
    gx += 10
    send(QEvent.Type.MouseMove, gx, True)   # 不松手右拉 → 应中途翻开并跟手
state("same-gesture re-expand (期望 ≥150 跟手)")
gx = origin_x + 160
while gx > origin_x + 100:
    gx -= 10
    send(QEvent.Type.MouseMove, gx, True)   # 再左推 → 应再收拢
state("same-gesture re-collapse (期望 44)")
send(QEvent.Type.MouseButtonRelease, gx, False)
state("release")
send(QEvent.Type.MouseButtonPress, origin_x + 46, True)
for target in (150, 170):
    send(QEvent.Type.MouseMove, origin_x + target, True)
send(QEvent.Type.MouseButtonRelease, origin_x + 170, False)
state("final (期望 170)")

print("\nPROBE DONE")
