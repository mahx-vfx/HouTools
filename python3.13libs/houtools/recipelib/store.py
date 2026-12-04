"""官方 recipes 的脚本层封装：库安装 / 枚举 / 创建 / 应用 / 删除。

底层是 H22 的公开 API（本仓库做过完整可行性验证，22.0.429 实测）：
- 枚举:   recipeutils.recipeNames(RecipeCategory.xxx, ...；分类表统一
  经 category_mapping() 取，对 H21 缺失的 data 分类做 getattr 特征检测)
- 元信息: recipe 数据是 data 资产（HDA definition），完整结构存放在
  该 definition 的 ``data.recipe.json`` section（properties/tool/info），
  用 hou.nodeType(hou.dataNodeTypeCategory(), name).definition() 直读，
  不依赖内部包 hrecipes。
- 创建:   hou.data.saveToolRecipe / saveNodePresetRecipe / ...
- 应用:   hou.data.applyToolRecipe / applyNodePresetRecipe / ...
- 删除:   HDADefinition.destroy()

加载模型（面板只管用户自己的库）：
- 用户在面板配置若干"库文件夹"（settings/recipelib.json 的 lib_dirs，
  可多个）；文件夹里**任意层级**的 .hda 都会被安装，且只枚举这些文件里
  的 recipe——出厂（$HFS）/ Labs / 用户偏好默认库里的 recipes 一律不显示。
- 面板只做展示与管理，创建 recipe 走 Houdini 官方保存流程；文件夹里放
  官方保存到库文件夹的 .hda 或别人分享的 recipe .hda，都会被扫描加载。
- 误装防护：安装**前**用 definitionsInFile 预检（对未安装的合法 .hda
  同样可枚举定义），没有任何 data 类定义的文件（误放进来的普通 OTL）
  根本不装，不给会话留副作用——原先"装入再卸载"会触发官方 hrecipes
  的 LibraryInstalled 延迟刷新竞态（刷新时文件已卸载，defn.nodeType()
  抛 "Node type is not installed"，见 ensure_libraries_installed 注释）。
- uiready.py 每次启动经 install_libraries_when_idle 把装库挂成事件循环
  驱动的链条（面板打开走同步版），让 Tab 菜单里的 session tool 从会话
  开始就注册。
- 每个装/卸事件都会让 Houdini 帮助系统新起一个索引线程，没有别的持锁者
  时连续触发会撞上内置 Whoosh 的提交竞态（AssertionError + 写锁泄漏）——
  所有 HDA 会话改动经 core/hdaindex 的链条与索引线程错开：GUI 下事件循
  环驱动、主线程零阻塞（H21 GUI 里后台索引线程要等主线程回到主循环才
  能干活，任何阻塞等待都会假死——v1 纯 sleep、v3 processEvents 两次翻车
  的教训），无头下阻塞等待（有界）。机制与实测数据见该模块头。

约束：import hou / recipeutils 一律在函数内——本模块必须无头可导入
（smoke test 依赖）；所有函数都只在 Houdini 主线程调用。
"""

import json
import os
from dataclasses import dataclass, field

from houtools.core import hdaindex
from houtools.core.log import get_logger

log = get_logger("recipelib.store")

# 装库链条的在跑实例与完成回调（须活过热重载）：GUI 下 ensure 发现待办
# 改动时并入在跑链条（防同一文件双重装库），链条完成时触发 UI 层注册的
# 补刷新回调（导入/改库目录的配方在链条完成前枚举不到）
try:
    _CHAIN
except NameError:
    _CHAIN = None
try:
    _DEFER_DONE_CALLBACKS
except NameError:
    _DEFER_DONE_CALLBACKS = []

# 扫描指纹缓存（2026-12-05，TODO① 落地）：showEvent reload 每轮全量扫库
# 的开销收敛——文件没变（mtime_ns+size 指纹一致）就复用上次扫描结果，
# 跳过 definitionsInFile 与 data.recipe.json 解析。NameError 守卫活过
# Reload 是有意设计：开发期热加载改扫描语义后需 touch 库文件或重启会话
# 才反映。**缓存为只读快照，消费方不得改写**。
try:
    _FILE_SCAN_CACHE
except NameError:
    # {_norm(path) → (mtime_ns, size, status, has_recipe, hda_infos)}
    # status ∈ "ok"/"broken"；has_recipe/hda_infos 仅 ok 有意义；缓存
    # 不主动修剪（残留量级 = 库文件数，无碍）
    _FILE_SCAN_CACHE = {}
try:
    _HEADER_CACHE
except NameError:
    # {recipe name → (lib_norm, mtime_ns, size, info)}：recipe 头部解析
    # 结果。RecipeInfo 纯数据（字符串/数字），跨 reload 共享实例安全
    # （消费方只读；transfer 导出按名过滤不改动字段）
    _HEADER_CACHE = {}


def reset_scan_cache():
    """清空扫描/头部指纹缓存（测试与开发期用；正常运行不需要）。"""
    _FILE_SCAN_CACHE.clear()
    _HEADER_CACHE.clear()


def _stat_fingerprint(path):
    """文件指纹 (st_mtime_ns, st_size)；不可 stat 返 None（不缓存、照旧
    实读）。NTFS 100ns 粒度足够；极端文件系统同秒等大小改写理论漏检
    （概率极低，后果仅旧元信息延迟一轮，touch 即刷新——备案）。"""
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    return (st.st_mtime_ns, st.st_size)


def _stat_matches(path, mtime_ns, size):
    """当前文件指纹是否与缓存条目一致（不可 stat = 不一致）。"""
    return _stat_fingerprint(path) == (mtime_ns, size)

# 与 docs/metadata 模板一致的类型展示顺序
CATEGORY_LABELS = {
    "tool": "Tool（Tab 工具）",
    "node": "Node Preset（节点参数）",
    "parm": "Parameter Preset（参数预设）",
    "decoration": "Decoration（装饰）",
    "parmTemplate": "Parm Template（参数模板）",
    "data": "Data（数据）",
    "hda": "HDA（数字资产）",
    "code": "Code（代码块）",
}


@dataclass
class RecipeInfo:
    name: str            # 内部名（apply/delete 调用名）
    label: str = ""      # 菜单显示名
    category: str = "tool"
    submenu: str = ""    # 官方 submenu / tab_submenu
    comment: str = ""
    author: str = ""
    patterns: list = field(default_factory=list)   # nodetype_patterns
    library: str = ""    # 所在 .hda 文件路径
    under_hfs: bool = False  # 出厂 recipe（只读，不可删）
    houdini_version: str = ""  # 保存该 recipe 时的 Houdini 版本（info 块）
    net_category: str = ""     # 目标网络类别（"Sop"/"Lop"/...，卡片展示用）
    node_count: int = -1       # 内含节点总数；-1 = 不适用（参数预设等）
    icon: str = ""             # HDA 图标名（operator 卡片缩略图回退，GUI 取图）
    icon_bytes: bytes = b""    # 内嵌图标原始字节（opdef 形态，扫描时随
                               # definitionsInFile 当场读出；普通图标名恒空）

    @property
    def display_label(self):
        """官方显示链：官方 label > 内部名末段（mahx::my_copy_test →
        my_copy_test）。用户自定义显示名在 browser/metadata 层叠加。"""
        if self.label:
            return self.label
        return self.name.rsplit("::", 1)[-1] or self.name


