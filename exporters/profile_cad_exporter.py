"""供水管网纵断面高保真 CAD 成图引擎与标准数据导出器。

支持两大能力体系：
1. **高保真施工图级 CAD 成图（A2 / A3 自动分幅 + 全网按图面序不重复成套排布 + 双段断开斑马标尺 + 原生 .dwg）**：
   - `build_full_network_line_profiles`：全网互斥管线拆分（主管第 1 行，全部支管按分叉点距起点累计距离升序换行排布，0 重复、0 遗漏）
   - `export_full_network_cad`：输出完整套图 `.dxf` / 原生 `.dwg`（100% 对齐国标给水纵断面施工图图层/样式/线型/图块/符号体系，标题栏留空，底栏纠正为“管道桩号”）
   - `export_profile_dwg`：单条路径高保真 A2/A3 分幅 `.dwg` 导出
   - `convert_dxf_to_dwg`：无头调用本机 `accoreconsole.exe` 将 `.dxf` 转为原生 AutoCAD 2013 `.dwg`
2. **向后兼容工程数据导出接口**：
   - `export_profile` / `export_profile_json` / `export_profile_csv` / `export_profile_dxf` / `export_profile_dwg_script`
   - `DwgProfileGeneratorHook`
"""

from __future__ import annotations

import csv
import json
import math
import re
import shutil
import subprocess
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import ezdxf
from ezdxf.document import Drawing

from engine.hydraulics import solve_hydraulics
from .profile_cad_blocks import (
    DEFAULT_REF_HEAD_M,
    HEADER_ROWS,
    PAPER_SPECS,
    PROFILE_CURVE_DEFS,
    PROFILE_ROW_DEFS,
    PROFILE_ROW_DEF_MAP,
    ZDM_LAYERS,
    compute_header_layout,
    create_zdm_document,
    get_paper_spec,
    normalize_profile_config,
)

WORKBENCH_DIR = Path(__file__).resolve().parent.parent
DEFAULT_EXPORTS_DIR = WORKBENCH_DIR / "exports"

PROFILE_SCHEMA_VERSION = "profile_schema_v1"

# 向后兼容：旧版轻量单路径 DXF 导出保留原 7 层结构，确保既有单元测试零破坏
DXF_LAYERS: Dict[str, Dict[str, Any]] = {
    "ZDM_原地面线": {"color": 3, "linetype": "Continuous"},
    "ZDM_管中心线": {"color": 5, "linetype": "Continuous"},
    "ZDM_动水压线": {"color": 1, "linetype": "Continuous"},
    "ZDM_静水压线": {"color": 6, "linetype": "DASHED"},
    "ZDM_井室桩号标注": {"color": 7, "linetype": "Continuous"},
    "ZDM_隐患告警": {"color": 30, "linetype": "Continuous"},
    "ZDM_图框表格": {"color": 8, "linetype": "Continuous"},
}

DEFAULT_ACCORE_CANDIDATES: List[str] = [
    r"C:\Program Files\Autodesk\AutoCAD 2018\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2019\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2020\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2021\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2022\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2023\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2024\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2025\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2026\accoreconsole.exe",
]

V_SCALE_LADDER: Tuple[float, ...] = (50.0, 100.0, 200.0, 250.0, 500.0, 1000.0, 2000.0, 5000.0, 10000.0)


