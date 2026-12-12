"""批量打包子进程：在 hython 里循环处理全部工程（设计文档 §10）。

由 ``batch.run_batch`` 通过 ``hython <本文件绝对路径>`` 启动，ticket 路径经
环境变量 ``HOUTOOLS_PACKBATCH_TICKET`` 传入。

**单进程循环的依据**（spike 实测 H22.0.429）：损坏/不存在/截断 hip 全部抛
可捕获 ``OperationFailed``、进程存活、后续工程正常加载；进程启动 ~6.8s/次，
48 个工程单进程只付一次。

**每个工程的链路**：

    打开 HIP → 扫描依赖 → 应用打包方案（筛选）→ 执行行为规则
    → 预检 → 复制 → 改写参数 → HDA 内嵌 → 另存 → 写报告

**无人值守约束**：零文件/帧不存在等异常**只写报告不弹窗**；单个工程失败记录
并继续；进度走 stdout 行协议 ``HTPROGRESS {json}`` + 追加式
``progress.jsonl`` 双通道。

本文件同时被 H21（Python 3.11）与 H22（Python 3.13）执行，语法只用两者共有
的子集。
"""

import json
import os
import re
import sys
import time
import traceback


def _ensure_import_path():
    """正常情况下 HOUDINI_PATH 已把 pythonX.Ylibs 加进 sys.path。兜底把真身
    目录插进去，防止某些启动方式下包尚未可见。"""
    try:
        from houtools.package import batch  # noqa: F401
        return
    except ImportError:
        pass
    here = os.path.dirname(os.path.abspath(__file__))
    libs = os.path.dirname(os.path.dirname(here))
    if libs not in sys.path:
        sys.path.insert(0, libs)


_ensure_import_path()

from houtools.package import batch as _batch          # noqa: E402
from houtools.package import behavior as _behavior    # noqa: E402
from houtools.package import collect as _collect      # noqa: E402
from houtools.package import engine as _engine        # noqa: E402
from houtools.package import paths as _paths          # noqa: E402
from houtools.package import profile as _profile      # noqa: E402
from houtools.package import rules as _rules          # noqa: E402

_PROGRESS_PATH = ""