def parse_major_minor(version_str):
    """版本字符串 → (major, minor) int 元组；空/段数不足/非数字返回 None。

    官方 info 块存 hou.applicationVersionString() 全串（如 22.0.429）。
    只取前两段参与比较：小版本段官方只做稳定性修复，不做节点增删
    （用户拍板），build 号不比。
    """
    if not version_str:
        return None
    parts = str(version_str).strip().split(".")
    if len(parts) < 2:
        return None
    try:
        return (int(parts[0]), int(parts[1]))
    except ValueError:
        return None


def is_higher_version(recipe_ver, current_ver):
    """recipe 版本是否比当前版本高（只比 major.minor）。

    任一端解析失败（空/脏数据/代码块恒空的 houdini_version）一律视为
    兼容返回 False——不猜、不误伤。
    """
    recipe_mm = parse_major_minor(recipe_ver)
    current_mm = parse_major_minor(current_ver)
    if recipe_mm is None or current_mm is None:
        return False
    return recipe_mm > current_mm


def _count_network_items(item_data):
    """递归数一个网络条目树里的节点总数。

    照官方 hrecipes.utils.countContentsOfItem 的语义实现（公开数据格式，
    不依赖内部包）：children / editable_nodes 递归累计，
    subnetindirectinput 只是连线占位不计。
    """
    if str(item_data.get("type", "")).lower() == "subnetindirectinput":
        return 0
    count = 1
    children = item_data.get("children")
    if isinstance(children, dict):
        sub_items = children.values()
    elif isinstance(children, (list, tuple)):
        sub_items = children
    else:
        sub_items = ()
    for sub in sub_items:
        count += _count_network_items(sub or {})
    for eable in (item_data.get("editable_nodes") or {}).values():
        count += _count_network_items(eable or {})
    return count


def _norm(path):
    """路径归一（realpath 解析 8.3 短名；失败退回 abspath+normcase）。"""
    try:
        return os.path.normcase(os.path.realpath(path))
    except (OSError, ValueError):
        return os.path.normcase(os.path.abspath(path))


# --------------------------------------------------------------------------
# 库文件夹扫描与安装
# --------------------------------------------------------------------------

def scan_library_files(lib_dirs):
    """递归收集库文件夹里的 .hda 文件（跳过隐藏目录与 backup 目录，排序稳定）。

    backup 目录必须跳过：saveToolRecipe 每次保存都会在
    <库文件夹>/backup/ 里写 HouToolsRecipes_bakN.hda，把备份装进来
    会让已删除的 recipe 随旧定义"复活"，并与现行定义同名冲突。
    """
    files = []
    seen = set()
    for d in lib_dirs or []:
        d = os.path.abspath(d)
        if d in seen:
            continue
        seen.add(d)
        if not os.path.isdir(d):
            log.warning("recipe library dir missing: %s", d)
            continue
        for root, dirs, names in os.walk(d):
            dirs[:] = sorted(x for x in dirs
                             if not x.startswith(".") and x.lower() != "backup")
            for n in sorted(names):
                if n.lower().endswith(".hda"):
                    files.append(os.path.join(root, n))
    return files


# 会话改动种类（_scan_library_actions 的待办项）
INSTALL = "install"
UNINSTALL = "uninstall"
# 用户显式拖入意图的会话级安装（change_oplibraries_file=False，不写
# OPlibraries——重启会话自动消失，与扫描安装的持久语义区分开）
INSTALL_SESSION = "install_session"


def _file_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return -1


def _hfs_prefix():
    """$HFS 归一前缀（under_hfs 判定用；读不到返回 None）。"""
    try:
        import hou
        hfs = hou.text.expandString("$HFS")
    except Exception:
        hfs = os.environ.get("HFS", "")
    if not hfs:
        return None
    try:
        return os.path.realpath(hfs).lower() + os.sep
    except (OSError, ValueError):
        return None


def _read_icon_bytes(defn, section_name):
    """读定义的内嵌图标 section 原始字节（gzip 解压后）；读不到返 b""。

    binaryContents() 默认档拿原始字节——压缩 section 返回 gzip 原始
    字节（\\x1f\\x8b 魔数）自己解压，不依赖 hou.compressionType 语义
    （真机探针口径）；section_name 缺失/空时按 IconSVG→IconImage 顺序
    探测。全程 try/except——第三方 .hda 是不可信输入。
    """
    import gzip
    try:
        secs = defn.sections()
    except Exception as exc:
        log.debug("read sections failed: %s", exc)
        return b""
    sec = secs.get(section_name) if section_name else None
    if sec is None:
        sec = secs.get("IconSVG") or secs.get("IconImage")
    if sec is None:
        return b""
    try:
        raw = bytes(sec.binaryContents())
        return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
    except Exception as exc:
        log.debug("read icon section failed: %s", exc)
        return b""


def _hda_info_from_definition(defn, path):
    """从 operator 类定义读卡片元信息（未安装的文件同样可读，实测）。

    读不到名字的定义跳过（返回 None）；其余属性逐个兜底——第三方
    .hda 是不可信输入，任何字段异常都不该掀翻扫描。icon 为 opdef 形态
    时当场读内嵌字节填 icon_bytes（definition 在手，sections() 是内存
    操作、零额外 I/O——指纹命中后连这份读都没了）。
    """
    try:
        cat = defn.nodeTypeCategory()
        name = defn.nodeTypeName()
    except Exception as exc:
        log.debug("read operator definition in %s failed: %s", path, exc)
        return None
    if not name:
        return None
    try:
        label = str(defn.description() or "")
    except Exception:
        label = ""
    try:
        icon = str(defn.icon() or "")
    except Exception:
        icon = ""
    info = RecipeInfo(
        name=str(name), label=label, category="hda", library=path,
        net_category=cat.name() if cat is not None else "", icon=icon)
    if icon.startswith("opdef:"):
        info.icon_bytes = _read_icon_bytes(
            defn, icon.rsplit("?", 1)[-1].strip() if "?" in icon else "")
    hfs_prefix = _hfs_prefix()
    if hfs_prefix:
        try:
            info.under_hfs = os.path.realpath(
                path).lower().startswith(hfs_prefix)
        except (OSError, ValueError):
            pass
    return info


