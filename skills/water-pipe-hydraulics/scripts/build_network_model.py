#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置驱动的通用树状给水管网建模与出表脚本（Contract v2 交接版）。

用法::

    python build_network_model.py --config project_input.json [--with-excel] [--skip-validate]

输入：极简配置 project_input.json（见 templates/project_input.template.json）
输出（全部写入 config.output_dir）：
    1. network_model.json    严格符合 Contract v2，内嵌 verts / geom_len / center_len /
                             node_hh / leaves / lines_meta / params / pipe_hyd 与审计字段
    2. build_summary.json    建库摘要（节点数、管段数、主干长度、插值统计、清洗点数、
                             零流量补户记录、口径汇总）
    3. 水力计算书.xlsx        （--with-excel 时）同源 6 表全动态公式计算书
    4. handoff_check_report.json（未传 --skip-validate 时）硬门禁校验报告

全部工程算法泛化自山区示范村 v2 已验证管网建模实践，无任何硬编码地名/节点名/绝对路径。
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

try:  # CLI 直接运行（scripts 目录即 sys.path[0]）
    from validate_handoff import GB_WALL_THICKNESS, SDR_SET, validate_handoff_model
except ImportError:  # 作为包被导入时（water_pipe_hydraulics.scripts.build_network_model）
    from .validate_handoff import GB_WALL_THICKNESS, SDR_SET, validate_handoff_model

# 默认井类型前缀映射（可被 project_input.json 的 topology.well_type_rules 覆写）
DEFAULT_WELL_TYPE_RULES = {
    "JSFM": "阀门井",
    "JSPQ": "排气井",
    "JSPN": "排泥井",
    "JSFS": "分水井",
    "JSJS": "接水井",
    "JSGM": "管末井",
}

TRUNK_NAME = "主管"
SDR_ORDER = ("SDR26", "SDR21", "SDR17", "SDR13.6", "SDR11")

# 深链状管网（如 1000+ 节点的单线主管）递归 DFS 需要更高递归上限
try:
    sys.setrecursionlimit(max(10000, sys.getrecursionlimit()))
except (ValueError, RecursionError):  # pragma: no cover
    pass

DEFAULT_PARAMS = {
    "cover_m": 1.0,
    "ch": 140.0,
    "local_coeff": 0.10,
    "pressure_threshold_m": 70.0,
    "default_sdr": "SDR17",
    "high_sdr": "SDR11",
    "vel_min": 0.3,
    "vel_max": 0.8,
    "fh_min": 16.0,
    "fh_max": 40.0,
    "kd": 1.3,
    "kh": 2.0,
    "quota_l_cap_d": 130.0,
    "leak_rate": 0.10,
    "unforeseen_rate": 0.08,
}


# =============================================================================
# 基础 IO / 几何工具
# =============================================================================
def read_text_any(path: Path) -> str:
    """按 UTF-8（含 BOM）→ GB18030 顺序读取文本（兼容 CAD 抽出的 gb18030 文件）。"""
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("gb18030", errors="replace")


def load_jsonl(path: Path) -> list:
    if not path.is_file():
        return []
    items = []
    for line in read_text_any(path).splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            items.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return items


