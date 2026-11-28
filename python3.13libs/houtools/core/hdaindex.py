"""Houdini 帮助系统资产索引线程（houdinihelp AssetIndexer）的避让层。

背景（H21.0.440 / H22.0.429 同款代码，2026-11-28 隔离 hython 实测）：帮助
系统在 UI 会话启动时初始化并对内存 Whoosh 索引注册 5 类 HDA 事件回调，
**每来一个事件就新起一个 AssetIndexer 线程**去抢同一把写锁。内置 Whoosh
3.0.0 建写入器时先读索引代数、后拿写锁，拿锁后不复核——两个索引线程交
叠时，后一个可能带着陈旧代数提交，撞上 save_toc 的「同代目录文件已存
在」断言（filestore.py:211 AssertionError，控制台打出 Exception in thread
Thread-N）。提交失败发生在 _close() 之前，写锁随之泄漏：本会话后续所有
索引更新都被 houdinihelp 的 except LockError 静默吞掉。

根因在 SideFX，插件修不了；但 HouTools 自己的装库/删配方会制造「连续
事件爆发」——隔离 hython 实测，没有别的持锁者时连续装 2 个库、再连续
卸载，H21 40 轮崩 17 轮、H22 60 轮崩 13 轮。本模块提供与这些索引线程
错开的原语，供 store 层组织装库/删配方的动作序列。

交叠的成立条件（实测反推 + 源码印证）：后来的线程在「读代数 → 拿锁」
之间被挂起，且此间前一个线程走完提交并释放锁。所以
- 已有长任务握着写锁（启动期首次全量索引实测 10~35 秒）：我们的线程起
  来就拿不到锁直接退出，不交叠——不必陪等；
- 危险的是**自己的连续事件**：上一个索引线程（装一个小库实测 ~30ms）
  还在提交时下一个就到。

★ GUI 铁律（2026-11-29 两次翻车实录，v1 纯 sleep、v3 processEvents 泵
事件都让 H21 启动假死、各整体回滚一次）：**GUI 主线程绝不等待索引线程**
——H21 GUI 里后台索引线程的 HOM 调用要等主线程**回到 Houdini 主循环**
才能走，sleep 与 processEvents 都不算数，任何阻塞等待都会让每个待装库
硬等满超时、启动假死（H21 会话待装 2 个跨版本库；H22 会话只 1 个且其
后台线程不受此约束，故侥幸一直能开）。GUI 的唯一正确姿势 = **事件循环
驱动的链条**：装一个 → call_later 把控制权还回主循环（线程此时才能跑
完）→ 下一拍 ready() 确认已结束再装下一个。无头 hython 里后台线程不等
主线程，纯轮询毫秒级返回——所以无头 A/B 全绿测不出这个坑，**动主线程
等待方式的改动必须真机 GUI 启动验证后才合入**。

Pacer 保留阻塞 wait() 仅供无头（无 Qt 应用实例）使用；GUI 下调用会拒绝
并告警（防未来误用复活假死）。只读观察 houdinihelp.api 的模块级状态
（asset_indexer_threads 列表），不 import 它、不改它：模块不在 sys.modules
（无头 / MPlay / 帮助索引被 HOUDINI_DISABLE_BACKGROUND_HELP_INDEXING 关
闭）或结构不认识时一律视为「不忙」，行为退回避让之前。崩溃线程死后不会
被 houdinihelp 摘出该列表（摘除语句在异常点之后），所以忙判定只认
is_alive()——否则一次崩溃就会让本模块永远等下去。
"""

import sys
import time

from houtools.core.log import get_logger

log = get_logger("core.hdaindex")

FOREIGN_GRACE_S = 0.3    # Pacer 进入时陪外部索引线程最多等多久（仅无头）
OWN_TIMEOUT_S = 30.0     # 无头阻塞等待自己引发的索引线程的硬上限
POLL_INTERVAL_S = 0.005  # 无头阻塞等待的轮询步长
DEFER_POLL_MS = 50       # GUI 链条「线程还没跑完」时的重排间隔


