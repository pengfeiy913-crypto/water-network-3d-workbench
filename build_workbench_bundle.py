"""构建 3D 水力工作台主数据包（支持任意 water-pipe-hydraulics V2/V1 兼容项目）。

通过命令行 --model / --raw-cad / --name / --out 指定源模型与输出路径；
严格只读访问源模型目录，仅写入目标 bundle JSON。
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engine.hydraulics import (
    GB_WALL_THICKNESS,
    SDR_PN_MPA,
    compute_baseline_hash,
    compute_zones,
    solve_hydraulics,
)
from engine.terrain_tin import build_terrain_and_pipe_3d
from engine.water_hammer import compute_water_hammer_screening
from importers import CONTRACT_VERSION, format_report_text, validate_handoff_model

BASE_DIR = Path(__file__).resolve().parent
WORKBENCH_DIR = BASE_DIR
OUT_BUNDLE_PATH = WORKBENCH_DIR / "data" / "workbench_bundle.json"
DEFAULT_DEMO_PROJECT_NAME = "山区示范村供水管网 3D 水力工作台（演示基准）"

REQUIRED_MODEL_FIELDS: Tuple[str, ...] = (
    "nodes",
    "pipes",
    "ordered_pipe_rows",
    "tin",
    "tout",
    "root_idx",
    "params",
)

# 契约门禁报告在 bundle["meta"]["handoff_check"] 中全量保留 errors / warnings，
# 便于前端与审计逐条追溯（不做截断，绝不隐藏任何一条错误或告警）。


class HandoffValidationError(ValueError):
    """交接契约 v2.0 严格校验未通过（结构化异常，严禁静默降级吞掉坏数据）。

    Attributes:
        report: ``validate_handoff_model`` 返回的完整报告字典（含 errors / warnings /
            summary / contract_version / status / strict），供 HTTP 层原样下发前端逐条展示。
        error_count / warning_count: 便于快速组装中文错误摘要的计数。
    """

    def __init__(self, report: Dict[str, Any], message: Optional[str] = None) -> None:
        self.report: Dict[str, Any] = report if isinstance(report, dict) else {}
        errors = [e for e in (self.report.get("errors") or []) if isinstance(e, dict)]
        warnings = [w for w in (self.report.get("warnings") or []) if isinstance(w, dict)]
        self.errors = errors
        self.warnings = warnings
        self.error_count = len(errors)
        self.warning_count = len(warnings)
        self.status = str(self.report.get("status") or "FAIL")
        self.contract_version = str(self.report.get("contract_version") or CONTRACT_VERSION)
        self.report_text = format_report_text(self.report)
        self.summary_text = message or (
            f"交接契约 v{self.contract_version} 严格校验未通过（共 {self.error_count} 项错误），"
            "已拦截导入以防数据失真。"
        )
        detail_lines = [self.summary_text]
        for i, err in enumerate(errors[:12], 1):
            detail_lines.append(
                f"  [{i}] {err.get('code', '')} · {err.get('field', '')}：{err.get('message', '')}"
                f"（修复建议：{err.get('fix_hint', '')}）"
            )
        if self.error_count > 12:
            detail_lines.append(f"  …… 其余 {self.error_count - 12} 项错误详见 handoff_report。")
        detail_lines.append(
            "请按修复指引使用 water-pipe-hydraulics v3 修正模型后重新导入；"
            "确认风险后也可显式勾选“允许旧版 V1 模型兼容降级导入（不推荐）”。"
        )
        super().__init__("\n".join(detail_lines))


def _handoff_check_meta(report: Dict[str, Any]) -> Dict[str, Any]:
    """把门禁报告整理成 bundle["meta"]["handoff_check"] 的固定结构（前端可直接消费）。

    errors / warnings 全量保留（不截断），确保告警清单可逐条追溯、绝不静默隐瞒。
    """
    errors = [e for e in (report.get("errors") or []) if isinstance(e, dict)]
    warnings = [w for w in (report.get("warnings") or []) if isinstance(w, dict)]
    degraded = str(report.get("status") or "") != "PASS"
    return {
        "degraded": bool(degraded),
        "status": str(report.get("status") or ("FAIL" if degraded else "PASS")),
        "contract_version": str(report.get("contract_version") or CONTRACT_VERSION),
        "strict": bool(report.get("strict", True)),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "summary": report.get("summary") or {},
    }


def _run_handoff_gate(
    raw_model: Any,
    *,
    raw_cad_dir: Optional[Path] = None,
    strict: bool = True,
    allow_legacy_fallback: bool = False,
) -> Dict[str, Any]:
    """执行契约 v2.0 门禁；严格模式下未通过即抛 HandoffValidationError。"""
    report = validate_handoff_model(raw_model, raw_cad_dir=raw_cad_dir, strict=bool(strict))
    if report.get("status") != "PASS" and not allow_legacy_fallback:
        raise HandoffValidationError(report)
    return report


def _str_keyed_dict(d: Dict[int, Any]) -> Dict[str, Any]:
    return {str(k): v for k, v in d.items()}


def find_raw_cad_dir(model_path: Path, raw_cad_dir: Optional[Path] = None) -> Optional[Path]:
    """智能查找项目关联的 raw_cad 目录（只读探测）。

    查找优先级：
    1. 显式传入的 raw_cad_dir；
    2. model_path 同目录下的 raw_cad/；
    3. 同级同前缀目录 *_v1/raw_cad（及同前缀其他 *_v*/raw_cad）；
    4. model_path 同目录本身（适配前端平铺上传 gcd.tsv / pipes.jsonl 场景）。
    """
    if raw_cad_dir is not None:
        rc = Path(raw_cad_dir)
        return rc if rc.is_dir() else None

    parent = Path(model_path).resolve().parent
    # 1) model_path.parent / "raw_cad"
    direct_rc = parent / "raw_cad"
    if direct_rc.is_dir() and ((direct_rc / "gcd.tsv").is_file() or (direct_rc / "pipes.jsonl").is_file()):
        return direct_rc

    # 2) 同级 *_v1/raw_cad 同前缀目录（如 山区示范村_水力计算_v2 -> 山区示范村_水力计算_v1/raw_cad）
    dir_name = parent.name
    m = re.match(r"^(.*?)[_\-\s]?[vV]\d+$", dir_name)
    if m and parent.parent.is_dir():
        prefix = m.group(1)
        if prefix:
            # 优先 *_v1/raw_cad
            for sep in ("_", "-", " ", ""):
                cand_v1 = parent.parent / f"{prefix}{sep}v1" / "raw_cad"
                if cand_v1.is_dir() and ((cand_v1 / "gcd.tsv").is_file() or (cand_v1 / "pipes.jsonl").is_file()):
                    return cand_v1
            # 其次任意同前缀 *_v*/raw_cad
            try:
                siblings = sorted(parent.parent.iterdir(), key=lambda p: p.name)
            except OSError:
                siblings = []
            for sib in siblings:
                if not sib.is_dir() or sib == parent:
                    continue
                if sib.name.startswith(prefix):
                    cand = sib / "raw_cad"
                    if cand.is_dir() and ((cand / "gcd.tsv").is_file() or (cand / "pipes.jsonl").is_file()):
                        return cand

    # 3) model_path 同目录平铺（如 uploaded_src/gcd.tsv）
    if (parent / "gcd.tsv").is_file() or (parent / "pipes.jsonl").is_file():
        return parent

    # 若 direct_rc 目录存在但暂空，也返回以便元信息可见
    if direct_rc.is_dir():
        return direct_rc
    return None


def _normalize_model_impl(raw_model: Any) -> Tuple[Dict[str, Any], List[str]]:
    """v1 归一化兜底实现（不做契约门禁，仅供内部与兼容降级路径复用）。

    对完整 V2 模型（如标准示范基准模型）保持原值零改动，确保 baseline_hash 完全一致。
    """
    if not isinstance(raw_model, dict):
        raise ValueError("导入的 network_model.json 顶层必须为 JSON 对象（dict），请提供 water-pipe-hydraulics V2 格式文件。")

    missing = [k for k in REQUIRED_MODEL_FIELDS if k not in raw_model or raw_model[k] is None]
    if missing:
        raise ValueError(
            f"导入的 network_model.json 缺少必要拓扑字段：{', '.join(missing)}。"
            "请提供 water-pipe-hydraulics V2 格式的完整 network_model.json。"
        )

    nodes_raw = raw_model["nodes"]
    pipes_raw = raw_model["pipes"]
    ordered_raw = raw_model["ordered_pipe_rows"]
    params_raw = raw_model["params"]
    tin_raw = raw_model["tin"]
    tout_raw = raw_model["tout"]

    if not isinstance(nodes_raw, list) or len(nodes_raw) == 0:
        raise ValueError("network_model.json 中的 nodes 必须为非空列表。")
    if not isinstance(pipes_raw, list):
        raise ValueError("network_model.json 中的 pipes 必须为列表。")
    if not isinstance(ordered_raw, list):
        raise ValueError("network_model.json 中的 ordered_pipe_rows 必须为列表。")
    if not isinstance(params_raw, dict):
        raise ValueError("network_model.json 中的 params 必须为 JSON 对象。")
    if not isinstance(tin_raw, dict) or not isinstance(tout_raw, dict):
        raise ValueError("network_model.json 中的 tin / tout 必须为 JSON 对象（欧拉序映射）。")

    try:
        root_idx = int(raw_model["root_idx"])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"network_model.json 中的 root_idx 无效：{raw_model['root_idx']}") from exc

    model = copy.deepcopy(raw_model)
    compat_notes: List[str] = []

    # 校验节点字段并保证按 idx 0..N-1 对齐
    nodes: List[Dict[str, Any]] = model["nodes"]
    for pos, nd in enumerate(nodes):
        if not isinstance(nd, dict):
            raise ValueError(f"nodes[{pos}] 格式无效，必须为对象。")
        for rk in ("idx", "x", "y", "final_elev", "node_number"):
            if rk not in nd or nd[rk] is None:
                raise ValueError(f"节点 nodes[{pos}] 缺少必要字段 '{rk}'，请检查是否为标准 V2 格式 network_model.json。")
    if any(int(nd["idx"]) != i for i, nd in enumerate(nodes)):
        nodes.sort(key=lambda n: int(n["idx"]))
        if any(int(nd["idx"]) != i for i, nd in enumerate(nodes)):
            raise ValueError("nodes 中的 idx 必须为连续的 0..N-1 索引，请检查 V2 模型拓扑完整性。")

    n_nodes = len(nodes)
    if root_idx < 0 or root_idx >= n_nodes:
        raise ValueError(f"root_idx={root_idx} 越界（当前节点总数 {n_nodes}）。")

    # 校验管段字段与管径国标合规性
    pipes: List[Dict[str, Any]] = model["pipes"]
    pipe_by_pi: Dict[int, Dict[str, Any]] = {}
    out_degree: Dict[int, int] = {i: 0 for i in range(n_nodes)}
    for pos, p in enumerate(pipes):
        if not isinstance(p, dict):
            raise ValueError(f"pipes[{pos}] 格式无效，必须为对象。")
        for rk in ("pi", "u_dir", "v_dir", "de"):
            if rk not in p or p[rk] is None:
                raise ValueError(f"管段 pipes[{pos}] 缺少必要字段 '{rk}'，请检查是否为标准 V2 格式 network_model.json。")
        pi = int(p["pi"])
        u = int(p["u_dir"])
        v = int(p["v_dir"])
        de = int(p["de"])
        if u < 0 or u >= n_nodes or v < 0 or v >= n_nodes:
            raise ValueError(f"管段 pi={pi} 的端点索引越界（u_dir={u}, v_dir={v}, 节点数={n_nodes}）。")
        if de not in GB_WALL_THICKNESS:
            raise ValueError(f"管段 pi={pi} 的公称外径 De{de} 不在国标 PE100 壁厚表（GB/T 13663.2-2018）中。")
        if p.get("center_len") is None or p.get("geom_len") is None:
            dist = math.hypot(
                float(nodes[v]["x"]) - float(nodes[u]["x"]),
                float(nodes[v]["y"]) - float(nodes[u]["y"]),
            )
            if p.get("geom_len") is None:
                p["geom_len"] = float(p["center_len"]) if p.get("center_len") is not None else max(dist, 0.1)
                compat_notes.append(f"管段 pi={pi} 缺少 geom_len，已自动补齐")
            if p.get("center_len") is None:
                p["center_len"] = float(p["geom_len"])
                compat_notes.append(f"管段 pi={pi} 缺少 center_len，已自动补齐")
        pipe_by_pi[pi] = p

    ordered_pis = [int(x) for x in ordered_raw]
    for pi in ordered_pis:
        if pi not in pipe_by_pi:
            raise ValueError(f"ordered_pipe_rows 引用了不存在的管段 pi={pi}，请检查模型拓扑一致性。")
        u = int(pipe_by_pi[pi]["u_dir"])
        out_degree[u] = out_degree.get(u, 0) + 1

    # 补齐可选顶层拓扑字段：leaves / lines_meta / node_hh
    if "leaves" not in model or not isinstance(model["leaves"], list):
        model["leaves"] = [i for i in range(n_nodes) if out_degree.get(i, 0) == 0 and i != root_idx]
        compat_notes.append(f"原模型缺少 leaves，已按树拓扑自动推算（共 {len(model['leaves'])} 个末端）")

    if "lines_meta" not in model or not isinstance(model["lines_meta"], list):
        line_groups: Dict[str, List[Dict[str, Any]]] = {}
        for pi in ordered_pis:
            p = pipe_by_pi[pi]
            lname = str(p.get("line_name") or "主管")
            line_groups.setdefault(lname, []).append(p)
        lines_meta: List[Dict[str, Any]] = []
        for lname, segs in line_groups.items():
            lines_meta.append({
                "line_name": lname,
                "parent_line": str(segs[0].get("parent_line") or "-"),
                "fork_station_m": float(segs[0].get("fork_station_m") or 0.0),
                "fork_station_str": str(segs[0].get("fork_station_str") or "-"),
                "total_len_m": sum(float(s["center_len"]) for s in segs),
                "seg_count": len(segs),
                "start_node": nodes[int(segs[0]["u_dir"])]["node_number"],
                "end_node": nodes[int(segs[-1]["v_dir"])]["node_number"],
            })
        model["lines_meta"] = lines_meta
        compat_notes.append("原模型缺少 lines_meta，已根据管段 line_name 自动汇总生成")

    node_hh_raw = model.get("node_hh")
    if not isinstance(node_hh_raw, dict) or sum(int(v) for v in node_hh_raw.values()) <= 0:
        leaves_list = [int(x) for x in model["leaves"]]
        if leaves_list:
            model["node_hh"] = {str(li): 1 for li in leaves_list}
        else:
            model["node_hh"] = {str(root_idx): 1}
        compat_notes.append(
            f"原模型缺少 node_hh（V1 样式模型），已按 {len(model['node_hh'])} 个末端节点各 1 户自动补齐以兼容水力求解"
        )

    # 补齐可选 params 参数（仅在缺失或为 None 时填入，完整 V2 参数保持原值不变）
    params: Dict[str, Any] = model["params"]
    filled_param_keys: List[str] = []

    def _ensure_param(key: str, default_val: Any) -> None:
        if key not in params or params[key] is None:
            params[key] = default_val
            filled_param_keys.append(f"{key}={default_val}")

    _ensure_param("cover_m", 1.0)
    _ensure_param("ch", 140.0)
    _ensure_param("local_coeff", 0.1)
    _ensure_param("pressure_threshold_m", 70.0)
    _ensure_param("default_sdr", "SDR17")
    _ensure_param("high_sdr", "SDR11")
    _ensure_param("vel_min", 0.3)
    _ensure_param("vel_max", 0.8)
    _ensure_param("fh_min", 16.0)
    _ensure_param("fh_max", 40.0)
    _ensure_param("kd", 1.3)
    _ensure_param("kh", 2.0)
    _ensure_param("quota_l_cap_d", 130.0)
    _ensure_param("leak_rate", 0.1)
    _ensure_param("unforeseen_rate", 0.08)

    sum_hh = max(1, sum(int(v) for v in model["node_hh"].values()))
    if "total_hh" not in params or params["total_hh"] is None or float(params["total_hh"]) <= 0:
        params["total_hh"] = sum_hh
        filled_param_keys.append(f"total_hh={sum_hh}")

    if "population" not in params or params["population"] is None or float(params["population"]) <= 0:
        demo_q = params.get("total_demo_flow_ls")
        if demo_q is not None and float(demo_q) > 0:
            denom = (
                float(params["quota_l_cap_d"])
                * (1.0 + float(params["leak_rate"]))
                * (1.0 + float(params["unforeseen_rate"]))
                * float(params["kh"])
            )
            est_pop = max(1, int(round(float(demo_q) * 86400.0 / max(denom, 1e-6))))
        else:
            est_pop = max(1, int(round(float(params["total_hh"]) * 3.0)))
        params["population"] = est_pop
        filled_param_keys.append(f"population={est_pop}")

    if "start_hgl_m" not in params or params["start_hgl_m"] is None:
        root_elev = float(nodes[root_idx]["final_elev"])
        node_hyd_raw = model.get("node_hyd") or {}
        root_nh = node_hyd_raw.get(str(root_idx)) if isinstance(node_hyd_raw, dict) else None
        if isinstance(root_nh, dict) and root_nh.get("hgl") is not None:
            est_hgl = round(float(root_nh["hgl"]), 3)
        elif params.get("start_head_m") is not None:
            est_hgl = round(root_elev + float(params["start_head_m"]), 3)
        else:
            est_hgl = round(root_elev + 40.0, 3)
        params["start_hgl_m"] = est_hgl
        filled_param_keys.append(f"start_hgl_m={est_hgl}")

    if "root_out_de" not in params or params["root_out_de"] is None:
        first_out_de = 110
        for pi in ordered_pis:
            if int(pipe_by_pi[pi]["u_dir"]) == root_idx:
                first_out_de = int(pipe_by_pi[pi]["de"])
                break
        params["root_out_de"] = first_out_de
        filled_param_keys.append(f"root_out_de={first_out_de}")

    if filled_param_keys:
        compat_notes.append(
            "检测到 V1 样式或精简模型，已按行业默认值自动补齐缺失参数：" + "、".join(filled_param_keys)
        )

    return model, compat_notes


def _gate_and_normalize(
    raw_model: Any,
    raw_cad_dir: Optional[Path] = None,
    strict: bool = True,
    allow_legacy_fallback: bool = False,
) -> Tuple[Dict[str, Any], List[str], Dict[str, Any]]:
    """门禁 + 归一化的单一实现，供 validate_and_normalize_model 与 build_project_bundle 共用。

    Returns:
        (归一化模型, 兼容性说明列表, handoff_check 元信息)
    """
    report = _run_handoff_gate(
        raw_model,
        raw_cad_dir=raw_cad_dir,
        strict=strict,
        allow_legacy_fallback=allow_legacy_fallback,
    )
    check = _handoff_check_meta(report)
    normalized, compat_notes = _normalize_model_impl(raw_model)
    compat_notes.insert(
        0,
        (
            "交接契约 v2.0 严格校验通过（PASS，警告 %d 项）" % check["warning_count"]
            if not check["degraded"]
            else "交接契约 v2.0 校验未通过（%s），已按旧版 V1 兼容降级模式导入（错误 %d 项 / 警告 %d 项）"
            % (check["status"], check["error_count"], check["warning_count"])
        ),
    )
    return normalized, compat_notes, check


def validate_and_normalize_model(
    raw_model: Any,
    *,
    raw_cad_dir: Optional[Path] = None,
    strict: bool = True,
    allow_legacy_fallback: bool = False,
) -> Tuple[Dict[str, Any], List[str]]:
    """校验 network_model.json 并按交接契约 v2.0 门禁归一化。

    门禁顺序：
    1. 先调用 ``validate_handoff_model(raw_model, raw_cad_dir=..., strict=...)``；
    2. 报告非 PASS 且 ``allow_legacy_fallback=False`` 时直接抛
       :class:`HandoffValidationError`，**严禁**静默按“每末端 1 户”“40m 默认水头”
       “直线弦长”吞掉坏数据；
    3. ``allow_legacy_fallback=True`` 时放行走原有 v1 归一化兜底流程，但降级事实会由
       ``build_project_bundle`` 写入 ``bundle["meta"]["handoff_check"]``（degraded=True）。

    Returns:
        (归一化后的模型, 兼容性说明列表)。兼容性列表首项记录门禁结论。
    """
    normalized, compat_notes, _check = _gate_and_normalize(
        raw_model,
        raw_cad_dir=raw_cad_dir,
        strict=strict,
        allow_legacy_fallback=allow_legacy_fallback,
    )
    return normalized, compat_notes


def build_project_bundle(
    model_path: Path,
    raw_cad_dir: Optional[Path] = None,
    project_name: Optional[str] = None,
    out_bundle_path: Optional[Path] = None,
    strict: bool = True,
    allow_legacy_fallback: bool = False,
) -> Dict[str, Any]:
    """通用项目数据包构建入口：支持任意 water-pipe-hydraulics V2（及兼容 V1）项目。

    Args:
        model_path: network_model.json 文件路径（严格只读访问）。
        raw_cad_dir: 可选 raw_cad 目录路径；未传时自动探测同目录 raw_cad/、同级 *_v1/raw_cad 等。
        project_name: 可选项目展示名称；未传时根据目录名自动生成。
        out_bundle_path: 可选输出 bundle JSON 路径；传入时自动创建父目录并写入。
        strict: 交接契约严格模式（默认 True，要求管段 verts 内嵌于模型）。
        allow_legacy_fallback: 是否允许旧版 V1 模型兼容降级导入（默认 False，校验失败即抛
            :class:`HandoffValidationError`；置 True 时降级事实会写入
            ``bundle["meta"]["handoff_check"]``，绝不静默隐瞒）。

    Raises:
        HandoffValidationError: 严格模式下契约 v2.0 校验未通过（含完整 handoff_report）。
    """
    m_path = Path(model_path)
    if not m_path.is_file():
        raise FileNotFoundError(f"未找到管网模型文件：{m_path}")

    try:
        raw_model = json.loads(m_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"模型文件不是合法的 JSON 格式（{m_path.name}）：第 {exc.lineno} 行解析失败。") from exc

    resolved_raw_cad = find_raw_cad_dir(m_path, raw_cad_dir=raw_cad_dir)

    # 交接契约 v2.0 门禁：先校验，再归一化（校验失败即拦截，不落盘、不建包）
    model, compat_notes, handoff_check = _gate_and_normalize(
        raw_model,
        raw_cad_dir=resolved_raw_cad,
        strict=strict,
        allow_legacy_fallback=allow_legacy_fallback,
    )
    baseline_hash = compute_baseline_hash(model)

    gcd_path: Optional[Path] = None
    pipes_jsonl_path: Optional[Path] = None
    if resolved_raw_cad is not None:
        cand_gcd = resolved_raw_cad / "gcd.tsv"
        if cand_gcd.is_file():
            gcd_path = cand_gcd
        cand_pipes = resolved_raw_cad / "pipes.jsonl"
        if cand_pipes.is_file():
            pipes_jsonl_path = cand_pipes

    # 1. 动水压 & 静水压双工况基准求解（check 模式）
    hyd_dyn = solve_hydraulics(model, scenario=None, condition="dynamic", mode="check")
    hyd_sta = solve_hydraulics(model, scenario=None, condition="static", mode="check")

    # 2. 基准片区分层
    zones = compute_zones(model, scenario=None, hyd_res=hyd_dyn)

    # 3. 管廊带状 TIN、3D 管段几何与沿线空间隐患审计（优雅兼容无 gcd.tsv / 无 pipes.jsonl）
    terrain_bundle = build_terrain_and_pipe_3d(
        model,
        gcd_tsv_path=gcd_path,
        max_edge_m=100.0,
        interp_max_edge_m=80.0,
        interp_max_gcd_dist_m=30.0,
        arc_sagitta_tol_m=0.05,
        crest_thresh_m=1.0,
        trough_thresh_m=1.0,
        pipes_jsonl_path=pipes_jsonl_path,
    )

    # 4. 全网基准水锤波速与直接关阀茹科夫斯基初筛
    wh_base = compute_water_hammer_screening(model, hyd_dyn, scope="whole_network")

    # 5. 组装前端/导出器统一消费的节点与管段视图
    nodes_3d_map = {n["idx"]: n["local_ground"] for n in terrain_bundle["nodes_3d"]}
    pipes_3d_map = {p["pi"]: p for p in terrain_bundle["pipes_3d"]}
    leaves_set = set(int(x) for x in model["leaves"])
    node_hh_map = {int(k): int(v) for k, v in model["node_hh"].items()}

    nodes_out = []
    for n in model["nodes"]:
        ni = int(n["idx"])
        nodes_out.append({
            "idx": ni,
            "handle": n.get("handle", ""),
            "node_number": n["node_number"],
            "well_type": n.get("well_type", "一般节点"),
            "block": n.get("block", ""),
            "x": float(n["x"]),
            "y": float(n["y"]),
            "final_elev": float(n["final_elev"]),
            "is_interpolated": bool(n.get("is_interpolated", False)),
            "elev_source": n.get("elev_source", ""),
            "local_ground": nodes_3d_map[ni],
            "hh": node_hh_map.get(ni, 0),
            "is_leaf": ni in leaves_set,
        })

    pipes_out = []
    for p in model["pipes"]:
        pi = int(p["pi"])
        p3 = pipes_3d_map[pi]
        pipes_out.append({
            "pi": pi,
            "handle": p.get("handle", ""),
            "u_dir": int(p["u_dir"]),
            "v_dir": int(p["v_dir"]),
            "line_name": p.get("line_name", ""),
            "parent_line": p.get("parent_line", "-"),
            "fork_station_m": float(p.get("fork_station_m", 0.0)),
            "fork_station_str": p.get("fork_station_str", "-"),
            "start_sta_m": float(p.get("start_sta_m", 0.0)),
            "end_sta_m": float(p.get("end_sta_m", 0.0)),
            "start_sta_str": p.get("start_sta_str", ""),
            "end_sta_str": p.get("end_sta_str", ""),
            "geom_len": float(p["geom_len"]),
            "center_len": float(p["center_len"]),
            "label_len": p.get("label_len"),
            "de": int(p["de"]),
            "de_source": p.get("de_source", ""),
            "is_dn40_typo": bool(p.get("is_dn40_typo", False)),
            "vertex_count": p3["vertex_count"],
            "interp_fallback": p3["interp_fallback"],
            "local_pipe_pts": p3["local_pipe_pts"],
            "local_ground_pts": p3["local_ground_pts"],
            "profile_samples": p3["profile_samples"],
        })

    resolved_name = (project_name or "").strip()
    if not resolved_name:
        resolved_name = m_path.parent.name or "未命名供水管网项目"

    t_stats = terrain_bundle["stats"]
    bundle: Dict[str, Any] = {
        "meta": {
            "schema_version": "wn3d-workbench-bundle-v1.0",
            "project_name": resolved_name,
            "baseline_hash": baseline_hash,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source_model_path": str(m_path),
            "source_gcd_path": str(gcd_path) if gcd_path else "",
            "source_pipes_jsonl_path": str(pipes_jsonl_path) if pipes_jsonl_path else "",
            "gcd_source": t_stats.get("gcd_source", "nodes_only"),
            "pipe_geom_source": t_stats.get("pipe_geom_source", "model_verts"),
            "compat_notes": compat_notes,
            "handoff_check": handoff_check,
            "coord_convention": terrain_bundle["coord_convention"],
            "origin": terrain_bundle["origin"],
            "elev_range": terrain_bundle["elev_range"],
        },
        "gb_wall_thickness": {str(k): v for k, v in GB_WALL_THICKNESS.items()},
        "sdr_pn_mpa": SDR_PN_MPA,
        "params": model["params"],
        "topology": {
            "root_idx": int(model["root_idx"]),
            "ordered_pipe_rows": [int(x) for x in model["ordered_pipe_rows"]],
            "leaves": [int(x) for x in model["leaves"]],
            "lines_meta": model["lines_meta"],
            "tin": model["tin"],
            "tout": model["tout"],
            "node_hh": model["node_hh"],
            "hh_items": model.get("hh_items", []),
            "hh_cum_items": model.get("hh_cum_items", []),
            "inherit_notes": model.get("inherit_notes", {}),
            "dn40_notes": model.get("dn40_notes", {}),
            "interp_info": model.get("interp_info", {}),
        },
        "nodes": nodes_out,
        "pipes": pipes_out,
        "terrain": {
            "tin": terrain_bundle["tin"],
            "spatial_audit": terrain_bundle["spatial_audit"],
            "stats": t_stats,
        },
        "baseline_results": {
            "dynamic": {
                "summary": hyd_dyn["summary"],
                "node_hyd": _str_keyed_dict(hyd_dyn["node_hyd"]),
                "pipe_hyd": _str_keyed_dict(hyd_dyn["pipe_hyd"]),
            },
            "static": {
                "summary": hyd_sta["summary"],
                "node_hyd": _str_keyed_dict(hyd_sta["node_hyd"]),
                "pipe_hyd": _str_keyed_dict(hyd_sta["pipe_hyd"]),
            },
        },
        "baseline_zones": {
            "topo_branches": zones["topo_branches"],
            "pressure_zones": zones["pressure_zones"],
            "custom_zones": zones["custom_zones"],
            "node_to_topo_zone": _str_keyed_dict(zones["node_to_topo_zone"]),
            "node_to_pressure_zone": _str_keyed_dict(zones["node_to_pressure_zone"]),
        },
        "water_hammer_baseline": wh_base,
    }

    if out_bundle_path is not None:
        out_p = Path(out_bundle_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(bundle, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return bundle


def build_bundle(
    model_path: Path,
    gcd_path: Optional[Path] = None,
    out_path: Path = OUT_BUNDLE_PATH,
    project_name: Optional[str] = None,
    strict: bool = True,
    allow_legacy_fallback: bool = False,
) -> Dict[str, Any]:
    """生成并保存 3D 水力工作台完整预处理数据包（兼容旧入口签名）。"""
    rc_dir = Path(gcd_path).parent if (gcd_path is not None and Path(gcd_path).is_file()) else (Path(gcd_path) if gcd_path is not None else None)
    return build_project_bundle(
        model_path=Path(model_path),
        raw_cad_dir=rc_dir,
        project_name=project_name,
        out_bundle_path=Path(out_path),
        strict=strict,
        allow_legacy_fallback=allow_legacy_fallback,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="将任意 water-pipe-hydraulics V2（或兼容 V1）项目的 network_model.json 构建为工作台数据包"
    )
    parser.add_argument(
        "--model",
        required=True,
        help="network_model.json 文件路径，或包含 network_model.json 的项目目录路径",
    )
    parser.add_argument(
        "--raw-cad",
        default=None,
        help="可选：raw_cad 目录路径（含 gcd.tsv / pipes.jsonl）；未提供时自动探测同级目录",
    )
    parser.add_argument(
        "--name",
        default=None,
        help="可选：项目展示名称（未提供时默认使用项目目录名）",
    )
    parser.add_argument(
        "--out",
        default=str(OUT_BUNDLE_PATH),
        help="输出 workbench_bundle.json 路径（默认写入本工作台 data/workbench_bundle.json）",
    )
    parser.add_argument(
        "--allow-legacy-fallback",
        action="store_true",
        default=False,
        help="允许旧版 V1 模型兼容降级导入（默认关闭；开启后降级事实写入 meta.handoff_check，绝不静默隐瞒）",
    )
    parser.add_argument(
        "--no-strict",
        dest="strict",
        action="store_false",
        default=True,
        help="放宽交接契约严格模式（允许 verts 回退 raw_cad/pipes.jsonl；默认 strict=True）",
    )
    args = parser.parse_args()

    model_arg = Path(args.model)
    if model_arg.is_dir():
        model_file = model_arg / "network_model.json"
    else:
        model_file = model_arg

    raw_cad_arg = Path(args.raw_cad) if args.raw_cad else None
    out_file = Path(args.out)

    try:
        b = build_project_bundle(
            model_path=model_file,
            raw_cad_dir=raw_cad_arg,
            project_name=args.name,
            out_bundle_path=out_file,
            strict=bool(args.strict),
            allow_legacy_fallback=bool(args.allow_legacy_fallback),
        )
    except HandoffValidationError as exc:
        print("[拦截] " + exc.summary_text, file=sys.stderr)
        for i, err in enumerate(exc.errors, 1):
            print(
                "  [错误 %d] %s | 字段：%s\n          原因：%s\n          修复：%s"
                % (i, err.get("code", ""), err.get("field", ""), err.get("message", ""), err.get("fix_hint", "")),
                file=sys.stderr,
            )
        for i, warn in enumerate(exc.warnings, 1):
            print(
                "  [提示 %d] %s | 字段：%s\n          说明：%s\n          建议：%s"
                % (i, warn.get("code", ""), warn.get("field", ""), warn.get("message", ""), warn.get("fix_hint", "")),
                file=sys.stderr,
            )
        print(
            "请按上述修复指引使用 water-pipe-hydraulics v3 修正模型后重试；"
            "确需兼容历史 V1 模型时可显式追加 --allow-legacy-fallback（降级事实将写入 meta.handoff_check）。",
            file=sys.stderr,
        )
        raise SystemExit(2)
    except ValueError as exc:
        print("[错误] %s" % exc, file=sys.stderr)
        raise SystemExit(2)

    size_kb = out_file.stat().st_size / 1024.0
    print(f"[OK] Saved {out_file} ({size_kb:.1f} KB)")
    print(f"     project_name  = {b['meta']['project_name']}")
    print(f"     baseline_hash = {b['meta']['baseline_hash']}")
    hc = b["meta"].get("handoff_check") or {}
    if hc.get("degraded"):
        print(
            "     handoff_check = 降级导入（status=%s，错误 %s 项 / 警告 %s 项）"
            % (hc.get("status"), hc.get("error_count"), hc.get("warning_count"))
        )
    else:
        print(
            "     handoff_check = 交接契约 v%s 严格校验通过（警告 %s 项）"
            % (hc.get("contract_version", CONTRACT_VERSION), hc.get("warning_count"))
        )
    print(f"     nodes = {len(b['nodes'])}, pipes = {len(b['pipes'])}, total_hh = {b['baseline_results']['dynamic']['summary']['total_hh']}")
    t_st = b["terrain"]["stats"]
    print(f"     TIN tris: raw={t_st['raw_triangle_count']}, kept={t_st['kept_triangle_count']}, filtered={t_st['filtered_triangle_count']}, gcd_source={t_st['gcd_source']}")
    if "gcd_filtered_outliers" in t_st:
        print(f"     GCD outliers filtered = {t_st['gcd_filtered_outliers']}")
    sa = b["terrain"]["spatial_audit"]
    print(f"     Spatial audit: crests={sa['crest_count']}, troughs={sa['trough_count']}")
    wh_s = b["water_hammer_baseline"]["summary"]
    print(f"     Water hammer: a={wh_s['wave_speed_min_ms']}~{wh_s['wave_speed_max_ms']} m/s, high={wh_s['high_risk_count']}, mid={wh_s['mid_risk_count']}, low={wh_s['low_risk_count']}")


if __name__ == "__main__":
    main()