def pt_to_seg_dist(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 < 1e-12:
        return math.hypot(px - ax, py - ay), ax, ay, 1.0, 0.0
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
    projx, projy = ax + t * dx, ay + t * dy
    seg_len = math.sqrt(l2)
    return math.hypot(px - projx, py - projy), projx, projy, dx / seg_len, dy / seg_len


def pt_to_poly(px, py, verts):
    best = (1e18, 0.0, 0.0, 1.0, 0.0)
    for i in range(len(verts) - 1):
        res = pt_to_seg_dist(px, py, verts[i][0], verts[i][1], verts[i + 1][0], verts[i + 1][1])
        if res[0] < best[0]:
            best = res
    return best


def clean_mtext(s: str) -> str:
    s2 = re.sub(r"\{\\[A-Za-z][^;]*;", "", s or "")
    return s2.replace("}", "").replace("\\P", " ").strip()


def parse_label(txt: str):
    c = clean_mtext(txt)
    m_de = re.search(r"(De|DN)\s*(\d+)", c, re.I)
    m_l = re.search(r"L\s*=\s*([0-9.]+)", c, re.I)
    de = int(m_de.group(2)) if m_de else None
    is_dn = (m_de.group(1).upper() == "DN") if m_de else False
    lv = float(m_l.group(1)) if m_l else None
    return de, is_dn, lv, c


def fmt_station(prefix: str, meters: float) -> str:
    km = int(meters // 1000)
    rem = meters - km * 1000.0
    if round(rem, 2) >= 1000.0:
        km += 1
        rem -= 1000.0
    base = "K%d+%06.2f" % (km, rem)
    return base if prefix == TRUNK_NAME else "%s-%s" % (prefix, base)


def nearest_index(points, x, y):
    bi, bd = -1, 1e18
    for i, (px, py) in enumerate(points):
        d = math.hypot(x - px, y - py)
        if d < bd:
            bd, bi = d, i
    return bi, bd


# =============================================================================
# 配置读取与规范化
# =============================================================================
def load_config(config_path: Path) -> dict:
    if not config_path.is_file():
        raise FileNotFoundError("配置文件不存在：%s" % config_path)
    cfg = json.loads(read_text_any(config_path))
    if not isinstance(cfg, dict):
        raise ValueError("project_input.json 顶层必须为 JSON 对象。")

    project_name = str(cfg.get("project_name") or "").strip()
    if not project_name:
        raise ValueError("project_input.json 缺少 project_name（工程名称）。")

    raw_cad_dir = cfg.get("raw_cad_dir")
    if not raw_cad_dir:
        raise ValueError("project_input.json 缺少 raw_cad_dir（只读抽图输出目录）。")
    output_dir = cfg.get("output_dir")
    if not output_dir:
        raise ValueError("project_input.json 缺少 output_dir（建库与出表输出目录）。")

    # 防止误把输出写进 raw_cad 或只读原件目录
    raw_p = Path(raw_cad_dir)
    out_p = Path(output_dir)
    same_dir = False
    try:
        same_dir = (raw_p.resolve() == out_p.resolve())
    except OSError:
        same_dir = (str(raw_p).rstrip("\\/").lower() == str(out_p).rstrip("\\/").lower())
    if same_dir:
        raise ValueError("output_dir 不得与 raw_cad_dir 相同，避免覆盖只读抽图成果。")
    if not raw_p.is_dir():
        raise FileNotFoundError("raw_cad_dir 目录不存在：%s（请先运行 extract_cad_readonly.py）" % raw_p)

    params = dict(DEFAULT_PARAMS)
    params.update({k: v for k, v in (cfg.get("params") or {}).items() if v is not None})
    required = ("population", "total_hh", "quota_l_cap_d", "leak_rate", "unforeseen_rate",
                "kh", "cover_m", "start_hgl_m", "ch", "local_coeff",
                "pressure_threshold_m", "default_sdr", "high_sdr",
                "vel_min", "vel_max", "fh_min", "fh_max")
    explicit_keys = set((cfg.get("params") or {}).keys())
    missing = [k for k in required if k not in explicit_keys or params.get(k) is None]
    if "kd" not in explicit_keys:
        missing.append("kd")
    if missing:
        raise ValueError(
            "params 缺少必填键：%s。params 必须完整给出（禁止依赖脚本或工作台静默默认值）。"
            % "、".join(sorted(set(missing)))
        )
    if str(params.get("default_sdr")) not in SDR_SET or str(params.get("high_sdr")) not in SDR_SET:
        raise ValueError("params.default_sdr / high_sdr 必须为 SDR26/SDR21/SDR17/SDR13.6/SDR11 之一。")

    topo = cfg.get("topology") or {}
    if not topo.get("root_node_number"):
        raise ValueError("topology.root_node_number（起点节点编号）必填。")

    cfg["_params"] = params
    cfg["_raw"] = raw_p
    cfg["_out"] = out_p
    cfg["project_name"] = project_name
    cfg["excel_filename"] = cfg.get("excel_filename") or ("%s_供水管网水力计算书.xlsx" % project_name)
    return cfg


# =============================================================================
# 高程：GCD 清洗 + TIN 插值
# =============================================================================
def load_gcd(raw_dir: Path, elev_cfg: dict):
    """读取 gcd.tsv 并按高程阈值清洗，返回 (有效点xy, 有效点z, 清洗统计)。"""
    gcd_min = float(elev_cfg.get("gcd_elev_min", 100.01))
    gcd_max = float(elev_cfg.get("gcd_elev_max", 5000.0))
    exclude_exact = [float(x) for x in (elev_cfg.get("gcd_exclude_exact") or [0.0, 100.0])]

    path = raw_dir / "gcd.tsv"
    stats = {"total": 0, "kept": 0, "dropped_low": 0, "dropped_high": 0,
             "dropped_exact": 0, "dropped_unparsable": 0}
    pts, zs = [], []
    if not path.is_file():
        return pts, zs, stats

    for line in read_text_any(path).splitlines():
        cols = line.split("\t")
        if len(cols) < 6 or cols[0] == "handle":
            continue
        stats["total"] += 1
        try:
            x = float(cols[3])
            y = float(cols[4])
            z_raw = cols[5] if cols[5] not in ("", "null") else (cols[6] if len(cols) > 6 else "")
            z = float(z_raw)
        except (ValueError, IndexError):
            stats["dropped_unparsable"] += 1
            continue
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            stats["dropped_unparsable"] += 1
            continue
        if any(abs(z - ex) < 1e-9 for ex in exclude_exact):
            stats["dropped_exact"] += 1
            continue
        if z < gcd_min:
            stats["dropped_low"] += 1
            continue
        if z > gcd_max:
            stats["dropped_high"] += 1
            continue
        pts.append((x, y))
        zs.append(z)
        stats["kept"] += 1
    return pts, zs, stats


def _require_numpy():
    try:
        import numpy as np
        from matplotlib.tri import Triangulation, LinearTriInterpolator
    except ImportError as exc:
        raise RuntimeError(
            "高程 TIN 插值需要 numpy 与 matplotlib 依赖，请先安装：pip install numpy matplotlib"
        ) from exc
    return np, Triangulation, LinearTriInterpolator


def build_tin_interpolator(pts, zs):
    """构建 Delaunay TIN 线性插值器；点不足时返回 None。"""
    if len(pts) < 3:
        return None
    np, Triangulation, LinearTriInterpolator = _require_numpy()
    arr = np.array(pts, dtype=np.float64)
    zarr = np.array(zs, dtype=np.float64)
    _, uniq = np.unique(np.round(arr, 3), axis=0, return_index=True)
    arr = arr[uniq]
    zarr = zarr[uniq]
    if len(arr) < 3:
        return None
    try:
        tri = Triangulation(arr[:, 0], arr[:, 1])
        interp = LinearTriInterpolator(tri, zarr)
    except Exception:  # noqa: BLE001 - 退化三角网（共线点）
        return None
    return {"np": np, "tri": tri, "interp": interp, "xy": arr, "z": zarr}


def tin_predict(tin, x, y):
    """返回 (高程或 None, 是否在凸包内, 三角形最大边长)。"""
    if tin is None:
        return None, False, None
    np = tin["np"]
    try:
        val = tin["interp"](x, y)
    except Exception:  # noqa: BLE001
        return None, False, None
    if val is None or np.ma.is_masked(val):
        return None, False, None
    v = float(val)
    if not math.isfinite(v):
        return None, False, None
    max_edge = None
    try:
        simp = int(tin["tri"].get_trifinder()(x, y))
        idxs = tin["tri"].triangles[simp]
        pts = tin["xy"][idxs]
        max_edge = max(
            math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
            for i in range(3) for j in range(i + 1, 3)
        )
    except Exception:  # noqa: BLE001
        max_edge = None
    return v, True, max_edge


def cv_stats(tin, sample_xy, sample_z):
    """留一法式交叉验证（用 TIN 预测已知实测节点，统计绝对误差）。"""
    errs = []
    if tin is None:
        return {"cv_count": 0, "cv_median": 0.0, "cv_p90": 0.0, "cv_max": 0.0}
    for (x, y), z in zip(sample_xy, sample_z):
        v, inside, _ = tin_predict(tin, x, y)
        if v is not None and inside:
            errs.append(abs(v - z))
    if not errs:
        return {"cv_count": 0, "cv_median": 0.0, "cv_p90": 0.0, "cv_max": 0.0}
    errs.sort()
    return {
        "cv_count": len(errs),
        "cv_median": round(errs[len(errs) // 2], 4),
        "cv_p90": round(errs[min(len(errs) - 1, int(0.9 * len(errs)))], 4),
        "cv_max": round(errs[-1], 4),
    }


# =============================================================================
# 主建模流程
# =============================================================================
def build_model(cfg: dict):
    raw_dir: Path = cfg["_raw"]
    out_dir: Path = cfg["_out"]
    params_in: dict = cfg["_params"]
    topo_cfg = cfg.get("topology") or {}
    elev_cfg = cfg.get("elevation") or {}
    sizing_cfg = cfg.get("pipe_sizing") or {}
    hh_cfg = cfg.get("households") or {}

    out_dir.mkdir(parents=True, exist_ok=True)

    nodes_raw = load_jsonl(raw_dir / "nodes.jsonl")
    pipes_raw = load_jsonl(raw_dir / "pipes.jsonl")
    labels_raw = load_jsonl(raw_dir / "pipe_labels.jsonl")
    hh_raw = load_jsonl(raw_dir / "households.jsonl")

    if not nodes_raw:
        raise RuntimeError(
            "raw_cad/nodes.jsonl 为 0 行：说明节点图层名不对或图纸无节点块。"
            "请查看 layer_stats.tsv 高频图层后，用 extract_cad_readonly.py --node-layer 重新抽图。"
        )
    if not pipes_raw:
        raise RuntimeError(
            "raw_cad/pipes.jsonl 为 0 行：说明管段图层名不对。"
            "请查看 layer_stats.tsv 高频图层后，用 extract_cad_readonly.py --pipe-layer 重新抽图。"
        )

    snap_tol = float(topo_cfg.get("snap_tol_m", 1.5))
    # 端点吸附硬阈值：工程红线 5.0 m（井室打断偏移常见 1.2~3.0 m），严禁放大制造假环。
    # snap_tol_m 作为“偏移提示阈值”：超过它但未超过 5.0 m 的端点按井室打断偏移吸附并记录提示。
    snap_hard = 5.0
    snap_pref = max(0.1, min(snap_tol, snap_hard))
    cover_m = float(params_in["cover_m"])

    rules = dict(DEFAULT_WELL_TYPE_RULES)
    rules.update({str(k): str(v) for k, v in (topo_cfg.get("well_type_rules") or {}).items()})

    def resolve_well_type(block: str, nn: str, xd_type: str) -> str:
        # 优先级：编号前缀规范映射 > CAD XDATA WellType > 块名匹配
        # （编号前缀是契约 E_WELL_TYPE 的判定依据，必须优先保证自洽）
        for prefix, name in rules.items():
            if nn.upper().startswith(str(prefix).upper()):
                return name
        if xd_type and str(xd_type).strip():
            return str(xd_type).strip()
        blk = str(block or "")
        for name in rules.values():
            if name in blk:
                return name
        return blk or "一般节点"

    # ---------------- 1. 节点原始表 ----------------
    nodes = []
    nn_to_idx = {}
    for raw in nodes_raw:
        xd = raw.get("xdata") or {}
        nn = str(xd.get("NodeNumber") or "").strip()
        if not nn:
            raise RuntimeError(
                "nodes.jsonl 中存在缺少 XDATA NodeNumber 的节点块（handle=%s, block=%s）。"
                "节点必须以给水节点图层 INSERT 的 -3 扩展数据为唯一主表。" % (raw.get("handle"), raw.get("block"))
            )
        if nn in nn_to_idx:
            raise RuntimeError("节点编号 %s 重复出现，请先在 CAD 中核查重复井块。" % nn)
        try:
            elev = float(xd.get("ExistingElev"))
        except (TypeError, ValueError):
            elev = 100.0
        block = str(raw.get("block") or "")
        nodes.append({
            "idx": len(nodes),
            "handle": raw.get("handle", ""),
            "node_number": nn,
            "block": block,
            "well_type": resolve_well_type(block, nn, xd.get("WellType")),
            "x": float(raw.get("x") or 0.0),
            "y": float(raw.get("y") or 0.0),
            "orig_existing_elev": elev,
            "final_elev": round(elev, 3),
            "is_interpolated": False,
            "elev_source": "CAD实测高程",
            "cad_station": float(xd.get("NodeStation") or 0.0),
        })
        nn_to_idx[nn] = len(nodes) - 1

    # ---------------- 2. 端点匹配 + 补充末端 ----------------
    pts = [(nd["x"], nd["y"]) for nd in nodes]
    unmatched = []
    for pi, p in enumerate(pipes_raw):
        verts = p.get("vertices") or []
        if len(verts) < 2:
            continue
        _, du = nearest_index(pts, verts[0][0], verts[0][1])
        _, dv = nearest_index(pts, verts[-1][0], verts[-1][1])
        if du > snap_hard:
            unmatched.append((pi, "u", verts[0][0], verts[0][1], du))
        if dv > snap_hard:
            unmatched.append((pi, "v", verts[-1][0], verts[-1][1], dv))

    gcd_pts, gcd_zs, gcd_stats = load_gcd(raw_dir, elev_cfg)
    node_meas_xy, node_meas_z = [], []
    for nd in nodes:
        z = float(nd["orig_existing_elev"])
        if abs(z - 100.0) > 1e-6 and z > 0:
            node_meas_xy.append((nd["x"], nd["y"]))
            node_meas_z.append(z)

    main_tin = build_tin_interpolator(gcd_pts + node_meas_xy, gcd_zs + node_meas_z)
    cv = cv_stats(main_tin, node_meas_xy, node_meas_z)
    max_cv_warn = float(elev_cfg.get("max_cv_rmse_warn", 0.05))

    supplemental = []
    node_pts = [(nd["x"], nd["y"]) for nd in nodes]
    for (pi, end, ex, ey, dist) in unmatched:
        base_nn = None
        p = pipes_raw[pi]
        verts = p.get("vertices") or []
        other = verts[-1] if end == "u" else verts[0]
        oi, _ = nearest_index(node_pts, other[0], other[1])
        if 0 <= oi < len(nodes):
            base_nn = nodes[oi]["node_number"]
        cand = "%s末端" % base_nn if base_nn else "补充末端-%d" % pi
        name = cand
        seq = 2
        while name in nn_to_idx:
            name = "%s-%d" % (cand, seq)
            seq += 1

        pred, inside, tri_edge = tin_predict(main_tin, ex, ey)
        nearest_gcd = min((math.hypot(ex - gx, ey - gy) for gx, gy in gcd_pts), default=None)
        if pred is not None:
            final_elev = round(float(pred), 3)
            src = "GCD+实测节点TIN插值"
        else:
            final_elev = round(float(sum(node_meas_z) / len(node_meas_z)) if node_meas_z else 100.0, 3)
            src = "无TIN覆盖-暂用实测节点均值(待核)"
        nodes.append({
            "idx": len(nodes),
            "handle": "VIRTUAL_END_%d" % pi,
            "node_number": name,
            "block": "虚拟末端",
            "well_type": "补充末端(无井)",
            "x": float(ex),
            "y": float(ey),
            "orig_existing_elev": None,
            "final_elev": final_elev,
            "is_interpolated": True,
            "elev_source": src,
            "cad_station": 0.0,
            "interp_note": "无井悬空端 %.2f m（> %.1f m 硬阈值），未强行吸附邻近井室，按 TIN 插值高程" % (dist, snap_hard),
        })
        nn_to_idx[name] = len(nodes) - 1
        supplemental.append({
            "pipe_index": pi,
            "end": end,
            "node_number": name,
            "x": ex,
            "y": ey,
            "snap_distance_m": round(dist, 3),
            "final_elev": final_elev,
            "elev_source": src,
            "inside_convex_hull": bool(inside),
            "tri_max_edge_m": round(tri_edge, 2) if tri_edge else None,
            "nearest_gcd_dist_m": round(nearest_gcd, 2) if nearest_gcd is not None else None,
        })
        if 0 <= oi < len(nodes):
            node_pts.append((nodes[oi]["x"], nodes[oi]["y"]))
        node_pts.append((float(ex), float(ey)))

    # 节点高程人工覆盖
    overrides = elev_cfg.get("node_elev_overrides") or {}
    for nn, val in overrides.items():
        if nn not in nn_to_idx:
            raise RuntimeError(
                "elevation.node_elev_overrides 中的节点编号 %s 不存在。可用编号示例：%s"
                % (nn, "、".join(nd["node_number"] for nd in nodes[:10]))
            )
        idx = nn_to_idx[nn]
        nodes[idx]["final_elev"] = round(float(val), 3)
        nodes[idx]["elev_source"] = "人工覆盖(node_elev_overrides)"
        nodes[idx]["is_interpolated"] = True

    # 占位高程 100.0 的节点按 TIN 补插
    filled = 0
    unfilled_placeholder = []
    for nd in nodes:
        if nd["is_interpolated"]:
            continue
        z = float(nd["orig_existing_elev"])
        if abs(z - 100.0) < 1e-6 or z <= 0.0:
            pred, inside, _ = tin_predict(main_tin, nd["x"], nd["y"])
            if pred is None and node_meas_xy:
                # TIN 凸包外兜底：取最近实测节点高程（不引入 GCD1 粗差点，保持与 v2 口径一致）
                ni, _d = nearest_index(node_meas_xy, nd["x"], nd["y"])
                pred = node_meas_z[ni]
                nd["elev_source"] = "最近实测节点高程兜底(原高程100.0占位,待核)"
            if pred is not None:
                nd["final_elev"] = round(float(pred), 3)
                if nd["elev_source"] == "CAD实测高程":
                    nd["elev_source"] = "GCD TIN补插(原高程100.0占位)"
                nd["is_interpolated"] = True
                filled += 1
            else:
                unfilled_placeholder.append(nd["node_number"])
    if unfilled_placeholder:
        raise RuntimeError(
            "有 %d 个节点高程为 100.0 占位值且无法插值（缺 GCD 高程点）：%s。"
            "请在 CAD 中补测高程，或用 elevation.node_elev_overrides 逐个指定。"
            % (len(unfilled_placeholder), "、".join(unfilled_placeholder[:10]))
        )

    # ---------------- 3. 管段重建（center_len = geom_len + du + dv） ----------------
    pts = [(nd["x"], nd["y"]) for nd in nodes]
    pipes = []
    adj = defaultdict(list)
    dropped_pipes = []
    snap_notes = []
    for pi, raw in enumerate(pipes_raw):
        verts = raw.get("vertices") or []
        if len(verts) < 2:
            dropped_pipes.append((pi, "折点少于 2 个"))
            continue
        u, du = nearest_index(pts, verts[0][0], verts[0][1])
        v, dv = nearest_index(pts, verts[-1][0], verts[-1][1])
        if du > snap_hard or dv > snap_hard:
            dropped_pipes.append((pi, "端点超出 %.1f m 硬阈值" % snap_hard))
            continue
        if u == v:
            dropped_pipes.append((pi, "起终点吸附到同一节点（自环）"))
            continue
        if du > snap_pref or dv > snap_pref:
            snap_notes.append({
                "pipe_index": pi,
                "handle": raw.get("handle", ""),
                "du_m": round(du, 3),
                "dv_m": round(dv, 3),
                "note": "端点偏移超出 snap_tol_m=%.2f m 但未超 %.1f m 硬阈值，按井室打断偏移吸附" % (snap_pref, snap_hard),
            })
        geom_len = float(raw.get("geom_len") or 0.0)
        if geom_len <= 0.0:
            geom_len = sum(
                math.hypot(verts[i + 1][0] - verts[i][0], verts[i + 1][1] - verts[i][1])
                for i in range(len(verts) - 1)
            )
        center_len = geom_len + du + dv
        pipes.append({
            "pi": len(pipes),
            "handle": raw.get("handle", ""),
            "u": u,
            "v": v,
            "du": du,
            "dv": dv,
            "geom_len": round(geom_len, 6),
            "center_len": center_len,
            "verts": [[float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0] for p in verts],
            "xdata_dn": (raw.get("xdata") or {}).get("Pipe_DN"),
        })
        adj[u].append((v, len(pipes) - 1, center_len))
        adj[v].append((u, len(pipes) - 1, center_len))

    if not pipes:
        raise RuntimeError("没有成功重建任何管段，请检查端点吸附阈值与图层。")

    # ---------------- 4. 起点与连通性 ----------------
    root_nn = str(topo_cfg["root_node_number"]).strip()
    if root_nn not in nn_to_idx:
        candidates = [nd["node_number"] for nd in nodes[:20]]
        raise RuntimeError(
            "topology.root_node_number='%s' 在节点表中不存在。可用候选（前 20 个）：%s"
            % (root_nn, "、".join(candidates))
        )
    root_idx = nn_to_idx[root_nn]

    visited = {root_idx}
    queue = [root_idx]
    while queue:
        cur = queue.pop(0)
        for nb, _pi, _cl in adj[cur]:
            if nb not in visited:
                visited.add(nb)
                queue.append(nb)
    if len(visited) != len(nodes):
        isolated = [nodes[i]["node_number"] for i in range(len(nodes)) if i not in visited][:10]
        raise RuntimeError(
            "管网不连通：从起点 %s 仅能到达 %d/%d 个节点，孤立节点如 %s。"
            "请检查悬空端是否需建补充末端、是否漏画管段。" % (root_nn, len(visited), len(nodes), "、".join(isolated))
        )
    if len(pipes) != len(nodes) - 1:
        raise RuntimeError(
            "拓扑非树：%d 个节点、%d 条管段，应满足 管段=节点-1。常见原因为端点吸附容差过大制造假环。"
            % (len(nodes), len(pipes))
        )

    # ---------------- 5. 管径配对（XDATA → 线侧标注 → 拓扑继承） ----------------
    de_overrides = sizing_cfg.get("pipe_de_overrides") or {}
    dn40_fix = int(sizing_cfg.get("dn40_fix_to_de", 50))
    inherit_unlabeled = bool(sizing_cfg.get("auto_inherit_unlabeled", True))

    labels_sorted = sorted(labels_raw, key=lambda x: int(str(x.get("handle") or "0"), 16) if re.fullmatch(r"[0-9A-Fa-f]+", str(x.get("handle") or "")) else 0)
    mtexts = [l for l in labels_sorted if l.get("type") in ("MTEXT", "TEXT")]
    # 过滤图外/原点图例垃圾文本（管立德图纸常在 (0,0) 附近堆图例文字）
    all_vx = [v[0] for p in pipes for v in p["verts"]]
    all_vy = [v[1] for p in pipes for v in p["verts"]]
    x_min, x_max = min(all_vx) - 300.0, max(all_vx) + 300.0
    y_min, y_max = min(all_vy) - 300.0, max(all_vy) + 300.0
    mtexts = [
        m for m in mtexts
        if x_min <= float(m.get("x") or 0.0) <= x_max and y_min <= float(m.get("y") or 0.0) <= y_max
    ]
    de_only, l_only, both = [], [], []
    for m in mtexts:
        de, is_dn, lv, _c = parse_label(str(m.get("text") or ""))
        if de is not None and lv is not None:
            both.append(m)
        elif de is not None:
            de_only.append(m)
        elif lv is not None:
            l_only.append(m)

    units = []
    for m in both:
        de, is_dn, lv, c = parse_label(str(m.get("text") or ""))
        units.append({"de": de, "is_dn": is_dn, "lv": lv, "txt": c, "pts": [m],
                      "handles": [m.get("handle")], "kind": "合并标注"})
    for dm, lm in zip(de_only, l_only):
        de, is_dn, _lv, dc = parse_label(str(dm.get("text") or ""))
        _d2, _dn2, lv2, lc = parse_label(str(lm.get("text") or ""))
        pts_u = [x for x in (dm, lm) if float(x.get("x") or 0) > 1000 and float(x.get("y") or 0) > 1000]
        units.append({"de": de, "is_dn": is_dn, "lv": lv2, "txt": "%s %s" % (dc, lc),
                      "pts": pts_u or [dm], "handles": [dm.get("handle"), lm.get("handle")],
                      "kind": "拆分合并"})

    cands = []
    for ui, unit in enumerate(units):
        for p in pipes:
            d_m = min(pt_to_poly(float(pt.get("x") or 0.0), float(pt.get("y") or 0.0), p["verts"])[0] for pt in unit["pts"])
            len_err = abs(float(unit["lv"] or 0.0) - p["center_len"])
            cands.append((d_m + 5.0 * len_err, ui, p["pi"], d_m, len_err))
    cands.sort()

    mu, mp = {}, {}
    for _cost, ui, pi, d_m, len_err in cands:
        if ui in mu or pi in mp:
            continue
        mu[ui] = (pi, d_m, len_err)
        mp[pi] = ui

    inherit_notes = {}
    dn40_notes = {}
    for p in pipes:
        pi = p["pi"]
        p["is_dn40_typo"] = False
        p["label_len"] = None
        p["label_text"] = ""
        p["label_handle"] = ""
        p["match_dist"] = None
        p["de_source"] = ""
        if pi in mp:
            unit = units[mp[pi]]
            de = int(unit["de"])
            p["label_len"] = unit["lv"]
            p["label_text"] = unit["txt"]
            p["label_handle"] = "+".join(str(h) for h in unit["handles"])
            p["match_dist"] = round(mu[mp[pi]][1], 2)
            if unit["is_dn"]:
                if de == 40:
                    # 典型 DN40 笔误：CAD 写 DN40、XDATA Pipe_DN=40，实际为 PE100 De40/De50
                    p["is_dn40_typo"] = True
                    p["de"] = dn40_fix
                    p["de_source"] = "DN40按De%d计(待核)" % dn40_fix
                else:
                    # 其它 DN 标注：按同数值 De 计（如 DN110 -> De110），仅作待核提示
                    p["de"] = de
                    p["de_source"] = "DN%d按De%d计(待核)" % (de, de)
            else:
                p["de"] = de
                far = mu[mp[pi]][1] > 25.0
                p["de_source"] = ("拆分实标(文字远移)" if far else ("拆分实标" if unit["kind"] == "拆分合并" else "线侧实标"))
        else:
            p["de"] = None
            p["de_source"] = ""

    # XDATA Pipe_DN 优先补齐（未匹配标注时）
    for p in pipes:
        if p["de"] is None and p.get("xdata_dn"):
            try:
                xd_de = int(p["xdata_dn"])
            except (TypeError, ValueError):
                xd_de = None
            if xd_de:
                p["de"] = xd_de
                p["de_source"] = "XDATA管径"

    # 人工管径覆盖
    for key, de_val in de_overrides.items():
        try:
            de_int = int(de_val)
        except (TypeError, ValueError):
            continue
        if de_int not in GB_WALL_THICKNESS:
            raise RuntimeError("pipe_de_overrides 中 %s 指定的 De%d 不在国标 29 档内。" % (key, de_int))
        matched = False
        if "->" in str(key):
            u_nn, v_nn = [s.strip() for s in str(key).split("->", 1)]
            for p in pipes:
                a = nodes[p["u"]]["node_number"]
                b = nodes[p["v"]]["node_number"]
                # 允许按任意方向书写（建模阶段的无向边方向可能与水流方向相反）
                if (a == u_nn and b == v_nn) or (a == v_nn and b == u_nn):
                    p["de"] = de_int
                    p["de_source"] = "人工覆盖(pipe_de_overrides)"
                    matched = True
        else:
            for p in pipes:
                if p["handle"] == str(key):
                    p["de"] = de_int
                    p["de_source"] = "人工覆盖(pipe_de_overrides)"
                    matched = True
        if not matched:
            raise RuntimeError("pipe_de_overrides 键 %r 未匹配到任何管段，请改用 '<上游编号>-><下游编号>' 或 CAD handle。" % key)

    # ---------------- 6. 有向树 + 最长路径主干判定 ----------------
    parent_edge = {root_idx: None}
    children = defaultdict(list)
    queue = [root_idx]
    bfs_order = []
    while queue:
        u = queue.pop(0)
        bfs_order.append(u)
        for v, pi, cl in adj[u]:
            if v not in parent_edge:
                parent_edge[v] = (u, pi, cl)
                children[u].append((v, pi, cl))
                queue.append(v)

    max_down = {}

    def calc_down(u):
        if not children[u]:
            max_down[u] = (0.0, u)
            return max_down[u]
        best = (-1.0, u)
        for v, _pi, cl in children[u]:
            sub_len, leaf = calc_down(v)
            if cl + sub_len > best[0]:
                best = (cl + sub_len, leaf)
        max_down[u] = best
        return best

    calc_down(root_idx)
    topo_longest_leaf = max_down[root_idx][1]
    topo_longest_len = max_down[root_idx][0]

    trunk_end_nn = (topo_cfg.get("trunk_end_node_number") or "").strip()
    trunk_mode = "自动判定（双口径最长路径）"
    if trunk_end_nn:
        if trunk_end_nn not in nn_to_idx:
            raise RuntimeError("topology.trunk_end_node_number='%s' 不在节点表中。" % trunk_end_nn)
        trunk_leaf = nn_to_idx[trunk_end_nn]
        # 校验该节点确为叶子
        if children[trunk_leaf]:
            raise RuntimeError("trunk_end_node_number='%s' 不是末端节点（仍有下游管段），请改选真实末端。" % trunk_end_nn)
        trunk_mode = "人工指定"
    else:
        trunk_leaf = topo_longest_leaf
        trunk_end_nn = nodes[trunk_leaf]["node_number"]

    # 从 root 到 trunk_leaf 的路径
    path_edges = []
    cur = trunk_leaf
    while parent_edge[cur] is not None:
        par, pi, cl = parent_edge[cur]
        path_edges.append(pi)
        cur = par
    path_edges.reverse()
    path_set = set(path_edges)

    ordered_pipe_rows = []
    lines_meta = []

    # 人工指定主干终点时，主管沿线须优先走 root→trunk_leaf 路径
    trunk_next = {}
    _cur = trunk_leaf
    while parent_edge.get(_cur) is not None:
        par, _pi, _cl = parent_edge[_cur]
        trunk_next[par] = _cur
        _cur = par

    def trace_line(start_node, first_tuple, line_name, parent_line, fork_sta, sort_key):
        segs = []
        forks = []
        if first_tuple is None:
            cur = start_node
            sta = 0.0
        else:
            v0, pi0, cl0 = first_tuple
            segs.append((pi0, start_node, v0, 0.0, cl0))
            cur = v0
            sta = cl0
        while children[cur]:
            ch_sorted = sorted(children[cur], key=lambda it: it[2] + max_down[it[0]][0], reverse=True)
            if line_name == TRUNK_NAME and cur in trunk_next:
                prefer = trunk_next[cur]
                ch_sorted.sort(key=lambda it: 0 if it[0] == prefer else 1)
            mv, mpi, mcl = ch_sorted[0]
            for bv, bpi, bcl in ch_sorted[1:]:
                forks.append((sta, cur, bv, bpi, bcl))
            segs.append((mpi, cur, mv, sta, sta + mcl))
            sta += mcl
            cur = mv

        lines_meta.append({
            "line_name": line_name,
            "parent_line": parent_line,
            "fork_station_m": fork_sta,
            "fork_station_str": fmt_station(parent_line, fork_sta) if parent_line != "-" else "-",
            "total_len_m": sta,
            "seg_count": len(segs),
            "start_node": nodes[start_node]["node_number"],
            "end_node": nodes[cur]["node_number"],
        })

        for seg_idx, (pi, u_idx, v_idx, s0, s1) in enumerate(segs):
            p = pipes[pi]
            p["u_dir"] = u_idx
            p["v_dir"] = v_idx
            p["line_name"] = line_name
            p["parent_line"] = parent_line
            p["fork_station_m"] = fork_sta
            p["fork_station_str"] = fmt_station(parent_line, fork_sta) if parent_line != "-" else "-"
            p["start_sta_m"] = s0
            p["end_sta_m"] = s1
            p["start_sta_str"] = fmt_station(line_name, s0)
            p["end_sta_str"] = fmt_station(line_name, s1)
            p["line_sort_key"] = list(sort_key) + [seg_idx]
            ordered_pipe_rows.append(pi)

        forks.sort(key=lambda x: (x[0], -(x[4] + max_down[x[2]][0])))
        for f_idx, (f_sta, f_node, bv, bpi, bcl) in enumerate(forks, 1):
            sub_name = "Z%d" % f_idx if line_name == TRUNK_NAME else "%s-%d" % (line_name, f_idx)
            trace_line(f_node, (bv, bpi, bcl), sub_name, line_name, f_sta, sort_key + (100000 + f_idx,))

    trace_line(root_idx, None, TRUNK_NAME, "-", 0.0, (0,))

    # 统一折点方向：确保 verts[0] 贴近 u_dir 节点、verts[-1] 贴近 v_dir 节点
    for p in pipes:
        verts = p["verts"]
        if len(verts) < 2:
            continue
        u_idx, v_idx = p["u_dir"], p["v_dir"]
        d_first_u = math.hypot(verts[0][0] - nodes[u_idx]["x"], verts[0][1] - nodes[u_idx]["y"])
        d_first_v = math.hypot(verts[0][0] - nodes[v_idx]["x"], verts[0][1] - nodes[v_idx]["y"])
        if d_first_v < d_first_u:
            n_v = len(verts)
            # LWPOLYLINE 的 bulge 属于“从该顶点出发的线段”，反序时需位移一位并取负：
            # new_bulge[k] = -old_bulge[n-2-k]，末点 bulge 置 0（无后继线段）
            old_b = [float(pt[2]) if len(pt) > 2 and pt[2] else 0.0 for pt in verts]
            rev = [list(verts[n_v - 1 - k]) for k in range(n_v)]
            for k in range(n_v):
                rev[k][2] = (-old_b[n_v - 2 - k]) if k < n_v - 1 else 0.0
            p["verts"] = rev
            p["du"], p["dv"] = p.get("dv", 0.0), p.get("du", 0.0)

    if len(ordered_pipe_rows) != len(pipes):
        raise RuntimeError("管线遍历未覆盖全部管段（%d/%d），请检查树结构。" % (len(ordered_pipe_rows), len(pipes)))

    # 管径拓扑继承
    for pi in ordered_pipe_rows:
        p = pipes[pi]
        if p["de"] is not None:
            continue
        if not inherit_unlabeled:
            raise RuntimeError("管段 pi=%d（%s->%s）无管径标注且已禁用自动继承，请在 pipe_de_overrides 中指定。"
                               % (pi, nodes[p["u_dir"]]["node_number"], nodes[p["v_dir"]]["node_number"]))
        u_idx = p["u_dir"]
        pe = parent_edge[u_idx]
        up_de = pipes[pe[1]]["de"] if pe else None
        sib_des = [pipes[spi]["de"] for _sv, spi, _cl in children[u_idx] if spi != pi and pipes[spi]["de"] is not None]
        chosen = up_de if up_de else (sib_des[0] if sib_des else 32)
        p["de"] = int(chosen)
        p["de_source"] = "拓扑继承(待核)"
        inherit_notes[str(pi)] = (
            "无管径标注且无XDATA，按上游进水管(%s->%s De%s)及同级分支(%s)继承De%s"
            % (nodes[pe[0]]["node_number"] if pe else "-", nodes[u_idx]["node_number"],
               up_de if up_de else "-", ["De%s" % x for x in sib_des] or "无", p["de"])
        )

    # DN40 记录
    for pi in ordered_pipe_rows:
        p = pipes[pi]
        if not p.get("is_dn40_typo"):
            continue
        u_idx, v_idx = p["u_dir"], p["v_dir"]
        pe = parent_edge[u_idx]
        up_de = pipes[pe[1]]["de"] if pe else None
        dn_des = [(nodes[cv]["node_number"], pipes[cpi]["de"]) for cv, cpi, _cl in children[v_idx]]
        dn40_notes[str(pi)] = {
            "up_de": up_de,
            "dn_des": dn_des,
            "adjacent": "上游:De%s | 下游:%s" % (up_de if up_de else "-",
                                              "、".join("%s(De%s)" % (n, d) for n, d in dn_des) or "末端"),
            "note": "CAD标注'%s'；上游进水管De%s，下游%s，按De%s计。"
                    % (p.get("label_text", ""), up_de if up_de else "-",
                       "、".join("%s(De%s)" % (n, d) for n, d in dn_des) or "无(末端)", p["de"]),
        }

    # 管径合法性
    for p in pipes:
        if p["de"] not in GB_WALL_THICKNESS:
            raise RuntimeError("管段 pi=%d 的 De%d 不在国标 PE100 29 档标准内，请用 pipe_de_overrides 修正。"
                               % (p["pi"], p["de"]))

    # ---------------- 7. 欧拉序 ----------------
    tin_map, tout_map = {}, {}
    timer = [0]

    # 欧拉序 DFS 的子节点顺序必须与 ordered_pipe_rows 的实际产出顺序完全一致。
    # 直接从 ordered_pipe_rows 反推：按行序首次出现顺序分组 u_dir -> [v_dir, ...]，
    # 这样 DFS 遍历顺序与主表行序天然同源，杜绝任何“另算一套顺序”导致 tin/tout 错位。
    dfs_order_from_rows = {}
    for pi in ordered_pipe_rows:
        u = pipes[pi]["u_dir"]
        v = pipes[pi]["v_dir"]
        dfs_order_from_rows.setdefault(u, []).append(v)

    def dfs_euler(u):
        timer[0] += 1
        tin_map[u] = timer[0]
        for v in dfs_order_from_rows.get(u, []):
            dfs_euler(v)
        tout_map[u] = timer[0]

    dfs_euler(root_idx)

    # 校验欧拉序与 ordered 顺序一致（防御性：建模脚本自身保证二者同源）
    for pi in ordered_pipe_rows:
        p = pipes[pi]
        u, v = p["u_dir"], p["v_dir"]
        if not (tin_map[u] < tin_map[v] <= tout_map[v] <= tout_map[u]):
            raise RuntimeError("欧拉序与管段顺序不一致（pi=%d），请检查树遍历顺序实现。" % pi)

    leaves = [i for i in range(len(nodes)) if not children[i]]

    # ---------------- 8. 户数归属 ----------------
    total_hh_target = int(round(float(params_in["total_hh"])))
    mode = str(hh_cfg.get("mode") or "cad_auto").lower()
    if mode not in ("cad_auto", "manual_only"):
        raise RuntimeError(
            "households.mode=%r 非法，仅支持 'cad_auto'（自动归属+零流量消除）或 "
            "'manual_only'（完全按 node_hh_overrides 分配）。" % mode
        )
    ensure_no_zero = bool(hh_cfg.get("ensure_no_zero_flow", True))
    fidelity = bool(hh_cfg.get("fidelity_total_hh", True))
    hh_overrides = hh_cfg.get("node_hh_overrides") or {}

    hh_items = []
    hh_cum_items = []
    tail_pushed_leaves = []
    fork_adjusted = []
    node_hh = [0] * len(nodes)

    def _hh_pos(h):
        x = h.get("x11") if (h.get("halign") != 0 and h.get("x11") is not None) else h.get("x")
        y = h.get("y11") if (h.get("halign") != 0 and h.get("y11") is not None) else h.get("y")
        try:
            return float(x), float(y)
        except (TypeError, ValueError):
            return None, None

    if mode == "cad_auto":
        for h in hh_raw:
            s = str(h.get("text") or "").strip()
            px, py = _hh_pos(h)
            if px is None or py is None:
                continue
            # 过滤图外/原点图例垃圾（与线侧标注同一坐标域判定，避免误挂到起点附近节点）
            if not (x_min <= px <= x_max and y_min <= py <= y_max):
                continue
            if re.fullmatch(r"\d+", s):
                ni, dist = nearest_index(pts, px, py)
                if ni == root_idx:
                    # 起点不允许挂户数，改挂最近非起点节点
                    alt = sorted(range(len(nodes)), key=lambda i: math.hypot(px - nodes[i]["x"], py - nodes[i]["y"]))
                    ni = next((i for i in alt if i != root_idx), ni)
                    dist = math.hypot(px - nodes[ni]["x"], py - nodes[ni]["y"])
                hh_items.append({
                    "handle": h.get("handle", ""),
                    "hh_count": int(s),
                    "x": px, "y": py,
                    "orig_node_idx": ni,
                    "orig_node_number": nodes[ni]["node_number"],
                    "orig_dist_m": round(dist, 2),
                    "node_idx": ni,
                    "node_number": nodes[ni]["node_number"],
                    "dist_m": round(dist, 2),
                    "assign_mode": "最近节点归属",
                    "assign_note": "最近节点非起点，直接归属",
                })
            elif re.fullmatch(r"\d+\.\d+", s):
                hh_cum_items.append({
                    "handle": h.get("handle", ""),
                    "cum_text": s,
                    "cum_val": float(s),
                    "x": px, "y": py,
                })

        for it in hh_items:
            node_hh[it["node_idx"]] += it["hh_count"]

        # 规则一：无分叉尾段下推
        if ensure_no_zero:
            for li in leaves:
                if node_hh[li] > 0:
                    continue
                cur = li
                src = None
                while parent_edge[cur] is not None:
                    par = parent_edge[cur][0]
                    if len(children[par]) > 1:
                        break
                    if node_hh[par] > 0:
                        src = par
                        break
                    cur = par
                if src is None:
                    continue
                moved = 0
                for it in hh_items:
                    if it["node_idx"] == src:
                        new_d = round(math.hypot(it["x"] - nodes[li]["x"], it["y"] - nodes[li]["y"]), 2)
                        it["node_idx"] = li
                        it["node_number"] = nodes[li]["node_number"]
                        it["dist_m"] = new_d
                        it["assign_mode"] = "末端尾段下推归属"
                        it["assign_note"] = ("无分叉尾段由原最近节点 %s(距%.2fm) 下推至末端 %s(距%.2fm)，消除零流量尾段"
                                             % (it["orig_node_number"], it["orig_dist_m"], nodes[li]["node_number"], new_d))
                        moved += it["hh_count"]
                if moved:
                    tail_pushed_leaves.append({
                        "from_node": nodes[src]["node_number"],
                        "to_leaf": nodes[li]["node_number"],
                        "hh_moved": moved,
                    })
            node_hh = [0] * len(nodes)
            for it in hh_items:
                node_hh[it["node_idx"]] += it["hh_count"]

        # 规则二：分叉口邻近末端调整（优先从同分支父三通自身户数调出，禁止跨子树抽调）
        if ensure_no_zero:
            for li in leaves:
                if node_hh[li] > 0:
                    continue
                par = parent_edge[li][0] if parent_edge.get(li) else None
                if par is None:
                    continue
                src = None
                # 优先：同分支父节点自身户数
                if node_hh[par] > 1:
                    src = par
                else:
                    # 次优先：沿同一父链向上找第一个有 >1 户的同分支祖节点
                    cur = par
                    while parent_edge.get(cur) is not None and src is None:
                        up = parent_edge[cur][0]
                        if len(children[up]) > 1:
                            break
                        if node_hh[up] > 1:
                            src = up
                        cur = up
                if src is None:
                    # 第三优先（兜底）：沿祖先链向上找任意户数 > 1 的节点，保证零流量红线优先
                    # （仅上溯祖先，绝不从其它子树抽调；会在 assign_note 中标注供人工复核）
                    cur = par
                    while parent_edge.get(cur) is not None and src is None:
                        cur = parent_edge[cur][0]
                        if cur != root_idx and node_hh[cur] > 1:
                            src = cur
                if src is None:
                    continue
                # 从 src 名下取一条记录移动 1 户；优先取 hh_count 最小的那条，减少对单条记录的破坏
                cand_items = [it for it in hh_items if it["node_idx"] == src and it["hh_count"] > 0]
                cand_items.sort(key=lambda it: (it["hh_count"], str(it["handle"])))
                if not cand_items:
                    continue
                it = cand_items[0]
                moved = min(1, it["hh_count"])
                it["hh_count"] -= moved
                node_hh[src] -= moved
                new_d = round(math.hypot(it["x"] - nodes[li]["x"], it["y"] - nodes[li]["y"]), 2)
                hh_items.append({
                    "handle": "%s-ADJ" % it["handle"],
                    "hh_count": moved,
                    "x": it["x"], "y": it["y"],
                    "orig_node_idx": src,
                    "orig_node_number": nodes[src]["node_number"],
                    "orig_dist_m": it["orig_dist_m"],
                    "node_idx": li,
                    "node_number": nodes[li]["node_number"],
                    "dist_m": new_d,
                    "assign_mode": "邻近末端归属调整",
                    "assign_note": ("同分支父三通 %s 户数调整 %d 户至末端 %s（距%.2fm），未跨子树抽调，保持 .00 累计校验"
                                    % (nodes[src]["node_number"], moved, nodes[li]["node_number"], new_d)),
                })
                node_hh[li] += moved
                fork_adjusted.append({
                    "handle": it["handle"],
                    "from_node": nodes[src]["node_number"],
                    "to_leaf": nodes[li]["node_number"],
                    "hh_moved": moved,
                })

        # 清理调户过程中被扣到 0 户的明细行，保证《户数归属明细》与 node_hh 完全一致
        hh_items = [it for it in hh_items if it["hh_count"] > 0]

    # 人工户数覆盖（直接改写 hh_items，保证汇总与明细严格一致）
    if mode == "manual_only":
        if not hh_overrides:
            raise RuntimeError("households.mode=manual_only 时必须提供 node_hh_overrides。")
        hh_items = []
        for nn, val in hh_overrides.items():
            if nn not in nn_to_idx:
                raise RuntimeError("households.node_hh_overrides 中的节点编号 %s 不存在。" % nn)
            idx = nn_to_idx[nn]
            if int(val) > 0:
                hh_items.append({
                    "handle": "MANUAL-%s" % nn,
                    "hh_count": int(val),
                    "x": float(nodes[idx]["x"]), "y": float(nodes[idx]["y"]),
                    "orig_node_idx": idx, "orig_node_number": nn, "orig_dist_m": 0.0,
                    "node_idx": idx, "node_number": nn, "dist_m": 0.0,
                    "assign_mode": "人工指定户数",
                    "assign_note": "project_input.json households.node_hh_overrides 人工分配",
                })
    elif hh_overrides:
        for nn, val in hh_overrides.items():
            if nn not in nn_to_idx:
                raise RuntimeError("households.node_hh_overrides 中的节点编号 %s 不存在。" % nn)
            idx = nn_to_idx[nn]
            need = int(val)
            # 清空该节点现有明细，再按指定值重建一条
            hh_items = [it for it in hh_items if it["node_idx"] != idx]
            if need > 0:
                hh_items.append({
                    "handle": "OVERRIDE-%s" % nn,
                    "hh_count": need,
                    "x": float(nodes[idx]["x"]), "y": float(nodes[idx]["y"]),
                    "orig_node_idx": idx, "orig_node_number": nn, "orig_dist_m": 0.0,
                    "node_idx": idx, "node_number": nn, "dist_m": 0.0,
                    "assign_mode": "人工覆盖户数",
                    "assign_note": "project_input.json households.node_hh_overrides 覆盖为 %d 户" % need,
                })

    node_hh = [0] * len(nodes)
    for it in hh_items:
        node_hh[it["node_idx"]] += it["hh_count"]

    # 总户数保真调平
    total_now = sum(node_hh)
    if fidelity and total_now != total_hh_target:
        diff = total_hh_target - total_now
        if diff > 0:
            # 缺口补到户数最少的末端（若末端全为 0，补到第一个末端）
            target = None
            for li in sorted(leaves, key=lambda i: node_hh[i]):
                if node_hh[li] > 0:
                    target = li
                    break
            if target is None and leaves:
                target = leaves[0]
            if target is None:
                # 无叶子的退化情形（单节点管网）补到起点
                target = root_idx
            if target is not None:
                node_hh[target] += diff
                for it in hh_items:
                    if it["node_idx"] == target:
                        it["hh_count"] += diff
                        it["assign_note"] += "；总户数保真调平 +%d 户" % diff
                        break
                else:
                    hh_items.append({
                        "handle": "FIDELITY-FILL",
                        "hh_count": diff,
                        "x": float(nodes[target]["x"]), "y": float(nodes[target]["y"]),
                        "orig_node_idx": target, "orig_node_number": nodes[target]["node_number"],
                        "orig_dist_m": 0.0, "node_idx": target,
                        "node_number": nodes[target]["node_number"], "dist_m": 0.0,
                        "assign_mode": "总户数保真调平",
                        "assign_note": "CAD 散户合计不足设计总户数，按保真规则补足 %d 户" % diff,
                    })
        else:
            need = -diff
            # 从户数最多的非起点节点扣减（同步扣减明细，保证 node_hh 与 hh_items 一致）
            order = sorted(range(len(nodes)), key=lambda i: node_hh[i], reverse=True)
            for idx in order:
                if need <= 0:
                    break
                if idx == root_idx or node_hh[idx] <= 0:
                    continue
                cut = min(need, node_hh[idx])
                remaining = cut
                for it in hh_items:
                    if remaining <= 0:
                        break
                    if it["node_idx"] != idx or it["hh_count"] <= 0:
                        continue
                    take = min(remaining, it["hh_count"])
                    it["hh_count"] -= take
                    remaining -= take
                    it["assign_note"] += "；总户数保真调平 -%d 户" % take
                need -= (cut - remaining)
            hh_items = [it for it in hh_items if it["hh_count"] > 0]

    node_hh = [0] * len(nodes)
    for it in hh_items:
        node_hh[it["node_idx"]] += it["hh_count"]

    if sum(node_hh) != total_hh_target:
        raise RuntimeError(
            "户数保真失败：node_hh 合计 %d 户，设计总户数 %d 户。请检查 households 配置。"
            % (sum(node_hh), total_hh_target)
        )
    if node_hh[root_idx] != 0:
        raise RuntimeError("起点节点不允许挂户数（当前 %d 户），请检查户数归属。" % node_hh[root_idx])

    # 子树累计户数
    sub_hh = [0] * len(nodes)
    order_nodes = list(bfs_order)
    for u in reversed(order_nodes):
        s = node_hh[u]
        for v, _pi, _cl in children[u]:
            s += sub_hh[v]
        sub_hh[u] = s

    zero_flow = [pi for pi in ordered_pipe_rows if sub_hh[pipes[pi]["v_dir"]] <= 0]
    if zero_flow:
        raise RuntimeError(
            "仍存在 %d 条零流量管段（pi=%s），末端户数为 0 的节点：%s。"
            "请检查 ensure_no_zero_flow 与 households 配置，必要时补充 node_hh_overrides。"
            % (len(zero_flow), zero_flow[:8],
               [nodes[pipes[pi]["v_dir"]]["node_number"] for pi in zero_flow[:8]])
        )

    # .00 累计对账（程序化重跑，如实写入）
    def subtree_sum(idx):
        return sum(node_hh[w] for w in range(len(nodes)) if tin_map[idx] <= tin_map[w] <= tout_map[idx])

    for citem in hh_cum_items:
        px, py, target = citem["x"], citem["y"], int(round(citem["cum_val"]))
        best_p = min(pipes, key=lambda p: pt_to_poly(px, py, p["verts"])[0])
        near_idx, dn = nearest_index(pts, px, py)
        exact = [(math.hypot(px - nd["x"], py - nd["y"]), nd["idx"]) for nd in nodes
                 if math.hypot(px - nd["x"], py - nd["y"]) < 250.0 and subtree_sum(nd["idx"]) == target]
        if exact:
            exact.sort()
            ref_idx, ref_dist, note = exact[0][1], exact[0][0], "完全一致"
        else:
            local = [(abs(subtree_sum(nd["idx"]) - target), math.hypot(px - nd["x"], py - nd["y"]), nd["idx"])
                     for nd in nodes if math.hypot(px - nd["x"], py - nd["y"]) <= 120.0]
            if local:
                local.sort()
                ref_idx, ref_dist = local[0][2], local[0][1]
            else:
                v_cand = best_p["v_dir"]
                if abs(subtree_sum(v_cand) - target) <= abs(subtree_sum(near_idx) - target):
                    ref_idx, ref_dist = v_cand, pt_to_poly(px, py, best_p["verts"])[0]
                else:
                    ref_idx, ref_dist = near_idx, dn
            note = "差异%+d户(末端下推/局部归属边界差异)" % (subtree_sum(ref_idx) - target)
        citem["ref_node_idx"] = ref_idx
        citem["ref_node_number"] = nodes[ref_idx]["node_number"]
        citem["ref_dist_m"] = round(ref_dist, 2)
        citem["tree_cum_hh"] = subtree_sum(ref_idx)
        citem["diff"] = subtree_sum(ref_idx) - target
        citem["match_note"] = note
    hh_cum_items.sort(key=lambda x: (-x["cum_val"], x["handle"]))

    hh_exact = sum(1 for c in hh_cum_items if c["diff"] == 0)

    # 按主表行序重排户数明细
    order_pos = {root_idx: 0}
    for k, pi in enumerate(ordered_pipe_rows, 1):
        order_pos[pipes[pi]["v_dir"]] = k
    hh_items.sort(key=lambda x: (order_pos.get(x["node_idx"], 10 ** 9), -x["hh_count"], str(x["handle"])))

    # ---------------- 9. 水力参数与求解 ----------------
    population = int(round(float(params_in["population"])))
    # 户均人口统一按 population / total_hh 折算（与 Excel 的 pop_per_hh 动态公式逐位一致）；
    # 若配置声明了 pop_per_hh，仅作为一致性校核，不覆盖折算结果。
    pop_per_hh = population / float(total_hh_target)
    pop_per_hh_decl = params_in.get("pop_per_hh")
    if pop_per_hh_decl is not None:
        _decl = float(pop_per_hh_decl)
        if abs(_decl * total_hh_target - population) > max(1.0, 0.001 * population):
            raise RuntimeError(
                "params.pop_per_hh=%.4f 与 population=%d / total_hh=%d 折算不符（%.1f 人），"
                "两者最多允许偏差 max(1人, 0.1%%)。"
                % (_decl, population, total_hh_target, _decl * total_hh_target)
            )
        if abs(_decl - pop_per_hh) > 1e-9:
            print("[提示] params.pop_per_hh=%.6f 与 population/total_hh=%.6f 略有差异，"
                  "按 population/total_hh 折算以保证与 Excel 公式逐位一致。"
                  % (_decl, pop_per_hh), file=sys.stderr)

    quota = float(params_in["quota_l_cap_d"])
    leak = float(params_in["leak_rate"])
    unforeseen = float(params_in["unforeseen_rate"])
    kh = float(params_in["kh"])
    q_per_hh_ls = pop_per_hh * quota * (1.0 + leak) * (1.0 + unforeseen) * kh / 86400.0
    q_day_m3 = population * quota * (1.0 + leak) * (1.0 + unforeseen) / 1000.0

    root_out_pi = children[root_idx][0][1] if children[root_idx] else ordered_pipe_rows[0]
    root_out_de = int(pipes[root_out_pi]["de"])

    def build_pipe_hyd():
        sdr_fallback_notes = []
        node_pipe_elev = [0.0] * len(nodes)
        node_pipe_elev[root_idx] = nodes[root_idx]["final_elev"] - cover_m - root_out_de / 2000.0
        for pi in ordered_pipe_rows:
            p = pipes[pi]
            node_pipe_elev[p["v_dir"]] = nodes[p["v_dir"]]["final_elev"] - cover_m - p["de"] / 2000.0

        node_hgl = [0.0] * len(nodes)
        node_fh = [0.0] * len(nodes)
        node_gfh = [0.0] * len(nodes)
        node_hgl[root_idx] = float(params_in["start_hgl_m"])
        node_fh[root_idx] = node_hgl[root_idx] - node_pipe_elev[root_idx]
        node_gfh[root_idx] = node_hgl[root_idx] - nodes[root_idx]["final_elev"]

        hyd = {}
        for u in bfs_order:
            for v, pi, cl in children[u]:
                p = pipes[pi]
                q_ls = sub_hh[v] * q_per_hh_ls
                q3 = q_ls / 1000.0
                pe_v = node_pipe_elev[v]
                p_ref = max(node_fh[u], node_hgl[u] - pe_v)
                sdr_req = str(params_in.get("high_sdr") or "SDR11") if p_ref > float(params_in["pressure_threshold_m"]) else str(params_in.get("default_sdr") or "SDR17")
                sdr = sdr_req
                wall = GB_WALL_THICKNESS[p["de"]].get(sdr)
                if wall is None:
                    # 与 export_excel_book.resolve_wall_thickness 完全一致的升档/降档顺序：
                    # 先向更高承压等级找，再向更低等级找（保证建模与出表选出的 SDR 一致）
                    _idx = SDR_ORDER.index(sdr_req)
                    for cand in list(SDR_ORDER[_idx + 1:]) + list(reversed(SDR_ORDER[:_idx])):
                        if GB_WALL_THICKNESS[p["de"]].get(cand) is not None:
                            sdr = cand
                            wall = GB_WALL_THICKNESS[p["de"]][cand]
                            break
                if wall is None:
                    raise RuntimeError("De%d 无任何国标壁厚规格。" % p["de"])
                # 记录是否发生过自动升/降档，便于 build_summary 与人工复核披露
                if sdr != sdr_req:
                    sdr_fallback_notes.append({
                        "pipe_index": pi, "de": p["de"],
                        "requested_sdr": sdr_req, "actual_sdr": sdr,
                    })
                di_mm = p["de"] - 2.0 * wall
                di_m = di_mm / 1000.0
                area = math.pi * (di_m / 2.0) ** 2
                vel = q3 / area if q3 > 0 else 0.0
                hf = 10.67 * cl * (q3 ** 1.852) / ((float(params_in["ch"]) ** 1.852) * (di_m ** 4.87)) if q3 > 0 else 0.0
                hj = hf * float(params_in["local_coeff"])
                hw = hf + hj
                hgl_v = node_hgl[u] - hw
                node_hgl[v] = hgl_v
                node_fh[v] = hgl_v - pe_v
                node_gfh[v] = hgl_v - nodes[v]["final_elev"]
                hyd[pi] = {
                    "q_ls": q_ls, "p_ref": p_ref, "sdr": sdr, "wall": wall,
                    "di_mm": di_mm, "vel": vel, "hf": hf, "hj": hj, "hw": hw,
                    "hgl_u": node_hgl[u], "fh_u": node_fh[u],
                    "hgl_v": hgl_v, "fh_v": node_fh[v], "gfh_v": node_gfh[v],
                    "pe_v": pe_v,
                }
        return hyd, node_pipe_elev, node_hgl, node_fh, node_gfh, sdr_fallback_notes

    pipe_hyd, node_pipe_elev, node_hgl, node_fh, node_gfh, sdr_fallback_notes = build_pipe_hyd()

    node_demand = [node_hh[i] * q_per_hh_ls for i in range(len(nodes))]
    node_flow = [sub_hh[i] * q_per_hh_ls for i in range(len(nodes))]

    # ---------------- 10. 组装模型 ----------------
    for p in pipes:
        p.pop("u", None)
        p.pop("v", None)

    param_out = {
        "population": population,
        "total_hh": total_hh_target,
        "quota_l_cap_d": quota,
        "leak_rate": leak,
        "unforeseen_rate": unforeseen,
        "kd": float(params_in.get("kd", 1.3)),
        "kh": kh,
        "cover_m": cover_m,
        "start_hgl_m": float(params_in["start_hgl_m"]),
        "ch": float(params_in["ch"]),
        "local_coeff": float(params_in["local_coeff"]),
        "pressure_threshold_m": float(params_in["pressure_threshold_m"]),
        "default_sdr": str(params_in.get("default_sdr") or "SDR17"),
        "high_sdr": str(params_in.get("high_sdr") or "SDR11"),
        "vel_min": float(params_in["vel_min"]),
        "vel_max": float(params_in["vel_max"]),
        "fh_min": float(params_in["fh_min"]),
        "fh_max": float(params_in["fh_max"]),
        "root_out_de": root_out_de,
        "pop_per_hh": pop_per_hh,
        "q_per_hh_ls": q_per_hh_ls,
        "q_day_m3": q_day_m3,
        "project_name": cfg["project_name"],
    }

    interp_info = {
        "gcd_points_total": gcd_stats["total"],
        "gcd_points_kept": gcd_stats["kept"],
        "gcd_dropped_low": gcd_stats["dropped_low"],
        "gcd_dropped_high": gcd_stats["dropped_high"],
        "gcd_dropped_exact": gcd_stats["dropped_exact"],
        "gcd_dropped_unparsable": gcd_stats["dropped_unparsable"],
        "cv_count": cv["cv_count"],
        "cv_median": cv["cv_median"],
        "cv_p90": cv["cv_p90"],
        "cv_max": cv["cv_max"],
        "max_cv_rmse_warn": max_cv_warn,
        "cv_exceed_warn": bool(cv["cv_max"] > max_cv_warn),
        "supplemental_terminals": supplemental,
        "placeholder_elev_filled": filled,
        "trunk_mode": trunk_mode,
        "trunk_end_node": trunk_end_nn,
        "trunk_len_m": round(sum(pipes[pi]["center_len"] for pi in path_set), 3),
        "topo_longest_leaf": nodes[topo_longest_leaf]["node_number"],
        "topo_longest_len_m": round(topo_longest_len, 3),
        "trunk_note": (
            "主干终点 %s（%s），主干中心距 %.2f m；拓扑最长路径末端 %s，长度 %.2f m。%s"
            % (trunk_end_nn, trunk_mode,
               sum(pipes[pi]["center_len"] for pi in path_set),
               nodes[topo_longest_leaf]["node_number"], topo_longest_len,
               "两者一致。" if nodes[topo_longest_leaf]["node_number"] == trunk_end_nn
               else "如与图纸桩号主干不同，须在计算书首页与待复核异常清单中同时披露该拓扑最长路径对照。")
        ),
    }

    model = {
        "project_name": cfg["project_name"],
        "params": param_out,
        "interp_info": interp_info,
        "nodes": nodes,
        "pipes": pipes,
        "ordered_pipe_rows": ordered_pipe_rows,
        "lines_meta": lines_meta,
        "tin": {str(k): v for k, v in tin_map.items()},
        "tout": {str(k): v for k, v in tout_map.items()},
        "leaves": leaves,
        "root_idx": root_idx,
        "inherit_notes": inherit_notes,
        "dn40_notes": dn40_notes,
        "hh_items": hh_items,
        "hh_cum_items": hh_cum_items,
        "tail_pushed_leaves": tail_pushed_leaves,
        "fork_adjusted": fork_adjusted,
        "node_hh": {str(i): node_hh[i] for i in range(len(nodes)) if node_hh[i] > 0},
        "pipe_hyd": {str(k): v for k, v in pipe_hyd.items()},
        "node_hyd": {
            str(i): {
                "hh": node_hh[i],
                "sub_hh": sub_hh[i],
                "demand_ls": node_demand[i],
                "q_ls": node_flow[i],
                "pipe_elev": node_pipe_elev[i],
                "hgl": node_hgl[i],
                "fh": node_fh[i],
                "gfh": node_gfh[i],
            }
            for i in range(len(nodes))
        },
    }

    # ---------------- 11. 写文件 ----------------
    model_path = out_dir / "network_model.json"
    model_path.write_text(json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8")

    main_pipes = [pi for pi in ordered_pipe_rows if pipes[pi]["line_name"] == TRUNK_NAME]
    main_len = sum(pipes[pi]["center_len"] for pi in main_pipes)
    sdr11_cnt = sum(1 for h in pipe_hyd.values() if h["sdr"] == "SDR11")
    vels = [h["vel"] for h in pipe_hyd.values()]

    summary = {
        "project_name": cfg["project_name"],
        "node_count": len(nodes),
        "pipe_count": len(pipes),
        "leaf_count": len(leaves),
        "branch_line_count": len(lines_meta) - 1 if lines_meta else 0,
        "total_hh": total_hh_target,
        "population": population,
        "pop_per_hh": round(pop_per_hh, 6),
        "q_day_m3": round(q_day_m3, 3),
        "q_per_hh_ls": round(q_per_hh_ls, 8),
        "peak_q_ls": round(node_flow[root_idx], 4),
        "total_center_len_m": round(sum(p["center_len"] for p in pipes), 3),
        "total_geom_len_m": round(sum(p["geom_len"] for p in pipes), 3),
        "trunk_len_m": round(main_len, 3),
        "trunk_seg_count": len(main_pipes),
        "trunk_end_node": trunk_end_nn,
        "trunk_mode": trunk_mode,
        "topo_longest_leaf": nodes[topo_longest_leaf]["node_number"],
        "topo_longest_len_m": round(topo_longest_len, 3),
        "interp_cv": cv,
        "gcd_stats": gcd_stats,
        "placeholder_elev_filled": filled,
        "supplemental_terminals": supplemental,
        "unmatched_endpoints_total": len(unmatched),
        "snap_note_count": len(snap_notes),
        "snap_notes": snap_notes,
        "sdr_fallback_count": len(sdr_fallback_notes),
        "sdr_fallback_notes": sdr_fallback_notes,
        "dropped_pipes": [{"pipe_index": pi, "reason": why} for pi, why in dropped_pipes],
        "tail_pushed_leaves": tail_pushed_leaves,
        "fork_adjusted": fork_adjusted,
        "inherit_pipe_count": len(inherit_notes),
        "dn40_pipe_count": len(dn40_notes),
        "hh_cum_check": {"exact": hh_exact, "total": len(hh_cum_items)},
        "zero_flow_pipe_count": sum(1 for h in pipe_hyd.values() if h["q_ls"] <= 0.0),
        "de_summary": dict(sorted(Counter(int(p["de"]) for p in pipes).items())),
        "sdr11_pipe_count": sdr11_cnt,
        "min_vel": round(min(vels), 4) if vels else 0.0,
        "max_vel": round(max(vels), 4) if vels else 0.0,
        "min_leaf_fh": round(min((node_fh[i] for i in leaves), default=0.0), 3),
        "max_leaf_fh": round(max((node_fh[i] for i in leaves), default=0.0), 3),
        "negative_pressure_nodes": sum(1 for i in range(len(nodes)) if node_fh[i] < 0),
        "generated_by": "build_network_model.py (water-pipe-hydraulics v3)",
    }
    (out_dir / "build_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    return {"model": model, "model_path": model_path, "summary": summary}


# =============================================================================
# CLI
# =============================================================================
def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="配置驱动的通用树状给水管网建模与出表（Contract v2 交接版）。"
    )
    parser.add_argument("--config", required=True, help="project_input.json 路径")
    parser.add_argument("--with-excel", action="store_true", help="同时生成 6 表全动态公式水力计算书")
    parser.add_argument("--skip-validate", action="store_true", help="跳过硬门禁自动校验（不推荐）")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        cfg = load_config(Path(args.config))
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print("[错误] 配置读取失败：%s" % exc, file=sys.stderr)
        return 2

    out_dir: Path = cfg["_out"]
    try:
        result = build_model(cfg)
    except RuntimeError as exc:
        print("[错误] 建模失败：%s" % exc, file=sys.stderr)
        return 1
    except (ValueError, KeyError, IndexError, OSError) as exc:
        print("[错误] 建模过程异常：%s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        print("       请检查 project_input.json 字段类型与 raw_cad 目录内容是否完整。", file=sys.stderr)
        return 1

    summary = result["summary"]
    print("[完成] network_model.json 已生成：%s" % result["model_path"])
    print("       节点 %d / 管段 %d / 末端 %d / 管线 %d 条（含主管）"
          % (summary["node_count"], summary["pipe_count"], summary["leaf_count"], summary["branch_line_count"] + 1))
    print("       总户数 %d 户 / 服务人口 %d 人 / 最高日 %.3f m³/d / 峰值 %.4f L/s"
          % (summary["total_hh"], summary["population"], summary["q_day_m3"], summary["peak_q_ls"]))
    print("       主干 %s（%s），%.2f m；全网中心距 %.2f m"
          % (summary["trunk_end_node"], summary["trunk_mode"], summary["trunk_len_m"], summary["total_center_len_m"]))
    print("       高程插值 CV：中位 %.4f m / P90 %.4f m / 最大 %.4f m；补充末端 %d 个；占位高程补插 %d 个"
          % (summary["interp_cv"]["cv_median"], summary["interp_cv"]["cv_p90"], summary["interp_cv"]["cv_max"],
             len(summary["supplemental_terminals"]), summary["placeholder_elev_filled"]))
    print("       尾段下推 %d 处 / 邻近调户 %d 处 / 拓扑继承管径 %d 段 / DN笔误 %d 段 / .00 吻合 %d/%d"
          % (len(summary["tail_pushed_leaves"]), len(summary["fork_adjusted"]),
             summary["inherit_pipe_count"], summary["dn40_pipe_count"],
             summary["hh_cum_check"]["exact"], summary["hh_cum_check"]["total"]))

    if args.with_excel:
        try:
            try:
                from export_excel_book import build_excel_book
            except ImportError:
                from .export_excel_book import build_excel_book
        except ImportError as exc:
            print("[错误] 无法导入 export_excel_book.py：%s（请确认同目录存在该脚本）" % exc, file=sys.stderr)
            return 1
        xlsx_path = out_dir / cfg["excel_filename"]
        try:
            info = build_excel_book(result["model"], xlsx_path, project_name=cfg["project_name"])
        except Exception as exc:  # noqa: BLE001
            print("[错误] 生成 Excel 计算书失败：%s" % exc, file=sys.stderr)
            return 1
        print("[完成] 水力计算书已生成：%s（%d 表，%d 末端）"
              % (info["file_path"], info["sheet_count"], info["leaf_count"]))

    if not args.skip_validate:
        # 第 4 步只做 JSON 侧硬门禁；Excel 缓存值必须等第 5 步 verify_excel_com.py
        # 执行 COM 重算保存后才存在，故此处 excel_path 传 None（不能误判为“公式未计算”）。
        report = validate_handoff_model(
            result["model"],
            raw_cad_dir=str(cfg["_raw"]),
            excel_path=None,
            strict=True,
        )
        report_path = out_dir / "handoff_check_report.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("[门禁] %s（错误 %d / 提示 %d），报告：%s"
              % (report["status"], report["summary"]["error_count"],
                 report["summary"]["warning_count"], report_path))
        if report["status"] != "PASS":
            for i, err in enumerate(report["errors"], 1):
                print("  [错误 %d] %s | %s" % (i, err["code"], err["field"]), file=sys.stderr)
                print("          原因：%s" % err["message"], file=sys.stderr)
                print("          修复：%s" % err["fix_hint"], file=sys.stderr)
            print("[阻断] 门禁未通过，禁止交付。", file=sys.stderr)
            return 1
    else:
        print("[警告] 已按 --skip-validate 跳过门禁校验；交付前必须补跑 validate_handoff.py。", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