def _scan_library_actions(lib_dirs):
    """扫描 + 预检，不改动会话：返回 (keep, actions, hda_infos)。

    keep = 已装载且确含 recipe 定义的文件（_norm 键）；actions = 待执行的
    会话改动 (kind, path, key, size)，kind 为 INSTALL / UNINSTALL，按扫描
    序排列；hda_infos = 扫描中顺带收集的 operator 类定义卡片（普通 HDA，
    复用同一次 definitionsInFile 调用，零额外 I/O）。日志与取舍见
    ensure_libraries_installed。

    **指纹缓存（2026-12-05，TODO① 落地）**：文件没变（mtime_ns+size 一致）
    就复用上次扫描结果、跳过 definitionsInFile——"ok" 命中复用
    has_recipe/hda_infos，"broken" 命中跳过重读（告警只发一次，行为变化：
    此前每轮 reload 一次）；未命中实读并写缓存（不可 stat 的文件不缓存、
    照旧实读）。**keep/actions 组装保持每轮现算**——依赖 loaded 会话状态，
    不缓存；跨文件同名去重 seen_hda 在结果组装时照旧逐条过滤（缓存的是
    单文件 infos，组装序不变）。provider 链每步重扫因指纹变零 I/O。
    """
    import hou
    loaded = {_norm(p) for p in hou.hda.loadedFiles()}
    data_cat = hou.dataNodeTypeCategory().name()
    keep = set()
    actions = []
    hda_infos = []
    seen_hda = set()
    for path in scan_library_files(lib_dirs):
        key = _norm(path)
        fp = _stat_fingerprint(path)
        cached = _FILE_SCAN_CACHE.get(key)
        if fp is not None and cached is not None \
                and (cached[0], cached[1]) == fp:
            _mtime, _size, status, has_recipe, file_infos = cached
            if status == "broken":
                # 坏文件跳过重读（告警已在首次实读时发过），仍占会话时
                # 照旧卸载还原（历史安装残留）
                if key in loaded:
                    actions.append((UNINSTALL, path, key,
                                    _file_size(path)))
                continue
            hda_infos.extend(_new_infos(file_infos, seen_hda))
            if not has_recipe:
                # 纯 operator 文件（普通 HDA）：不装不卸——卡片按需会话级
                # 安装；lib_dirs 与 OTL 目录重叠是常态，已装载的更不能卸
                # （可能正被场景节点引用，卸载会把引用打挂）。未装载的
                # 不刷屏（2026-11 用户拍板；本 logger DEBUG 全放行，降级
                # 无意义）
                continue
            if key in loaded:
                keep.add(key)
            else:
                actions.append((INSTALL, path, key, -1))
            continue
        # 未命中（首扫/文件已变/不可 stat）：现行实读
        try:
            defns = hou.hda.definitionsInFile(path)
            has_recipe = False
            file_infos = []
            for d in defns:
                try:
                    cat = d.nodeTypeCategory()
                except Exception:
                    cat = None
                if cat is not None and cat.name() == data_cat:
                    has_recipe = True
                    continue
                info = _hda_info_from_definition(d, path)
                if info is not None:
                    file_infos.append(info)
        except Exception as exc:
            # 读不到定义（83B 空壳、损坏、杀软/同步盘瞬时占用）：文件
            # 保留，只在其仍占着会话时卸载还原（历史安装残留）
            size = _file_size(path)
            if fp is not None:
                _FILE_SCAN_CACHE[key] = (fp[0], fp[1], "broken", False, [])
            if key in loaded:
                actions.append((UNINSTALL, path, key, size))
            else:
                log.warning("inspect definitions in %s failed (%d bytes);"
                            " kept for manual cleanup: %s", path, size, exc)
            continue
        if fp is not None:
            _FILE_SCAN_CACHE[key] = (fp[0], fp[1], "ok", has_recipe,
                                     file_infos)
        hda_infos.extend(_new_infos(file_infos, seen_hda))
        if not has_recipe:
            # 纯 operator 文件（普通 HDA）：不装不卸——卡片按需会话级
            # 安装；lib_dirs 与 OTL 目录重叠是常态，已装载的更不能卸
            # （可能正被场景节点引用，卸载会把引用打挂）。未装载的不刷
            # 屏（2026-11 用户拍板；本 logger DEBUG 全放行，降级无意义）
            continue
        if key in loaded:
            keep.add(key)
        else:
            actions.append((INSTALL, path, key, -1))
    return keep, actions, hda_infos


def _new_infos(file_infos, seen_hda):
    """按扫描序去重取出本文件的 operator 卡片（同名先者胜；缓存复用
    时同样走这里——跨文件去重属结果组装，不缓存）。"""
    out = []
    for info in file_infos:
        if info.name not in seen_hda:
            seen_hda.add(info.name)
            out.append(info)
    return out


def _apply_library_action(pacer, kind, path, key, size=-1, keep=None):
    """执行一个会话改动。无头：动手前阻塞等自己上一步引发的索引线程结束
    （有界）。GUI：不等待——调用方（链条）已在上一步与这一步之间把控制
    权还给了主循环，本函数再等只会饿死后台线程（hdaindex 模块头铁律）。"""
    if not hdaindex.has_event_loop():
        pacer.wait()
    import hou
    if kind == UNINSTALL:
        try:
            hou.hda.uninstallFile(path)
            log.warning("unreadable recipe library %s (%d bytes) "
                        "uninstalled from session; file kept, "
                        "remove manually if unwanted", path, size)
        except Exception as exc2:
            log.warning("uninstall unreadable recipe library %s "
                        "failed: %s", path, exc2)
        return
    if kind == INSTALL_SESSION:
        # 用户显式拖入的 operator HDA：仅本会话安装（不写 OPlibraries，
        # 重启会话自动消失——拖入 HDA 不应常驻用户库）
        try:
            hou.hda.installFile(path, change_oplibraries_file=False)
        except Exception as exc:
            log.warning("session install %s failed: %s", path, exc)
        return
    try:
        hou.hda.installFile(path)
    except Exception as exc:
        # 装不上的 .hda 一律保留：lib_dirs 可能指向共享盘/生产目录，
        # 未经确认的自动删除不可接受（原 <512B 空壳自愈已撤，用户拍板
        # 只告警不删，文件交用户手动处理）
        log.warning("install recipe library %s failed (%d bytes);"
                    " kept for manual cleanup: %s", path,
                    _file_size(path), exc)
        return
    if keep is not None:
        keep.add(key)


class _InstallChain:
    """装库链条：一次只发一个 HDA 事件，事件循环拍间等自己引发的索引线程
    结束（GUI 主线程零阻塞——H21 GUI 铁律见 hdaindex 模块头；无头下内联
    执行、阻塞等待有界）。provider 非空时每步重扫库目录（启动后立刻改设
    置也不会把已移除目录的库装回来），否则消费构造时给定的待办动作。"""

    def __init__(self, provider=None, actions=()):
        self.provider = provider
        self.actions = list(actions)
        self.pacer = hdaindex.Pacer()

    def next_action(self):
        # 手工入队的待办（如 operator HDA 的会话级安装）优先排空——
        # provider 链每步重扫不断产出新待办，后置会被永久饿死
        if self.actions:
            return self.actions.pop(0)
        if self.provider is not None:
            _keep, actions, _infos = _scan_library_actions(
                self.provider() or [])
            return actions[0] if actions else None
        return None

    def run(self):
        global _CHAIN
        if not self.pacer.ready():
            if hdaindex.has_event_loop():
                hdaindex.call_later(self.run, hdaindex.DEFER_POLL_MS)
                return
            self.pacer.wait()
        try:
            action = self.next_action()
        except Exception as exc:
            log.warning("deferred recipe library install failed: %s", exc)
            action = None
        if action is None:
            if _CHAIN is self:
                _CHAIN = None
            _fire_deferred_done()
            return
        _apply_library_action(self.pacer, *action)
        hdaindex.call_later(self.run, 0)


