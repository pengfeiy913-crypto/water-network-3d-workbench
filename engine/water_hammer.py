"""水锤计算预留引擎与初筛模块（PE100 瞬变参数 + 波速/相长/茹科夫斯基初筛 + MOC 标准输入包与求解器插槽）。"""

from __future__ import annotations

import math
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .hydraulics import SDR_PN_MPA, _build_topology_cache, _resolve_node_idx

# 默认 PE100 给水管瞬变水力物理参数（全部支持参数化覆盖）
DEFAULT_WH_PARAMS: Dict[str, float] = {
    "ep_mpa": 1000.0,         # PE100 管材动态弹性模量 E_p (MPa)
    "kw_gpa": 2.1,            # 水体体积模量 K_w (GPa)
    "rho": 1000.0,            # 水密度 rho (kg/m^3)
    "psi": 1.0,               # 管路约束系数 psi (无量纲)
    "g": 9.81,                # 重力加速度 g (m/s^2)
    "cavitation_head_m": -8.0,  # 负压气化风险判定阈值 (m)
    "pn_warn_ratio": 0.85,    # 中风险公称压力预警比例
    "mid_surge_m": 20.0,      # 中风险水锤升压阈值 (m)
}


def compute_wave_speed(di_mm: float, wall_mm: float, wh_params: Optional[Dict[str, float]] = None) -> float:
    """计算弹性薄壁管道压力波速 a (m/s)：

        a = sqrt(K_w / rho) / sqrt(1 + (K_w / E_p) * (d_i / e) * psi)
    """
    p = dict(DEFAULT_WH_PARAMS)
    if wh_params:
        p.update(wh_params)
    kw_pa = float(p["kw_gpa"]) * 1e9
    ep_pa = float(p["ep_mpa"]) * 1e6
    rho = float(p["rho"])
    psi = float(p["psi"])
    if di_mm <= 0.0 or wall_mm <= 0.0:
        raise ValueError(f"管段内径({di_mm}mm)和壁厚({wall_mm}mm)必须为正数。")
    c_water = math.sqrt(kw_pa / rho)
    denom = math.sqrt(1.0 + (kw_pa / ep_pa) * (di_mm / wall_mm) * psi)
    return c_water / denom


def _resolve_scope_pipes(
    model: Dict[str, Any],
    scope: str = "whole_network",
    pipe_pis: Optional[Sequence[int]] = None,
    target_node_idx: Optional[int] = None,
) -> List[int]:
    """根据 scope 解析待分析管段 pi 列表。"""
    topo = _build_topology_cache(model)
    ordered_pis = topo["ordered_pis"]
    valid_pis = set(ordered_pis)

    if scope == "whole_network":
        return list(ordered_pis)

    if scope == "selected_pipes":
        if not pipe_pis:
            raise ValueError("scope='selected_pipes' 时必须提供非空的 pipe_pis 列表。")
        out: List[int] = []
        seen = set()
        for raw_pi in pipe_pis:
            pi = int(raw_pi)
            if pi not in valid_pis:
                raise ValueError(f"无效管段索引 pi={pi}")
            if pi not in seen:
                seen.add(pi)
                out.append(pi)
        return out

    if scope == "path_to_node":
        if target_node_idx is None:
            raise ValueError("scope='path_to_node' 时必须提供 target_node_idx。")
        tgt = int(target_node_idx)
        if tgt < 0 or tgt >= topo["n_nodes"]:
            raise ValueError(f"目标节点索引越界：{tgt}")
        parent_edge = topo["parent_edge"]
        chain: List[int] = []
        cur = tgt
        while parent_edge[cur] is not None:
            par, pi, _ = parent_edge[cur]
            chain.append(pi)
            cur = par
        chain.reverse()
        return chain

    raise ValueError(f"不支持的 scope='{scope}'，应为 whole_network / selected_pipes / path_to_node")


def compute_water_hammer_screening(
    model: Dict[str, Any],
    hyd_res: Dict[str, Any],
    scope: str = "whole_network",
    pipe_pis: Optional[Sequence[int]] = None,
    target_node_idx: Optional[int] = None,
    wh_params: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """水锤压力波速、相长与直接关阀茹科夫斯基极值初筛。

    支持三种范围：
    - whole_network: 全网管段
    - selected_pipes: 选中管段集合
    - path_to_node: 起点至目标节点的单条供水路径
    """
    p = dict(DEFAULT_WH_PARAMS)
    if wh_params:
        p.update(wh_params)
    g = float(p["g"])
    cav_thresh = float(p["cavitation_head_m"])
    pn_warn_ratio = float(p["pn_warn_ratio"])
    mid_surge_m = float(p["mid_surge_m"])

    target_pis = _resolve_scope_pipes(model, scope=scope, pipe_pis=pipe_pis, target_node_idx=target_node_idx)
    nodes = model["nodes"]
    pipe_by_pi = {int(x["pi"]): x for x in model["pipes"]}
    pipe_hyd = hyd_res["pipe_hyd"]

    records: List[Dict[str, Any]] = []
    high_cnt = mid_cnt = low_cnt = 0
    exceed_pn_cnt = cav_cnt = 0

    for pi in target_pis:
        pm = pipe_by_pi[pi]
        ph = pipe_hyd[pi]
        u = int(pm["u_dir"])
        v = int(pm["v_dir"])
        cl = float(ph["center_len"])
        di_mm = float(ph["di_mm"])
        wall_mm = float(ph["wall"])
        vel = float(ph["vel"])
        sdr = str(ph["sdr"])
        pn_mpa = float(SDR_PN_MPA[sdr])
        pn_head_m = pn_mpa * 100.0

        a = compute_wave_speed(di_mm, wall_mm, p)
        t_phase = (2.0 * cl / a) if a > 1e-9 else 0.0
        delta_h_j = a * vel / g

        fh_steady_max = max(float(ph["fh_u"]), float(ph["fh_v_in"]))
        fh_steady_min = min(float(ph["fh_u"]), float(ph["fh_v_in"]))
        h_max = fh_steady_max + delta_h_j
        h_min = fh_steady_min - delta_h_j

        exceeds_pn = h_max > pn_head_m
        cavitation_risk = h_min < cav_thresh

        risk_reasons: List[str] = []
        if exceeds_pn:
            exceed_pn_cnt += 1
            risk_reasons.append(f"极值超公称压力({h_max:.1f}m > {pn_head_m:.0f}m)")
        if cavitation_risk:
            cav_cnt += 1
            risk_reasons.append(f"负压气化风险({h_min:.1f}m < {cav_thresh:g}m)")

        if exceeds_pn or cavitation_risk:
            risk_level = "高风险"
            high_cnt += 1
        elif h_max > pn_warn_ratio * pn_head_m or h_min < 0.0 or delta_h_j > mid_surge_m:
            risk_level = "中风险"
            mid_cnt += 1
            if h_max > pn_warn_ratio * pn_head_m:
                risk_reasons.append(f"极值逼近公称压力({h_max/pn_head_m*100:.0f}% PN)")
            if h_min < 0.0:
                risk_reasons.append(f"瞬态负压({h_min:.1f}m < 0m)")
            if delta_h_j > mid_surge_m:
                risk_reasons.append(f"直接水锤升压较大({delta_h_j:.1f}m)")
        else:
            risk_level = "低风险"
            low_cnt += 1

        records.append({
            "pi": pi,
            "line_name": pm.get("line_name", ""),
            "u_idx": u,
            "v_idx": v,
            "u_node": nodes[u]["node_number"],
            "v_node": nodes[v]["node_number"],
            "center_len_m": round(cl, 3),
            "de_mm": int(ph["de"]),
            "sdr": sdr,
            "pn_mpa": pn_mpa,
            "pn_head_m": pn_head_m,
            "di_mm": round(di_mm, 3),
            "wall_mm": round(wall_mm, 3),
            "vel_ms": round(vel, 4),
            "wave_speed_ms": round(a, 2),
            "phase_time_s": round(t_phase, 4),
            "delta_h_joukowsky_m": round(delta_h_j, 3),
            "fh_steady_max_m": round(fh_steady_max, 3),
            "fh_steady_min_m": round(fh_steady_min, 3),
            "h_max_m": round(h_max, 3),
            "h_min_m": round(h_min, 3),
            "pn_utilization_pct": round(h_max / pn_head_m * 100.0, 2) if pn_head_m > 0 else 0.0,
            "exceeds_pn": exceeds_pn,
            "cavitation_risk": cavitation_risk,
            "risk_level": risk_level,
            "risk_reasons": risk_reasons,
        })

    wave_speeds = [r["wave_speed_ms"] for r in records]
    surges = [r["delta_h_joukowsky_m"] for r in records]
    h_maxs = [r["h_max_m"] for r in records]
    h_mins = [r["h_min_m"] for r in records]

    # 供全路径/子网参考的等效总相长（若为 path_to_node 则为精确沿程往返周期）
    sum_phase_s = sum(r["phase_time_s"] for r in records)

    top_risks = sorted(
        records,
        key=lambda r: (
            2 if r["risk_level"] == "高风险" else (1 if r["risk_level"] == "中风险" else 0),
            r["pn_utilization_pct"],
            r["delta_h_joukowsky_m"],
        ),
        reverse=True,
    )[:10]

    return {
        "scope": scope,
        "target_node_idx": target_node_idx,
        "params": p,
        "summary": {
            "pipe_count": len(records),
            "wave_speed_min_ms": min(wave_speeds) if wave_speeds else 0.0,
            "wave_speed_max_ms": max(wave_speeds) if wave_speeds else 0.0,
            "max_delta_h_j_m": max(surges) if surges else 0.0,
            "max_h_max_m": max(h_maxs) if h_maxs else 0.0,
            "min_h_min_m": min(h_mins) if h_mins else 0.0,
            "sum_phase_time_s": round(sum_phase_s, 3),
            "high_risk_count": high_cnt,
            "mid_risk_count": mid_cnt,
            "low_risk_count": low_cnt,
            "exceed_pn_count": exceed_pn_cnt,
            "cavitation_risk_count": cav_cnt,
        },
        "pipes": records,
        "top_risk_pipes": top_risks,
    }


class WaterHammerTransientSolver(ABC):
    """后期 MOC（特征线法）水锤瞬变求解器标准抽象基类（预留插件接入点）。

    第三方或后续深度瞬变插件仅需继承本类并实现 `solve(moc_package)` 方法，
    接收 `export_moc_input_package()` 生成的标准输入包，即可无缝接入本工作台。
    """

    name: str = "abstract_moc_solver"
    version: str = "0.1.0"

    @classmethod
    def validate_package(cls, moc_package: Dict[str, Any]) -> None:
        """校验标准 MOC 输入包关键字段完整性。"""
        required_top = ("schema_version", "fluid_and_pipe_params", "simulation_control", "nodes", "pipes", "boundaries")
        missing = [k for k in required_top if k not in moc_package]
        if missing:
            raise ValueError(f"MOC 输入包缺少必要字段：{', '.join(missing)}")
        if not moc_package["pipes"]:
            raise ValueError("MOC 输入包中管段列表不能为空。")
        ctrl = moc_package["simulation_control"]
        if float(ctrl.get("dt_recommended_s", 0.0)) <= 0.0:
            raise ValueError("MOC 推荐时间步长 dt_recommended_s 必须为正数。")

    @abstractmethod
    def solve(self, moc_package: Dict[str, Any]) -> Dict[str, Any]:
        """执行 MOC 特征线瞬变求解。

        预期返回结构：
            {
                "solver": str,
                "time_s": List[float],
                "node_head_envelope": {node_idx: {"h_max": float, "h_min": float}},
                "pipe_pressure_envelope": {pi: {"h_max": float, "h_min": float, "cavitation_vol_m3": float}},
                "probe_series": {node_idx: {"h_m": List[float], "q_ls": List[float]}},
            }
        """
        raise NotImplementedError


def export_moc_input_package(
    model: Dict[str, Any],
    hyd_res: Dict[str, Any],
    terrain_bundle: Optional[Dict[str, Any]] = None,
    scope: str = "whole_network",
    pipe_pis: Optional[Sequence[int]] = None,
    target_node_idx: Optional[int] = None,
    wh_params: Optional[Dict[str, float]] = None,
    valve_closure_s: float = 5.0,
    sim_duration_s: float = 30.0,
    courant_target: float = 1.0,
) -> Dict[str, Any]:
    """生成标准化 MOC（特征线法）水锤瞬变计算输入 JSON 包。"""
    screening = compute_water_hammer_screening(
        model,
        hyd_res,
        scope=scope,
        pipe_pis=pipe_pis,
        target_node_idx=target_node_idx,
        wh_params=wh_params,
    )
    p = screening["params"]
    nodes = model["nodes"]
    root_idx = int(model["root_idx"])
    node_hyd = hyd_res["node_hyd"]
    pipe_hyd = hyd_res["pipe_hyd"]

    # 收集子网节点集合
    sub_node_idxs: set[int] = set()
    for r in screening["pipes"]:
        sub_node_idxs.add(r["u_idx"])
        sub_node_idxs.add(r["v_idx"])

    # 估算 Courant 稳定时间步长 dt_recommended（确保最短段至少 1 个空间步）
    min_trav = min(
        (r["center_len_m"] / r["wave_speed_ms"] for r in screening["pipes"] if r["wave_speed_ms"] > 0 and r["center_len_m"] > 0),
        default=0.05,
    )
    dt_rec = round(max(0.002, min(0.05, min_trav * courant_target)), 4)

    # 统计子网节点入度/出度用于自动识别边界类型
    in_deg = {ni: 0 for ni in sub_node_idxs}
    out_deg = {ni: 0 for ni in sub_node_idxs}
    for r in screening["pipes"]:
        out_deg[r["u_idx"]] += 1
        in_deg[r["v_idx"]] += 1

    moc_nodes: List[Dict[str, Any]] = []
    boundaries: List[Dict[str, Any]] = []
    for ni in sorted(sub_node_idxs):
        nd = nodes[ni]
        nh = node_hyd[ni]
        if ni == root_idx or in_deg[ni] == 0:
            btype = "constant_head_reservoir"
        elif nh["prv_mode"] == "break_tank":
            btype = "break_pressure_tank"
        elif nh["prv_mode"] != "none":
            btype = "prv_node"
        elif out_deg[ni] == 0:
            btype = "terminal_valve_or_demand"
        else:
            btype = "junction_with_demand" if nh["demand_ls"] > 0 else "junction"

        moc_nodes.append({
            "node_idx": ni,
            "node_number": nd["node_number"],
            "well_type": nd.get("well_type", ""),
            "x": float(nd["x"]),
            "y": float(nd["y"]),
            "ground_elev_m": float(nh["ground_elev"]),
            "pipe_elev_m": float(nh["pipe_elev"]),
            "steady_hgl_in_m": float(nh["hgl_in"]),
            "steady_hgl_out_m": float(nh["hgl"]),
            "steady_fh_m": float(nh["fh"]),
            "steady_demand_ls": float(nh["demand_ls"]),
            "boundary_type": btype,
        })

        if btype in ("constant_head_reservoir", "break_pressure_tank", "prv_node", "terminal_valve_or_demand"):
            b_rec: Dict[str, Any] = {
                "node_idx": ni,
                "node_number": nd["node_number"],
                "type": btype,
                "steady_hgl_m": float(nh["hgl"]),
            }
            if btype == "terminal_valve_or_demand":
                b_rec["valve_closure_curve"] = {
                    "type": "linear_closure",
                    "t_start_s": 0.0,
                    "t_close_s": float(valve_closure_s),
                    "tau_points": [[0.0, 1.0], [float(valve_closure_s), 0.0]],
                }
            elif btype in ("prv_node", "break_pressure_tank"):
                b_rec["prv_mode"] = nh["prv_mode"]
                b_rec["prv_value_m"] = float(nh["prv_value"])
            boundaries.append(b_rec)

    # 沿线高程采样点（若提供 terrain_bundle 则附带中间折点，支持气囊/高点气化精细分析）
    pipe3d_map: Dict[int, Dict[str, Any]] = {}
    if terrain_bundle:
        for p3 in terrain_bundle.get("pipes_3d") or []:
            pipe3d_map[int(p3["pi"])] = p3

    moc_pipes: List[Dict[str, Any]] = []
    for r in screening["pipes"]:
        pi = r["pi"]
        ph = pipe_hyd[pi]
        cl = r["center_len_m"]
        a = r["wave_speed_ms"]
        nx = max(1, int(round(cl / max(a * dt_rec, 1e-6))))
        # 反算等效达西-魏斯巴赫摩阻系数 f_eq，方便 MOC 求解器直接离散沿程摩阻
        # hf = f * (L/D) * v^2 / (2g) => f_eq = hf * 2g * D / (L * v^2)
        v_ms = float(ph["vel"])
        di_m = float(ph["di_mm"]) / 1000.0
        if v_ms > 1e-6 and cl > 1e-6:
            f_eq = float(ph["hw"]) * 2.0 * float(p["g"]) * di_m / (cl * v_ms * v_ms)
        else:
            f_eq = 0.02
        p3 = pipe3d_map.get(pi)
        elev_profile = (
            [{"frac": s["frac"], "pipe_z_m": s["pipe_z"]} for s in p3.get("profile_samples", [])]
            if p3
            else [{"frac": 0.0, "pipe_z_m": float(node_hyd[r["u_idx"]]["pipe_elev"])}, {"frac": 1.0, "pipe_z_m": float(node_hyd[r["v_idx"]]["pipe_elev"])}]
        )
        moc_pipes.append({
            "pi": pi,
            "line_name": r["line_name"],
            "u_idx": r["u_idx"],
            "v_idx": r["v_idx"],
            "u_node": r["u_node"],
            "v_node": r["v_node"],
            "length_m": cl,
            "de_mm": r["de_mm"],
            "wall_mm": r["wall_mm"],
            "di_mm": r["di_mm"],
            "sdr": r["sdr"],
            "pn_head_m": r["pn_head_m"],
            "wave_speed_ms": a,
            "suggested_reaches_nx": nx,
            "steady_q_ls": float(ph["q_ls"]),
            "steady_vel_ms": v_ms,
            "darcy_f_equiv": round(f_eq, 6),
            "hazen_williams_ch": float(hyd_res["params"]["ch"]),
            "elev_profile": elev_profile,
        })

    return {
        "schema_version": "moc-input-v1.0",
        "scope": scope,
        "target_node_idx": target_node_idx,
        "steady_condition": hyd_res["condition"],
        "steady_mode": hyd_res["mode"],
        "fluid_and_pipe_params": p,
        "simulation_control": {
            "sim_duration_s": float(sim_duration_s),
            "valve_closure_s": float(valve_closure_s),
            "dt_recommended_s": dt_rec,
            "courant_target": float(courant_target),
            "cavitation_model": "discrete_vapor_cavity_model_dvcm",
        },
        "screening_summary": screening["summary"],
        "nodes": moc_nodes,
        "pipes": moc_pipes,
        "boundaries": boundaries,
    }


# =============================================================================
# 4. GB/T 50265-2022《泵站设计标准》水锤规范常量与海拔修正汽化水头
# =============================================================================
GB50265_THRESHOLDS: Dict[str, float] = {
    "max_rated_ratio": 1.5,            # 第 10.4.2(3) 条：最高压力 <= 1.5 * P_rated
    "preferred_rated_ratio": 1.3,      # 第 10.4.2 条文说明：优选 1.3 ~ 1.5 倍
    "min_free_head_m": -4.0,           # 第 10.4.2(4) 条：最低自由水头不宜低于 -4.0 m
    "vacuum_warn_head_m": -2.0,        # 第 10.4.2 条文说明：负压达 -2.0 m 宜装设真空破坏阀/复合式空气阀
    "atm_head_sea_level_m": 10.33,     # 海平面标准大气压水头 (m)
    "alt_drop_divisor_m": 900.0,       # 海拔每升高 900 m 大气压约降 1 m 水柱
    "vapor_pressure_head_m": 0.24,     # 常温(约20℃)饱和蒸汽压水头 (m)
    "default_air_valve_set_fh_m": -1.5,  # 复合式空气阀/真空破坏阀默认补气设定自由水头 (m)
    "pn_warn_ratio": 0.85,             # 管材公称压力预警比例
}


def compute_vapor_head_m(elev_m: float) -> float:
    """按沿程实际海拔 Z (m) 计算当地汽化临界自由水头 H_vap(Z) (m)：

        H_vap(Z) = -(10.33 - Z / 900.0 - 0.24)
    """
    atm_head = GB50265_THRESHOLDS["atm_head_sea_level_m"] - float(elev_m) / GB50265_THRESHOLDS["alt_drop_divisor_m"]
    vap_head = GB50265_THRESHOLDS["vapor_pressure_head_m"]
    return -max(0.5, atm_head - vap_head)


# =============================================================================
# 5. 严格阀门井识别与“阀门井 → 阀门井”水锤段自动切分
# =============================================================================
def is_valve_well(node: Dict[str, Any]) -> bool:
    """严格判定节点是否为阀门井：
    仅当 well_type 含 '阀门' 或 node_number 以 'JSFM' 开头（不区分大小写）时返回 True；
    普通转弯节点 JS-、排气井 JSPQ、排泥井 JSPN、末端无井节点均返回 False。
    """
    if not isinstance(node, dict):
        return False
    well_type = str(node.get("well_type") or "").strip()
    node_number = str(node.get("node_number") or "").strip().upper()
    return ("阀门" in well_type) or node_number.startswith("JSFM")


def _extract_pipe_profile_map(terrain_bundle: Optional[Dict[str, Any]]) -> Dict[int, List[Dict[str, Any]]]:
    """兼容 terrain_bundle['pipes_3d'] 与 workbench_bundle['pipes'] 的沿程 profile_samples 提取。"""
    out: Dict[int, List[Dict[str, Any]]] = {}
    if not isinstance(terrain_bundle, dict):
        return out
    for key in ("pipes_3d", "pipes"):
        items = terrain_bundle.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict) or "pi" not in item:
                continue
            samples = item.get("profile_samples")
            if isinstance(samples, list) and len(samples) >= 2:
                out[int(item["pi"])] = samples
        if out:
            break
    return out


