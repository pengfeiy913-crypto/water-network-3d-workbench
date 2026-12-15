"""唯一权威水力引擎（V2 国标基准口径 + 动/静双工况 + 节点级减压设施 + 片区分层 + 因果归因 + 纵断面）。

严格遵循国标 PE100 壁厚表（GB/T 13663.2-2018）与水力公式，
保证基准态与 V2 Excel 计算书逐行误差 <= 1e-12。
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Tuple

# =============================================================================
# 1. 国标 PE100 给水管壁厚表（GB/T 13663.2-2018，完整保留 V2 口径）
# =============================================================================
GB_WALL_THICKNESS: Dict[int, Dict[str, Optional[float]]] = {
    20:   {"SDR26": None, "SDR21": None, "SDR17": None, "SDR13.6": None, "SDR11": 2.3},
    25:   {"SDR26": None, "SDR21": None, "SDR17": None, "SDR13.6": 2.3,  "SDR11": 2.3},
    32:   {"SDR26": None, "SDR21": None, "SDR17": 2.3,  "SDR13.6": 2.4,  "SDR11": 3.0},
    40:   {"SDR26": None, "SDR21": 2.3,  "SDR17": 2.4,  "SDR13.6": 3.0,  "SDR11": 3.7},
    50:   {"SDR26": 2.3,  "SDR21": 2.4,  "SDR17": 3.0,  "SDR13.6": 3.7,  "SDR11": 4.6},
    63:   {"SDR26": 2.5,  "SDR21": 3.0,  "SDR17": 3.8,  "SDR13.6": 4.7,  "SDR11": 5.8},
    75:   {"SDR26": 2.9,  "SDR21": 3.6,  "SDR17": 4.5,  "SDR13.6": 5.6,  "SDR11": 6.8},
    90:   {"SDR26": 3.5,  "SDR21": 4.3,  "SDR17": 5.4,  "SDR13.6": 6.7,  "SDR11": 8.2},
    110:  {"SDR26": 4.2,  "SDR21": 5.3,  "SDR17": 6.6,  "SDR13.6": 8.1,  "SDR11": 10.0},
    125:  {"SDR26": 4.8,  "SDR21": 6.0,  "SDR17": 7.4,  "SDR13.6": 9.2,  "SDR11": 11.4},
    140:  {"SDR26": 5.4,  "SDR21": 6.7,  "SDR17": 8.3,  "SDR13.6": 10.3, "SDR11": 12.7},
    160:  {"SDR26": 6.2,  "SDR21": 7.7,  "SDR17": 9.5,  "SDR13.6": 11.8, "SDR11": 14.6},
    180:  {"SDR26": 6.9,  "SDR21": 8.6,  "SDR17": 10.7, "SDR13.6": 13.3, "SDR11": 16.4},
    200:  {"SDR26": 7.7,  "SDR21": 9.6,  "SDR17": 11.9, "SDR13.6": 14.7, "SDR11": 18.2},
    225:  {"SDR26": 8.6,  "SDR21": 10.8, "SDR17": 13.4, "SDR13.6": 16.6, "SDR11": 20.5},
    250:  {"SDR26": 9.6,  "SDR21": 11.9, "SDR17": 14.8, "SDR13.6": 18.4, "SDR11": 22.7},
    280:  {"SDR26": 10.7, "SDR21": 13.4, "SDR17": 16.6, "SDR13.6": 20.6, "SDR11": 25.4},
    315:  {"SDR26": 12.1, "SDR21": 15.0, "SDR17": 18.7, "SDR13.6": 23.2, "SDR11": 28.6},
    355:  {"SDR26": 13.6, "SDR21": 16.9, "SDR17": 21.1, "SDR13.6": 26.1, "SDR11": 32.2},
    400:  {"SDR26": 15.3, "SDR21": 19.1, "SDR17": 23.7, "SDR13.6": 29.4, "SDR11": 36.3},
    450:  {"SDR26": 17.2, "SDR21": 21.5, "SDR17": 26.7, "SDR13.6": 33.1, "SDR11": 40.9},
    500:  {"SDR26": 19.1, "SDR21": 23.9, "SDR17": 29.7, "SDR13.6": 36.8, "SDR11": 45.4},
    560:  {"SDR26": 21.4, "SDR21": 26.7, "SDR17": 33.2, "SDR13.6": 41.2, "SDR11": 50.8},
    630:  {"SDR26": 24.1, "SDR21": 30.0, "SDR17": 37.4, "SDR13.6": 46.3, "SDR11": 57.2},
    710:  {"SDR26": 27.2, "SDR21": 33.9, "SDR17": 42.1, "SDR13.6": 52.2, "SDR11": 64.5},
    800:  {"SDR26": 30.6, "SDR21": 38.1, "SDR17": 47.4, "SDR13.6": 58.8, "SDR11": 72.6},
    900:  {"SDR26": 34.4, "SDR21": 42.9, "SDR17": 53.3, "SDR13.6": 66.2, "SDR11": 81.7},
    1000: {"SDR26": 38.2, "SDR21": 47.7, "SDR17": 59.3, "SDR13.6": 72.5, "SDR11": 90.2},
    1200: {"SDR26": 45.9, "SDR21": 57.2, "SDR17": 67.9, "SDR13.6": 88.2, "SDR11": None},
}

SDR_ORDER: Tuple[str, ...] = ("SDR26", "SDR21", "SDR17", "SDR13.6", "SDR11")
SDR_PN_MPA: Dict[str, float] = {
    "SDR26": 0.6,
    "SDR21": 0.8,
    "SDR17": 1.0,
    "SDR13.6": 1.25,
    "SDR11": 1.6,
}

PARAM_LABELS_ZH: Dict[str, str] = {
    "start_hgl_m": "起点控制水压标高",
    "cover_m": "管顶覆土厚度",
    "ch": "海曾-威廉系数 Ch",
    "local_coeff": "局部水损系数",
    "pressure_threshold_m": "SDR11切换阈值",
    "population": "服务人口",
    "quota_l_cap_d": "居民用水定额",
    "leak_rate": "管网漏损率",
    "unforeseen_rate": "未预见用水率",
    "kh": "时变化系数 Kh",
    "fh_min": "欠压阈值",
    "fh_max": "末端高压阈值",
    "vel_min": "经济流速下限",
    "vel_max": "经济流速上限",
    "default_sdr": "默认承压等级",
    "high_sdr": "高压切换等级",
}

PRV_MODE_LABELS_ZH: Dict[str, str] = {
    "none": "未设减压",
    "fixed_outlet": "定出口减压阀",
    "fixed_drop": "固定压降阀",
    "break_tank": "减压池",
}


# =============================================================================
# 2. 基准指纹与拓扑辅助函数
# =============================================================================
def compute_baseline_hash(model: Dict[str, Any]) -> str:
    """对规范化基线数据做 SHA-256 截断 16 位指纹，防止旧方案漂移。"""
    nodes_canon = [
        {
            "idx": int(n["idx"]),
            "node_number": n["node_number"],
            "well_type": n.get("well_type", ""),
            "x": round(float(n["x"]), 6),
            "y": round(float(n["y"]), 6),
            "final_elev": round(float(n["final_elev"]), 6),
        }
        for n in sorted(model["nodes"], key=lambda x: int(x["idx"]))
    ]
    pipes_canon = [
        {
            "pi": int(p["pi"]),
            "u_dir": int(p["u_dir"]),
            "v_dir": int(p["v_dir"]),
            "center_len": round(float(p["center_len"]), 6),
            "geom_len": round(float(p["geom_len"]), 6),
            "de": int(p["de"]),
            "line_name": p.get("line_name", ""),
        }
        for p in sorted(model["pipes"], key=lambda x: int(x["pi"]))
    ]
    node_hh_raw = model.get("node_hh", {})
    node_hh_canon = {
        str(int(k)): int(v)
        for k, v in sorted(node_hh_raw.items(), key=lambda kv: int(kv[0]))
        if int(v) != 0
    }
    params_canon = {
        k: (round(float(v), 8) if isinstance(v, float) else v)
        for k, v in sorted(model["params"].items())
    }
    payload = {
        "schema": "wn3d-baseline-v1",
        "root_idx": int(model["root_idx"]),
        "ordered_pipe_rows": [int(x) for x in model["ordered_pipe_rows"]],
        "params": params_canon,
        "nodes": nodes_canon,
        "pipes": pipes_canon,
        "node_hh": node_hh_canon,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _build_topology_cache(model: Dict[str, Any]) -> Dict[str, Any]:
    """从 model 构建有序树拓扑辅助结构（不修改原 model）。"""
    nodes = model["nodes"]
    pipes = model["pipes"]
    n_nodes = len(nodes)
    root_idx = int(model["root_idx"])
    ordered_pis = [int(x) for x in model["ordered_pipe_rows"]]

    pipe_by_pi: Dict[int, Dict[str, Any]] = {int(p["pi"]): p for p in pipes}
    children: Dict[int, List[Tuple[int, int, float]]] = defaultdict(list)
    parent_edge: Dict[int, Optional[Tuple[int, int, float]]] = {root_idx: None}
    node_to_in_pipe: Dict[int, Optional[int]] = {root_idx: None}

    for pi in ordered_pis:
        p = pipe_by_pi[pi]
        u = int(p["u_dir"])
        v = int(p["v_dir"])
        cl = float(p["center_len"])
        children[u].append((v, pi, cl))
        parent_edge[v] = (u, pi, cl)
        node_to_in_pipe[v] = pi

    # 拓扑 BFS 顺序（父严格在子前）
    bfs_order: List[int] = [root_idx]
    head = 0
    while head < len(bfs_order):
        u = bfs_order[head]
        head += 1
        for v, _, _ in children[u]:
            bfs_order.append(v)

    # 欧拉序（优先读 model 中的 tin/tout；如缺失则现场生成）
    if "tin" in model and "tout" in model:
        tin = {int(k): int(v) for k, v in model["tin"].items()}
        tout = {int(k): int(v) for k, v in model["tout"].items()}
    else:
        tin, tout = {}, {}
        timer = [0]

        def _dfs(u: int) -> None:
            timer[0] += 1
            tin[u] = timer[0]
            for v, _, _ in children[u]:
                _dfs(v)
            tout[u] = timer[0]

        _dfs(root_idx)

    leaves = [int(x) for x in model.get("leaves", [i for i in range(n_nodes) if not children[i]])]
    nn_to_idx = {n["node_number"]: int(n["idx"]) for n in nodes}

    return {
        "n_nodes": n_nodes,
        "root_idx": root_idx,
        "ordered_pis": ordered_pis,
        "pipe_by_pi": pipe_by_pi,
        "children": children,
        "parent_edge": parent_edge,
        "node_to_in_pipe": node_to_in_pipe,
        "bfs_order": bfs_order,
        "rev_bfs_order": list(reversed(bfs_order)),
        "tin": tin,
        "tout": tout,
        "leaves": leaves,
        "leaves_set": set(leaves),
        "nn_to_idx": nn_to_idx,
    }


def _resolve_node_idx(key: Any, nn_to_idx: Dict[str, int], n_nodes: int) -> int:
    """将节点索引（int/数字字符串）或节点编号解析为合法 node_idx。"""
    if isinstance(key, int):
        idx = key
    elif isinstance(key, str):
        ks = key.strip()
        if ks in nn_to_idx:
            idx = nn_to_idx[ks]
        else:
            try:
                idx = int(ks)
            except ValueError as exc:
                raise ValueError(f"无法识别的节点标识：{key}") from exc
    else:
        raise ValueError(f"不支持的节点键类型：{type(key).__name__}")
    if idx < 0 or idx >= n_nodes:
        raise ValueError(f"节点索引越界：{idx}（允许范围 0..{n_nodes - 1}）")
    return idx


def _resolve_wall_thickness(de: int, sdr_req: str) -> Tuple[str, float, Optional[str]]:
    """根据国标表查壁厚；若所选管径无对应 SDR，则自动升档到可用承压等级并返回提示。"""
    if de not in GB_WALL_THICKNESS:
        raise ValueError(f"国标壁厚表中不存在公称外径 De{de}，请选用标准 PE100 管径。")
    row = GB_WALL_THICKNESS[de]
    if sdr_req not in row:
        raise ValueError(f"不支持的 SDR 等级：{sdr_req}（可选：{', '.join(SDR_ORDER)}）")
    w = row[sdr_req]
    if w is not None:
        return sdr_req, float(w), None
    # 按承压升高方向寻找可用 SDR，若仍无则降档寻找
    idx = SDR_ORDER.index(sdr_req)
    for cand in list(SDR_ORDER[idx + 1:]) + list(reversed(SDR_ORDER[:idx])):
        if row[cand] is not None:
            return cand, float(row[cand]), f"De{de} 无 {sdr_req} 国标规格，已自动适配为 {cand}"
    raise ValueError(f"De{de} 在国标表中无任何可用壁厚规格。")


def _normalize_prv_spec(spec: Any) -> Dict[str, Any]:
    """规范化节点减压设施配置。"""
    if spec is None:
        return {"mode": "none", "value": 0.0}
    if not isinstance(spec, dict):
        raise ValueError(f"节点减压配置必须为字典，当前收到：{type(spec).__name__}")
    mode = str(spec.get("mode", "none")).strip()
    if mode not in PRV_MODE_LABELS_ZH:
        raise ValueError(
            f"不支持的减压设施模式 '{mode}'，仅支持：none / fixed_outlet / fixed_drop / break_tank"
        )
    if mode == "none":
        return {"mode": "none", "value": 0.0}
    default_val = 2.0 if mode == "break_tank" else 0.0
    raw_val = spec.get("value", default_val)
    val = default_val if raw_val is None else float(raw_val)
    if mode == "fixed_drop" and val < 0.0:
        raise ValueError(f"固定压降模式压降值不能为负：{val}")
    return {"mode": mode, "value": val}


def _apply_node_prv(
    hgl_in: float,
    pipe_elev: float,
    ground_elev: float,
    prv_spec: Dict[str, Any],
) -> Tuple[float, float, str, bool, bool]:
    """在节点上执行减压计算。

    Returns:
        (hgl_out, effective_drop, prv_status, prv_active, prv_clamped)
        其中 prv_clamped=True 表示出口水压被减压阀/减压池钳位，截断上游水头扰动传递。
    """
    mode = prv_spec["mode"]
    val = float(prv_spec["value"])
    if mode == "none":
        return hgl_in, 0.0, "未设减压", False, False
    if mode == "fixed_outlet":
        target_hgl = pipe_elev + val
        if hgl_in > target_hgl:
            return target_hgl, hgl_in - target_hgl, "正常减压", True, True
        return hgl_in, 0.0, "入口不足(全开)", False, False
    if mode == "fixed_drop":
        if val == 0.0:
            return hgl_in, 0.0, "固定压降(0m)", False, False
        return hgl_in - val, val, "固定压降", True, False
    if mode == "break_tank":
        target_hgl = ground_elev + val
        if hgl_in >= target_hgl:
            return target_hgl, hgl_in - target_hgl, "正常减压(减压池)", True, True
        return hgl_in, 0.0, "入口不足(进水受限)", False, False
    raise ValueError(f"未知减压模式：{mode}")


def _extract_baseline_sdrs(model: Dict[str, Any]) -> Dict[int, str]:
    """提取基准 SDR 映射（供 check 模式冻结使用）。"""
    pipe_hyd = model.get("pipe_hyd")
    if pipe_hyd:
        return {int(k): str(v["sdr"]) for k, v in pipe_hyd.items()}
    # 若输入模型未预存 pipe_hyd，则按基准 design 模式求解一次
    res = solve_hydraulics(model, scenario=None, condition="dynamic", mode="design")
    return {pi: ph["sdr"] for pi, ph in res["pipe_hyd"].items()}


# =============================================================================
# 3. 核心水力求解器（双工况 + 双模式 + 节点级减压设施）
# =============================================================================
def solve_hydraulics(
    model: Dict[str, Any],
    scenario: Optional[Dict[str, Any]] = None,
    condition: str = "dynamic",
    mode: str = "check",
    _topo: Optional[Dict[str, Any]] = None,
    _base_sdrs: Optional[Dict[int, str]] = None,
) -> Dict[str, Any]:
    """权威树状管网水力求解器。

    Args:
        model: 供水管网 V2 格式模型字典。
        scenario: 可选场景覆盖，支持：
            - global_params: 全局参数覆盖字典
            - pipe_overrides: {pi: {"de": int, "sdr_manual": str}}
            - node_prvs: {node_idx_or_number: {"mode": ..., "value": ...}}
            - node_hh_overrides: {node_idx_or_number: int}
            - zone_names / custom_zones（供 compute_zones 使用）
        condition: "dynamic"（最高时动水压）或 "static"（零流量静水压，减压设施依然有效）。
        mode: "check"（校核模式，SDR 冻结为基准或人工指定）或 "design"（设计模式，按 p_ref 自动切换 SDR）。
    """
    if condition not in ("dynamic", "static"):
        raise ValueError(f"不支持的工况 condition='{condition}'，应为 'dynamic' 或 'static'")
    if mode not in ("check", "design"):
        raise ValueError(f"不支持的模式 mode='{mode}'，应为 'check' 或 'design'")

    scen = scenario or {}
    topo = _topo if _topo is not None else _build_topology_cache(model)
    nodes = model["nodes"]
    n_nodes = topo["n_nodes"]
    root_idx = topo["root_idx"]
    children = topo["children"]
    ordered_pis = topo["ordered_pis"]
    pipe_by_pi = topo["pipe_by_pi"]
    nn_to_idx = topo["nn_to_idx"]
    leaves_set = topo["leaves_set"]

    # 3.1 合并全局参数
    base_params = model["params"]
    params = dict(base_params)
    for k, v in (scen.get("global_params") or {}).items():
        if v is not None:
            params[k] = v

    population = float(params["population"])
    base_total_hh = float(base_params["total_hh"])
    quota = float(params["quota_l_cap_d"])
    leak_rate = float(params["leak_rate"])
    unforeseen_rate = float(params["unforeseen_rate"])
    kh = float(params["kh"])
    cover_m = float(params["cover_m"])
    start_hgl_m = float(params["start_hgl_m"])
    ch = float(params["ch"])
    local_coeff = float(params["local_coeff"])
    p_thresh = float(params["pressure_threshold_m"])
    default_sdr = str(params.get("default_sdr", "SDR17"))
    high_sdr = str(params.get("high_sdr", "SDR11"))
    vel_min = float(params.get("vel_min", 0.3))
    vel_max = float(params.get("vel_max", 0.8))
    fh_min = float(params.get("fh_min", 16.0))
    fh_max = float(params.get("fh_max", 40.0))

    # 户均人口保持以基准总户数为分母，确保单点调户时单户需水量稳定、流量与归因物理自洽；
    # 基准状态下 sum(node_hh) == base_total_hh，与 Excel 逐 bit 完全一致。
    if "pop_per_hh" in params and params["pop_per_hh"] is not None:
        pop_per_hh = float(params["pop_per_hh"])
    else:
        pop_per_hh = population / base_total_hh

    q_per_hh_ls = (pop_per_hh * quota * (1.0 + leak_rate) * (1.0 + unforeseen_rate) * kh) / 86400.0

    # 3.2 节点户数覆盖
    node_hh: List[int] = [0] * n_nodes
    for k, v in (model.get("node_hh") or {}).items():
        node_hh[int(k)] = int(v)
    for k, v in (scen.get("node_hh_overrides") or {}).items():
        ni = _resolve_node_idx(k, nn_to_idx, n_nodes)
        iv = int(v)
        if iv < 0:
            raise ValueError(f"节点 {nodes[ni]['node_number']} 户数不能为负：{iv}")
        node_hh[ni] = iv

    # 自底向上 O(N) 累加子树户数
    sub_hh: List[int] = list(node_hh)
    for u in topo["rev_bfs_order"]:
        s = node_hh[u]
        for v, _, _ in children[u]:
            s += sub_hh[v]
        sub_hh[u] = s

    total_hh = sub_hh[root_idx]
    eff_population = pop_per_hh * total_hh
    q_day_m3 = eff_population * quota * (1.0 + leak_rate) * (1.0 + unforeseen_rate) / 1000.0
    q_avg_h_m3 = q_day_m3 / 24.0

    # 3.3 管段参数覆盖与节点 PRV 解析
    pipe_overrides_raw = scen.get("pipe_overrides") or {}
    pipe_ov: Dict[int, Dict[str, Any]] = {}
    for k, v in pipe_overrides_raw.items():
        pi = int(k)
        if pi not in pipe_by_pi:
            raise ValueError(f"无效的管段索引 pi={pi}")
        pipe_ov[pi] = v or {}

    node_prvs: Dict[int, Dict[str, Any]] = {}
    for k, spec in (scen.get("node_prvs") or {}).items():
        ni = _resolve_node_idx(k, nn_to_idx, n_nodes)
        norm = _normalize_prv_spec(spec)
        if norm["mode"] != "none":
            node_prvs[ni] = norm

    # 3.4 管段有效管径与节点管中心高程
    pipe_de: Dict[int, int] = {}
    for pi in ordered_pis:
        ov = pipe_ov.get(pi)
        de_val = int(ov["de"]) if (ov and ov.get("de") is not None) else int(pipe_by_pi[pi]["de"])
        if de_val not in GB_WALL_THICKNESS:
            raise ValueError(f"管段 pi={pi} 的管径 De{de_val} 不在国标壁厚表中。")
        pipe_de[pi] = de_val

    root_out_pi = children[root_idx][0][1] if children[root_idx] else None
    root_out_de = pipe_de[root_out_pi] if root_out_pi is not None else int(params.get("root_out_de", 125))

    node_pipe_elev: List[float] = [0.0] * n_nodes
    node_pipe_elev[root_idx] = float(nodes[root_idx]["final_elev"]) - cover_m - root_out_de / 2000.0
    for pi in ordered_pis:
        v = int(pipe_by_pi[pi]["v_dir"])
        node_pipe_elev[v] = float(nodes[v]["final_elev"]) - cover_m - pipe_de[pi] / 2000.0

    # 3.5 check 模式冻结基准 SDR
    base_sdrs = _base_sdrs if _base_sdrs is not None else (_extract_baseline_sdrs(model) if mode == "check" else {})

    # 3.6 自顶向下树状水力推进
    is_static = (condition == "static")
    warnings: List[str] = []

    node_hyd: Dict[int, Dict[str, Any]] = {}
    pipe_hyd: Dict[int, Dict[str, Any]] = {}

    # 起点处理（支持起点设减压设施）
    root_ge = float(nodes[root_idx]["final_elev"])
    root_pe = node_pipe_elev[root_idx]
    root_prv_spec = node_prvs.get(root_idx, {"mode": "none", "value": 0.0})
    r_hgl_in = start_hgl_m
    r_fh_in = r_hgl_in - root_pe
    r_hgl_out, r_drop, r_prv_status, r_prv_active, r_prv_clamped = _apply_node_prv(
        r_hgl_in, root_pe, root_ge, root_prv_spec
    )
    r_fh_out = r_hgl_out - root_pe
    r_gfh_out = r_hgl_out - root_ge
    r_q_dem = 0.0 if is_static else node_hh[root_idx] * q_per_hh_ls
    r_q_flow = 0.0 if is_static else sub_hh[root_idx] * q_per_hh_ls

    node_hyd[root_idx] = {
        "idx": root_idx,
        "node_number": nodes[root_idx]["node_number"],
        "hh": node_hh[root_idx],
        "sub_hh": sub_hh[root_idx],
        "demand_ls": r_q_dem,
        "q_ls": r_q_flow,
        "ground_elev": root_ge,
        "pipe_elev": root_pe,
        "hgl_in": r_hgl_in,
        "fh_in": r_fh_in,
        "hgl": r_hgl_out,
        "fh": r_fh_out,
        "gfh": r_gfh_out,
        "prv_mode": root_prv_spec["mode"],
        "prv_value": root_prv_spec["value"],
        "prv_status": r_prv_status,
        "prv_active": r_prv_active,
        "prv_clamped": r_prv_clamped,
        "effective_drop": r_drop,
        "is_leaf": root_idx in leaves_set,
        "status": "负压警告" if r_fh_out < 0.0 else "起点正常",
    }

    for u in topo["bfs_order"]:
        nh_u = node_hyd[u]
        hgl_u = nh_u["hgl"]
        fh_u = nh_u["fh"]

        for v, pi, cl in children[u]:
            ge_v = float(nodes[v]["final_elev"])
            pe_v = node_pipe_elev[v]
            de = pipe_de[pi]
            ov = pipe_ov.get(pi) or {}
            sdr_manual = (ov.get("sdr_manual") or "").strip()

            q_ls = 0.0 if is_static else sub_hh[v] * q_per_hh_ls
            q_m3s = q_ls / 1000.0

            p_ref = max(fh_u, hgl_u - pe_v)
            if sdr_manual:
                sdr_req = sdr_manual
            elif mode == "check":
                sdr_req = base_sdrs.get(pi, high_sdr if p_ref > p_thresh else default_sdr)
            else:
                sdr_req = high_sdr if p_ref > p_thresh else default_sdr

            sdr, wall, w_msg = _resolve_wall_thickness(de, sdr_req)
            if w_msg:
                warnings.append(f"管段 pi={pi} ({nodes[u]['node_number']}->{nodes[v]['node_number']}): {w_msg}")

            di_mm = de - 2.0 * wall
            di_m = di_mm / 1000.0
            area = math.pi * (di_m / 2.0) ** 2

            if q_m3s > 0.0:
                vel = q_m3s / area
                hf = 10.67 * cl * (q_m3s ** 1.852) / ((ch ** 1.852) * (di_m ** 4.87))
                hj = hf * local_coeff
                hw = hf + hj
            else:
                vel = 0.0
                hf = 0.0
                hj = 0.0
                hw = 0.0

            hgl_v_in = hgl_u - hw
            fh_v_in = hgl_v_in - pe_v

            prv_spec = node_prvs.get(v, {"mode": "none", "value": 0.0})
            hgl_v_out, eff_drop, prv_status, prv_active, prv_clamped = _apply_node_prv(
                hgl_v_in, pe_v, ge_v, prv_spec
            )
            fh_v_out = hgl_v_out - pe_v
            gfh_v_out = hgl_v_out - ge_v

            if q_ls <= 0.0:
                vel_status = "无流量"
            elif vel < vel_min:
                vel_status = f"偏低(<{vel_min:g})"
            elif vel > vel_max:
                vel_status = f"偏高(>{vel_max:g})"
            else:
                vel_status = f"经济({vel_min:g}~{vel_max:g})"

            pn_head_m = SDR_PN_MPA[sdr] * 100.0
            # 管段内部压力以节点减压前（管段终点内压）和减压后取安全视角校核；无 PRV 时 fh_v_in == fh_v_out
            if fh_v_out < 0.0 or fh_v_in < 0.0:
                p_status = "负压警告"
            elif max(fh_v_in, fh_u) > pn_head_m:
                p_status = "超公称压力"
            else:
                p_status = "正常"

            is_leaf = v in leaves_set
            leaf_status = None
            if is_leaf:
                if fh_v_out < fh_min:
                    leaf_status = f"水头不足(<{fh_min:g}m)"
                elif fh_v_out > fh_max:
                    leaf_status = f"水头偏高(>{fh_max:g}m)"
                else:
                    leaf_status = f"达标({fh_min:g}~{fh_max:g}m)"

            node_hyd[v] = {
                "idx": v,
                "node_number": nodes[v]["node_number"],
                "hh": node_hh[v],
                "sub_hh": sub_hh[v],
                "demand_ls": 0.0 if is_static else node_hh[v] * q_per_hh_ls,
                "q_ls": q_ls,
                "ground_elev": ge_v,
                "pipe_elev": pe_v,
                "hgl_in": hgl_v_in,
                "fh_in": fh_v_in,
                "hgl": hgl_v_out,
                "fh": fh_v_out,
                "gfh": gfh_v_out,
                "prv_mode": prv_spec["mode"],
                "prv_value": prv_spec["value"],
                "prv_status": prv_status,
                "prv_active": prv_active,
                "prv_clamped": prv_clamped,
                "effective_drop": eff_drop,
                "is_leaf": is_leaf,
                "leaf_status": leaf_status,
                "status": p_status,
            }

            pipe_hyd[pi] = {
                "pi": pi,
                "u_dir": u,
                "v_dir": v,
                "center_len": cl,
                "de": de,
                "q_ls": q_ls,
                "p_ref": p_ref,
                "sdr": sdr,
                "sdr_manual": sdr_manual,
                "pn_mpa": SDR_PN_MPA[sdr],
                "wall": wall,
                "di_mm": di_mm,
                "vel": vel,
                "vel_status": vel_status,
                "hf": hf,
                "hj": hj,
                "hw": hw,
                "hgl_u": hgl_u,
                "fh_u": fh_u,
                "hgl_v_in": hgl_v_in,
                "fh_v_in": fh_v_in,
                "prv_drop": eff_drop,
                "hgl_v": hgl_v_out,
                "fh_v": fh_v_out,
                "gfh_v": gfh_v_out,
                "pe_v": pe_v,
                "status": p_status,
            }

    # 3.7 全网统计摘要
    all_fh = [node_hyd[i]["fh"] for i in range(n_nodes)]
    leaf_fh = [node_hyd[i]["fh"] for i in topo["leaves"]]
    vels = [pipe_hyd[pi]["vel"] for pi in ordered_pis]

    summary = {
        "condition": condition,
        "mode": mode,
        "node_count": n_nodes,
        "pipe_count": len(ordered_pis),
        "leaf_count": len(topo["leaves"]),
        "total_hh": total_hh,
        "eff_population": eff_population,
        "pop_per_hh": pop_per_hh,
        "q_day_m3": q_day_m3,
        "q_avg_h_m3": q_avg_h_m3,
        "q_per_hh_ls": q_per_hh_ls,
        "peak_q_ls": node_hyd[root_idx]["q_ls"],
        "min_fh": min(all_fh),
        "max_fh": max(all_fh),
        "leaf_min_fh": min(leaf_fh) if leaf_fh else 0.0,
        "leaf_max_fh": max(leaf_fh) if leaf_fh else 0.0,
        "negative_nodes": sum(1 for i in range(n_nodes) if node_hyd[i]["fh"] < 0.0),
        "negative_hh": sum(node_hh[i] for i in range(n_nodes) if node_hyd[i]["fh"] < 0.0),
        "underpressure_nodes": sum(1 for i in range(n_nodes) if node_hyd[i]["fh"] < fh_min),
        "underpressure_hh": sum(node_hh[i] for i in range(n_nodes) if node_hyd[i]["fh"] < fh_min),
        "overpressure_nodes": sum(1 for i in range(n_nodes) if node_hyd[i]["fh"] > p_thresh),
        "overpressure_hh": sum(node_hh[i] for i in range(n_nodes) if node_hyd[i]["fh"] > p_thresh),
        "exceed_pn_pipes": sum(1 for pi in ordered_pis if pipe_hyd[pi]["status"] == "超公称压力"),
        "leaf_ok_count": sum(1 for i in topo["leaves"] if fh_min <= node_hyd[i]["fh"] <= fh_max),
        "leaf_low_count": sum(1 for i in topo["leaves"] if node_hyd[i]["fh"] < fh_min),
        "leaf_high_count": sum(1 for i in topo["leaves"] if node_hyd[i]["fh"] > fh_max),
        "sdr11_pipes": sum(1 for pi in ordered_pis if pipe_hyd[pi]["sdr"] == "SDR11"),
        "sdr17_pipes": sum(1 for pi in ordered_pis if pipe_hyd[pi]["sdr"] == "SDR17"),
        "vel_zero_pipes": sum(1 for pi in ordered_pis if pipe_hyd[pi]["q_ls"] <= 0.0),
        "vel_low_pipes": sum(1 for pi in ordered_pis if 0.0 < pipe_hyd[pi]["q_ls"] and pipe_hyd[pi]["vel"] < vel_min),
        "vel_econ_pipes": sum(1 for pi in ordered_pis if vel_min <= pipe_hyd[pi]["vel"] <= vel_max),
        "vel_high_pipes": sum(1 for pi in ordered_pis if pipe_hyd[pi]["vel"] > vel_max),
        "min_vel": min(vels) if vels else 0.0,
        "max_vel": max(vels) if vels else 0.0,
        "prv_configured_count": len(node_prvs),
        "prv_active_count": sum(1 for i in node_prvs if node_hyd[i]["prv_active"]),
    }

    return {
        "condition": condition,
        "mode": mode,
        "params": params,
        "node_hyd": node_hyd,
        "pipe_hyd": pipe_hyd,
        "summary": summary,
        "warnings": warnings,
    }


# =============================================================================
# 4. 三层片区分层（拓扑支线 / 压力分区 / 自定义边界）
# =============================================================================
def _point_in_polygon(px: float, py: float, poly: List[List[float]]) -> bool:
    """纯 Python 射线法点在多边形内判定（支持边界近似）。"""
    n = len(poly)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = float(poly[i][0]), float(poly[i][1])
        xj, yj = float(poly[j][0]), float(poly[j][1])
        # 点在边界线段上视为在内
        if min(xi, xj) - 1e-9 <= px <= max(xi, xj) + 1e-9 and min(yi, yj) - 1e-9 <= py <= max(yi, yj) + 1e-9:
            cross = abs((px - xi) * (yj - yi) - (py - yi) * (xj - xi))
            if cross <= 1e-7 * max(1.0, math.hypot(xj - xi, yj - yi)):
                return True
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / (yj - yi + 1e-30) + xi):
            inside = not inside
        j = i
    return inside


def _top_branch_name(line_name: str) -> str:
    """将细支线名（如 Z2-1-2）聚合为一级拓扑支线（Z2），主管保持 '主管'。"""
    if not line_name or line_name == "主管":
        return "主管"
    return line_name.split("-")[0]


def compute_zones(
    model: Dict[str, Any],
    scenario: Optional[Dict[str, Any]] = None,
    hyd_res: Optional[Dict[str, Any]] = None,
    _topo: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """构建三层片区分层：
    - 层 1：拓扑支线（主管, Z1, Z2, ...）
    - 层 2：压力分区（在每个启用减压设施的节点处自动切分下游压力区）
    - 层 3：外部导入自定义边界片区（来自 scenario['custom_zones']）
    所有片区支持通过 scenario['zone_names'] 自定义中文名称。
    """
    scen = scenario or {}
    topo = _topo if _topo is not None else _build_topology_cache(model)
    nodes = model["nodes"]
    n_nodes = topo["n_nodes"]
    root_idx = topo["root_idx"]
    children = topo["children"]
    pipe_by_pi = topo["pipe_by_pi"]
    node_to_in_pipe = topo["node_to_in_pipe"]
    nn_to_idx = topo["nn_to_idx"]
    zone_names_ov: Dict[str, str] = dict(scen.get("zone_names") or {})

    # 有效户数
    node_hh: List[int] = [0] * n_nodes
    if hyd_res is not None:
        for i in range(n_nodes):
            node_hh[i] = int(hyd_res["node_hyd"][i]["hh"])
    else:
        for k, v in (model.get("node_hh") or {}).items():
            node_hh[int(k)] = int(v)
        for k, v in (scen.get("node_hh_overrides") or {}).items():
            ni = _resolve_node_idx(k, nn_to_idx, n_nodes)
            node_hh[ni] = int(v)

    # ---------- 层 1：拓扑支线 ----------
    topo_groups: Dict[str, Dict[str, Any]] = {}
    node_to_topo_zone: Dict[int, str] = {}
    branch_order: List[str] = []

    for u in topo["bfs_order"]:
        in_pi = node_to_in_pipe[u]
        line_name = "主管" if in_pi is None else str(pipe_by_pi[in_pi].get("line_name", "主管"))
        top_b = _top_branch_name(line_name)
        zid = f"TOPO:{top_b}"
        node_to_topo_zone[u] = zid
        if zid not in topo_groups:
            branch_order.append(zid)
            default_name = "主干管区" if top_b == "主管" else f"{top_b} 支线片区"
            topo_groups[zid] = {
                "zone_id": zid,
                "layer": "topo_branch",
                "branch_code": top_b,
                "default_name": default_name,
                "name": zone_names_ov.get(zid) or zone_names_ov.get(top_b) or default_name,
                "node_idxs": [],
                "pipe_pis": [],
                "sub_lines": [],
                "total_hh": 0,
            }
        g = topo_groups[zid]
        g["node_idxs"].append(u)
        if in_pi is not None:
            g["pipe_pis"].append(in_pi)
        if line_name not in g["sub_lines"]:
            g["sub_lines"].append(line_name)
        g["total_hh"] += node_hh[u]

    topo_branches = [topo_groups[zid] for zid in branch_order]

    # ---------- 层 2：压力分区 ----------
    node_prvs: Dict[int, Dict[str, Any]] = {}
    for k, spec in (scen.get("node_prvs") or {}).items():
        ni = _resolve_node_idx(k, nn_to_idx, n_nodes)
        norm = _normalize_prv_spec(spec)
        if norm["mode"] != "none":
            node_prvs[ni] = norm

    pz_groups: Dict[str, Dict[str, Any]] = {}
    pz_order: List[str] = []
    node_to_pz: Dict[int, str] = {}
    pz_counter = [0]

    def _new_pz(
        parent_pz_id: Optional[str],
        prv_node_idx: Optional[int],
    ) -> str:
        idx_num = pz_counter[0]
        pz_counter[0] += 1
        zid = f"PZ-{idx_num}"
        if prv_node_idx is None:
            default_name = f"{zid} (起点直供区)"
            prv_nn = nodes[root_idx]["node_number"]
            prv_mode = "none"
            prv_val = 0.0
            prv_status = "直供"
        else:
            prv_nn = nodes[prv_node_idx]["node_number"]
            prv_spec = node_prvs[prv_node_idx]
            prv_mode = prv_spec["mode"]
            prv_val = prv_spec["value"]
            default_name = f"{zid} ({prv_nn} 减压区)"
            prv_status = (
                hyd_res["node_hyd"][prv_node_idx]["prv_status"]
                if hyd_res is not None
                else PRV_MODE_LABELS_ZH.get(prv_mode, prv_mode)
            )
        pz_order.append(zid)
        pz_groups[zid] = {
            "zone_id": zid,
            "layer": "pressure_zone",
            "default_name": default_name,
            "name": zone_names_ov.get(zid, default_name),
            "parent_zone_id": parent_pz_id,
            "prv_node_idx": prv_node_idx,
            "prv_node_number": prv_nn,
            "prv_mode": prv_mode,
            "prv_value": prv_val,
            "prv_status": prv_status,
            "node_idxs": [],
            "pipe_pis": [],
            "total_hh": 0,
        }
        return zid

    root_pz = _new_pz(None, root_idx if root_idx in node_prvs else None)

    def _dfs_pz(u: int, cur_pz: str) -> None:
        node_to_pz[u] = cur_pz
        pz_groups[cur_pz]["node_idxs"].append(u)
        pz_groups[cur_pz]["total_hh"] += node_hh[u]
        for v, pi, _ in children[u]:
            if v in node_prvs:
                child_pz = _new_pz(cur_pz, v)
                # 进水管属于上游压力区，减压节点 v 及其下游属于新压力区
                pz_groups[cur_pz]["pipe_pis"].append(pi)
                _dfs_pz(v, child_pz)
            else:
                pz_groups[cur_pz]["pipe_pis"].append(pi)
                _dfs_pz(v, cur_pz)

    _dfs_pz(root_idx, root_pz)
    pressure_zones = [pz_groups[zid] for zid in pz_order]

    # ---------- 层 3：外部导入自定义边界片区 ----------
    custom_zones_in = scen.get("custom_zones") or []
    custom_zones: List[Dict[str, Any]] = []
    node_to_custom_zones: Dict[int, List[str]] = {i: [] for i in range(n_nodes)}

    for ci, cz in enumerate(custom_zones_in, 1):
        zid = str(cz.get("id") or f"CZ-{ci}")
        default_name = str(cz.get("name") or zid)
        poly = cz.get("polygon") or []
        matched_nodes: List[int] = []
        hh_sum = 0
        for nd in nodes:
            ni = int(nd["idx"])
            if _point_in_polygon(float(nd["x"]), float(nd["y"]), poly):
                matched_nodes.append(ni)
                node_to_custom_zones[ni].append(zid)
                hh_sum += node_hh[ni]
        custom_zones.append({
            "zone_id": zid,
            "layer": "custom_zone",
            "default_name": default_name,
            "name": zone_names_ov.get(zid, default_name),
            "polygon": poly,
            "node_idxs": matched_nodes,
            "total_hh": hh_sum,
        })

    return {
        "topo_branches": topo_branches,
        "pressure_zones": pressure_zones,
        "custom_zones": custom_zones,
        "node_to_topo_zone": node_to_topo_zone,
        "node_to_pressure_zone": node_to_pz,
        "node_to_custom_zones": node_to_custom_zones,
    }


# =============================================================================
# 5. 解析灵敏度与多改动因果归因
# =============================================================================
def compute_node_sensitivity(
    model: Dict[str, Any],
    hyd_res: Dict[str, Any],
    source_node_idx: int,
    _topo: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """解析计算点击任意节点 source_node_idx 时，其需水量变化对全网各节点的水头梯度。

    遇生效钳位减压阀（正常减压）或减压池（正常减压）自动截断下游灵敏度为 0！
    返回每节点的 dh_dq_m_per_ls (m/(L/s)) 与 dh_dhh_m_per_hh (m/户) 及影响关系类型。
    """
    topo = _topo if _topo is not None else _build_topology_cache(model)
    nodes = model["nodes"]
    n_nodes = topo["n_nodes"]
    root_idx = topo["root_idx"]
    children = topo["children"]
    parent_edge = topo["parent_edge"]
    tin = topo["tin"]
    tout = topo["tout"]

    k = int(source_node_idx)
    if k < 0 or k >= n_nodes:
        raise ValueError(f"源节点索引越界：{k}")

    # 收集 root -> k 路径上的所有边 pi 与祖先节点集合
    path_edges: set[int] = set()
    path_nodes: set[int] = {k}
    cur = k
    while parent_edge[cur] is not None:
        par, pi, _ = parent_edge[cur]
        path_edges.add(pi)
        path_nodes.add(par)
        cur = par

    q_per_hh = float(hyd_res["summary"]["q_per_hh_ls"])
    is_static = (hyd_res["condition"] == "static")
    node_hyd = hyd_res["node_hyd"]
    pipe_hyd = hyd_res["pipe_hyd"]

    s_in: List[float] = [0.0] * n_nodes
    s_out: List[float] = [0.0] * n_nodes
    blocked_by_prv: List[bool] = [False] * n_nodes

    if not is_static:
        if node_hyd[root_idx]["prv_clamped"]:
            s_out[root_idx] = 0.0
        for u in topo["bfs_order"]:
            su = s_out[u]
            u_blocked = blocked_by_prv[u]
            for v, pi, _ in children[u]:
                dhw_dq = 0.0
                if pi in path_edges:
                    ph = pipe_hyd[pi]
                    if ph["q_ls"] > 1e-15:
                        dhw_dq = 1.852 * ph["hw"] / ph["q_ls"]
                s_in[v] = su - dhw_dq
                if node_hyd[v]["prv_clamped"]:
                    s_out[v] = 0.0
                    blocked_by_prv[v] = (abs(s_in[v]) > 1e-12) or u_blocked
                else:
                    s_out[v] = s_in[v]
                    blocked_by_prv[v] = u_blocked

    k_tin, k_tout = tin[k], tout[k]
    node_results: Dict[int, Dict[str, Any]] = {}
    affected_count = 0
    for i in range(n_nodes):
        val_ls = s_out[i]
        val_hh = val_ls * q_per_hh
        if i == k:
            rel = "self"
        elif k_tin <= tin[i] <= k_tout:
            rel = "prv_isolated" if blocked_by_prv[i] else "downstream_direct"
        elif i in path_nodes:
            rel = "upstream_path"
        else:
            rel = "prv_isolated" if blocked_by_prv[i] else ("parallel_coupled" if abs(val_ls) > 1e-12 else "unaffected")
        if abs(val_ls) > 1e-9:
            affected_count += 1
        node_results[i] = {
            "node_idx": i,
            "node_number": nodes[i]["node_number"],
            "dh_dq_m_per_ls": val_ls,
            "dh_dhh_m_per_hh": val_hh,
            "dh_in_dq_m_per_ls": s_in[i],
            "relation": rel,
            "blocked_by_prv": blocked_by_prv[i],
        }

    return {
        "source_node_idx": k,
        "source_node_number": nodes[k]["node_number"],
        "condition": hyd_res["condition"],
        "q_per_hh_ls": q_per_hh,
        "affected_node_count": affected_count,
        "min_dh_dq_m_per_ls": min(s_out),
        "min_dh_dhh_m_per_hh": min(s_out) * q_per_hh,
        "nodes": node_results,
    }


def _extract_change_groups(
    model: Dict[str, Any],
    scenario: Dict[str, Any],
    topo: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """将 scenario 中的所有有效修改聚合为结构化逻辑改动组。"""
    nodes = model["nodes"]
    pipe_by_pi = topo["pipe_by_pi"]
    nn_to_idx = topo["nn_to_idx"]
    n_nodes = topo["n_nodes"]
    root_idx = topo["root_idx"]
    base_params = model["params"]
    base_hh = {int(k): int(v) for k, v in (model.get("node_hh") or {}).items()}

    groups: List[Dict[str, Any]] = []

    # 1) 全局参数改动
    g_params = scenario.get("global_params") or {}
    for k, v in g_params.items():
        if v is None:
            continue
        bv = base_params.get(k)
        changed = (abs(float(v) - float(bv)) > 1e-12) if (isinstance(v, (int, float)) and isinstance(bv, (int, float))) else (v != bv)
        if changed:
            lbl_zh = PARAM_LABELS_ZH.get(k, k)
            groups.append({
                "id": f"global:{k}",
                "kind": "global_param",
                "label": f"全局参数 {lbl_zh}: {bv} -> {v}",
                "source_node_idx": root_idx,
                "source_node_number": nodes[root_idx]["node_number"],
                "patch": {"global_params": {k: v}},
            })

    # 2) 管段改径与 SDR 手动改动
    for k, ov in (scenario.get("pipe_overrides") or {}).items():
        if not ov:
            continue
        pi = int(k)
        p = pipe_by_pi[pi]
        u_nn = nodes[int(p["u_dir"])]["node_number"]
        v_idx = int(p["v_dir"])
        v_nn = nodes[v_idx]["node_number"]
        if ov.get("de") is not None and int(ov["de"]) != int(p["de"]):
            new_de = int(ov["de"])
            groups.append({
                "id": f"pipe_de:{pi}",
                "kind": "pipe_de",
                "label": f"管段 {u_nn}->{v_nn} 改径 De{p['de']}->De{new_de}",
                "source_node_idx": v_idx,
                "source_node_number": v_nn,
                "pipe_pi": pi,
                "patch": {"pipe_overrides": {pi: {"de": new_de}}},
            })
        sdr_m = (ov.get("sdr_manual") or "").strip()
        if sdr_m:
            groups.append({
                "id": f"pipe_sdr:{pi}",
                "kind": "pipe_sdr",
                "label": f"管段 {u_nn}->{v_nn} 指定 {sdr_m}",
                "source_node_idx": v_idx,
                "source_node_number": v_nn,
                "pipe_pi": pi,
                "patch": {"pipe_overrides": {pi: {"sdr_manual": sdr_m}}},
            })

    # 3) 节点级减压设施改动
    for k, spec in (scenario.get("node_prvs") or {}).items():
        ni = _resolve_node_idx(k, nn_to_idx, n_nodes)
        norm = _normalize_prv_spec(spec)
        if norm["mode"] != "none":
            nn = nodes[ni]["node_number"]
            mlbl = PRV_MODE_LABELS_ZH[norm["mode"]]
            groups.append({
                "id": f"node_prv:{ni}",
                "kind": "node_prv",
                "label": f"节点 {nn} {mlbl}({norm['value']:g}m)",
                "source_node_idx": ni,
                "source_node_number": nn,
                "patch": {"node_prvs": {ni: norm}},
            })

    # 4) 节点户数改动
    for k, new_v in (scenario.get("node_hh_overrides") or {}).items():
        ni = _resolve_node_idx(k, nn_to_idx, n_nodes)
        old_v = base_hh.get(ni, 0)
        iv = int(new_v)
        if iv != old_v:
            nn = nodes[ni]["node_number"]
            diff = iv - old_v
            groups.append({
                "id": f"node_hh:{ni}",
                "kind": "node_hh",
                "label": f"节点 {nn} 户数 {old_v}->{iv} ({diff:+d}户)",
                "source_node_idx": ni,
                "source_node_number": nn,
                "delta_hh": diff,
                "patch": {"node_hh_overrides": {ni: iv}},
            })

    return groups


def _merge_patches(groups: List[Dict[str, Any]], indices: Iterable[int]) -> Dict[str, Any]:
    """将给定改动组子集安全合并为一个 scenario 字典。"""
    merged: Dict[str, Any] = {
        "global_params": {},
        "pipe_overrides": {},
        "node_prvs": {},
        "node_hh_overrides": {},
    }
    for idx in indices:
        patch = groups[idx]["patch"]
        if "global_params" in patch:
            merged["global_params"].update(patch["global_params"])
        if "pipe_overrides" in patch:
            for pi, pov in patch["pipe_overrides"].items():
                merged["pipe_overrides"].setdefault(pi, {}).update(pov)
        if "node_prvs" in patch:
            merged["node_prvs"].update(patch["node_prvs"])
        if "node_hh_overrides" in patch:
            merged["node_hh_overrides"].update(patch["node_hh_overrides"])
    return merged


def _compute_shapley_exact(
    model: Dict[str, Any],
    groups: List[Dict[str, Any]],
    condition: str,
    mode: str,
    topo: Dict[str, Any],
    base_sdrs: Dict[int, str],
) -> List[List[float]]:
    """当 G <= 8 时执行精确 2^G Shapley 归因，返回 phi[g][node_idx]。"""
    g_cnt = len(groups)
    n_nodes = topo["n_nodes"]
    # 缓存全部 2^G 个子集的 fh 向量
    val_cache: List[List[float]] = [None] * (1 << g_cnt)  # type: ignore[list-item]
    for mask in range(1 << g_cnt):
        sub_idxs = [g for g in range(g_cnt) if (mask >> g) & 1]
        scen_sub = _merge_patches(groups, sub_idxs) if sub_idxs else None
        res = solve_hydraulics(
            model, scenario=scen_sub, condition=condition, mode=mode,
            _topo=topo, _base_sdrs=base_sdrs,
        )
        val_cache[mask] = [res["node_hyd"][i]["fh"] for i in range(n_nodes)]

    fact = [math.factorial(k) for k in range(g_cnt + 1)]
    denom = float(fact[g_cnt])
    phi: List[List[float]] = [[0.0] * n_nodes for _ in range(g_cnt)]

    for g in range(g_cnt):
        bit = 1 << g
        for mask in range(1 << g_cnt):
            if mask & bit:
                continue
            s_size = mask.bit_count()
            weight = (fact[s_size] * fact[g_cnt - s_size - 1]) / denom
            v_without = val_cache[mask]
            v_with = val_cache[mask | bit]
            phi_g = phi[g]
            for i in range(n_nodes):
                diff = v_with[i] - v_without[i]
                if diff != 0.0:
                    phi_g[i] += weight * diff

    return phi


def _compute_edge_aumann_shapley(
    model: Dict[str, Any],
    groups: List[Dict[str, Any]],
    base_res: Dict[str, Any],
    curr_res: Dict[str, Any],
    condition: str,
    topo: Dict[str, Any],
) -> List[List[float]]:
    """当 G > 8 时退化为边级可加 + Aumann-Shapley 比例分摊（严格防 ΔQ_e == 0 除零）。"""
    g_cnt = len(groups)
    n_nodes = topo["n_nodes"]
    root_idx = topo["root_idx"]
    children = topo["children"]
    tin = topo["tin"]
    tout = topo["tout"]

    phi: List[List[float]] = [[0.0] * n_nodes for _ in range(g_cnt)]
    gid_to_idx = {g["id"]: idx for idx, g in enumerate(groups)}

    # 建立快速索引：哪些组是全局、哪些是管径/SDR/PRV/调户
    hh_groups = [idx for idx, g in enumerate(groups) if g["kind"] == "node_hh"]
    prv_group_by_node = {
        g["source_node_idx"]: idx for idx, g in enumerate(groups) if g["kind"] == "node_prv"
    }
    de_group_by_pi = {
        g["pipe_pi"]: idx for idx, g in enumerate(groups) if g["kind"] == "pipe_de"
    }
    sdr_group_by_pi = {
        g["pipe_pi"]: idx for idx, g in enumerate(groups) if g["kind"] == "pipe_sdr"
    }
    start_hgl_g = gid_to_idx.get("global:start_hgl_m")
    cover_g = gid_to_idx.get("global:cover_m")
    ch_g = gid_to_idx.get("global:ch")
    local_g = gid_to_idx.get("global:local_coeff")
    q_global_groups = [
        idx for idx, g in enumerate(groups)
        if g["id"] in ("global:population", "global:quota_l_cap_d", "global:leak_rate", "global:unforeseen_rate", "global:kh")
    ]

    # 沿树维护每个节点水压标高 HGL 的各组归因向量 hgl_attr[u][g]
    hgl_attr: List[List[float]] = [[0.0] * g_cnt for _ in range(n_nodes)]

    # 起点 HGL 变化
    d_start_hgl = curr_res["node_hyd"][root_idx]["hgl_in"] - base_res["node_hyd"][root_idx]["hgl_in"]
    if abs(d_start_hgl) > 1e-15 and start_hgl_g is not None:
        hgl_attr[root_idx][start_hgl_g] += d_start_hgl

    # 起点 PRV 调整
    r_drop_diff = curr_res["node_hyd"][root_idx]["effective_drop"] - base_res["node_hyd"][root_idx]["effective_drop"]
    if abs(r_drop_diff) > 1e-15 and root_idx in prv_group_by_node:
        hgl_attr[root_idx][prv_group_by_node[root_idx]] -= r_drop_diff

    base_q_per_hh = float(base_res["summary"]["q_per_hh_ls"])
    curr_q_per_hh = float(curr_res["summary"]["q_per_hh_ls"])

    # 边级 Aumann-Shapley 拆解水损差 Δhw_e = hw_curr - hw_base
    quad_ts = (0.1, 0.3, 0.5, 0.7, 0.9)
    quad_w = 1.0 / len(quad_ts)

    for u in topo["bfs_order"]:
        for v, pi, cl in children[u]:
            vec = list(hgl_attr[u])
            ph0 = base_res["pipe_hyd"][pi]
            ph1 = curr_res["pipe_hyd"][pi]
            d_hw = ph1["hw"] - ph0["hw"]

            if condition == "dynamic" and abs(d_hw) > 1e-15:
                q0, q1 = ph0["q_ls"], ph1["q_ls"]
                # 阻力系数 K_e = (1+k_loc) * 10.67 * L / (Ch^1.852 * di_m^4.87 * 1000^1.852)
                k0 = (ph0["hw"] / (q0 ** 1.852)) if q0 > 1e-15 else 0.0
                k1 = (ph1["hw"] / (q1 ** 1.852)) if q1 > 1e-15 else 0.0
                if q0 <= 1e-15:
                    ch0 = float(base_res["params"]["ch"])
                    lc0 = float(base_res["params"]["local_coeff"])
                    di0 = ph0["di_mm"] / 1000.0
                    k0 = (1.0 + lc0) * 10.67 * cl / ((ch0 ** 1.852) * (di0 ** 4.87) * (1000.0 ** 1.852))
                if q1 <= 1e-15:
                    ch1 = float(curr_res["params"]["ch"])
                    lc1 = float(curr_res["params"]["local_coeff"])
                    di1 = ph1["di_mm"] / 1000.0
                    k1 = (1.0 + lc1) * 10.67 * cl / ((ch1 ** 1.852) * (di1 ** 4.87) * (1000.0 ** 1.852))

                dq = q1 - q0
                dk = k1 - k0

                # 沿直线 (k(t), q(t)) 积分分离 阻力贡献 d_hw_k 与 流量贡献 d_hw_q
                d_hw_k = 0.0
                d_hw_q = 0.0
                for t in quad_ts:
                    kt = k0 + t * dk
                    qt = max(0.0, q0 + t * dq)
                    d_hw_k += quad_w * dk * (qt ** 1.852)
                    if qt > 1e-15:
                        d_hw_q += quad_w * kt * 1.852 * (qt ** 0.852) * dq
                # 校正微小数值积分残差确保 d_hw_k + d_hw_q == d_hw
                rem = d_hw - (d_hw_k + d_hw_q)
                if abs(d_hw_k) + abs(d_hw_q) > 1e-15:
                    d_hw_k += rem * (abs(d_hw_k) / (abs(d_hw_k) + abs(d_hw_q)))
                    d_hw_q += rem * (abs(d_hw_q) / (abs(d_hw_k) + abs(d_hw_q)))
                else:
                    d_hw_k += rem

                # 1) 阻力项 d_hw_k 分配给本管段改径 / SDR / Ch / local_coeff（按对数灵敏度比例）
                if abs(d_hw_k) > 1e-15:
                    res_terms: List[Tuple[int, float]] = []
                    if pi in de_group_by_pi and abs(ph1["di_mm"] - ph0["di_mm"]) > 1e-12:
                        res_terms.append((de_group_by_pi[pi], -4.87 * math.log(ph1["di_mm"] / ph0["di_mm"])))
                    elif pi in sdr_group_by_pi and abs(ph1["di_mm"] - ph0["di_mm"]) > 1e-12:
                        res_terms.append((sdr_group_by_pi[pi], -4.87 * math.log(ph1["di_mm"] / ph0["di_mm"])))
                    if ch_g is not None:
                        ch0 = float(base_res["params"]["ch"])
                        ch1 = float(curr_res["params"]["ch"])
                        if abs(ch1 - ch0) > 1e-12:
                            res_terms.append((ch_g, -1.852 * math.log(ch1 / ch0)))
                    if local_g is not None:
                        lc0 = float(base_res["params"]["local_coeff"])
                        lc1 = float(curr_res["params"]["local_coeff"])
                        if abs(lc1 - lc0) > 1e-12:
                            res_terms.append((local_g, math.log((1.0 + lc1) / (1.0 + lc0))))
                    if res_terms:
                        denom_w = sum(w for _, w in res_terms)
                        if abs(denom_w) > 1e-12:
                            for gi, w in res_terms:
                                vec[gi] -= d_hw_k * (w / denom_w)
                        else:
                            for gi, _ in res_terms:
                                vec[gi] -= d_hw_k / len(res_terms)
                    elif de_group_by_pi.get(pi) is not None:
                        vec[de_group_by_pi[pi]] -= d_hw_k
                    elif sdr_group_by_pi.get(pi) is not None:
                        vec[sdr_group_by_pi[pi]] -= d_hw_k
                    else:
                        # 如为设计模式自动 SDR 跳档导致，归入造成水压变化的主要上游组（平摊或归入第一组）
                        vec[0] -= d_hw_k

                # 2) 流量项 d_hw_q 分配（严格防 ΔQ_e == 0 除零！）
                if abs(d_hw_q) > 1e-15 and abs(dq) > 1e-12:
                    v_tin, v_tout = tin[v], tout[v]
                    # 统计本管段下游子树内各改户组的流量增量
                    q_terms: List[Tuple[int, float]] = []
                    sub_hh_0 = base_res["node_hyd"][v]["sub_hh"]
                    sub_hh_1 = curr_res["node_hyd"][v]["sub_hh"]
                    # 全局用水参数变化导致的流量变化
                    dq_global = 0.5 * (sub_hh_0 + sub_hh_1) * (curr_q_per_hh - base_q_per_hh)
                    if abs(dq_global) > 1e-15 and q_global_groups:
                        per_g = dq_global / len(q_global_groups)
                        for gi in q_global_groups:
                            q_terms.append((gi, per_g))
                    # 节点户数改动导致的流量变化
                    avg_q_hh = 0.5 * (base_q_per_hh + curr_q_per_hh)
                    for gi in hh_groups:
                        src_n = groups[gi]["source_node_idx"]
                        if v_tin <= tin[src_n] <= v_tout:
                            q_terms.append((gi, groups[gi]["delta_hh"] * avg_q_hh))
                    sum_dq = sum(w for _, w in q_terms)
                    if abs(sum_dq) > 1e-12:
                        for gi, w in q_terms:
                            vec[gi] -= d_hw_q * (w / sum_dq)
                    # 若 sum_dq == 0（典型如平移调户抵消），d_hw_q 理论上为 0，安全跳过绝不除零

            # 3) 节点 v 的 PRV 压降（如果节点 v 设了 PRV）
            nh_v0 = base_res["node_hyd"][v]
            nh_v1 = curr_res["node_hyd"][v]
            if nh_v1["prv_clamped"]:
                # 起控钳位：出口 HGL 仅由该 PRV（及可能的覆土/管径决定 pipe_elev）锁定，截断上游归因
                actual_dhgl = nh_v1["hgl"] - nh_v0["hgl"]
                vec = [0.0] * g_cnt
                if v in prv_group_by_node:
                    vec[prv_group_by_node[v]] = actual_dhgl
                else:
                    vec[0] = actual_dhgl
            else:
                d_drop = nh_v1["effective_drop"] - nh_v0["effective_drop"]
                if abs(d_drop) > 1e-15 and v in prv_group_by_node:
                    vec[prv_group_by_node[v]] -= d_drop

            hgl_attr[v] = vec

    # 由 HGL 归因减去管中心高程变化 Δpipe_elev 得到自由水头归因 Δfh
    for i in range(n_nodes):
        d_pe = curr_res["node_hyd"][i]["pipe_elev"] - base_res["node_hyd"][i]["pipe_elev"]
        vec = list(hgl_attr[i])
        if abs(d_pe) > 1e-15:
            # 管中心高程仅受覆土 cover_m 和进水管径 de 影响
            d_cover = -(float(curr_res["params"]["cover_m"]) - float(base_res["params"]["cover_m"]))
            if abs(d_cover) > 1e-15 and cover_g is not None:
                vec[cover_g] -= d_cover
            d_pe_de = d_pe - d_cover
            if abs(d_pe_de) > 1e-15:
                in_pi = topo["node_to_in_pipe"][i]
                if in_pi is None and topo["children"][root_idx]:
                    in_pi = topo["children"][root_idx][0][1]
                if in_pi is not None and in_pi in de_group_by_pi:
                    vec[de_group_by_pi[in_pi]] -= d_pe_de
        # 最终效率校验（防极少数隐式交互残留）
        target_dfh = curr_res["node_hyd"][i]["fh"] - base_res["node_hyd"][i]["fh"]
        cur_sum = sum(vec)
        err = target_dfh - cur_sum
        if abs(err) > 1e-10 and g_cnt > 0:
            # 将残差按已有绝对贡献加权（或归入锚定 PRV / 第一组）
            abs_sum = sum(abs(x) for x in vec)
            if abs_sum > 1e-12:
                for g in range(g_cnt):
                    vec[g] += err * (abs(vec[g]) / abs_sum)
            else:
                vec[0] += err
        for g in range(g_cnt):
            phi[g][i] = vec[g]

    return phi


def compute_attribution(
    model: Dict[str, Any],
    scenario: Optional[Dict[str, Any]] = None,
    condition: str = "dynamic",
    mode: str = "check",
    _topo: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """多改动因果归因与片区户数级影响分析。

    - 改动组数 G <= 8：精确 2^G Shapley 归因（严格满足效率公理，兼容 SDR 跳档与 PRV 启闭翻转）
    - 改动组数 G > 8：边级可加 + Aumann-Shapley 比例分摊（严格防 ΔQ_e == 0 除零）
    - 明确区分直接下游子树影响 vs 干管水损耦合间接影响
    - 分离连续压力变化 Δfh 与离散状态翻转（SDR/PRV/欠压/超压/负压）
    - 输出三层片区的户数级影响统计
    """
    scen = scenario or {}
    topo = _topo if _topo is not None else _build_topology_cache(model)
    nodes = model["nodes"]
    n_nodes = topo["n_nodes"]
    ordered_pis = topo["ordered_pis"]
    pipe_by_pi = topo["pipe_by_pi"]
    tin = topo["tin"]
    tout = topo["tout"]
    base_sdrs = _extract_baseline_sdrs(model)

    base_res = solve_hydraulics(model, scenario=None, condition=condition, mode=mode, _topo=topo, _base_sdrs=base_sdrs)
    curr_res = solve_hydraulics(model, scenario=scen, condition=condition, mode=mode, _topo=topo, _base_sdrs=base_sdrs)

    groups = _extract_change_groups(model, scen, topo)
    g_cnt = len(groups)

    if g_cnt == 0:
        method = "none"
        phi: List[List[float]] = []
    elif g_cnt <= 8:
        method = "exact_shapley"
        phi = _compute_shapley_exact(model, groups, condition, mode, topo, base_sdrs)
    else:
        method = "edge_aumann_shapley"
        phi = _compute_edge_aumann_shapley(model, groups, base_res, curr_res, condition, topo)

    # 判定每个改动组对节点 i 是直接还是间接影响
    def _impact_type(g_idx: int, node_i: int) -> str:
        g = groups[g_idx]
        kind = g["kind"]
        if kind == "global_param":
            return "direct"
        src = g["source_node_idx"]
        in_sub = (tin[src] <= tin[node_i] <= tout[src])
        if kind in ("pipe_de", "pipe_sdr", "node_prv"):
            return "direct" if in_sub else "indirect"
        # node_hh：自身及下游子树为直接，祖先及并联支管为干管水损耦合间接影响
        return "direct" if in_sub else "indirect"

    # 节点级连续变化与归因明细
    node_attribution: Dict[int, Dict[str, Any]] = {}
    max_efficiency_err = 0.0

    for i in range(n_nodes):
        fh0 = base_res["node_hyd"][i]["fh"]
        fh1 = curr_res["node_hyd"][i]["fh"]
        dfh = fh1 - fh0
        contribs: List[Dict[str, Any]] = []
        direct_sum = 0.0
        indirect_sum = 0.0
        for g_idx in range(g_cnt):
            val = phi[g_idx][i]
            if abs(val) > 1e-9:
                itype = _impact_type(g_idx, i)
                if itype == "direct":
                    direct_sum += val
                else:
                    indirect_sum += val
                contribs.append({
                    "group_id": groups[g_idx]["id"],
                    "label": groups[g_idx]["label"],
                    "kind": groups[g_idx]["kind"],
                    "source_node_idx": groups[g_idx]["source_node_idx"],
                    "source_node_number": groups[g_idx]["source_node_number"],
                    "delta_fh": val,
                    "impact_type": itype,
                })
        contribs.sort(key=lambda x: abs(x["delta_fh"]), reverse=True)
        eff_err = abs(sum(c["delta_fh"] for c in contribs) - dfh) if g_cnt > 0 else abs(dfh)
        if eff_err > max_efficiency_err:
            max_efficiency_err = eff_err
        dom = contribs[0] if contribs else None
        node_attribution[i] = {
            "node_idx": i,
            "node_number": nodes[i]["node_number"],
            "fh_base": fh0,
            "fh_curr": fh1,
            "delta_fh": dfh,
            "direct_delta_fh": direct_sum,
            "indirect_delta_fh": indirect_sum,
            "dominant_group_id": dom["group_id"] if dom else None,
            "dominant_group_label": dom["label"] if dom else None,
            "dominant_source_node_idx": dom["source_node_idx"] if dom else None,
            "dominant_source_node_number": dom["source_node_number"] if dom else None,
            "dominant_impact_type": dom["impact_type"] if dom else "none",
            "contributions": contribs,
        }

    # 离散状态翻转统计
    fh_min = float(curr_res["params"].get("fh_min", 16.0))
    fh_max = float(curr_res["params"].get("fh_max", 40.0))
    p_thresh = float(curr_res["params"].get("pressure_threshold_m", 70.0))

    sdr_flips: List[Dict[str, Any]] = []
    for pi in ordered_pis:
        s0 = base_res["pipe_hyd"][pi]["sdr"]
        s1 = curr_res["pipe_hyd"][pi]["sdr"]
        if s0 != s1:
            p = pipe_by_pi[pi]
            sdr_flips.append({
                "pi": pi,
                "u_node": nodes[int(p["u_dir"])]["node_number"],
                "v_node": nodes[int(p["v_dir"])]["node_number"],
                "from_sdr": s0,
                "to_sdr": s1,
            })

    prv_flips: List[Dict[str, Any]] = []
    pressure_flips: List[Dict[str, Any]] = []
    for i in range(n_nodes):
        nh0 = base_res["node_hyd"][i]
        nh1 = curr_res["node_hyd"][i]
        if nh0["prv_status"] != nh1["prv_status"]:
            prv_flips.append({
                "node_idx": i,
                "node_number": nodes[i]["node_number"],
                "from_status": nh0["prv_status"],
                "to_status": nh1["prv_status"],
                "effective_drop": nh1["effective_drop"],
            })
        fh0, fh1 = nh0["fh"], nh1["fh"]
        flips_i: List[str] = []
        if fh0 >= 0.0 and fh1 < 0.0:
            flips_i.append("新增负压(<0m)")
        elif fh0 < 0.0 and fh1 >= 0.0:
            flips_i.append("消除负压(<0m)")
        if fh0 >= fh_min and fh1 < fh_min:
            flips_i.append(f"新增欠压(<{fh_min:g}m)")
        elif fh0 < fh_min and fh1 >= fh_min:
            flips_i.append(f"消除欠压(<{fh_min:g}m)")
        if fh0 <= p_thresh and fh1 > p_thresh:
            flips_i.append(f"新增超压(>{p_thresh:g}m)")
        elif fh0 > p_thresh and fh1 <= p_thresh:
            flips_i.append(f"消除超压(>{p_thresh:g}m)")
        if nh1["is_leaf"]:
            if fh0 <= fh_max and fh1 > fh_max:
                flips_i.append(f"末端新增偏高(>{fh_max:g}m)")
            elif fh0 > fh_max and fh1 <= fh_max:
                flips_i.append(f"末端消除偏高(>{fh_max:g}m)")
        if flips_i:
            pressure_flips.append({
                "node_idx": i,
                "node_number": nodes[i]["node_number"],
                "hh": nh1["hh"],
                "fh_base": fh0,
                "fh_curr": fh1,
                "delta_fh": fh1 - fh0,
                "flips": flips_i,
            })

    # 按三层片区统计户数级影响
    zones = compute_zones(model, scenario=scen, hyd_res=curr_res, _topo=topo)

    def _summarize_zone_list(zlist: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for z in zlist:
            nidxs = z["node_idxs"]
            tot_hh = sum(curr_res["node_hyd"][i]["hh"] for i in nidxs)
            aff_nodes = 0
            aff_hh = 0
            dfhs: List[float] = []
            up_add_hh = up_res_hh = 0
            op_add_hh = op_res_hh = 0
            neg_add_hh = neg_res_hh = 0

            # 统计片区内主导改动组（按节点加权绝对贡献之和，优先按户数+1权重）
            group_score: Dict[str, float] = defaultdict(float)
            group_meta: Dict[str, Dict[str, Any]] = {}
            group_types: Dict[str, set[str]] = defaultdict(set)

            for i in nidxs:
                nh0 = base_res["node_hyd"][i]
                nh1 = curr_res["node_hyd"][i]
                hh_i = nh1["hh"]
                fh0, fh1 = nh0["fh"], nh1["fh"]
                dfh = fh1 - fh0
                dfhs.append(dfh)

                flipped = (
                    (fh0 < fh_min) != (fh1 < fh_min)
                    or (fh0 > p_thresh) != (fh1 > p_thresh)
                    or (fh0 < 0.0) != (fh1 < 0.0)
                )
                if abs(dfh) > 0.01 or flipped:
                    aff_nodes += 1
                    aff_hh += hh_i

                if fh0 >= fh_min and fh1 < fh_min:
                    up_add_hh += hh_i
                elif fh0 < fh_min and fh1 >= fh_min:
                    up_res_hh += hh_i
                if fh0 <= p_thresh and fh1 > p_thresh:
                    op_add_hh += hh_i
                elif fh0 > p_thresh and fh1 <= p_thresh:
                    op_res_hh += hh_i
                if fh0 >= 0.0 and fh1 < 0.0:
                    neg_add_hh += hh_i
                elif fh0 < 0.0 and fh1 >= 0.0:
                    neg_res_hh += hh_i

                w_node = max(1, hh_i)
                for c in node_attribution[i]["contributions"]:
                    gid = c["group_id"]
                    group_score[gid] += abs(c["delta_fh"]) * w_node
                    group_meta[gid] = c
                    group_types[gid].add(c["impact_type"])

            dom_gid = max(group_score.items(), key=lambda kv: kv[1])[0] if group_score else None
            dom_meta = group_meta[dom_gid] if dom_gid else None
            dom_types = group_types[dom_gid] if dom_gid else set()
            if len(dom_types) == 1:
                dom_itype = next(iter(dom_types))
            elif len(dom_types) > 1:
                dom_itype = "mixed"
            else:
                dom_itype = "none"

            out.append({
                "zone_id": z["zone_id"],
                "zone_name": z["name"],
                "layer": z["layer"],
                "node_count": len(nidxs),
                "total_hh": tot_hh,
                "affected_node_count": aff_nodes,
                "affected_hh": aff_hh,
                "max_delta_fh": max(dfhs) if dfhs else 0.0,
                "min_delta_fh": min(dfhs) if dfhs else 0.0,
                "max_abs_delta_fh": max((abs(x) for x in dfhs), default=0.0),
                "avg_delta_fh": (sum(dfhs) / len(dfhs)) if dfhs else 0.0,
                "underpressure_added_hh": up_add_hh,
                "underpressure_resolved_hh": up_res_hh,
                "overpressure_added_hh": op_add_hh,
                "overpressure_resolved_hh": op_res_hh,
                "negative_added_hh": neg_add_hh,
                "negative_resolved_hh": neg_res_hh,
                "dominant_group_id": dom_gid,
                "dominant_group_label": dom_meta["label"] if dom_meta else None,
                "dominant_source_node_idx": dom_meta["source_node_idx"] if dom_meta else None,
                "dominant_source_node_number": dom_meta["source_node_number"] if dom_meta else None,
                "dominant_impact_type": dom_itype,
            })
        return out

    return {
        "method": method,
        "condition": condition,
        "mode": mode,
        "group_count": g_cnt,
        "max_efficiency_err": max_efficiency_err,
        "change_groups": [
            {k: v for k, v in g.items() if k != "patch"} for g in groups
        ],
        "base_summary": base_res["summary"],
        "curr_summary": curr_res["summary"],
        "node_attribution": node_attribution,
        "state_flips": {
            "sdr_flips": sdr_flips,
            "prv_flips": prv_flips,
            "pressure_flips": pressure_flips,
        },
        "zone_impact": {
            "topo_branches": _summarize_zone_list(zones["topo_branches"]),
            "pressure_zones": _summarize_zone_list(zones["pressure_zones"]),
            "custom_zones": _summarize_zone_list(zones["custom_zones"]),
        },
    }


# =============================================================================
# 6. 路径纵断面与沿程水损瓶颈分析
# =============================================================================
def compute_path_profile(
    model: Dict[str, Any],
    hyd_dyn: Dict[str, Any],
    hyd_sta: Dict[str, Any],
    terrain_bundle: Optional[Dict[str, Any]],
    target_node_idx: int,
    _topo: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """返回“起点 -> target_node_idx”完整桩号纵断面（含中间折点、动静 HGL、PRV 跌水、凸峰/深谷告警）
    及沿程水损占比 Top 5 瓶颈管段。
    """
    topo = _topo if _topo is not None else _build_topology_cache(model)
    nodes = model["nodes"]
    n_nodes = topo["n_nodes"]
    root_idx = topo["root_idx"]
    parent_edge = topo["parent_edge"]
    pipe_by_pi = topo["pipe_by_pi"]

    tgt = int(target_node_idx)
    if tgt < 0 or tgt >= n_nodes:
        raise ValueError(f"目标节点索引越界：{tgt}")

    # 回溯起点到目标节点的路径
    node_chain: List[int] = []
    edge_chain: List[Tuple[int, int, int, float]] = []  # (u, v, pi, cl)
    cur = tgt
    while True:
        node_chain.append(cur)
        pe = parent_edge[cur]
        if pe is None:
            break
        par, pi, cl = pe
        edge_chain.append((par, cur, pi, cl))
        cur = par
    node_chain.reverse()
    edge_chain.reverse()
    assert node_chain[0] == root_idx

    # 从 terrain_bundle 索引管段 3D 几何与沿线隐患
    pipe3d_map: Dict[int, Dict[str, Any]] = {}
    hazards_by_pi: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    if terrain_bundle:
        for p3 in terrain_bundle.get("pipes_3d") or []:
            pipe3d_map[int(p3["pi"])] = p3
        audit = terrain_bundle.get("spatial_audit") or {}
        for h in (audit.get("crests") or []) + (audit.get("troughs") or []):
            hazards_by_pi[int(h["pi"])].append(h)

    cover_m = float(hyd_dyn["params"]["cover_m"])
    points: List[Dict[str, Any]] = []
    path_hazards: List[Dict[str, Any]] = []

    # 起点记录
    def _make_node_point(
        sta: float,
        ni: int,
        pipe_pi: Optional[int],
        line_name: str,
        de: int,
        sdr_dyn: str,
        side: str = "out",
    ) -> Dict[str, Any]:
        nd = nodes[ni]
        nd_dyn = hyd_dyn["node_hyd"][ni]
        nd_sta = hyd_sta["node_hyd"][ni]
        hgl_d = nd_dyn["hgl_in"] if side == "in" else nd_dyn["hgl"]
        fh_d = nd_dyn["fh_in"] if side == "in" else nd_dyn["fh"]
        hgl_s = nd_sta["hgl_in"] if side == "in" else nd_sta["hgl"]
        fh_s = nd_sta["fh_in"] if side == "in" else nd_sta["fh"]
        pe = nd_dyn["pipe_elev"]
        return {
            "station_m": round(sta, 4),
            "is_node": True,
            "prv_side": side,
            "node_idx": ni,
            "node_number": nd["node_number"],
            "well_type": nd["well_type"],
            "pipe_pi": pipe_pi,
            "line_name": line_name,
            "ground_elev": nd_dyn["ground_elev"],
            "pipe_center_elev": pe,
            "pipe_invert_elev": pe - de / 2000.0,
            "hgl_dyn": hgl_d,
            "fh_dyn": fh_d,
            "hgl_sta": hgl_s,
            "fh_sta": fh_s,
            "de": de,
            "sdr_dyn": sdr_dyn,
            "prv_mode": nd_dyn["prv_mode"],
            "prv_status_dyn": nd_dyn["prv_status"],
            "prv_status_sta": nd_sta["prv_status"],
            "effective_drop_dyn": nd_dyn["effective_drop"],
            "effective_drop_sta": nd_sta["effective_drop"],
            "interp_fallback": False,
            "hazard_flags": [],
        }

    first_de = hyd_dyn["pipe_hyd"][edge_chain[0][2]]["de"] if edge_chain else int(hyd_dyn["params"].get("root_out_de", 125))
    first_sdr = hyd_dyn["pipe_hyd"][edge_chain[0][2]]["sdr"] if edge_chain else "-"
    if hyd_dyn["node_hyd"][root_idx]["prv_mode"] != "none":
        points.append(_make_node_point(0.0, root_idx, None, "主管", first_de, first_sdr, side="in"))
    points.append(_make_node_point(0.0, root_idx, None, "主管", first_de, first_sdr, side="out"))

    cum_sta = 0.0
    total_hw_dyn = 0.0
    seg_records: List[Dict[str, Any]] = []

    for u, v, pi, cl in edge_chain:
        ph_d = hyd_dyn["pipe_hyd"][pi]
        ph_s = hyd_sta["pipe_hyd"][pi]
        p_meta = pipe_by_pi[pi]
        line_name = str(p_meta.get("line_name", "主管"))
        de = ph_d["de"]
        sdr_d = ph_d["sdr"]
        total_hw_dyn += ph_d["hw"]

        seg_hazards = hazards_by_pi.get(pi, [])
        if seg_hazards:
            for hz in seg_hazards:
                hz_copy = dict(hz)
                hz_copy["path_station_m"] = round(cum_sta + float(hz.get("rel_frac", 0.5)) * cl, 2)
                path_hazards.append(hz_copy)

        # 插入管段中间折点（来自 terrain_bundle 的 3D 采样点）
        p3 = pipe3d_map.get(pi)
        if p3 and len(p3.get("profile_samples") or []) > 2:
            samples = p3["profile_samples"]
            for s in samples[1:-1]:
                frac = float(s["frac"])
                st = cum_sta + frac * cl
                gz = float(s["ground_z"])
                pz = gz - cover_m - de / 2000.0
                hgl_d = ph_d["hgl_u"] - frac * ph_d["hw"]
                hgl_s = ph_s["hgl_u"]
                hflags: List[str] = []
                if s.get("is_crest"):
                    hflags.append("局部凸峰(气囊/负压风险)")
                if s.get("is_trough"):
                    hflags.append("局部深谷(隐蔽超压风险)")
                points.append({
                    "station_m": round(st, 4),
                    "is_node": False,
                    "prv_side": None,
                    "node_idx": None,
                    "node_number": None,
                    "well_type": None,
                    "pipe_pi": pi,
                    "line_name": line_name,
                    "ground_elev": gz,
                    "pipe_center_elev": pz,
                    "pipe_invert_elev": pz - de / 2000.0,
                    "hgl_dyn": hgl_d,
                    "fh_dyn": hgl_d - pz,
                    "hgl_sta": hgl_s,
                    "fh_sta": hgl_s - pz,
                    "de": de,
                    "sdr_dyn": sdr_d,
                    "prv_mode": "none",
                    "prv_status_dyn": None,
                    "prv_status_sta": None,
                    "effective_drop_dyn": 0.0,
                    "effective_drop_sta": 0.0,
                    "interp_fallback": bool(s.get("interp_fallback", False)),
                    "hazard_flags": hflags,
                })

        cum_sta += cl
        # 若终点 v 存在减压设施，输出减压前 + 减压后双点呈现垂直跌水
        if hyd_dyn["node_hyd"][v]["prv_mode"] != "none" or hyd_sta["node_hyd"][v]["prv_mode"] != "none":
            points.append(_make_node_point(cum_sta, v, pi, line_name, de, sdr_d, side="in"))
        points.append(_make_node_point(cum_sta, v, pi, line_name, de, sdr_d, side="out"))

        unit_hw = (ph_d["hw"] / cl) if cl > 0.1 else 0.0
        seg_records.append({
            "pi": pi,
            "u_idx": u,
            "v_idx": v,
            "u_node": nodes[u]["node_number"],
            "v_node": nodes[v]["node_number"],
            "line_name": line_name,
            "start_station_m": round(cum_sta - cl, 2),
            "end_station_m": round(cum_sta, 2),
            "center_len": cl,
            "de": de,
            "sdr": sdr_d,
            "q_ls": ph_d["q_ls"],
            "vel": ph_d["vel"],
            "hf": ph_d["hf"],
            "hj": ph_d["hj"],
            "hw": ph_d["hw"],
            "unit_hw_m_per_m": unit_hw,
            "slope_m_per_km": unit_hw * 1000.0,
        })

    for sr in seg_records:
        sr["hw_share_pct"] = (sr["hw"] / total_hw_dyn * 100.0) if total_hw_dyn > 1e-12 else 0.0

    valid_segs = [sr for sr in seg_records if sr["center_len"] > 0.1]
    bottleneck_pipes = sorted(
        valid_segs,
        key=lambda x: (-x["unit_hw_m_per_m"], -x["hw"], x["pi"]),
    )[:5]

    return {
        "root_idx": root_idx,
        "root_node_number": nodes[root_idx]["node_number"],
        "target_node_idx": tgt,
        "target_node_number": nodes[tgt]["node_number"],
        "total_length_m": cum_sta,
        "segment_count": len(edge_chain),
        "total_hw_dyn_m": total_hw_dyn,
        "target_fh_dyn_m": hyd_dyn["node_hyd"][tgt]["fh"],
        "target_fh_sta_m": hyd_sta["node_hyd"][tgt]["fh"],
        "min_path_fh_dyn_m": min(pt["fh_dyn"] for pt in points),
        "max_path_fh_sta_m": max(pt["fh_sta"] for pt in points),
        "points": points,
        "bottleneck_pipes": bottleneck_pipes,
        "hazards": path_hazards,
    }
