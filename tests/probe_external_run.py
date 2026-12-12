"""End-to-end probe for Automation cross-application execution (EXTERNAL_RUN).

Dev-only tool (tests/ is not shipped).  Acts as the host project "A" and lets
the real ``ExecutionEngine._execute_external_run`` launch the real bootstrap
in a child process, then checks the receipt, the child log, the console view
and the task order.  Run it after touching the launch / wait / exit chain
(execution_engine.py, external_run.py, external_bootstrap.py,
external_progress.py) or the task dispatch rules, before opening a GUI session.

MUST run in hython with an isolated preference directory, and the value has
to carry the __HVER__ placeholder or Houdini silently ignores it (see
probe_hdaindex.py):

    HOUDINI_USER_PREF_DIR="<scratch>/pref___HVER__" "<Houdini>/bin/hython.exe" \\
        tests/probe_external_run.py "<Houdini>/bin/houdinifx.exe" [headless|gui]

The version under test is the one that owns the given exe; the child is
launched exactly the way the panel launches it, except that the headless
child is started with its console window suppressed
(``HOUTOOLS_EXT_HEADLESS_HIDDEN``): its console view then goes to the probe's
own stdout, which is pointed at a file for the duration of the run.  ``gui``
really opens a Houdini window that closes by itself - run it only where a
window may appear.

Nothing touches real projects or settings: the project, the Automation config
and the app table all live in a temp directory, and the "farm submit" button
is a plain callback that only prints (no farm is contacted).  The Webhook task
points at a closed local port on purpose: it must be *attempted and fail*,
which proves the queue keeps going after a failure.

Headless-only coverage on top of the receipt / order checks:

- a real File Cache SOP driven by a slow solver-free chain is saved by a
  BUTTON_CLICK task; the engine must turn the node's "Alfred Style Progress"
  toggle on for the press, so the C++ progress lines end up in the child log;
- the console view shows a bar that reaches 100% and never echoes the raw
  ``ALF_PROGRESS`` lines;
- the task that follows the cache must not inherit its 100% (the tail thread
  reads the log every 0.25 s, so state changes are sequenced against the log);
- a failed run does not hold the console when nobody can see it.
"""

import glob
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CACHE_FRAMES = 10


def check_isolated(pref_dir, version):
    """Abort unless the preference directory is not Houdini's HOME default.

    A missing __HVER__ makes Houdini fall back to the real preference
    directory, which this probe must never touch.
    """
    pref = pref_dir.replace("\\", "/").rstrip("/").lower()
    major, minor = version.split(".")[:2]
    home_default = "%s/houdini%s.%s" % (
        os.path.expanduser("~").replace("\\", "/"), major, minor)
    if not pref or pref == home_default:
        sys.exit("refusing to run against the default preference directory "
                 "%r; set HOUDINI_USER_PREF_DIR to a scratch directory and "
                 "keep the __HVER__ placeholder in it" % pref_dir)


def _set_expression(parm, text):
    """Give a parm a constant through an expression (plain set() keeps one)."""
    import hou

    parm.deleteAllKeyframes()
    parm.setExpression(text, language=hou.exprLanguage.Hscript)


def _build_cache(geo, name, source, basedir):
    """A File Cache SOP over ``source`` with a short frame range in ``basedir``."""
    import hou

    cache = geo.createNode("filecache", name)
    cache.setInput(0, source)
    _set_expression(cache.parm("f1"), "1")
    _set_expression(cache.parm("f2"), str(CACHE_FRAMES))
    cache.parm("basedir").set(basedir.replace("\\", "/"))
    return cache