def list_valve_wells(model: Dict[str, Any], hyd_res: Dict[str, Any]) -> List[Dict[str, Any]]:
    """列出全网全部阀门井及其下游可达（含相邻直达与跨段组合）阀门井列表。"""
    topo = _build_topology_cache(model)
    nodes = model["nodes"]
    children = topo["children"]
    node_hyd = hyd_res["node_hyd"]
    pipe_hyd = hyd_res["pipe_hyd"]

    is_vw = [is_valve_well(nodes[i]) for i in range(topo["n_nodes"])]

    # 自底向上计算每个节点子树内所有下游阀门井 & 直接相邻下游阀门井
    all_down_vws: Dict[int, List[int]] = {i: [] for i in range(topo["n_nodes"])}
    direct_down_vws: Dict[int, List[int]] = {i: [] for i in range(topo["n_nodes"])}

    for u in topo["rev_bfs_order"]:
        all_list: List[int] = []
        dir_list: List[int] = []
        for v, _, _ in children[u]:
            if is_vw[v]:
                all_list.append(v)
                dir_list.append(v)
                all_list.extend(all_down_vws[v])
            else:
                all_list.extend(all_down_vws[v])
                dir_list.extend(direct_down_vws[v])
        all_down_vws[u] = all_list
        direct_down_vws[u] = dir_list

    # 自顶向下记录每个阀门井的最近上游阀门井
    up_vw_map: Dict[int, Optional[int]] = {}
    stack: List[Tuple[int, Optional[int]]] = [(topo["root_idx"], None)]
    while stack:
        u, last_v = stack.pop()
        if is_vw[u]:
            up_vw_map[u] = last_v
            nxt_v: Optional[int] = u
        else:
            nxt_v = last_v
        for v, _, _ in reversed(children[u]):
            stack.append((v, nxt_v))

    result: List[Dict[str, Any]] = []
    for ni in topo["bfs_order"]:
        if not is_vw[ni]:
            continue
        nd = nodes[ni]
        nh = node_hyd[ni]
        q_down = sum(float(pipe_hyd[pi]["q_ls"]) for _, pi, _ in children[ni])
        result.append({
            "node_idx": ni,
            "node_number": str(nd["node_number"]),
            "well_type": str(nd.get("well_type") or "阀门井"),
            "elev": round(float(nh["ground_elev"]), 3),
            "pipe_elev": round(float(nh["pipe_elev"]), 4),
            "fh_dyn": round(float(nh["fh"]), 3),
            "hgl_dyn": round(float(nh["hgl"]), 3),
            "q_in_ls": round(float(nh["q_ls"]), 4),
            "q_down_ls": round(q_down, 4),
            "upstream_valve_idx": up_vw_map.get(ni),
            "direct_downstream_valve_idxs": list(direct_down_vws[ni]),
            "downstream_valve_idxs": list(all_down_vws[ni]),
        })
    return result