def _emit(index, state, **fields):
    """发一条进度：stdout 行协议 + 追加式 jsonl（双通道）。"""
    payload = {"index": index, "state": state, "t": round(time.time(), 2)}
    payload.update(fields)
    line = json.dumps(payload, ensure_ascii=False)
    print(_batch.PROGRESS_PREFIX + line, flush=True)
    if _PROGRESS_PATH:
        try:
            with open(_PROGRESS_PATH, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass


def _wait_if_paused(run_dir, poll_s=1.0, _sleep=time.sleep, _exists=None):
    """工程边界暂停（协作式，与取消同边界）。

    ``run_dir/pause.flag`` 存在 → 在此等待；GUI（batch_ui）只写/删标志文件，
    不打断正在跑的工程。返回是否发生过暂停（测试与日志用）。
    """
    exists = os.path.isfile if _exists is None else _exists
    flag = os.path.join(run_dir, "pause.flag")
    if not exists(flag):
        return False
    while exists(flag):
        _sleep(poll_s)
    return True


def _process_one(index, hip_path, ticket, profile, run_dir):
    """处理一个工程，返回 job dict。**不抛异常**——单个工程失败不影响队列。"""
    import hou

    started = time.time()
    job = {
        "index": index, "hip_path": hip_path, "state": _batch.STATE_PENDING,
        "stage": "", "detail": "", "error": "", "scanned": -1,
        "included": -1, "copied": -1, "bytes": -1, "report_path": "",
        "log_path": "", "elapsed": 0.0,
    }
    log_path = os.path.join(run_dir, "job_{:03d}.log".format(index + 1))
    job["log_path"] = log_path
    log_lines = []

    def _log(text):
        log_lines.append(text)
        print("[{}] {}".format(index + 1, text), flush=True)

    try:
        _emit(index, _batch.STATE_OPENING, stage="打开工程",
              detail="正在读取 HIP 文件")
        hou.hipFile.load(hip_path, suppress_save_prompt=True)
        hip_dir = hou.text.expandString("$HIP")
        # 切 Manual（2026-12-12 用户确认）：改写路径参数在 Automatic 下会
        # 把节点标 dirty，模拟/缓存类节点有被触发重算的风险；与单工程
        # 窗口（window._ensure_manual_update）、Automation 跨应用引导
        # （external_bootstrap）同款防御。子进程用完即弃，无需恢复。
        if hou.updateModeSetting() != hou.updateMode.Manual:
            hou.setUpdateMode(hou.updateMode.Manual)
            _log("更新模式已切为 Manual（避免改写路径触发重算）")
        _log("已加载 {}".format(hip_path))

        _emit(index, _batch.STATE_SCANNING, stage="扫描依赖",
              detail="正在扫描真实依赖")
        candidates, gather_stats = _collect.gather(
            hip_dir, include_output=False, deep_output=False)
        refs, resolve_stats = _collect.resolve(
            candidates, hip_dir, include_output=False)
        job["scanned"] = len(refs)
        _log("扫描到 {} 个引用（跳过统计 {}）".format(
            len(refs), {**gather_stats, **resolve_stats}))

        _emit(index, _batch.STATE_EVALUATING, stage="应用方案",
              detail="正在应用打包方案", scanned=len(refs))
        verdicts = _rules.evaluate_all(refs, profile, hip_dir)
        included = {i for i, v in enumerate(verdicts) if v.included}
        job["included"] = len(included)
        selections = _behavior.apply_behaviors(
            refs, profile, included, hip_dir)
        selected = _behavior.selected_map(selections)
        _log("方案命中 {} / {} 个资产".format(len(included), len(refs)))

        _emit(index, _batch.STATE_PREFLIGHT, stage="打包前检查",
              detail="正在计算布局", scanned=len(refs),
              included=len(included))
        # **包名在最外层（2026-12-12 用户拍板）**：<输出目录>/<包名>/
        # <序号_工程名>/ ——全队列共用一个包名目录；序号防同名 HIP（不同
        # 目录的 shot_v001.hip）与先后工程互相覆盖（实测 proj_b 曾覆盖
        # proj_a 的 package_log.txt）。包名并入 output_root 后引擎按空
        # 包名叠加（package_dir == output_root，is_within 会 normpath）。
        package_name = ticket.get("package_name") or _paths.PACKAGE_DIR
        shared_root = ticket.get("output_root") or ""
        if shared_root:
            stem = os.path.splitext(
                os.path.basename(hip_path.replace("\\", "/")))[0]
            output_root = os.path.join(shared_root, package_name,
                                       "{:03d}_{}".format(
                                           index + 1, stem or "job"))
            engine_pkg_name = ""     # 包名已并入 output_root，不再叠加一层
        else:
            output_root = hip_dir      # 落回工程自己的 $HIP
            engine_pkg_name = package_name
        prefix = "$HIP"
        # 只对有文件的资产算布局：零文件资产不改写参数（设计文档 §4.5）
        active = [i for i in sorted(included) if selected.get(i)]
        active_refs = [refs[i] for i in active]
        active_selected = {n: selected[i] for n, i in enumerate(active)}
        if not active_refs:
            _log("没有需要打包的资产（全部零文件或未命中）")
            job["state"] = _batch.STATE_SKIPPED
            job["stage"] = "无资产"
            job["detail"] = "方案未命中任何可打包资产"
            _emit(index, _batch.STATE_SKIPPED, stage="无资产",
                  detail="方案未命中任何可打包资产",
                  scanned=len(refs), included=len(included))
            return job

        pre = _engine.preflight(
            active_refs, prefix, output_root, engine_pkg_name, hip_dir,
            by_category=True, selected=active_selected)
        if not pre.ok:
            job["state"] = _batch.STATE_FAILED
            job["error"] = "布局冲突 {} 处：{}".format(
                len(pre.conflicts), "; ".join(pre.conflicts[:3]))
            _log(job["error"])
            _emit(index, _batch.STATE_FAILED, stage="布局冲突",
                  error=job["error"])
            return job

        _emit(index, _batch.STATE_COPYING, stage="复制资源",
              detail="正在复制 {} 个文件".format(len(pre.plan)),
              scanned=len(refs), included=len(included))
        copy_result = _engine.copy(pre.plan)
        job["copied"] = copy_result.copied
        for source, reason in copy_result.failures:
            _log("复制失败 {}：{}".format(source, reason))

        _emit(index, _batch.STATE_REWRITING, stage="改写路径",
              detail="正在改写参数并另存", scanned=len(refs),
              included=len(included), copied=copy_result.copied)
        rewrite_result = _engine.rewrite(
            active_refs, pre.targets, copy_result.failed_sources,
            selected=active_selected)
        for text in rewrite_result.failures:
            _log("改写失败 {}".format(text))
        embed_result = _engine.embed_hda(active_refs, selected=active_selected)
        for text in embed_result.failures:
            _log("HDA 内嵌失败 {}".format(text))

        hip_name = os.path.basename(hip_path.replace("\\", "/"))
        saved_path, save_error = _engine.save_scene(
            output_root, engine_pkg_name, hip_name)
        if save_error:
            _log("保存工程失败：{}".format(save_error))

        _emit(index, _batch.STATE_VERIFYING, stage="验证输出",
              detail="正在生成报告", scanned=len(refs),
              included=len(included), copied=copy_result.copied)
        notes = _behavior.report_notes(selections)
        summary = "复制 {}/{} 个文件，改写 {}/{} 个参数".format(
            copy_result.copied, copy_result.total,
            rewrite_result.rewritten, len(active_refs))
        failures = (["复制 {}：{}".format(s, r)
                     for s, r in copy_result.failures]
                    + ["改写 " + t for t in rewrite_result.failures]
                    + ["HDA 内嵌 " + t for t in embed_result.failures])
        if save_error:
            failures.append("保存工程：" + save_error)
        ok = not (copy_result.failures or rewrite_result.failures
                  or save_error)
        text = _engine.build_report(
            refs=active_refs, targets=pre.targets, plan=pre.plan,
            package_dir=pre.package_dir, package_name=package_name,
            prefix=prefix,
            stats="[{}] {}".format("完成" if ok else "失败", summary),
            failures=failures, notes=pre.notes,
            houdini_version=hou.applicationVersionString(),
            behavior_notes=notes)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        # 文件名与单工程一致：H<版本>_<工程名>_pack_log.txt（2026-12-11）
        _proj = re.sub(r'[\\/:*?"<>|]', "_",
                       os.path.splitext(os.path.basename(hip_path))[0])
        report_path = os.path.join(
            pre.package_dir,
            "H{}_{}_pack_log.txt".format(
                hou.applicationVersionString(), _proj or "pack"))
        _engine.write_report(
            report_path,
            stamp + " 由开源工具 HouTools · Pack Project 批量打包生成\n"
            + text)
        job["report_path"] = report_path
        try:
            job["bytes"] = sum(os.path.getsize(p) for p in pre.plan)
        except OSError:
            job["bytes"] = -1

        job["state"] = (_batch.STATE_COMPLETED if ok
                        else _batch.STATE_FAILED)
        job["stage"] = "完成" if ok else "失败"
        job["detail"] = summary
        if not ok:
            job["error"] = "; ".join(failures[:3])
        _log(summary)
        _emit(index, job["state"], stage=job["stage"], detail=summary,
              scanned=len(refs), included=len(included),
              copied=copy_result.copied, bytes=job["bytes"],
              report_path=report_path)
    except Exception as exc:
        job["state"] = _batch.STATE_FAILED
        job["error"] = "{}: {}".format(type(exc).__name__, exc)
        _log("失败：{}".format(job["error"]))
        _log(traceback.format_exc())
        _emit(index, _batch.STATE_FAILED, stage="失败", error=job["error"])
    finally:
        job["elapsed"] = round(time.time() - started, 2)
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            with open(log_path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(log_lines) + "\n")
        except OSError:
            pass
    return job


def main():
    global _PROGRESS_PATH
    ticket_path = os.environ.get(_batch.ENV_TICKET, "")
    if not ticket_path:
        print("缺少 ticket 环境变量 {}".format(_batch.ENV_TICKET), flush=True)
        return 2
    ticket = _batch.read_json(ticket_path)
    if not ticket:
        print("ticket 读取失败: {}".format(ticket_path), flush=True)
        return 2

    run_dir = ticket.get("run_dir") or os.path.dirname(ticket_path)
    _PROGRESS_PATH = os.path.join(run_dir, "progress.jsonl")

    ticket_profile_path = ticket.get("profile_path", "")
    if ticket_profile_path == _profile.ALL_PACK_SENTINEL:
        profile = _profile.builtin_all_pack()    # 内置「全部打包」不落盘
    else:
        profile = _profile.load_profile(ticket_profile_path)
    if profile is None:
        print("方案读取失败: {}".format(ticket.get("profile_path")),
              flush=True)
        _batch._atomic_write_json(
            os.path.join(run_dir, "result.json"),
            {"error": "方案读取失败", "jobs": []})
        print(_batch.DONE_MARK, flush=True)
        return 2

    problems = _rules.validate_profile(profile)
    if problems:
        _batch._atomic_write_json(
            os.path.join(run_dir, "result.json"),
            {"error": "方案校验失败：" + "; ".join(problems[:5]), "jobs": []})
        print(_batch.DONE_MARK, flush=True)
        return 2

    hips = ticket.get("hips") or []
    jobs = []
    for index, hip_path in enumerate(hips):
        _wait_if_paused(run_dir)
        jobs.append(_process_one(index, hip_path, ticket, profile, run_dir))

    _batch._atomic_write_json(
        os.path.join(run_dir, "result.json"),
        {"jobs": jobs, "error": "",
         "profile_id": profile.get("id", ""),
         "profile_fingerprint": profile.get("fingerprint", "")})
    print(_batch.DONE_MARK, flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        sys.exit(1)