def _fire_deferred_done():
    """链条完成：触发 UI 层注册的补刷新回调（经 call_later 脱离链条上下
    文，回调里再 reload 不会与链条尾拍重叠）。"""
    global _DEFER_DONE_CALLBACKS
    callbacks, _DEFER_DONE_CALLBACKS = _DEFER_DONE_CALLBACKS, []
    for callback in callbacks:
        try:
            hdaindex.call_later(callback, 0)
        except Exception as exc:
            log.debug("deferred-install completion callback failed: %s", exc)


def deferred_installs_pending():
    """是否还有装库链条在跑（UI 层据此决定是否注册补刷新）。"""
    return _CHAIN is not None


def when_deferred_installs_done(callback):
    """装库链条完成后在主线程调用一次 callback；当前无在跑链条时立即排
    调。供 UI 层在链条完成后补一轮 reload（导入/改库目录的配方在链条完
    成前枚举不到）。"""
    if _CHAIN is None:
        hdaindex.call_later(callback, 0)
        return
    _DEFER_DONE_CALLBACKS.append(callback)


def install_libraries_when_idle(lib_dirs_provider, on_complete=None):
    """启动钩子/任意 GUI 时点：把装库挂成事件循环驱动的链条——主线程零
    阻塞（v1/v3 的阻塞等待在 H21 GUI 会假死，见 hdaindex 模块头铁律）。
    provider 每步重取库目录（启动后立刻改设置也不会把已移除目录的库装回
    来）。无事件循环（无头）时退化为同步版一次装完。"""
    if not hdaindex.has_event_loop():
        ensure_libraries_installed(lib_dirs_provider())
        if on_complete is not None:
            on_complete()
        return
    global _CHAIN
    if on_complete is not None:
        # 完成回调先注册再起链（新链条分支此前会把 on_complete 静默
        # 丢弃——只有"已有链条"分支注册；operator HDA 拖入安装依赖
        # 该回调创建节点，2026-12 修复）
        _DEFER_DONE_CALLBACKS.append(on_complete)
    if _CHAIN is None:
        _CHAIN = _InstallChain(provider=lib_dirs_provider)
        _CHAIN.run()


def _ensure_and_scan(lib_dirs):
    """ensure_libraries_installed 的完整形态：同一次扫描里顺带收集
    operator HDA 卡片，返回 (keep, hda_infos)。语义与坑表见
    ensure_libraries_installed 文档。"""
    keep, actions, hda_infos = _scan_library_actions(lib_dirs)
    if actions:
        if hdaindex.has_event_loop():
            # GUI：入队事件循环驱动的链条（在跑链条则并入，防同一文件双
            # 重装库）；keep 不含待装文件——枚举暂缺，链条完成后由
            # when_deferred_installs_done 的补刷新兜底
            global _CHAIN
            chain = _CHAIN
            if chain is None:
                chain = _CHAIN = _InstallChain(actions=actions)
                chain.run()
            elif chain.provider is None:
                # provider 链条每步重扫（覆盖同源 lib_dirs），新文件自动
                # 纳入；仅排队的固定动作链需要并入新待办
                queued = {a[2] for a in chain.actions}
                for action in actions:
                    if action[2] not in queued:
                        chain.actions.append(action)
                        queued.add(action[2])
        else:
            # 无头（无 Qt 事件循环）：同步执行，阻塞等待有界
            pacer = hdaindex.Pacer()
            for kind, path, key, size in actions:
                _apply_library_action(pacer, kind, path, key, size, keep)
    return keep, hda_infos


def ensure_libraries_installed(lib_dirs):
    """安装库文件夹里的全部 recipe .hda，返回其中**已装载**且确含 recipe
    定义的文件集合（GUI 下刚入队、尚未装完的不在返回值里——枚举暂缺，
    链条完成后由 when_deferred_installs_done 的补刷新兜底）。

    - **与帮助索引线程错开（2026-11-28；2026-11-29 第三版：GUI 零阻塞）**：
      installFile / uninstallFile 各发一个 HDA 事件，Houdini 帮助系统对每
      个事件新起一个索引线程；没有别的持锁者时连续触发会撞上内置 Whoosh
      的提交竞态（隔离 hython 实测 H21 约 42%、H22 约 22%）。GUI 下待办
      改动入队事件循环驱动的链条——一次一个事件，拍间等自己引发的索引线
      程结束，主线程零阻塞（v1 纯 sleep、v3 processEvents 都让 H21 启动
      假死：后台线程要等主线程回到主循环，任何阻塞等待都饿死它们）；无
      头下阻塞等待（有界，后台线程不需要主线程）。在跑链条会并入新待办
      （防同一文件双重装库）。机制与实测数据见 core/hdaindex.py。
    - **预检前移（2026-11）**：definitionsInFile 对未安装的合法 .hda
      照样枚举定义、nodeTypeCategory() 照样可读（无头实测；仅空壳/
      损坏文件抛 OperationFailed）——"含不含 data 类定义"在 installFile
      **之前**判断，非 recipe 文件根本不装。原流程"装入→查
      definitionsInFile→无 data 定义立即卸载"会踩官方 hrecipes 的竞态：
      installFile 触发 LibraryInstalled 事件，hrecipes 把路径攒进队列、
      等主线程空闲才 deferred 刷新（其 _flushInstalledLibraries），刷新
      时文件已被我们卸载，defn.nodeType() 抛 "Node type is not installed"
      （其 addRefsFromLibraryPath 无 try/except），每会话首次扫描必炸
      一条 deferred traceback，且中断官方面板该轮引用刷新。
    - 已加载的文件跳过安装（realpath 比对，重复刷新不重装）；
    - **扫描全程不删任何磁盘文件**：读不到定义的空壳、损坏大文件一律
      只告警，文件保留待用户手动清理（lib_dirs 可能指向共享盘/生产目
      录，未经确认的自动删除不可接受；原 <512B 空壳自愈已按用户要求
      撤除）。
    """
    return _ensure_and_scan(lib_dirs)[0]


def _run_deferred(pacer, steps):
    """通用步骤链：GUI 下事件循环驱动——每步之前等自己上一步引发的索引
    线程结束（没结束就重排到下一拍，主线程零阻塞，hdaindex 模块头铁律）；
    无头下同步执行（阻塞等待有界）。steps 产出零参 callable。"""
    iterator = iter(steps)

    def run():
        if not pacer.ready():
            if hdaindex.has_event_loop():
                hdaindex.call_later(run, hdaindex.DEFER_POLL_MS)
                return
            pacer.wait()
        try:
            step = next(iterator)
        except StopIteration:
            return
        step()
        hdaindex.call_later(run, 0)

    run()