def _build_valve_segment_record(
    model: Dict[str, Any],
    hyd_res: Dict[str, Any],
    up_idx: int,
    down_idx: int,
    node_idxs: List[int],
    pipe_pis: List[int],
    wh_params: Optional[Dict[str, float]] = None,
    profile_map: Optional[Dict[int, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """根据已验证的阀门井起终点与有序串联管段构造标准阀间水锤段元数据。"""
    p = dict(DEFAULT_WH_PARAMS)
    if wh_params:
        p.update(wh_params)
    g = float(p["g"])

    nodes = model["nodes"]
    node_hyd = hyd_res["node_hyd"]
    pipe_hyd = hyd_res["pipe_hyd"]
    cover_m = float((hyd_res.get("params") or {}).get("cover_m", 1.0))

    up_nn = str(nodes[up_idx]["node_number"])
    down_nn = str(nodes[down_idx]["node_number"])

    inter_vw_idxs = [ni for ni in node_idxs[1:-1] if is_valve_well(nodes[ni])]
    inter_vw_nums = [str(nodes[ni]["node_number"]) for ni in inter_vw_idxs]

    total_len = 0.0
    tr_sum = 0.0
    wave_speeds: List[float] = []
    vels: List[float] = []
    pn_heads: List[float] = []
    pipe_joukowsky: List[float] = []
    elev_list: List[float] = [float(node_hyd[ni]["pipe_elev"]) for ni in node_idxs]

    up_pe = float(node_hyd[up_idx]["pipe_elev"])
    down_pe = float(node_hyd[down_idx]["pipe_elev"])
    end_max_pe = max(up_pe, down_pe)
    has_crest = any(float(node_hyd[ni]["pipe_elev"]) > end_max_pe + 0.5 for ni in node_idxs[1:-1])

    q_list: List[float] = []
    for pi in pipe_pis:
        ph = pipe_hyd[pi]
        cl = float(ph["center_len"])
        di_mm = float(ph["di_mm"])
        wall_mm = float(ph["wall"])
        vel = float(ph["vel"])
        q_ls = float(ph["q_ls"])
        sdr = str(ph["sdr"])
        pn_m = float(SDR_PN_MPA[sdr]) * 100.0
        a = compute_wave_speed(di_mm, wall_mm, p)

        total_len += cl
        tr_sum += (2.0 * cl / a) if a > 1e-9 else 0.0
        wave_speeds.append(a)
        vels.append(vel)
        q_list.append(q_ls)
        pn_heads.append(pn_m)
        pipe_joukowsky.append(a * vel / g)

        if profile_map and pi in profile_map:
            de = int(ph["de"])
            for s in profile_map[pi]:
                if "ground_z" in s:
                    pz = float(s["ground_z"]) - cover_m - de / 2000.0
                else:
                    pz = float(s.get("pipe_z", end_max_pe))
                elev_list.append(pz)
                if s.get("is_crest") or pz > end_max_pe + 0.5:
                    has_crest = True

    a_eq = (2.0 * total_len / tr_sum) if tr_sum > 1e-12 else (wave_speeds[-1] if wave_speeds else 0.0)
    valve_a = wave_speeds[-1] if wave_speeds else 0.0
    valve_vel = vels[-1] if vels else 0.0
    valve_q_ls = q_list[-1] if q_list else 0.0
    jouk_dh = valve_a * valve_vel / g

    has_lateral_takeoff = any(abs(q_list[i] - q_list[i + 1]) > 1e-6 for i in range(len(q_list) - 1))
    has_intermediate_prv = any(node_hyd[ni].get("prv_active", False) for ni in node_idxs[1:-1])

    nh_up = node_hyd[up_idx]
    nh_down = node_hyd[down_idx]
    steady_fh_up = float(nh_up["fh"])
    steady_fh_down = float(nh_down["fh_in"])
    steady_hgl_up = float(nh_up["hgl"])
    steady_hgl_down = float(nh_down["hgl_in"])

    return {
        "seg_id": f"{up_nn}__{down_nn}",
        "up_valve_idx": up_idx,
        "up_valve_number": up_nn,
        "down_valve_idx": down_idx,
        "down_valve_number": down_nn,
        "intermediate_valve_idxs": inter_vw_idxs,
        "intermediate_valve_numbers": inter_vw_nums,
        "pipe_pis": list(pipe_pis),
        "pipe_count": len(pipe_pis),
        "node_idxs": list(node_idxs),
        "node_numbers": [str(nodes[ni]["node_number"]) for ni in node_idxs],
        "total_length_m": round(total_len, 3),
        "phase_time_tr_s": round(tr_sum, 4),
        "wave_speed_min_ms": round(min(wave_speeds), 2) if wave_speeds else 0.0,
        "wave_speed_max_ms": round(max(wave_speeds), 2) if wave_speeds else 0.0,
        "wave_speed_eq_ms": round(a_eq, 2),
        "wave_speed_valve_ms": round(valve_a, 2),
        "max_steady_vel_ms": round(max(vels), 4) if vels else 0.0,
        "valve_steady_vel_ms": round(valve_vel, 4),
        "valve_steady_q_ls": round(valve_q_ls, 4),
        "joukowsky_dh_m": round(jouk_dh, 3),
        "max_pipe_joukowsky_dh_m": round(max(pipe_joukowsky), 3) if pipe_joukowsky else 0.0,
        "steady_fh_up_m": round(steady_fh_up, 3),
        "steady_fh_down_m": round(steady_fh_down, 3),
        "steady_hgl_up_m": round(steady_hgl_up, 3),
        "steady_hgl_down_m": round(steady_hgl_down, 3),
        "min_pn_m": round(min(pn_heads), 2) if pn_heads else 0.0,
        "elev_min_m": round(min(elev_list), 3) if elev_list else 0.0,
        "elev_max_m": round(max(elev_list), 3) if elev_list else 0.0,
        "has_intermediate_crest": bool(has_crest),
        "has_lateral_takeoff": bool(has_lateral_takeoff),
        "has_intermediate_prv": bool(has_intermediate_prv),
    }


def extract_valve_well_segments(
    model: Dict[str, Any],
    hyd_res: Dict[str, Any],
    wh_params: Optional[Dict[str, float]] = None,
    terrain_bundle: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """沿树状拓扑将全网自动切分为全部相邻“上游阀门井 → 下游阀门井”最小水锤段。

    每段路径中间不含其他阀门井，仅含普通 JS-/排气/排泥中间节点与串联管段。
    """
    topo = _build_topology_cache(model)
    nodes = model["nodes"]
    children = topo["children"]
    profile_map = _extract_pipe_profile_map(terrain_bundle)

    segments: List[Dict[str, Any]] = []

    def _dfs(u: int, last_vw: Optional[int], path_nodes: List[int], path_pis: List[int]) -> None:
        if is_valve_well(nodes[u]):
            if last_vw is not None and path_pis:
                segments.append(
                    _build_valve_segment_record(
                        model,
                        hyd_res,
                        up_idx=last_vw,
                        down_idx=u,
                        node_idxs=list(path_nodes),
                        pipe_pis=list(path_pis),
                        wh_params=wh_params,
                        profile_map=profile_map,
                    )
                )
            cur_vw: Optional[int] = u
            cur_nodes = [u]
            cur_pis: List[int] = []
        else:
            cur_vw = last_vw
            cur_nodes = path_nodes
            cur_pis = path_pis

        for v, pi, _ in children[u]:
            if cur_vw is not None:
                _dfs(v, cur_vw, cur_nodes + [v], cur_pis + [pi])
            else:
                _dfs(v, None, [], [])

    root_idx = topo["root_idx"]
    _dfs(root_idx, None, [root_idx] if is_valve_well(nodes[root_idx]) else [], [])
    return segments


def extract_custom_valve_segment(
    model: Dict[str, Any],
    hyd_res: Dict[str, Any],
    up_valve_idx: Any,
    down_valve_idx: Any,
    wh_params: Optional[Dict[str, float]] = None,
    terrain_bundle: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """提取任意“上游阀门井 → 下游阀门井”水锤段（支持跨中间多个开启阀门井组合长段）。

    严格校验：
    1) 起终节点必须均为阀门井，否则抛出清晰中文 ValueError；
    2) up_valve_idx 必须为 down_valve_idx 的严格拓扑上游祖先节点。
    """
    topo = _build_topology_cache(model)
    nodes = model["nodes"]
    u_idx = _resolve_node_idx(up_valve_idx, topo["nn_to_idx"], topo["n_nodes"])
    d_idx = _resolve_node_idx(down_valve_idx, topo["nn_to_idx"], topo["n_nodes"])

    if not is_valve_well(nodes[u_idx]):
        raise ValueError(
            f"仅阀门井节点支持阀门启闭水锤分析，节点 {nodes[u_idx]['node_number']}（{nodes[u_idx].get('well_type', '普通节点')}）不是阀门井。"
        )
    if not is_valve_well(nodes[d_idx]):
        raise ValueError(
            f"仅阀门井节点支持阀门启闭水锤分析，节点 {nodes[d_idx]['node_number']}（{nodes[d_idx].get('well_type', '普通节点')}）不是阀门井。"
        )
    if u_idx == d_idx:
        raise ValueError(f"上游阀门井与下游阀门井不能为同一节点（{nodes[u_idx]['node_number']}）。")

    # 沿 parent_edge 从下游阀门井向根回溯，验证严格拓扑祖先关系
    parent_edge = topo["parent_edge"]
    rev_nodes: List[int] = [d_idx]
    rev_pis: List[int] = []
    cur = d_idx
    found = False
    while parent_edge.get(cur) is not None:
        par, pi, _ = parent_edge[cur]  # type: ignore[misc]
        rev_pis.append(pi)
        rev_nodes.append(par)
        if par == u_idx:
            found = True
            break
        cur = par

    if not found:
        raise ValueError(
            f"上游阀门井 {nodes[u_idx]['node_number']} 不是下游阀门井 {nodes[d_idx]['node_number']} 的拓扑上游祖先节点，无法构成连续水锤计算路径。"
        )

    rev_nodes.reverse()
    rev_pis.reverse()
    profile_map = _extract_pipe_profile_map(terrain_bundle)
    return _build_valve_segment_record(
        model,
        hyd_res,
        up_idx=u_idx,
        down_idx=d_idx,
        node_idxs=rev_nodes,
        pipe_pis=rev_pis,
        wh_params=wh_params,
        profile_map=profile_map,
    )


# =============================================================================
# 6. GB/T 50265-2022《泵站设计标准》规范自动校核器
# =============================================================================
def evaluate_gb50265_compliance(
    *,
    station_m: Sequence[float],
    fh_max: Sequence[float],
    fh_min: Sequence[float],
    pn_m: Sequence[float],
    pipe_elev_m: Sequence[float],
    steady_fh_up_m: float,
    steady_fh_down_m: float,
    steady_fh: Optional[Sequence[float]] = None,
    rated_pressure_m: Optional[float] = None,
    max_vapor_vol_m3: float = 0.0,
    hammer_type: str = "indirect",
    operation: str = "close",
    air_valve_enabled: bool = False,
    relief_valve_enabled: bool = False,
    closure_mode: str = "linear",
    pump_params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """依据 GB/T 50265-2022 第 8.3.8 条、第 10.4.1～10.4.4 条执行水锤过渡过程规范校核。

    区分两种工程校核模式：
    1. 泵站压力输水模式（显式指定 rated_pressure_m）：全段最高自由水头 <= 1.5×P_rated（优选 1.3×P_rated）；
    2. 重力自流 / 普通阀间管段模式（未指定 rated_pressure_m）：按沿程各断面自身稳态工作压力的相对升压比
       local_ratio[j] = fh_max[j] / max(steady_fh[j], 1.0) 校核 max_local_ratio <= 1.50（优选 <= 1.30），
       不再拿上游低压点去卡下游低点地形静压；同时严格叠加 PN 红线、-4.0m 负压红线与零水柱断裂红线。
    """
    st_arr = np.asarray(station_m, dtype=np.float64)
    fh_max_arr = np.asarray(fh_max, dtype=np.float64)
    fh_min_arr = np.asarray(fh_min, dtype=np.float64)
    pn_arr = np.asarray(pn_m, dtype=np.float64)
    elev_arr = np.asarray(pipe_elev_m, dtype=np.float64)

    if len(st_arr) == 0:
        raise ValueError("规范校核输入空间包络数组不能为空。")

    max_idx = int(np.argmax(fh_max_arr))
    min_idx = int(np.argmin(fh_min_arr))
    global_max_fh = float(fh_max_arr[max_idx])
    global_min_fh = float(fh_min_arr[min_idx])
    max_fh_sta = float(st_arr[max_idx])
    min_fh_sta = float(st_arr[min_idx])

    lim_ratio_15 = GB50265_THRESHOLDS["max_rated_ratio"]
    lim_ratio_13 = GB50265_THRESHOLDS["preferred_rated_ratio"]

    # 校核 1：GB/T 50265-2022 第 10.4.2(3) 条 — 区分“泵站额定工作压力模式”与“重力/阀间各断面相对升压比模式”
    if rated_pressure_m is not None and float(rated_pressure_m) > 0.0:
        p_rated = float(rated_pressure_m)
        p_rated_source = "用户指定水泵额定压力"
        lim_15 = lim_ratio_15 * p_rated
        lim_13 = lim_ratio_13 * p_rated
        ratio_rated = global_max_fh / p_rated if p_rated > 1e-9 else 0.0
        chk1_pass = global_max_fh <= lim_15 + 1e-6
        chk1_warn = chk1_pass and (global_max_fh > lim_13 + 1e-6)
        chk1_status = "不满足" if not chk1_pass else ("预警(超出1.3倍优选)" if chk1_warn else "满足")
        chk1_entry: Dict[str, Any] = {
            "id": "max_pressure_rated_ratio",
            "clause": "GB/T 50265-2022 第 10.4.2(3) 条",
            "name": "最高水锤压力倍数校核",
            "mode": "pump_rated_pressure",
            "measured_value": round(global_max_fh, 3),
            "measured_unit": "m",
            "measured_ratio": round(ratio_rated, 3),
            "measured_desc": f"最高自由水头 {global_max_fh:.2f} m（{ratio_rated:.2f}×P_rated）",
            "limit_value": round(lim_15, 3),
            "preferred_limit_value": round(lim_13, 3),
            "limit_ratio": lim_ratio_15,
            "preferred_limit_ratio": lim_ratio_13,
            "limit_desc": f"≤ 1.5×P_rated ({lim_15:.2f} m)，优选 ≤ 1.3×P_rated ({lim_13:.2f} m)",
            "worst_station_m": round(max_fh_sta, 2),
            "passed": chk1_pass,
            "warning": chk1_warn,
            "status": chk1_status,
        }
    else:
        if steady_fh is not None and len(steady_fh) == len(st_arr):
            steady_fh_arr = np.asarray(steady_fh, dtype=np.float64)
        else:
            steady_fh_arr = np.linspace(float(steady_fh_up_m), float(steady_fh_down_m), len(st_arr), dtype=np.float64)
        max_steady_fh_m = float(np.max(steady_fh_arr))
        p_rated = max_steady_fh_m
        p_rated_source = "各断面自身稳态工作压力(重力/阀间模式)"

        local_base_arr = np.maximum(steady_fh_arr, 1.0)
        local_ratio_arr = fh_max_arr / local_base_arr
        worst_ratio_idx = int(np.argmax(local_ratio_arr))
        max_local_ratio = float(local_ratio_arr[worst_ratio_idx])
        worst_ratio_sta = float(st_arr[worst_ratio_idx])
        worst_ratio_fh_max = float(fh_max_arr[worst_ratio_idx])
        worst_ratio_steady = float(steady_fh_arr[worst_ratio_idx])
        worst_ratio_base = float(local_base_arr[worst_ratio_idx])
        lim_15_local = lim_ratio_15 * worst_ratio_base
        lim_13_local = lim_ratio_13 * worst_ratio_base

        chk1_pass = max_local_ratio <= lim_ratio_15 + 1e-6
        chk1_warn = chk1_pass and (max_local_ratio > lim_ratio_13 + 1e-6)
        chk1_status = "不满足" if not chk1_pass else ("预警(超出1.3倍优选)" if chk1_warn else "满足")
        chk1_entry = {
            "id": "max_pressure_rated_ratio",
            "clause": "GB/T 50265-2022 第 10.4.2(3) 条",
            "name": "最高水锤压力倍数校核",
            "mode": "local_steady_ratio",
            "measured_value": round(worst_ratio_fh_max, 3),
            "measured_unit": "m",
            "measured_ratio": round(max_local_ratio, 3),
            "measured_desc": f"最高局部压升比 {max_local_ratio:.2f}×（相对各断面自身稳态压）",
            "limit_value": round(lim_15_local, 3),
            "preferred_limit_value": round(lim_13_local, 3),
            "limit_ratio": lim_ratio_15,
            "preferred_limit_ratio": lim_ratio_13,
            "limit_desc": f"最高局部压升比 {max_local_ratio:.2f}×（相对各断面自身稳态压），要求 ≤ 1.50×（优选 ≤ 1.30×）",
            "worst_station_m": round(worst_ratio_sta, 2),
            "worst_steady_fh_m": round(worst_ratio_steady, 3),
            "passed": chk1_pass,
            "warning": chk1_warn,
            "status": chk1_status,
        }

    # 校核 2：管材承压双控（GB/T 13663.2 & GB/T 50265-2022 第 10.4.2 条）
    pn_safe = np.maximum(pn_arr, 1e-6)
    pn_util_arr = fh_max_arr / pn_safe * 100.0
    worst_pn_idx = int(np.argmax(pn_util_arr))
    worst_pn_util = float(pn_util_arr[worst_pn_idx])
    worst_pn_fh = float(fh_max_arr[worst_pn_idx])
    worst_pn_lim = float(pn_arr[worst_pn_idx])
    worst_pn_sta = float(st_arr[worst_pn_idx])
    chk2_pass = bool(np.all(fh_max_arr <= pn_arr + 1e-6))
    chk2_warn = chk2_pass and (worst_pn_util >= GB50265_THRESHOLDS["pn_warn_ratio"] * 100.0)
    chk2_status = "不满足" if not chk2_pass else ("预警(逼近PN)" if chk2_warn else "满足")

    # 校核 3：GB/T 50265-2022 第 10.4.2(4) 条 — 最低自由水头 >= -4.0 m & -2.0 m 负压预警
    neg_lim = GB50265_THRESHOLDS["min_free_head_m"]
    neg_warn_lim = GB50265_THRESHOLDS["vacuum_warn_head_m"]
    chk3_pass = global_min_fh >= neg_lim - 1e-6
    chk3_warn = chk3_pass and (global_min_fh < neg_warn_lim - 1e-6)
    chk3_status = "不满足" if not chk3_pass else ("预警(低于-2.0m宜设空气阀)" if chk3_warn else "满足")

    # 校核 4：水柱断裂校核（第 10.4.2 条文说明 — 沿程海拔修正汽化水头）
    vap_arr = np.array([compute_vapor_head_m(float(z)) for z in elev_arr], dtype=np.float64)
    vap_margin_arr = fh_min_arr - vap_arr
    worst_vap_idx = int(np.argmin(vap_margin_arr))
    worst_vap_margin = float(vap_margin_arr[worst_vap_idx])
    worst_vap_fh = float(fh_min_arr[worst_vap_idx])
    worst_vap_lim = float(vap_arr[worst_vap_idx])
    worst_vap_elev = float(elev_arr[worst_vap_idx])
    worst_vap_sta = float(st_arr[worst_vap_idx])
    col_sep = (worst_vap_margin <= 0.05) or (float(max_vapor_vol_m3) > 1e-9)
    chk4_pass = not col_sep
    chk4_status = "不满足(发生水柱断裂)" if not chk4_pass else "满足"

    checks: List[Dict[str, Any]] = [
        chk1_entry,
        {
            "id": "pipe_pn_dual_control",
            "clause": "GB/T 13663.2 & GB/T 50265-2022 第 10.4.2 条",
            "name": "沿程管材公称压力 PN 双控",
            "measured_value": round(worst_pn_fh, 3),
            "measured_unit": "m",
            "pn_utilization_pct": round(worst_pn_util, 2),
            "limit_value": round(worst_pn_lim, 2),
            "limit_desc": f"沿程任意点 ≤ 该段 PN ({worst_pn_lim:.0f} m)",
            "worst_station_m": round(worst_pn_sta, 2),
            "passed": chk2_pass,
            "warning": chk2_warn,
            "status": chk2_status,
        },
        {
            "id": "min_pressure_negative_head",
            "clause": "GB/T 50265-2022 第 10.4.2(4) 条",
            "name": "沿程最低自由水头与负压预警",
            "measured_value": round(global_min_fh, 3),
            "measured_unit": "m",
            "limit_value": neg_lim,
            "warn_threshold_value": neg_warn_lim,
            "limit_desc": "最低自由水头不宜低于 -4.0 m（达 -2.0 m 宜装设真空破坏阀或复合式空气阀）",
            "worst_station_m": round(min_fh_sta, 2),
            "passed": chk3_pass,
            "warning": chk3_warn,
            "status": chk3_status,
        },
        {
            "id": "water_column_separation",
            "clause": "GB/T 50265-2022 第 10.4.2 条文说明",
            "name": "水柱断裂校核（海拔修正汽化水头）",
            "measured_value": round(worst_vap_fh, 3),
            "measured_unit": "m",
            "limit_value": round(worst_vap_lim, 3),
            "margin_to_vapor_m": round(worst_vap_margin, 3),
            "worst_elev_m": round(worst_vap_elev, 2),
            "max_vapor_vol_m3": round(float(max_vapor_vol_m3), 6),
            "limit_desc": f"任何部位不应出现水柱断裂（最不利海拔 {worst_vap_elev:.1f} m 处汽化水头 {worst_vap_lim:.2f} m）",
            "worst_station_m": round(worst_vap_sta, 2),
            "passed": chk4_pass,
            "warning": False,
            "status": chk4_status,
        },
    ]

    # 预留泵站机组反转判据字段（若用户输入泵站工况参数时纳入校核表）
    pump_reverse_check: Optional[Dict[str, Any]] = None
    if isinstance(pump_params, dict) and pump_params.get("max_reverse_speed_ratio") is not None:
        rev_ratio = float(pump_params["max_reverse_speed_ratio"])
        allowed_ratio = float(pump_params.get("allowed_reverse_speed_ratio", 1.2))
        rev_dur_s = float(pump_params.get("reverse_duration_s", 0.0))
        allowed_dur_s = float(pump_params.get("allowed_reverse_duration_s", 120.0))
        p_pass = (rev_ratio <= allowed_ratio + 1e-6) and (rev_dur_s <= allowed_dur_s + 1e-6)
        pump_reverse_check = {
            "id": "pump_reverse_speed",
            "clause": "GB/T 50265-2022 第 10.4.2(1)(2) 条",
            "name": "泵站机组反转转速与历时校核",
            "measured_value": round(rev_ratio, 3),
            "measured_unit": "×额定转速",
            "limit_value": round(allowed_ratio, 3),
            "reverse_duration_s": round(rev_dur_s, 2),
            "allowed_duration_s": round(allowed_dur_s, 2),
            "limit_desc": f"最大反转转速 ≤ {allowed_ratio:g} 倍额定转速，持续时间 ≤ {allowed_dur_s:g} s",
            "passed": p_pass,
            "warning": False,
            "status": "满足" if p_pass else "不满足",
        }
        checks.append(pump_reverse_check)

    any_fail = any(not c["passed"] for c in checks)
    any_warn = any(c["warning"] for c in checks)

    if any_fail:
        overall_passed = False
        risk_level = "不满足规范"
    elif any_warn:
        overall_passed = True
        risk_level = "预警(需防护)"
    else:
        overall_passed = True
        risk_level = "满足规范"

    # 生成针对性中文工程诊断与防护建议（引用 10.4.2 / 10.4.3 / 10.4.4）
    recs: List[str] = []
    if not chk1_pass or not chk2_pass:
        if operation == "close" and hammer_type == "direct":
            recs.append("当前为直接水锤（关阀历时 Ts ≤ 相长 Tr），建议依据 GB/T 50265-2022 第 10.4.4 条延长关阀历时至 Ts > 2~4 Tr，并改用两阶段缓闭阀（先快关至剩余开度 25%~35%，再慢关至全关）。")
        elif operation == "close" and closure_mode != "two_stage":
            recs.append("建议依据 GB/T 50265-2022 第 10.4.4 条采用两阶段缓闭工作阀（先快关至 65°~75° 后慢关），可显著削减尾段关阀升压峰值。")
        if not relief_valve_enabled:
            recs.append("建议依据 GB/T 50265-2022 第 10.4.2 条在操作阀门井上游侧增设水锤泄压阀，或校核提高超压管段 PE 承压等级（如 SDR17 升级为 SDR11）。")
    elif chk1_warn or chk2_warn:
        if chk1_entry.get("mode") == "local_steady_ratio":
            recs.append("最高水锤压力虽未突破规范红线，但局部压升比已超出 1.30× 优选值或逼近 85% PN；建议适当延长启闭历时或采用两阶段缓闭预留安全裕度。")
        else:
            recs.append("最高水锤压力虽未突破规范红线，但已超出 1.3×P_rated 优选值或逼近 85% PN；建议适当延长启闭历时或采用两阶段缓闭预留安全裕度。")

    if not chk4_pass:
        recs.append(f"桩号 {worst_vap_sta:.1f} m（高程 {worst_vap_elev:.1f} m）处发生水柱断裂风险（最低水头 {worst_vap_fh:.2f} m 触及海拔修正汽化水头 {worst_vap_lim:.2f} m），必须依据 GB/T 50265-2022 第 10.4.3 条在该凸峰/局部高点增设复合式空气阀或真空破坏阀。")
    elif not chk3_pass:
        recs.append(f"桩号 {min_fh_sta:.1f} m 处最低自由水头 {global_min_fh:.2f} m 低于 -4.0 m 规范红线，建议依据第 10.4.2(4) & 10.4.3 条装设复合式空气阀/真空破坏阀并减缓阀门操作速度。")
    elif chk3_warn:
        recs.append(f"桩号 {min_fh_sta:.1f} m 处最低自由水头 {global_min_fh:.2f} m 低于 -2.0 m 预警线，按第 10.4.2 条文说明宜装设真空破坏阀或复合式空气阀防止进气不畅或负压吸扁。")

    if not recs:
        recs.append("各项正压、负压、管材 PN 与水柱断裂指标均满足 GB/T 50265-2022 要求，当前阀门启闭规律安全可行。")

    if risk_level == "不满足规范":
        failed_names = "、".join(c["name"] for c in checks if not c["passed"])
        summary_zh = f"不满足 GB/T 50265-2022 规范要求（未通过项：{failed_names}），需采取水锤防护措施。"
    elif risk_level == "预警(需防护)":
        warn_names = "、".join(c["name"] for c in checks if c["warning"])
        summary_zh = f"满足 GB/T 50265-2022 底线要求，但存在预警项（{warn_names}），建议增设防护或优化启闭曲线。"
    else:
        summary_zh = "全部指标均满足 GB/T 50265-2022《泵站设计标准》第 8.3.8 与 10.4.1～10.4.4 条要求。"

    return {
        "standard": "GB/T 50265-2022",
        "overall_passed": overall_passed,
        "risk_level": risk_level,
        "rated_pressure_m": round(p_rated, 3),
        "rated_pressure_source": p_rated_source,
        "checks": checks,
        "pump_reverse_check": pump_reverse_check,
        "summary_zh": summary_zh,
        "recommendations_zh": recs,
    }


# =============================================================================
# 7. 高速 1D 特征线法（MOC）水锤瞬变求解器（多管段串联 + 防护设施 + 合规校核）
# =============================================================================
def _discretize_series_pipes(
    pipe_lengths: Sequence[float],
    pipe_wave_speeds: Sequence[float],
    target_cells_min: int = 40,
    target_cells_max: int = 160,
    hard_cells_max: int = 320,
    max_adj_tol: float = 0.03,
) -> Tuple[float, List[int], List[float], float]:
    """为串联多管段选择最优全局时间步长 dt 与各段子格数 N_k (>=2)，控制 Cr=1 波速微调误差 < 3%。"""
    m = len(pipe_lengths)
    taus = [float(L) / max(float(a), 1e-6) for L, a in zip(pipe_lengths, pipe_wave_speeds)]
    t_one = sum(taus)
    if t_one <= 1e-12:
        raise ValueError("水锤计算段总波传播时间无效（管长为 0）。")

    # 单管段精确离散：波速微调误差严格为 0.0%
    if m == 1:
        if target_cells_min < 24:
            n0 = max(4, min(60, int(target_cells_max)))
        else:
            n0 = 60 if t_one >= 0.05 else max(24, target_cells_min)
        dt = t_one / n0
        return dt, [n0], [float(pipe_wave_speeds[0])], 0.0

    min_cells = max(target_cells_min, 2 * m)
    max_cells = max(target_cells_max, 2 * m + 20)
    hard_max = max(hard_cells_max, 3 * m + 40)

    # 构造候选 dt 集合（精细覆盖目标总格数区间 + 各管段整数分频点）
    cand_dts: List[float] = []
    for n_tot in range(min_cells, max_cells + 1):
        cand_dts.append(t_one / n_tot)
    for n_tot in range(max_cells + 2, hard_max + 1, 2):
        cand_dts.append(t_one / n_tot)
    for tau_k in taus:
        for nk in range(2, 25):
            dt_c = tau_k / nk
            est_tot = t_one / dt_c
            if min_cells * 0.6 <= est_tot <= hard_max * 1.15:
                cand_dts.append(dt_c)

    best_pref: Optional[Tuple[float, int, float, List[int]]] = None  # 在 <= max_cells 且 err <= tol 内优选
    best_any: Optional[Tuple[float, int, float, List[int]]] = None   # 全局兜底

    seen_n: set[Tuple[int, ...]] = set()
    for dt_c in cand_dts:
        if dt_c <= 1e-9:
            continue
        n_vec = [max(2, int(round(tk / dt_c))) for tk in taus]
        n_key = tuple(n_vec)
        if n_key in seen_n:
            continue
        seen_n.add(n_key)
        n_tot = sum(n_vec)
        if n_tot > hard_max:
            continue

        # 固定 N_vec 时的全局 minimax 最优 dt* = (min(tau_k/N_k) + max(tau_k/N_k)) / 2
        ratios = [tk / nk for tk, nk in zip(taus, n_vec)]
        u_min = min(ratios)
        u_max = max(ratios)
        dt_opt = 0.5 * (u_min + u_max)
        max_err = (u_max - u_min) / (u_max + u_min) if (u_max + u_min) > 1e-15 else 0.0

        # 目标：优先满足 max_err <= max_adj_tol 且 n_tot 在 [min_cells, max_cells] 内
        if max_err <= max_adj_tol and min_cells <= n_tot <= max_cells:
            # 同样误差达标时，偏好格数靠近 80 且误差小
            score = max_err * 20.0 + abs(n_tot - 80) / 800.0
            if best_pref is None or score < best_pref[0]:
                best_pref = (score, n_tot, dt_opt, n_vec)

        score_any = max_err + (0.0 if n_tot <= max_cells else 0.002 * (n_tot - max_cells) / max_cells)
        if best_any is None or score_any < best_any[0]:
            best_any = (score_any, n_tot, dt_opt, n_vec)

    chosen = best_pref if best_pref is not None else best_any
    if chosen is None:
        # 极端长度比兜底
        n_vec = [max(2, int(round(tk / (t_one / max_cells)))) for tk in taus]
        ratios = [tk / nk for tk, nk in zip(taus, n_vec)]
        dt_opt = 0.5 * (min(ratios) + max(ratios))
    else:
        _, _, dt_opt, n_vec = chosen

    a_adj = [float(L) / (nk * dt_opt) for L, nk in zip(pipe_lengths, n_vec)]
    max_adj_pct = max(
        abs(ap - a0) / max(a0, 1e-9) * 100.0 for ap, a0 in zip(a_adj, pipe_wave_speeds)
    )
    return dt_opt, n_vec, a_adj, max_adj_pct


def _valve_tau_at(
    t: float,
    action_time_s: float,
    operation: str,
    closure_mode: str,
    stage1_time_ratio: float,
    stage1_tau: float,
) -> float:
    """计算 t 时刻阀门无量纲开度 tau(t) ∈ [0, 1]。"""
    ts = max(0.0, float(action_time_s))
    r1 = max(0.05, min(0.95, float(stage1_time_ratio)))
    tau1 = max(0.02, min(0.98, float(stage1_tau)))

    if operation == "close":
        if ts <= 1e-9:
            return 1.0 if t <= 1e-12 else 0.0
        if t <= 0.0:
            return 1.0
        if t >= ts:
            return 0.0
        if closure_mode == "two_stage":
            # GB/T 50265-2022 第 10.4.4 条：先快关至 tau1 (如 0.30)，再慢关至 0.0
            t1 = r1 * ts
            if t <= t1:
                return 1.0 - (1.0 - tau1) * (t / t1)
            return tau1 * (1.0 - (t - t1) / (ts - t1))
        return 1.0 - t / ts

    # operation == "open"
    if ts <= 1e-9:
        return 0.0 if t <= 1e-12 else 1.0
    if t <= 0.0:
        return 0.0
    if t >= ts:
        return 1.0
    if closure_mode == "two_stage":
        # 开阀缓开防负压：先用 (1 - r1)*Ts 慢开 0 -> tau1，再用 r1*Ts 快开 tau1 -> 1.0
        t_slow = (1.0 - r1) * ts
        if t <= t_slow:
            return tau1 * (t / t_slow)
        return tau1 + (1.0 - tau1) * ((t - t_slow) / (ts - t_slow))
    return t / ts


def _solve_valve_orifice(cp: float, bp: float, kv: float, h_down_bc: float) -> Tuple[float, float]:
    """解析求解下游阀口非线性方程与 C+ 特征线联立解 (H_P, Q_P)。"""
    if kv <= 1e-10:
        return cp, 0.0
    delta = cp - h_down_bc
    kv2 = kv * kv
    b_coef = bp * kv2
    if delta >= 0.0:
        disc = math.sqrt(b_coef * b_coef + 4.0 * kv2 * delta)
        denom = b_coef + disc
        qp = (2.0 * kv2 * delta / denom) if denom > 1e-30 else 0.0
        return cp - bp * qp, qp
    # 倒流（H_P < H_down_bc）
    ad = -delta
    disc = math.sqrt(b_coef * b_coef + 4.0 * kv2 * ad)
    denom = b_coef + disc
    qr = (2.0 * kv2 * ad / denom) if denom > 1e-30 else 0.0
    qp = -qr
    return cp - bp * qp, qp


def _solve_valve_with_relief(
    cp: float,
    bp: float,
    kv: float,
    h_down_bc: float,
    h_set: float,
    c_relief: float,
) -> Tuple[float, float, float]:
    """求解下游操作阀 + 水锤泄压阀并联边界，返回 (H_P, Q_total, Q_relief)。"""
    hp0, qv0 = _solve_valve_orifice(cp, bp, kv, h_down_bc)
    if hp0 <= h_set or c_relief <= 1e-10:
        return hp0, qv0, 0.0

    # 操作阀全关时直接解析求一元二次方程
    if kv <= 1e-10:
        delta_r = max(0.0, cp - h_set)
        cr2 = c_relief * c_relief
        b_coef = bp * cr2
        disc = math.sqrt(b_coef * b_coef + 4.0 * cr2 * delta_r)
        denom = b_coef + disc
        qr = (2.0 * cr2 * delta_r / denom) if denom > 1e-30 else 0.0
        hp = cp - bp * qr
        return hp, qr, qr

    # 操作阀半开 + 泄压阀开启：单调函数 f(H) = H + B_p*(Q_v(H) + C_r*sqrt(H-H_set)) - C_p = 0
    lo = h_set
    hi = hp0
    for _ in range(36):
        mid = 0.5 * (lo + hi)
        dv = mid - h_down_bc
        qv = kv * math.sqrt(dv) if dv >= 0.0 else -kv * math.sqrt(-dv)
        qr = c_relief * math.sqrt(max(0.0, mid - h_set))
        val = mid + bp * (qv + qr) - cp
        if abs(val) <= 1e-10 or (hi - lo) <= 1e-10:
            lo = hi = mid
            break
        if val < 0.0:
            lo = mid
        else:
            hi = mid
    hp = 0.5 * (lo + hi)
    dv = hp - h_down_bc
    qv = kv * math.sqrt(dv) if dv >= 0.0 else -kv * math.sqrt(-dv)
    qr = c_relief * math.sqrt(max(0.0, hp - h_set))
    return hp, qv + qr, qr


def _select_downsample_indices(
    n_steps: int,
    max_points: int,
    must_include: Sequence[int],
) -> List[int]:
    """等步长降采样并强制保留关键极值/拐点时刻索引。"""
    total = n_steps + 1
    if total <= max_points or max_points <= 2:
        return list(range(total))
    stride = max(1, total // max_points)
    idxs = set(range(0, total, stride))
    idxs.add(0)
    idxs.add(n_steps)
    for mi in must_include:
        if 0 <= mi <= n_steps:
            idxs.add(int(mi))
    return sorted(idxs)


def _coalesce_hydraulic_reaches(pipes_spec: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """将相邻水力阻抗完全一致的纯转弯串联管段合并为连续水力管段（物理 100% 等价），
    同时完整拼接保留所有中间转弯节点与沿程地形凸峰高程剖面，消除短转弯碎段引起的波速微调误差与冗余网格。
    """
    if len(pipes_spec) <= 1:
        if not pipes_spec:
            return []
        p0 = dict(pipes_spec[0])
        p0["sub_pipes"] = [{
            "pi": int(p0["pi"]),
            "u_idx": int(p0["u_idx"]),
            "v_idx": int(p0["v_idx"]),
            "pn_head_m": float(p0["pn_head_m"]),
            "start_sta": 0.0,
            "end_sta": float(p0["length_m"]),
        }]
        return [p0]

    def _can_merge(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
        if abs(float(a["di_mm"]) - float(b["di_mm"])) > 1e-6:
            return False
        if abs(float(a["wave_speed_ms"]) - float(b["wave_speed_ms"])) > 1e-4:
            return False
        if abs(float(a["pn_head_m"]) - float(b["pn_head_m"])) > 1e-4:
            return False
        if abs(float(a["steady_q_ls"]) - float(b["steady_q_ls"])) > 1e-6:
            return False
        # 存在中间减压跌水时不合并
        if abs(float(a["steady_hgl_v_m"]) - float(b["steady_hgl_u_m"])) > 1e-6:
            return False
        # 校核单位长度水损坡降一致
        la, lb = float(a["length_m"]), float(b["length_m"])
        hwa, hwb = a.get("steady_hw_m"), b.get("steady_hw_m")
        if (hwa is None) != (hwb is None):
            return False
        if hwa is not None and hwb is not None and la > 1e-9 and lb > 1e-9:
            sa = float(hwa) / la
            sb = float(hwb) / lb
            if abs(sa - sb) > max(1e-5, 1e-3 * max(abs(sa), abs(sb))):
                return False
        elif hwa is None:
            fa = float(a.get("darcy_f_equiv") or 0.015)
            fb = float(b.get("darcy_f_equiv") or 0.015)
            if abs(fa - fb) > 1e-5:
                return False
        return True

    groups: List[List[Dict[str, Any]]] = [[pipes_spec[0]]]
    for pk in pipes_spec[1:]:
        if _can_merge(groups[-1][-1], pk):
            groups[-1].append(pk)
        else:
            groups.append([pk])

    reaches: List[Dict[str, Any]] = []
    global_sta = 0.0
    for grp in groups:
        L_tot = sum(float(p["length_m"]) for p in grp)
        L_safe = max(L_tot, 1e-9)
        sub_pipes: List[Dict[str, Any]] = []
        merged_prof: List[Dict[str, Any]] = []
        local_x = 0.0

        end_max_pz = max(float(grp[0]["u_pipe_elev_m"]), float(grp[-1]["v_pipe_elev_m"]))

        for idx_p, p in enumerate(grp):
            lp = float(p["length_m"])
            sub_pipes.append({
                "pi": int(p["pi"]),
                "u_idx": int(p["u_idx"]),
                "v_idx": int(p["v_idx"]),
                "pn_head_m": float(p["pn_head_m"]),
                "start_sta": global_sta + local_x,
                "end_sta": global_sta + local_x + lp,
            })

            prof = p.get("elev_profile") or []
            if len(prof) >= 2:
                for idx_s, s in enumerate(prof):
                    if idx_p > 0 and idx_s == 0:
                        continue
                    fr_g = (local_x + float(s["frac"]) * lp) / L_safe
                    pz_s = float(s["pipe_z_m"])
                    gz_s = float(s.get("ground_z_m", pz_s + 1.0))
                    is_c = bool(s.get("is_crest", False)) or (0.0 < fr_g < 1.0 and pz_s > end_max_pz + 0.5)
                    merged_prof.append({
                        "frac": fr_g,
                        "pipe_z_m": pz_s,
                        "ground_z_m": gz_s,
                        "is_crest": is_c,
                    })
            else:
                if idx_p == 0:
                    merged_prof.append({
                        "frac": 0.0,
                        "pipe_z_m": float(p["u_pipe_elev_m"]),
                        "ground_z_m": float(p["u_ground_elev_m"]),
                        "is_crest": False,
                    })
                fr_end = (local_x + lp) / L_safe
                pz_v = float(p["v_pipe_elev_m"])
                gz_v = float(p["v_ground_elev_m"])
                merged_prof.append({
                    "frac": fr_end,
                    "pipe_z_m": pz_v,
                    "ground_z_m": gz_v,
                    "is_crest": (idx_p < len(grp) - 1) and (pz_v > end_max_pz + 0.5),
                })

            local_x += lp

        all_hw = [p.get("steady_hw_m") for p in grp]
        merged_hw = sum(float(x) for x in all_hw) if all(x is not None for x in all_hw) else None

        reaches.append({
            "pi": int(grp[0]["pi"]),
            "u_idx": int(grp[0]["u_idx"]),
            "v_idx": int(grp[-1]["v_idx"]),
            "length_m": L_tot,
            "di_mm": float(grp[0]["di_mm"]),
            "pn_head_m": float(grp[0]["pn_head_m"]),
            "wave_speed_ms": float(grp[0]["wave_speed_ms"]),
            "steady_q_ls": float(grp[0]["steady_q_ls"]),
            "steady_vel_ms": float(grp[0]["steady_vel_ms"]),
            "steady_hw_m": merged_hw,
            "darcy_f_equiv": grp[0].get("darcy_f_equiv"),
            "steady_hgl_u_m": float(grp[0]["steady_hgl_u_m"]),
            "steady_hgl_v_m": float(grp[-1]["steady_hgl_v_m"]),
            "u_pipe_elev_m": float(grp[0]["u_pipe_elev_m"]),
            "v_pipe_elev_m": float(grp[-1]["v_pipe_elev_m"]),
            "u_ground_elev_m": float(grp[0]["u_ground_elev_m"]),
            "v_ground_elev_m": float(grp[-1]["v_ground_elev_m"]),
            "elev_profile": merged_prof,
            "sub_pipes": sub_pipes,
        })
        global_sta += L_tot

    return reaches


class MOCWaterHammerSolver(WaterHammerTransientSolver):
    """基于 NumPy 向量化的 1D 多管段串联特征线法（MOC）水锤瞬变求解器。

    完整支持：
    - 多管段串联变径/变壁厚阻抗反射（B_k != B_{k+1}）与沿程支管侧向出流平衡；
    - 沿程真实地形折点高程映射（防遗漏管中凸峰负压）；
    - 关闭/开启阀门、线性与 GB/T 50265-2022 第 10.4.4 条两阶段缓闭；
    - 离散蒸汽空腔模型（DVCM）水柱断裂识别、复合式空气阀/真空破坏阀、水锤泄压阀防护；
    - GB/T 50265-2022 规范全项校核与一键无防护/有防护对比。
    """

    name: str = "moc_1d_numpy"
    version: str = "1.0.0"

    def _run_moc_core(
        self,
        *,
        pipes_spec: List[Dict[str, Any]],
        nodes_spec: List[Dict[str, Any]],
        g: float,
        operation: str,
        action_time_s: float,
        closure_mode: str,
        stage1_time_ratio: float,
        stage1_tau: float,
        sim_duration_s: Optional[float],
        down_backpressure_hgl_m: Optional[float],
        valve_headloss_m: Optional[float],
        air_valve_enabled: bool,
        air_valve_set_fh_m: float,
        relief_valve_enabled: bool,
        relief_set_fh_m: Optional[float],
        rated_pressure_m: Optional[float],
        pump_params: Optional[Dict[str, Any]],
        max_series_points: int,
    ) -> Dict[str, Any]:
        """核心 NumPy 向量化 1D MOC 求解内核（服务 solve() 与 solve_segment() 双入口）。"""
        t_wall0 = time.perf_counter()

        if operation not in ("close", "open"):
            raise ValueError(f"不支持的阀门操作类型 operation='{operation}'，仅支持 'close'（关闭）或 'open'（开启）。")
        if closure_mode not in ("linear", "two_stage"):
            raise ValueError(f"不支持的启闭规律 closure_mode='{closure_mode}'，仅支持 'linear' 或 'two_stage'。")
        if float(action_time_s) < 0.0:
            raise ValueError(f"阀门启闭历时 action_time_s 不能为负：{action_time_s}")
        if not pipes_spec:
            raise ValueError("MOC 求解器输入管段列表不能为空。")

        orig_pipes_spec = pipes_spec
        reaches_spec = _coalesce_hydraulic_reaches(orig_pipes_spec)
        pipes_spec = reaches_spec

        # 先按原始管段序列生成完整节点桩号标记（保留全部转弯/排气/排泥/中间开启阀门井）
        node_markers: List[Dict[str, Any]] = []
        node_station_map: Dict[int, float] = {}
        orig_pipe_spans: List[Dict[str, Any]] = []
        orig_cum_x = 0.0
        for idx_op, op in enumerate(orig_pipes_spec):
            if idx_op == 0:
                nd_u = nodes_spec[0]
                node_station_map[int(nd_u["node_idx"])] = 0.0
                node_markers.append({
                    "station_m": 0.0,
                    "node_idx": int(nd_u["node_idx"]),
                    "node_number": str(nd_u["node_number"]),
                    "well_type": str(nd_u.get("well_type", "")),
                    "is_valve_well": bool(is_valve_well(nd_u)),
                })
            op_len = float(op["length_m"])
            orig_pipe_spans.append({
                "pi": int(op["pi"]),
                "pn_head_m": float(op["pn_head_m"]),
                "start_sta": orig_cum_x,
                "end_sta": orig_cum_x + op_len,
            })
            orig_cum_x += op_len
            nd_v = nodes_spec[idx_op + 1]
            node_station_map[int(nd_v["node_idx"])] = orig_cum_x
            node_markers.append({
                "station_m": round(orig_cum_x, 3),
                "node_idx": int(nd_v["node_idx"]),
                "node_number": str(nd_v["node_number"]),
                "well_type": str(nd_v.get("well_type", "")),
                "is_valve_well": bool(is_valve_well(nd_v)),
            })

        m = len(pipes_spec)
        lengths = [float(pk["length_m"]) for pk in pipes_spec]
        a_orig = [float(pk["wave_speed_ms"]) for pk in pipes_spec]
        tr_exact = sum(2.0 * L / max(a, 1e-6) for L, a in zip(lengths, a_orig))

        # 仿真总时长：max(Ts + 4*Tr, 6*Tr, 10.0)，上限 180 s
        if sim_duration_s is None:
            t_total = min(180.0, max(float(action_time_s) + 4.0 * tr_exact, 6.0 * tr_exact, 10.0))
        else:
            t_total = max(float(sim_duration_s), max(float(action_time_s), tr_exact * 2.0, 1.0))
            t_total = min(180.0, t_total)

        # 全局离散（Cr = 1，控制波速微调误差 < 3%）
        dt, n_vec, a_adj, max_adj_pct = _discretize_series_pipes(lengths, a_orig)
        n_steps = max(10, int(math.ceil(t_total / dt)))
        # 当超短段遇超长关阀历时（如反算测试 Ts=120s）导致步数过大时，自适应降密网格且确保不截断阀门启闭过程
        if n_steps > 24000:
            t_one_tot = sum(L / max(a, 1e-6) for L, a in zip(lengths, a_orig))
            desired_cells = max(2 * m, min(32, int(t_one_tot / max(t_total / 16000.0, 1e-6))))
            dt_c, n_vec_c, a_adj_c, max_adj_c = _discretize_series_pipes(
                lengths,
                a_orig,
                target_cells_min=max(2 * m, min(8, desired_cells)),
                target_cells_max=max(2 * m + 4, desired_cells),
                hard_cells_max=max(3 * m + 16, desired_cells + 16),
            )
            if dt_c > dt and max_adj_c <= max(3.0, max_adj_pct + 0.5):
                dt, n_vec, a_adj, max_adj_pct = dt_c, n_vec_c, a_adj_c, max_adj_c
                n_steps = max(10, int(math.ceil(t_total / dt)))
        min_required_steps = max(10, int(math.ceil((float(action_time_s) + 2.0 * tr_exact) / dt)))
        step_cap = max(24000, min(80000, min_required_steps))
        if n_steps > step_cap:
            n_steps = step_cap
            t_total = n_steps * dt

        # 构建扁平化多管段计算数组
        offsets: List[int] = []
        cur_off = 0
        for nk in n_vec:
            offsets.append(cur_off)
            cur_off += nk + 1
        n_pts = cur_off
        last_idx = n_pts - 1

        station = np.empty(n_pts, dtype=np.float64)
        pipe_z = np.empty(n_pts, dtype=np.float64)
        ground_z = np.empty(n_pts, dtype=np.float64)
        pn_arr = np.empty(n_pts, dtype=np.float64)
        h_steady = np.empty(n_pts, dtype=np.float64)
        q_steady = np.empty(n_pts, dtype=np.float64)

        b_pipe = np.empty(m, dtype=np.float64)
        r_pipe = np.empty(m, dtype=np.float64)
        q0_pipe = np.empty(m, dtype=np.float64)

        idx_int_list: List[int] = []
        b_int_list: List[float] = []
        r_int_list: List[float] = []

        cum_x = 0.0

        for k, pk in enumerate(pipes_spec):
            nk = n_vec[k]
            off = offsets[k]

            L_k = float(pk["length_m"])
            di_m = float(pk["di_mm"]) / 1000.0
            area_k = math.pi * (0.5 * di_m) ** 2
            a_k = a_adj[k]
            b_k = a_k / (g * area_k)
            q0_k = float(pk["steady_q_ls"]) / 1000.0
            hw_k = pk.get("steady_hw_m")
            f_eq = pk.get("darcy_f_equiv")

            if hw_k is not None:
                hw_val = float(hw_k)
                if hw_val <= 1e-12:
                    r_k = 0.0
                elif abs(q0_k) > 1e-8:
                    r_k = hw_val / (nk * q0_k * q0_k)
                else:
                    dx_k = L_k / nk
                    r_k = 0.015 * dx_k / (2.0 * g * di_m * area_k * area_k)
            else:
                f_val = float(f_eq) if f_eq is not None else 0.015
                dx_k = L_k / nk
                r_k = max(0.0, f_val) * dx_k / (2.0 * g * di_m * area_k * area_k)

            b_pipe[k] = b_k
            r_pipe[k] = r_k
            q0_pipe[k] = q0_k

            fracs = np.linspace(0.0, 1.0, nk + 1)
            station[off : off + nk + 1] = cum_x + fracs * L_k

            # 沿程高程精准映射（含中间凸峰保留）
            u_pe = float(pk["u_pipe_elev_m"])
            v_pe = float(pk["v_pipe_elev_m"])
            u_ge = float(pk["u_ground_elev_m"])
            v_ge = float(pk["v_ground_elev_m"])
            prof = pk.get("elev_profile") or []
            if len(prof) >= 2:
                sf = np.array([float(s["frac"]) for s in prof], dtype=np.float64)
                spz = np.array([float(s["pipe_z_m"]) for s in prof], dtype=np.float64)
                sgz = np.array([float(s.get("ground_z_m", s["pipe_z_m"] + 1.0)) for s in prof], dtype=np.float64)
                # 单调保护
                order_s = np.argsort(sf)
                sf = sf[order_s]
                spz = spz[order_s]
                sgz = sgz[order_s]
                pz_seg = np.interp(fracs, sf, spz)
                gz_seg = np.interp(fracs, sf, sgz)
                # 保留管段内部局部凸峰真实高程，确保负压无遗漏
                for s in prof[1:-1]:
                    if s.get("is_crest"):
                        fr_c = float(s["frac"])
                        j_near = int(round(fr_c * nk))
                        if 0 < j_near < nk:
                            pz_c = float(s["pipe_z_m"])
                            gz_c = float(s.get("ground_z_m", pz_c + 1.0))
                            if pz_c > pz_seg[j_near]:
                                pz_seg[j_near] = pz_c
                                gz_seg[j_near] = max(gz_seg[j_near], gz_c)
                pz_seg[0] = u_pe
                pz_seg[-1] = v_pe
                gz_seg[0] = u_ge
                gz_seg[-1] = v_ge
            else:
                pz_seg = u_pe + fracs * (v_pe - u_pe)
                gz_seg = u_ge + fracs * (v_ge - u_ge)

            pipe_z[off : off + nk + 1] = pz_seg
            ground_z[off : off + nk + 1] = gz_seg
            pn_arr[off : off + nk + 1] = float(pk["pn_head_m"])

            h_u = float(pk["steady_hgl_u_m"])
            h_v = float(pk["steady_hgl_v_m"])
            # 若给出的是 darcy_f_equiv 且无显式 steady_hw_m，保持稳态水损自洽
            h_steady[off : off + nk + 1] = h_u + fracs * (h_v - h_u)
            q_steady[off : off + nk + 1] = q0_k

            for j_loc in range(1, nk):
                idx_int_list.append(off + j_loc)
                b_int_list.append(b_k)
                r_int_list.append(r_k)

            cum_x += L_k

        idx_int = np.asarray(idx_int_list, dtype=np.int64)
        idx_int_l = idx_int - 1
        idx_int_r = idx_int + 1
        b_int = np.asarray(b_int_list, dtype=np.float64)
        r_int = np.asarray(r_int_list, dtype=np.float64)

        # 串联变径/侧向出流接头数组
        n_junc = m - 1
        if n_junc > 0:
            junc_l = np.array([offsets[k] + n_vec[k] for k in range(n_junc)], dtype=np.int64)
            junc_r = np.array([offsets[k + 1] for k in range(n_junc)], dtype=np.int64)
            junc_lm1 = junc_l - 1
            junc_rp1 = junc_r + 1
            b_jl = b_pipe[:-1]
            r_jl = r_pipe[:-1]
            b_jr = b_pipe[1:]
            r_jr = r_pipe[1:]
            # 侧向支管/节点稳态出流（关阀工况严格保持 t=0 平衡；开阀工况从闭阀静水态出发取 0）
            q_lat = (q0_pipe[:-1] - q0_pipe[1:]) if operation == "close" else np.zeros(n_junc, dtype=np.float64)
            # 若存在中间减压节点（hgl_in != hgl_out），保留固定水头跌差
            h_drop_junc = np.array(
                [
                    float(pipes_spec[k]["steady_hgl_v_m"]) - float(pipes_spec[k + 1]["steady_hgl_u_m"])
                    for k in range(n_junc)
                ],
                dtype=np.float64,
            )
            if operation == "open":
                h_drop_junc = np.zeros(n_junc, dtype=np.float64)
        else:
            junc_l = np.empty(0, dtype=np.int64)
            junc_r = np.empty(0, dtype=np.int64)
            junc_lm1 = np.empty(0, dtype=np.int64)
            junc_rp1 = np.empty(0, dtype=np.int64)
            b_jl = r_jl = b_jr = r_jr = q_lat = h_drop_junc = np.empty(0, dtype=np.float64)

        # 上下游稳态基准量
        h_up_steady = float(pipes_spec[0]["steady_hgl_u_m"])
        h_down_steady = float(pipes_spec[-1]["steady_hgl_v_m"])
        fh_up_steady = h_up_steady - float(pipe_z[0])
        fh_down_steady = h_down_steady - float(pipe_z[last_idx])
        q_valve_steady = float(q0_pipe[-1])
        v_valve_steady = float(pipes_spec[-1]["steady_vel_ms"])
        a_valve_orig = float(a_orig[-1])
        joukowsky_dh = a_valve_orig * v_valve_steady / g

        # 下游阀口全开压损与过流系数 C_v
        if valve_headloss_m is not None and float(valve_headloss_m) > 0.0:
            dh_v0 = float(valve_headloss_m)
        else:
            dh_v0 = max(0.5, 0.25 * (v_valve_steady ** 2) / (2.0 * g))

        if operation == "close":
            if down_backpressure_hgl_m is not None:
                h_down_bc = float(down_backpressure_hgl_m)
                dh_v0 = h_down_steady - h_down_bc
                if dh_v0 <= 1e-4:
                    raise ValueError(
                        f"下游背压水压标高({h_down_bc:.2f} m)必须低于下游阀门井稳态水压标高({h_down_steady:.2f} m)。"
                    )
            else:
                h_down_bc = h_down_steady - dh_v0
        else:
            # 开阀工况：初始静水 H = h_up_steady, Q = 0；下游背压锚定目标稳态流量 q_valve_steady
            hf_open_total = sum(float(r_pipe[k]) * n_vec[k] * (q_valve_steady ** 2) for k in range(m))
            h_down_target = h_up_steady - hf_open_total
            if down_backpressure_hgl_m is not None:
                h_down_bc = float(down_backpressure_hgl_m)
                dh_v0 = max(0.1, h_down_target - h_down_bc)
            else:
                h_down_bc = h_down_target - dh_v0

        cv_valve = (q_valve_steady / math.sqrt(dh_v0)) if (q_valve_steady > 1e-9 and dh_v0 > 1e-9) else 0.0

        # 泄压阀设定值与泄流系数（第 10.4.2 条）
        p_rated_eff = (
            float(rated_pressure_m)
            if (rated_pressure_m is not None and float(rated_pressure_m) > 0.0)
            else max(float(np.max(h_steady - pipe_z)), 1.0)
        )
        min_pn_seg = float(np.min(pn_arr))
        if relief_set_fh_m is not None:
            eff_relief_set_fh = float(relief_set_fh_m)
        else:
            raw_set = min(1.3 * p_rated_eff, 0.9 * min_pn_seg)
            # 若下行重力段下游稳态水头已高于 raw_set，则抬升至稳态之上防常开（仍不超 0.95 PN）
            if raw_set <= fh_down_steady + 1.0 and fh_down_steady + 2.0 < 0.95 * min_pn_seg:
                eff_relief_set_fh = min(0.95 * min_pn_seg, fh_down_steady + 2.0)
            else:
                eff_relief_set_fh = raw_set
        h_relief_set = float(pipe_z[last_idx]) + eff_relief_set_fh
        c_relief = max(q_valve_steady, 0.002) / math.sqrt(1.5) if relief_valve_enabled else 0.0

        # 空气阀 / DVCM 汽化钳位水头（按沿程海拔修正）
        vapor_fh_arr = np.array([compute_vapor_head_m(float(z)) for z in pipe_z], dtype=np.float64)
        vapor_hgl_arr = pipe_z + vapor_fh_arr
        if air_valve_enabled:
            h_clamp_arr = np.maximum(vapor_hgl_arr, pipe_z + float(air_valve_set_fh_m))
        else:
            h_clamp_arr = vapor_hgl_arr

        # 初始状态（t = 0）
        if operation == "close":
            h_cur = h_steady.copy()
            q_plus = q_steady.copy()
            q_minus = q_steady.copy()
        else:
            h_cur = np.full(n_pts, h_up_steady, dtype=np.float64)
            q_plus = np.zeros(n_pts, dtype=np.float64)
            q_minus = np.zeros(n_pts, dtype=np.float64)

        v_cav = np.zeros(n_pts, dtype=np.float64)
        v_cav_max = np.zeros(n_pts, dtype=np.float64)

        # 全程精确空间包络（100% 原始步追踪，零降采样损失）
        h_max_env = h_cur.copy()
        h_min_env = h_cur.copy()

        # 全步时程缓冲（用于极值索引精确保留后再降采样输出）
        ts_h_valve = np.empty(n_steps + 1, dtype=np.float64)
        ts_q_valve = np.empty(n_steps + 1, dtype=np.float64)
        ts_q_up = np.empty(n_steps + 1, dtype=np.float64)
        ts_tau = np.empty(n_steps + 1, dtype=np.float64)
        ts_q_relief = np.empty(n_steps + 1, dtype=np.float64)

        ts_h_valve[0] = h_cur[last_idx]
        ts_q_valve[0] = q_minus[last_idx]
        ts_q_up[0] = q_plus[0]
        ts_tau[0] = 1.0 if operation == "close" else 0.0
        ts_q_relief[0] = 0.0

        # 泵站失电指数衰减上游边界钩子
        pump_fail_on = bool(isinstance(pump_params, dict) and pump_params.get("power_failure_enabled", False))
        pump_drop_m = float(pump_params.get("decay_head_drop_m", 0.0)) if pump_fail_on else 0.0
        pump_tau_s = max(0.05, float(pump_params.get("decay_tau_s", 2.0))) if pump_fail_on else 1.0

        b_0 = float(b_pipe[0])
        r_0 = float(r_pipe[0])
        b_last = float(b_pipe[-1])
        r_last = float(r_pipe[-1])

        relief_activated = False
        relief_max_q = 0.0
        relief_total_vol = 0.0
        has_active_cav = False
        column_sep_hit = False

        h_new = np.empty(n_pts, dtype=np.float64)
        q_plus_new = np.empty(n_pts, dtype=np.float64)
        q_minus_new = np.empty(n_pts, dtype=np.float64)

        # 预先判断各段是否需要半隐式摩阻保护（仅极端小管高摩阻触发，常规管段精确显式）
        use_semi_int = (r_int * np.abs(q_steady[idx_int])) > (0.20 * b_int)
        theta_int = np.where(use_semi_int, 0.5, 0.0)
        one_m_theta_int = 1.0 - theta_int

        # 主时间推进循环（全向量化 NumPy）
        for step in range(1, n_steps + 1):
            t_now = step * dt

            # 1) 内部格点（全部管段一次向量化更新）
            qa_l = q_plus[idx_int_l]
            qa_r = q_minus[idx_int_r]
            abs_ql = np.abs(qa_l)
            abs_qr = np.abs(qa_r)

            cp_int = h_cur[idx_int_l] + b_int * qa_l - one_m_theta_int * r_int * qa_l * abs_ql
            cm_int = h_cur[idx_int_r] - b_int * qa_r + one_m_theta_int * r_int * qa_r * abs_qr
            bp_int = b_int + theta_int * r_int * abs_ql
            bm_int = b_int + theta_int * r_int * abs_qr

            inv_b_sum = 1.0 / (bp_int + bm_int)
            h_int_new = (bm_int * cp_int + bp_int * cm_int) * inv_b_sum
            q_int_new = (cp_int - cm_int) * inv_b_sum
            h_new[idx_int] = h_int_new
            q_plus_new[idx_int] = q_int_new
            q_minus_new[idx_int] = q_int_new

            # 2) 串联变径/侧向出流接头（全部接头一次向量化更新）
            if n_junc > 0:
                qj_l = q_plus[junc_lm1]
                qj_r = q_minus[junc_rp1]
                cp_j = h_cur[junc_lm1] + b_jl * qj_l - r_jl * qj_l * np.abs(qj_l)
                cm_j = h_cur[junc_rp1] - b_jr * qj_r + r_jr * qj_r * np.abs(qj_r)
                # 含可选固定水头跌差 H_left - H_right = h_drop_junc
                h_jl_new = (b_jr * cp_j + b_jl * (cm_j + h_drop_junc) - b_jl * b_jr * q_lat) / (b_jl + b_jr)
                h_jr_new = h_jl_new - h_drop_junc
                q_jl_new = (cp_j - h_jl_new) / b_jl
                q_jr_new = (h_jr_new - cm_j) / b_jr

                h_new[junc_l] = h_jl_new
                h_new[junc_r] = h_jr_new
                q_minus_new[junc_l] = q_jl_new
                q_plus_new[junc_l] = q_jl_new
                q_minus_new[junc_r] = q_jr_new
                q_plus_new[junc_r] = q_jr_new

            # 3) 上游阀门井边界（恒定水压标高 / 可选泵站失电衰减）
            q1_m = float(q_minus[1])
            cm_0 = float(h_cur[1]) - b_0 * q1_m + r_0 * q1_m * abs(q1_m)
            if pump_fail_on:
                h_up_now = h_up_steady - pump_drop_m * (1.0 - math.exp(-t_now / pump_tau_s))
            else:
                h_up_now = h_up_steady
            q_up_now = (h_up_now - cm_0) / b_0
            h_new[0] = h_up_now
            q_plus_new[0] = q_up_now
            q_minus_new[0] = q_up_now

            # 4) 下游操作阀门井边界（非线性阀口 + 可选水锤泄压阀）
            q_prev_l = float(q_plus[last_idx - 1])
            cp_last = float(h_cur[last_idx - 1]) + b_last * q_prev_l - r_last * q_prev_l * abs(q_prev_l)
            tau_now = _valve_tau_at(t_now, action_time_s, operation, closure_mode, stage1_time_ratio, stage1_tau)
            kv_now = tau_now * cv_valve

            if relief_valve_enabled:
                h_v_now, q_v_now, q_rel_now = _solve_valve_with_relief(
                    cp_last, b_last, kv_now, h_down_bc, h_relief_set, c_relief
                )
                if q_rel_now > 1e-10:
                    relief_activated = True
                    if q_rel_now > relief_max_q:
                        relief_max_q = q_rel_now
                    relief_total_vol += q_rel_now * dt
            else:
                h_v_now, q_v_now = _solve_valve_orifice(cp_last, b_last, kv_now, h_down_bc)
                q_rel_now = 0.0

            h_new[last_idx] = h_v_now
            q_minus_new[last_idx] = q_v_now
            q_plus_new[last_idx] = q_v_now

            # 5) 离散蒸汽空腔（DVCM）或复合式空气阀/真空破坏阀补气限位
            if has_active_cav or bool(np.any(h_new[1:] < h_clamp_arr[1:])):
                # 内部格点空腔/补气
                mask_int = (h_new[idx_int] < h_clamp_arr[idx_int]) | (v_cav[idx_int] > 0.0)
                if bool(np.any(mask_int)):
                    loc_idxs = np.nonzero(mask_int)[0]
                    for li in loc_idxs:
                        gi = int(idx_int[li])
                        hc = float(h_clamp_arr[gi])
                        q_in = (float(cp_int[li]) - hc) / float(bp_int[li])
                        q_out = (hc - float(cm_int[li])) / float(bm_int[li])
                        vn = float(v_cav[gi]) + dt * (q_out - q_in)
                        if vn > 0.0:
                            v_cav[gi] = vn
                            if vn > v_cav_max[gi]:
                                v_cav_max[gi] = vn
                            h_new[gi] = hc
                            q_minus_new[gi] = q_in
                            q_plus_new[gi] = q_out
                            if not air_valve_enabled:
                                column_sep_hit = True
                        else:
                            v_cav[gi] = 0.0
                            if h_new[gi] < hc:
                                h_new[gi] = hc
                                if not air_valve_enabled:
                                    column_sep_hit = True

                # 接头空腔/补气
                if n_junc > 0:
                    for ji in range(n_junc):
                        gl = int(junc_l[ji])
                        gr = int(junc_r[ji])
                        hc = float(h_clamp_arr[gl])
                        if h_new[gl] < hc or v_cav[gl] > 0.0:
                            q_in = (float(cp_j[ji]) - hc) / float(b_jl[ji])
                            q_out = (hc - float(h_drop_junc[ji]) - float(cm_j[ji])) / float(b_jr[ji])
                            vn = float(v_cav[gl]) + dt * (q_out - q_in + float(q_lat[ji]))
                            if vn > 0.0:
                                v_cav[gl] = vn
                                if vn > v_cav_max[gl]:
                                    v_cav_max[gl] = vn
                                h_new[gl] = hc
                                h_new[gr] = hc - float(h_drop_junc[ji])
                                q_minus_new[gl] = q_in
                                q_plus_new[gl] = q_in
                                q_minus_new[gr] = q_out
                                q_plus_new[gr] = q_out
                                if not air_valve_enabled:
                                    column_sep_hit = True
                            else:
                                v_cav[gl] = 0.0
                                if h_new[gl] < hc:
                                    h_new[gl] = hc
                                    h_new[gr] = hc - float(h_drop_junc[ji])
                                    if not air_valve_enabled:
                                        column_sep_hit = True

                # 下游阀节点空腔/补气
                hc_last = float(h_clamp_arr[last_idx])
                if h_new[last_idx] < hc_last or v_cav[last_idx] > 0.0:
                    q_in = (cp_last - hc_last) / b_last
                    dv_c = hc_last - h_down_bc
                    q_out = (
                        kv_now * math.sqrt(dv_c)
                        if dv_c >= 0.0
                        else -kv_now * math.sqrt(-dv_c)
                    )
                    vn = float(v_cav[last_idx]) + dt * (q_out - q_in)
                    if vn > 0.0:
                        v_cav[last_idx] = vn
                        if vn > v_cav_max[last_idx]:
                            v_cav_max[last_idx] = vn
                        h_new[last_idx] = hc_last
                        q_minus_new[last_idx] = q_in
                        q_plus_new[last_idx] = q_out
                        if not air_valve_enabled:
                            column_sep_hit = True
                    else:
                        v_cav[last_idx] = 0.0
                        if h_new[last_idx] < hc_last:
                            h_new[last_idx] = hc_last
                            if not air_valve_enabled:
                                column_sep_hit = True

                has_active_cav = bool(np.any(v_cav > 0.0))

            # 6) 交换数组并更新全程空间包络与时程缓冲
            h_cur, h_new = h_new, h_cur
            q_plus, q_plus_new = q_plus_new, q_plus
            q_minus, q_minus_new = q_minus_new, q_minus

            np.maximum(h_max_env, h_cur, out=h_max_env)
            np.minimum(h_min_env, h_cur, out=h_min_env)

            ts_h_valve[step] = h_cur[last_idx]
            ts_q_valve[step] = q_minus[last_idx]
            ts_q_up[step] = q_plus[0]
            ts_tau[step] = tau_now
            ts_q_relief[step] = q_rel_now

        # 计算沿程自由水头包络
        fh_max_env = h_max_env - pipe_z
        fh_min_env = h_min_env - pipe_z
        fh_steady_env = h_steady - pipe_z

        # 精确水锤类型判定与关键指标
        if operation == "close":
            if float(action_time_s) <= tr_exact + 1e-9:
                hammer_type = "direct"
                hammer_type_zh = "直接水锤 (Ts ≤ Tr)"
            else:
                hammer_type = "indirect"
                hammer_type_zh = "间接水锤 (Ts > Tr)"
            opening_speed_class = None
        else:
            hammer_type = "opening_depressurization"
            if float(action_time_s) <= tr_exact + 1e-9:
                opening_speed_class = "fast_open"
                hammer_type_zh = "开阀降压波 (快开 To ≤ Tr)"
            else:
                opening_speed_class = "slow_open"
                hammer_type_zh = "开阀降压波 (缓开 To > Tr)"

        valve_h_max = float(np.max(ts_h_valve))
        valve_h_min = float(np.min(ts_h_valve))
        valve_fh_max = valve_h_max - float(pipe_z[last_idx])
        valve_fh_min = valve_h_min - float(pipe_z[last_idx])
        ref_valve_h = h_down_steady if operation == "close" else h_up_steady
        moc_max_surge = valve_h_max - ref_valve_h
        moc_min_drop = ref_valve_h - valve_h_min

        if operation == "close" and joukowsky_dh > 1e-6:
            peak_reduction_pct = (1.0 - moc_max_surge / joukowsky_dh) * 100.0
        else:
            peak_reduction_pct = 0.0

        max_cav_total = float(np.max(v_cav_max))
        max_vapor_vol = 0.0 if air_valve_enabled else max_cav_total
        max_air_vol = max_cav_total if air_valve_enabled else 0.0

        # GB/T 50265-2022 自动规范校核
        compliance = evaluate_gb50265_compliance(
            station_m=station,
            fh_max=fh_max_env,
            fh_min=fh_min_env,
            pn_m=pn_arr,
            pipe_elev_m=pipe_z,
            steady_fh_up_m=fh_up_steady,
            steady_fh_down_m=fh_down_steady,
            steady_fh=fh_steady_env,
            rated_pressure_m=rated_pressure_m,
            max_vapor_vol_m3=max_vapor_vol,
            hammer_type=hammer_type,
            operation=operation,
            air_valve_enabled=air_valve_enabled,
            relief_valve_enabled=relief_valve_enabled,
            closure_mode=closure_mode,
            pump_params=pump_params,
        )

        # 时程曲线保峰降采样
        idx_peak_h = int(np.argmax(ts_h_valve))
        idx_trough_h = int(np.argmin(ts_h_valve))
        idx_act_end = min(n_steps, int(round(float(action_time_s) / dt)))
        ds_idxs = _select_downsample_indices(
            n_steps, max_series_points, [idx_peak_h, idx_trough_h, idx_act_end]
        )

        out_time_s = [round(i * dt, 4) for i in ds_idxs]
        out_valve_hgl = [round(float(ts_h_valve[i]), 3) for i in ds_idxs]
        out_valve_fh = [round(float(ts_h_valve[i] - pipe_z[last_idx]), 3) for i in ds_idxs]
        out_valve_q_ls = [round(float(ts_q_valve[i] * 1000.0), 4) for i in ds_idxs]
        out_up_q_ls = [round(float(ts_q_up[i] * 1000.0), 4) for i in ds_idxs]
        out_tau = [round(float(ts_tau[i]), 4) for i in ds_idxs]
        out_relief_q_ls = [round(float(ts_q_relief[i] * 1000.0), 4) for i in ds_idxs]

        # 去重拼接空间纵断面（跳过接头处重复的右端点，保持桩号严格递增）
        keep_spatial = np.ones(n_pts, dtype=bool)
        if n_junc > 0:
            keep_spatial[junc_r] = False
        sp_idxs = np.nonzero(keep_spatial)[0]
        sp_sta = station[sp_idxs]
        sp_hmax = h_max_env[sp_idxs]
        sp_hmin = h_min_env[sp_idxs]
        sp_fhmax = fh_max_env[sp_idxs]
        sp_fhmin = fh_min_env[sp_idxs]
        sp_vcav = v_cav_max[sp_idxs]

        # 兼容 WaterHammerTransientSolver 基类返回结构（映射回全部原始节点与原始管段）
        node_head_envelope: Dict[int, Dict[str, float]] = {}
        for nd_s in nodes_spec:
            ni = int(nd_s["node_idx"])
            sta_n = node_station_map[ni]
            node_head_envelope[ni] = {
                "h_max": round(float(np.interp(sta_n, sp_sta, sp_hmax)), 3),
                "h_min": round(float(np.interp(sta_n, sp_sta, sp_hmin)), 3),
                "fh_max": round(float(np.interp(sta_n, sp_sta, sp_fhmax)), 3),
                "fh_min": round(float(np.interp(sta_n, sp_sta, sp_fhmin)), 3),
            }

        pipe_pressure_envelope: Dict[int, Dict[str, Any]] = {}
        for sp_info in orig_pipe_spans:
            pi = sp_info["pi"]
            s0_m = sp_info["start_sta"]
            s1_m = sp_info["end_sta"]
            p_pn = sp_info["pn_head_m"]
            in_mask = (sp_sta >= s0_m - 1e-6) & (sp_sta <= s1_m + 1e-6)
            hmax_vals = [float(np.interp(s0_m, sp_sta, sp_hmax)), float(np.interp(s1_m, sp_sta, sp_hmax))]
            hmin_vals = [float(np.interp(s0_m, sp_sta, sp_hmin)), float(np.interp(s1_m, sp_sta, sp_hmin))]
            fhmax_vals = [float(np.interp(s0_m, sp_sta, sp_fhmax)), float(np.interp(s1_m, sp_sta, sp_fhmax))]
            fhmin_vals = [float(np.interp(s0_m, sp_sta, sp_fhmin)), float(np.interp(s1_m, sp_sta, sp_fhmin))]
            p_cav = 0.0
            if bool(np.any(in_mask)):
                hmax_vals.append(float(np.max(sp_hmax[in_mask])))
                hmin_vals.append(float(np.min(sp_hmin[in_mask])))
                fhmax_vals.append(float(np.max(sp_fhmax[in_mask])))
                fhmin_vals.append(float(np.min(sp_fhmin[in_mask])))
                if not air_valve_enabled:
                    p_cav = float(np.max(sp_vcav[in_mask]))
            p_fh_max = max(fhmax_vals)
            p_fh_min = min(fhmin_vals)
            pipe_pressure_envelope[pi] = {
                "h_max": round(max(hmax_vals), 3),
                "h_min": round(min(hmin_vals), 3),
                "fh_max": round(p_fh_max, 3),
                "fh_min": round(p_fh_min, 3),
                "pn_head_m": round(p_pn, 2),
                "exceeds_pn": bool(p_fh_max > p_pn + 1e-6),
                "cavitation_vol_m3": round(p_cav, 6),
            }

        up_ni = int(nodes_spec[0]["node_idx"])
        down_ni = int(nodes_spec[-1]["node_idx"])
        up_h_series = [round(float(h_up_steady), 3)] * len(ds_idxs)
        up_fh_series = [round(float(fh_up_steady), 3)] * len(ds_idxs)
        probe_series = {
            up_ni: {"h_m": up_h_series, "fh_m": up_fh_series, "q_ls": out_up_q_ls},
            down_ni: {"h_m": out_valve_hgl, "fh_m": out_valve_fh, "q_ls": out_valve_q_ls},
        }

        max_fh_i = int(np.argmax(fh_max_env))
        min_fh_i = int(np.argmin(fh_min_env))
        max_pn_util = float(np.max(fh_max_env / np.maximum(pn_arr, 1e-6) * 100.0))

        elapsed_ms = (time.perf_counter() - t_wall0) * 1000.0

        return {
            "solver": self.name,
            "version": self.version,
            "time_s": out_time_s,
            "node_head_envelope": node_head_envelope,
            "pipe_pressure_envelope": pipe_pressure_envelope,
            "probe_series": probe_series,
            "operation_config": {
                "operation": operation,
                "action_time_s": round(float(action_time_s), 4),
                "closure_mode": closure_mode,
                "stage1_time_ratio": round(float(stage1_time_ratio), 4),
                "stage1_tau": round(float(stage1_tau), 4),
                "sim_duration_s": round(float(t_total), 3),
                "valve_headloss_m": round(float(dh_v0), 4),
                "down_backpressure_hgl_m": round(float(h_down_bc), 3),
                "air_valve_enabled": bool(air_valve_enabled),
                "air_valve_set_fh_m": round(float(air_valve_set_fh_m), 3),
                "relief_valve_enabled": bool(relief_valve_enabled),
                "relief_set_fh_m": round(float(eff_relief_set_fh), 3),
            },
            "grid_info": {
                "dt_s": round(dt, 6),
                "n_steps": n_steps,
                "total_cells": int(sum(n_vec)),
                "pipe_reaches": list(n_vec),
                "max_wave_speed_adj_pct": round(max_adj_pct, 4),
                "elapsed_ms": round(elapsed_ms, 2),
            },
            "metrics": {
                "phase_time_tr_s": round(tr_exact, 4),
                "hammer_type": hammer_type,
                "hammer_type_zh": hammer_type_zh,
                "opening_speed_class": opening_speed_class,
                "joukowsky_dh_m": round(joukowsky_dh, 3),
                "moc_max_surge_m": round(moc_max_surge, 3),
                "moc_min_drop_m": round(moc_min_drop, 3),
                "peak_reduction_pct": round(peak_reduction_pct, 2),
                "max_hgl_m": round(float(np.max(h_max_env)), 3),
                "min_hgl_m": round(float(np.min(h_min_env)), 3),
                "max_fh_m": round(float(fh_max_env[max_fh_i]), 3),
                "min_fh_m": round(float(fh_min_env[min_fh_i]), 3),
                "max_fh_station_m": round(float(station[max_fh_i]), 2),
                "min_fh_station_m": round(float(station[min_fh_i]), 2),
                "valve_steady_fh_m": round(fh_down_steady, 3),
                "valve_max_fh_m": round(valve_fh_max, 3),
                "valve_min_fh_m": round(valve_fh_min, 3),
                "max_pn_utilization_pct": round(max_pn_util, 2),
                "column_separation_detected": bool(column_sep_hit or (not compliance["checks"][3]["passed"])),
                "max_vapor_vol_m3": round(max_vapor_vol, 6),
                "max_air_vol_m3": round(max_air_vol, 6),
                "relief_activated": bool(relief_activated),
                "relief_max_q_ls": round(relief_max_q * 1000.0, 4),
                "relief_total_vol_m3": round(relief_total_vol, 6),
            },
            "valve_time_series": {
                "time_s": out_time_s,
                "tau": out_tau,
                "valve_hgl_m": out_valve_hgl,
                "valve_fh_m": out_valve_fh,
                "valve_q_ls": out_valve_q_ls,
                "up_q_ls": out_up_q_ls,
                "relief_q_ls": out_relief_q_ls,
            },
            "spatial_profile": {
                "station_m": [round(float(station[i]), 3) for i in sp_idxs],
                "pipe_elev_m": [round(float(pipe_z[i]), 3) for i in sp_idxs],
                "ground_elev_m": [round(float(ground_z[i]), 3) for i in sp_idxs],
                "steady_hgl_m": [round(float(h_steady[i]), 3) for i in sp_idxs],
                "steady_fh_m": [round(float(fh_steady_env[i]), 3) for i in sp_idxs],
                "hgl_max_m": [round(float(h_max_env[i]), 3) for i in sp_idxs],
                "hgl_min_m": [round(float(h_min_env[i]), 3) for i in sp_idxs],
                "fh_max_m": [round(float(fh_max_env[i]), 3) for i in sp_idxs],
                "fh_min_m": [round(float(fh_min_env[i]), 3) for i in sp_idxs],
                "pn_m": [round(float(pn_arr[i]), 2) for i in sp_idxs],
                "vapor_fh_m": [round(float(vapor_fh_arr[i]), 3) for i in sp_idxs],
                "node_markers": node_markers,
            },
            "compliance": compliance,
        }

    def solve(self, moc_package: Dict[str, Any], **options: Any) -> Dict[str, Any]:
        """实现 WaterHammerTransientSolver 标准抽象接口，求解标准 MOC 输入包（串联单路或单管）。"""
        self.validate_package(moc_package)
        params = dict(DEFAULT_WH_PARAMS)
        params.update(moc_package.get("fluid_and_pipe_params") or {})
        g = float(params["g"])
        ctrl = moc_package.get("simulation_control") or {}

        node_map = {int(n["node_idx"]): n for n in moc_package["nodes"]}
        raw_pipes = moc_package["pipes"]

        # 校验管段是否构成串联链
        for k in range(len(raw_pipes) - 1):
            if int(raw_pipes[k]["v_idx"]) != int(raw_pipes[k + 1]["u_idx"]):
                raise ValueError(
                    f"MOC 串联求解器要求管段首尾相接，第 {k} 段终点({raw_pipes[k]['v_idx']})与第 {k + 1} 段起点({raw_pipes[k + 1]['u_idx']})不连续。"
                )

        pipes_spec: List[Dict[str, Any]] = []
        nodes_spec: List[Dict[str, Any]] = []
        for k, rp in enumerate(raw_pipes):
            u_idx = int(rp["u_idx"])
            v_idx = int(rp["v_idx"])
            nu = node_map[u_idx]
            nv = node_map[v_idx]
            if k == 0:
                nodes_spec.append(nu)
            nodes_spec.append(nv)

            hgl_u = float(rp.get("steady_hgl_u_m", nu.get("steady_hgl_out_m", 100.0)))
            hgl_v = float(rp.get("steady_hgl_v_m", nv.get("steady_hgl_in_m", hgl_u)))
            pipes_spec.append({
                "pi": int(rp["pi"]),
                "u_idx": u_idx,
                "v_idx": v_idx,
                "length_m": float(rp["length_m"]),
                "di_mm": float(rp["di_mm"]),
                "pn_head_m": float(rp.get("pn_head_m", 160.0)),
                "wave_speed_ms": float(rp["wave_speed_ms"]),
                "steady_q_ls": float(rp["steady_q_ls"]),
                "steady_vel_ms": float(rp["steady_vel_ms"]),
                "steady_hw_m": rp.get("steady_hw_m"),
                "darcy_f_equiv": rp.get("darcy_f_equiv"),
                "steady_hgl_u_m": hgl_u,
                "steady_hgl_v_m": hgl_v,
                "u_pipe_elev_m": float(nu.get("pipe_elev_m", 0.0)),
                "v_pipe_elev_m": float(nv.get("pipe_elev_m", 0.0)),
                "u_ground_elev_m": float(nu.get("ground_elev_m", nu.get("pipe_elev_m", 0.0) + 1.0)),
                "v_ground_elev_m": float(nv.get("ground_elev_m", nv.get("pipe_elev_m", 0.0) + 1.0)),
                "elev_profile": rp.get("elev_profile") or [],
            })

        return self._run_moc_core(
            pipes_spec=pipes_spec,
            nodes_spec=nodes_spec,
            g=g,
            operation=str(options.get("operation", ctrl.get("operation", "close"))),
            action_time_s=float(options.get("action_time_s", ctrl.get("valve_closure_s", 3.0))),
            closure_mode=str(options.get("closure_mode", ctrl.get("closure_mode", "linear"))),
            stage1_time_ratio=float(options.get("stage1_time_ratio", ctrl.get("stage1_time_ratio", 0.30))),
            stage1_tau=float(options.get("stage1_tau", ctrl.get("stage1_tau", 0.30))),
            sim_duration_s=options.get("sim_duration_s", ctrl.get("sim_duration_s")),
            down_backpressure_hgl_m=options.get("down_backpressure_hgl_m", ctrl.get("down_backpressure_hgl_m")),
            valve_headloss_m=options.get("valve_headloss_m", ctrl.get("valve_headloss_m")),
            air_valve_enabled=bool(options.get("air_valve_enabled", ctrl.get("air_valve_enabled", False))),
            air_valve_set_fh_m=float(
                options.get("air_valve_set_fh_m", ctrl.get("air_valve_set_fh_m", GB50265_THRESHOLDS["default_air_valve_set_fh_m"]))
            ),
            relief_valve_enabled=bool(options.get("relief_valve_enabled", ctrl.get("relief_valve_enabled", False))),
            relief_set_fh_m=options.get("relief_set_fh_m", ctrl.get("relief_set_fh_m")),
            rated_pressure_m=options.get("rated_pressure_m", ctrl.get("rated_pressure_m")),
            pump_params=options.get("pump_params", ctrl.get("pump_params")),
            max_series_points=int(options.get("max_series_points", 400)),
        )

    def _prepare_segment_specs(
        self,
        model: Dict[str, Any],
        hyd_res: Dict[str, Any],
        up_valve_idx: Any,
        down_valve_idx: Any,
        terrain_bundle: Optional[Dict[str, Any]] = None,
        wh_params: Optional[Dict[str, float]] = None,
        _profile_map: Optional[Dict[int, List[Dict[str, Any]]]] = None,
        _precomputed_seg: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], float]:
        """构建指定阀间水锤段的串联管段与节点 MOC 规格数组（供单次求解与反算共用）。"""
        seg = _precomputed_seg if _precomputed_seg is not None else extract_custom_valve_segment(
            model,
            hyd_res,
            up_valve_idx=up_valve_idx,
            down_valve_idx=down_valve_idx,
            wh_params=wh_params,
            terrain_bundle=terrain_bundle,
        )

        p = dict(DEFAULT_WH_PARAMS)
        if wh_params:
            p.update(wh_params)
        g = float(p["g"])

        nodes = model["nodes"]
        node_hyd = hyd_res["node_hyd"]
        pipe_hyd = hyd_res["pipe_hyd"]
        cover_m = float((hyd_res.get("params") or {}).get("cover_m", 1.0))
        profile_map = _profile_map if _profile_map is not None else _extract_pipe_profile_map(terrain_bundle)

        pipes_spec: List[Dict[str, Any]] = []
        for pi in seg["pipe_pis"]:
            ph = pipe_hyd[pi]
            u_ni = int(ph["u_dir"])
            v_ni = int(ph["v_dir"])
            de = int(ph["de"])
            di_mm = float(ph["di_mm"])
            wall_mm = float(ph["wall"])
            sdr = str(ph["sdr"])
            pn_m = float(SDR_PN_MPA[sdr]) * 100.0
            a = compute_wave_speed(di_mm, wall_mm, p)

            raw_prof = profile_map.get(pi) or []
            elev_prof: List[Dict[str, Any]] = []
            for s in raw_prof:
                if "ground_z" in s:
                    gz = float(s["ground_z"])
                    pz = gz - cover_m - de / 2000.0
                else:
                    pz = float(s.get("pipe_z", node_hyd[u_ni]["pipe_elev"]))
                    gz = pz + cover_m + de / 2000.0
                elev_prof.append({
                    "frac": float(s["frac"]),
                    "ground_z_m": gz,
                    "pipe_z_m": pz,
                    "is_crest": bool(s.get("is_crest", False)),
                })

            pipes_spec.append({
                "pi": pi,
                "u_idx": u_ni,
                "v_idx": v_ni,
                "length_m": float(ph["center_len"]),
                "di_mm": di_mm,
                "pn_head_m": pn_m,
                "wave_speed_ms": a,
                "steady_q_ls": float(ph["q_ls"]),
                "steady_vel_ms": float(ph["vel"]),
                "steady_hw_m": float(ph["hw"]),
                "steady_hgl_u_m": float(ph["hgl_u"]),
                "steady_hgl_v_m": float(ph["hgl_v_in"]),
                "u_pipe_elev_m": float(node_hyd[u_ni]["pipe_elev"]),
                "v_pipe_elev_m": float(node_hyd[v_ni]["pipe_elev"]),
                "u_ground_elev_m": float(node_hyd[u_ni]["ground_elev"]),
                "v_ground_elev_m": float(node_hyd[v_ni]["ground_elev"]),
                "elev_profile": elev_prof,
            })

        nodes_spec = [
            {
                "node_idx": ni,
                "node_number": str(nodes[ni]["node_number"]),
                "well_type": str(nodes[ni].get("well_type", "")),
                "pipe_elev_m": float(node_hyd[ni]["pipe_elev"]),
                "ground_elev_m": float(node_hyd[ni]["ground_elev"]),
            }
            for ni in seg["node_idxs"]
        ]
        return seg, pipes_spec, nodes_spec, g

    def solve_min_closing_time_package(
        self,
        moc_package: Dict[str, Any],
        *,
        t_fast_s: float = 0.5,
        max_time_s: float = 120.0,
        tol_s: float = 0.2,
        max_iters: int = 10,
        stage1_time_ratio: float = 0.30,
        stage1_tau: float = 0.30,
        down_backpressure_hgl_m: Optional[float] = None,
        valve_headloss_m: Optional[float] = None,
        air_valve_enabled: bool = False,
        air_valve_set_fh_m: float = -1.5,
        relief_valve_enabled: bool = False,
        relief_set_fh_m: Optional[float] = None,
        rated_pressure_m: Optional[float] = None,
        pump_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """对标准 MOC 输入包执行单段最短安全关闭时间二分反算（linear 与 two_stage）。"""
        self.validate_package(moc_package)
        params = dict(DEFAULT_WH_PARAMS)
        params.update(moc_package.get("fluid_and_pipe_params") or {})
        g = float(params["g"])
        ctrl = moc_package.get("simulation_control") or {}

        node_map = {int(n["node_idx"]): n for n in moc_package["nodes"]}
        raw_pipes = moc_package["pipes"]
        for k in range(len(raw_pipes) - 1):
            if int(raw_pipes[k]["v_idx"]) != int(raw_pipes[k + 1]["u_idx"]):
                raise ValueError(
                    f"MOC 串联求解器要求管段首尾相接，第 {k} 段终点({raw_pipes[k]['v_idx']})与第 {k + 1} 段起点({raw_pipes[k + 1]['u_idx']})不连续。"
                )

        pipes_spec: List[Dict[str, Any]] = []
        nodes_spec: List[Dict[str, Any]] = []
        total_len = 0.0
        tr_exact = 0.0
        min_pn_m = float("inf")
        for k, rp in enumerate(raw_pipes):
            u_idx = int(rp["u_idx"])
            v_idx = int(rp["v_idx"])
            nu = node_map[u_idx]
            nv = node_map[v_idx]
            if k == 0:
                nodes_spec.append(nu)
            nodes_spec.append(nv)

            L_k = float(rp["length_m"])
            a_k = float(rp["wave_speed_ms"])
            pn_k = float(rp.get("pn_head_m", 160.0))
            total_len += L_k
            tr_exact += 2.0 * L_k / max(a_k, 1e-6)
            min_pn_m = min(min_pn_m, pn_k)

            hgl_u = float(rp.get("steady_hgl_u_m", nu.get("steady_hgl_out_m", 100.0)))
            hgl_v = float(rp.get("steady_hgl_v_m", nv.get("steady_hgl_in_m", hgl_u)))
            pipes_spec.append({
                "pi": int(rp["pi"]),
                "u_idx": u_idx,
                "v_idx": v_idx,
                "length_m": L_k,
                "di_mm": float(rp["di_mm"]),
                "pn_head_m": pn_k,
                "wave_speed_ms": a_k,
                "steady_q_ls": float(rp["steady_q_ls"]),
                "steady_vel_ms": float(rp["steady_vel_ms"]),
                "steady_hw_m": rp.get("steady_hw_m"),
                "darcy_f_equiv": rp.get("darcy_f_equiv"),
                "steady_hgl_u_m": hgl_u,
                "steady_hgl_v_m": hgl_v,
                "u_pipe_elev_m": float(nu.get("pipe_elev_m", 0.0)),
                "v_pipe_elev_m": float(nv.get("pipe_elev_m", 0.0)),
                "u_ground_elev_m": float(nu.get("ground_elev_m", nu.get("pipe_elev_m", 0.0) + 1.0)),
                "v_ground_elev_m": float(nv.get("ground_elev_m", nv.get("pipe_elev_m", 0.0) + 1.0)),
                "elev_profile": rp.get("elev_profile") or [],
            })

        up_nd = nodes_spec[0]
        dn_nd = nodes_spec[-1]
        up_nn = str(up_nd.get("node_number") or f"N{up_nd['node_idx']}")
        dn_nn = str(dn_nd.get("node_number") or f"N{dn_nd['node_idx']}")
        seg_meta = {
            "seg_id": f"{up_nn}->{dn_nn}",
            "up_valve_idx": int(up_nd["node_idx"]),
            "down_valve_idx": int(dn_nd["node_idx"]),
            "up_valve_number": up_nn,
            "down_valve_number": dn_nn,
            "phase_time_tr_s": round(tr_exact, 4),
            "total_length_m": round(total_len, 2),
            "min_pn_m": round(min_pn_m if math.isfinite(min_pn_m) else 160.0, 2),
        }
        return _solve_min_closing_time_core(
            solver=self,
            seg_meta=seg_meta,
            pipes_spec=pipes_spec,
            nodes_spec=nodes_spec,
            g=g,
            t_fast_s=t_fast_s,
            max_time_s=max_time_s,
            tol_s=tol_s,
            max_iters=max_iters,
            stage1_time_ratio=stage1_time_ratio,
            stage1_tau=stage1_tau,
            down_backpressure_hgl_m=down_backpressure_hgl_m if down_backpressure_hgl_m is not None else ctrl.get("down_backpressure_hgl_m"),
            valve_headloss_m=valve_headloss_m if valve_headloss_m is not None else ctrl.get("valve_headloss_m"),
            air_valve_enabled=air_valve_enabled,
            air_valve_set_fh_m=air_valve_set_fh_m,
            relief_valve_enabled=relief_valve_enabled,
            relief_set_fh_m=relief_set_fh_m if relief_set_fh_m is not None else ctrl.get("relief_set_fh_m"),
            rated_pressure_m=rated_pressure_m if rated_pressure_m is not None else ctrl.get("rated_pressure_m"),
            pump_params=pump_params if pump_params is not None else ctrl.get("pump_params"),
        )

    def solve_segment(
        self,
        model: Dict[str, Any],
        hyd_res: Dict[str, Any],
        up_valve_idx: Any,
        down_valve_idx: Any,
        terrain_bundle: Optional[Dict[str, Any]] = None,
        wh_params: Optional[Dict[str, float]] = None,
        *,
        operation: str = "close",
        action_time_s: float = 3.0,
        closure_mode: str = "linear",
        stage1_time_ratio: float = 0.30,
        stage1_tau: float = 0.30,
        sim_duration_s: Optional[float] = None,
        down_backpressure_hgl_m: Optional[float] = None,
        valve_headloss_m: Optional[float] = None,
        air_valve_enabled: bool = False,
        air_valve_set_fh_m: float = -1.5,
        relief_valve_enabled: bool = False,
        relief_set_fh_m: Optional[float] = None,
        rated_pressure_m: Optional[float] = None,
        pump_params: Optional[Dict[str, Any]] = None,
        compare_protection: bool = False,
        max_series_points: int = 400,
    ) -> Dict[str, Any]:
        """对指定“上游阀门井 → 下游阀门井”水锤段执行真实 1D MOC 瞬变求解与规范校核。"""
        seg, pipes_spec, nodes_spec, g = self._prepare_segment_specs(
            model,
            hyd_res,
            up_valve_idx=up_valve_idx,
            down_valve_idx=down_valve_idx,
            terrain_bundle=terrain_bundle,
            wh_params=wh_params,
        )

        res = self._run_moc_core(
            pipes_spec=pipes_spec,
            nodes_spec=nodes_spec,
            g=g,
            operation=operation,
            action_time_s=action_time_s,
            closure_mode=closure_mode,
            stage1_time_ratio=stage1_time_ratio,
            stage1_tau=stage1_tau,
            sim_duration_s=sim_duration_s,
            down_backpressure_hgl_m=down_backpressure_hgl_m,
            valve_headloss_m=valve_headloss_m,
            air_valve_enabled=air_valve_enabled,
            air_valve_set_fh_m=air_valve_set_fh_m,
            relief_valve_enabled=relief_valve_enabled,
            relief_set_fh_m=relief_set_fh_m,
            rated_pressure_m=rated_pressure_m,
            pump_params=pump_params,
            max_series_points=max_series_points,
        )
        res["segment"] = seg

        # 一键对比：无防护线性启闭基线 vs 当前防护/缓闭方案
        if compare_protection:
            base_res = self._run_moc_core(
                pipes_spec=pipes_spec,
                nodes_spec=nodes_spec,
                g=g,
                operation=operation,
                action_time_s=action_time_s,
                closure_mode="linear",
                stage1_time_ratio=stage1_time_ratio,
                stage1_tau=stage1_tau,
                sim_duration_s=res["operation_config"]["sim_duration_s"],
                down_backpressure_hgl_m=down_backpressure_hgl_m,
                valve_headloss_m=valve_headloss_m,
                air_valve_enabled=False,
                air_valve_set_fh_m=air_valve_set_fh_m,
                relief_valve_enabled=False,
                relief_set_fh_m=relief_set_fh_m,
                rated_pressure_m=rated_pressure_m,
                pump_params=pump_params,
                max_series_points=max_series_points,
            )
            bm = base_res["metrics"]
            pm = res["metrics"]
            base_surge = float(bm["moc_max_surge_m"])
            prot_surge = float(pm["moc_max_surge_m"])
            supp_m = float(bm["max_fh_m"]) - float(pm["max_fh_m"])
            supp_pct = ((base_surge - prot_surge) / base_surge * 100.0) if base_surge > 1e-6 else 0.0
            min_imp = float(pm["min_fh_m"]) - float(bm["min_fh_m"])
            res["protection_comparison"] = {
                "baseline": {
                    "closure_mode": "linear",
                    "air_valve_enabled": False,
                    "relief_valve_enabled": False,
                    "max_fh_m": bm["max_fh_m"],
                    "min_fh_m": bm["min_fh_m"],
                    "moc_max_surge_m": bm["moc_max_surge_m"],
                    "max_pn_utilization_pct": bm["max_pn_utilization_pct"],
                    "risk_level": base_res["compliance"]["risk_level"],
                    "overall_passed": base_res["compliance"]["overall_passed"],
                    "time_s": base_res["valve_time_series"]["time_s"],
                    "valve_fh_m": base_res["valve_time_series"]["valve_fh_m"],
                    "fh_max_m": base_res["spatial_profile"]["fh_max_m"],
                    "fh_min_m": base_res["spatial_profile"]["fh_min_m"],
                },
                "protected": {
                    "closure_mode": closure_mode,
                    "air_valve_enabled": bool(air_valve_enabled),
                    "relief_valve_enabled": bool(relief_valve_enabled),
                    "max_fh_m": pm["max_fh_m"],
                    "min_fh_m": pm["min_fh_m"],
                    "moc_max_surge_m": pm["moc_max_surge_m"],
                    "max_pn_utilization_pct": pm["max_pn_utilization_pct"],
                    "risk_level": res["compliance"]["risk_level"],
                    "overall_passed": res["compliance"]["overall_passed"],
                },
                "peak_suppression_m": round(supp_m, 3),
                "peak_suppression_pct": round(supp_pct, 2),
                "min_fh_improvement_m": round(min_imp, 3),
                "compliance_improved": bool(
                    (not base_res["compliance"]["overall_passed"]) and res["compliance"]["overall_passed"]
                ),
            }
        else:
            res["protection_comparison"] = None

        return res


def run_valve_water_hammer_moc(
    model: Dict[str, Any],
    hyd_res: Dict[str, Any],
    up_valve_idx: Any,
    down_valve_idx: Any,
    terrain_bundle: Optional[Dict[str, Any]] = None,
    wh_params: Optional[Dict[str, float]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """阀门井 → 阀门井 1D MOC 水锤过渡过程仿真便捷入口。"""
    return MOCWaterHammerSolver().solve_segment(
        model,
        hyd_res,
        up_valve_idx=up_valve_idx,
        down_valve_idx=down_valve_idx,
        terrain_bundle=terrain_bundle,
        wh_params=wh_params,
        **kwargs,
    )


# =============================================================================
# 8. 全网阀间水锤批量 MOC 排查与 GB/T 50265-2022 风险排序
# =============================================================================
def batch_screen_valve_segments(
    model: Dict[str, Any],
    hyd_res: Dict[str, Any],
    terrain_bundle: Optional[Dict[str, Any]] = None,
    wh_params: Optional[Dict[str, float]] = None,
    *,
    close_time_s: float = 3.0,
    operation: str = "close",
    closure_mode: str = "linear",
    stage1_time_ratio: float = 0.30,
    stage1_tau: float = 0.30,
    air_valve_enabled: bool = False,
    air_valve_set_fh_m: float = -1.5,
    relief_valve_enabled: bool = False,
    relief_set_fh_m: Optional[float] = None,
    rated_pressure_m: Optional[float] = None,
) -> Dict[str, Any]:
    """遍历全网全部相邻阀间水锤段执行 1D MOC 瞬变计算与 GB/T 50265-2022 规范排查，按风险等级排序汇总。"""
    t0 = time.perf_counter()
    valve_wells = list_valve_wells(model, hyd_res)
    segments = extract_valve_well_segments(
        model, hyd_res, wh_params=wh_params, terrain_bundle=terrain_bundle
    )
    solver = MOCWaterHammerSolver()

    rows: List[Dict[str, Any]] = []
    fail_cnt = warn_cnt = pass_cnt = 0
    direct_cnt = indirect_cnt = 0
    col_sep_cnt = exceed_pn_cnt = exceed_15_cnt = neg_4_cnt = neg_2_cnt = 0

    for seg in segments:
        moc_res = solver.solve_segment(
            model,
            hyd_res,
            up_valve_idx=seg["up_valve_idx"],
            down_valve_idx=seg["down_valve_idx"],
            terrain_bundle=terrain_bundle,
            wh_params=wh_params,
            operation=operation,
            action_time_s=close_time_s,
            closure_mode=closure_mode,
            stage1_time_ratio=stage1_time_ratio,
            stage1_tau=stage1_tau,
            air_valve_enabled=air_valve_enabled,
            air_valve_set_fh_m=air_valve_set_fh_m,
            relief_valve_enabled=relief_valve_enabled,
            relief_set_fh_m=relief_set_fh_m,
            rated_pressure_m=rated_pressure_m,
            compare_protection=False,
            max_series_points=40,
        )
        mt = moc_res["metrics"]
        comp = moc_res["compliance"]
        c1, c2, c3, c4 = comp["checks"][0], comp["checks"][1], comp["checks"][2], comp["checks"][3]

        r_level = comp["risk_level"]
        if r_level == "不满足规范":
            fail_cnt += 1
        elif r_level == "预警(需防护)":
            warn_cnt += 1
        else:
            pass_cnt += 1

        if mt["hammer_type"] == "direct":
            direct_cnt += 1
        elif mt["hammer_type"] == "indirect":
            indirect_cnt += 1

        if not c1["passed"]:
            exceed_15_cnt += 1
        if not c2["passed"]:
            exceed_pn_cnt += 1
        if not c3["passed"]:
            neg_4_cnt += 1
        if mt["min_fh_m"] < GB50265_THRESHOLDS["vacuum_warn_head_m"]:
            neg_2_cnt += 1
        if not c4["passed"]:
            col_sep_cnt += 1

        rows.append({
            "seg_id": seg["seg_id"],
            "up_valve_idx": seg["up_valve_idx"],
            "up_valve_number": seg["up_valve_number"],
            "down_valve_idx": seg["down_valve_idx"],
            "down_valve_number": seg["down_valve_number"],
            "pipe_count": seg["pipe_count"],
            "pipe_pis": seg["pipe_pis"],
            "total_length_m": seg["total_length_m"],
            "phase_time_tr_s": mt["phase_time_tr_s"],
            "wave_speed_eq_ms": seg["wave_speed_eq_ms"],
            "valve_steady_vel_ms": seg["valve_steady_vel_ms"],
            "valve_steady_q_ls": seg["valve_steady_q_ls"],
            "steady_fh_up_m": seg["steady_fh_up_m"],
            "steady_fh_down_m": seg["steady_fh_down_m"],
            "min_pn_m": seg["min_pn_m"],
            "hammer_type": mt["hammer_type"],
            "hammer_type_zh": mt["hammer_type_zh"],
            "joukowsky_dh_m": mt["joukowsky_dh_m"],
            "moc_max_surge_m": mt["moc_max_surge_m"],
            "peak_reduction_pct": mt["peak_reduction_pct"],
            "max_fh_m": mt["max_fh_m"],
            "min_fh_m": mt["min_fh_m"],
            "max_pn_utilization_pct": mt["max_pn_utilization_pct"],
            "rated_pressure_m": comp["rated_pressure_m"],
            "rated_pressure_source": comp["rated_pressure_source"],
            "rated_ratio": c1["measured_ratio"],
            "column_separation_detected": mt["column_separation_detected"],
            "exceeds_pn": not c2["passed"],
            "exceeds_rated_15": not c1["passed"],
            "below_minus4": not c3["passed"],
            "below_minus2": mt["min_fh_m"] < GB50265_THRESHOLDS["vacuum_warn_head_m"],
            "risk_level": r_level,
            "overall_passed": comp["overall_passed"],
            "summary_zh": comp["summary_zh"],
            "max_wave_speed_adj_pct": moc_res["grid_info"]["max_wave_speed_adj_pct"],
        })

    rank_map = {"不满足规范": 2, "预警(需防护)": 1, "满足规范": 0}
    rows.sort(
        key=lambda r: (
            rank_map.get(r["risk_level"], 0),
            1 if r["column_separation_detected"] else 0,
            r["max_pn_utilization_pct"],
            r["moc_max_surge_m"],
        ),
        reverse=True,
    )

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return {
        "params": {
            "close_time_s": float(close_time_s),
            "operation": operation,
            "closure_mode": closure_mode,
            "stage1_time_ratio": float(stage1_time_ratio),
            "stage1_tau": float(stage1_tau),
            "air_valve_enabled": bool(air_valve_enabled),
            "air_valve_set_fh_m": float(air_valve_set_fh_m),
            "relief_valve_enabled": bool(relief_valve_enabled),
            "relief_set_fh_m": relief_set_fh_m,
            "rated_pressure_m": rated_pressure_m,
        },
        "summary": {
            "total_valve_wells": len(valve_wells),
            "total_segments": len(rows),
            "fail_count": fail_cnt,
            "warn_count": warn_cnt,
            "pass_count": pass_cnt,
            "direct_hammer_count": direct_cnt,
            "indirect_hammer_count": indirect_cnt,
            "column_separation_count": col_sep_cnt,
            "exceed_pn_count": exceed_pn_cnt,
            "exceed_rated_15_count": exceed_15_cnt,
            "neg_below_minus4_count": neg_4_cnt,
            "neg_below_minus2_count": neg_2_cnt,
            "max_surge_m": max((r["moc_max_surge_m"] for r in rows), default=0.0),
            "max_fh_m": max((r["max_fh_m"] for r in rows), default=0.0),
            "min_fh_m": min((r["min_fh_m"] for r in rows), default=0.0),
            "elapsed_ms": round(elapsed_ms, 2),
        },
        "segments": rows,
    }


# =============================================================================
# 9. 单段 & 全网“最短安全关闭时间反算”引擎（线性关闭 vs GB/T 50265 第 10.4.4 条两阶段缓闭）
# =============================================================================
def _extract_mode_diag(moc_res: Dict[str, Any]) -> Dict[str, Any]:
    """从单次 MOC 求解结果提取反算诊断关键字段。"""
    mt = moc_res["metrics"]
    comp = moc_res["compliance"]
    checks = comp.get("checks") or []
    c1 = checks[0] if checks else {}
    failed_checks = [str(c.get("name", "")) for c in checks if not c.get("passed", True)]
    return {
        "verified_passed": bool(comp.get("overall_passed", False)),
        "max_fh_m": float(mt.get("max_fh_m", 0.0)),
        "min_fh_m": float(mt.get("min_fh_m", 0.0)),
        "moc_max_surge_m": float(mt.get("moc_max_surge_m", 0.0)),
        "max_pn_utilization_pct": float(mt.get("max_pn_utilization_pct", 0.0)),
        "rated_ratio": float(c1.get("measured_ratio", 0.0)),
        "risk_level": str(comp.get("risk_level", "")),
        "failed_checks": failed_checks,
    }


def _bisect_single_mode(
    *,
    solver: MOCWaterHammerSolver,
    pipes_spec: List[Dict[str, Any]],
    nodes_spec: List[Dict[str, Any]],
    g: float,
    tr_exact: float,
    closure_mode: str,
    t_fast_s: float,
    max_time_s: float,
    tol_s: float,
    max_iters: int,
    stage1_time_ratio: float,
    stage1_tau: float,
    down_backpressure_hgl_m: Optional[float],
    valve_headloss_m: Optional[float],
    air_valve_enabled: bool,
    air_valve_set_fh_m: float,
    relief_valve_enabled: bool,
    relief_set_fh_m: Optional[float],
    rated_pressure_m: Optional[float],
    pump_params: Optional[Dict[str, Any]],
    pre_fast_res: Optional[Dict[str, Any]] = None,
    hint_upper_s: Optional[float] = None,
) -> Dict[str, Any]:
    """针对单一关阀规律（linear 或 two_stage）执行最短安全关闭时间二分反算与 MOC 终验。"""
    t_fast = max(0.05, float(t_fast_s))
    t_max = max(t_fast + 0.5, float(max_time_s))
    mode_zh = "两阶段缓闭" if closure_mode == "two_stage" else "单阶段线性关闭"

    def _eval(t_s: float, *, full_duration: bool = False) -> Dict[str, Any]:
        dur_s = None if full_duration else min(180.0, max(float(t_s) + 4.0 * tr_exact, 6.0 * tr_exact, 2.0))
        return solver._run_moc_core(
            pipes_spec=pipes_spec,
            nodes_spec=nodes_spec,
            g=g,
            operation="close",
            action_time_s=float(t_s),
            closure_mode=closure_mode,
            stage1_time_ratio=stage1_time_ratio,
            stage1_tau=stage1_tau,
            sim_duration_s=dur_s,
            down_backpressure_hgl_m=down_backpressure_hgl_m,
            valve_headloss_m=valve_headloss_m,
            air_valve_enabled=air_valve_enabled,
            air_valve_set_fh_m=air_valve_set_fh_m,
            relief_valve_enabled=relief_valve_enabled,
            relief_set_fh_m=relief_set_fh_m,
            rated_pressure_m=rated_pressure_m,
            pump_params=pump_params,
            max_series_points=40,
        )

    iters = 0
    if pre_fast_res is not None:
        res_fast = pre_fast_res
    else:
        res_fast = _eval(t_fast)
        iters += 1

    base_meta: Dict[str, Any] = {"closure_mode": closure_mode}
    if closure_mode == "two_stage":
        base_meta["stage1_time_ratio"] = round(float(stage1_time_ratio), 4)
        base_meta["stage1_tau"] = round(float(stage1_tau), 4)

    # 情况 1：t_fast（默认 0.5s）已满足全部 4 项规范红线
    if res_fast["compliance"]["overall_passed"]:
        diag = _extract_mode_diag(res_fast)
        rec_t = round(max(1.0, math.ceil(tr_exact * 1.1 * 2.0) / 2.0), 1)
        return {
            **base_meta,
            "status": "already_pass_at_fast",
            "min_time_s": round(t_fast, 2),
            "recommended_min_time_s": rec_t,
            "reason_zh": (
                f"{t_fast:g}s 瞬关亦满足规范红线（最高自由水头 {diag['max_fh_m']:.2f}m，最低 {diag['min_fh_m']:.2f}m，"
                f"PN利用率 {diag['max_pn_utilization_pct']:.1f}%）；建议工程最短操作时间不快于 {rec_t:g}s"
                f"（略超 1 倍相长 Tr={tr_exact:.2f}s 以避免直接水锤冲击）。"
            ),
            **diag,
            "iterations": iters,
        }

    # 情况 2：检查上界是否可解（若有来自 linear 的更紧上界提示，优先探测以提速提精）
    lo = t_fast
    hi = t_max
    res_hi: Optional[Dict[str, Any]] = None

    if hint_upper_s is not None and t_fast + 1e-6 < float(hint_upper_s) < t_max - 1e-6:
        res_hint = _eval(float(hint_upper_s))
        iters += 1
        if res_hint["compliance"]["overall_passed"]:
            hi = float(hint_upper_s)
            res_hi = res_hint
        else:
            lo = float(hint_upper_s)

    if res_hi is None:
        res_max = _eval(t_max)
        iters += 1
        if not res_max["compliance"]["overall_passed"]:
            diag = _extract_mode_diag(res_max)
            return {
                **base_meta,
                "status": "unsolvable_by_time",
                "min_time_s": None,
                "recommended_min_time_s": None,
                "reason_zh": (
                    f"即使延长关阀至 {t_max:g}s 仍不满足（通常因稳态压力或静压已逼近/超过限值），"
                    f"仅靠延长关阀时间无法解决，需增设减压阀、水锤泄压阀或提高管材压力等级。"
                ),
                **diag,
                "iterations": iters,
            }
        hi = t_max
        res_hi = res_max

    # 情况 3：在 [lo, hi] 内二分搜索（精度 tol_s=0.2s 或 <= max_iters=10 次迭代）
    bisect_steps = 0
    while bisect_steps < int(max_iters) and (hi - lo) > float(tol_s):
        mid = 0.5 * (lo + hi)
        res_mid = _eval(mid)
        iters += 1
        bisect_steps += 1
        if res_mid["compliance"]["overall_passed"]:
            hi = mid
            res_hi = res_mid
        else:
            lo = mid

    # 向上取整至 0.5s 工程安全值，并执行最终一次全时长 MOC 复核确保 100% 通过
    t_sol = round(math.ceil(hi * 2.0 - 1e-9) / 2.0, 1)
    t_sol = min(round(t_max, 1), max(round(t_fast, 1), t_sol))

    res_ver = _eval(t_sol, full_duration=True)
    iters += 1
    guard_steps = 0
    while not res_ver["compliance"]["overall_passed"] and t_sol + 0.5 <= t_max + 1e-9 and guard_steps < 8:
        t_sol = round(t_sol + 0.5, 1)
        res_ver = _eval(t_sol, full_duration=True)
        iters += 1
        guard_steps += 1
    if not res_ver["compliance"]["overall_passed"]:
        t_sol = round(t_max, 1)
        res_ver = res_hi

    diag = _extract_mode_diag(res_ver)
    rec_t = round(max(t_sol, math.ceil(t_sol * 1.1 * 2.0) / 2.0), 1)
    return {
        **base_meta,
        "status": "solvable",
        "min_time_s": t_sol,
        "recommended_min_time_s": rec_t,
        "reason_zh": (
            f"经 MOC 二分反算并终验通过，{mode_zh}最短安全关阀时间为 {t_sol:g}s"
            f"（最高自由水头 {diag['max_fh_m']:.2f}m，最低 {diag['min_fh_m']:.2f}m，PN利用率 {diag['max_pn_utilization_pct']:.1f}%）；"
            f"建议运维按 {rec_t:g}s（含 10% 工程安全裕度）执行。"
        ),
        **diag,
        "iterations": iters,
    }


def _solve_min_closing_time_core(
    *,
    solver: MOCWaterHammerSolver,
    seg_meta: Dict[str, Any],
    pipes_spec: List[Dict[str, Any]],
    nodes_spec: List[Dict[str, Any]],
    g: float,
    t_fast_s: float = 0.5,
    max_time_s: float = 120.0,
    tol_s: float = 0.2,
    max_iters: int = 10,
    stage1_time_ratio: float = 0.30,
    stage1_tau: float = 0.30,
    down_backpressure_hgl_m: Optional[float] = None,
    valve_headloss_m: Optional[float] = None,
    air_valve_enabled: bool = False,
    air_valve_set_fh_m: float = -1.5,
    relief_valve_enabled: bool = False,
    relief_set_fh_m: Optional[float] = None,
    rated_pressure_m: Optional[float] = None,
    pump_params: Optional[Dict[str, Any]] = None,
    pre_fast_linear_res: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """单段最短安全关闭时间反算核心实现（同时求解 linear 与 two_stage）。"""
    t0 = time.perf_counter()
    tr_exact = float(seg_meta["phase_time_tr_s"])

    linear_res = _bisect_single_mode(
        solver=solver,
        pipes_spec=pipes_spec,
        nodes_spec=nodes_spec,
        g=g,
        tr_exact=tr_exact,
        closure_mode="linear",
        t_fast_s=t_fast_s,
        max_time_s=max_time_s,
        tol_s=tol_s,
        max_iters=max_iters,
        stage1_time_ratio=stage1_time_ratio,
        stage1_tau=stage1_tau,
        down_backpressure_hgl_m=down_backpressure_hgl_m,
        valve_headloss_m=valve_headloss_m,
        air_valve_enabled=air_valve_enabled,
        air_valve_set_fh_m=air_valve_set_fh_m,
        relief_valve_enabled=relief_valve_enabled,
        relief_set_fh_m=relief_set_fh_m,
        rated_pressure_m=rated_pressure_m,
        pump_params=pump_params,
        pre_fast_res=pre_fast_linear_res,
        hint_upper_s=None,
    )

    hint_up = linear_res["min_time_s"] if linear_res["status"] == "solvable" else None
    two_stage_res = _bisect_single_mode(
        solver=solver,
        pipes_spec=pipes_spec,
        nodes_spec=nodes_spec,
        g=g,
        tr_exact=tr_exact,
        closure_mode="two_stage",
        t_fast_s=t_fast_s,
        max_time_s=max_time_s,
        tol_s=tol_s,
        max_iters=max_iters,
        stage1_time_ratio=stage1_time_ratio,
        stage1_tau=stage1_tau,
        down_backpressure_hgl_m=down_backpressure_hgl_m,
        valve_headloss_m=valve_headloss_m,
        air_valve_enabled=air_valve_enabled,
        air_valve_set_fh_m=air_valve_set_fh_m,
        relief_valve_enabled=relief_valve_enabled,
        relief_set_fh_m=relief_set_fh_m,
        rated_pressure_m=rated_pressure_m,
        pump_params=pump_params,
        pre_fast_res=None,
        hint_upper_s=hint_up,
    )

    lin_t = linear_res["min_time_s"]
    two_t = two_stage_res["min_time_s"]
    if lin_t is not None and two_t is not None:
        saving_s: Optional[float] = round(lin_t - two_t, 2)
        saving_pct: Optional[float] = round((lin_t - two_t) / lin_t * 100.0, 2) if lin_t > 1e-9 else 0.0
    else:
        saving_s = None
        saving_pct = None

    seg_label = f"{seg_meta['up_valve_number']} → {seg_meta['down_valve_number']}"
    if linear_res["status"] == "already_pass_at_fast" and two_stage_res["status"] == "already_pass_at_fast":
        summary_zh = (
            f"阀间段 {seg_label}（Tr={tr_exact:.2f}s）：{t_fast_s:g}s 瞬关亦满足 GB/T 50265-2022 全部规范红线；"
            f"工程上建议最短关阀时间不快于 {linear_res['recommended_min_time_s']:g}s（避免直接水锤冲击）。"
        )
    elif linear_res["status"] == "unsolvable_by_time" and two_stage_res["status"] == "unsolvable_by_time":
        summary_zh = (
            f"阀间段 {seg_label}（Tr={tr_exact:.2f}s）：即使延长关阀至 {max_time_s:g}s 仍不满足规范红线，"
            f"仅靠延长关阀时间无法解决，需增设减压阀、水锤泄压阀或提高管材压力等级。"
        )
    else:
        lin_desc = f"{lin_t:g}s（推荐 {linear_res['recommended_min_time_s']:g}s）" if lin_t is not None else f">{max_time_s:g}s(不可解)"
        two_desc = f"{two_t:g}s（推荐 {two_stage_res['recommended_min_time_s']:g}s）" if two_t is not None else f">{max_time_s:g}s(不可解)"
        save_note = f"，两阶段缓闭可缩短关阀时间 {saving_s:g}s（{saving_pct:.1f}%）" if (saving_s is not None and saving_s > 0.0) else ""
        summary_zh = (
            f"阀间段 {seg_label}（Tr={tr_exact:.2f}s）：单阶段线性最短安全关阀 {lin_desc}，"
            f"GB/T 50265 第 10.4.4 条两阶段缓闭最短安全关阀 {two_desc}{save_note}。"
        )

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return {
        "seg_id": seg_meta["seg_id"],
        "up_valve_idx": seg_meta["up_valve_idx"],
        "down_valve_idx": seg_meta["down_valve_idx"],
        "up_valve_number": seg_meta["up_valve_number"],
        "down_valve_number": seg_meta["down_valve_number"],
        "phase_time_tr_s": round(tr_exact, 4),
        "total_length_m": seg_meta.get("total_length_m"),
        "min_pn_m": seg_meta.get("min_pn_m"),
        "t_fast_s": round(float(t_fast_s), 2),
        "max_time_s": round(float(max_time_s), 2),
        "linear": linear_res,
        "two_stage": two_stage_res,
        "time_saving_s": saving_s,
        "time_saving_pct": saving_pct,
        "summary_zh": summary_zh,
        "elapsed_ms": round(elapsed_ms, 2),
    }


def solve_min_closing_time(
    model: Dict[str, Any],
    hyd_res: Dict[str, Any],
    up_valve_idx: Any,
    down_valve_idx: Any,
    terrain_bundle: Optional[Dict[str, Any]] = None,
    wh_params: Optional[Dict[str, float]] = None,
    *,
    t_fast_s: float = 0.5,
    max_time_s: float = 120.0,
    tol_s: float = 0.2,
    max_iters: int = 10,
    stage1_time_ratio: float = 0.30,
    stage1_tau: float = 0.30,
    down_backpressure_hgl_m: Optional[float] = None,
    valve_headloss_m: Optional[float] = None,
    air_valve_enabled: bool = False,
    air_valve_set_fh_m: float = -1.5,
    relief_valve_enabled: bool = False,
    relief_set_fh_m: Optional[float] = None,
    rated_pressure_m: Optional[float] = None,
    pump_params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """对指定“上游阀门井 → 下游阀门井”水锤段反算单阶段线性关闭与两阶段缓闭的最短安全关闭时间。"""
    solver = MOCWaterHammerSolver()
    seg, pipes_spec, nodes_spec, g = solver._prepare_segment_specs(
        model,
        hyd_res,
        up_valve_idx=up_valve_idx,
        down_valve_idx=down_valve_idx,
        terrain_bundle=terrain_bundle,
        wh_params=wh_params,
    )
    return _solve_min_closing_time_core(
        solver=solver,
        seg_meta=seg,
        pipes_spec=pipes_spec,
        nodes_spec=nodes_spec,
        g=g,
        t_fast_s=t_fast_s,
        max_time_s=max_time_s,
        tol_s=tol_s,
        max_iters=max_iters,
        stage1_time_ratio=stage1_time_ratio,
        stage1_tau=stage1_tau,
        down_backpressure_hgl_m=down_backpressure_hgl_m,
        valve_headloss_m=valve_headloss_m,
        air_valve_enabled=air_valve_enabled,
        air_valve_set_fh_m=air_valve_set_fh_m,
        relief_valve_enabled=relief_valve_enabled,
        relief_set_fh_m=relief_set_fh_m,
        rated_pressure_m=rated_pressure_m,
        pump_params=pump_params,
    )


def solve_network_min_closing_time(
    model: Dict[str, Any],
    hyd_res: Dict[str, Any],
    terrain_bundle: Optional[Dict[str, Any]] = None,
    wh_params: Optional[Dict[str, float]] = None,
    *,
    t_fast_s: float = 0.5,
    max_time_s: float = 120.0,
    tol_s: float = 0.2,
    max_iters: int = 10,
    stage1_time_ratio: float = 0.30,
    stage1_tau: float = 0.30,
    air_valve_enabled: bool = False,
    air_valve_set_fh_m: float = -1.5,
    relief_valve_enabled: bool = False,
    relief_set_fh_m: Optional[float] = None,
    rated_pressure_m: Optional[float] = None,
) -> Dict[str, Any]:
    """遍历全网全部相邻阀间水锤段，快速筛选并二分反算最短安全关闭时间（线性 vs 两阶段缓闭）。"""
    t0 = time.perf_counter()
    t_fast = max(0.05, float(t_fast_s))
    t_max = max(t_fast + 0.5, float(max_time_s))

    valve_wells = list_valve_wells(model, hyd_res)
    segments = extract_valve_well_segments(
        model, hyd_res, wh_params=wh_params, terrain_bundle=terrain_bundle
    )
    profile_map = _extract_pipe_profile_map(terrain_bundle)
    solver = MOCWaterHammerSolver()

    rows: List[Dict[str, Any]] = []
    already_pass_cnt = 0
    solvable_cnt = 0
    unsolvable_cnt = 0
    max_tr = 0.0

    for seg in segments:
        seg_meta, pipes_spec, nodes_spec, g = solver._prepare_segment_specs(
            model,
            hyd_res,
            up_valve_idx=seg["up_valve_idx"],
            down_valve_idx=seg["down_valve_idx"],
            terrain_bundle=terrain_bundle,
            wh_params=wh_params,
            _profile_map=profile_map,
            _precomputed_seg=seg,
        )
        tr_s = float(seg_meta["phase_time_tr_s"])
        if tr_s > max_tr:
            max_tr = tr_s

        # 第一步：用 t_fast=0.5s 跑一次快速线性检查，通过的直接记为 already_pass_at_fast（97 段总计 < 2s）
        fast_dur_s = min(180.0, max(t_fast + 4.0 * tr_s, 6.0 * tr_s, 2.0))
        res_fast = solver._run_moc_core(
            pipes_spec=pipes_spec,
            nodes_spec=nodes_spec,
            g=g,
            operation="close",
            action_time_s=t_fast,
            closure_mode="linear",
            stage1_time_ratio=stage1_time_ratio,
            stage1_tau=stage1_tau,
            sim_duration_s=fast_dur_s,
            down_backpressure_hgl_m=None,
            valve_headloss_m=None,
            air_valve_enabled=air_valve_enabled,
            air_valve_set_fh_m=air_valve_set_fh_m,
            relief_valve_enabled=relief_valve_enabled,
            relief_set_fh_m=relief_set_fh_m,
            rated_pressure_m=rated_pressure_m,
            pump_params=None,
            max_series_points=40,
        )

        if res_fast["compliance"]["overall_passed"]:
            diag = _extract_mode_diag(res_fast)
            rec_t = round(max(1.0, math.ceil(tr_s * 1.1 * 2.0) / 2.0), 1)
            reason = (
                f"{t_fast:g}s 瞬关亦满足规范红线（最高自由水头 {diag['max_fh_m']:.2f}m，最低 {diag['min_fh_m']:.2f}m，"
                f"PN利用率 {diag['max_pn_utilization_pct']:.1f}%）；建议工程最短操作时间不快于 {rec_t:g}s。"
            )
            lin_info: Dict[str, Any] = {
                "closure_mode": "linear",
                "status": "already_pass_at_fast",
                "min_time_s": round(t_fast, 2),
                "recommended_min_time_s": rec_t,
                "reason_zh": reason,
                **diag,
                "iterations": 1,
            }
            two_info: Dict[str, Any] = {
                "closure_mode": "two_stage",
                "stage1_time_ratio": round(float(stage1_time_ratio), 4),
                "stage1_tau": round(float(stage1_tau), 4),
                "status": "already_pass_at_fast",
                "min_time_s": round(t_fast, 2),
                "recommended_min_time_s": rec_t,
                "reason_zh": reason,
                **diag,
                "iterations": 0,
            }
            seg_status = "already_pass_at_fast"
            already_pass_cnt += 1
        else:
            solved = _solve_min_closing_time_core(
                solver=solver,
                seg_meta=seg_meta,
                pipes_spec=pipes_spec,
                nodes_spec=nodes_spec,
                g=g,
                t_fast_s=t_fast,
                max_time_s=t_max,
                tol_s=tol_s,
                max_iters=max_iters,
                stage1_time_ratio=stage1_time_ratio,
                stage1_tau=stage1_tau,
                air_valve_enabled=air_valve_enabled,
                air_valve_set_fh_m=air_valve_set_fh_m,
                relief_valve_enabled=relief_valve_enabled,
                relief_set_fh_m=relief_set_fh_m,
                rated_pressure_m=rated_pressure_m,
                pre_fast_linear_res=res_fast,
            )
            lin_info = solved["linear"]
            two_info = solved["two_stage"]
            if lin_info["status"] == "unsolvable_by_time" and two_info["status"] == "unsolvable_by_time":
                seg_status = "unsolvable_by_time"
                unsolvable_cnt += 1
            elif lin_info["status"] == "unsolvable_by_time":
                seg_status = "unsolvable_by_time"
                unsolvable_cnt += 1
            else:
                seg_status = "solvable"
                solvable_cnt += 1

        rows.append({
            "seg_id": seg_meta["seg_id"],
            "up_valve_idx": seg_meta["up_valve_idx"],
            "down_valve_idx": seg_meta["down_valve_idx"],
            "up_valve_number": seg_meta["up_valve_number"],
            "down_valve_number": seg_meta["down_valve_number"],
            "pipe_count": seg_meta["pipe_count"],
            "total_length_m": seg_meta["total_length_m"],
            "phase_time_tr_s": round(tr_s, 4),
            "min_pn_m": seg_meta["min_pn_m"],
            "status": seg_status,
            "linear_status": lin_info["status"],
            "linear_min_time_s": lin_info["min_time_s"],
            "linear_recommended_s": lin_info["recommended_min_time_s"],
            "two_stage_status": two_info["status"],
            "two_stage_min_time_s": two_info["min_time_s"],
            "two_stage_recommended_s": two_info["recommended_min_time_s"],
            "max_fh_m": lin_info["max_fh_m"],
            "min_fh_m": lin_info["min_fh_m"],
            "moc_max_surge_m": lin_info["moc_max_surge_m"],
            "max_pn_utilization_pct": lin_info["max_pn_utilization_pct"],
            "rated_ratio": lin_info["rated_ratio"],
            "risk_level": lin_info["risk_level"],
            "reason_zh": lin_info["reason_zh"],
            "linear": lin_info,
            "two_stage": two_info,
        })

    # 排序：unsolvable > solvable(min_time降序) > already_pass(PN利用率降序)
    status_rank = {"unsolvable_by_time": 2, "solvable": 1, "already_pass_at_fast": 0}
    rows.sort(
        key=lambda r: (
            status_rank.get(r["status"], 0),
            float(r["linear_min_time_s"] if r["linear_min_time_s"] is not None else (r["two_stage_min_time_s"] or 0.0)),
            float(r["max_pn_utilization_pct"]),
        ),
        reverse=True,
    )

    lin_solvable = [r for r in rows if r["linear_min_time_s"] is not None]
    two_solvable = [r for r in rows if r["two_stage_min_time_s"] is not None]
    unsolvable_segs = [
        {
            "seg_id": r["seg_id"],
            "up_valve_idx": r["up_valve_idx"],
            "down_valve_idx": r["down_valve_idx"],
            "up_valve_number": r["up_valve_number"],
            "down_valve_number": r["down_valve_number"],
            "phase_time_tr_s": r["phase_time_tr_s"],
            "max_pn_utilization_pct": r["max_pn_utilization_pct"],
            "rated_ratio": r["rated_ratio"],
            "reason_zh": r["reason_zh"],
        }
        for r in rows
        if r["status"] == "unsolvable_by_time"
    ]

    if lin_solvable:
        gov_lin_row = max(
            lin_solvable,
            key=lambda r: (float(r["linear_min_time_s"]), float(r["phase_time_tr_s"]), float(r["max_pn_utilization_pct"])),
        )
        network_min_linear_s: Optional[float] = float(gov_lin_row["linear_min_time_s"])
        governing_linear_segment: Optional[Dict[str, Any]] = {
            "seg_id": gov_lin_row["seg_id"],
            "up_valve_idx": gov_lin_row["up_valve_idx"],
            "down_valve_idx": gov_lin_row["down_valve_idx"],
            "up_valve_number": gov_lin_row["up_valve_number"],
            "down_valve_number": gov_lin_row["down_valve_number"],
            "min_time_s": gov_lin_row["linear_min_time_s"],
            "recommended_min_time_s": gov_lin_row["linear_recommended_s"],
            "phase_time_tr_s": gov_lin_row["phase_time_tr_s"],
            "max_pn_utilization_pct": gov_lin_row["max_pn_utilization_pct"],
            "status": gov_lin_row["linear_status"],
        }
    else:
        network_min_linear_s = None
        governing_linear_segment = None

    if two_solvable:
        gov_two_row = max(
            two_solvable,
            key=lambda r: (float(r["two_stage_min_time_s"]), float(r["phase_time_tr_s"]), float(r["max_pn_utilization_pct"])),
        )
        network_min_two_stage_s: Optional[float] = float(gov_two_row["two_stage_min_time_s"])
        governing_two_stage_segment: Optional[Dict[str, Any]] = {
            "seg_id": gov_two_row["seg_id"],
            "up_valve_idx": gov_two_row["up_valve_idx"],
            "down_valve_idx": gov_two_row["down_valve_idx"],
            "up_valve_number": gov_two_row["up_valve_number"],
            "down_valve_number": gov_two_row["down_valve_number"],
            "min_time_s": gov_two_row["two_stage_min_time_s"],
            "recommended_min_time_s": gov_two_row["two_stage_recommended_s"],
            "phase_time_tr_s": gov_two_row["phase_time_tr_s"],
            "max_pn_utilization_pct": gov_two_row["max_pn_utilization_pct"],
            "status": gov_two_row["two_stage_status"],
        }
    else:
        network_min_two_stage_s = None
        governing_two_stage_segment = None

    rec_candidates = [1.0, math.ceil(max_tr * 1.1 * 2.0) / 2.0]
    for r in rows:
        if r["linear_recommended_s"] is not None:
            rec_candidates.append(float(r["linear_recommended_s"]))
    recommended_uniform_time_s = round(max(rec_candidates), 1)

    if unsolvable_cnt == 0 and solvable_cnt == 0:
        summary_zh = (
            f"全网共 {len(rows)} 个相邻阀间水锤段，全部在 {t_fast:g}s 瞬关基准下即满足 GB/T 50265-2022 全部规范红线"
            f"（全网最短安全关阀：线性 {network_min_linear_s:g}s / 两阶段 {network_min_two_stage_s:g}s）；"
            f"综合全网最大相长 Tr_max={max_tr:.2f}s，推荐运维统一关阀时间 ≥ {recommended_uniform_time_s:g}s（避免直接水锤冲击）。"
        )
    elif unsolvable_cnt == 0:
        gov_id = governing_linear_segment["seg_id"] if governing_linear_segment else "-"
        summary_zh = (
            f"全网共 {len(rows)} 个相邻阀间水锤段：{already_pass_cnt} 段 {t_fast:g}s 瞬关即通过，{solvable_cnt} 段经二分反算可解，0 段不可解；"
            f"全网最短安全关阀时间：线性 {network_min_linear_s:g}s / 两阶段缓闭 {network_min_two_stage_s:g}s（控制段 {gov_id}），"
            f"推荐全网统一运维关阀时间 ≥ {recommended_uniform_time_s:g}s。"
        )
    else:
        lin_txt = f"{network_min_linear_s:g}s" if network_min_linear_s is not None else "无"
        two_txt = f"{network_min_two_stage_s:g}s" if network_min_two_stage_s is not None else "无"
        unsolv_names = "、".join(u["seg_id"] for u in unsolvable_segs[:3])
        if len(unsolvable_segs) > 3:
            unsolv_names += f" 等 {len(unsolvable_segs)} 段"
        summary_zh = (
            f"全网共 {len(rows)} 个相邻阀间水锤段：{already_pass_cnt} 段 {t_fast:g}s 即通过，{solvable_cnt} 段可解，"
            f"{unsolvable_cnt} 段延长至 {t_max:g}s 仍不可解（{unsolv_names}，需增设减压阀/泄压阀或提高管材等级）；"
            f"其余可解段最短安全关阀：线性 {lin_txt} / 两阶段 {two_txt}，推荐全网统一关阀时间 ≥ {recommended_uniform_time_s:g}s。"
        )

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return {
        "params": {
            "t_fast_s": round(t_fast, 2),
            "max_time_s": round(t_max, 2),
            "tol_s": float(tol_s),
            "max_iters": int(max_iters),
            "stage1_time_ratio": float(stage1_time_ratio),
            "stage1_tau": float(stage1_tau),
            "air_valve_enabled": bool(air_valve_enabled),
            "air_valve_set_fh_m": float(air_valve_set_fh_m),
            "relief_valve_enabled": bool(relief_valve_enabled),
            "relief_set_fh_m": relief_set_fh_m,
            "rated_pressure_m": rated_pressure_m,
        },
        "total_valve_wells": len(valve_wells),
        "total_segments": len(rows),
        "already_pass_count": already_pass_cnt,
        "solvable_count": solvable_cnt,
        "unsolvable_count": unsolvable_cnt,
        "max_phase_time_tr_s": round(max_tr, 4),
        "network_min_linear_s": network_min_linear_s,
        "network_min_two_stage_s": network_min_two_stage_s,
        "recommended_uniform_time_s": recommended_uniform_time_s,
        "governing_linear_segment": governing_linear_segment,
        "governing_two_stage_segment": governing_two_stage_segment,
        "unsolvable_segments": unsolvable_segs,
        "segments": rows,
        "summary_zh": summary_zh,
        "elapsed_ms": round(elapsed_ms, 2),
    }
