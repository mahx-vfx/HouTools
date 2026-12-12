"""End-to-end probe for Automation cross-application execution (EXTERNAL_RUN).

Dev-only tool (tests/ is not shipped).  Acts as the host project "A" and lets
the real ``ExecutionEngine._execute_external_run`` launch the real bootstrap
in a child process, then checks the receipt, the child log and the task
order.  Run it after touching the launch / wait / exit chain
(execution_engine.py, external_run.py, external_bootstrap.py) or the task
dispatch rules, before opening a GUI session.

MUST run in hython with an isolated preference directory, and the value has
to carry the __HVER__ placeholder or Houdini silently ignores it (see
probe_hdaindex.py):

    HOUDINI_USER_PREF_DIR="<scratch>/pref___HVER__" "<Houdini>/bin/hython.exe" \\
        tests/probe_external_run.py "<Houdini>/bin/houdinifx.exe" [headless|gui]

The version under test is the one that owns the given exe; the child is
launched exactly the way the panel launches it (same command, env, stdio and
window flags).  ``headless`` (default) runs the child on that install's
hython.  ``gui`` really opens a Houdini window that closes by itself - run it
only where a window may appear.

Nothing touches real projects or settings: the project, the Automation config
and the app table all live in a temp directory, and the "farm submit" button
is a plain callback that only prints (no farm is contacted).  The Webhook task
points at a closed local port on purpose: it must be *attempted and fail*,
which proves the queue keeps going after a failure.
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


def build_project(work, mode):
    """Temp project with two print-only buttons + an Automation config."""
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
    hip = os.path.join(proj, "probe.hip").replace("\\", "/")
    hou.hipFile.save(hip)

    tasks = [
        {"type": "BUTTON_CLICK", "enabled": True,
         "params": {"node_path": "/obj/probe", "parm_name": "doit"}},
        # gui 模式不跑真翻转本（会真的拍屏）：置为禁用，只回归启动/等待/回执
        {"type": "FLIPBOOK", "enabled": mode == "headless", "params": {}},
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
    return proj, hip


def check_result(proj, hip, saved_mtime, mode):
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

    expected = {"headless": (3, 1, 1), "gui": (3, 1, 0)}[mode]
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
    return failures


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

        proj, hip = build_project(work, mode)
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
        started = time.time()
        engine._execute_external_run(ExternalRunParams(
            hip_path=hip, app_id="PROBE", config_name="probe", mode=mode))
        print("probe: host returned after %.1fs" % (time.time() - started))
        failures = check_result(proj, hip, saved_mtime, mode)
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