def _delete_maybe_uninstall(lib, hfs):
    """删配方清理第一步：文件里已无定义（含 Houdini 自动卸载形态）且未
    被自动卸载时补一次卸载（触发索引线程，由链条下一拍错开）。"""
    import hou
    try:
        if not (os.path.isfile(lib) and not _is_under(lib, hfs)):
            return
        try:
            defs_left = hou.hda.definitionsInFile(lib)
        except hou.OperationFailed:
            return  # 库已被 Houdini 自动卸载，无需再卸载
        except Exception as exc:
            # 读不到 ≠ 已空（杀软/同步盘瞬时占用、网络抖动等）：宁可留
            # 下文件，也不能误删装着其他 recipe 的库
            log.warning("inspect definitions in %s failed after "
                        "delete, kept as-is: %s", lib, exc)
            return
        if defs_left:
            return  # 还有幸存定义：文件保持加载、内容完好，不卸载
        # 定义已读空且库仍在会话里（未被 Houdini 自动卸载）：补一次卸载
        # （对未加载的文件卸载必然报 OperationFailed，所以只在这个分支做）
        try:
            hou.hda.uninstallFile(lib)
        except Exception as exc:
            log.warning("uninstall %s after delete failed: %s", lib, exc)
    except Exception as exc:
        log.warning("cleanup after delete %s failed: %s", lib, exc)


def _delete_maybe_remove_shell(lib, hfs):
    """删配方清理第二步：确认已无定义后按尺寸护栏清掉磁盘空壳（83B），
    读不到定义/还有幸存定义/异常一律保守保留。"""
    import hou
    try:
        if not (os.path.isfile(lib) and not _is_under(lib, hfs)):
            return
        try:
            defs_left = hou.hda.definitionsInFile(lib)
        except hou.OperationFailed:
            defs_left = []  # 库已被 Houdini 自动卸载 = 已无定义
        except Exception as exc:
            log.warning("inspect definitions in %s failed after "
                        "delete, kept as-is: %s", lib, exc)
            return
        if defs_left:
            return  # 还有幸存定义：文件保持加载、内容完好，不动
        # 与 ensure_libraries_installed 同款尺寸护栏：真空壳只有几十
        # 字节，读出意外结果时不删可能有内容的文件
        size = _file_size(lib)
        if size < 0:
            log.warning("cannot inspect empty shell %s: kept for "
                        "inspection", lib)
        elif size < 512:
            try:
                os.remove(lib)
            except OSError as exc:
                log.warning("cannot remove empty recipe library "
                            "%s: %s", lib, exc)
        else:
            log.warning("post-delete library %s still %d bytes; "
                        "kept for inspection", lib, size)
    except Exception as exc:
        log.warning("cleanup after delete %s failed: %s", lib, exc)


# --------------------------------------------------------------------------
# 枚举
# --------------------------------------------------------------------------

def category_mapping():
    """内部键 → RecipeCategory 映射表（list_recipes / get_recipe /
    browser._factory_recipe_names 共用，防止三处分类清单各自漂移）。

    data 分类是 H22 新增（H21.0.596 实测枚举无该成员，直接引用会在
    列表求值时 AttributeError、把整个面板炸成 "list recipes failed:
    data"），用 getattr 特征检测而非版本号判断——成员存在才纳入。
    H21 跳过它没有损失：那个版本的 recipe 系统本就创建不了 data recipe。
    """
    import recipeutils as ru

    mapping = [
        ("tool", ru.RecipeCategory.tool),
        ("node", ru.RecipeCategory.nodePreset),
        ("parm", ru.RecipeCategory.parmPreset),
        ("decoration", ru.RecipeCategory.decoration),
        ("parmTemplate", ru.RecipeCategory.parmTemplate),
    ]
    data_cat = getattr(ru.RecipeCategory, "data", None)
    if data_cat is not None:
        mapping.append(("data", data_cat))
    return mapping


def _recipe_info_cached(name, cat_key, hfs, keep):
    """recipe 单条构建（头部指纹缓存，list_recipes/get_recipe 共用）。

    命中（同库文件在 keep 且 mtime_ns+size 一致）直接复用上次的
    RecipeInfo——纯数据快照，消费方只读；未命中现建并写缓存。命中判定
    不看 cat_key：跨分类重名以枚举序在前的分类为准（list_recipes 的
    seen 去重语义），category_mapping 顺序确定故首个命中分类稳定。
    找不到（非用户库/定义已消失）返回 None；缓存不主动修剪（残留量级
    = recipe 数，无碍）。"""
    cached = _HEADER_CACHE.get(name)
    if cached is not None:
        lib_norm, mtime_ns, size, info = cached
        if lib_norm in keep and _stat_matches(lib_norm, mtime_ns, size):
            return info
    lib_path = _definition_library(name)
    if not lib_path or _norm(lib_path) not in keep:
        return None
    info = RecipeInfo(name=name, category=cat_key, library=lib_path)
    _read_header(info, hfs)
    if not (info.library and _norm(info.library) in keep):
        return None
    fp = _stat_fingerprint(info.library)
    if fp is not None:
        _HEADER_CACHE[name] = (_norm(info.library), fp[0], fp[1], info)
    return info


def list_recipes(lib_dirs=None):
    """枚举用户库里的 recipe 与 operator HDA 卡片（lib_dirs 空 → 空列表）。

    HDA 卡片来自扫描时顺带收集的 operator 类定义（未安装的普通 .hda 也
    枚举，按需会话级安装）——keep 为空也不能吞掉它们。
    """
    if not lib_dirs:
        return []
    import hou
    import recipeutils as ru

    keep, hda_infos = _ensure_and_scan(lib_dirs)
    out = []
    if keep:
        mapping = category_mapping()
        hfs = hou.text.expandString("$HFS")
        seen = set()
        for cat_key, cat in mapping:
            try:
                names = ru.recipeNames(cat, include_label=False, pad=False)
            except Exception as exc:
                log.warning("recipeNames(%s) failed: %s", cat_key, exc)
                continue
            for name in names:
                if name in seen:
                    continue
                seen.add(name)
                # 先按库文件过滤：非用户库（出厂 $HFS / Labs / 偏好库）的
                # definition 不解析 data.recipe.json——全量枚举里大头是
                # 出厂 recipe，逐个 JSON 解析白烧时间（头部指纹命中则连
                # _definition_library 都省了）
                info = _recipe_info_cached(name, cat_key, hfs, keep)
                if info is not None:
                    out.append(info)
    # 同名 operator 定义跨文件撞名：扫描序先者胜（与 Houdini 库优先级
    # 二选一的语义对齐，只是命中哪个库由扫描序决定）
    out.extend(hda_infos)
    order = {k: i for i, k in enumerate(CATEGORY_LABELS)}
    out.sort(key=lambda r: (order.get(r.category, 99),
                            r.display_label.lower()))
    return out