def build_project(work, mode):
    """Temp project: print-only buttons + a slow chain feeding a File Cache."""
    import hou

    proj = os.path.join(work, "proj")
    os.makedirs(proj)
    node = hou.node("/obj").createNode("null", "probe")
    group = node.parmTemplateGroup()
    for name in ("doit", "dl_Submit"):
        button = hou.ButtonParmTemplate(name, name)
        button.setScriptCallback("print('PROBE_PRESSED %s')" % name)
        button.setScriptCallbackLanguage(hou.scriptLanguage.Python)
        group.append(button)
    node.setParmTemplateGroup(group)

    # 每帧 0.25 秒的慢链路：缓存要跑出可见的逐帧进度，又不至于拖慢探针
    cache_geo = hou.node("/obj").createNode("geo", "probe_cache")
    slow = cache_geo.createNode("python", "slow")
    slow_group = slow.parmTemplateGroup()
    slow_group.append(hou.FloatParmTemplate("f", "f", 1, (1.0,)))
    slow.setParmTemplateGroup(slow_group)
    slow.parm("f").setExpression("$F", language=hou.exprLanguage.Hscript)
    slow.parm("python").set(
        "import time\n"
        "node = hou.pwd()\n"
        "geo = node.geometry()\n"
        "node.parm('f').eval()\n"
        "time.sleep(0.25)\n"
        "geo.createPoint()\n")
    cache = _build_cache(cache_geo, "cache", slow, os.path.join(proj, "cache"))
    cache_on = _build_cache(cache_geo, "cache_on", slow,
                            os.path.join(proj, "cache_on"))
    # 场景里本来就开着进度开关的节点：引擎不能把它关掉
    cache_on.parm("alfprogress").set(1)

    hip = os.path.join(proj, "probe.hip").replace("\\", "/")
    hou.hipFile.save(hip)

    tasks = [
        {"type": "BUTTON_CLICK", "enabled": True,
         "params": {"node_path": "/obj/probe", "parm_name": "doit"}},
        # gui 模式不跑真翻转本（会真的拍屏）：置为禁用，只回归启动/等待/回执
        {"type": "FLIPBOOK", "enabled": mode == "headless", "params": {}},
        {"type": "BUTTON_CLICK", "enabled": True,
         "params": {"node_path": cache.path(), "parm_name": "execute"}},
        {"type": "BUTTON_CLICK", "enabled": True,
         "params": {"node_path": "/obj/probe", "parm_name": "dl_Submit"}},
        {"type": "HOME_ASSISTANT", "enabled": True,
         "params": {"webhook_url": "http://127.0.0.1:9/probe"}},
        {"type": "FLIPBOOK", "enabled": False, "params": {}},
        {"type": "BUTTON_CLICK", "enabled": True,
         "params": {"node_path": "/obj/probe", "parm_name": "doit"}},
    ]
    cfg_dir = os.path.join(proj, "HouTools_cfg", "Automation_json")
    os.makedirs(cfg_dir)
    with open(os.path.join(cfg_dir, "probe.json"), "w", encoding="utf-8") as f:
        json.dump({"tasks": tasks, "rev": 1}, f)
    return proj, hip, cache.path(), cache_on.path()


def check_view(view_path, total):
    """The console view the headless child rendered into its inherited stdout."""
    failures = []
    with open(view_path, "rb") as f:
        view = f.read().decode("utf-8", "replace")
    print("VIEW " + json.dumps(
        [line.rstrip() for line in view.replace("\r", "\n").split("\n")],
        ensure_ascii=False)[:2400])
    from houtools.automation import external_progress

    if external_progress.CONSOLE_TITLE not in view:
        failures.append("console view has no header")
    if "ALF_PROGRESS" in view:
        failures.append("raw progress lines leaked into the console view")
    if "100%" not in view:
        failures.append("the bar never reached 100% in the console view")
    start = "任务 4/{} 开始：".format(total)
    end = "任务 4/{} 完成".format(total)
    at, stop = view.find(start), view.find(end)
    if at < 0 or stop < at:
        failures.append("console view lacks the start/end lines of task 4")
    else:
        segment = view[at:stop]
        if "4/{} ".format(total) not in segment or "--%" not in segment:
            failures.append("no fresh status line after task 4 started: %r"
                            % segment[-160:])
        if "100%" in segment:
            failures.append("task 4 inherited the previous task's 100%")
    for index, kind in ((3, "完成"), (5, "失败：")):
        if "任务 {}/{} {}".format(index, total, kind) not in view:
            failures.append("console view lacks the result line of task %d" % index)
    return failures


