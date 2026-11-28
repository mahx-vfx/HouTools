"""End-to-end offscreen-Qt validation of the event-loop driven install chain.

Runs in isolated hython with a real offscreen QApplication + exec loop, the
real houdinihelp asset indexer, and the real store.ensure_libraries_installed
(the GUI chain path).  Each trial: fresh RamStorage index, startup full index
event, load two recipe libraries through the chain, then unload them one
event-loop tick apart (same pacing).  Counts save_toc AssertionErrors and
measures how long the chain takes; the v1/v3 failure mode was the main
thread freezing on blocking waits, which cannot happen here by design -
this script verifies the chain completes and nothing crashes.  NOTE:
offscreen still cannot reproduce the H21 GUI HOM-lock semantics, so a real
Houdini startup remains the final gate.

    QT_QPA_PLATFORM=offscreen HOUDINI_USER_PREF_DIR="<scratch>/pref___HVER__" \
        hython tests/e2e_hdaindex_chain.py <trials>
"""
import collections
import os
import shutil
import sys
import tempfile
import threading
import time

import hou

# abort unless isolated (a missing __HVER__ makes Houdini silently fall back
# to the real preference directory - see tests/probe_hdaindex.py)
_pref = hou.getenv("HOUDINI_USER_PREF_DIR").replace("\\", "/").rstrip("/").lower()
_maj, _min = hou.applicationVersionString().split(".")[:2]
if not _pref or _pref == ("%s/houdini%s.%s" % (
        os.path.expanduser("~").replace("\\", "/"), _maj, _min)).lower():
    sys.exit("refusing to run against the default preference directory; "
             "set HOUDINI_USER_PREF_DIR with a __HVER__ placeholder")

TRIALS = int(sys.argv[1]) if len(sys.argv) > 1 else 8
N_LIBS = 2

_crashes = []
_other = collections.Counter()
_orig_hook = threading.excepthook


def _hook(args):
    if args.exc_type is AssertionError:
        tb, where = args.exc_traceback, ""
        while tb:
            where = "%s:%s" % (tb.tb_frame.f_code.co_filename, tb.tb_lineno)
            tb = tb.tb_next
        if where.endswith("filestore.py:211"):
            _crashes.append(args.thread.name)
            return
    _other[args.exc_type.__name__] += 1
    _orig_hook(args)


threading.excepthook = _hook

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "python3.13libs"))
os.environ.setdefault("HOUTOOLS_SETTINGS_DIR", tempfile.mkdtemp(
    prefix="houtools_e2e_cfg."))

from PySide6 import QtCore, QtWidgets  # noqa: E402

app = QtWidgets.QApplication(sys.argv)
import houdinihelp.api as api  # noqa: E402
from houtools.core import hdaindex  # noqa: E402
from houtools.recipelib import store  # noqa: E402

api.initialize()
api.setup_asset_indexing()

tmp = tempfile.mkdtemp(prefix="houtools_e2e_chain.")
src = hou.text.expandString("$HFS/houdini/otls/OPlibRecipe.hda")
data_cat = hou.dataNodeTypeCategory().name()
defns = [d for d in hou.hda.definitionsInFile(src)
         if d.nodeTypeCategory() is not None
         and d.nodeTypeCategory().name() == data_cat]
paths = []
for i in range(N_LIBS):
    p = os.path.join(tmp, "lib%d" % i, "e2e%d.hda" % i).replace("\\", "/")
    os.makedirs(os.path.dirname(p))
    defns[i].copyToHDAFile(p, new_name="houtools_e2e_%d" % i)
    paths.append(p)

from whoosh.filedb.filestore import RamStorage  # noqa: E402

state = {"trial": -1, "t_start": None, "durations": [], "unload_idx": 0}


def _loaded():
    return [p for p in hou.hda.loadedFiles()
            if os.path.basename(p) in ("e2e%d.hda" % i for i in range(N_LIBS))]


def _next_trial():
    state["trial"] += 1
    if state["trial"] >= TRIALS:
        _report()
        return
    api.ram_index = RamStorage().create_index(
        api.get_pages().indexer().searchables.schema())
    api.asset_indexing_event(None)          # startup full index
    state["t_start"] = time.perf_counter()
    store.ensure_libraries_installed([tmp])  # GUI chain, zero blocking
    state["unload_idx"] = 0
    QtCore.QTimer.singleShot(20, _pump)


def _unload_step():
    # one HDA event per tick, waiting for the indexer threads in between -
    # the same pacing the production chain uses
    if hdaindex.indexer_busy():
        QtCore.QTimer.singleShot(20, _unload_step)
        return
    if state["unload_idx"] >= N_LIBS:
        QtCore.QTimer.singleShot(20, _next_trial)
        return
    hou.hda.uninstallFile(paths[state["unload_idx"]])
    state["unload_idx"] += 1
    QtCore.QTimer.singleShot(20, _unload_step)


def _pump():
    if store.deferred_installs_pending() or len(_loaded()) < N_LIBS:
        QtCore.QTimer.singleShot(20, _pump)
        return
    if any(t.is_alive() for t in api.asset_indexer_threads):
        QtCore.QTimer.singleShot(20, _pump)
        return
    state["durations"].append(time.perf_counter() - state["t_start"])
    QtCore.QTimer.singleShot(20, _unload_step)


def _report():
    _timer.stop()
    leftovers = _loaded()
    shutil.rmtree(tmp, ignore_errors=True)
    durations = state["durations"]
    print("trials=%d crashes=%d other=%d leftovers=%d"
          % (TRIALS, len(_crashes), sum(_other.values()), len(leftovers)))
    if durations:
        print("  chain seconds: min %.2f max %.2f"
              % (min(durations), max(durations)))
    print("  RESULT:", "PASS" if (not _crashes and not leftovers
                                  and not _other) else "FAIL")
    app.quit()


_timer = QtCore.QTimer()
_timer.timeout.connect(lambda: None)   # keep the loop ticking for singleShots
_timer.start(200)
QtCore.QTimer.singleShot(0, _next_trial)
QtCore.QTimer.singleShot(900000, _report)   # hard cap 15 min
app.exec()