# =============================================================================
# 1. 通用格式化与辅助工具
# =============================================================================
def _format_station(sta_m: float) -> str:
    km = int(sta_m // 1000.0)
    rem = sta_m - km * 1000.0
    return f"K{km}+{rem:06.2f}"


def _format_station_cad(sta_m: float, exact_tick: bool = False) -> str:
    """施工图标准桩号格式：整桩号 `K0+050` / `K0+000`，节点精确 3 位 `K0+093.701`。"""
    val = max(0.0, round(float(sta_m), 3))
    km = int(val // 1000.0)
    rem = val - km * 1000.0
    if rem >= 999.9995:
        km += 1
        rem = 0.0
    if exact_tick or abs(rem - round(rem)) < 1e-4:
        r_int = int(round(rem))
        return f"K{km}+{r_int:03d}"
    return f"K{km}+{rem:07.3f}"


def _safe_filename_part(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", str(text).strip())
    return cleaned or "profile"


def _natural_line_key(name: str) -> Tuple[Any, ...]:
    """自然排序键：'主管' 最前，其余如 'Z1' < 'Z1-1' < 'Z2' < 'Z10'。"""
    if name == "主管":
        return (0,)
    parts = re.split(r"(\d+)", str(name))
    out: List[Any] = [1]
    for p in parts:
        if not p:
            continue
        if p.isdigit():
            out.append((0, int(p)))
        else:
            out.append((1, p))
    return tuple(out)


def _is_well_box_node(well_type: str, node_number: str) -> bool:
    wt = str(well_type or "")
    nn = str(node_number or "").upper()
    if any(k in wt for k in ("阀门井", "排泥井", "排气井")):
        return True
    return nn.startswith(("JSFM", "JSPN", "JSPQ"))


def _dedup_consecutive_xy(pts: List[Tuple[float, float]], eps: float = 1e-6) -> List[Tuple[float, float]]:
    out: List[Tuple[float, float]] = []
    for x, y in pts:
        if not out or math.hypot(x - out[-1][0], y - out[-1][1]) > eps:
            out.append((x, y))
    return out


def _normalize_hyd_result(hyd: Dict[str, Any]) -> Dict[str, Any]:
    """将 JSON 字符串键的 node_hyd / pipe_hyd 统一规范为 int 键。"""
    nh = {int(k): v for k, v in (hyd.get("node_hyd") or {}).items()}
    ph = {int(k): v for k, v in (hyd.get("pipe_hyd") or {}).items()}
    return {
        "params": dict(hyd.get("params") or {}),
        "node_hyd": nh,
        "pipe_hyd": ph,
        "summary": dict(hyd.get("summary") or {}),
    }


def _resolve_bundle_hydraulics(
    bundle: Dict[str, Any],
    hyd_dyn: Optional[Dict[str, Any]] = None,
    hyd_sta: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    base = bundle.get("baseline_results") or {}
    if hyd_dyn is None:
        if base.get("dynamic"):
            hyd_dyn = base["dynamic"]
        else:
            from . import bundle_to_model
            hyd_dyn = solve_hydraulics(bundle_to_model(bundle), condition="dynamic", mode="check")
    if hyd_sta is None:
        if base.get("static"):
            hyd_sta = base["static"]
        else:
            from . import bundle_to_model
            hyd_sta = solve_hydraulics(bundle_to_model(bundle), condition="static", mode="check")
    return _normalize_hyd_result(hyd_dyn), _normalize_hyd_result(hyd_sta)


def _format_scale_int(scale_val: float) -> str:
    if abs(scale_val - round(scale_val)) < 1e-6:
        return str(int(round(scale_val)))
    return f"{scale_val:g}"


def _format_ref_head_num(val: float) -> str:
    """参考水头数值美化：40.0 -> '40'，37.50 -> '37.5'。"""
    v = float(val)
    if abs(v - round(v)) < 1e-6:
        return str(int(round(v)))
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _est_text_width(text: str, height: float) -> float:
    """按字高档位估算文本图面宽度（中文按 1.0 字高，西文数字按 0.58 字高）。"""
    total = 0.0
    for ch in str(text):
        total += height * (1.0 if ord(ch) > 0x2E80 else 0.58)
    return total


# =============================================================================
# 2. 全网互斥管线分解引擎（按图面序不重复、不遗漏）
# =============================================================================
def _chain_line_pipes(pipes_in_line: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """确保一条管线内的管段按 u_dir -> v_dir 首尾相连有序排列。"""
    if len(pipes_in_line) <= 1:
        return list(pipes_in_line)
    if all(int(pipes_in_line[i]["v_dir"]) == int(pipes_in_line[i + 1]["u_dir"]) for i in range(len(pipes_in_line) - 1)):
        return list(pipes_in_line)
    by_u: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    v_set = set()
    for p in pipes_in_line:
        by_u[int(p["u_dir"])].append(p)
        v_set.add(int(p["v_dir"]))
    starts = [int(p["u_dir"]) for p in pipes_in_line if int(p["u_dir"]) not in v_set]
    cur = starts[0] if starts else int(pipes_in_line[0]["u_dir"])
    ordered: List[Dict[str, Any]] = []
    used = set()
    while cur in by_u:
        nxt_list = [p for p in by_u[cur] if int(p["pi"]) not in used]
        if not nxt_list:
            break
        p = nxt_list[0]
        used.add(int(p["pi"]))
        ordered.append(p)
        cur = int(p["v_dir"])
    for p in pipes_in_line:
        if int(p["pi"]) not in used:
            ordered.append(p)
    return ordered


def _compute_branch_side(
    nodes_by_idx: Dict[int, Dict[str, Any]],
    parent_prev_idx: Optional[int],
    fork_idx: int,
    parent_next_idx: Optional[int],
    branch_next_idx: int,
) -> str:
    """利用 CGCS2000 平面坐标叉积计算支管相对父管前进方向位于左侧或右侧。"""
    fn = nodes_by_idx.get(fork_idx)
    bn = nodes_by_idx.get(branch_next_idx)
    if not fn or not bn:
        return "侧向"
    fx, fy = float(fn["x"]), float(fn["y"])
    bx, by = float(bn["x"]) - fx, float(bn["y"]) - fy
    px, py = 0.0, 0.0
    if parent_prev_idx is not None and parent_prev_idx in nodes_by_idx:
        pn = nodes_by_idx[parent_prev_idx]
        px += fx - float(pn["x"])
        py += fy - float(pn["y"])
    if parent_next_idx is not None and parent_next_idx in nodes_by_idx:
        nn = nodes_by_idx[parent_next_idx]
        px += float(nn["x"]) - fx
        py += float(nn["y"]) - fy
    if math.hypot(px, py) < 1e-6 or math.hypot(bx, by) < 1e-6:
        return "侧向"
    cross = px * by - py * bx
    return "左侧" if cross >= 0.0 else "右侧"


def build_full_network_line_profiles(
    bundle: Dict[str, Any],
    hyd_dyn: Optional[Dict[str, Any]] = None,
    hyd_sta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """将全网互斥拆分为按图面序排列的管线纵断面列表。

    排序规则：
    - 第 1 条永远为 `主管`（起点到主管末端）；
    - 其余全部支管严格按分叉节点沿树到起点的累计距离 `fork_dist_from_root` 升序排列（同距离按自然序）；
    - 每条支管仅从自身分叉节点起算（`K0+000.000`），绝不重画父管干段；
    - 反向构建 `branch_takeoffs[node_idx]`，供父管绘图时在分叉节点自动放置 `燃气断面` 与支管标注。

    严格断言：`sum(len(l["segments"])) == len(bundle["pipes"])` 且唯一管段数等于全网管段总数（0 重复、0 遗漏）。
    """
    hd, hs = _resolve_bundle_hydraulics(bundle, hyd_dyn, hyd_sta)
    params = dict(bundle.get("params") or {})
    params.update(hd.get("params") or {})
    cover_m = float(params.get("cover_m", 1.0))

    nodes_by_idx: Dict[int, Dict[str, Any]] = {int(n["idx"]): n for n in bundle["nodes"]}
    pipes_by_pi: Dict[int, Dict[str, Any]] = {int(p["pi"]): p for p in bundle["pipes"]}
    topo = bundle["topology"]
    root_idx = int(topo["root_idx"])
    ordered_pis = [int(x) for x in topo["ordered_pipe_rows"]]

    # 1. 构建全网树结构，计算每个节点沿树到起点的精确累计距离 dist_from_root
    children: Dict[int, List[Tuple[int, int, float]]] = defaultdict(list)
    parent_map: Dict[int, Optional[Tuple[int, int]]] = {root_idx: None}
    for pi in ordered_pis:
        p = pipes_by_pi[pi]
        u, v, cl = int(p["u_dir"]), int(p["v_dir"]), float(p["center_len"])
        children[u].append((v, pi, cl))
        parent_map[v] = (u, pi)

    dist_from_root: Dict[int, float] = {root_idx: 0.0}
    bfs = [root_idx]
    head = 0
    while head < len(bfs):
        u = bfs[head]
        head += 1
        for v, _, cl in children[u]:
            dist_from_root[v] = dist_from_root[u] + cl
            bfs.append(v)

    # 2. 按 line_name 分组并首尾串链
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for pi in ordered_pis:
        p = pipes_by_pi[pi]
        ln = str(p.get("line_name") or "主管")
        grouped[ln].append(p)

    lines_meta_map: Dict[str, Dict[str, Any]] = {
        str(m["line_name"]): m for m in (topo.get("lines_meta") or [])
    }

    chained_by_line: Dict[str, List[Dict[str, Any]]] = {
        ln: _chain_line_pipes(plist) for ln, plist in grouped.items()
    }

    # 预计算每条管线上各节点的局部桩号与前后节点，供计算分叉桩号及左右侧
    line_node_sta: Dict[str, Dict[int, float]] = {}
    line_node_neighbors: Dict[str, Dict[int, Tuple[Optional[int], Optional[int]]]] = {}
    for ln, plist in chained_by_line.items():
        sta_map: Dict[int, float] = {}
        nb_map: Dict[int, Tuple[Optional[int], Optional[int]]] = {}
        u0 = int(plist[0]["u_dir"])
        sta = 0.0
        sta_map[u0] = 0.0
        nb_map[u0] = (None, int(plist[0]["v_dir"]))
        for idx_s, p in enumerate(plist):
            u, v, cl = int(p["u_dir"]), int(p["v_dir"]), float(p["center_len"])
            sta += cl
            sta_map[v] = sta
            nxt_v = int(plist[idx_s + 1]["v_dir"]) if idx_s + 1 < len(plist) else None
            nb_map[v] = (u, nxt_v)
        line_node_sta[ln] = sta_map
        line_node_neighbors[ln] = nb_map

    # 3. 反向统计每个父节点上分出的全部子支管列表 branch_takeoffs[node_idx]
    branch_takeoffs: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    line_parent_info: Dict[str, Tuple[str, str]] = {}

    for ln, plist in chained_by_line.items():
        if ln == "主管":
            line_parent_info[ln] = ("-", "-")
            continue
        start_ni = int(plist[0]["u_dir"])
        first_v = int(plist[0]["v_dir"])
        first_pi = int(plist[0]["pi"])
        first_de = int(hd["pipe_hyd"][first_pi]["de"]) if first_pi in hd["pipe_hyd"] else int(plist[0]["de"])
        first_wall = float(hd["pipe_hyd"][first_pi].get("wall", 0.0)) if first_pi in hd["pipe_hyd"] else 0.0

        meta_l = lines_meta_map.get(ln) or {}
        parent_line = str(meta_l.get("parent_line") or plist[0].get("parent_line") or "")
        if not parent_line or parent_line == "-":
            par_edge = parent_map.get(start_ni)
            parent_line = str(pipes_by_pi[par_edge[1]].get("line_name", "主管")) if par_edge else "主管"

        # 精确分叉桩号
        if parent_line in line_node_sta and start_ni in line_node_sta[parent_line]:
            f_sta = line_node_sta[parent_line][start_ni]
            f_sta_str = _format_station_cad(f_sta)
        else:
            f_sta_str = str(meta_l.get("fork_station_str") or plist[0].get("fork_station_str") or "K0+000.000")
        line_parent_info[ln] = (parent_line, f_sta_str)

        p_prev, p_next = line_node_neighbors.get(parent_line, {}).get(start_ni, (None, None))
        side = _compute_branch_side(nodes_by_idx, p_prev, start_ni, p_next, first_v)
        g_elev = float(hd["node_hyd"][start_ni]["ground_elev"]) if start_ni in hd["node_hyd"] else float(nodes_by_idx[start_ni]["final_elev"])
        inv_elev = g_elev - cover_m - (first_de - first_wall) / 1000.0
        branch_takeoffs[start_ni].append({
            "line_name": ln,
            "parent_line": parent_line,
            "de": first_de,
            "elev": inv_elev,
            "side": side,
        })

    # 对同一节点的多条支管按名称自然序稳定排序
    for ni in branch_takeoffs:
        branch_takeoffs[ni].sort(key=lambda x: _natural_line_key(x["line_name"]))

    # 4. 逐线构造详细纵断面数据结构
    line_profiles: List[Dict[str, Any]] = []
    for ln, plist in chained_by_line.items():
        start_ni = int(plist[0]["u_dir"])
        end_ni = int(plist[-1]["v_dir"])
        fork_dist = 0.0 if ln == "主管" else float(dist_from_root.get(start_ni, 0.0))
        parent_line, fork_sta_str = line_parent_info[ln]
        fork_note = "" if ln == "主管" else f"接{parent_line} {fork_sta_str}"

        samples: List[Dict[str, Any]] = []
        line_nodes: List[Dict[str, Any]] = []
        segments: List[Dict[str, Any]] = []

        def _node_record(sta_m: float, ni: int, ref_pi: int, is_start: bool) -> Dict[str, Any]:
            nd = nodes_by_idx[ni]
            nh_d = hd["node_hyd"][ni]
            nh_s = hs["node_hyd"][ni]
            ph_d = hd["pipe_hyd"][ref_pi]
            de = int(ph_d["de"])
            wall = float(ph_d.get("wall", 0.0))
            g = float(nh_d["ground_elev"])
            crown = g - cover_m
            center = g - cover_m - de / 2000.0
            bottom = g - cover_m - de / 1000.0
            inner_inv = g - cover_m - max(0.0, de - wall) / 1000.0
            # 只保留“从当前线自身节点分出且不属于当前线”的支管分叉口
            takeoffs_here = [
                tk for tk in branch_takeoffs.get(ni, [])
                if tk["parent_line"] == ln and tk["line_name"] != ln
            ]
            return {
                "station_m": round(sta_m, 4),
                "node_idx": ni,
                "node_number": str(nd["node_number"]),
                "well_type": str(nd.get("well_type") or ""),
                "plan_x": float(nd.get("x") or 0.0),
                "plan_y": float(nd.get("y") or 0.0),
                "is_well_box": _is_well_box_node(str(nd.get("well_type") or ""), str(nd["node_number"])),
                "ground_elev": g,
                "pipe_crown_elev": crown,
                "pipe_center_elev": center,
                "pipe_bottom_elev": bottom,
                "pipe_inner_invert_elev": inner_inv,
                "cover_m": cover_m,
                "hgl_dyn_in": float(nh_d.get("hgl_in", nh_d["hgl"])),
                "hgl_dyn_out": float(nh_d["hgl"]),
                "hgl_sta_in": float(nh_s.get("hgl_in", nh_s["hgl"])),
                "hgl_sta_out": float(nh_s["hgl"]),
                "prv_mode": str(nh_d.get("prv_mode", "none")),
                "de": de,
                "wall": wall,
                "takeoffs": takeoffs_here,
                "fork_note": fork_note if is_start else "",
            }

        first_pi = int(plist[0]["pi"])
        n0 = _node_record(0.0, start_ni, first_pi, is_start=True)
        line_nodes.append(n0)
        samples.append({
            "station_m": 0.0,
            "is_node": True,
            "node_idx": start_ni,
            "pipe_pi": first_pi,
            "ground_elev": n0["ground_elev"],
            "pipe_crown_elev": n0["pipe_crown_elev"],
            "pipe_center_elev": n0["pipe_center_elev"],
            "pipe_bottom_elev": n0["pipe_bottom_elev"],
            "pipe_inner_invert_elev": n0["pipe_inner_invert_elev"],
            "cover_m": cover_m,
            "hgl_dyn": n0["hgl_dyn_out"],
            "hgl_sta": n0["hgl_sta_out"],
            "de": n0["de"],
            "wall": n0["wall"],
        })

        cum_sta = 0.0
        for p in plist:
            pi = int(p["pi"])
            u, v = int(p["u_dir"]), int(p["v_dir"])
            cl = float(p["center_len"])
            ph_d = hd["pipe_hyd"][pi]
            ph_s = hs["pipe_hyd"][pi]
            de = int(ph_d["de"])
            wall = float(ph_d.get("wall", 0.0))
            sdr = str(ph_d.get("sdr", params.get("default_sdr", "SDR17")))

            g_u = float(hd["node_hyd"][u]["ground_elev"])
            g_v = float(hd["node_hyd"][v]["ground_elev"])
            inv_u = g_u - cover_m - max(0.0, de - wall) / 1000.0
            inv_v = g_v - cover_m - max(0.0, de - wall) / 1000.0
            slope_pct = (abs(inv_v - inv_u) / cl * 100.0) if cl > 1e-9 else 0.0
            slope_dir = -1 if inv_v <= inv_u else 1  # -1 顺坡(\), +1 逆坡(/)

            # 管段中间地形采样折点
            raw_ps = p.get("profile_samples") or []
            if len(raw_ps) > 2:
                for sp in raw_ps[1:-1]:
                    frac = float(sp["frac"])
                    if frac <= 1e-6 or frac >= 1.0 - 1e-6:
                        continue
                    st = cum_sta + frac * cl
                    gz = float(sp["ground_z"])
                    hgl_d = float(ph_d["hgl_u"]) - frac * float(ph_d["hw"])
                    hgl_s = float(ph_s["hgl_u"])
                    samples.append({
                        "station_m": round(st, 4),
                        "is_node": False,
                        "node_idx": None,
                        "pipe_pi": pi,
                        "ground_elev": gz,
                        "pipe_crown_elev": gz - cover_m,
                        "pipe_center_elev": gz - cover_m - de / 2000.0,
                        "pipe_bottom_elev": gz - cover_m - de / 1000.0,
                        "pipe_inner_invert_elev": gz - cover_m - max(0.0, de - wall) / 1000.0,
                        "cover_m": cover_m,
                        "hgl_dyn": hgl_d,
                        "hgl_sta": hgl_s,
                        "de": de,
                        "wall": wall,
                    })

            seg_start = cum_sta
            cum_sta += cl
            nv = _node_record(cum_sta, v, pi, is_start=False)
            line_nodes.append(nv)

            # 若节点 v 有 PRV 垂直跌水，先补一个同桩号减压前采样点
            if abs(nv["hgl_dyn_in"] - nv["hgl_dyn_out"]) > 1e-4 or abs(nv["hgl_sta_in"] - nv["hgl_sta_out"]) > 1e-4:
                samples.append({
                    "station_m": round(cum_sta, 4),
                    "is_node": False,
                    "node_idx": v,
                    "pipe_pi": pi,
                    "ground_elev": nv["ground_elev"],
                    "pipe_crown_elev": nv["pipe_crown_elev"],
                    "pipe_center_elev": nv["pipe_center_elev"],
                    "pipe_bottom_elev": nv["pipe_bottom_elev"],
                    "pipe_inner_invert_elev": nv["pipe_inner_invert_elev"],
                    "cover_m": cover_m,
                    "hgl_dyn": nv["hgl_dyn_in"],
                    "hgl_sta": nv["hgl_sta_in"],
                    "de": de,
                    "wall": wall,
                })

            samples.append({
                "station_m": round(cum_sta, 4),
                "is_node": True,
                "node_idx": v,
                "pipe_pi": pi,
                "ground_elev": nv["ground_elev"],
                "pipe_crown_elev": nv["pipe_crown_elev"],
                "pipe_center_elev": nv["pipe_center_elev"],
                "pipe_bottom_elev": nv["pipe_bottom_elev"],
                "pipe_inner_invert_elev": nv["pipe_inner_invert_elev"],
                "cover_m": cover_m,
                "hgl_dyn": nv["hgl_dyn_out"],
                "hgl_sta": nv["hgl_sta_out"],
                "de": de,
                "wall": wall,
            })

            segments.append({
                "pi": pi,
                "u_idx": u,
                "v_idx": v,
                "u_node": str(nodes_by_idx[u]["node_number"]),
                "v_node": str(nodes_by_idx[v]["node_number"]),
                "start_sta": round(seg_start, 4),
                "end_sta": round(cum_sta, 4),
                "length": cl,
                "de": de,
                "wall": wall,
                "sdr": sdr,
                "z_start_inv": inv_u,
                "z_end_inv": inv_v,
                "slope_pct": slope_pct,
                "slope_dir": slope_dir,
            })

        line_profiles.append({
            "line_name": ln,
            "is_main": (ln == "主管"),
            "parent_line": parent_line,
            "fork_station_str": fork_sta_str,
            "fork_note": fork_note,
            "fork_dist_from_root": round(fork_dist, 4),
            "start_node_idx": start_ni,
            "end_node_idx": end_ni,
            "start_node_number": str(nodes_by_idx[start_ni]["node_number"]),
            "end_node_number": str(nodes_by_idx[end_ni]["node_number"]),
            "total_len_m": round(cum_sta, 4),
            "segment_count": len(segments),
            "nodes": line_nodes,
            "segments": segments,
            "samples": samples,
        })

    # 5. 严格按图面序排序：主管第一，其余支管按分叉点距起点累计距离升序，同距离按自然名序
    line_profiles.sort(
        key=lambda x: (
            0 if x["is_main"] else 1,
            round(float(x["fork_dist_from_root"]), 6),
            _natural_line_key(x["line_name"]),
        )
    )

    # 6. 零重复、零遗漏强断言
    all_pis = [seg["pi"] for lp in line_profiles for seg in lp["segments"]]
    unique_pis = set(all_pis)
    expected_n = len(bundle["pipes"])
    if len(all_pis) != expected_n or len(unique_pis) != expected_n:
        raise AssertionError(
            f"全网管段分解校验失败：期望 {expected_n} 段，实际输出 {len(all_pis)} 段（唯一 {len(unique_pis)} 段）！"
        )

    # 统计全网实际使用的 SDR 压力等级，用于说明文字参数化
    used_sdrs = sorted({seg["sdr"] for lp in line_profiles for seg in lp["segments"]})
    pn_map = {"SDR26": "0.6MPa", "SDR21": "0.8MPa", "SDR17": "1.0MPa", "SDR13.6": "1.25MPa", "SDR11": "1.6MPa"}
    sdr_desc = "/".join(f"{pn_map.get(s, '')}（{s}）" for s in used_sdrs) or "1.0MPa（SDR17）/1.6MPa（SDR11）"

    return {
        "lines": line_profiles,
        "branch_takeoffs": dict(branch_takeoffs),
        "total_pipes": expected_n,
        "unique_pipes": len(unique_pis),
        "line_count": len(line_profiles),
        "cover_m": cover_m,
        "sdr_desc": sdr_desc,
    }


def _single_profile_to_line_profile(
    profile_data: Dict[str, Any],
    bundle: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], float, str]:
    """将 compute_path_profile 单路径字典转换为统一高保真成图管线结构。"""
    raw_pts = profile_data.get("points") or []
    if not raw_pts:
        raise ValueError("纵断面点列表为空，无法成图。")

    params = (bundle or {}).get("params") or {}
    cover_m = float(params.get("cover_m", 1.0))
    bundle_nodes_by_idx: Dict[int, Dict[str, Any]] = {}
    for bn in (bundle or {}).get("nodes") or []:
        try:
            bundle_nodes_by_idx[int(bn["idx"])] = bn
        except (KeyError, TypeError, ValueError):
            continue

    def _plan_xy_of(pt: Dict[str, Any]) -> Tuple[float, float]:
        """平面简图用 CGCS2000 平面坐标：优先取点自带，其次按 node_idx 回溯 bundle 节点。"""
        px, py = pt.get("x"), pt.get("y")
        if px is None or py is None:
            ni = pt.get("node_idx")
            if ni is not None:
                bnode = bundle_nodes_by_idx.get(int(ni))
                if bnode:
                    px, py = bnode.get("x"), bnode.get("y")
        try:
            return float(px), float(py)
        except (TypeError, ValueError):
            return 0.0, 0.0

    samples: List[Dict[str, Any]] = []
    line_nodes: List[Dict[str, Any]] = []
    segments: List[Dict[str, Any]] = []

    used_sdrs = set()
    # 按点重建节点与管段
    i = 0
    while i < len(raw_pts):
        pt = raw_pts[i]
        sta = float(pt["station_m"])
        g = float(pt["ground_elev"])
        de = int(pt.get("de") or 110)
        pe = float(pt["pipe_center_elev"])
        crown = pe + de / 2000.0
        bottom = pe - de / 2000.0
        cov = max(0.0, g - crown)
        sdr = str(pt.get("sdr_dyn") or "SDR17")
        if sdr != "-":
            used_sdrs.add(sdr)

        samples.append({
            "station_m": round(sta, 4),
            "is_node": bool(pt.get("is_node")),
            "node_idx": pt.get("node_idx"),
            "pipe_pi": pt.get("pipe_pi"),
            "ground_elev": g,
            "pipe_crown_elev": crown,
            "pipe_center_elev": pe,
            "pipe_bottom_elev": bottom,
            "pipe_inner_invert_elev": bottom,
            "cover_m": cov,
            "hgl_dyn": float(pt["hgl_dyn"]),
            "hgl_sta": float(pt["hgl_sta"]),
            "de": de,
            "wall": 0.0,
        })

        if pt.get("is_node"):
            # 若存在同桩号 in/out 双点，合并为一个节点记录
            if pt.get("prv_side") == "in" and i + 1 < len(raw_pts) and raw_pts[i + 1].get("is_node") and raw_pts[i + 1].get("prv_side") == "out":
                pt_out = raw_pts[i + 1]
                hgl_d_in, hgl_d_out = float(pt["hgl_dyn"]), float(pt_out["hgl_dyn"])
                hgl_s_in, hgl_s_out = float(pt["hgl_sta"]), float(pt_out["hgl_sta"])
                samples.append({
                    "station_m": round(float(pt_out["station_m"]), 4),
                    "is_node": True,
                    "node_idx": pt_out.get("node_idx"),
                    "pipe_pi": pt_out.get("pipe_pi"),
                    "ground_elev": float(pt_out["ground_elev"]),
                    "pipe_crown_elev": float(pt_out["pipe_center_elev"]) + de / 2000.0,
                    "pipe_center_elev": float(pt_out["pipe_center_elev"]),
                    "pipe_bottom_elev": float(pt_out["pipe_center_elev"]) - de / 2000.0,
                    "pipe_inner_invert_elev": float(pt_out["pipe_center_elev"]) - de / 2000.0,
                    "cover_m": cov,
                    "hgl_dyn": hgl_d_out,
                    "hgl_sta": hgl_s_out,
                    "de": de,
                    "wall": 0.0,
                })
                i += 1
                ref_pt = pt_out
            else:
                hgl_d_in = hgl_d_out = float(pt["hgl_dyn"])
                hgl_s_in = hgl_s_out = float(pt["hgl_sta"])
                ref_pt = pt

            nn = str(ref_pt.get("node_number") or f"N{len(line_nodes)+1}")
            wt = str(ref_pt.get("well_type") or "")
            plan_x_v, plan_y_v = _plan_xy_of(ref_pt)
            line_nodes.append({
                "station_m": round(sta, 4),
                "node_idx": ref_pt.get("node_idx"),
                "node_number": nn,
                "well_type": wt,
                "plan_x": plan_x_v,
                "plan_y": plan_y_v,
                "is_well_box": _is_well_box_node(wt, nn),
                "ground_elev": g,
                "pipe_crown_elev": crown,
                "pipe_center_elev": pe,
                "pipe_bottom_elev": bottom,
                "pipe_inner_invert_elev": bottom,
                "cover_m": cov,
                "hgl_dyn_in": hgl_d_in,
                "hgl_dyn_out": hgl_d_out,
                "hgl_sta_in": hgl_s_in,
                "hgl_sta_out": hgl_s_out,
                "prv_mode": str(ref_pt.get("prv_mode") or "none"),
                "de": de,
                "sdr": str(pt.get("sdr_dyn") or ref_pt.get("sdr_dyn") or sdr or "SDR17"),
                "wall": 0.0,
                "takeoffs": [],
                "fork_note": "",
            })
        i += 1

    raw_segs = profile_data.get("segments") or []
    seg_sdr_by_uv = {
        (sr.get("u_idx"), sr.get("v_idx")): str(sr.get("sdr") or "").strip()
        for sr in raw_segs
        if isinstance(sr, dict) and sr.get("sdr")
    }
    for idx_n in range(len(line_nodes) - 1):
        na, nb = line_nodes[idx_n], line_nodes[idx_n + 1]
        length = nb["station_m"] - na["station_m"]
        if length <= 1e-6:
            continue
        inv_a, inv_b = na["pipe_inner_invert_elev"], nb["pipe_inner_invert_elev"]
        seg_sdr = seg_sdr_by_uv.get((na["node_idx"], nb["node_idx"])) or nb.get("sdr") or "SDR17"
        segments.append({
            "pi": idx_n,
            "u_idx": na["node_idx"],
            "v_idx": nb["node_idx"],
            "u_node": na["node_number"],
            "v_node": nb["node_number"],
            "start_sta": na["station_m"],
            "end_sta": nb["station_m"],
            "length": length,
            "de": nb["de"],
            "wall": 0.0,
            "sdr": seg_sdr,
            "z_start_inv": inv_a,
            "z_end_inv": inv_b,
            "slope_pct": abs(inv_b - inv_a) / length * 100.0,
            "slope_dir": -1 if inv_b <= inv_a else 1,
        })

    line_name = f"{profile_data.get('root_node_number', '起点')}→{profile_data.get('target_node_number', '终点')}"
    pn_map = {"SDR26": "0.6MPa", "SDR21": "0.8MPa", "SDR17": "1.0MPa", "SDR13.6": "1.25MPa", "SDR11": "1.6MPa"}
    sdr_desc = "/".join(f"{pn_map.get(s, '')}（{s}）" for s in sorted(used_sdrs)) or "1.0MPa（SDR17）/1.6MPa（SDR11）"

    lp = {
        "line_name": line_name,
        "is_main": True,
        "parent_line": "-",
        "fork_station_str": "-",
        "fork_note": "",
        "fork_dist_from_root": 0.0,
        "start_node_idx": profile_data.get("root_idx"),
        "end_node_idx": profile_data.get("target_node_idx"),
        "start_node_number": str(profile_data.get("root_node_number", "")),
        "end_node_number": str(profile_data.get("target_node_number", "")),
        "total_len_m": float(profile_data.get("total_length_m", line_nodes[-1]["station_m"])),
        "segment_count": len(segments),
        "nodes": line_nodes,
        "segments": segments,
        "samples": samples,
    }
    return lp, cover_m, sdr_desc


# =============================================================================
# 3. 纵断面插值、标尺自适应与智能分幅规划
# =============================================================================
def _interp_sample_at(samples: List[Dict[str, Any]], sta_m: float, prefer_after_step: bool = True) -> Dict[str, Any]:
    """在单调桩号采样序列上线性插值任意桩号处的高程与水压。"""
    if sta_m <= samples[0]["station_m"] + 1e-9:
        return dict(samples[0], station_m=sta_m)
    if sta_m >= samples[-1]["station_m"] - 1e-9:
        return dict(samples[-1], station_m=sta_m)

    # 二分定位区间
    lo, hi = 0, len(samples) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if samples[mid]["station_m"] <= sta_m:
            lo = mid
        else:
            hi = mid

    # 处理同桩号 PRV 跌水双点
    if abs(samples[lo]["station_m"] - sta_m) < 1e-6:
        if prefer_after_step:
            while lo + 1 < len(samples) and abs(samples[lo + 1]["station_m"] - sta_m) < 1e-6:
                lo += 1
        return dict(samples[lo], station_m=sta_m)
    if abs(samples[hi]["station_m"] - sta_m) < 1e-6:
        if not prefer_after_step:
            return dict(samples[hi], station_m=sta_m)
        while hi + 1 < len(samples) and abs(samples[hi + 1]["station_m"] - sta_m) < 1e-6:
            hi += 1
        return dict(samples[hi], station_m=sta_m)

    a, b = samples[lo], samples[hi]
    ds = b["station_m"] - a["station_m"]
    t = ((sta_m - a["station_m"]) / ds) if ds > 1e-9 else 0.0
    out = dict(b)
    out["station_m"] = sta_m
    out["is_node"] = False
    for k in (
        "ground_elev",
        "pipe_crown_elev",
        "pipe_center_elev",
        "pipe_bottom_elev",
        "pipe_inner_invert_elev",
        "cover_m",
        "hgl_dyn",
        "hgl_sta",
    ):
        out[k] = float(a[k]) + t * (float(b[k]) - float(a[k]))
    return out


def _clip_samples(samples: List[Dict[str, Any]], s_start: float, s_end: float) -> List[Dict[str, Any]]:
    """裁剪采样折线到 [s_start, s_end]，首尾精确插值闭合。"""
    clipped: List[Dict[str, Any]] = [_interp_sample_at(samples, s_start, prefer_after_step=True)]
    for sp in samples:
        st = float(sp["station_m"])
        if s_start + 1e-5 < st < s_end - 1e-5:
            clipped.append(sp)
    clipped.append(_interp_sample_at(samples, s_end, prefer_after_step=False))
    return clipped


def _choose_ruler_step_m(v_scale: float) -> float:
    """根据竖向比例选择美观标尺格距（使图面格高落在 4.5~13 mm 之间，1:200/1:500 均为 2.5m）。"""
    ky = 1000.0 / float(v_scale)
    candidates = [0.5, 1.0, 2.0, 2.5, 5.0, 10.0, 20.0, 25.0, 50.0, 100.0, 200.0]
    # 优先匹配参考图标准的 2.5m 格距
    if 4.5 <= 2.5 * ky <= 13.5:
        return 2.5
    good = [c for c in candidates if 4.5 <= c * ky <= 14.0]
    if good:
        return min(good, key=lambda c: abs(c * ky - 8.0))
    return min(candidates, key=lambda c: abs(c * ky - 8.0))


def _compute_lower_ruler_bounds(z_min: float, z_max: float, v_scale: float) -> Tuple[float, float, float, float]:
    """计算下段高程标尺的 (datum_e, top_e, step_m, ruler_h_mm)。"""
    ky = 1000.0 / float(v_scale)
    step_m = _choose_ruler_step_m(v_scale)
    # 起算高程留底余量（>=1.2m），对齐整数米或步长整数倍，匹配参考图 383.000 / 376.000 风格
    if step_m <= 2.5:
        datum_e = math.floor(z_min - 1.2)
    else:
        datum_e = math.floor((z_min - 0.5 * step_m) / step_m) * step_m
    need_span = max(step_m * 2.0, (z_max + 0.35 * step_m) - datum_e)
    n_steps = max(2, int(math.ceil(need_span / step_m)))
    top_e = datum_e + n_steps * step_m
    ruler_h_mm = (top_e - datum_e) * ky
    return datum_e, top_e, step_m, ruler_h_mm


def _compute_window_z_bounds(samples: List[Dict[str, Any]], s_start: float, s_end: float) -> Tuple[float, float, float, float]:
    clipped = _clip_samples(samples, s_start, s_end)
    z_min = min(float(p["pipe_bottom_elev"]) for p in clipped)
    z_max = max(float(p["ground_elev"]) for p in clipped)
    hgl_min = min(float(p["hgl_dyn"]) for p in clipped)
    hgl_max = max(float(p["hgl_dyn"]) for p in clipped)
    return z_min, z_max, hgl_min, hgl_max


def _select_v_scale_for_window(
    z_min: float,
    z_max: float,
    req_v_scale: float,
    lower_max_h: float,
) -> float:
    """lock_v_scale=False 时，从 req_v_scale 起选能装下本幅高差且最接近指定值的竖向比例。"""
    cands = [float(req_v_scale)] + [v for v in V_SCALE_LADDER if v > float(req_v_scale) + 1e-6]
    for vs in cands:
        _, _, _, rh = _compute_lower_ruler_bounds(z_min, z_max, vs)
        if rh <= lower_max_h + 1e-6:
            return vs
    # 极端高差按最大需要计算整数比例
    span = max(10.0, z_max - z_min + 4.0)
    return float(math.ceil((span * 1000.0 / max(20.0, lower_max_h)) / 100.0) * 100.0)


def _paginate_line(
    line_profile: Dict[str, Any],
    spec: Dict[str, float],
    h_scale: float,
    v_scale: float,
    lock_v_scale: bool,
    lower_max_h: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """按比例尺与防出框规则将一条管线切分为 1..N 幅图纸窗口。

    `lower_max_h` 由动态表头总高计算传入（表头变矮 -> 本幅可用竖向净高变大）。
    """
    total_len = float(line_profile["total_len_m"])
    samples = line_profile["samples"]
    kx = 1000.0 / float(h_scale)
    full_span_m = spec["max_data_w"] / kx
    overlap_m = spec["overlap_mm"] / kx
    net_step_m = max(1.0, full_span_m - overlap_m)
    if lower_max_h is None or float(lower_max_h) <= 0.0:
        lower_max_h = spec["lower_max_h"]
    else:
        lower_max_h = float(lower_max_h)

    if total_len <= 1e-6:
        z_min, z_max, _, _ = _compute_window_z_bounds(samples, 0.0, 0.0)
        eff_vs = v_scale if lock_v_scale else _select_v_scale_for_window(z_min, z_max, v_scale, lower_max_h)
        return [{"s_start": 0.0, "s_end": 0.0, "v_scale": eff_vs}]

    sheets: List[Dict[str, Any]] = []
    cur_start = 0.0
    is_first = True

    while True:
        target_end = min(total_len, cur_start + (net_step_m if is_first else full_span_m))
        # 若余尾非常短（<= 2*overlap）且仍能塞进 full_span_m，直接并入当前幅避免碎尾页
        rem = total_len - target_end
        if 0.0 < rem <= 2.0 * overlap_m and (total_len - cur_start) <= full_span_m + 1e-6:
            target_end = total_len

        z_min, z_max, _, _ = _compute_window_z_bounds(samples, cur_start, target_end)

        if not lock_v_scale:
            eff_vs = _select_v_scale_for_window(z_min, z_max, v_scale, lower_max_h)
            actual_end = target_end
        else:
            eff_vs = float(v_scale)
            _, _, _, rh = _compute_lower_ruler_bounds(z_min, z_max, eff_vs)
            if rh <= lower_max_h + 1e-6:
                actual_end = target_end
            else:
                # 锁死竖向比例时，二分动态缩短本幅桩号跨度，保证曲线绝不出框
                min_advance = min(target_end - cur_start, max(overlap_m * 2.0, 15.0))
                lo = cur_start + min_advance
                hi = target_end
                best = lo
                for _ in range(18):
                    mid = 0.5 * (lo + hi)
                    zm, zx, _, _ = _compute_window_z_bounds(samples, cur_start, mid)
                    _, _, _, rh_m = _compute_lower_ruler_bounds(zm, zx, eff_vs)
                    if rh_m <= lower_max_h + 1e-6:
                        best = mid
                        lo = mid
                    else:
                        hi = mid
                # 若紧邻某个节点，尽量规整取整到米或节点位置
                actual_end = max(cur_start + min_advance, best)
                # 避免把极小碎尾留到下一页
                if total_len - actual_end <= overlap_m:
                    zm2, zx2, _, _ = _compute_window_z_bounds(samples, cur_start, total_len)
                    _, _, _, rh2 = _compute_lower_ruler_bounds(zm2, zx2, eff_vs)
                    if rh2 <= lower_max_h + 1e-6:
                        actual_end = total_len

        sheets.append({
            "s_start": round(cur_start, 4),
            "s_end": round(actual_end, 4),
            "v_scale": eff_vs,
        })

        if actual_end >= total_len - 1e-4:
            break
        nxt_start = max(cur_start + 1.0, actual_end - overlap_m)
        if nxt_start >= total_len - 1e-4:
            break
        cur_start = nxt_start
        is_first = False

    return sheets


# =============================================================================
# 4. 单幅高保真施工图渲染器（1:1 对齐国标给水纵断面施工图规范）
# =============================================================================
def _draw_zebra_ruler(
    msp: Any,
    rx_left: float,
    rx_right: float,
    base_y: float,
    datum_e: float,
    top_e: float,
    step_m: float,
    ky: float,
    title_dx: float = -2.5,
    title_dy: float = 1.0,
) -> float:
    """绘制标准黑白交替实心斑马高程标尺（cw=2.0mm）及 3 位小数高程字与顶字 `高程(米)`。"""
    lay = "纵断面图"
    rx_mid = 0.5 * (rx_left + rx_right)
    bar_w = rx_right - rx_left
    n_steps = max(1, int(round((top_e - datum_e) / step_m)))
    top_y = base_y + n_steps * step_m * ky

    for k in range(n_steps + 1):
        ev = datum_e + k * step_m
        yk = base_y + (ev - datum_e) * ky
        # 水平刻度横线
        msp.add_line((rx_left, yk), (rx_right, yk), dxfattribs={"layer": lay, "color": 7})
        # 左侧 3 位小数高程文字（右中对齐，与刻度平齐）
        msp.add_mtext(
            f"{ev:.3f}",
            dxfattribs={
                "layer": lay,
                "style": "HyStandard",
                "char_height": 2.5,
                "attachment_point": 6,  # Middle Right
                "insert": (rx_left - 1.8, yk),
            },
        )
        if k < n_steps:
            yk_next = base_y + (ev + step_m - datum_e) * ky
            if k % 2 == 0:
                # 实心粗条（cw=2.0）
                msp.add_lwpolyline(
                    [(rx_mid, yk), (rx_mid, yk_next)],
                    dxfattribs={"layer": lay, "color": 7, "const_width": bar_w},
                )
            else:
                # 空心框双竖边
                msp.add_line((rx_left, yk), (rx_left, yk_next), dxfattribs={"layer": lay, "color": 7})
                msp.add_line((rx_right, yk), (rx_right, yk_next), dxfattribs={"layer": lay, "color": 7})

    # 顶字：高程(米)（支持微调偏移远离首节点竖线与最高刻度字）
    msp.add_mtext(
        "高程(米)",
        dxfattribs={
            "layer": lay,
            "style": "HyStandard",
            "char_height": 2.5,
            "attachment_point": 7,  # Bottom Left
            "insert": (rx_left + title_dx, top_y + title_dy),
        },
    )
    return top_y


def _draw_break_zigzag(msp: Any, x: float, y_bot: float, y_top: float, layer: str = "给水纵断主管") -> None:
    """在跨幅截断管端绘制标准折断线符号。"""
    ym = 0.5 * (y_bot + y_top)
    half_h = max(1.1, 0.5 * (y_top - y_bot) + 0.8)
    msp.add_line((x, ym - half_h), (x, ym - 0.15), dxfattribs={"layer": layer})
    msp.add_line((x - 0.08, ym - 0.15), (x, ym - 0.15), dxfattribs={"layer": layer})
    msp.add_line((x + 0.08, ym + 0.15), (x - 0.08, ym - 0.15), dxfattribs={"layer": layer})
    msp.add_line((x, ym + 0.15), (x + 0.08, ym + 0.15), dxfattribs={"layer": layer})
    msp.add_line((x, ym + half_h), (x, ym + 0.15), dxfattribs={"layer": layer})


def _place_ground_dmfh_symbols(
    msp: Any,
    ground_xy: List[Tuple[float, float]],
    spacing_mm: float = 10.0,
) -> None:
    """沿自然地面折线按图面弧长约每 10mm 沿坡角放置 `dmfh` 地面符号块。"""
    if len(ground_xy) < 2:
        return
    accum = spacing_mm * 0.5
    for i in range(len(ground_xy) - 1):
        x0, y0 = ground_xy[i]
        x1, y1 = ground_xy[i + 1]
        dx, dy = x1 - x0, y1 - y0
        seg_l = math.hypot(dx, dy)
        if seg_l < 1e-4:
            continue
        ang_deg = math.degrees(math.atan2(dy, dx))
        pos = accum
        while pos <= seg_l - 1.5:
            t = pos / seg_l
            px = x0 + t * dx
            py = y0 + t * dy
            msp.add_blockref(
                "dmfh",
                (px, py),
                dxfattribs={
                    "layer": "自然地面线",
                    "color": 8,
                    "xscale": 1.0,
                    "yscale": 1.0,
                    "rotation": ang_deg,
                },
            )
            pos += spacing_mm
        accum = pos - seg_l
        if accum < 1.5:
            accum = 1.5


_SDR_MPA_LABELS: Dict[str, str] = {
    "SDR26": "0.6 MPa",
    "SDR21": "0.8 MPa",
    "SDR17": "1.0 MPa",
    "SDR13.6": "1.25 MPa",
    "SDR11": "1.6 MPa",
    "SDR9": "2.0 MPa",
}


def _format_pipe_material_mpa(sdr_raw: Any) -> str:
    """将 SDR 压力等级规范格式化为 PE100 x.x MPa（无 SDR 时返回 PE100）。"""
    sdr_s = str(sdr_raw or "").strip()
    sdr_key = sdr_s.upper().replace(" ", "")
    if sdr_key in _SDR_MPA_LABELS:
        return f"PE100 {_SDR_MPA_LABELS[sdr_key]}"
    if sdr_s and sdr_s != "-":
        return f"PE100 {sdr_s}"
    return "PE100"


def _build_node_plan_arms(bundle: Optional[Dict[str, Any]]) -> Dict[int, List[Dict[str, Any]]]:
    """从工程数据包提取每个节点连接的全部上下游主管及支管的真实平面切线方位臂。

    返回 `{node_idx: [{"ux": float, "uy": float, "is_incoming": bool, "de": int, "pi": int}, ...]}`。
    其中 `(ux, uy)` 为从节点中心沿该管段向外延伸的真实世界单位向量（东 +X、北 +Y）。
    """
    arms_by_node: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    if not isinstance(bundle, dict):
        return arms_by_node
    nodes = bundle.get("nodes") or []
    pipes = bundle.get("pipes") or []
    node_xy: Dict[int, Tuple[float, float]] = {}
    for idx_i, nd in enumerate(nodes):
        try:
            n_idx = int(nd.get("idx", idx_i))
            node_xy[n_idx] = (float(nd["x"]), float(nd["y"]))
        except (KeyError, TypeError, ValueError):
            continue

    def _unit_vec(dx: float, dy: float) -> Optional[Tuple[float, float]]:
        d = math.hypot(dx, dy)
        if d <= 1e-6:
            return None
        return (dx / d, dy / d)

    def _tangent_from_pts(pts: List[Any], from_start: bool) -> Optional[Tuple[float, float]]:
        if not isinstance(pts, list) or len(pts) < 2:
            return None
        try:
            seq = pts if from_start else list(reversed(pts))
            x0, y0 = float(seq[0][0]), float(seq[0][1])
            for pt in seq[1:]:
                dx, dy = float(pt[0]) - x0, float(pt[1]) - y0
                if math.hypot(dx, dy) >= 0.25:
                    return _unit_vec(dx, dy)
            dx, dy = float(seq[-1][0]) - x0, float(seq[-1][1]) - y0
            return _unit_vec(dx, dy)
        except (IndexError, TypeError, ValueError):
            return None

    for p_i, p in enumerate(pipes):
        try:
            u = int(p.get("u_dir"))
            v = int(p.get("v_dir"))
        except (TypeError, ValueError):
            continue
        de = int(p.get("de") or 0)
        pi_id = int(p.get("pi", p_i))
        pts = p.get("local_pipe_pts") or p.get("local_ground_pts") or []

        vec_u = _tangent_from_pts(pts, from_start=True)
        if vec_u is None and u in node_xy and v in node_xy:
            vec_u = _unit_vec(node_xy[v][0] - node_xy[u][0], node_xy[v][1] - node_xy[u][1])
        if vec_u is not None:
            arms_by_node[u].append({
                "ux": vec_u[0], "uy": vec_u[1],
                "is_incoming": False, "de": de, "pi": pi_id,
            })

        vec_v = _tangent_from_pts(pts, from_start=False)
        if vec_v is None and u in node_xy and v in node_xy:
            vec_v = _unit_vec(node_xy[u][0] - node_xy[v][0], node_xy[u][1] - node_xy[v][1])
        if vec_v is not None:
            arms_by_node[v].append({
                "ux": vec_v[0], "uy": vec_v[1],
                "is_incoming": True, "de": de, "pi": pi_id,
            })

    return arms_by_node


def _render_single_sheet(
    msp: Any,
    line_profile: Dict[str, Any],
    sheet_cfg: Dict[str, Any],
    sheet_idx: int,
    sheet_total: int,
    sheet_ox: float,
    sheet_oy: float,
    paper_size: str,
    h_scale: float,
    include_static_hgl: bool = False,
    profile_config: Optional[Dict[str, Any]] = None,
    header_layout: Optional[Dict[str, Any]] = None,
    node_plan_arms: Optional[Dict[int, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """在模型空间 `(sheet_ox, sheet_oy)` 处绘制单幅完整高保真纵断面图。

    `profile_config` / `header_layout` 为统一的动态配置入口：曲线勾选、16 栏表头、
    排序、行高与字高全部由配置驱动；未传时自动回落「标准版」。
    """
    spec = get_paper_spec(paper_size)
    cfg = profile_config if isinstance(profile_config, dict) and profile_config.get("rows") else normalize_profile_config(
        profile_config, include_static_hgl=include_static_hgl
    )
    # 兼容旧 include_static_hgl：仅在配置未显式声明时叠加静水压线
    if include_static_hgl and not cfg["curves"].get("static_hgl") and not (profile_config or {}).get("curves"):
        cfg["curves"]["static_hgl"] = True
    curves = cfg.get("curves") or {}
    show_ground = bool(curves.get("ground_line", True))
    show_pipe = bool(curves.get("pipe_line", True))
    show_dyn_hgl = bool(curves.get("dyn_hgl", True))
    show_sta_hgl = bool(curves.get("static_hgl", False))
    show_ref_line = bool(curves.get("ref_head_line", False))
    ref_head_m = float(cfg.get("ref_head_m") or DEFAULT_REF_HEAD_M)

    layout = header_layout if isinstance(header_layout, dict) and header_layout.get("rows") else compute_header_layout(cfg, paper_size)
    header_total_h = float(layout["header_total_h"])
    header_block_name = str(layout["block_name"])

    W = spec["width"]
    H = spec["height"]
    s_start = float(sheet_cfg["s_start"])
    s_end = float(sheet_cfg["s_end"])
    v_scale = float(sheet_cfg["v_scale"])
    kx = 1000.0 / float(h_scale)
    ky = 1000.0 / float(v_scale)
    total_len_m = float(line_profile["total_len_m"])

    # 1. 插入图框、说明、图例
    frame_block = f"TK-{paper_size.upper()}"
    msp.add_blockref(frame_block, (sheet_ox, sheet_oy), dxfattribs={"layer": "00"})
    msp.add_blockref(
        "纵断说明",
        (sheet_ox + spec["notes_x"], sheet_oy + spec["notes_y"]),
        dxfattribs={
            "layer": "0管道轴线",
            "xscale": spec["notes_scale"],
            "yscale": spec["notes_scale"],
        },
    )
    msp.add_blockref(
        "纵断块",
        (sheet_ox + spec["legend_x"], sheet_oy + spec["legend_y"]),
        dxfattribs={
            "layer": "0管道轴线",
            "xscale": spec["legend_scale"],
            "yscale": spec["legend_scale"],
        },
    )

    # 框外辅助分幅索引（图层 00_分幅索引 绿色，可一键冻结，不影响空白标题栏）
    line_name = str(line_profile["line_name"])
    line_label = line_name if line_name == "主管" else (line_name if "支管" in line_name else f"{line_name}支管")
    fork_part = f"  [{line_profile['fork_note']}]" if line_profile.get("fork_note") else ""
    idx_text = (
        f"{line_label} ({sheet_idx}/{sheet_total})  "
        f"{_format_station_cad(s_start)} ~ {_format_station_cad(s_end)}{fork_part}"
    )
    msp.add_mtext(
        idx_text,
        dxfattribs={
            "layer": "00_分幅索引",
            "style": "HyStandard",
            "char_height": 5.5,
            "attachment_point": 8,  # Bottom Center
            "insert": (sheet_ox + 0.5 * W, sheet_oy + H + 5.0),
        },
    )

    # 2. 计算本幅水平布局（满幅靠标准左界，短幅水平居中，匹配参考图 Sheet 8/8）
    span_m = max(0.0, s_end - s_start)
    data_w = max(8.0, span_m * kx)
    if data_w < spec["max_data_w"] - 10.0:
        total_block_w = spec["header_w"] + spec["header_gap"] + data_w
        header_x0_local = max(spec["header_x0"], spec["sheet_center_x"] - 0.5 * total_block_w)
        max_hdr_x0 = spec["inner_x1"] - 22.0 - total_block_w
        header_x0_local = max(spec["header_x0"], min(header_x0_local, max_hdr_x0))
    else:
        header_x0_local = spec["header_x0"]

    header_y0_local = spec["header_y0"]
    hx0 = sheet_ox + header_x0_local
    hy0 = sheet_oy + header_y0_local
    hx1 = hx0 + spec["header_w"]
    data_x0 = hx1 + spec["header_gap"]
    data_x1 = data_x0 + data_w
    # 动态释放图面净高：表头变矮 -> 曲线区抬高；表头过高 -> 压缩表头且保底安全净高
    y_base = hy0 + float(layout["grid_base_y_rel"])

    def _x_of(sta_m: float) -> float:
        return data_x0 + (sta_m - s_start) * kx

    # 插入按配置哈希命名的动态表头块
    msp.add_blockref(header_block_name, (hx0, hy0), dxfattribs={"layer": "纵断面图"})

    # 3. 比例尺标注（纵断面图比例标注：L 形洋红箭头 + 青色文字）
    arr_x = hx0
    arr_y = hy0 + header_total_h + 5.0
    msp.add_blockref(
        "箭头2",
        (arr_x + 7.5, arr_y),
        dxfattribs={"layer": "纵断面图比例标注", "color": 6, "rotation": 0.0},
    )
    msp.add_blockref(
        "箭头2",
        (arr_x, arr_y + 7.5),
        dxfattribs={"layer": "纵断面图比例标注", "color": 6, "rotation": 90.0},
    )
    msp.add_mtext(
        f"{{\\H1.1x;\\W0.7;横}}{{\\W0.6; 1 : {_format_scale_int(h_scale)}}}",
        dxfattribs={
            "layer": "纵断面图比例标注",
            "color": 4,
            "style": "HyStandard",
            "char_height": 2.5,
            "attachment_point": 7,  # Bottom Left
            "insert": (arr_x + 4.2, arr_y + 0.8),
        },
    )
    msp.add_mtext(
        f"{{\\H1.1x;\\W0.7;竖}}{{\\W0.6; 1 : {_format_scale_int(v_scale)}}}",
        dxfattribs={
            "layer": "纵断面图比例标注",
            "color": 4,
            "style": "HyStandard",
            "char_height": 2.5,
            "rotation": 90.0,
            "attachment_point": 1,  # Top Left (rot 90° -> arrow right side)
            "insert": (arr_x + 0.8, arr_y + 4.4),
        },
    )

    # 4. 裁剪本幅曲线采样与节点/管段
    clipped = _clip_samples(line_profile["samples"], s_start, s_end)
    sheet_nodes = [
        nd for nd in line_profile["nodes"]
        if s_start - 1e-3 <= float(nd["station_m"]) <= s_end + 1e-3
    ]
    sheet_segs: List[Dict[str, Any]] = []
    for seg in line_profile["segments"]:
        v0 = max(float(seg["start_sta"]), s_start)
        v1 = min(float(seg["end_sta"]), s_end)
        if v1 - v0 > 1e-3:
            is_trunc = (v0 > float(seg["start_sta"]) + 1e-3) or (v1 < float(seg["end_sta"]) - 1e-3)
            sheet_segs.append({
                **seg,
                "vis_s0": v0,
                "vis_s1": v1,
                "vis_len": v1 - v0,
                "is_truncated": is_trunc,
            })

    # 5. 计算下段标尺范围 & 判断水压线是否需要独立上段浮动标尺
    z_min = min(float(p["pipe_bottom_elev"]) for p in clipped)
    z_max = max(float(p["ground_elev"]) for p in clipped)
    hgl_vals = [float(p["hgl_dyn"]) for p in clipped]
    if show_sta_hgl:
        hgl_vals.extend(float(p["hgl_sta"]) for p in clipped)
    ref_elevs = [float(p["pipe_center_elev"]) + ref_head_m for p in clipped] if show_ref_line else []
    if ref_elevs:
        hgl_vals.extend(ref_elevs)
    hgl_min = min(hgl_vals)
    hgl_max = max(hgl_vals)

    lower_max_h = float(layout["lower_max_h"])

    datum_e, lower_top_e, lower_step_m, lower_h_mm = _compute_lower_ruler_bounds(z_min, z_max, v_scale)

    # 判断水压线能否自然落在下段标尺（仅当水压线与地面紧邻 <15m 且不超下段高度时才合绘，否则启用双段断开斑马标尺）
    # 勾选水头参考线时强制启用上段浮动标尺，保证参考线始终位于独立水头带内、不压标题与说明。
    hgl_in_lower = False
    if not show_ref_line and (show_dyn_hgl or show_sta_hgl) and hgl_min >= datum_e - 1e-6 and (hgl_min - z_max) < 15.0:
        ext_datum, ext_top, ext_step, ext_h = _compute_lower_ruler_bounds(z_min, max(z_max, hgl_max), v_scale)
        if ext_h <= lower_max_h:
            datum_e, lower_top_e, lower_step_m, lower_h_mm = ext_datum, ext_top, ext_step, ext_h
            hgl_in_lower = True

    def _y_lower(elev_m: float) -> float:
        return y_base + (elev_m - datum_e) * ky

    # 6. 绘制背景坐标网格线（坐标网格线，col=8，每 10mm × 10mm）
    grid_h_mm = max(10.0, math.ceil(lower_h_mm / 10.0) * 10.0)
    grid_w_mm = max(10.0, math.ceil(data_w / 10.0) * 10.0)
    grid_x1 = min(sheet_ox + spec["inner_x1"] - 4.0, data_x0 + grid_w_mm)
    grid_y1 = y_base + grid_h_mm

    gy = y_base
    while gy <= grid_y1 + 1e-4:
        msp.add_line((data_x0, gy), (grid_x1, gy), dxfattribs={"layer": "坐标网格线", "color": 8})
        gy += 10.0
    gx = data_x0
    while gx <= grid_x1 + 1e-4:
        msp.add_line((gx, y_base), (gx, grid_y1), dxfattribs={"layer": "坐标网格线", "color": 8})
        gx += 10.0

    # 7. 绘制下段黑白斑马高程标尺（下段 高程(米) 左移 2.5mm 远离 K0+000 首节点竖线）
    rx_right = hx1
    rx_left = rx_right - 2.0
    lower_ruler_top_y = _draw_zebra_ruler(
        msp, rx_left, rx_right, y_base, datum_e, lower_top_e, lower_step_m, ky,
        title_dx=-2.5, title_dy=1.0,
    )

    # 8. 按勾选绘制 地面线（唯一，含 dmfh；不再重复叠加重合的设计地面线）+ 给水管道双线
    ground_xy = _dedup_consecutive_xy([(_x_of(float(p["station_m"])), _y_lower(float(p["ground_elev"]))) for p in clipped])
    crown_xy = _dedup_consecutive_xy([(_x_of(float(p["station_m"])), _y_lower(float(p["pipe_crown_elev"]))) for p in clipped])
    bottom_xy = _dedup_consecutive_xy([(_x_of(float(p["station_m"])), _y_lower(float(p["pipe_bottom_elev"]))) for p in clipped])

    if show_ground and len(ground_xy) >= 2:
        # 设计地面标高默认等于原地面高 -> 图面仅绘制一条地面线（加粗清晰 + 地面短斜线 dmfh）
        msp.add_lwpolyline(
            ground_xy,
            dxfattribs={"layer": "自然地面线", "color": 7, "lineweight": 50, "const_width": 0.45},
        )
        _place_ground_dmfh_symbols(msp, ground_xy, spacing_mm=10.0)
    if show_pipe and len(crown_xy) >= 2:
        msp.add_lwpolyline(
            crown_xy,
            dxfattribs={"layer": "给水纵断主管", "color": 1, "lineweight": 50, "const_width": 0.5},
        )
    if show_pipe and len(bottom_xy) >= 2:
        msp.add_lwpolyline(
            bottom_xy,
            dxfattribs={"layer": "给水纵断主管", "color": 1, "lineweight": 50, "const_width": 0.5},
        )

    # 跨幅接续端折断符号（仅管道双线可见时绘制）
    if show_pipe and s_start > 1e-3 and crown_xy and bottom_xy:
        _draw_break_zigzag(msp, data_x0 - 0.8, bottom_xy[0][1], crown_xy[0][1])
    if show_pipe and s_end < total_len_m - 1e-3 and crown_xy and bottom_xy:
        _draw_break_zigzag(msp, data_x1 + 0.8, bottom_xy[-1][1], crown_xy[-1][1])

    # 9. 计算上段浮动水压标尺位置（预留顶部空间，确保节点引出标注重叠数为 0）
    # 智能联动：动水压线与静水压线均未勾选时，自动隐藏右上角独立浮动斑马水压标尺，避免图面留空标尺
    max_curve_y = max(y for _, y in ground_xy) if ground_xy else lower_ruler_top_y
    upper_max_y = sheet_oy + spec["upper_max_y"]
    upper_ruler_info: Optional[Dict[str, float]] = None
    need_hgl_ruler = bool(show_dyn_hgl or show_sta_hgl or show_ref_line)

    if need_hgl_ruler and not hgl_in_lower:
        hgl_span = max(2.0, hgl_max - hgl_min)
        # 选上段步长（优先 2.5m / 5.0m / 10.0m / 20.0m），总 3~5 格
        u_step_mm = 5.0 if paper_size.upper() == "A2" else 4.0
        u_step_m = 2.5
        for cand_s in (1.0, 2.5, 5.0, 10.0, 20.0, 25.0, 50.0):
            n_try = int(math.ceil((hgl_span + 0.6 * cand_s) / cand_s))
            if n_try <= 5:
                u_step_m = cand_s
                break
        u_datum = math.floor((hgl_min - 0.35 * u_step_m) / u_step_m) * u_step_m
        u_nsteps = max(3, int(math.ceil((hgl_max + 0.35 * u_step_m - u_datum) / u_step_m)))
        # 限制最大格数以免挤占节点标注区
        while u_nsteps > 6:
            u_step_m *= 2.0
            u_datum = math.floor((hgl_min - 0.35 * u_step_m) / u_step_m) * u_step_m
            u_nsteps = max(3, int(math.ceil((hgl_max + 0.35 * u_step_m - u_datum) / u_step_m)))
        u_top = u_datum + u_nsteps * u_step_m
        u_h_mm = u_nsteps * u_step_mm
        u_ky = u_step_mm / u_step_m
        # 先预留顶部上限位置供节点阶梯标注计算 ceiling，待 Step 10 落位后再紧贴最高标注向下收紧
        u_base_y_ceil = upper_max_y - u_h_mm - 2.0
        upper_ruler_info = {
            "base_y": u_base_y_ceil,
            "datum_e": u_datum,
            "top_e": u_top,
            "step_m": u_step_m,
            "ky": u_ky,
            "h_mm": u_h_mm,
            "top_y": u_base_y_ceil + u_h_mm,
        }

    # 10. 节点中轴线、井室框、镇墩框 + 左高右低倒序阶梯顶部标注（根治右竖线穿左文字）
    node_rail_ceiling = (
        (upper_ruler_info["base_y"] - 6.5) if upper_ruler_info else (sheet_oy + spec["inner_y1"] - 8.0)
    )
    tier_step = 6.6 if paper_size.upper() == "A2" else 5.5
    base_rail_y = max(lower_ruler_top_y + 5.0, max_curve_y + 6.5)
    max_tiers = 5 if paper_size.upper() == "A2" else 3
    if base_rail_y > node_rail_ceiling - tier_step:
        base_rail_y = max(max_curve_y + 4.0, node_rail_ceiling - (max_tiers - 1) * tier_step)
    tier_ys = [base_rail_y + t * tier_step for t in range(max_tiers) if base_rail_y + t * tier_step <= node_rail_ceiling + 0.5]
    if not tier_ys:
        tier_ys = [node_rail_ceiling]

    # 构建节点坡度查找（用于识别坡度突变点绘制镇墩）
    seg_slope_by_node: Dict[int, List[float]] = defaultdict(list)
    for seg in sheet_segs:
        signed_s = seg["slope_pct"] * seg["slope_dir"]
        if seg["u_idx"] is not None:
            seg_slope_by_node[int(seg["u_idx"])].append(signed_s)
        if seg["v_idx"] is not None:
            seg_slope_by_node[int(seg["v_idx"])].append(signed_s)

    # 预计算全部节点 X 坐标，供顶部倒序阶梯与支管分叉避让邻节点竖线
    all_node_xs = [_x_of(float(nd["station_m"])) for nd in sheet_nodes]

    # 10A. 倒序（右→左）为全部节点分配顶部标注阶梯层级（密集簇自动“左高右低”，右竖线永不穿透左横架）
    node_label_plans: List[Dict[str, Any]] = [{} for _ in sheet_nodes]
    tier_left_x = [1e9 for _ in tier_ys]
    placed_stems: List[Tuple[float, int]] = []  # (stem_x, assigned_tier)

    for idx_n in range(len(sheet_nodes) - 1, -1, -1):
        nd = sheet_nodes[idx_n]
        nx = all_node_xs[idx_n]
        nn_txt = str(nd["node_number"])
        sta_txt = _format_station_cad(float(nd["station_m"]))
        top_line_txt = f"{nn_txt}({nd['fork_note']})" if (nd.get("fork_note") and sheet_idx == 1) else nn_txt
        shelf_w = max(13.0, max(len(top_line_txt), len(sta_txt)) * 1.45 + 1.5)
        flip_left = (nx + shelf_w > sheet_ox + spec["inner_x1"] - 4.0)
        req_left = (nx - shelf_w) if flip_left else nx
        req_right = nx if flip_left else (nx + shelf_w)

        chosen_tier = -1
        for ti in range(len(tier_ys)):
            # 1) 同层右侧已有横架不可水平重叠
            if req_right + 1.5 > tier_left_x[ti]:
                continue
            # 2) 右侧已放置节点中，凡层级 >= ti 的竖线不可落入本横架区间 [req_left, req_right]
            stem_pierced = any(
                (st_tier >= ti) and (req_left + 0.3 < st_x <= req_right + 1.3)
                for st_x, st_tier in placed_stems
            )
            if stem_pierced:
                continue
            chosen_tier = ti
            break

        dogleg_x = nx
        if chosen_tier == -1:
            # 极端密集 6+ 节点簇兜底：选最高层避免被低层竖线穿透，并按需微左移折线避让同层右邻
            chosen_tier = len(tier_ys) - 1
            if not flip_left and req_right + 1.5 > tier_left_x[chosen_tier]:
                dogleg_x = max(data_x0 + 1.0, tier_left_x[chosen_tier] - shelf_w - 1.5)
                req_left = dogleg_x
                req_right = dogleg_x + shelf_w

        tier_left_x[chosen_tier] = min(tier_left_x[chosen_tier], req_left)
        placed_stems.append((nx, chosen_tier))
        node_label_plans[idx_n] = {
            "top_line_txt": top_line_txt,
            "sta_txt": sta_txt,
            "shelf_w": shelf_w,
            "flip_left": flip_left,
            "dogleg_x": dogleg_x,
            "tier": chosen_tier,
            "ry": tier_ys[chosen_tier],
        }

    # 支管标注已占用区域列表，用于支管引出防撞
    placed_branch_boxes: List[Tuple[float, float, float, float]] = []

    for idx_n, nd in enumerate(sheet_nodes):
        nx = all_node_xs[idx_n]
        ny_g = _y_lower(float(nd["ground_elev"]))
        ny_pc = _y_lower(float(nd["pipe_center_elev"]))
        ny_pb = _y_lower(float(nd["pipe_bottom_elev"]))

        # 10.1 节点黄色点划线中轴线 (给水纵断节点, col=2, ACAD_ISO04W100)
        msp.add_lwpolyline(
            [(nx, ny_g), (nx, y_base)],
            dxfattribs={"layer": "给水纵断节点", "color": 2, "linetype": "ACAD_ISO04W100"},
        )

        # 10.2 阀门/排泥/排气井画 2.0mm 宽白色加粗井室框（普通 JS- 节点不画井框）
        if nd["is_well_box"]:
            wb_bot = max(y_base + 0.3, ny_pb - 1.0)
            wb_top = max(wb_bot + 1.8, ny_g)
            msp.add_lwpolyline(
                [(nx - 1.0, wb_top), (nx + 1.0, wb_top), (nx + 1.0, wb_bot), (nx - 1.0, wb_bot)],
                close=True,
                dxfattribs={"layer": "给水纵断节点", "color": 7, "lineweight": 30, "const_width": 0.3},
            )

        # 10.3 坡度突变或支管三通处绘制镇墩小框 (图层 00, col=7, lw=25, cw=0.2)
        nidx = nd.get("node_idx")
        slopes_here = seg_slope_by_node.get(int(nidx), []) if nidx is not None else []
        is_sharp_bend = (len(slopes_here) >= 2 and abs(slopes_here[1] - slopes_here[0]) >= 12.0)
        if is_sharp_bend or nd.get("takeoffs"):
            tb_y1 = ny_pb + 0.2
            tb_y0 = max(y_base + 0.2, tb_y1 - 1.7)
            msp.add_lwpolyline(
                [(nx - 1.1, tb_y1), (nx + 1.1, tb_y1), (nx + 1.1, tb_y0), (nx - 1.1, tb_y0)],
                close=True,
                dxfattribs={"layer": "00", "color": 7, "lineweight": 25, "const_width": 0.2},
            )

        # 10.4 绘制顶部井号/桩号引出标注（按左高右低倒序计划绘制）
        plan = node_label_plans[idx_n]
        top_line_txt = plan["top_line_txt"]
        sta_txt = plan["sta_txt"]
        shelf_w = plan["shelf_w"]
        flip_left = plan["flip_left"]
        dogleg_x = plan["dogleg_x"]
        ry = plan["ry"]

        if abs(dogleg_x - nx) > 0.3:
            bend_y = max(ny_g + 2.0, ry - 4.0)
            msp.add_line((nx, ny_g), (nx, bend_y), dxfattribs={"layer": "给水纵断节点标注"})
            msp.add_line((nx, bend_y), (dogleg_x, ry), dxfattribs={"layer": "给水纵断节点标注"})
        else:
            msp.add_line((nx, ny_g), (nx, ry), dxfattribs={"layer": "给水纵断节点标注"})

        if flip_left:
            msp.add_line((dogleg_x, ry), (dogleg_x - shelf_w, ry), dxfattribs={"layer": "给水纵断节点标注"})
            msp.add_mtext(
                f"{{\\W0.6;{top_line_txt}}}",
                dxfattribs={
                    "layer": "给水纵断节点标注",
                    "color": 7,
                    "style": "HyStandard",
                    "char_height": 2.4,
                    "attachment_point": 9,  # Bottom Right
                    "insert": (dogleg_x - 0.8, ry + 0.7),
                },
            )
            msp.add_mtext(
                f"{{\\W0.6;{sta_txt}}}",
                dxfattribs={
                    "layer": "给水纵断节点标注",
                    "color": 7,
                    "style": "HyStandard",
                    "char_height": 2.4,
                    "attachment_point": 3,  # Top Right
                    "insert": (dogleg_x - 0.8, ry - 0.7),
                },
            )
        else:
            msp.add_line((dogleg_x, ry), (dogleg_x + shelf_w, ry), dxfattribs={"layer": "给水纵断节点标注"})
            msp.add_mtext(
                f"{{\\W0.6;{top_line_txt}}}",
                dxfattribs={
                    "layer": "给水纵断节点标注",
                    "color": 7,
                    "style": "HyStandard",
                    "char_height": 2.4,
                    "attachment_point": 7,  # Bottom Left
                    "insert": (dogleg_x + 0.8, ry + 0.7),
                },
            )
            msp.add_mtext(
                f"{{\\W0.6;{sta_txt}}}",
                dxfattribs={
                    "layer": "给水纵断节点标注",
                    "color": 7,
                    "style": "HyStandard",
                    "char_height": 2.4,
                    "attachment_point": 1,  # Top Left
                    "insert": (dogleg_x + 0.8, ry - 0.7),
                },
            )

        # 10.5 支管分叉口圆断面符号（燃气断面）与智能避让相邻节点竖线的引出标注
        other_node_xs = [ox for j, ox in enumerate(all_node_xs) if j != idx_n and abs(ox - nx) > 0.5]
        for tk_i, tk in enumerate(nd.get("takeoffs") or []):
            msp.add_blockref(
                "燃气断面",
                (nx, ny_pc),
                dxfattribs={"layer": "给水纵断支管", "xscale": 2.0, "yscale": 2.0},
            )
            b_top_txt = f"{float(tk['elev']):.3f}"
            tk_lname = str(tk["line_name"])
            tk_label = tk_lname if "支管" in tk_lname else f"{tk_lname}支管"
            b_bot_txt = f"接 Dn{tk['de']} ({tk_label})"
            b_w = max(18.0, len(b_bot_txt) * 1.48 + 2.0)

            # 生成候选引出方案（含近邻跨点越线起架与左右上下备选）
            dy_dn1 = -(8.5 + tk_i * 7.5)
            dy_dn2 = -(15.5 + tk_i * 7.5)
            dy_up1 = 10.0 + tk_i * 7.5
            cands: List[Tuple[float, float, bool]] = [
                (nx + 5.5, ny_pc + dy_dn1, False),
                (nx - 5.5, ny_pc + dy_dn1, True),
                (nx + 6.5, ny_pc + dy_dn2, False),
                (nx - 6.5, ny_pc + dy_dn2, True),
                (nx + 5.5, ny_pc + dy_up1, False),
                (nx - 5.5, ny_pc + dy_up1, True),
            ]
            # 若右侧紧邻节点在横架范围内，添加“跨过右邻节点 +3.0mm 起横架”候选
            right_nbs = sorted(ox for ox in other_node_xs if nx < ox <= nx + b_w + 8.0)
            for r_nb in right_nbs[:2]:
                cands.append((r_nb + 3.0, ny_pc + dy_dn1, False))
                cands.append((r_nb + 3.0, ny_pc + dy_dn2, False))
                cands.append((r_nb + 3.0, ny_pc + dy_up1, False))
            # 若左侧紧邻节点在横架范围内，添加“跨过左邻节点 -3.0mm 向左起横架”候选
            left_nbs = sorted((ox for ox in other_node_xs if nx - b_w - 8.0 <= ox < nx), reverse=True)
            for l_nb in left_nbs[:2]:
                cands.append((l_nb - 3.0, ny_pc + dy_dn1, True))
                cands.append((l_nb - 3.0, ny_pc + dy_dn2, True))
                cands.append((l_nb - 3.0, ny_pc + dy_up1, True))

            def _score_branch_cand(kx_c: float, ky_c: float, left_c: bool) -> float:
                x0_c = (kx_c - b_w) if left_c else kx_c
                x1_c = kx_c if left_c else (kx_c + b_w)
                y0_c, y1_c = ky_c - 3.2, ky_c + 3.2
                pen = 0.0
                # 1) 越界重罚
                if x0_c < data_x0 + 1.0 or x1_c > sheet_ox + spec["inner_x1"] - 3.0:
                    pen += 1000.0
                if y0_c < y_base + 2.0 or y1_c > base_rail_y - 3.0:
                    pen += 1000.0
                # 2) 横架跨过任意其他节点黄色竖向点划线 -> 重罚！
                for ox in other_node_xs:
                    if x0_c - 1.2 <= ox <= x1_c + 1.2:
                        pen += 220.0
                # 3) 与已放置支管标注碰撞
                for bx0_p, by0_p, bx1_p, by1_p in placed_branch_boxes:
                    if not (x1_c < bx0_p or x0_c > bx1_p or y1_c < by0_p or y0_c > by1_p):
                        pen += 160.0
                # 4) 压到管线或地面线检测（采样横架左/中/右三点）
                for sx_t in (x0_c + 1.0, 0.5 * (x0_c + x1_c), x1_c - 1.0):
                    st_t = max(s_start, min(s_end, s_start + (sx_t - data_x0) / kx))
                    sp_t = _interp_sample_at(clipped, st_t)
                    yt_bot = _y_lower(float(sp_t["pipe_bottom_elev"])) - 1.4
                    yt_top = _y_lower(float(sp_t["ground_elev"])) + 1.4
                    if not (y1_c < yt_bot or y0_c > yt_top):
                        pen += 90.0
                # 5) 偏好贴近起点且位于管线下方
                pen += 0.35 * abs(kx_c - nx)
                if ky_c > ny_pc:
                    pen += 18.0
                return pen

            best_cand = min(cands, key=lambda c: _score_branch_cand(c[0], c[1], c[2]))
            bx_knee, by_knee, go_left = best_cand
            box_x0 = (bx_knee - b_w) if go_left else bx_knee
            box_x1 = bx_knee if go_left else (bx_knee + b_w)
            placed_branch_boxes.append((box_x0, by_knee - 3.2, box_x1, by_knee + 3.2))

            msp.add_line((nx, ny_pc), (bx_knee, by_knee), dxfattribs={"layer": "给水纵断支管标注", "color": 7})
            bx_end = (bx_knee - b_w) if go_left else (bx_knee + b_w)
            msp.add_line((bx_knee, by_knee), (bx_end, by_knee), dxfattribs={"layer": "给水纵断支管标注", "color": 7})
            msp.add_mtext(
                f"{{\\W0.6;{b_top_txt}}}",
                dxfattribs={
                    "layer": "给水纵断支管标注",
                    "color": 7,
                    "style": "HyStandard",
                    "char_height": 2.3,
                    "attachment_point": 9 if go_left else 7,
                    "insert": (bx_knee + (-0.8 if go_left else 0.8), by_knee + 0.6),
                },
            )
            msp.add_mtext(
                f"{{\\W0.6;{b_bot_txt}}}",
                dxfattribs={
                    "layer": "给水纵断支管标注",
                    "color": 7,
                    "style": "HyStandard",
                    "char_height": 2.3,
                    "attachment_point": 3 if go_left else 1,
                    "insert": (bx_knee + (-0.8 if go_left else 0.8), by_knee - 0.6),
                },
            )

    # 11. 绘制水压线（贴近本页最高节点/支管标注动态落位，彻底消除中间大段黑空，且不超内框顶边）
    if upper_ruler_info is not None:
        u_h_mm = float(upper_ruler_info.get("h_mm", upper_ruler_info["top_y"] - upper_ruler_info["base_y"]))
        actual_node_top = max((float(p["ry"]) + 3.5 for p in node_label_plans if p and "ry" in p), default=lower_ruler_top_y)
        actual_branch_top = max((float(box[3]) for box in placed_branch_boxes), default=lower_ruler_top_y)
        actual_lower_top = max(lower_ruler_top_y + 4.0, max_curve_y + 6.0, actual_node_top, actual_branch_top)
        hgl_gap = 14.0 if paper_size.upper() == "A2" else 10.0
        u_base = min(upper_max_y - u_h_mm - 2.0, actual_lower_top + hgl_gap)
        u_base = max(lower_ruler_top_y + 10.0, u_base)
        if u_base + u_h_mm > upper_max_y:
            u_base = upper_max_y - u_h_mm
        upper_ruler_info["base_y"] = u_base
        upper_ruler_info["top_y"] = u_base + u_h_mm

        u_datum = upper_ruler_info["datum_e"]
        u_top = upper_ruler_info["top_e"]
        u_step = upper_ruler_info["step_m"]
        u_ky = upper_ruler_info["ky"]
        _draw_zebra_ruler(
            msp, rx_left, rx_right, u_base, u_datum, u_top, u_step, u_ky,
            title_dx=-1.5, title_dy=2.2,
        )

        def _y_hgl(elev_m: float) -> float:
            return u_base + (elev_m - u_datum) * u_ky
    else:
        def _y_hgl(elev_m: float) -> float:
            return _y_lower(elev_m)

    hgl_dyn_xy = _dedup_consecutive_xy([(_x_of(float(p["station_m"])), _y_hgl(float(p["hgl_dyn"]))) for p in clipped])
    if show_dyn_hgl and len(hgl_dyn_xy) >= 2:
        msp.add_lwpolyline(
            hgl_dyn_xy,
            dxfattribs={"layer": "00", "color": 1, "linetype": "CONTINUOUS", "const_width": 0.0},
        )
        mid_x = 0.5 * (data_x0 + data_x1)
        mid_sta = 0.5 * (s_start + s_end)
        mid_hgl_y = _y_hgl(float(_interp_sample_at(clipped, mid_sta)["hgl_dyn"]))
        msp.add_mtext(
            "水压线",
            dxfattribs={
                "layer": "纵断面图",
                "style": "HyStandard",
                "char_height": 2.5,
                "attachment_point": 8,  # Bottom Center
                "insert": (mid_x, mid_hgl_y + 1.8),
            },
        )

    if show_sta_hgl:
        hgl_sta_xy = _dedup_consecutive_xy([(_x_of(float(p["station_m"])), _y_hgl(float(p["hgl_sta"]))) for p in clipped])
        if len(hgl_sta_xy) >= 2:
            msp.add_lwpolyline(
                hgl_sta_xy,
                dxfattribs={"layer": "00", "color": 6, "linetype": "DASHED", "const_width": 0.0},
            )
            mid_sta = 0.5 * (s_start + s_end)
            mid_sta_y = _y_hgl(float(_interp_sample_at(clipped, mid_sta)["hgl_sta"]))
            msp.add_mtext(
                "静水压线",
                dxfattribs={
                    "layer": "纵断面图",
                    "color": 6,
                    "style": "HyStandard",
                    "char_height": 2.3,
                    "attachment_point": 8,
                    "insert": (data_x0 + 0.72 * data_w, mid_sta_y + 1.6),
                },
            )

    # 11.1 水头参考线（沿管中心 + ref_head_m，醒目橙色虚线 + 右端 `{ref_head_m}m 参考线` 标注）
    if show_ref_line and ref_head_m > 0.0:
        ref_xy = _dedup_consecutive_xy([
            (_x_of(float(p["station_m"])), _y_hgl(float(p["pipe_center_elev"]) + ref_head_m)) for p in clipped
        ])
        if len(ref_xy) >= 2:
            msp.add_lwpolyline(
                ref_xy,
                dxfattribs={"layer": "00", "color": 30, "linetype": "DASHED", "lineweight": 40, "const_width": 0.35},
            )
            ref_txt = f"{_format_ref_head_num(ref_head_m)}m 参考线"
            rx_last, ry_last = ref_xy[-1]
            txt_in_left = (rx_last - data_x0) > (data_x1 - rx_last)
            msp.add_mtext(
                ref_txt,
                dxfattribs={
                    "layer": "纵断面图",
                    "color": 30,
                    "style": "HyStandard",
                    "char_height": 2.5,
                    "attachment_point": 9 if txt_in_left else 7,  # Bottom Right / Bottom Left
                    "insert": (rx_last - 1.2 if txt_in_left else rx_last + 1.2, ry_last + 1.6),
                },
            )

    # 12. 三线引出标注（自然地面线 / 给水管顶线 / 给水管底线 + DistLabelSymbol1，黄色 col=2）
    if data_w >= 28.0 and (show_ground or show_pipe):
        node_xs = sorted([data_x0] + [_x_of(float(nd["station_m"])) for nd in sheet_nodes] + [data_x1])
        best_x = 0.5 * (data_x0 + data_x1)
        best_score = -1.0
        target_mid = data_x0 + 0.5 * data_w
        for idx_g in range(len(node_xs) - 1):
            a_x, b_x = node_xs[idx_g], node_xs[idx_g + 1]
            gap = b_x - a_x
            if gap < 8.0:
                continue
            mx = 0.5 * (a_x + b_x)
            # 偏好宽度大且靠近图幅中部的区间
            score = gap - 0.15 * abs(mx - target_mid)
            if mx > data_x1 - 18.0:
                score -= 20.0
            if score > best_score:
                best_score = score
                best_x = mx

        call_sta = s_start + (best_x - data_x0) / kx
        sp_call = _interp_sample_at(clipped, call_sta)
        cy_g = _y_lower(float(sp_call["ground_elev"]))
        cy_c = _y_lower(float(sp_call["pipe_crown_elev"]))
        cy_b = _y_lower(float(sp_call["pipe_bottom_elev"]))

        for yy in (cy_g, cy_c, cy_b):
            msp.add_blockref(
                "DistLabelSymbol1",
                (best_x, yy),
                dxfattribs={"layer": "纵断面图", "color": 2, "xscale": 0.4243, "yscale": 0.4243},
            )

        # 三层引出横架，智能避开顶部节点 rail
        call_top = min(base_rail_y - 4.0, cy_g + 32.0)
        if call_top < cy_g + 15.0:
            call_top = min(base_rail_y - 2.5, cy_g + 18.0)
        shelf_len = 15.5
        go_left_c = (best_x + shelf_len > data_x1 - 2.0)
        sx_end = best_x - shelf_len if go_left_c else best_x + shelf_len
        txt_x = best_x - 1.0 if go_left_c else best_x + 1.0
        txt_att = 9 if go_left_c else 7  # Bottom Right / Bottom Left

        msp.add_line((best_x, cy_b), (best_x, call_top), dxfattribs={"layer": "纵断面图", "color": 2})
        call_labels = [
            ("自然地面线", show_ground),
            ("给水管顶线", show_pipe),
            ("给水管底线", show_pipe),
        ]
        li = 0
        for lbl, vis in call_labels:
            if not vis:
                continue
            sy = call_top - li * 5.2
            li += 1
            msp.add_line((best_x, sy), (sx_end, sy), dxfattribs={"layer": "纵断面图", "color": 2})
            msp.add_mtext(
                f"{{\\H1.1x;\\W0.7;{lbl}}}",
                dxfattribs={
                    "layer": "纵断面图",
                    "color": 2,
                    "style": "HyStandard",
                    "char_height": 2.4,
                    "attachment_point": txt_att,
                    "insert": (txt_x, sy + 0.7),
                },
            )

    # 13. 按 profile_config 动态绘制底部表头数据区（横线 / 节点竖线 / 逐栏数据填充）
    layout_rows: List[Dict[str, Any]] = list(layout.get("rows") or [])
    row_by_key: Dict[str, Dict[str, Any]] = {str(r["key"]): r for r in layout_rows}
    table_h = float(header_total_h)
    has_row = lambda k: k in row_by_key  # noqa: E731

    def _row_h_of(key: str) -> float:
        return max(3.0, float(row_by_key[key]["height_mm"]))

    def _row_cy_of(key: str) -> float:
        r = row_by_key[key]
        return hy0 + 0.5 * (float(r["y_bot"]) + float(r["y_top"]))

    def _row_text_h(key: str, fallback: float = 2.5) -> float:
        r = row_by_key[key]
        ut = r.get("user_text_height_mm")
        base = float(ut) if ut else float(r.get("default_text_height_mm") or fallback)
        return max(1.0, min(base, _row_h_of(key) * 0.70))

    # 13.1 表头底线 / 各栏顶线（动态行高）
    y_edges = {0.0, round(table_h, 4)}
    for r in layout_rows:
        y_edges.add(round(float(r["y_bot"]), 4))
        y_edges.add(round(float(r["y_top"]), 4))
    for y_rel in sorted(y_edges):
        msp.add_line((data_x0, hy0 + y_rel), (data_x1, hy0 + y_rel), dxfattribs={"layer": "纵断面图"})
    msp.add_line((data_x0, hy0), (data_x0, hy0 + table_h), dxfattribs={"layer": "纵断面图"})
    msp.add_line((data_x1, hy0), (data_x1, hy0 + table_h), dxfattribs={"layer": "纵断面图"})

    # 13.2 逐管段竖分隔线（管径与管材已改为同值合并后独立画边界线，此处仅处理逐段栏）
    seg_row_keys = [k for k in ("dia_slope", "horiz_dist", "slope_dist") if has_row(k)]
    if seg_row_keys:
        for seg in sheet_segs:
            x0 = _x_of(seg["vis_s0"])
            x1 = _x_of(seg["vis_s1"])
            if x1 - x0 < 0.1:
                continue
            for rk in seg_row_keys:
                ry0 = hy0 + float(row_by_key[rk]["y_bot"])
                ry1 = hy0 + float(row_by_key[rk]["y_top"])
                msp.add_line((x0, ry0), (x0, ry1), dxfattribs={"layer": "纵断面图"})
                msp.add_line((x1, ry0), (x1, ry1), dxfattribs={"layer": "纵断面图"})

    # 13.3 节点竖线（井编号 / 井编号及规格各栏独立绘制；平面简图不画穿心竖线以免遮挡缩略图）
    node_row_keys = [k for k in ("well_no", "well_no_spec") if has_row(k)]
    node_xs_tbl = [_x_of(float(nd["station_m"])) for nd in sheet_nodes]
    if node_row_keys:
        for nx_line in node_xs_tbl:
            if data_x0 + 0.4 < nx_line < data_x1 - 0.4:
                for rk in node_row_keys:
                    ry0 = hy0 + float(row_by_key[rk]["y_bot"])
                    ry1 = hy0 + float(row_by_key[rk]["y_top"])
                    msp.add_line(
                        (nx_line, ry0), (nx_line, ry1),
                        dxfattribs={"layer": "纵断面图", "color": 8},
                    )

    def _add_cell_text(
        key: str,
        txt: str,
        x: float,
        color: Optional[int] = None,
        max_w: Optional[float] = None,
        vertical: bool = True,
        two_line: Optional[Tuple[str, str]] = None,
        align_att: int = 5,
    ) -> None:
        """在指定栏内填写文字，支持窄格自动压字高 / 转 90° 竖排兜底。"""
        rh = _row_h_of(key)
        base_h = _row_text_h(key, fallback=min(2.3, rh * 0.5))
        avail = float(max_w) if max_w is not None else max(2.0, data_x1 - data_x0)

        if two_line:
            th = max(1.1, min(base_h, rh * 0.40))
            for li, line_txt in enumerate(two_line):
                if not line_txt:
                    continue
                w_est = _est_text_width(line_txt, th)
                if w_est > avail - 0.4 and w_est > 1e-6:
                    th = max(1.0, th * (avail - 0.4) / w_est)
                att = {
                    "layer": "纵断面图", "style": "HyStandard", "char_height": th,
                    "attachment_point": 5,
                    "insert": (x, _row_cy_of(key) + (0.5 if li == 0 else -1.0) * min(rh * 0.22, 1.9)),
                }
                if color is not None:
                    att["color"] = color
                msp.add_mtext(f"{{\\W0.6;{line_txt}}}", dxfattribs=att)
            return

        th = base_h
        est_w = _est_text_width(txt, th)
        if vertical or est_w > avail - 0.6:
            # 竖排兜底：字高受格宽约束，字长受行高约束
            if est_w > avail - 0.6 and est_w > 1e-6:
                th = max(1.0, th * (avail - 0.6) / est_w)
            est_len = _est_text_width(txt, th)
            if est_len > rh - 1.0 and est_len > 1e-6:
                th = max(0.9, th * (rh - 1.0) / est_len)
            att = {
                "layer": "纵断面图", "style": "HyStandard", "char_height": th,
                "rotation": 90.0, "attachment_point": 5, "insert": (x, _row_cy_of(key)),
            }
            if color is not None:
                att["color"] = color
            msp.add_mtext(f"{{\\W0.6;{txt}}}", dxfattribs=att)
            return

        att = {
            "layer": "纵断面图", "style": "HyStandard", "char_height": th,
            "attachment_point": align_att, "insert": (x, _row_cy_of(key)),
        }
        if color is not None:
            att["color"] = color
        msp.add_mtext(f"{{\\W0.6;{txt}}}", dxfattribs=att)

    # 13.4 桩号行/整桩号列候选（节点优先，其次幅起止边，再次整桩号）
    if h_scale >= 1500.0:
        tick_step_m = 50.0
    elif h_scale >= 750.0:
        tick_step_m = 20.0
    else:
        tick_step_m = 10.0

    col_cands: List[Tuple[float, int, bool]] = []
    for nd in sheet_nodes:
        col_cands.append((float(nd["station_m"]), 2, False))
    col_cands.append((s_start, 1, abs(s_start % tick_step_m) < 1e-4))
    col_cands.append((s_end, 1, abs(s_end % tick_step_m) < 1e-4))

    first_tick = math.ceil((s_start + 1e-4) / tick_step_m) * tick_step_m
    tk_sta = first_tick
    while tk_sta < s_end - 1e-4:
        col_cands.append((tk_sta, 0, True))
        tk_sta += tick_step_m

    placed_cols: List[Tuple[float, float, int, bool]] = []
    node_cands = sorted([c for c in col_cands if c[1] == 2], key=lambda c: c[0])
    for sta_m, prio, is_tick in node_cands:
        x_raw = _x_of(sta_m)
        if placed_cols and abs(x_raw - placed_cols[-1][0]) < 0.05:
            continue
        x_draw = max(data_x0 + 1.8, min(data_x1 - 1.8, x_raw))
        if placed_cols and (x_draw - placed_cols[-1][0]) < 2.7:
            x_draw = min(data_x1 - 1.6, placed_cols[-1][0] + 2.7)
        placed_cols.append((x_draw, sta_m, prio, is_tick))

    other_cands = sorted([c for c in col_cands if c[1] < 2], key=lambda c: (-c[1], c[0]))
    for sta_m, prio, is_tick in other_cands:
        x_raw = _x_of(sta_m)
        x_draw = max(data_x0 + 1.8, min(data_x1 - 1.8, x_raw))
        min_d = min((abs(x_draw - px) for px, _, _, _ in placed_cols), default=999.0)
        if min_d >= 3.1:
            placed_cols.append((x_draw, sta_m, prio, is_tick))

    placed_cols.sort(key=lambda c: c[0])

    # 13.5 竖排数值栏填充
    vertical_rows = [
        k for k in (
            "nat_ground_elev", "des_ground_elev", "pipe_invert_elev", "pipe_center_elev",
            "pipe_invert_depth", "pipe_cover", "dyn_free_head", "pipe_station",
        ) if has_row(k)
    ]
    for key in vertical_rows:
        for x_draw, sta_m, _prio, is_tick in placed_cols:
            sp = _interp_sample_at(clipped, sta_m)
            g_e = float(sp["ground_elev"])
            inv_e = float(sp["pipe_inner_invert_elev"])
            center_e = float(sp["pipe_center_elev"])
            if key == "nat_ground_elev":
                txt_v, col_ov = f"{g_e:.3f}", None
            elif key == "des_ground_elev":
                # 设计地面标高默认 = 原地面高，数值严格同地面标高
                txt_v, col_ov = f"{g_e:.3f}", None
            elif key == "pipe_invert_elev":
                txt_v, col_ov = f"{inv_e:.3f}", None
            elif key == "pipe_center_elev":
                txt_v, col_ov = f"{center_e:.3f}", None
            elif key == "pipe_invert_depth":
                txt_v, col_ov = f"{max(0.0, g_e - inv_e):.2f}", None
            elif key == "pipe_cover":
                cov_s = f"{float(sp['cover_m']):.2f}".rstrip("0").rstrip(".")
                txt_v, col_ov = (cov_s or "0"), 7
            elif key == "dyn_free_head":
                txt_v, col_ov = f"{float(sp['hgl_dyn']) - center_e:.2f}", None
            else:  # pipe_station
                txt_v, col_ov = _format_station_cad(sta_m, exact_tick=is_tick), None
            _add_cell_text(key, txt_v, x_draw, color=col_ov, vertical=True)

    # 13.6 井编号 / 井编号及规格 / 平面简图（按节点逐列，窄格竖排兜底）
    for idx_n, nd in enumerate(sheet_nodes):
        nx = node_xs_tbl[idx_n]
        nn_txt = str(nd["node_number"])
        de_n = int(nd.get("de") or 0)
        wt = str(nd.get("well_type") or "")
        left_gap = (nx - node_xs_tbl[idx_n - 1]) if idx_n > 0 else 999.0
        right_gap = (node_xs_tbl[idx_n + 1] - nx) if idx_n + 1 < len(sheet_nodes) else 999.0
        min_gap = min(left_gap, right_gap)
        cell_w = max(2.0, min(min_gap, 22.0))

        def _col_x(x_target: float) -> float:
            return max(data_x0 + 1.8, min(data_x1 - 1.8, x_target))

        if has_row("well_no"):
            if min_gap >= 10.5:
                _add_cell_text("well_no", nn_txt, _col_x(nx), max_w=cell_w, vertical=False)
            else:
                _add_cell_text("well_no", nn_txt, _col_x(nx), max_w=cell_w, vertical=True)

        if has_row("well_no_spec"):
            well_spec_s = str(nd.get("well_spec") or nd.get("chamber_spec") or "").strip()
            wt_clean = wt.strip()
            if wt_clean and wt_clean not in ("一般节点", "末端", "-"):
                spec_txt = f"{nn_txt} {well_spec_s}{wt_clean}" if well_spec_s else f"{nn_txt} {wt_clean}"
            elif well_spec_s:
                spec_txt = f"{nn_txt} {well_spec_s}"
            else:
                spec_txt = nn_txt
            _add_cell_text("well_no_spec", spec_txt, _col_x(nx), max_w=cell_w, vertical=(cell_w < 9.5))

    # 13.6.5 管径 / 管材相邻同值合并标注（本幅内合并连续相同区段，去掉中间多余竖线，每幅图至少显示 1 个）
    def _draw_merged_seg_row(row_key: str, val_fn: Any, min_horiz_w: float) -> None:
        if not has_row(row_key):
            return
        runs: List[Tuple[float, float, str]] = []
        for seg in sheet_segs:
            sx0 = _x_of(seg["vis_s0"])
            sx1 = _x_of(seg["vis_s1"])
            if sx1 - sx0 < 0.05:
                continue
            val = str(val_fn(seg))
            if runs and runs[-1][2] == val and abs(sx0 - runs[-1][1]) <= 0.5:
                runs[-1] = (runs[-1][0], max(runs[-1][1], sx1), val)
            else:
                runs.append((sx0, sx1, val))
        if not runs and sheet_segs:
            # 兜底：极端极短幅也保证每幅至少显示 1 个
            runs.append((data_x0, data_x1, str(val_fn(sheet_segs[0]))))
        r_meta = row_by_key[row_key]
        ry0 = hy0 + float(r_meta["y_bot"])
        ry1 = hy0 + float(r_meta["y_top"])
        for rx0, rx1, val in runs:
            if rx0 > data_x0 + 0.15:
                msp.add_line((rx0, ry0), (rx0, ry1), dxfattribs={"layer": "纵断面图"})
            if rx1 < data_x1 - 0.15:
                msp.add_line((rx1, ry0), (rx1, ry1), dxfattribs={"layer": "纵断面图"})
            rw = rx1 - rx0
            _add_cell_text(
                row_key,
                val,
                0.5 * (rx0 + rx1),
                max_w=max(1.6, rw - 0.6),
                vertical=(rw < min_horiz_w),
            )

    _draw_merged_seg_row("pipe_dia", lambda seg: f"De{int(seg['de'])}", min_horiz_w=7.5)
    _draw_merged_seg_row("pipe_material", lambda seg: _format_pipe_material_mpa(seg.get("sdr")), min_horiz_w=12.5)

    # 13.7 管径及坡度 / 平面距离 / 坡度及平面距离（按管段逐格）
    prev_seg_de: Optional[int] = None
    for seg in sheet_segs:
        x0 = _x_of(seg["vis_s0"])
        x1 = _x_of(seg["vis_s1"])
        sw = x1 - x0
        if sw < 0.1:
            continue
        cur_de = int(seg["de"])
        de_txt = f"De{cur_de}"
        sl_txt = f"i={seg['slope_pct']:.2f}"
        xm = 0.5 * (x0 + x1)

        if has_row("slope_dist"):
            pair = (f"i={seg['slope_pct']:.2f}%", f"L={seg['length']:.2f}m")
            if sw >= 14.0:
                _add_cell_text("slope_dist", "", xm, max_w=sw, two_line=pair)
            else:
                _add_cell_text("slope_dist", pair[0], x0 + 0.30 * sw, max_w=max(1.6, sw * 0.42), vertical=True)
                _add_cell_text("slope_dist", pair[1], x0 + 0.72 * sw, max_w=max(1.6, sw * 0.42), vertical=True)

        if has_row("dia_slope"):
            # 坡度斜线（顺坡 \，逆坡 /）
            rs = row_by_key["dia_slope"]
            y_b = hy0 + float(rs["y_bot"])
            y_t = hy0 + float(rs["y_top"])
            if seg["slope_dir"] <= 0:
                msp.add_line((x0, y_t), (x1, y_b), dxfattribs={"layer": "纵断面图"})
            else:
                msp.add_line((x0, y_b), (x1, y_t), dxfattribs={"layer": "纵断面图"})
            if sw >= 14.0:
                y_left = y_b + 0.30 * (y_t - y_b) if seg["slope_dir"] <= 0 else y_b + 0.70 * (y_t - y_b)
                y_right = y_b + 0.70 * (y_t - y_b) if seg["slope_dir"] <= 0 else y_b + 0.30 * (y_t - y_b)
                for txt_s, xc, yc in ((de_txt, x0 + 0.25 * sw, y_left), (sl_txt, x0 + 0.75 * sw, y_right)):
                    th = _row_text_h("dia_slope", fallback=2.3)
                    msp.add_mtext(
                        f"{{\\W0.6;{txt_s}}}",
                        dxfattribs={"layer": "纵断面图", "style": "HyStandard", "char_height": th, "attachment_point": 5, "insert": (xc, yc)},
                    )
            elif sw >= 8.5:
                th = max(1.2, min(_row_text_h("dia_slope", fallback=2.3), (y_t - y_b) * 0.3))
                if seg["slope_dir"] <= 0:
                    msp.add_mtext(f"{{\\W0.6;{de_txt}}}", dxfattribs={"layer": "纵断面图", "style": "HyStandard", "char_height": th, "attachment_point": 7, "insert": (x0 + 0.7, y_b + 0.6)})
                    msp.add_mtext(f"{{\\W0.6;{sl_txt}}}", dxfattribs={"layer": "纵断面图", "style": "HyStandard", "char_height": th, "attachment_point": 3, "insert": (x1 - 0.7, y_t - 0.6)})
                else:
                    msp.add_mtext(f"{{\\W0.6;{de_txt}}}", dxfattribs={"layer": "纵断面图", "style": "HyStandard", "char_height": th, "attachment_point": 1, "insert": (x0 + 0.7, y_t - 0.6)})
                    msp.add_mtext(f"{{\\W0.6;{sl_txt}}}", dxfattribs={"layer": "纵断面图", "style": "HyStandard", "char_height": th, "attachment_point": 9, "insert": (x1 - 0.7, y_b + 0.6)})
            elif sw >= 2.2:
                cy_s = 0.5 * (y_b + y_t)
                th = max(1.2, min(_row_text_h("dia_slope", fallback=2.3), (y_t - y_b) * 0.28))
                if prev_seg_de is not None and prev_seg_de == cur_de:
                    msp.add_mtext(f"{{\\W0.6;{sl_txt}}}", dxfattribs={"layer": "纵断面图", "style": "HyStandard", "char_height": th, "rotation": 90.0, "attachment_point": 5, "insert": (xm, cy_s)})
                elif sw >= 4.2:
                    msp.add_mtext(f"{{\\W0.6;{de_txt}}}", dxfattribs={"layer": "纵断面图", "style": "HyStandard", "char_height": th, "rotation": 90.0, "attachment_point": 5, "insert": (x0 + 0.28 * sw, cy_s)})
                    msp.add_mtext(f"{{\\W0.6;{sl_txt}}}", dxfattribs={"layer": "纵断面图", "style": "HyStandard", "char_height": th, "rotation": 90.0, "attachment_point": 5, "insert": (x0 + 0.72 * sw, cy_s)})
                else:
                    msp.add_mtext(f"{{\\W0.6;{de_txt}}}", dxfattribs={"layer": "纵断面图", "style": "HyStandard", "char_height": th, "rotation": 90.0, "attachment_point": 5, "insert": (xm, cy_s)})
            prev_seg_de = cur_de

        if has_row("horiz_dist"):
            len_full_s = f"L={seg['length']:.2f}"
            len_vis_s = f"({seg['vis_len']:.2f})"
            len_txt = f"{len_full_s}{len_vis_s}" if seg["is_truncated"] else len_full_s
            est_w = _est_text_width(len_txt, 2.3)
            if seg["is_truncated"] and sw < max(16.0, est_w + 1.2):
                if sw >= 8.5:
                    _add_cell_text("horiz_dist", "", xm, max_w=sw, two_line=(len_full_s, len_vis_s))
                else:
                    _add_cell_text("horiz_dist", len_full_s, x0 + 0.30 * sw, max_w=max(1.6, sw * 0.42), vertical=True)
                    _add_cell_text("horiz_dist", len_vis_s, x0 + 0.72 * sw, max_w=max(1.6, sw * 0.42), vertical=True)
            elif sw >= 8.5:
                _add_cell_text("horiz_dist", len_txt, xm, max_w=max(2.0, sw - 0.6), vertical=False)
            elif sw >= 2.0:
                v_len_s = len_full_s if len(len_full_s) <= 8 else f"L={seg['length']:.1f}"
                _add_cell_text("horiz_dist", v_len_s, xm, max_w=max(1.6, sw), vertical=True)

    # 13.8 平面简图（参考 CAD 节点缩略图风格：每节点按真实平面方位绘制上下游及支管投影红线 + 水流箭头）
    if has_row("plan_sketch") and len(sheet_nodes) >= 1:
        pr = row_by_key["plan_sketch"]
        py_bot = hy0 + float(pr["y_bot"])
        py_top = hy0 + float(pr["y_top"])
        py_mid = 0.5 * (py_bot + py_top)
        avail_ry = max(1.4, (py_top - py_bot) * 0.5 - 1.1)

        def _fallback_arms_for_idx(i_nd: int) -> List[Dict[str, Any]]:
            out_arms: List[Dict[str, Any]] = []
            cur = sheet_nodes[i_nd]
            try:
                cx_w, cy_w = float(cur["plan_x"]), float(cur["plan_y"])
            except (KeyError, TypeError, ValueError):
                return out_arms
            if i_nd > 0:
                prv = sheet_nodes[i_nd - 1]
                try:
                    dx, dy = float(prv["plan_x"]) - cx_w, float(prv["plan_y"]) - cy_w
                    dd = math.hypot(dx, dy)
                    if dd > 1e-6:
                        out_arms.append({"ux": dx / dd, "uy": dy / dd, "is_incoming": True})
                except (KeyError, TypeError, ValueError):
                    pass
            if i_nd + 1 < len(sheet_nodes):
                nxt = sheet_nodes[i_nd + 1]
                try:
                    dx, dy = float(nxt["plan_x"]) - cx_w, float(nxt["plan_y"]) - cy_w
                    dd = math.hypot(dx, dy)
                    if dd > 1e-6:
                        out_arms.append({"ux": dx / dd, "uy": dy / dd, "is_incoming": False})
                except (KeyError, TypeError, ValueError):
                    pass
            return out_arms

        for i_nd, nd in enumerate(sheet_nodes):
            nx = max(data_x0 + 1.2, min(data_x1 - 1.2, node_xs_tbl[i_nd]))
            # 顶部极短对位小刻度，直观对齐上方桩号且绝不穿透节点图形
            if data_x0 + 0.4 < node_xs_tbl[i_nd] < data_x1 - 0.4:
                msp.add_line((node_xs_tbl[i_nd], py_top), (node_xs_tbl[i_nd], py_top - 0.7), dxfattribs={"layer": "纵断面图", "color": 8})

            left_allow = (nx - node_xs_tbl[i_nd - 1]) * 0.42 if i_nd > 0 else 5.6
            right_allow = (node_xs_tbl[i_nd + 1] - nx) * 0.42 if i_nd + 1 < len(sheet_nodes) else 5.6
            avail_rx = max(1.2, min(left_allow, right_allow))
            arm_r_base = min(5.6, avail_ry, avail_rx)
            r_well = max(0.55, min(1.05, arm_r_base * 0.22))

            # 节点中心井室符号（实体井双圈、普通节点单圈，红色醒目）
            msp.add_circle((nx, py_mid), radius=r_well, dxfattribs={"layer": "给水纵断节点", "color": 1})
            if nd.get("is_well_box"):
                msp.add_circle((nx, py_mid), radius=max(0.25, r_well * 0.52), dxfattribs={"layer": "给水纵断节点", "color": 1})

            n_idx_v = nd.get("node_idx")
            arms = None
            if node_plan_arms is not None and n_idx_v is not None:
                try:
                    arms = node_plan_arms.get(int(n_idx_v))
                except (TypeError, ValueError):
                    arms = None
            if not arms:
                arms = _fallback_arms_for_idx(i_nd)

            for arm in (arms or []):
                ux = float(arm["ux"])
                uy = float(arm["uy"])
                is_in = bool(arm.get("is_incoming"))
                # 按单臂方向独立裁剪，保证即使在首尾边缘也不越出表格四边
                r_lim = arm_r_base
                if ux > 1e-6:
                    r_lim = min(r_lim, (data_x1 - 0.45 - nx) / ux)
                elif ux < -1e-6:
                    r_lim = min(r_lim, (nx - (data_x0 + 0.45)) / (-ux))
                if uy > 1e-6:
                    r_lim = min(r_lim, (py_top - 0.55 - py_mid) / uy)
                elif uy < -1e-6:
                    r_lim = min(r_lim, (py_mid - (py_bot + 0.55)) / (-uy))
                if r_lim <= r_well + 0.30:
                    continue

                p_s = (nx + ux * r_well, py_mid + uy * r_well)
                p_e = (nx + ux * r_lim, py_mid + uy * r_lim)
                msp.add_lwpolyline(
                    [p_s, p_e],
                    dxfattribs={"layer": "给水纵断主管", "color": 1, "const_width": 0.22},
                )
                # 水流方向小箭头（来水指向中心、去水/支管背离中心）
                seg_len = r_lim - r_well
                if seg_len >= 1.35:
                    t_mid = r_well + 0.56 * seg_len
                    fx, fy = (-ux, -uy) if is_in else (ux, uy)
                    px_perp, py_perp = -fy, fx
                    a_len = min(1.15, seg_len * 0.34)
                    a_half_w = a_len * 0.44
                    tip_x = nx + ux * t_mid + fx * (0.45 * a_len)
                    tip_y = py_mid + uy * t_mid + fy * (0.45 * a_len)
                    base_x = tip_x - fx * a_len
                    base_y = tip_y - fy * a_len
                    w1 = (base_x + px_perp * a_half_w, base_y + py_perp * a_half_w)
                    w2 = (base_x - px_perp * a_half_w, base_y - py_perp * a_half_w)
                    msp.add_lwpolyline(
                        [w1, (tip_x, tip_y), w2],
                        dxfattribs={"layer": "纵断面图", "color": 7, "const_width": 0.0},
                    )

    return {
        "line_name": line_name,
        "sheet_idx": sheet_idx,
        "sheet_total": sheet_total,
        "origin_xy": [round(sheet_ox, 3), round(sheet_oy, 3)],
        "bbox": [round(sheet_ox, 3), round(sheet_oy, 3), round(sheet_ox + W, 3), round(sheet_oy + H, 3)],
        "s_start": s_start,
        "s_end": s_end,
        "h_scale": float(h_scale),
        "v_scale": float(v_scale),
        "node_count": len(sheet_nodes),
        "segment_count": len(sheet_segs),
        "has_upper_hgl_ruler": upper_ruler_info is not None,
        "takeoff_count": sum(len(nd.get("takeoffs") or []) for nd in sheet_nodes),
        "header_total_h": round(table_h, 3),
        "header_block": header_block_name,
        "enabled_rows": [str(r["key"]) for r in layout_rows],
        "curves": {str(k): bool(v) for k, v in curves.items()},
        "ref_head_m": ref_head_m,
    }


# =============================================================================
# 5. 原生 AutoCAD .dwg 无头转换引擎（accoreconsole.exe）
# =============================================================================
def find_accoreconsole(accore_path: Optional[Path] = None) -> Path:
    """自动探测本机 AutoCAD accoreconsole.exe。"""
    if accore_path is not None:
        p = Path(accore_path)
        if p.is_file():
            return p
        raise FileNotFoundError(f"指定的 accoreconsole.exe 不存在：{p}")
    hit = shutil.which("accoreconsole.exe")
    if hit:
        return Path(hit)
    for cand in DEFAULT_ACCORE_CANDIDATES:
        p = Path(cand)
        if p.is_file():
            return p
    raise FileNotFoundError("未找到本机 AutoCAD accoreconsole.exe，无法执行无头 DWG 转换。")


def convert_dxf_to_dwg(
    dxf_path: Path,
    dwg_path: Path,
    accore_path: Optional[Path] = None,
    timeout_sec: int = 180,
) -> Dict[str, Any]:
    """调用 accoreconsole.exe 将标准 DXF 转换为原生 AutoCAD 2013 DWG（严格 gbk 写 scr、utf-16-le 读日志）。"""
    dxf_p = Path(dxf_path).resolve()
    dwg_p = Path(dwg_path).resolve()
    if not dxf_p.is_file():
        raise FileNotFoundError(f"待转换 DXF 文件不存在：{dxf_p}")
    dwg_p.parent.mkdir(parents=True, exist_ok=True)
    accore = find_accoreconsole(accore_path)

    # 先写至临时目标避免 _SAVEAS 弹出“是否覆盖 Y/N”阻塞，完成后原子替换
    with tempfile.TemporaryDirectory(prefix="zdm_dxf2dwg_") as tmpdir:
        tmp = Path(tmpdir)
        tmp_dwg = tmp / "out_2013.dwg"
        scr_path = tmp / "convert_to_dwg.scr"
        scr_content = f'_ZOOM _E\n_SAVEAS 2013 "{tmp_dwg.as_posix()}"\n_QUIT\n'
        scr_path.write_text(scr_content, encoding="gbk", errors="replace")

        cmd = [
            str(accore),
            "/i",
            str(dxf_p),
            "/s",
            str(scr_path),
            "/l",
            "zh-CN",
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout_sec)
        stdout_txt = proc.stdout.decode("utf-16-le", errors="replace")
        stderr_txt = proc.stderr.decode("utf-16-le", errors="replace")

        if not tmp_dwg.is_file() or tmp_dwg.stat().st_size == 0:
            tail_log = "\n".join(ln for ln in stdout_txt.splitlines() if ln.strip())[-1200:]
            raise RuntimeError(
                f"accoreconsole.exe DXF->DWG 转换失败（rc={proc.returncode}）：未产出有效 DWG。\n{tail_log}"
            )

        if dwg_p.exists():
            dwg_p.unlink()
        shutil.copy2(str(tmp_dwg), str(dwg_p))

    return {
        "ok": True,
        "accoreconsole": str(accore),
        "dxf_path": str(dxf_p),
        "dwg_path": str(dwg_p),
        "dwg_size_kb": round(dwg_p.stat().st_size / 1024.0, 2),
        "returncode": proc.returncode,
        "stdout_tail": "\n".join(ln for ln in stdout_txt.splitlines() if ln.strip())[-600:],
        "stderr_tail": stderr_txt[-300:] if stderr_txt else "",
    }


# =============================================================================
# 6. 高保真全网成套 & 单路径 DWG/DXF 顶层导出接口
# =============================================================================
def export_full_network_cad(
    bundle: Dict[str, Any],
    hyd_dyn: Optional[Dict[str, Any]] = None,
    hyd_sta: Optional[Dict[str, Any]] = None,
    output_path: Optional[Path] = None,
    fmt: str = "dwg",
    paper_size: str = "A2",
    h_scale: float = 2000.0,
    v_scale: float = 200.0,
    lock_v_scale: bool = False,
    include_static_hgl: bool = False,
    keep_dxf: bool = True,
    accore_path: Optional[Path] = None,
    profile_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """生成全网按图面序不重复成套纵断面 CAD 图纸（支持 `.dwg` 与 `.dxf`，A2 / A3，任意比例尺）。

    `profile_config` 与单路径导出共用同一套动态配置（曲线勾选 / 16 栏表头 / 排序 / 行高 / 字高）。
    """
    fmt_norm = str(fmt or "dwg").strip().lower()
    if fmt_norm not in ("dwg", "dxf"):
        raise ValueError(f"全网 CAD 导出仅支持 'dwg' 或 'dxf'，当前收到：'{fmt}'")
    if float(h_scale) <= 0.0 or float(v_scale) <= 0.0:
        raise ValueError(f"横向/竖向比例尺必须为正数：h_scale={h_scale}, v_scale={v_scale}")

    paper_norm = str(paper_size or "A2").strip().upper()
    spec = get_paper_spec(paper_norm)

    net = build_full_network_line_profiles(bundle, hyd_dyn=hyd_dyn, hyd_sta=hyd_sta)
    cfg = normalize_profile_config(
        profile_config, include_static_hgl=include_static_hgl, ref_head_m_fallback=DEFAULT_REF_HEAD_M
    )
    header_layout = compute_header_layout(cfg, paper_norm)
    doc, cfg, header_layout = create_zdm_document(
        cover_m=net["cover_m"], sdr_desc=net["sdr_desc"],
        profile_config=cfg, paper_size=paper_norm,
    )
    msp = doc.modelspace()

    sheets_meta: List[Dict[str, Any]] = []
    rows_summary: List[Dict[str, Any]] = []
    step_x = spec["step_x"]
    step_y = spec["step_y"]
    node_plan_arms = _build_node_plan_arms(bundle)

    for row_idx, lp in enumerate(net["lines"]):
        sheet_cfgs = _paginate_line(
            lp, spec, h_scale=float(h_scale), v_scale=float(v_scale), lock_v_scale=bool(lock_v_scale),
            lower_max_h=float(header_layout["lower_max_h"]),
        )
        sheet_total = len(sheet_cfgs)
        row_oy = row_idx * step_y
        row_v_scales: List[float] = []

        for col_idx, scfg in enumerate(sheet_cfgs):
            sheet_ox = col_idx * step_x
            sm = _render_single_sheet(
                msp=msp,
                line_profile=lp,
                sheet_cfg=scfg,
                sheet_idx=col_idx + 1,
                sheet_total=sheet_total,
                sheet_ox=sheet_ox,
                sheet_oy=row_oy,
                paper_size=paper_norm,
                h_scale=float(h_scale),
                include_static_hgl=bool(include_static_hgl),
                profile_config=cfg,
                header_layout=header_layout,
                node_plan_arms=node_plan_arms,
            )
            sm["row_idx"] = row_idx
            sm["col_idx"] = col_idx
            sheets_meta.append(sm)
            row_v_scales.append(float(scfg["v_scale"]))

        rows_summary.append({
            "row_idx": row_idx,
            "line_name": lp["line_name"],
            "is_main": lp["is_main"],
            "parent_line": lp["parent_line"],
            "fork_station_str": lp["fork_station_str"],
            "fork_dist_from_root": lp["fork_dist_from_root"],
            "total_len_m": lp["total_len_m"],
            "segment_count": lp["segment_count"],
            "sheet_count": sheet_total,
            "v_scales_used": sorted(set(row_v_scales)),
        })

    # 确定输出路径
    if output_path is None:
        DEFAULT_EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_p = DEFAULT_EXPORTS_DIR / f"全网纵断面图_{paper_norm}_{ts}.{fmt_norm}"
    else:
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)

    dxf_out = out_p.with_suffix(".dxf")
    doc.saveas(str(dxf_out))

    dwg_conv: Optional[Dict[str, Any]] = None
    final_path = dxf_out
    if fmt_norm == "dwg":
        dwg_out = out_p.with_suffix(".dwg")
        dwg_conv = convert_dxf_to_dwg(dxf_out, dwg_out, accore_path=accore_path)
        final_path = dwg_out
        if not keep_dxf and dxf_out.exists():
            dxf_out.unlink()

    return {
        "ok": True,
        "format": fmt_norm,
        "paper_size": paper_norm,
        "h_scale": float(h_scale),
        "v_scale": float(v_scale),
        "lock_v_scale": bool(lock_v_scale),
        "include_static_hgl": bool(cfg["curves"].get("static_hgl")),
        "profile_config": cfg,
        "header_total_h": float(header_layout["header_total_h"]),
        "header_block": str(header_layout["block_name"]),
        "enabled_rows": [str(r["key"]) for r in header_layout["rows"]],
        "file_path": str(final_path.resolve()),
        "file_name": final_path.name,
        "dxf_path": str(dxf_out.resolve()) if dxf_out.exists() else None,
        "size_kb": round(final_path.stat().st_size / 1024.0, 2),
        "row_count": len(rows_summary),
        "total_sheets": len(sheets_meta),
        "total_pipes": net["total_pipes"],
        "unique_pipes": net["unique_pipes"],
        "entity_count": len(msp),
        "rows_summary": rows_summary,
        "sheets": sheets_meta,
        "dwg_conversion": dwg_conv,
    }


def export_profile_dwg(
    profile_data: Dict[str, Any],
    output_path: Optional[Path] = None,
    bundle: Optional[Dict[str, Any]] = None,
    paper_size: str = "A2",
    h_scale: float = 2000.0,
    v_scale: float = 200.0,
    lock_v_scale: bool = False,
    include_static_hgl: bool = False,
    keep_dxf: bool = True,
    accore_path: Optional[Path] = None,
    profile_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """将单条路径纵断面（compute_path_profile 结果）以高保真 A2/A3 分幅排版导出为原生 `.dwg`。"""
    paper_norm = str(paper_size or "A2").strip().upper()
    spec = get_paper_spec(paper_norm)
    lp, cover_m, sdr_desc = _single_profile_to_line_profile(profile_data, bundle=bundle)

    cfg = normalize_profile_config(
        profile_config, include_static_hgl=include_static_hgl, ref_head_m_fallback=DEFAULT_REF_HEAD_M
    )
    doc, cfg, header_layout = create_zdm_document(
        cover_m=cover_m, sdr_desc=sdr_desc, profile_config=cfg, paper_size=paper_norm
    )
    msp = doc.modelspace()
    sheet_cfgs = _paginate_line(
        lp, spec, h_scale=float(h_scale), v_scale=float(v_scale), lock_v_scale=bool(lock_v_scale),
        lower_max_h=float(header_layout["lower_max_h"]),
    )

    node_plan_arms = _build_node_plan_arms(bundle)
    sheets_meta: List[Dict[str, Any]] = []
    for col_idx, scfg in enumerate(sheet_cfgs):
        sm = _render_single_sheet(
            msp=msp,
            line_profile=lp,
            sheet_cfg=scfg,
            sheet_idx=col_idx + 1,
            sheet_total=len(sheet_cfgs),
            sheet_ox=col_idx * spec["step_x"],
            sheet_oy=0.0,
            paper_size=paper_norm,
            h_scale=float(h_scale),
            include_static_hgl=bool(include_static_hgl),
            profile_config=cfg,
            header_layout=header_layout,
            node_plan_arms=node_plan_arms,
        )
        sm["row_idx"] = 0
        sm["col_idx"] = col_idx
        sheets_meta.append(sm)

    if output_path is None:
        DEFAULT_EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        tgt_safe = _safe_filename_part(lp["end_node_number"] or "profile")
        dwg_out = DEFAULT_EXPORTS_DIR / f"纵断面_{tgt_safe}_{paper_norm}_{ts}.dwg"
    else:
        dwg_out = Path(output_path).with_suffix(".dwg")
        dwg_out.parent.mkdir(parents=True, exist_ok=True)

    dxf_out = dwg_out.with_suffix(".dxf")
    doc.saveas(str(dxf_out))
    dwg_conv = convert_dxf_to_dwg(dxf_out, dwg_out, accore_path=accore_path)
    if not keep_dxf and dxf_out.exists():
        dxf_out.unlink()

    return {
        "ok": True,
        "format": "dwg",
        "paper_size": paper_norm,
        "file_path": str(dwg_out.resolve()),
        "file_name": dwg_out.name,
        "dxf_path": str(dxf_out.resolve()) if dxf_out.exists() else None,
        "size_kb": round(dwg_out.stat().st_size / 1024.0, 2),
        "total_sheets": len(sheets_meta),
        "entity_count": len(msp),
        "profile_config": cfg,
        "header_total_h": float(header_layout["header_total_h"]),
        "header_block": str(header_layout["block_name"]),
        "enabled_rows": [str(r["key"]) for r in header_layout["rows"]],
        "include_static_hgl": bool(cfg["curves"].get("static_hgl")),
        "sheets": sheets_meta,
        "dwg_conversion": dwg_conv,
    }


# =============================================================================
# 7. 向后兼容的单路径 JSON / CSV / 轻量 DXF / DWG_SCRIPT 导出器
# =============================================================================
def _enrich_profile_points(
    profile_data: Dict[str, Any],
    bundle: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """为纵断面逐点补充桩号标注、管顶高程及原 CGCS2000 坐标 (x, y)。"""
    nodes_by_idx: Dict[int, Dict[str, Any]] = {}
    pipes_by_pi: Dict[int, Dict[str, Any]] = {}
    origin = {"x": 0.0, "y": 0.0, "z": 0.0}
    if bundle:
        origin = (bundle.get("meta") or {}).get("origin") or origin
        for n in bundle.get("nodes") or []:
            nodes_by_idx[int(n["idx"])] = n
        for p in bundle.get("pipes") or []:
            pipes_by_pi[int(p["pi"])] = p

    ox = float(origin.get("x", 0.0))
    oy = float(origin.get("y", 0.0))

    def _interp_pipe_xy(pi: int, ground_elev: float, rel_frac: float) -> Tuple[Optional[float], Optional[float]]:
        pm = pipes_by_pi.get(pi)
        if not pm:
            return None, None
        lg_pts = pm.get("local_ground_pts") or []
        if len(lg_pts) >= 2:
            cum = [0.0]
            for i in range(1, len(lg_pts)):
                dx = float(lg_pts[i][0]) - float(lg_pts[i - 1][0])
                dy = float(lg_pts[i][1]) - float(lg_pts[i - 1][1])
                cum.append(cum[-1] + math.hypot(dx, dy))
            tot = cum[-1]
            if tot > 1e-9:
                target_d = max(0.0, min(1.0, rel_frac)) * tot
                for i in range(1, len(cum)):
                    if cum[i] >= target_d - 1e-9:
                        seg_l = cum[i] - cum[i - 1]
                        t = ((target_d - cum[i - 1]) / seg_l) if seg_l > 1e-9 else 0.0
                        lx = float(lg_pts[i - 1][0]) + t * (float(lg_pts[i][0]) - float(lg_pts[i - 1][0]))
                        ly = float(lg_pts[i - 1][1]) + t * (float(lg_pts[i][1]) - float(lg_pts[i - 1][1]))
                        return round(ox + lx, 3), round(oy + ly, 3)
        u_nd = nodes_by_idx.get(int(pm["u_dir"]))
        v_nd = nodes_by_idx.get(int(pm["v_dir"]))
        if u_nd and v_nd:
            t = max(0.0, min(1.0, rel_frac))
            x = float(u_nd["x"]) + t * (float(v_nd["x"]) - float(u_nd["x"]))
            y = float(u_nd["y"]) + t * (float(v_nd["y"]) - float(u_nd["y"]))
            return round(x, 3), round(y, 3)
        return None, None

    raw_points = profile_data.get("points") or []
    pipe_sta_bounds: Dict[int, Tuple[float, float]] = {}
    last_node_sta = 0.0
    for pt in raw_points:
        if pt.get("is_node"):
            pi = pt.get("pipe_pi")
            sta = float(pt["station_m"])
            if pi is not None and int(pi) not in pipe_sta_bounds:
                pipe_sta_bounds[int(pi)] = (last_node_sta, sta)
            last_node_sta = sta

    enriched: List[Dict[str, Any]] = []
    for pt in raw_points:
        sta = float(pt["station_m"])
        de = int(pt.get("de") or 0)
        pe = float(pt["pipe_center_elev"])
        x_val: Optional[float] = pt.get("x")
        y_val: Optional[float] = pt.get("y")

        if x_val is None or y_val is None:
            if pt.get("is_node") and pt.get("node_idx") is not None:
                nd = nodes_by_idx.get(int(pt["node_idx"]))
                if nd:
                    x_val = round(float(nd["x"]), 3)
                    y_val = round(float(nd["y"]), 3)
            elif pt.get("pipe_pi") is not None:
                pi = int(pt["pipe_pi"])
                s0, s1 = pipe_sta_bounds.get(pi, (0.0, 1.0))
                frac = ((sta - s0) / (s1 - s0)) if (s1 - s0) > 1e-9 else 0.5
                x_val, y_val = _interp_pipe_xy(pi, float(pt["ground_elev"]), frac)

        item = dict(pt)
        item["station_str"] = _format_station(sta)
        item["x"] = x_val
        item["y"] = y_val
        item["pipe_crown_elev"] = round(pe + de / 2000.0, 4)
        enriched.append(item)

    return enriched


def build_profile_json_contract(
    profile_data: Dict[str, Any],
    bundle: Optional[Dict[str, Any]] = None,
    scale_h: float = 1000.0,
    scale_v: float = 200.0,
) -> Dict[str, Any]:
    """构建标准化纵断面工程数据契约（profile_schema_v1）。"""
    points = _enrich_profile_points(profile_data, bundle=bundle)
    meta = (bundle or {}).get("meta") or {}
    return {
        "schema_version": PROFILE_SCHEMA_VERSION,
        "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "project_name": meta.get("project_name", "山区示范村供水管网 3D 水力工作台"),
        "baseline_hash": meta.get("baseline_hash"),
        "scales": {
            "horizontal": f"1:{int(scale_h)}",
            "vertical": f"1:{int(scale_v)}",
            "scale_h": float(scale_h),
            "scale_v": float(scale_v),
        },
        "path_summary": {
            "root_idx": profile_data["root_idx"],
            "root_node_number": profile_data["root_node_number"],
            "target_node_idx": profile_data["target_node_idx"],
            "target_node_number": profile_data["target_node_number"],
            "total_length_m": round(float(profile_data["total_length_m"]), 3),
            "segment_count": int(profile_data["segment_count"]),
            "total_hw_dyn_m": round(float(profile_data["total_hw_dyn_m"]), 4),
            "target_fh_dyn_m": round(float(profile_data["target_fh_dyn_m"]), 3),
            "target_fh_sta_m": round(float(profile_data["target_fh_sta_m"]), 3),
            "min_path_fh_dyn_m": round(float(profile_data["min_path_fh_dyn_m"]), 3),
            "max_path_fh_sta_m": round(float(profile_data["max_path_fh_sta_m"]), 3),
            "point_count": len(points),
            "hazard_count": len(profile_data.get("hazards") or []),
        },
        "points": points,
        "bottleneck_pipes": profile_data.get("bottleneck_pipes") or [],
        "hazards": profile_data.get("hazards") or [],
    }


def _export_profile_csv(contract: Dict[str, Any], out_path: Path) -> None:
    """导出 UTF-8 BOM 中文表头纵断面逐点明细 CSV（Excel 双击不乱码）。"""
    headers = [
        "序号", "桩号(m)", "桩号标注", "点类型", "减压侧", "节点编号", "井类",
        "原坐标X", "原坐标Y", "所属管线", "公称外径De(mm)", "选用SDR",
        "地面高程(m)", "管顶高程(m)", "管中心高程(m)", "管底高程(m)",
        "动水压标高(m)", "动自由水头(m)", "静水压标高(m)", "静自由水头(m)",
        "减压模式", "动压减压状态", "静压减压状态", "动压有效减压(m)", "静压有效减压(m)",
        "地形隐患标记",
    ]
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        for idx, pt in enumerate(contract["points"], 1):
            ptype = "井室节点" if pt["is_node"] else "管段折点"
            side_zh = {"in": "减压前", "out": "减压后/常规"}.get(pt.get("prv_side") or "", "-")
            hflags = "；".join(pt.get("hazard_flags") or [])
            writer.writerow([
                idx,
                f"{float(pt['station_m']):.3f}",
                pt["station_str"],
                ptype,
                side_zh,
                pt.get("node_number") or "-",
                pt.get("well_type") or "-",
                "" if pt.get("x") is None else f"{float(pt['x']):.3f}",
                "" if pt.get("y") is None else f"{float(pt['y']):.3f}",
                pt.get("line_name") or "-",
                pt.get("de") or "-",
                pt.get("sdr_dyn") or "-",
                f"{float(pt['ground_elev']):.3f}",
                f"{float(pt['pipe_crown_elev']):.4f}",
                f"{float(pt['pipe_center_elev']):.4f}",
                f"{float(pt['pipe_invert_elev']):.4f}",
                f"{float(pt['hgl_dyn']):.3f}",
                f"{float(pt['fh_dyn']):.3f}",
                f"{float(pt['hgl_sta']):.3f}",
                f"{float(pt['fh_sta']):.3f}",
                pt.get("prv_mode") or "none",
                pt.get("prv_status_dyn") or "-",
                pt.get("prv_status_sta") or "-",
                f"{float(pt.get('effective_drop_dyn') or 0.0):.3f}",
                f"{float(pt.get('effective_drop_sta') or 0.0):.3f}",
                hflags,
            ])


def _export_profile_dxf(
    contract: Dict[str, Any],
    out_path: Path,
    scale_h: float = 1000.0,
    scale_v: float = 200.0,
) -> Dict[str, Any]:
    """向后兼容的轻量单路径纵断面 DXF（保留 ZDM_* 7 图层结构）。"""
    points = contract["points"]
    if not points:
        raise ValueError("纵断面点列表为空，无法生成 DXF。")

    doc = ezdxf.new("R2010", setup=True)
    msp = doc.modelspace()

    if "ZDM_TXT" not in doc.styles:
        doc.styles.add("ZDM_TXT", font="simhei.ttf")

    for lname, cfg in DXF_LAYERS.items():
        if lname not in doc.layers:
            doc.layers.add(lname, color=cfg["color"], linetype=cfg["linetype"])

    kx = 1000.0 / float(scale_h)
    ky = 1000.0 / float(scale_v)

    all_elevs: List[float] = []
    for pt in points:
        all_elevs.extend([
            float(pt["ground_elev"]),
            float(pt["pipe_invert_elev"]),
            float(pt["hgl_dyn"]),
            float(pt["hgl_sta"]),
        ])
    min_e = min(all_elevs)
    max_e = max(all_elevs)
    datum_elev = math.floor((min_e - 5.0) / 5.0) * 5.0
    top_elev = math.ceil((max_e + 5.0) / 5.0) * 5.0
    if top_elev - datum_elev < 10.0:
        top_elev = datum_elev + 10.0

    def _to_dx(sta_m: float) -> float:
        return sta_m * kx

    def _to_dy(elev_m: float) -> float:
        return (elev_m - datum_elev) * ky

    total_len_m = float(contract["path_summary"]["total_length_m"])
    max_dx = max(50.0, _to_dx(total_len_m))
    max_dy = _to_dy(top_elev)

    ground_xy = _dedup_consecutive_xy([(_to_dx(float(p["station_m"])), _to_dy(float(p["ground_elev"]))) for p in points])
    pipe_xy = _dedup_consecutive_xy([(_to_dx(float(p["station_m"])), _to_dy(float(p["pipe_center_elev"]))) for p in points])
    hgl_dyn_xy = [(_to_dx(float(p["station_m"])), _to_dy(float(p["hgl_dyn"]))) for p in points]
    hgl_sta_xy = [(_to_dx(float(p["station_m"])), _to_dy(float(p["hgl_sta"]))) for p in points]

    if len(ground_xy) >= 2:
        msp.add_lwpolyline(ground_xy, dxfattribs={"layer": "ZDM_原地面线"})
    if len(pipe_xy) >= 2:
        msp.add_lwpolyline(pipe_xy, dxfattribs={"layer": "ZDM_管中心线"})
    if len(hgl_dyn_xy) >= 2:
        msp.add_lwpolyline(hgl_dyn_xy, dxfattribs={"layer": "ZDM_动水压线"})
    if len(hgl_sta_xy) >= 2:
        msp.add_lwpolyline(hgl_sta_xy, dxfattribs={"layer": "ZDM_静水压线", "linetype": "DASHED"})

    left_hdr_w = 52.0
    band_rows = [
        ("节点编号", 14.0),
        ("桩号(m)", 14.0),
        ("地面高程(m)", 12.0),
        ("管顶高程(m)", 12.0),
        ("管中心高程(m)", 12.0),
        ("管径/SDR", 12.0),
        ("动自由水头(m)", 12.0),
    ]
    total_band_h = sum(h for _, h in band_rows)
    table_bottom_y = -total_band_h
    frame_right_x = max_dx + 25.0
    frame_top_y = max_dy + 28.0

    msp.add_lwpolyline(
        [
            (-left_hdr_w, table_bottom_y),
            (frame_right_x, table_bottom_y),
            (frame_right_x, frame_top_y),
            (-left_hdr_w, frame_top_y),
            (-left_hdr_w, table_bottom_y),
        ],
        dxfattribs={"layer": "ZDM_图框表格"},
    )
    msp.add_line((0.0, table_bottom_y), (0.0, max_dy), dxfattribs={"layer": "ZDM_图框表格"})

    cur_y = 0.0
    band_centers: List[float] = []
    msp.add_line((-left_hdr_w, 0.0), (frame_right_x, 0.0), dxfattribs={"layer": "ZDM_图框表格"})
    for label, bh in band_rows:
        next_y = cur_y - bh
        msp.add_line((-left_hdr_w, next_y), (frame_right_x, next_y), dxfattribs={"layer": "ZDM_图框表格"})
        cy = (cur_y + next_y) * 0.5
        band_centers.append(cy)
        msp.add_text(
            label,
            dxfattribs={"layer": "ZDM_图框表格", "style": "ZDM_TXT", "height": 3.0, "insert": (-left_hdr_w + 3.0, cy - 1.2)},
        )
        cur_y = next_y

    elev_step = 5.0 if (top_elev - datum_elev) <= 60.0 else 10.0
    e_tick = datum_elev
    while e_tick <= top_elev + 1e-6:
        ty = _to_dy(e_tick)
        msp.add_line((-4.0, ty), (0.0, ty), dxfattribs={"layer": "ZDM_图框表格"})
        msp.add_line((0.0, ty), (max_dx, ty), dxfattribs={"layer": "ZDM_图框表格", "color": 9})
        msp.add_text(
            f"{e_tick:.1f}",
            dxfattribs={"layer": "ZDM_图框表格", "style": "ZDM_TXT", "height": 2.8, "insert": (-22.0, ty - 1.1)},
        )
        e_tick += elev_step

    ps = contract["path_summary"]
    title_str = (
        f"山区示范村供水管网纵断面图（{ps['root_node_number']} -> {ps['target_node_number']} | "
        f"总长 {ps['total_length_m']:.2f}m | 比例 H=1:{int(scale_h)} V=1:{int(scale_v)} | 基准高程 {datum_elev:.1f}m）"
    )
    msp.add_text(
        title_str,
        dxfattribs={"layer": "ZDM_图框表格", "style": "ZDM_TXT", "height": 5.0, "insert": (-left_hdr_w + 4.0, max_dy + 14.0)},
    )
    legend_str = "图例：绿-原地面线 | 蓝-管中心线 | 红-动水压线(HGL) | 品红虚线-静水压线 | 橙-隐患/减压跌水"
    msp.add_text(
        legend_str,
        dxfattribs={"layer": "ZDM_图框表格", "style": "ZDM_TXT", "height": 3.0, "insert": (-left_hdr_w + 4.0, max_dy + 5.0)},
    )

    node_points = [p for p in points if p.get("is_node") and p.get("prv_side") != "in"]
    min_label_dx = max(14.0, max_dx / 45.0)
    last_labeled_dx = -1e9
    labeled_nodes = 0

    for idx_n, pt in enumerate(node_points):
        dx = _to_dx(float(pt["station_m"]))
        dy_g = _to_dy(float(pt["ground_elev"]))
        dy_p = _to_dy(float(pt["pipe_center_elev"]))
        is_special = (
            idx_n == 0
            or idx_n == len(node_points) - 1
            or (pt.get("prv_mode") not in (None, "none"))
            or float(pt["fh_dyn"]) < 0.0
        )

        msp.add_line((dx, dy_p), (dx, dy_g), dxfattribs={"layer": "ZDM_井室桩号标注"})

        if is_special or (dx - last_labeled_dx >= min_label_dx):
            last_labeled_dx = dx
            labeled_nodes += 1
            msp.add_line((dx, 0.0), (dx, table_bottom_y), dxfattribs={"layer": "ZDM_井室桩号标注", "color": 8})
            vals = [
                str(pt.get("node_number") or ""),
                f"{float(pt['station_m']):.1f}",
                f"{float(pt['ground_elev']):.2f}",
                f"{float(pt['pipe_crown_elev']):.2f}",
                f"{float(pt['pipe_center_elev']):.2f}",
                f"De{pt.get('de', '-')}/{pt.get('sdr_dyn', '-')}",
                f"{float(pt['fh_dyn']):.2f}",
            ]
            for bi, val_s in enumerate(vals):
                msp.add_text(
                    val_s,
                    dxfattribs={
                        "layer": "ZDM_井室桩号标注",
                        "style": "ZDM_TXT",
                        "height": 2.4,
                        "rotation": 90.0 if bi in (0, 1, 5) else 0.0,
                        "insert": (dx + 1.2, band_centers[bi] - 4.5 if bi in (0, 1, 5) else band_centers[bi] - 1.0),
                    },
                )

    hazard_markers = 0
    for pt in points:
        dx = _to_dx(float(pt["station_m"]))
        if pt.get("is_node") and pt.get("prv_side") == "out" and pt.get("prv_mode") not in (None, "none"):
            dy_h = _to_dy(float(pt["hgl_dyn"]))
            msp.add_circle((dx, dy_h), radius=2.5, dxfattribs={"layer": "ZDM_隐患告警", "color": 30})
            lbl = f"PRV:{pt['node_number']} ({pt.get('prv_status_dyn', '')}, 降{float(pt.get('effective_drop_dyn', 0.0)):.1f}m)"
            msp.add_text(
                lbl,
                dxfattribs={"layer": "ZDM_隐患告警", "style": "ZDM_TXT", "height": 2.8, "insert": (dx + 3.0, dy_h + 2.0)},
            )
            hazard_markers += 1

        hflags = list(pt.get("hazard_flags") or [])
        if float(pt["fh_dyn"]) < 0.0:
            hflags.append(f"负压({float(pt['fh_dyn']):.1f}m)")
        if hflags:
            dy_p = _to_dy(float(pt["pipe_center_elev"]))
            msp.add_circle((dx, dy_p), radius=2.2, dxfattribs={"layer": "ZDM_隐患告警", "color": 1})
            msp.add_text(
                " / ".join(hflags),
                dxfattribs={"layer": "ZDM_隐患告警", "style": "ZDM_TXT", "height": 2.6, "insert": (dx + 2.5, dy_p + 3.0)},
            )
            hazard_markers += 1

    doc.saveas(str(out_path))
    return {
        "layer_count": len(DXF_LAYERS),
        "entity_count": len(msp),
        "labeled_nodes": labeled_nodes,
        "hazard_markers": hazard_markers,
        "datum_elev_m": datum_elev,
        "top_elev_m": top_elev,
    }


class DwgProfileGeneratorHook:
    """DWG 施工图纵断面深化生成预留接口类（对接 AutoCAD accoreconsole.exe 批量出图）。"""

    schema_version: str = "dwg-profile-hook-v1.0"

    @classmethod
    def build_config_contract(
        cls,
        contract: Dict[str, Any],
        dxf_ref_path: Optional[Path] = None,
        dwg_out_path: Optional[Path] = None,
        scale_h: float = 1000.0,
        scale_v: float = 200.0,
    ) -> Dict[str, Any]:
        ps = contract["path_summary"]
        return {
            "hook_schema": cls.schema_version,
            "target_path": f"{ps['root_node_number']} -> {ps['target_node_number']}",
            "scales": {"scale_h": scale_h, "scale_v": scale_v},
            "dxf_source": str(dxf_ref_path) if dxf_ref_path else None,
            "dwg_target": str(dwg_out_path) if dwg_out_path else None,
            "layers": list(DXF_LAYERS.keys()),
            "accoreconsole_usage": 'accoreconsole.exe /i "<模板.dwg>" /s "<本脚本.scr>" /l zh-CN',
            "post_steps": [
                "1. 通过 DXFIN 导入标准纵断面 DXF 或由 AutoLISP 宏按 JSON 契约绘制施工图图层",
                "2. 自动套入标准 A1/A2 图框、图签与中文字体样式（HyStandard / 仿宋_GB2312）",
                "3. 执行 ZOOM E 并按 AutoCAD 2013 DWG 格式 SAVEAS 输出施工图文件",
            ],
        }

    @classmethod
    def generate_script(
        cls,
        contract: Dict[str, Any],
        output_scr_path: Path,
        dxf_ref_path: Optional[Path] = None,
        dwg_out_path: Optional[Path] = None,
        scale_h: float = 1000.0,
        scale_v: float = 200.0,
    ) -> Dict[str, Any]:
        ps = contract["path_summary"]
        dxf_str = str(dxf_ref_path).replace("\\", "/") if dxf_ref_path else "<请替换为已导出的纵断面.dxf路径>"
        dwg_str = (
            str(dwg_out_path).replace("\\", "/")
            if dwg_out_path
            else str(output_scr_path.with_suffix(".dwg")).replace("\\", "/")
        )
        cfg = cls.build_config_contract(contract, dxf_ref_path, dwg_out_path, scale_h, scale_v)

        lines = [
            "; =============================================================================",
            f"; 供水管网 — 纵断面 DWG 深化生成预留脚本 ({cls.schema_version})",
            f"; 路径: {ps['root_node_number']} -> {ps['target_node_number']} (总长 {ps['total_length_m']:.2f}m, {ps['segment_count']} 段)",
            f"; 比例: 横向 1:{int(scale_h)} / 纵向 1:{int(scale_v)} | 导出时间: {contract['exported_at']}",
            "; 用法: accoreconsole.exe /i \"<空模板或图框模板.dwg>\" /s \"<本脚本.scr>\" /l zh-CN",
            "; =============================================================================",
            "CMDECHO 0",
            "FILEDIA 0",
            "(princ \"\\n[3D水力工作台] 开始执行纵断面 DWG 深化脚本...\\n\")",
            "-LAYER M ZDM_原地面线 C 3 ZDM_原地面线 ",
            "-LAYER M ZDM_管中心线 C 5 ZDM_管中心线 ",
            "-LAYER M ZDM_动水压线 C 1 ZDM_动水压线 ",
            "-LAYER M ZDM_静水压线 C 6 ZDM_静水压线 ",
            "-LAYER M ZDM_井室桩号标注 C 7 ZDM_井室桩号标注 ",
            "-LAYER M ZDM_隐患告警 C 30 ZDM_隐患告警 ",
            "-LAYER M ZDM_图框表格 C 8 ZDM_图框表格 ",
            f"; (command \"_.DXFIN\" \"{dxf_str}\")",
            "ZOOM E",
            f"; (command \"_.SAVEAS\" \"2013\" \"{dwg_str}\")",
            "(princ \"\\n[3D水力工作台] 纵断面 DWG 深化脚本执行完毕。\\n\")",
            "FILEDIA 1",
            "QUIT Y",
            "",
        ]
        output_scr_path.parent.mkdir(parents=True, exist_ok=True)
        output_scr_path.write_text("\n".join(lines), encoding="utf-8")
        return cfg


def export_profile_json(
    profile_data: Dict[str, Any],
    output_path: Optional[Path] = None,
    bundle: Optional[Dict[str, Any]] = None,
    scale_h: float = 1000.0,
    scale_v: float = 200.0,
) -> Dict[str, Any]:
    return export_profile(profile_data, fmt="json", output_path=output_path, bundle=bundle, scale_h=scale_h, scale_v=scale_v)


def export_profile_csv(
    profile_data: Dict[str, Any],
    output_path: Optional[Path] = None,
    bundle: Optional[Dict[str, Any]] = None,
    scale_h: float = 1000.0,
    scale_v: float = 200.0,
) -> Dict[str, Any]:
    return export_profile(profile_data, fmt="csv", output_path=output_path, bundle=bundle, scale_h=scale_h, scale_v=scale_v)


def export_profile_dxf(
    profile_data: Dict[str, Any],
    output_path: Optional[Path] = None,
    bundle: Optional[Dict[str, Any]] = None,
    scale_h: float = 1000.0,
    scale_v: float = 200.0,
) -> Dict[str, Any]:
    return export_profile(profile_data, fmt="dxf", output_path=output_path, bundle=bundle, scale_h=scale_h, scale_v=scale_v)


def export_profile_dwg_script(
    profile_data: Dict[str, Any],
    output_path: Optional[Path] = None,
    bundle: Optional[Dict[str, Any]] = None,
    scale_h: float = 1000.0,
    scale_v: float = 200.0,
) -> Dict[str, Any]:
    return export_profile(profile_data, fmt="dwg_script", output_path=output_path, bundle=bundle, scale_h=scale_h, scale_v=scale_v)


def export_profile_cad_dxf(
    profile_data: Dict[str, Any],
    output_path: Optional[Path] = None,
    bundle: Optional[Dict[str, Any]] = None,
    paper_size: str = "A2",
    h_scale: float = 2000.0,
    v_scale: float = 200.0,
    lock_v_scale: bool = False,
    include_static_hgl: bool = False,
    keep_dxf: bool = True,
    profile_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """单路径高保真 CAD DXF（与 DWG 通道共用同一 `_render_single_sheet()` 动态配置渲染器）。"""
    paper_norm = str(paper_size or "A2").strip().upper()
    spec = get_paper_spec(paper_norm)
    lp, cover_m, sdr_desc = _single_profile_to_line_profile(profile_data, bundle=bundle)
    cfg = normalize_profile_config(
        profile_config, include_static_hgl=include_static_hgl, ref_head_m_fallback=DEFAULT_REF_HEAD_M
    )
    doc, cfg, header_layout = create_zdm_document(
        cover_m=cover_m, sdr_desc=sdr_desc, profile_config=cfg, paper_size=paper_norm
    )
    msp = doc.modelspace()
    sheet_cfgs = _paginate_line(
        lp, spec, h_scale=float(h_scale), v_scale=float(v_scale), lock_v_scale=bool(lock_v_scale),
        lower_max_h=float(header_layout["lower_max_h"]),
    )

    node_plan_arms = _build_node_plan_arms(bundle)
    sheets_meta: List[Dict[str, Any]] = []
    for col_idx, scfg in enumerate(sheet_cfgs):
        sm = _render_single_sheet(
            msp=msp,
            line_profile=lp,
            sheet_cfg=scfg,
            sheet_idx=col_idx + 1,
            sheet_total=len(sheet_cfgs),
            sheet_ox=col_idx * spec["step_x"],
            sheet_oy=0.0,
            paper_size=paper_norm,
            h_scale=float(h_scale),
            include_static_hgl=bool(include_static_hgl),
            profile_config=cfg,
            header_layout=header_layout,
            node_plan_arms=node_plan_arms,
        )
        sm["row_idx"] = 0
        sm["col_idx"] = col_idx
        sheets_meta.append(sm)

    if output_path is None:
        DEFAULT_EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        tgt_safe = _safe_filename_part(lp["end_node_number"] or "profile")
        dxf_out = DEFAULT_EXPORTS_DIR / f"纵断面_{tgt_safe}_{paper_norm}_{ts}.dxf"
    else:
        dxf_out = Path(output_path).with_suffix(".dxf")
        dxf_out.parent.mkdir(parents=True, exist_ok=True)

    doc.saveas(str(dxf_out))
    return {
        "ok": True,
        "format": "dxf",
        "paper_size": paper_norm,
        "file_path": str(dxf_out.resolve()),
        "file_name": dxf_out.name,
        "dxf_path": str(dxf_out.resolve()),
        "size_kb": round(dxf_out.stat().st_size / 1024.0, 2),
        "total_sheets": len(sheets_meta),
        "entity_count": len(msp),
        "profile_config": cfg,
        "header_total_h": float(header_layout["header_total_h"]),
        "header_block": str(header_layout["block_name"]),
        "enabled_rows": [str(r["key"]) for r in header_layout["rows"]],
        "include_static_hgl": bool(cfg["curves"].get("static_hgl")),
        "sheets": sheets_meta,
        "dwg_conversion": None,
    }


def export_profile(
    profile_data: Dict[str, Any],
    fmt: str = "dxf",
    output_path: Optional[Path] = None,
    bundle: Optional[Dict[str, Any]] = None,
    scale_h: float = 1000.0,
    scale_v: float = 200.0,
    paper_size: str = "A2",
    lock_v_scale: bool = False,
    include_static_hgl: bool = False,
    profile_config: Optional[Dict[str, Any]] = None,
    legacy_light_dxf: bool = False,
) -> Dict[str, Any]:
    """按指定格式（json / csv / dxf / dwg / dwg_script）导出单路径纵断面文件并返回摘要信息。

    `dxf` 与 `dwg` 均统一走 `_render_single_sheet()` 动态配置主渲染器；
    仅当显式 `legacy_light_dxf=True` 时才回落旧版轻量 7 图层 DXF。
    """
    fmt_norm = str(fmt).strip().lower()
    if fmt_norm == "dwg":
        return export_profile_dwg(
            profile_data,
            output_path=output_path,
            bundle=bundle,
            paper_size=paper_size,
            h_scale=scale_h,
            v_scale=scale_v,
            lock_v_scale=lock_v_scale,
            include_static_hgl=include_static_hgl,
            profile_config=profile_config,
        )
    if fmt_norm == "dxf" and not legacy_light_dxf:
        return export_profile_cad_dxf(
            profile_data,
            output_path=output_path,
            bundle=bundle,
            paper_size=paper_size,
            h_scale=scale_h,
            v_scale=scale_v,
            lock_v_scale=lock_v_scale,
            include_static_hgl=include_static_hgl,
            profile_config=profile_config,
        )

    ext_map = {
        "json": ".json",
        "csv": ".csv",
        "dxf": ".dxf",
        "dwg_script": ".scr",
    }
    if fmt_norm not in ext_map:
        raise ValueError(f"不支持的纵断面导出格式 '{fmt}'，仅支持：json / csv / dxf / dwg / dwg_script。")

    contract = build_profile_json_contract(profile_data, bundle=bundle, scale_h=scale_h, scale_v=scale_v)
    ps = contract["path_summary"]

    if output_path is None:
        DEFAULT_EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        tgt_safe = _safe_filename_part(ps["target_node_number"])
        out_path = DEFAULT_EXPORTS_DIR / f"纵断面_{tgt_safe}_{ts}{ext_map[fmt_norm]}"
    else:
        out_path = Path(output_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

    extra: Dict[str, Any] = {}
    if fmt_norm == "json":
        out_path.write_text(json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8")
    elif fmt_norm == "csv":
        _export_profile_csv(contract, out_path)
    elif fmt_norm == "dxf":
        extra = _export_profile_dxf(contract, out_path, scale_h=scale_h, scale_v=scale_v)
    elif fmt_norm == "dwg_script":
        extra = DwgProfileGeneratorHook.generate_script(
            contract,
            output_scr_path=out_path,
            scale_h=scale_h,
            scale_v=scale_v,
        )

    return {
        "ok": True,
        "format": fmt_norm,
        "file_path": str(out_path.resolve()),
        "file_name": out_path.name,
        "size_kb": round(out_path.stat().st_size / 1024.0, 2),
        "profile_summary": ps,
        "extra": extra,
    }