def check_result(proj, hip, saved_mtime, mode, cache_path, view_path):
    """Read the newest receipt + child log; return a list of failures."""
    failures = []
    receipts = sorted(
        glob.glob(os.path.join(proj, "HouTools_cfg", "Automation_runs", "*",
                               "result.json")),
        key=os.path.getmtime)
    if not receipts:
        return ["no result.json was written"]
    with open(receipts[-1], encoding="utf-8") as f:
        result = json.load(f)
    print("RESULT " + json.dumps(result, ensure_ascii=False, sort_keys=True))

    expected = {"headless": (4, 1, 1), "gui": (4, 1, 0)}[mode]
    got = (result.get("success"), result.get("fail"), result.get("skipped"))
    if result.get("status") != "completed" or got != expected:
        failures.append("expected (success, fail, skipped) = %r, got %r "
                        "(status %r)" % (expected, got, result.get("status")))

    log_path = result.get("log_path") or ""
    if not os.path.isfile(log_path):
        return failures + ["child log missing: %r" % log_path]
    with open(log_path, encoding="utf-8", errors="replace") as f:
        body = f.read()
    marks = [line.strip() for line in body.splitlines()
             if "PROBE_PRESSED" in line]
    print("LOG_MARKS " + json.dumps(marks))
    if marks != ["PROBE_PRESSED doit", "PROBE_PRESSED dl_Submit",
                 "PROBE_PRESSED doit"]:
        failures.append("button order wrong: %r" % marks)
    if "Manual" not in body:
        failures.append("update mode was not switched to Manual before load")
    if mode == "headless" and "已跳过 Flipbook" not in body:
        failures.append("the enabled Flipbook task was not skipped")
    if os.path.getmtime(hip) == saved_mtime:
        failures.append("dl_Submit did not save the hip before clicking")
    if mode != "headless":
        return failures

    total = 7
    if "ALF_PROGRESS 100%" not in body:
        failures.append("C++ progress lines did not reach the child log")
    if "任务 5/{} 失败：".format(total) not in body:
        failures.append("the child log does not record why task 5 failed")
    # File Cache 按 $HIP/geo 那套分层落盘（cache/v1/…），要数到最里层
    cache_dir = os.path.join(proj, "cache")
    written = sum(len(files) for _root, _dirs, files in os.walk(cache_dir))
    if written != CACHE_FRAMES:
        failures.append("the cache task wrote %r files, expected %d"
                        % (written, CACHE_FRAMES))
    return failures + check_view(view_path, total)


def check_engine_restores_toggle(hip, cache_path, cache_on_path):
    """In this hython session: the headless engine must restore what it flipped."""
    import hou
    from houtools.automation.execution_engine import ExecutionEngine
    from houtools.automation.task_types import ButtonClickParams, TaskItem, TaskType

    # 与 bootstrap 同款：载入前切 Manual，避免 load 当场重烤
    hou.setUpdateMode(hou.updateMode.Manual)
    hou.hipFile.load(hip, suppress_save_prompt=True)
    tasks = [TaskItem(TaskType.BUTTON_CLICK,
                      ButtonClickParams(cache_path, "execute"), True),
             TaskItem(TaskType.BUTTON_CLICK,
                      ButtonClickParams(cache_on_path, "execute"), True)]
    engine = ExecutionEngine(tasks, headless=True)
    engine.run_sync()
    values = (hou.node(cache_path).parm("alfprogress").rawValue(),
              hou.node(cache_on_path).parm("alfprogress").rawValue())
    print("TOGGLE_AFTER_ENGINE %r (success=%d fail=%d)"
          % (values, engine.success_count, engine.fail_count))
    if engine.success_count != 2:
        return ["in-process cache tasks did not both succeed"]
    if values[0].lower() not in ("off", "0", "false"):
        return ["the engine left the flipped progress toggle on: %r" % (values,)]
    if values[1].lower() not in ("on", "1", "true"):
        return ["the engine turned off a toggle that was on in the scene: %r" % (values,)]
    return []


