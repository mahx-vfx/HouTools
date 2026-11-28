"""Houdini 帮助系统资产索引线程（houdinihelp AssetIndexer）的避让层。

背景（H21.0.440 / H22.0.429 同款代码，2026-11-28 隔离 hython 实测）：帮助
系统在 UI 会话启动时初始化（C++ 侧发起，Python 侧无调用方；相对
uiready.py 的先后未实测）并对内存 Whoosh 索引注册 5 类 HDA 事件回调，**每来一个事件就新
起一个 AssetIndexer 线程**去抢同一把写锁。内置 Whoosh 3.0.0 建写入器时
先读索引代数、后拿写锁，拿锁后不复核——两个索引线程交叠时，后一个可
能带着陈旧代数提交，撞上 save_toc 的「同代目录文件已存在」断言
（filestore.py:211 AssertionError，控制台打出 Exception in thread
Thread-N）。提交失败发生在 _close() 之前，写锁随之泄漏：本会话后续所有
索引更新都被 houdinihelp 的 except LockError 静默吞掉。

根因在 SideFX，插件修不了；但 HouTools 自己的装库/删配方会制造「连续
事件爆发」——隔离 hython 实测，没有别的持锁者时连续装 2 个库、再连续
卸载，60 轮崩 13 轮（约 22%）。本模块让插件每次改动 HDA 会话
（installFile / uninstallFile / HDADefinition.destroy）都与这些索引线程
错开。

交叠的成立条件（实测 30 轮 × 2 组零崩溃反推 + 源码印证）：后来的线程
在「读代数 → 拿锁」之间被挂起，且此间前一个线程走完提交并释放锁。所以
- 已有长任务握着写锁（启动期首次全量索引实测 10~35 秒）：我们的线程起
  来就拿不到锁直接退出，不交叠——不必陪等，等了只会白白卡住界面；
- 危险的是**自己的连续事件**：上一个索引线程（装一个小库实测 ~30ms）
  还在提交时下一个就到。

只读观察 houdinihelp.api 的模块级状态（asset_indexer_threads 列表），
不 import 它、不改它：模块不在 sys.modules（无头 / MPlay / 帮助索引被
HOUDINI_DISABLE_BACKGROUND_HELP_INDEXING 关闭）或结构不认识时一律视为
「不忙」，行为退回避让之前。崩溃线程死后不会被 houdinihelp 摘出该列表
（摘除语句在异常点之后），所以忙判定只认 is_alive()——否则一次崩溃就会
让本模块永远等下去。
"""

import sys
import time

from houtools.core.log import get_logger

log = get_logger("core.hdaindex")

FOREIGN_GRACE_S = 0.3    # Pacer 进入时陪外部索引线程最多等多久
OWN_TIMEOUT_S = 30.0     # 等自己引发的索引线程结束的硬上限（防病态卡死）
POLL_INTERVAL_S = 0.005  # 阻塞等待的轮询步长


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


def wait_until_idle(timeout=None, ignore=()):
    """阻塞等到没有索引线程在跑，返回是否真的等到（timeout=None 不设限）。

    ignore 里的线程对象不计入忙判定——Pacer 用它跳过外部长任务。timeout
    到期仍有线程在跑则返回 False，由调用方决定是否照常继续。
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
    """一次连续的 HDA 改动序列与索引线程错开（机制见模块头）。

        pacer = hdaindex.Pacer()
        for path in paths:
            pacer.wait()          # 上一步引发的索引线程结束
            hou.hda.installFile(path)

    进入时记下此刻在跑的线程为「外部」：对它们礼让一小段（短命的增量索引
    等得到就等到，零交叠），礼让到期仍在跑的不陪等；之后每一步 wait() 只
    等**自己上一步**引发的线程。HDA 事件由发起调用的线程发出，正常都来自
    主线程（官方 hrecipes 的延迟刷新也经 hdefereval 回主线程）；本序列占
    着主线程，中途不会有别的事件插进来。
    """

    def __init__(self):
        self._foreign = set(live_indexer_threads())
        if self._foreign:
            # 到期不告警：启动期首次全量索引在跑属常态
            wait_until_idle(FOREIGN_GRACE_S)

    def wait(self):
        """下一步 HDA 改动之前调用：等自己上一步引发的索引线程结束。"""
        if not wait_until_idle(OWN_TIMEOUT_S, ignore=self._foreign):
            log.warning("help asset indexer still busy after %.0fs; "
                        "proceeding without pacing", OWN_TIMEOUT_S)