def live_indexer_threads():
    """仍在运行的 Houdini 资产索引线程；观察不到一律返回空列表。"""
    api = sys.modules.get("houdinihelp.api")
    threads = getattr(api, "asset_indexer_threads", None)
    if not threads:
        return []
    live = []
    for thread in list(threads):
        try:
            is_alive = getattr(thread, "is_alive", None)
            if is_alive is not None and is_alive():
                live.append(thread)
        except Exception as exc:
            # 线程对象恰在解释器收尾等边界上失效：当作已结束
            log.debug("indexer thread liveness check failed: %s", exc)
    return live


def indexer_busy():
    """是否有资产索引线程在跑（观察不到帮助系统 = 不忙）。"""
    return bool(live_indexer_threads())


def has_event_loop():
    """Qt 事件循环可用（GUI 会话 / MPlay / offscreen 测试）。"""
    try:
        from PySide6 import QtCore

        return QtCore.QCoreApplication.instance() is not None
    except Exception:
        return False


def call_later(callback, delay_ms):
    """主线程延迟回调：GUI 走 QTimer（下一拍执行，期间主循环空闲、后台
    索引线程得以运行——这正是链条错开的机制）；无头内联执行（无头线程
    不需要主线程让出）。以 has_event_loop 为唯一准绳——与动作链的分支
    判定同源，测试打桩 has_event_loop 才能整体生效。返回是否被延迟。"""
    if not has_event_loop():
        callback()
        return False
    try:
        from PySide6 import QtCore

        QtCore.QTimer.singleShot(delay_ms, callback)
        return True
    except Exception as exc:
        log.debug("defer via QTimer unavailable: %s", exc)
        callback()
        return False


def wait_until_idle(timeout=None, ignore=()):
    """阻塞等到没有索引线程在跑，返回是否真的等到（timeout=None 不设限）。

    ★ 仅限无头（无 Qt 事件循环）使用——GUI 里后台线程要等主循环空闲，
    阻塞轮询只会把它们饿死（见模块头铁律）。ignore 里的线程对象不计入
    忙判定——Pacer 用它跳过外部长任务。timeout 到期仍有线程在跑则返回
    False。
    """
    ignore = set(ignore)
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        if not [t for t in live_indexer_threads() if t not in ignore]:
            return True
        if deadline is not None and time.monotonic() >= deadline:
            return False
        time.sleep(POLL_INTERVAL_S)


class Pacer:
    """跟踪「自己引发的」索引线程（进入时已在跑的记为外部），供动作链在
    每步之前确认上一步的线程已结束。

        pacer = hdaindex.Pacer()
        for path in paths:
            pacer.wait()          # 无头：阻塞等；GUI：禁止（改用链条）
            hou.hda.installFile(path)

    无头构造时对外部线程礼让一小段（短命的增量索引等得到就等到，零交
    叠；到期仍在跑——如启动期首次全量索引——不陪等）；GUI 构造零阻塞。
    """

    def __init__(self):
        self._foreign = set(live_indexer_threads())
        if self._foreign and not has_event_loop():
            # 到期不告警：启动期首次全量索引在跑属常态（仅无头阻塞）
            wait_until_idle(FOREIGN_GRACE_S)

    def ready(self):
        """自己上一步引发的索引线程是否都已结束（外部不计入）。"""
        return not [t for t in live_indexer_threads() if t not in self._foreign]

    def wait(self, timeout=OWN_TIMEOUT_S):
        """无头专用：阻塞等自己上一步引发的索引线程结束（有界，到期告警
        放行）。GUI 下拒绝执行（立即返回 False 并告警）——GUI 等待索引
        线程 = 假死，动作序列必须走事件循环驱动的链条（见模块头铁律）。
        """
        if has_event_loop():
            log.warning("blocking indexer wait attempted in a GUI session; "
                        "skipped (use the event-loop driven chain instead)")
            return False
        if wait_until_idle(timeout, ignore=self._foreign):
            return True
        log.warning("help asset indexer still busy after %.0fs; "
                    "proceeding without pacing", timeout)
        return False