def _definition_library(name):
    """轻量取 definition 所在库文件路径（不解析 recipe JSON）。"""
    import hou
    try:
        ntype = hou.nodeType(hou.dataNodeTypeCategory(), name)
        defn = ntype.definition() if ntype else None
        return defn.libraryFilePath() if defn else None
    except Exception as exc:
        log.debug("read library path for %s failed: %s", name, exc)
        return None


def _read_header(info, hfs):
    """从 definition 的 data.recipe.json section 读头部元信息。"""
    import hou
    try:
        ntype = hou.nodeType(hou.dataNodeTypeCategory(), info.name)
        defn = ntype.definition() if ntype else None
        if defn is None:
            return
        info.library = defn.libraryFilePath()
        try:
            info.under_hfs = os.path.realpath(
                info.library).lower().startswith(
                    os.path.realpath(hfs).lower() + os.sep)
        except (OSError, ValueError):
            info.under_hfs = False
        sec = defn.sections().get("data.recipe.json")
        if sec is None:
            return
        data = json.loads(sec.contents())
        props = data.get("properties") or {}
        info.patterns = list(props.get("nodetype_patterns") or [])
        tool = data.get("tool") or {}

        # label 与子菜单的实际存储位置随 recipe_category 不同（22.0.429
        # 实测，与 recipe_format 文档页有出入）：
        # - tab_tool_recipe / preset 类: properties.label / properties.submenu
        # - tool_recipe(shelf 式): label 在 tool.tool_labels[]（[0]=tab 名，
        #   [1]=shelf 名），子菜单在 tool.tab_submenus[]
        info.label = props.get("label") or ""
        if not isinstance(info.label, str):
            # data.recipe.json 是第三方可伪造输入：label/comment 这类
            # 直接进 setText/join 的字段必须归一成 str——非字符串真值
            # （dict/数字）原样透传会让面板列表重建抛 TypeError 卡死在
            # 半构建状态（submenu/tool_labels 已有同款归一，别漏这两项）
            info.label = str(info.label) if info.label else ""
        labels = tool.get("tool_labels") or []
        for lb in labels:
            if lb:
                info.label = info.label or str(lb)
                break
        # 不在此处回退内部名：display_label 属性统一处理"末段"回退

        subs = props.get("submenu")
        if not subs:
            subs = tool.get("tab_submenus") or tool.get("tab_submenu")
        if isinstance(subs, (list, tuple)):
            info.submenu = ",".join(str(s) for s in subs if s)
        elif subs:
            info.submenu = str(subs)

        # 卡片展示三项：目标网络类别、内含节点数、制作版本。
        # data 键不总是 dict（ramp 类是 list、recipebuilder 是字符串等），
        # 节点数只对"网络条目集合"形态的 recipe 有意义，其余一律 -1
        rdata = data.get("data")
        if isinstance(rdata, dict):
            children = rdata.get("children")
            if isinstance(children, dict) and children:
                info.node_count = sum(_count_network_items(it)
                                      for it in children.values())
            elif isinstance(children, (list, tuple)) and children:
                info.node_count = sum(_count_network_items(it or {})
                                      for it in children)
            elif rdata.get("type"):
                # node/parm/decoration 预设：data 本身就是单个节点的描述
                info.node_count = 1
        cats = tool.get("network_categories") or []
        info.net_category = (str(cats[0]) if cats
                             else str(props.get("nodetype_category") or ""))

        header = data.get("info") or {}
        info.comment = header.get("comment") or ""
        info.author = header.get("author") or ""
        info.houdini_version = header.get("houdini_version") or ""
        for attr in ("comment", "author", "houdini_version"):
            val = getattr(info, attr)
            if not isinstance(val, str):
                setattr(info, attr, str(val) if val else "")
    except Exception as exc:
        # 头部信息读不到就用内部名兜底，不隐藏该 recipe
        log.warning("read recipe header failed for %s: %s", info.name, exc)


def get_recipe(name, lib_dirs=None):
    """按内部名取单个 RecipeInfo（找不到返回 None）。

    单查短路：安装前置（ensure_libraries_installed）不可省；头部指纹
    缓存直查命中即返回（免 recipeNames 全量枚举），未命中分类枚举到
    该名字即止、头部只解析这一个（并写入缓存供下次直查）。
    """
    if not lib_dirs:
        return None
    import hou
    import recipeutils as ru

    keep = ensure_libraries_installed(lib_dirs)
    if not keep:
        return None

    hfs = hou.text.expandString("$HFS")
    # 头部缓存直查：文件没变（指纹一致）即复用，免枚举
    cached = _recipe_info_cached(name, None, hfs, keep)
    if cached is not None:
        return cached

    lib_path = _definition_library(name)
    if not lib_path or _norm(lib_path) not in keep:
        return None

    mapping = category_mapping()
    for cat_key, cat in mapping:
        try:
            names = ru.recipeNames(cat, include_label=False, pad=False)
        except Exception as exc:
            log.warning("recipeNames(%s) failed: %s", cat_key, exc)
            continue
        if name not in names:
            continue
        # 同 list_recipes 的去重语义：跨分类重名以枚举序在前的分类为准
        return _recipe_info_cached(name, cat_key, hfs, keep)
    return None


# --------------------------------------------------------------------------
# 应用
# --------------------------------------------------------------------------

def selected_nodes():
    import hou
    return list(hou.selectedNodes())


def current_network_editor():
    """当前桌面上的网络编辑器 pane（没有则 None）。"""
    import hou
    try:
        return hou.ui.paneTabOfType(hou.paneTabType.NetworkEditor)
    except Exception as exc:
        log.debug("no network editor: %s", exc)
        return None


def network_editor_under_cursor():
    """鼠标光标下的 pane，是网络编辑器才返回（拖拽落点判定）。"""
    import hou
    try:
        pane = hou.ui.paneTabUnderCursor()
    except Exception as exc:
        log.debug("paneTabUnderCursor failed: %s", exc)
        return None
    try:
        if pane is not None and pane.type() == hou.paneTabType.NetworkEditor:
            return pane
    except Exception as exc:
        log.debug("check pane type failed: %s", exc)
    return None


# 官方两套调用模板（hrecipes/api/sessiontool.py），照抄参数只改调用方式：
# shelf = 工具体验（双击/应用按钮）：立即放置 + 框选 + 启用提示
# drag  = 拖拽落点（松手即建）：接入落点导线、不框选、不带提示
_SHELF_OPTS = dict(
    tool_inputs=[],
    tool_outputs=[],
    drop_on_wire=False,
    click_to_place=False,
    avoid_overlap=False,
    frame=False,   # 官方默认 True 会把视图拉得极近；改由 ensure_items_visible
    prompt=True,   # 只保证"创建物可见"，不动缩放
    skip_notes=True,
)
_DRAG_OPTS = dict(
    tool_inputs=[],
    tool_outputs=[],
    drop_on_wire=True,
    click_to_place=False,
    avoid_overlap=False,
    frame=False,
    prompt=False,
    skip_notes=False,
)


# 网络层级展示名（层级不匹配提示用）
_CONTEXT_HINTS = {
    "Object": "OBJ（/obj 层级）",
    "Sop": "SOP（geo 内部）",
    "Lop": "LOP（Solaris）",
    "Dop": "DOP",
    "Cop": "COP",
    "Cop2": "COP2",
    "Chop": "CHOP",
}