def run_with_captured_stdout(action, capture_path):
    """Run ``action`` while this process's stdout is a file the child inherits."""
    saved = os.dup(1)
    capture_fd = os.open(capture_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    try:
        os.dup2(capture_fd, 1)
        action()
        sys.stdout.flush()
    finally:
        os.dup2(saved, 1)
        os.close(saved)
        os.close(capture_fd)


def main():
    import hou

    check_isolated(hou.getenv("HOUDINI_USER_PREF_DIR"),
                   hou.applicationVersionString())
    exe = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else ""
    mode = sys.argv[2] if len(sys.argv) > 2 else "headless"
    if not os.path.isfile(exe):
        sys.exit("usage: probe_external_run.py <houdini exe> [headless|gui]")
    if mode not in ("headless", "gui"):
        sys.exit("unknown mode %r (headless | gui)" % mode)
    if mode == "headless" and not os.path.isfile(
            os.path.join(os.path.dirname(exe), "hython.exe")):
        sys.exit("hython.exe not found next to %r" % exe)

    work = tempfile.mkdtemp(prefix="houtools_ext_probe.")
    try:
        # 应用级配置与数据目录都指到临时目录：必须在首个 houtools import
        # 之前设置（constants 在 import 期定值）
        settings = os.path.join(work, "settings")
        os.makedirs(settings)
        with open(os.path.join(settings, "Automation_Config.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"dw_exe_path": os.path.join(work, "no_such_dw.exe"),
                       "apps": [{"id": "PROBE", "exe": exe}]}, f)
        os.environ["HOUTOOLS_SETTINGS_DIR"] = settings
        # 无头子进程不弹控制台窗口：它的控制台视图写进探针给它的标准输出
        os.environ["HOUTOOLS_EXT_HEADLESS_HIDDEN"] = "1"

        proj, hip, cache_path, cache_on_path = build_project(work, mode)
        saved_mtime = os.path.getmtime(hip)
        hou.putenv("HIP", proj.replace("\\", "/"))

        # Houdini 只把 pythonX.<自身版本>libs 加进 sys.path：按解释器版本
        # 选入口（H21 走 python3.11libs 入口壳，其余走真身）
        libs = "python3.11libs" if sys.version_info[:2] == (3, 11) \
            else "python3.13libs"
        sys.path.insert(0, str(ROOT / libs))
        from houtools.automation.execution_engine import ExecutionEngine
        from houtools.automation.task_types import ExternalRunParams

        engine = ExecutionEngine([])
        print("probe: hou %s, mode=%s, exe=%s" % (
            hou.applicationVersionString(), mode, exe))
        view_path = os.path.join(work, "child_view.txt")
        started = time.time()
        run_with_captured_stdout(
            lambda: engine._execute_external_run(ExternalRunParams(
                hip_path=hip, app_id="PROBE", config_name="probe", mode=mode)),
            view_path)
        elapsed = time.time() - started
        print("probe: host returned after %.1fs" % elapsed)
        failures = check_result(proj, hip, saved_mtime, mode, cache_path,
                                view_path)
        # 有失败但没人看得见控制台：不允许停留（否则每个失败任务白等一分钟）
        if elapsed > 60:
            failures.append("the hidden headless child held the console for "
                            "%.0fs" % elapsed)
        if mode == "headless":
            failures += check_engine_restores_toggle(hip, cache_path,
                                                     cache_on_path)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        failures = ["host raised %s: %s" % (type(exc).__name__, exc)]
    finally:
        shutil.rmtree(work, ignore_errors=True)

    if failures:
        for item in failures:
            print("FAIL: " + item)
        print("PROBE FAILED (%d)" % len(failures))
        code = 1
    else:
        print("PROBE PASSED")
        code = 0
    sys.stdout.flush()
    hou.exit(code, suppress_save_prompt=True)


if __name__ == "__main__":
    main()
