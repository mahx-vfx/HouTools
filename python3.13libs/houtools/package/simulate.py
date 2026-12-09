"""规则模拟验证：固定内置样本集（设计文档 §11 阶段 6）。

**样本是规则测试数据，不参与真实文件复制。** 模拟结果只回答「这些示例资产
按当前规则会如何判定」，**不预测真实工程数量或容量**——UI 必须持续显示
「示例数据」标识。

样本集固定且版本化（不随机），覆盖工具支持的全部资源分类与形态边界：

- 形态：单帧 / 序列帧 / UDIM / 序列仅 1 帧在盘 / 缺失
- 分类：缓存 / 几何 / Alembic / 模拟 / 贴图 / 视频 / 数字资产 / 脚本 /
  内置 / 渲染输出 / 其他
- 边界：负帧号、版本号非帧号、无帧号可提取、文件不存在

**样本的 ``files`` 是虚拟路径**（``<SIM>/...``），体积由 ``size_bytes``
字段直接给定，不碰文件系统——模拟验证不读磁盘。

无 hou / 无 Qt 依赖，可无头测试。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from houtools.core.log import get_logger
from houtools.package import behavior as _behavior
from houtools.package import rules as _rules

log = get_logger("package.simulate")

SAMPLE_SET_VERSION = 1
SIM_ROOT = "<SIM>"


@dataclass
class Sample:
    """一个虚拟资产样本。

    ``category`` / ``form`` 是**声明值**，仅用于文档与显示；实际判定走
    ``collect.group_key_for`` / ``form.form_of`` 派生（与真实资产同一口径）。
    两者必须一致——``build_samples`` 的一致性检查会核对该假设。
    """

    sample_id: str
    label: str
    category: str
    form: str
    files: tuple = ()
    token: str = ""
    node_path: str = "/obj/sample"
    parm_name: str = "file"
    size_bytes: int = 0
    suffix: str = ""
    in_hip: bool = False
    rewrite_dir: bool = False
    builtin: bool = False
    kind: str = ""             # 留空则按 rewrite_dir 推（output / input）

    def to_ref(self):
        """转成规则引擎可判定的鸭子类型 Ref。"""
        from types import SimpleNamespace
        files = list(self.files)
        kind = self.kind or ("output" if self.rewrite_dir else "input")
        return SimpleNamespace(
            kind=kind,
            node_path=self.node_path, parm_name=self.parm_name,
            raw="{}/{}".format(SIM_ROOT, self.label),
            abs_path=files[0] if files else "{}/{}".format(
                SIM_ROOT, self.label),
            token=self.token, files=files, in_hip=self.in_hip,
            absolute_raw=True, rewrite_dir=self.rewrite_dir,
            basedir="{}/geo".format(SIM_ROOT) if self.rewrite_dir else "",
            builtin=self.builtin, expr_tail="", expr_locked=False,
            missing=not files, is_sequence=bool(self.token),
            _sample_id=self.sample_id, _size_bytes=self.size_bytes,
            _category=self.category, _form=self.form, _suffix=self.suffix)


def _seq(prefix, ext, first, last):
    return tuple("{}/{}{:04d}{}".format(SIM_ROOT, prefix, f, ext)
                 for f in range(first, last + 1))


def build_samples():
    """固定内置样本集（版本化，不随机）。"""
    return (
        # 缓存：单帧 / 序列 / 仅 1 帧在盘 / 负帧号
        Sample("cache_single", "cache_static.bgeo.sc", "cache", "single",
               files=("{}/geo/cache_static.bgeo.sc".format(SIM_ROOT),),
               node_path="/obj/geo1/filecache1", parm_name="basedir",
               size_bytes=120 * 1024 * 1024, suffix=".bgeo.sc",
               rewrite_dir=True),
        Sample("cache_seq", "cache.$F4.bgeo.sc", "cache", "sequence",
               files=_seq("geo/cache", ".bgeo.sc", 1001, 1010),
               token="$F", node_path="/obj/geo1/filecache2",
               parm_name="basedir", size_bytes=1500 * 1024 * 1024,
               suffix=".bgeo.sc", rewrite_dir=True),
        Sample("cache_seq_one", "partial.$F4.bgeo.sc", "cache", "sequence",
               files=("{}/geo/partial.1001.bgeo.sc".format(SIM_ROOT),),
               token="$F", node_path="/obj/geo1/filecache3",
               parm_name="basedir", size_bytes=80 * 1024 * 1024,
               suffix=".bgeo.sc", rewrite_dir=True),
        Sample("cache_seq_neg", "neg.$F4.bgeo.sc", "cache", "sequence",
               files=tuple("{}/geo/neg.-{:03d}.bgeo.sc".format(SIM_ROOT, f)
                           for f in (3, 2, 1)),
               token="$F", node_path="/obj/geo1/filecache4",
               parm_name="basedir", size_bytes=300 * 1024 * 1024,
               suffix=".bgeo.sc", rewrite_dir=True),
        # 几何 / Alembic / 模拟
        Sample("geo_single", "hero_base.bgeo.sc", "geo", "single",
               files=("{}/geo/hero_base.bgeo.sc".format(SIM_ROOT),),
               node_path="/obj/geo1/file1", size_bytes=64 * 1024 * 1024,
               suffix=".bgeo.sc"),
        Sample("abc_single", "crowd.abc", "abc", "single",
               files=("{}/abc/crowd.abc".format(SIM_ROOT),),
               node_path="/obj/alembic1", size_bytes=383 * 1024 * 1024,
               suffix=".abc"),
        Sample("sim_seq", "sim_cache.$F4.sim", "sim", "sequence",
               files=_seq("sim/sim_cache", ".sim", 1001, 1005),
               token="$F", node_path="/obj/sim1", size_bytes=900 * 1024 * 1024,
               suffix=".sim"),
        # 贴图：单张 / UDIM / 序列
        Sample("tex_single", "albedo.exr", "tex", "single",
               files=("{}/tex/albedo.exr".format(SIM_ROOT),),
               node_path="/obj/geo1/shop_material1",
               parm_name="basecolor_texture", size_bytes=40 * 1024 * 1024,
               suffix=".exr"),
        Sample("tex_udim", "diffuse.<UDIM>.exr", "tex", "udim",
               files=tuple("{}/tex/diffuse.{}.exr".format(SIM_ROOT, t)
                           for t in (1001, 1002, 1003)),
               token="<UDIM>", node_path="/obj/geo1/principledshader1",
               parm_name="basecolor_texture", size_bytes=117 * 1024 * 1024,
               suffix=".exr"),
        Sample("tex_seq", "anim_tex.$F4.exr", "tex", "sequence",
               files=_seq("tex/anim_tex", ".exr", 1001, 1004),
               token="$F", node_path="/obj/geo1/texseq",
               parm_name="basecolor_texture", size_bytes=200 * 1024 * 1024,
               suffix=".exr"),
        # 视频 / 相机背景 / 数字资产 / 脚本 / 内置 / 渲染输出 / 其他
        Sample("flip_video", "turntable.mp4", "flip", "single",
               files=("{}/flip/turntable.mp4".format(SIM_ROOT),),
               node_path="/obj/comp1/mp4source1", size_bytes=380 * 1024 * 1024,
               suffix=".mp4"),
        Sample("lut_cube", "grade.cube", "other", "single",
               files=("{}/img/grade.cube".format(SIM_ROOT),),
               node_path="/obj/cam1", parm_name="vm_background",
               size_bytes=8 * 1024 * 1024, suffix=".cube"),
        Sample("hda_def", "tool.hda", "hda", "single",
               files=("{}/otls/tool.hda".format(SIM_ROOT),),
               node_path="/obj/tool1", parm_name="",
               size_bytes=12 * 1024 * 1024, suffix=".hda"),
        Sample("script_py", "setup.py", "scripts", "single",
               files=("{}/scripts/setup.py".format(SIM_ROOT),),
               node_path="/obj/pythonnode1", parm_name="python",
               size_bytes=1024 * 32, suffix=".py"),
        Sample("builtin_geo", "defgeo.bgeo", "builtin", "single",
               files=("{}/geo/defgeo.bgeo".format(SIM_ROOT),),
               node_path="/obj/geo2/file2", parm_name="file",
               size_bytes=2 * 1024 * 1024, suffix=".bgeo", builtin=True),
        Sample("render_out", "render.$F4.exr", "render", "sequence",
               files=_seq("render/render", ".exr", 1001, 1003),
               token="$F", node_path="/out/rop1", parm_name="vm_picture",
               size_bytes=450 * 1024 * 1024, suffix=".exr", kind="output"),
        # 边界：无帧号可提取 / 版本号非帧号 / 缺失
        Sample("nofn_static", "static_cache.bgeo.sc", "cache", "single",
               files=("{}/geo/static_cache.bgeo.sc".format(SIM_ROOT),),
               node_path="/obj/geo1/filecache5", parm_name="sopoutput",
               size_bytes=50 * 1024 * 1024, suffix=".bgeo.sc",
               kind="output"),
        Sample("version_not_frame", "hero_v1.bgeo.sc", "geo", "single",
               files=("{}/geo/hero_v1.bgeo.sc".format(SIM_ROOT),),
               node_path="/obj/geo1/file3", size_bytes=30 * 1024 * 1024,
               suffix=".bgeo.sc"),
        Sample("missing_tex", "missing.exr", "tex", "missing",
               files=(), node_path="/obj/geo1/missing_tex",
               parm_name="basecolor_texture", size_bytes=0, suffix=".exr"),
    )


@dataclass
class SimRow:
    """一个样本的模拟结果。"""

    sample_id: str
    label: str
    category: str
    form: str
    decision: str
    reason: str
    rule_ids: tuple = ()
    selected: int = 0
    original: int = 0
    behavior_notes: tuple = ()
    anomaly: str = ""

    @property
    def downgraded(self):
        return self.original > self.selected


@dataclass
class SimResult:
    """一次模拟验证的完整结果。"""

    rows: list = field(default_factory=list)
    problems: list = field(default_factory=list)
    sample_set_version: int = SAMPLE_SET_VERSION

    @property
    def total(self):
        return len(self.rows)

    @property
    def included(self):
        return sum(1 for r in self.rows if r.decision == "include")

    @property
    def excluded(self):
        return sum(1 for r in self.rows if r.decision == "exclude")

    @property
    def anomaly(self):
        return sum(1 for r in self.rows if r.decision == "anomaly")

    @property
    def downgraded(self):
        """行为降级数：**只算被纳入的**样本（排除/异常行的 selected 恒为 0，
        计入降级会把「被排除」误报成「被打包行为降级」）。"""
        return sum(1 for r in self.rows
                   if r.decision == "include" and r.downgraded)

    def render(self):
        """渲染成文本（UI 直接显示）。"""
        lines = ["样本总数 {} · 模拟纳入 {} · 模拟排除 {} · 异常 {}".format(
            self.total, self.included, self.excluded, self.anomaly)]
        if self.downgraded:
            lines.append("行为降级 {} 项".format(self.downgraded))
        lines.append("")
        for row in self.rows:
            mark = {"include": "纳入", "exclude": "排除",
                    "anomaly": "异常"}.get(row.decision, row.decision)
            lines.append("[{}] {}（{} · {}）".format(
                mark, row.label, row.category, row.form))
            lines.append("    判定: {}".format(row.reason))
            if row.rule_ids:
                lines.append("    命中规则: {}".format(
                    ", ".join(row.rule_ids)))
            if row.decision == "include" and row.original:
                if row.downgraded:
                    lines.append("    行为: 原 {} 个文件 → 实带 {} 个".format(
                        row.original, row.selected))
                else:
                    lines.append("    行为: 全部打包（{} 个文件）".format(
                        row.original))
            for note in row.behavior_notes:
                lines.append("    {}".format(note))
        lines.append("")
        lines.append("注意：样本是工具维护的代表性虚拟资产；"
                     "模拟结果不预测真实工程数量或容量。")
        return "\n".join(lines)


def _sample_values(ref, sample):
    """样本的字段值（体积直接取样本给定值，不碰文件系统）。"""
    values = _rules.field_values(ref)
    values["size_bytes"] = sample.size_bytes
    return values


def check_samples(samples=None):
    """样本自检：声明的 ``category`` / ``form`` 是否与派生结果一致。

    返回不一致列表（空 = 通过）。样本集是版本化的固定数据，声明与派生劈叉
    会让「示例数据」误导用户——**必须一致**，否则规则预览里看到的分类不是
    真实引擎会给的分类。
    """
    from houtools.package import collect as _collect
    from houtools.package import form as _form

    samples = samples if samples is not None else build_samples()
    problems = []
    for sample in samples:
        ref = sample.to_ref()
        derived_cat = _collect.group_key_for(ref)
        if derived_cat != sample.category:
            problems.append("{}: 声明分类 {!r} ≠ 派生 {!r}".format(
                sample.sample_id, sample.category, derived_cat))
        derived_form = _form.form_of(ref)
        if derived_form != sample.form:
            problems.append("{}: 声明形态 {!r} ≠ 派生 {!r}".format(
                sample.sample_id, sample.form, derived_form))
    return problems


def simulate(profile, samples=None):
    """用固定样本集跑规则，返回 :class:`SimResult`。

    **同一判定引擎**：模拟样本与真实资产走 ``rules.evaluate`` /
    ``behavior.apply_behaviors`` 同一套逻辑（规划稿验收要求）。

    样本的体积直接取 ``size_bytes`` 字段（不碰文件系统）——虚拟路径
    scandir 读不到，会让体积条件永远不命中。样本的 ``category`` / ``form``
    也在样本里显式给定，但**分类仍由 ``group_key_for`` 派生**（保持与真实
    资产同一口径）；样本声明的分类只用于显示，两者不一致时以派生结果为准。
    """
    samples = samples if samples is not None else build_samples()
    result = SimResult()
    result.problems = _rules.validate_profile(profile)

    refs = [sample.to_ref() for sample in samples]
    values_map = {}
    for index, (sample, ref) in enumerate(zip(samples, refs)):
        values_map[index] = _sample_values(ref, sample)

    verdicts = [_rules.evaluate(ref, profile, values=values_map[i])
                for i, ref in enumerate(refs)]
    included = {i for i, v in enumerate(verdicts) if v.included}
    selections = _behavior.apply_behaviors(
        refs, profile, included, values_map=values_map)

    for index, (sample, ref, verdict) in enumerate(
            zip(samples, refs, verdicts)):
        selection = selections.get(index)
        selected = len(selection.files) if selection else 0
        notes = tuple(n.detail.splitlines()[0]
                      for n in (selection.notes if selection else [])
                      if n.kind in ("applied", "skipped", "no_files"))
        values = values_map[index]
        result.rows.append(SimRow(
            sample_id=sample.sample_id, label=sample.label,
            category=values.get("category", sample.category),
            form=values.get("form", sample.form),
            decision=verdict.decision, reason=verdict.reason,
            rule_ids=verdict.rule_ids, selected=selected,
            original=len(sample.files), behavior_notes=notes,
            anomaly=verdict.anomaly))
    return result
