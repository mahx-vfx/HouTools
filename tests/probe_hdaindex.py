"""A/B probe for the houdinihelp AssetIndexer x Whoosh commit race.

Dev-only tool (tests/ is not shipped).  Each trial builds a fresh in-memory
Whoosh index, loads and unloads two recipe libraries the way HouTools does,
and counts index threads that died with the AssertionError from
whoosh/filedb/filestore.py save_toc.  Run it before and after touching the
HDA-session paths in recipelib/store.py or core/hdaindex.py.

MUST run in hython with an isolated preference directory, and the value has
to carry the __HVER__ placeholder or Houdini silently ignores it:

    HOUDINI_USER_PREF_DIR="<scratch>/pref___HVER__" "<Houdini>/bin/hython.exe" \\
        tests/probe_hdaindex.py <variant> <trials> <fix 0|1>

    variant   burst          load both libraries after the startup full index
              overlap        load both while the startup full index is running
              commit         load both the instant the startup full index commits
              forced-<v>     same as <v>, but every index writer sleeps between
                             reading the generation and taking the write lock
                             (simulates a GIL preemption in exactly that spot)
    fix       0 = old HouTools behaviour (back-to-back hou.hda.installFile)
              1 = current code path (store.ensure_libraries_installed /
                  hdaindex.Pacer)

Headless measured on 2026-11-28: old 13/60 and 8/40 crashes on burst
(H22.0.429) and 17/40 (H21.0.440); current code 0 in every variant.  A
leaked write lock kills the index for the rest of a real session, so every
trial swaps in a new RamStorage even though a session only ever gets one.
NOTE: this probe is headless, so it cannot catch GUI-only failure modes of
the pacing itself (v1's sleep-only waits starved the indexer threads in the
H21 GUI session) - real-session startup must be verified separately.
"""

import collections
import os
import shutil
import sys
import tempfile
import threading
import time

N_LIBS = 2

_crashes = []
_other = collections.Counter()


def _hook(args):
    where = ""
    tb = args.exc_traceback
    while tb is not None:
        where = "%s:%s" % (tb.tb_frame.f_code.co_filename.split("\\")[-1],
                           tb.tb_lineno)
        tb = tb.tb_next
    if args.exc_type is AssertionError and where.endswith("filestore.py:211"):
        _crashes.append(args.thread.name)
    else:
        _other["%s %s %s" % (args.thread.name, args.exc_type.__name__,
                             where)] += 1


def check_isolated(pref_dir, version):
    """Abort unless the preference directory is not Houdini's HOME default.

    A missing __HVER__ makes Houdini print one EnvControl line and fall back
    to the real preference directory, which this probe must never touch.
    """
    pref = pref_dir.replace("\\", "/").rstrip("/").lower()
    major, minor = version.split(".")[:2]
    home_default = "%s/houdini%s.%s" % (
        os.path.expanduser("~").replace("\\", "/"), major, minor)
    if not pref or pref == home_default.lower():
        sys.exit("refusing to run against the default preference directory "
                 "%r; set HOUDINI_USER_PREF_DIR to a scratch directory and "
                 "keep the __HVER__ placeholder in it" % pref_dir)


def make_libs(tmp, hou):
    """Two recipe (data category) libraries, one definition each."""
    src = hou.text.expandString("$HFS/houdini/otls/OPlibRecipe.hda")
    data_cat = hou.dataNodeTypeCategory().name()
    defns = [d for d in hou.hda.definitionsInFile(src)
             if d.nodeTypeCategory() is not None
             and d.nodeTypeCategory().name() == data_cat]
    assert defns, "no data-category definitions in the factory recipes"
    paths = []
    for i in range(N_LIBS):
        path = os.path.join(tmp, "lib%d" % i, "probe%d.hda" % i)
        path = path.replace("\\", "/")
        os.makedirs(os.path.dirname(path))
        defns[i].copyToHDAFile(path, new_name="houtools_probe_%d" % i)
        paths.append(path)
    return paths


