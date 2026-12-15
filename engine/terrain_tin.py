"""管廊带状 TIN 构建、3D 管段几何处理（弧段离散/首尾补接/贴地插值）与沿线隐患审计。"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from matplotlib.tri import LinearTriInterpolator, Triangulation


def discretize_bulge_segment(
    p0: Tuple[float, float],
    p1: Tuple[float, float],
    bulge: float,
    sagitta_tol_m: float = 0.05,
) -> List[Tuple[float, float]]:
    """将 CAD LWPOLYLINE 含 bulge 弧段按弦高误差 <= sagitta_tol_m 离散为折点列（含首尾）。"""
    x0, y0 = float(p0[0]), float(p0[1])
    x1, y1 = float(p1[0]), float(p1[1])
    if abs(bulge) <= 1e-4:
        return [(x0, y0), (x1, y1)]

    dx = x1 - x0
    dy = y1 - y0
    chord = math.hypot(dx, dy)
    if chord < 1e-9:
        return [(x0, y0)]

    sign = 1.0 if bulge > 0.0 else -1.0
    theta = 4.0 * math.atan(abs(bulge))
    half_theta = 0.5 * theta
    sin_half = math.sin(half_theta)
    if sin_half < 1e-12:
        return [(x0, y0), (x1, y1)]

    radius = chord / (2.0 * sin_half)
    # 弦中点沿左法向偏移 R * cos(theta/2) * sign 即为圆心（自动兼容优弧 |bulge| > 1）
    mx = 0.5 * (x0 + x1)
    my = 0.5 * (y0 + y1)
    nx = -dy / chord
    ny = dx / chord
    offset = radius * math.cos(half_theta) * sign
    cx = mx + nx * offset
    cy = my + ny * offset

    a0 = math.atan2(y0 - cy, x0 - cx)
    sweep = sign * theta

    if sagitta_tol_m <= 0.0 or radius <= 1e-9:
        n_seg = 16
    elif sagitta_tol_m >= 2.0 * radius:
        n_seg = 2
    else:
        cos_arg = max(-1.0, min(1.0, 1.0 - sagitta_tol_m / radius))
        da_max = 2.0 * math.acos(cos_arg)
        n_seg = max(2, int(math.ceil(theta / max(da_max, 1e-6))))

    pts: List[Tuple[float, float]] = [(x0, y0)]
    for k in range(1, n_seg):
        ang = a0 + sweep * (k / n_seg)
        pts.append((cx + radius * math.cos(ang), cy + radius * math.sin(ang)))
    pts.append((x1, y1))
    return pts


def _orient_and_discretize_pipe_verts(
    raw_verts: List[List[float]],
    u_xy: Tuple[float, float],
    v_xy: Tuple[float, float],
    sagitta_tol_m: float = 0.05,
) -> Tuple[List[Tuple[float, float]], int, bool]:
    """统一将管段顶点对齐至 u_dir -> v_dir，离散 bulge 弧段，并首尾强制补接至节点中心坐标。

    Returns:
        (pts_2d, arc_segments_discretized, was_reversed)
    """
    if not raw_verts:
        return [u_xy, v_xy], 0, False

    verts: List[Tuple[float, float, float]] = [
        (float(v[0]), float(v[1]), float(v[2]) if len(v) >= 3 else 0.0) for v in raw_verts
    ]

    # 检查方向是否与 u_dir -> v_dir 相反
    d0u = math.hypot(verts[0][0] - u_xy[0], verts[0][1] - u_xy[1])
    d0v = math.hypot(verts[0][0] - v_xy[0], verts[0][1] - v_xy[1])
    dlu = math.hypot(verts[-1][0] - u_xy[0], verts[-1][1] - u_xy[1])
    dlv = math.hypot(verts[-1][0] - v_xy[0], verts[-1][1] - v_xy[1])

    was_reversed = (d0v + dlu) < (d0u + dlv)
    if was_reversed:
        n = len(verts)
        rev: List[Tuple[float, float, float]] = []
        for i in range(n - 1, -1, -1):
            # 原段 (i-1 -> i) 的 bulge 存在 verts[i-1][2]，反转后属于新顶点 (n-1-i) 且取反
            new_b = -verts[i - 1][2] if i > 0 else 0.0
            rev.append((verts[i][0], verts[i][1], new_b))
        verts = rev

    # 离散折线与弧段
    pts: List[Tuple[float, float]] = []
    arc_cnt = 0
    for i in range(len(verts) - 1):
        p0 = (verts[i][0], verts[i][1])
        p1 = (verts[i + 1][0], verts[i + 1][1])
        b = verts[i][2]
        if abs(b) > 1e-4:
            arc_cnt += 1
            seg_pts = discretize_bulge_segment(p0, p1, b, sagitta_tol_m=sagitta_tol_m)
        else:
            seg_pts = [p0, p1]
        if not pts:
            pts.extend(seg_pts)
        else:
            pts.extend(seg_pts[1:])

    if not pts:
        pts = [(verts[0][0], verts[0][1])]

    # 首尾强制补接至起终节点中心坐标（消除井室符号打断缺口，同时保留紧邻折向）
    start_gap = math.hypot(pts[0][0] - u_xy[0], pts[0][1] - u_xy[1])
    if start_gap > 0.05:
        pts.insert(0, u_xy)
    else:
        pts[0] = u_xy

    end_gap = math.hypot(pts[-1][0] - v_xy[0], pts[-1][1] - v_xy[1])
    if end_gap > 0.05:
        pts.append(v_xy)
    else:
        pts[-1] = v_xy

    # 去除连续重合冗余点（< 1mm）
    cleaned: List[Tuple[float, float]] = [pts[0]]
    for pt in pts[1:]:
        if math.hypot(pt[0] - cleaned[-1][0], pt[1] - cleaned[-1][1]) > 1e-3:
            cleaned.append(pt)
    if len(cleaned) == 1:
        cleaned.append(v_xy)
    else:
        cleaned[-1] = v_xy

    return cleaned, arc_cnt, was_reversed


def _load_gcd_points(
    gcd_tsv_path: Path,
    ref_elevs: Optional[List[float]] = None,
    stats: Optional[Dict[str, Any]] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """只读加载 CAD 高程点文件 gcd.tsv（兼容 UTF-8 / GB18030），并清洗异常高程点。

    解析口径（保持与 V2 一致并加固）：
    - 优先取 ``r[6]``（att_or_text 高程），若为空、非数字或非有限值，则**安全回退** ``r[5]``
      （块基点 z），不再因为个别脏行直接丢弃原本有效的点；
    - 异常清洗：剔除 ``not isfinite(z)``、``z <= 0``、``abs(z - 100.0) < 1e-6``（占位高程）、
      ``z > 5000.0``（明显超出我国高程量级）；
    - 传入 ``ref_elevs``（管网节点 final_elev 列表）时，按其中位数 ``med_z`` 进一步剔除
      偏离超过 ``±400 m`` 的极端孤立尖刺点（TIN 局部尖刺会把整片管廊插值抬飞的典型脏数据）。

    Args:
        gcd_tsv_path: gcd.tsv 文件路径。
        ref_elevs: 可选管网节点高程列表（用于中位数尖刺过滤）。
        stats: 可选输出字典；被清洗掉的异常点数写入 ``stats["filtered_outliers"]``，
            同时写入 ``total_rows`` / ``kept_points``，便于向上汇报且不改变返回签名。

    Returns:
        ``(xy 数组 (N,2), z 数组 (N,))`` —— 保持与旧版一致的二元解包签名（向后兼容）。
    """
    xy_list: List[Tuple[float, float]] = []
    z_list: List[float] = []
    filtered_outliers = 0
    total_rows = 0
    raw_bytes = gcd_tsv_path.read_bytes()
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("gb18030", errors="replace")

    # 节点高程参考中位数（仅在给出有效参考列表时启用 ±400 m 尖刺过滤）
    med_z: Optional[float] = None
    if ref_elevs:
        ref_vals = []
        for zr in ref_elevs:
            try:
                zf = float(zr)
            except (TypeError, ValueError):
                continue
            if math.isfinite(zf):
                ref_vals.append(zf)
        if ref_vals:
            ref_vals.sort()
            med_z = ref_vals[len(ref_vals) // 2]

    lines = text.splitlines()
    for line in lines[1:]:
        if not line.strip():
            continue
        r = line.split("\t")
        if len(r) < 6:
            continue
        total_rows += 1
        try:
            x = float(r[3])
            y = float(r[4])
        except (ValueError, IndexError):
            filtered_outliers += 1
            continue

        # r[6] 优先，非空但非有限数值时安全回退 r[5]，两列都无效才丢弃该行。
        z: Optional[float] = None
        z_candidates = []
        if len(r) > 6:
            z_candidates.append(r[6])
        z_candidates.append(r[5])
        for cand in z_candidates:
            z_str = str(cand).strip().strip('"').strip("'")
            if not z_str or z_str.lower() in ("null", "none", "nan", "-"):
                continue
            try:
                z_val = float(z_str)
            except ValueError:
                continue
            if not math.isfinite(z_val):
                continue
            z = z_val
            break

        if z is None or not (math.isfinite(x) and math.isfinite(y)):
            filtered_outliers += 1
            continue

        # 异常高程点清洗（占位/越界/非有限）
        if z <= 0.0 or abs(z - 100.0) < 1e-6 or z > 5000.0:
            filtered_outliers += 1
            continue

        # 相对管网节点中位数的极端孤立尖刺点（±400 m）
        if med_z is not None and abs(z - med_z) > 400.0:
            filtered_outliers += 1
            continue

        xy_list.append((x, y))
        z_list.append(z)

    if stats is not None:
        try:
            stats["filtered_outliers"] = int(filtered_outliers)
            stats["total_rows"] = int(total_rows)
            stats["kept_points"] = int(len(xy_list))
            stats["ref_median_elev"] = None if med_z is None else round(float(med_z), 3)
        except (TypeError, AttributeError):
            pass

    if not xy_list:
        return (
            np.empty((0, 2), dtype=np.float64),
            np.empty((0,), dtype=np.float64),
        )
    return (
        np.asarray(xy_list, dtype=np.float64),
        np.asarray(z_list, dtype=np.float64),
    )


def _load_pipes_jsonl(pipes_jsonl_path: Path) -> Dict[str, List[List[float]]]:
    """只读加载 raw_cad/pipes.jsonl（按 handle 索引管段多段线顶点列表）。"""
    out: Dict[str, List[List[float]]] = {}
    raw_bytes = pipes_jsonl_path.read_bytes()
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("gb18030", errors="replace")
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            rec = json.loads(s)
        except json.JSONDecodeError:
            continue
        handle = str(rec.get("handle") or "").strip()
        verts = rec.get("vertices") or rec.get("verts") or []
        if handle and isinstance(verts, list) and len(verts) >= 2:
            out[handle] = verts
    return out


def build_terrain_and_pipe_3d(
    model: Dict[str, Any],
    gcd_tsv_path: Optional[str | Path] = None,
    max_edge_m: float = 100.0,
    interp_max_edge_m: float = 80.0,
    interp_max_gcd_dist_m: float = 30.0,
    arc_sagitta_tol_m: float = 0.05,
    crest_thresh_m: float = 1.0,
    trough_thresh_m: float = 1.0,
    pipes_jsonl_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """构建管廊带状 TIN、3D 管段几何（含贴地插值与置信分级）及沿线凸峰/深谷隐患审计。

    兼容无 gcd.tsv（自动仅以 nodes 实测高程点构 TIN，gcd_source='nodes_only'）
    以及无 pipes.jsonl / 无 verts（自动以起终节点直线连线生成 3D 管段几何）。
    """
    gcd_xy = np.empty((0, 2), dtype=np.float64)
    gcd_z = np.empty((0,), dtype=np.float64)
    gcd_source = "nodes_only"
    gcd_filter_stats: Dict[str, Any] = {
        "filtered_outliers": 0,
        "total_rows": 0,
        "kept_points": 0,
        "ref_median_elev": None,
    }
    if gcd_tsv_path is not None:
        gcd_path = Path(gcd_tsv_path)
        if gcd_path.is_file():
            # 以管网节点 final_elev 中位数作为参考，过滤偏离 ±400 m 的极端孤立尖刺点
            ref_elevs: List[float] = []
            for _n in model.get("nodes") or []:
                try:
                    ref_elevs.append(float(_n["final_elev"]))
                except (KeyError, TypeError, ValueError):
                    continue
            gcd_xy, gcd_z = _load_gcd_points(gcd_path, ref_elevs=ref_elevs, stats=gcd_filter_stats)
            if len(gcd_xy) > 0:
                gcd_source = "gcd_tsv"

    pipes_jsonl_map: Dict[str, List[List[float]]] = {}
    if pipes_jsonl_path is not None:
        pjl_path = Path(pipes_jsonl_path)
        if pjl_path.is_file():
            pipes_jsonl_map = _load_pipes_jsonl(pjl_path)

    nodes = model["nodes"]
    node_by_idx = {int(n["idx"]): n for n in nodes}
    pipes = model["pipes"]
    ordered_pis = [int(x) for x in model["ordered_pipe_rows"]]
    pipe_by_pi = {int(p["pi"]): p for p in pipes}
    cover_m = float((model.get("params") or {}).get("cover_m", 1.0))

    # 提取实测节点（非插值补充节点）；若无 gcd.tsv 且非插值节点不足 3 个则回退使用全部节点
    meas_xy_list: List[Tuple[float, float]] = []
    meas_z_list: List[float] = []
    for n in nodes:
        if not n.get("is_interpolated", False):
            meas_xy_list.append((float(n["x"]), float(n["y"])))
            meas_z_list.append(float(n["final_elev"]))
    if len(meas_xy_list) == 0 or (gcd_source == "nodes_only" and len(meas_xy_list) < 3):
        meas_xy_list = [(float(n["x"]), float(n["y"])) for n in nodes]
        meas_z_list = [float(n["final_elev"]) for n in nodes]
    meas_xy = np.asarray(meas_xy_list, dtype=np.float64) if meas_xy_list else np.empty((0, 2), dtype=np.float64)
    meas_z = np.asarray(meas_z_list, dtype=np.float64) if meas_z_list else np.empty((0,), dtype=np.float64)

    # 合并并按毫米级（小数点后 3 位）去重，实测节点优先保留
    if len(gcd_xy) > 0 and len(meas_xy) > 0:
        all_xy_raw = np.vstack([meas_xy, gcd_xy])
        all_z_raw = np.concatenate([meas_z, gcd_z])
    elif len(gcd_xy) > 0:
        all_xy_raw = gcd_xy
        all_z_raw = gcd_z
    else:
        all_xy_raw = meas_xy
        all_z_raw = meas_z

    if len(all_xy_raw) > 0:
        _, uniq_idx = np.unique(np.round(all_xy_raw, 3), axis=0, return_index=True)
        uniq_idx.sort()
        all_xy = all_xy_raw[uniq_idx]
        all_z = all_z_raw[uniq_idx]
    else:
        all_xy = np.empty((0, 2), dtype=np.float64)
        all_z = np.empty((0,), dtype=np.float64)

    # 统一局部坐标系原点（基于全网节点中心均值）
    node_xs = np.array([float(n["x"]) for n in nodes], dtype=np.float64)
    node_ys = np.array([float(n["y"]) for n in nodes], dtype=np.float64)
    node_zs = np.array([float(n["final_elev"]) for n in nodes], dtype=np.float64)
    cx = round(float(np.mean(node_xs)), 3)
    cy = round(float(np.mean(node_ys)), 3)
    cz = round(float(np.mean(node_zs)), 3)

    # 构建完整 Delaunay 三角网（若点数 < 3 或共线则优雅降级为空 TIN）
    tri: Optional[Triangulation] = None
    triangles = np.empty((0, 3), dtype=np.int64)
    tri_max_edge = np.empty((0,), dtype=np.float64)
    kept_tris = np.empty((0, 3), dtype=np.int64)
    tin_xy = np.empty((0, 2), dtype=np.float64)
    tin_z = np.empty((0,), dtype=np.float64)
    effective_max_edge_m = float(max_edge_m)
    edge_stats = {
        "min_m": 0.0,
        "p50_m": 0.0,
        "p90_m": 0.0,
        "p95_m": 0.0,
        "p99_m": 0.0,
        "max_m": 0.0,
    }

    if len(all_xy) >= 3:
        try:
            tri = Triangulation(all_xy[:, 0], all_xy[:, 1])
            triangles = tri.triangles  # (T, 3)
            if len(triangles) > 0:
                p0 = all_xy[triangles[:, 0]]
                p1 = all_xy[triangles[:, 1]]
                p2 = all_xy[triangles[:, 2]]
                e01 = np.hypot(p1[:, 0] - p0[:, 0], p1[:, 1] - p0[:, 1])
                e12 = np.hypot(p2[:, 0] - p1[:, 0], p2[:, 1] - p1[:, 1])
                e20 = np.hypot(p0[:, 0] - p2[:, 0], p0[:, 1] - p2[:, 1])
                tri_max_edge = np.maximum(np.maximum(e01, e12), e20)

                edge_stats = {
                    "min_m": round(float(np.min(tri_max_edge)), 3),
                    "p50_m": round(float(np.percentile(tri_max_edge, 50)), 3),
                    "p90_m": round(float(np.percentile(tri_max_edge, 90)), 3),
                    "p95_m": round(float(np.percentile(tri_max_edge, 95)), 3),
                    "p99_m": round(float(np.percentile(tri_max_edge, 99)), 3),
                    "max_m": round(float(np.max(tri_max_edge)), 3),
                }

                # 按 max_edge_m 过滤跨谷长边假三角，得到管廊带状 TIN
                keep_mask = tri_max_edge <= effective_max_edge_m
                # 无 gcd.tsv（仅节点稀疏点云）时，若默认 100m 阈值把全部三角形滤空，自适应放宽至 p90*1.05
                if gcd_source == "nodes_only" and not np.any(keep_mask):
                    effective_max_edge_m = max(effective_max_edge_m, round(float(np.percentile(tri_max_edge, 90)) * 1.05, 1))
                    keep_mask = tri_max_edge <= effective_max_edge_m
                if np.any(keep_mask):
                    kept_tris_orig = triangles[keep_mask]
                    used_verts, inv_map = np.unique(kept_tris_orig.ravel(), return_inverse=True)
                    kept_tris = inv_map.reshape(-1, 3)
                    tin_xy = all_xy[used_verts]
                    tin_z = all_z[used_verts]
        except (RuntimeError, ValueError):
            tri = None

    tin_vertices_local: List[List[float]] = [
        [round(float(x - cx), 3), round(float(y - cy), 3), round(float(z - cz), 3)]
        for (x, y), z in zip(tin_xy, tin_z)
    ]
    tin_indices: List[int] = kept_tris.ravel().astype(int).tolist() if len(kept_tris) > 0 else []

    # 构建插值器与三角定位器
    interp = LinearTriInterpolator(tri, all_z) if (tri is not None and len(triangles) > 0) else None
    trifinder = tri.get_trifinder() if (tri is not None and len(triangles) > 0) else None

    # -------------------------------------------------------------------------
    # 处理全部管段 3D 几何（首尾补接 + 弧段离散 + 中间折点置信贴地插值）
    # -------------------------------------------------------------------------
    pipe_2d_list: List[Tuple[int, List[Tuple[float, float]], int, bool]] = []
    mid_coords: List[Tuple[float, float]] = []
    mid_index_map: List[Tuple[int, int]] = []  # (pipe_slot, pt_idx)
    geom_from_model_cnt = 0
    geom_from_jsonl_cnt = 0
    geom_from_endpoints_cnt = 0

    for slot, pi in enumerate(ordered_pis):
        p = pipe_by_pi[pi]
        u = int(p["u_dir"])
        v = int(p["v_dir"])
        u_xy = (float(node_by_idx[u]["x"]), float(node_by_idx[u]["y"]))
        v_xy = (float(node_by_idx[v]["x"]), float(node_by_idx[v]["y"]))
        raw_verts = p.get("verts") or []
        if raw_verts:
            geom_from_model_cnt += 1
        else:
            p_handle = str(p.get("handle") or "").strip()
            if p_handle and p_handle in pipes_jsonl_map:
                raw_verts = pipes_jsonl_map[p_handle]
                geom_from_jsonl_cnt += 1
            else:
                geom_from_endpoints_cnt += 1
        pts_2d, arc_cnt, was_rev = _orient_and_discretize_pipe_verts(
            raw_verts, u_xy, v_xy, sagitta_tol_m=arc_sagitta_tol_m
        )
        pipe_2d_list.append((pi, pts_2d, arc_cnt, was_rev))
        for k in range(1, len(pts_2d) - 1):
            mid_coords.append(pts_2d[k])
            mid_index_map.append((slot, k))

    if geom_from_endpoints_cnt == len(ordered_pis):
        pipe_geom_source = "endpoints_only"
    elif geom_from_jsonl_cnt > 0 and geom_from_model_cnt == 0 and geom_from_endpoints_cnt == 0:
        pipe_geom_source = "pipes_jsonl"
    elif geom_from_model_cnt == len(ordered_pis):
        pipe_geom_source = "model_verts"
    else:
        pipe_geom_source = "mixed"

    # 批量向量化查询所有中间折点的三角网归属、所在三角形最大边长及到最近 GCD 点距离
    mid_elev_info: Dict[Tuple[int, int], Tuple[bool, float, float, float]] = {}
    if mid_coords:
        if gcd_source == "gcd_tsv" and trifinder is not None and interp is not None and len(gcd_xy) > 0:
            mid_arr = np.asarray(mid_coords, dtype=np.float64)
            simps = trifinder(mid_arr[:, 0], mid_arr[:, 1])
            z_interp_vals = interp(mid_arr[:, 0], mid_arr[:, 1])

            # 计算每个折点到最近 GCD 高程点的欧氏距离（分块防内存峰值）
            n_mid = len(mid_arr)
            nearest_gcd_dists = np.empty(n_mid, dtype=np.float64)
            chunk = 256
            for start in range(0, n_mid, chunk):
                sub = mid_arr[start:start + chunk]  # (C, 2)
                diff_x = sub[:, 0:1] - gcd_xy[None, :, 0]
                diff_y = sub[:, 1:2] - gcd_xy[None, :, 1]
                d2 = diff_x * diff_x + diff_y * diff_y
                nearest_gcd_dists[start:start + chunk] = np.sqrt(np.min(d2, axis=1))

            for idx_m, key in enumerate(mid_index_map):
                s = int(simps[idx_m])
                ng_dist = float(nearest_gcd_dists[idx_m])
                if s >= 0 and not np.ma.is_masked(z_interp_vals[idx_m]):
                    t_edge = float(tri_max_edge[s])
                    zv = float(z_interp_vals[idx_m])
                    ok = (t_edge <= interp_max_edge_m) and (ng_dist <= interp_max_gcd_dist_m) and math.isfinite(zv)
                    mid_elev_info[key] = (ok, zv, t_edge, ng_dist)
                else:
                    mid_elev_info[key] = (False, float("nan"), float("inf"), ng_dist)
        else:
            # 无 gcd.tsv 或三角网不可用时，中间折点统一按起终节点线性内插兜底，避免稀疏三角网误报隐患
            for key in mid_index_map:
                mid_elev_info[key] = (False, float("nan"), float("inf"), float("inf"))

    # 组装 3D 管段几何并同步执行沿线凸峰/深谷隐患审计
    pipes_3d: List[Dict[str, Any]] = []
    crests: List[Dict[str, Any]] = []
    troughs: List[Dict[str, Any]] = []

    total_mid_pts = 0
    tin_mid_pts = 0
    fallback_mid_pts = 0
    total_arc_segs = 0
    reversed_pipe_cnt = 0

    pipe_hyd_base = model.get("pipe_hyd") or {}

    for slot, (pi, pts_2d, arc_cnt, was_rev) in enumerate(pipe_2d_list):
        p = pipe_by_pi[pi]
        u = int(p["u_dir"])
        v = int(p["v_dir"])
        u_nd = node_by_idx[u]
        v_nd = node_by_idx[v]
        z_u = float(u_nd["final_elev"])
        z_v = float(v_nd["final_elev"])
        de = int(p["de"])
        total_arc_segs += arc_cnt
        if was_rev:
            reversed_pipe_cnt += 1

        # 计算沿 2D 折线的累积距离比例
        cum_d = [0.0]
        for k in range(1, len(pts_2d)):
            cum_d.append(cum_d[-1] + math.hypot(pts_2d[k][0] - pts_2d[k - 1][0], pts_2d[k][1] - pts_2d[k - 1][1]))
        tot_2d = cum_d[-1] if cum_d[-1] > 1e-9 else 1.0

        local_pipe_pts: List[List[float]] = []
        local_ground_pts: List[List[float]] = []
        profile_samples: List[Dict[str, Any]] = []

        seg_has_fallback = False
        best_crest: Optional[Dict[str, Any]] = None
        best_trough: Optional[Dict[str, Any]] = None

        u_is_air = ("排气" in str(u_nd.get("well_type", "")))
        v_is_air = ("排气" in str(v_nd.get("well_type", "")))
        u_is_mud = ("排泥" in str(u_nd.get("well_type", "")))
        v_is_mud = ("排泥" in str(v_nd.get("well_type", "")))

        for k, (px, py) in enumerate(pts_2d):
            frac = cum_d[k] / tot_2d
            is_crest = False
            is_trough = False
            if k == 0:
                gz = z_u
                fb = False
                t_edge = 0.0
                ng_dist = 0.0
            elif k == len(pts_2d) - 1:
                gz = z_v
                fb = False
                t_edge = 0.0
                ng_dist = 0.0
            else:
                total_mid_pts += 1
                ok, zv, t_edge, ng_dist = mid_elev_info[(slot, k)]
                if ok:
                    gz = zv
                    fb = False
                    tin_mid_pts += 1
                    # 仅对高置信（TIN 贴地）中间折点做凸峰/深谷隐患审计
                    excess = gz - max(z_u, z_v)
                    if excess > crest_thresh_m and (not u_is_air) and (not v_is_air):
                        is_crest = True
                        if best_crest is None or excess > best_crest["excess_m"]:
                            best_crest = {
                                "hazard_type": "crest",
                                "risk_label": "气囊/局部负压风险",
                                "pi": pi,
                                "line_name": p.get("line_name", ""),
                                "u_idx": u,
                                "v_idx": v,
                                "u_node": u_nd["node_number"],
                                "v_node": v_nd["node_number"],
                                "u_well_type": u_nd.get("well_type", ""),
                                "v_well_type": v_nd.get("well_type", ""),
                                "u_elev": round(z_u, 3),
                                "v_elev": round(z_v, 3),
                                "peak_elev": round(gz, 3),
                                "excess_m": round(excess, 3),
                                "rel_frac": round(frac, 4),
                                "world_xy": [round(px, 3), round(py, 3)],
                                "local_xyz": [round(px - cx, 3), round(py - cy, 3), round(gz - cz, 3)],
                                "tri_edge_m": round(t_edge, 2),
                                "nearest_gcd_dist_m": round(ng_dist, 2),
                            }
                    depth = min(z_u, z_v) - gz
                    if depth > trough_thresh_m:
                        is_trough = True
                        if best_trough is None or depth > best_trough["depth_m"]:
                            ph_b = pipe_hyd_base.get(str(pi))
                            est_max_fh = None
                            if ph_b is not None:
                                hgl_at_pt = float(ph_b["hgl_u"]) - frac * float(ph_b["hw"])
                                pz_at_pt = gz - cover_m - de / 2000.0
                                est_max_fh = round(hgl_at_pt - pz_at_pt, 2)
                            best_trough = {
                                "hazard_type": "trough",
                                "risk_label": "隐蔽超压风险",
                                "pi": pi,
                                "line_name": p.get("line_name", ""),
                                "u_idx": u,
                                "v_idx": v,
                                "u_node": u_nd["node_number"],
                                "v_node": v_nd["node_number"],
                                "u_well_type": u_nd.get("well_type", ""),
                                "v_well_type": v_nd.get("well_type", ""),
                                "has_adjacent_mud_well": bool(u_is_mud or v_is_mud),
                                "u_elev": round(z_u, 3),
                                "v_elev": round(z_v, 3),
                                "trough_elev": round(gz, 3),
                                "depth_m": round(depth, 3),
                                "est_dyn_fh_m": est_max_fh,
                                "rel_frac": round(frac, 4),
                                "world_xy": [round(px, 3), round(py, 3)],
                                "local_xyz": [round(px - cx, 3), round(py - cy, 3), round(gz - cz, 3)],
                                "tri_edge_m": round(t_edge, 2),
                                "nearest_gcd_dist_m": round(ng_dist, 2),
                            }
                else:
                    gz = z_u + frac * (z_v - z_u)
                    fb = True
                    seg_has_fallback = True
                    fallback_mid_pts += 1

            pz = gz - cover_m - de / 2000.0
            lx = round(px - cx, 3)
            ly = round(py - cy, 3)
            local_ground_pts.append([lx, ly, round(gz - cz, 3)])
            local_pipe_pts.append([lx, ly, round(pz - cz, 3)])
            profile_samples.append({
                "frac": round(frac, 5),
                "ground_z": round(gz, 3),
                "pipe_z": round(pz, 4),
                "interp_fallback": fb,
                "is_crest": is_crest,
                "is_trough": is_trough,
            })

        if best_crest is not None:
            crests.append(best_crest)
        if best_trough is not None:
            troughs.append(best_trough)

        pipes_3d.append({
            "pi": pi,
            "u_dir": u,
            "v_dir": v,
            "de": de,
            "vertex_count": len(pts_2d),
            "interp_fallback": seg_has_fallback,
            "local_pipe_pts": local_pipe_pts,
            "local_ground_pts": local_ground_pts,
            "profile_samples": profile_samples,
        })

    crests.sort(key=lambda x: x["excess_m"], reverse=True)
    troughs.sort(key=lambda x: x["depth_m"], reverse=True)

    # 节点局部 3D 坐标
    nodes_3d = [
        {
            "idx": int(n["idx"]),
            "local_ground": [
                round(float(n["x"]) - cx, 3),
                round(float(n["y"]) - cy, 3),
                round(float(n["final_elev"]) - cz, 3),
            ],
        }
        for n in nodes
    ]

    z_min = float(np.min(tin_z)) if len(tin_z) else float(np.min(node_zs))
    z_max = float(np.max(tin_z)) if len(tin_z) else float(np.max(node_zs))

    return {
        "origin": {"x": cx, "y": cy, "z": cz},
        "coord_convention": "工程局部坐标 [lx, ly, lz] = [X_east - origin.x, Y_north - origin.y, Z_elev - origin.z]；Three.js 渲染映射建议 (lx, lz * zExag, -ly)",
        "elev_range": {
            "tin_z_min": round(z_min, 3),
            "tin_z_max": round(z_max, 3),
            "node_z_min": round(float(np.min(node_zs)), 3),
            "node_z_max": round(float(np.max(node_zs)), 3),
        },
        "tin": {
            "max_edge_threshold_m": effective_max_edge_m,
            "vertex_count": len(tin_vertices_local),
            "triangle_count": len(kept_tris),
            "vertices_local": tin_vertices_local,
            "indices": tin_indices,
        },
        "nodes_3d": nodes_3d,
        "pipes_3d": pipes_3d,
        "spatial_audit": {
            "crest_thresh_m": crest_thresh_m,
            "trough_thresh_m": trough_thresh_m,
            "crest_count": len(crests),
            "trough_count": len(troughs),
            "crests": crests,
            "troughs": troughs,
        },
        "stats": {
            "gcd_source": gcd_source,
            "pipe_geom_source": pipe_geom_source,
            "gcd_point_count": int(len(gcd_xy)),
            "gcd_filtered_outliers": int(gcd_filter_stats.get("filtered_outliers", 0)),
            "gcd_total_rows": int(gcd_filter_stats.get("total_rows", 0)),
            "gcd_ref_median_elev": gcd_filter_stats.get("ref_median_elev"),
            "measured_node_count": int(len(meas_xy)),
            "dedup_point_count": int(len(all_xy)),
            "raw_triangle_count": int(len(triangles)),
            "kept_triangle_count": int(len(kept_tris)),
            "filtered_triangle_count": int(len(triangles) - len(kept_tris)),
            "raw_tri_max_edge_stats": edge_stats,
            "total_mid_vertices": total_mid_pts,
            "tin_interp_mid_vertices": tin_mid_pts,
            "linear_fallback_mid_vertices": fallback_mid_pts,
            "reversed_pipes_aligned": reversed_pipe_cnt,
            "arc_segments_discretized": total_arc_segs,
        },
    }