def _read_tool_network_categories(name):
    """tool recipe 声明的可用网络类别（tool.network_categories），无则 []。"""
    import hou
    try:
        ntype = hou.nodeType(hou.dataNodeTypeCategory(), name)
        defn = ntype.definition() if ntype else None
        sec = defn.sections().get("data.recipe.json") if defn else None
        if sec is None:
            return []
        data = json.loads(sec.contents())
        return [str(c) for c in
                (data.get("tool") or {}).get("network_categories") or []]
    except Exception as exc:
        log.debug("read network_categories for %s failed: %s", name, exc)
        return []


class ContextMismatch(RuntimeError):
    """recipe 与目标网络层级不匹配。

    这是预期内的用户操作反馈（层级点错了），UI 发 warning Toast 即可——
    调用方不得把它当程序错误打日志/堆栈。
    """


def _check_tool_context(name, pane):
    """tool recipe 与目标网络层级的匹配检查（官方 Tab 菜单按
    network_categories 过滤，面板直连应用绕过了这层，须自己补上），
    不匹配抛 RuntimeError。声明缺失/上下文读不到时放行。"""
    import hou
    if pane is None:
        return
    cats = _read_tool_network_categories(name)
    if not cats:
        return
    try:
        # ⚠ pwd() 是"容纳当前网络的节点"（geo1 内部时 pwd=/obj/geo1），
        # 它的 type().category() 是 Object（geo 本身是 OBJ 节点）；
        # 编辑器显示的网络类别必须用 childTypeCategory()——
        # /obj→Object、/obj/geo1→Sop、/obj/geo1/dopnet1→Dop（实测）。
        pwd_cat = pane.pwd().childTypeCategory().name()
    except Exception as exc:
        log.debug("read editor pwd category failed: %s", exc)
        return
    if pwd_cat not in cats:
        need = " / ".join(_CONTEXT_HINTS.get(c, c) for c in cats)
        have = _CONTEXT_HINTS.get(pwd_cat, pwd_cat)
        raise ContextMismatch(
            "层级不匹配：该 recipe 需要 {} 网络，当前是 {} 网络".format(need, have))


def ensure_items_visible(name, result, editor):
    """frame=False 创建后保证创建物可见：锚点落在视图外时把整组节点
    平移到视图中心（只平移、不改缩放）。已可见则不动。"""
    import hou
    items = (result or {}).get("items") or {}
    if not items or editor is None:
        return
    try:
        anchor_name = None
        try:
            data = hou.data.dataFromRecipe(name) or {}
            anchor_name = (data.get("tags") or {}).get("target_tag")
        except Exception as exc:
            log.debug("dataFromRecipe(%s) probe failed: %s", name, exc)
        anchor = items.get(anchor_name) or next(iter(items.values()))
        bounds = editor.visibleBounds()
        lo = bounds.min()
        hi = bounds.max()
        pos = anchor.position()
        if lo.x() <= pos.x() <= hi.x() and lo.y() <= pos.y() <= hi.y():
            return  # 已在视野内
        _align_items_to_position(name, result, bounds.center())
    except Exception as exc:
        log.debug("ensure items visible failed: %s", exc)


def apply_tool_recipe(name, pane=None, position=None, mode="shelf"):
    """应用 tool recipe。

    mode="shelf"：官方工具架体验——立即在 pane 的当前网络里创建
    （参数照抄官方 _shelf_tool_script，仅 frame 改 False 避免视角
    拉近），创建后由 ensure_items_visible 保证可见。
    mode="drag"：拖拽松手即建；给 position（hou.Vector2 网络坐标）时
    把整组节点平移对齐到该点——apply 在此模式下的落点（视图中心/
    粘贴位置）官方 API 不保证是鼠标点，所以按返回的 items 锚点平移兜底。
    未知 mode 显式归一化为 drag 并告警，避免静默走错分支。
    两者都会先做网络层级匹配检查，不匹配抛 RuntimeError（含中文提示）。
    """
    import hou
    if mode not in ("shelf", "drag"):
        log.warning("apply_tool_recipe: unknown mode %r, treated as drag",
                    mode)
        mode = "drag"
    _check_tool_context(name, pane)
    kwargs = dict(_SHELF_OPTS if mode == "shelf" else _DRAG_OPTS)
    kwargs["pane"] = pane
    result = hou.data.applyToolRecipe(name, **kwargs)
    if mode == "shelf":
        ensure_items_visible(name, result, pane)
    elif position is not None:
        _align_items_to_position(name, result, position)
    return result


def _align_items_to_position(name, result, position):
    """把 apply 出来的整组节点平移，使 anchor（target_tag 节点）落在
    position 上；apply 已落准（误差 < 0.01）则跳过。"""
    import hou
    items = (result or {}).get("items") or {}
    if not items:
        return
    anchor_name = None
    try:
        data = hou.data.dataFromRecipe(name) or {}
        anchor_name = (data.get("tags") or {}).get("target_tag")
    except Exception as exc:
        log.debug("dataFromRecipe for alignment failed: %s", exc)
    anchor = items.get(anchor_name) or next(iter(items.values()))
    cur = anchor.position()
    dx = position.x() - cur.x()
    dy = position.y() - cur.y()
    if abs(dx) < 0.01 and abs(dy) < 0.01:
        return
    for node in items.values():
        p = node.position()
        node.setPosition(hou.Vector2(p.x() + dx, p.y() + dy))


# --------------------------------------------------------------------------
# operator HDA（普通数字资产）：会话级安装 + 实例化
# --------------------------------------------------------------------------

def hda_installed(info):
    """operator HDA 卡片对应的节点类型当前是否已装载。

    卡片在未安装时就存在（扫描即枚举），实例化前用它判定是否需要临时
    安装；任何异常/类别缺失一律按未安装处理。
    """
    import hou
    try:
        cat = hou.nodeTypeCategories().get(info.net_category or "")
        if cat is None:
            return False
        ntype = hou.nodeType(cat, info.name)
        if ntype is None:
            return False
        defn = ntype.definition()
        return defn is not None and bool(defn.isInstalled())
    except Exception as exc:
        log.debug("check hda installed for %s failed: %s", info.name, exc)
        return False


def find_hda_definition(info):
    """按卡片信息找回其 HDADefinition（内嵌图标 section 读取用）。

    已装载走 nodeType 直查；未装载扫库文件按名匹配——未安装文件的
    sections 同样可读（H21/H22 真机验证）。找不到返回 None。
    """
    import hou
    try:
        cat = hou.nodeTypeCategories().get(info.net_category or "")
        if cat is not None:
            ntype = hou.nodeType(cat, info.name)
            if ntype is not None:
                defn = ntype.definition()
                if defn is not None and defn.isInstalled():
                    return defn
    except Exception as exc:
        log.debug("lookup installed definition %s failed: %s",
                  info.name, exc)
    try:
        for d in hou.hda.definitionsInFile(info.library):
            try:
                if d.nodeTypeName() != info.name:
                    continue
                cat = d.nodeTypeCategory()
            except Exception:
                continue
            if not info.net_category or (
                    cat is not None and cat.name() == info.net_category):
                return d
    except Exception as exc:
        log.debug("scan definitions in %s failed: %s", info.library, exc)
    return None