def live(api):
    return any(t.is_alive() for t in api.asset_indexer_threads)


def settle(api):
    while live(api):
        time.sleep(0.002)
    del api.asset_indexer_threads[:]


def force_window(seconds=0.03):
    """Make every writer sleep between `toc = for_index.toc` and the lock."""
    import whoosh.index as widx
    orig = widx.Index.storage

    def slow_storage(self):
        time.sleep(seconds)
        return orig(self)

    widx.Index.storage = slow_storage


def main():
    import hou
    check_isolated(hou.getenv("HOUDINI_USER_PREF_DIR"),
                   hou.applicationVersionString())
    variant = sys.argv[1] if len(sys.argv) > 1 else "burst"
    trials = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    fix = len(sys.argv) > 3 and sys.argv[3] == "1"

    import houdinihelp.api as api
    api.initialize()              # headless: no automatic indexing
    api.setup_asset_indexing()    # what the GUI session does at startup
    kind = variant.replace("forced-", "")
    if kind not in ("burst", "overlap", "commit"):
        sys.exit("unknown variant %r" % variant)
    if variant.startswith("forced-"):
        force_window()

    store = pacer = None
    if fix:
        sys.path.insert(0, os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "python3.13libs"))
        from houtools.recipelib import store
        from houtools.core import hdaindex
        pacer = hdaindex.Pacer

    threading.excepthook = _hook
    commit_now = None
    if kind == "commit":
        import whoosh.writing as wwriting
        orig_commit = wwriting.IndexWriter.commit
        commit_now = threading.Event()

        def commit_hook(self):
            # first commit of the trial = the startup full index committing
            if threading.current_thread() is not threading.main_thread() \
                    and not commit_now.is_set():
                commit_now.set()
            orig_commit(self)

        wwriting.IndexWriter.commit = commit_hook

    tmp = tempfile.mkdtemp(prefix="houtools_probe_hdaindex.")
    try:
        paths = make_libs(tmp, hou)

        def load():
            if fix:
                store.ensure_libraries_installed([tmp])
            else:
                for path in paths:
                    hou.hda.installFile(path)

        def unload():
            pac = pacer() if fix else None
            for path in paths:
                if pac is not None:
                    pac.wait()
                hou.hda.uninstallFile(path)

        first_index = None
        load_seconds = []
        for trial in range(trials):
            from whoosh.filedb.filestore import RamStorage
            api.ram_index = RamStorage().create_index(
                api.get_pages().indexer().searchables.schema())
            n0 = len(_crashes)
            if commit_now is not None:
                commit_now.clear()
            api.asset_indexing_event(None)       # startup full index
            if kind == "burst":
                t0 = time.perf_counter()
                settle(api)
                if trial == 0:
                    first_index = time.perf_counter() - t0
            elif kind == "commit":
                commit_now.wait(180)
            t0 = time.perf_counter()
            load()
            load_seconds.append(time.perf_counter() - t0)
            if kind == "burst":
                settle(api)
            unload()
            settle(api)
            if len(_crashes) != n0:
                # leaked lock: nothing else can commit, restart from clean
                for path in paths:
                    try:
                        hou.hda.uninstallFile(path)
                    except hou.OperationFailed:
                        pass
            leftovers = [p for p in hou.hda.loadedFiles()
                         if os.path.basename(p.replace("\\", "/")) in
                         ("probe%d.hda" % i for i in range(N_LIBS))]
            assert not leftovers, "trial left libraries loaded: %s" % leftovers
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("VARIANT=%s FIX=%d trials=%d crashes=%d other_exceptions=%d"
          % (variant, int(fix), trials, len(_crashes), sum(_other.values())))
    for key, count in _other.most_common(5):
        print("  other:", count, key)
    if first_index is not None:
        print("  startup full index: %.2fs" % first_index)
    if load_seconds:
        print("  load() seconds: min %.3f max %.3f"
              % (min(load_seconds), max(load_seconds)))
    print("  RESULT:", "CRASHED" if _crashes else "no crash")


if __name__ == "__main__":
    main()