def install_hda_files_deferred(paths, on_complete=None):
    """把指定 .hda 文件会话级安装（INSTALL_SESSION，不写 OPlibraries）。

    用户显式拖入意图的安装入口，不走扫描预检（卡片本身即扫描产物）。
    GUI 下入队装库链条——provider 链条运行期间也允许并入（全插件同时刻
    只发一个 HDA 事件的节奏约束由 _CHAIN 单实例保证），完成后主线程回调
    on_complete；无头下同步执行后回调。
    """
    import hou
    loaded = {_norm(p) for p in hou.hda.loadedFiles()}
    pending = []
    seen = set()
    for p in paths or []:
        key = _norm(p)
        if key in seen or key in loaded:
            continue
        seen.add(key)
        pending.append((INSTALL_SESSION, p, key, _file_size(p)))
    if not pending:
        if on_complete is not None:
            hdaindex.call_later(on_complete, 0)
        return
    if hdaindex.has_event_loop():
        global _CHAIN
        chain = _CHAIN
        if chain is None:
            chain = _CHAIN = _InstallChain(actions=pending)
            chain.run()
        else:
            # INSTALL_SESSION 是显式用户意图，provider 链条运行期间也允许
            # 并入（next_action 先排空手工待办再走 provider 重扫）
            queued = {a[2] for a in chain.actions}
            for action in pending:
                if action[2] not in queued:
                    chain.actions.append(action)
                    queued.add(action[2])
        if on_complete is not None:
            when_deferred_installs_done(on_complete)
    else:
        pacer = hdaindex.Pacer()
        for action in pending:
            _apply_library_action(pacer, *action)
        if on_complete is not None:
            on_complete()


def check_hda_context(info, pane):
    """operator HDA 与目标网络层级的匹配检查，不匹配抛 ContextMismatch。

    定义只属于一个节点类别（definition 的 nodeTypeCategory），比对
    pane.pwd().childTypeCategory()（不能用 pwd.type().category，见
    _check_tool_context 注释——pwd 是容纳网络的节点）。装库之前先调它，
    层级不匹配就不必白装一次库。
    """
    import hou
    if pane is None:
        raise RuntimeError("找不到网络编辑器面板，请先打开一个网络视图")
    try:
        pwd_cat = pane.pwd().childTypeCategory().name()
    except Exception as exc:
        log.debug("read editor pwd category failed: %s", exc)
        return
    if info.net_category and pwd_cat != info.net_category:
        need = _CONTEXT_HINTS.get(info.net_category, info.net_category)
        have = _CONTEXT_HINTS.get(pwd_cat, pwd_cat)
        raise ContextMismatch(
            "层级不匹配：「{}」是 {} 资产，当前是 {} 网络".format(
                info.display_label, need, have))


def apply_hda(info, pane=None, position=None, mode="shelf"):
    """把 operator HDA 卡片实例化到 pane 的当前网络（定义须已装载）。

    mode="shelf"：双击体验——立即创建、落点在视图外则挪到视图中心
    （只平移不动缩放）、单选节点。
    mode="drag"：拖拽松手即建——按 position（网络坐标）落位。
    层级不匹配抛 ContextMismatch（中文提示，UI 发 warning toast）。
    返回创建的节点。
    """
    if mode not in ("shelf", "drag"):
        log.warning("apply_hda: unknown mode %r, treated as drag", mode)
        mode = "drag"
    check_hda_context(info, pane)
    import hou
    pwd = pane.pwd()
    node = pwd.createNode(info.name)
    if mode == "drag" and position is not None:
        node.setPosition(position)
    else:
        try:
            bounds = pane.visibleBounds()
            pos = node.position()
            if bounds is not None and not (
                    bounds.min().x() <= pos.x() <= bounds.max().x()
                    and bounds.min().y() <= pos.y() <= bounds.max().y()):
                node.setPosition(bounds.center())
        except Exception as exc:
            log.debug("place hda node in view failed: %s", exc)
        try:
            node.setSelected(True, clear_all_selected=True)
        except Exception:
            pass
    return node


def apply_node_preset(name, node):
    import hou
    if node is None:
        raise RuntimeError("请先在场景中选中目标节点")
    hou.data.applyNodePresetRecipe(name, node)


def apply_decoration(name, node):
    import hou
    if node is None:
        raise RuntimeError("请先选中装饰的中心节点")
    hou.data.applyDecorationRecipe(name, central_node=node)


def apply_parm_preset(name, node=None):
    """参数预设：从保存的数据里取参数名（metadata.path 的末段），
    在选中节点上找同名参数应用。"""
    import hou
    if node is None:
        raise RuntimeError("请先在场景中选中目标节点")
    data = hou.data.dataFromRecipe(name) or {}
    path = (data.get("metadata") or {}).get("path") or ""
    base = path.rsplit("/", 1)[-1].split("#")[0]
    parm = node.parmTuple(base) or node.parm(base)
    if parm is None:
        raise RuntimeError("节点 {} 上找不到参数 {}".format(node.path(), base))
    hou.data.applyParmPresetRecipe(name, parm)


# --------------------------------------------------------------------------
# 删除
# --------------------------------------------------------------------------

def _is_under(path, root):
    try:
        return os.path.realpath(path).lower().startswith(
            os.path.realpath(root).lower() + os.sep)
    except (OSError, ValueError):
        return False


def delete_recipe(name):
    """删除 recipe（data 资产 definition）。出厂 recipe（$HFS 下）拒绝。

    所在 .hda 因删除而变空时连文件一起清理（卸载 + 删除），不留空壳；
    文件里还有别的 recipe（如队友分享的多配方库）则只摘除这一个。
    """
    import hou
    ntype = hou.nodeType(hou.dataNodeTypeCategory(), name)
    defn = ntype.definition() if ntype else None
    if defn is None:
        raise RuntimeError("找不到 recipe 资产: {}".format(name))
    lib = defn.libraryFilePath()
    hfs = hou.text.expandString("$HFS")
    if _is_under(lib, hfs):
        raise RuntimeError("出厂 recipe（{}）不可删除".format(lib))
    # destroy 与清理（可能的卸载 + 空壳清理）各发一个 HDA 事件：经步骤链
    # 与帮助索引线程错开——GUI 下事件循环驱动、主线程零阻塞（H21 GUI 铁
    # 律见 hdaindex 模块头），无头下同步执行（阻塞等待有界）。调用方的元
    # 数据/UI 收尾不依赖清理完成（那是文件卫生），链条稍后完成即可。
    _run_deferred(hdaindex.Pacer(), [
        lambda: defn.destroy(),
        lambda: _delete_maybe_uninstall(lib, hfs),
        lambda: _delete_maybe_remove_shell(lib, hfs),
    ])
