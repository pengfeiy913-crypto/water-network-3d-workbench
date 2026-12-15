#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同源 6 表全动态 Excel 计算书生成器（内置独立 hydraulics_core 求解器）。

设计要点：
1. 与 3D 水力工作台 v1.2 `exporters/excel_rebuilder.py` 同源的 6 张工作表：
   参数设置与汇总 / 国标管径壁厚表 / 水力计算主表 / 末端水力校核表 /
   户数归属明细 / 待复核异常清单。
2. 本文件内含独立的精简水力求解器 `solve_hydraulics`（GB/T 13663.2-2018
   29 档 PE100 壁厚表 + 海曾-威廉公式 + 欧拉序流量汇总），不依赖任何外部
   目录或第三方工程包，可直接 `python export_excel_book.py --model ...` 运行。
3. 所有水力计算列、对照列与首页汇总指标一律写兼容型动态公式
   （仅 INDEX/MATCH、SUMIF/SUMIFS、IF/MAX/MIN/PI/COUNTA/COUNTIF/ISNUMBER）。
4. 首页“起点地面控制高程”公式引用主表首行；“最不利末端自由水头”精确引用
   《末端水力校核表》，严禁引用《水力计算主表》。
5. 蓝底人工可调列（人工指定SDR）留空或填纯文本，不写公式；计算完成后可
   由 verify_excel_com.py 执行 COM 全表重算并保存公式缓存。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

try:  # xlsxwriter 为运行期依赖，缺失时给出明确中文提示
    import xlsxwriter
    from xlsxwriter.utility import xl_col_to_name
except ImportError:  # pragma: no cover - 仅在缺依赖时触发
    xlsxwriter = None

    def xl_col_to_name(idx: int) -> str:
        name = ""
        n = int(idx) + 1
        while n > 0:
            n, rem = divmod(n - 1, 26)
            name = chr(65 + rem) + name
        return name


# =============================================================================
# 1. 国标 PE100 壁厚表（GB/T 13663.2-2018，与 3D 工作台 engine/hydraulics.py 完全一致）
# =============================================================================
GB_WALL_THICKNESS = {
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

SDR_ORDER = ("SDR26", "SDR21", "SDR17", "SDR13.6", "SDR11")
SDR_PN_MPA = {"SDR26": 0.6, "SDR21": 0.8, "SDR17": 1.0, "SDR13.6": 1.25, "SDR11": 1.6}


def resolve_wall_thickness(de: int, sdr_req: str):
    """按国标表查壁厚；目标 SDR 无规格时自动向更高承压等级适配。

    返回 (实际SDR, 壁厚mm, 适配提示或None)。
    """
    de = int(de)
    if de not in GB_WALL_THICKNESS:
        raise ValueError(
            "公称外径 De%d 不在国标 PE100 壁厚表（GB/T 13663.2-2018）29 档标准规格内。" % de
        )
    if sdr_req not in SDR_ORDER:
        raise ValueError("非法的 SDR 等级 %r，仅允许：%s" % (sdr_req, ", ".join(SDR_ORDER)))
    row = GB_WALL_THICKNESS[de]
    wall = row.get(sdr_req)
    if wall is not None:
        return sdr_req, float(wall), None
    idx = SDR_ORDER.index(sdr_req)
    candidates = list(SDR_ORDER[idx + 1:]) + list(reversed(SDR_ORDER[:idx]))
    for cand in candidates:
        if row.get(cand) is not None:
            return cand, float(row[cand]), "De%d 无 %s 国标规格，已自动适配为 %s" % (de, sdr_req, cand)
    raise ValueError("De%d 在国标壁厚表中无任何可用规格。" % de)


# =============================================================================
# 2. 独立水力求解器（hydraulics_core）
# =============================================================================
def _build_tree(model):
    nodes = model["nodes"]
    pipes = model["pipes"]
    ordered = [int(x) for x in model["ordered_pipe_rows"]]
    pipe_by_pi = {int(p["pi"]): p for p in pipes}
    children = defaultdict(list)
    parent_pi = {int(model["root_idx"]): None}
    for pi in ordered:
        p = pipe_by_pi[pi]
        u = int(p["u_dir"])
        v = int(p["v_dir"])
        children[u].append((v, pi, float(p["center_len"])))
        parent_pi[v] = pi
    return nodes, pipes, ordered, pipe_by_pi, children, parent_pi


def solve_hydraulics(model, condition="dynamic", start_hgl=None):
    """求解树状管网水力工况，返回 node_hyd / pipe_hyd / summary。

    condition="dynamic" 为最高日最高时动水压；"static" 为零流量静水压。
    """
    if condition not in ("dynamic", "static"):
        raise ValueError("condition 仅支持 'dynamic' 或 'static'")

    nodes, pipes, ordered, pipe_by_pi, children, parent_pi = _build_tree(model)
    params = model["params"]
    n_nodes = len(nodes)
    root = int(model["root_idx"])
    is_static = (condition == "static")

    node_hh = [0] * n_nodes
    for key, val in (model.get("node_hh") or {}).items():
        node_hh[int(key)] = int(val)

    bfs = [root]
    head = 0
    while head < len(bfs):
        u = bfs[head]
        head += 1
        for v, _pi, _cl in children[u]:
            bfs.append(v)

    sub = list(node_hh)
    for u in reversed(bfs):
        s = node_hh[u]
        for v, _pi, _cl in children[u]:
            s += sub[v]
        sub[u] = s

    population = float(params["population"])
    total_hh = float(params["total_hh"])
    quota = float(params["quota_l_cap_d"])
    leak = float(params["leak_rate"])
    unforeseen = float(params["unforeseen_rate"])
    kh = float(params["kh"])
    cover = float(params["cover_m"])
    ch = float(params["ch"])
    local_coeff = float(params["local_coeff"])
    p_thresh = float(params["pressure_threshold_m"])
    default_sdr = str(params.get("default_sdr") or "SDR17")
    high_sdr = str(params.get("high_sdr") or "SDR11")
    vel_min = float(params.get("vel_min", 0.3))
    vel_max = float(params.get("vel_max", 0.8))
    fh_min = float(params.get("fh_min", 16.0))
    fh_max = float(params.get("fh_max", 40.0))
    hgl0 = float(params["start_hgl_m"] if start_hgl is None else start_hgl)

    q_per_hh = params.get("q_per_hh_ls")
    if q_per_hh is None:
        pop_per_hh = params.get("pop_per_hh")
        if pop_per_hh is None:
            pop_per_hh = population / total_hh if total_hh else 0.0
        q_per_hh = float(pop_per_hh) * quota * (1.0 + leak) * (1.0 + unforeseen) * kh / 86400.0
    q_per_hh = float(q_per_hh)

    root_out_pi = children[root][0][1] if children[root] else None
    if root_out_pi is not None:
        root_out_de = int(pipe_by_pi[root_out_pi]["de"])
    else:
        root_out_de = int(params.get("root_out_de") or 125)

    node_pipe_elev = [0.0] * n_nodes
    node_pipe_elev[root] = float(nodes[root]["final_elev"]) - cover - root_out_de / 2000.0
    for pi in ordered:
        p = pipe_by_pi[pi]
        v = int(p["v_dir"])
        node_pipe_elev[v] = float(nodes[v]["final_elev"]) - cover - int(p["de"]) / 2000.0

    node_hyd = {}
    pipe_hyd = {}

    r_ge = float(nodes[root]["final_elev"])
    r_pe = node_pipe_elev[root]
    r_q = 0.0 if is_static else sub[root] * q_per_hh
    node_hyd[root] = {
        "idx": root,
        "node_number": nodes[root]["node_number"],
        "hh": node_hh[root],
        "sub_hh": sub[root],
        "demand_ls": 0.0 if is_static else node_hh[root] * q_per_hh,
        "q_ls": r_q,
        "ground_elev": r_ge,
        "pipe_elev": r_pe,
        "hgl": hgl0,
        "fh": hgl0 - r_pe,
        "gfh": hgl0 - r_ge,
        "is_leaf": (not children[root]),
        "status": "负压警告" if (hgl0 - r_pe) < 0.0 else "起点正常",
    }

    for u in bfs:
        nh_u = node_hyd[u]
        for v, pi, cl in children[u]:
            p = pipe_by_pi[pi]
            ge_v = float(nodes[v]["final_elev"])
            pe_v = node_pipe_elev[v]
            de = int(p["de"])
            q_ls = 0.0 if is_static else sub[v] * q_per_hh
            q3 = q_ls / 1000.0

            p_ref = max(nh_u["fh"], nh_u["hgl"] - pe_v)
            sdr_req = high_sdr if p_ref > p_thresh else default_sdr
            sdr, wall, _msg = resolve_wall_thickness(de, sdr_req)
            di_mm = de - 2.0 * wall
            di_m = di_mm / 1000.0
            area = math.pi * (di_m / 2.0) ** 2

            if q3 > 0.0:
                vel = q3 / area
                hf = 10.67 * cl * (q3 ** 1.852) / ((ch ** 1.852) * (di_m ** 4.87))
                hj = hf * local_coeff
                hw = hf + hj
            else:
                vel = 0.0
                hf = 0.0
                hj = 0.0
                hw = 0.0

            hgl_v = nh_u["hgl"] - hw
            fh_v = hgl_v - pe_v
            gfh_v = hgl_v - ge_v

            if q_ls <= 0.0:
                vel_status = "无流量"
            elif vel < vel_min:
                vel_status = "偏低(<%g)" % vel_min
            elif vel > vel_max:
                vel_status = "偏高(>%g)" % vel_max
            else:
                vel_status = "经济(%g~%g)" % (vel_min, vel_max)

            pn_head = SDR_PN_MPA[sdr] * 100.0
            if fh_v < 0.0:
                p_status = "负压警告"
            elif max(fh_v, nh_u["fh"]) > pn_head:
                p_status = "超公称压力"
            else:
                p_status = "正常"

            is_leaf = (not children[v])
            leaf_status = None
            if is_leaf:
                if fh_v < fh_min:
                    leaf_status = "水头不足(<%gm)" % fh_min
                elif fh_v > fh_max:
                    leaf_status = "水头偏高(>%gm)" % fh_max
                else:
                    leaf_status = "达标(%g~%gm)" % (fh_min, fh_max)

            node_hyd[v] = {
                "idx": v,
                "node_number": nodes[v]["node_number"],
                "hh": node_hh[v],
                "sub_hh": sub[v],
                "demand_ls": 0.0 if is_static else node_hh[v] * q_per_hh,
                "q_ls": q_ls,
                "ground_elev": ge_v,
                "pipe_elev": pe_v,
                "hgl": hgl_v,
                "fh": fh_v,
                "gfh": gfh_v,
                "is_leaf": is_leaf,
                "leaf_status": leaf_status,
                "status": p_status,
            }

            pipe_hyd[pi] = {
                "pi": pi,
                "handle": p.get("handle", ""),
                "u_dir": u,
                "v_dir": v,
                "line_name": p.get("line_name", ""),
                "center_len": cl,
                "de": de,
                "q_ls": q_ls,
                "p_ref": p_ref,
                "sdr": sdr,
                "pn_mpa": SDR_PN_MPA[sdr],
                "wall": wall,
                "di_mm": di_mm,
                "vel": vel,
                "vel_status": vel_status,
                "hf": hf,
                "hj": hj,
                "hw": hw,
                "hgl_u": nh_u["hgl"],
                "fh_u": nh_u["fh"],
                "hgl_v": hgl_v,
                "fh_v": fh_v,
                "gfh_v": gfh_v,
                "pe_v": pe_v,
                "status": p_status,
            }

    leaf_fh = [node_hyd[i]["fh"] for i in range(n_nodes) if node_hyd[i].get("is_leaf")]
    vels = [pipe_hyd[pi]["vel"] for pi in ordered]
    summary = {
        "condition": condition,
        "node_count": n_nodes,
        "pipe_count": len(ordered),
        "leaf_count": len(leaf_fh),
        "total_hh": int(sum(node_hh)),
        "q_per_hh_ls": q_per_hh,
        "q_day_m3": population * quota * (1.0 + leak) * (1.0 + unforeseen) / 1000.0,
        "peak_q_ls": node_hyd[root]["q_ls"],
        "min_fh": min(node_hyd[i]["fh"] for i in range(n_nodes)),
        "max_fh": max(node_hyd[i]["fh"] for i in range(n_nodes)),
        "leaf_min_fh": min(leaf_fh) if leaf_fh else 0.0,
        "leaf_max_fh": max(leaf_fh) if leaf_fh else 0.0,
        "negative_nodes": sum(1 for i in range(n_nodes) if node_hyd[i]["fh"] < 0.0),
        "underpressure_nodes": sum(1 for i in range(n_nodes) if node_hyd[i]["fh"] < fh_min),
        "sdr11_pipes": sum(1 for pi in ordered if pipe_hyd[pi]["sdr"] == "SDR11"),
        "vel_zero_pipes": sum(1 for pi in ordered if pipe_hyd[pi]["q_ls"] <= 0.0),
        "min_vel": min(vels) if vels else 0.0,
        "max_vel": max(vels) if vels else 0.0,
    }
    return {"node_hyd": node_hyd, "pipe_hyd": pipe_hyd, "summary": summary, "params": params}


# =============================================================================
# 3. 6 表 Excel 构建
# =============================================================================
def _txt(value):
    return "" if value is None else str(value)


def build_excel_book(model, out_path, project_name=None, start_hgl=None):
    """按 3D 工作台同源口径生成 6 表全动态公式计算书。"""
    if xlsxwriter is None:
        raise RuntimeError("缺少 xlsxwriter 依赖，请先执行：pip install xlsxwriter")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    nodes = model["nodes"]
    pipes = model["pipes"]
    params = model["params"]
    n_nodes = len(nodes)
    root = int(model["root_idx"])
    ordered_pis = [int(x) for x in model["ordered_pipe_rows"]]
    pipe_by_pi = {int(p["pi"]): p for p in pipes}
    leaves = set(int(x) for x in (model.get("leaves") or []))
    if not leaves:
        # 兜底：按出度为 0 推算叶子（与工作台 validate_and_normalize_model 口径一致）
        out_deg_tmp = {i: 0 for i in range(n_nodes)}
        for _p in pipes:
            try:
                out_deg_tmp[int(_p["u_dir"])] += 1
            except (KeyError, TypeError, ValueError):
                continue
        leaves = {i for i in range(n_nodes) if out_deg_tmp.get(i, 0) == 0 and i != root}
    tin = {int(k): int(v) for k, v in model["tin"].items()}
    tout = {int(k): int(v) for k, v in model["tout"].items()}
    lines_meta = model.get("lines_meta") or []
    hh_items = list(model.get("hh_items") or [])
    hh_cum_items = list(model.get("hh_cum_items") or [])
    inherit_notes = model.get("inherit_notes") or {}
    dn40_notes = model.get("dn40_notes") or {}
    interp_info = model.get("interp_info") or {}
    proj = _txt(project_name or model.get("project_name") or params.get("project_name") or "供水管网")

    hyd = solve_hydraulics(model, condition="dynamic", start_hgl=start_hgl)
    hyd_sta = solve_hydraulics(model, condition="static", start_hgl=start_hgl)
    pipe_hyd = hyd["pipe_hyd"]

    # 若模型未携带户数明细（手工模式），按 node_hh 合成，保证 SUMIF 可对齐
    if not hh_items:
        for key, val in (model.get("node_hh") or {}).items():
            cnt = int(val)
            if cnt <= 0:
                continue
            ni = int(key)
            hh_items.append({
                "handle": "HH-%d" % ni,
                "hh_count": cnt,
                "x": float(nodes[ni]["x"]),
                "y": float(nodes[ni]["y"]),
                "node_idx": ni,
                "node_number": nodes[ni]["node_number"],
                "dist_m": 0.0,
                "assign_mode": "人工指定户数",
                "assign_note": "project_input.json 中 node_hh_overrides 人工分配",
            })

    wb = xlsxwriter.Workbook(str(out_path))

    FONT = "微软雅黑"
    fmt_title = wb.add_format({"font_name": FONT, "font_size": 14, "bold": True, "align": "left", "valign": "vcenter", "font_color": "#1F4E78"})
    fmt_sec = wb.add_format({"font_name": FONT, "font_size": 11, "bold": True, "bg_color": "#D9E1F2", "border": 1, "align": "left", "valign": "vcenter"})
    fmt_hdr = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#2F5597", "font_color": "#FFFFFF", "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True})
    fmt_hdr2 = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#4472C4", "font_color": "#FFFFFF", "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True})
    fmt_txt = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "center", "valign": "vcenter"})
    fmt_txt_l = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "left", "valign": "vcenter"})
    fmt_int = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "right", "valign": "vcenter", "num_format": "#,##0"})
    fmt_f2 = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "right", "valign": "vcenter", "num_format": "0.00"})
    fmt_f3 = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "right", "valign": "vcenter", "num_format": "0.000"})
    fmt_f4 = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "right", "valign": "vcenter", "num_format": "0.0000"})
    fmt_f6 = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "right", "valign": "vcenter", "num_format": "0.000000"})
    fmt_input_int = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "bg_color": "#DDEBF7", "font_color": "#0000FF", "align": "right", "valign": "vcenter", "num_format": "#,##0"})
    fmt_input_f2 = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "bg_color": "#DDEBF7", "font_color": "#0000FF", "align": "right", "valign": "vcenter", "num_format": "0.00"})
    fmt_input_pct = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "bg_color": "#DDEBF7", "font_color": "#0000FF", "align": "right", "valign": "vcenter", "num_format": "0.0%"})
    fmt_input_txt = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "bg_color": "#DDEBF7", "font_color": "#0000FF", "align": "center", "valign": "vcenter"})
    fmt_warn = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "bg_color": "#FFF2CC", "align": "center", "valign": "vcenter"})
    fmt_adj = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "bg_color": "#E2EFDA", "font_color": "#375623", "bold": True, "align": "center", "valign": "vcenter"})
    fmt_adj_int = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "bg_color": "#E2EFDA", "font_color": "#375623", "bold": True, "align": "right", "valign": "vcenter", "num_format": "#,##0"})
    fmt_total = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#E9EDF4", "border": 1, "align": "right", "valign": "vcenter", "num_format": "#,##0"})
    fmt_total_txt = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#E9EDF4", "border": 1, "align": "center", "valign": "vcenter"})

    cf_red = wb.add_format({"bg_color": "#FFC7CE", "font_color": "#9C0006", "bold": True})
    cf_green = wb.add_format({"bg_color": "#C6EFCE", "font_color": "#006100", "bold": True})
    cf_orange = wb.add_format({"bg_color": "#FFEB9C", "font_color": "#9C6500", "bold": True})
    cf_gray = wb.add_format({"bg_color": "#EDEDED", "font_color": "#595959"})

    ws_param = wb.add_worksheet("参数设置与汇总")
    ws_gb = wb.add_worksheet("国标管径壁厚表")
    ws_main = wb.add_worksheet("水力计算主表")
    ws_leaf = wb.add_worksheet("末端水力校核表")
    ws_hh = wb.add_worksheet("户数归属明细")
    ws_anom = wb.add_worksheet("待复核异常清单")

    # ------------------------------------------------------------------
    # Sheet 2：国标管径壁厚表（B3:F3=PN，B4:F4=SDR，A5:A33=dn，B5:F33=壁厚）
    # ------------------------------------------------------------------
    ws_gb.write("A1", "国标 PE 给水管（PE100 级）公称外径与公称壁厚表（GB/T 13663.2-2018）", fmt_title)
    ws_gb.write("A2", "说明：壁厚单位 mm；单元格“—”表示国标该 SDR 系列无此规格；表内数据供水力计算主表 INDEX/MATCH 自动查表。", fmt_txt_l)
    ws_gb.write(2, 0, "公称压力 PN (MPa)", fmt_hdr2)
    ws_gb.write(3, 0, "公称外径 dn (mm)", fmt_hdr)
    for j, sdr in enumerate(SDR_ORDER, 1):
        ws_gb.write(2, j, SDR_PN_MPA[sdr], fmt_f2)
        ws_gb.write(3, j, sdr, fmt_hdr)
    gb_dns = sorted(GB_WALL_THICKNESS.keys())
    for i, dn in enumerate(gb_dns):
        r = 4 + i
        ws_gb.write(r, 0, dn, fmt_int)
        for j, sdr in enumerate(SDR_ORDER, 1):
            val = GB_WALL_THICKNESS[dn][sdr]
            if val is None:
                ws_gb.write(r, j, "—", fmt_txt)
            else:
                ws_gb.write(r, j, val, fmt_f2)
    ws_gb.set_column("A:A", 20)
    ws_gb.set_column("B:F", 15)
    ws_gb.freeze_panes(4, 1)

    # ------------------------------------------------------------------
    # 主表列定义
    # ------------------------------------------------------------------
    main_cols = [
        ("seq", "序号", 7), ("line_name", "所属管线", 10), ("parent_line", "分叉所属父管线", 13),
        ("fork_sta", "分叉处父管线桩号", 16), ("u_node", "起点节点编号", 14), ("v_node", "终点节点编号", 14),
        ("well_type", "终点节点类型", 13), ("topo_type", "拓扑类型", 11), ("tin", "欧拉序 tin", 10),
        ("tout", "欧拉序 tout", 10), ("start_sta", "起点桩号", 15), ("end_sta", "终点桩号", 15),
        ("geom_len", "多段线净长 (m)", 13), ("center_len", "节点中心距 L (m)", 14),
        ("label_len", "线侧标注 L (m)", 14), ("len_diff", "中心距-标注L差值 (m)", 17),
        ("elev", "终点地面高程 (m)", 14), ("elev_src", "高程来源", 17), ("de", "公称外径 De (mm)", 14),
        ("de_src", "管径来源", 20), ("pipe_elev", "终点管道中心高程 (m)", 17), ("hh", "节点户数 (户)", 12),
        ("q_node", "节点需水量 q (L/s)", 15), ("q_pipe", "管段流量 Q (L/s)", 15),
        ("hgl_u", "上游水压标高 (m)", 15), ("fh_u", "上游自由水头 (m)", 15), ("p_ref", "参考水头 (m)", 13),
        ("sdr_manual", "人工指定SDR", 13), ("sdr_calc", "选用SDR", 11), ("wall_e", "壁厚 e (mm)", 12),
        ("di_mm", "计算内径 di (mm)", 14), ("vel", "流速 v (m/s)", 12), ("vel_status", "流速判定", 14),
        ("hf", "沿程水损 hf (m)", 14), ("hj", "局部水损 hj (m)", 14), ("hw", "总水损 hw (m)", 14),
        ("hgl_v", "终点水压标高 (m)", 15), ("fh_v", "终点自由水头 (m)", 15), ("gfh_v", "相对地面自由水头 (m)", 17),
        ("hgl_sta", "静水压标高(m)", 15), ("fh_sta", "静自由水头(m)", 15),
        ("gauge_hf", "图纸hf(对照) (m)", 15), ("status", "水力状态校核", 14),
    ]
    MC = {name: xl_col_to_name(idx) for idx, (name, _t, _w) in enumerate(main_cols)}
    MCI = {name: idx for idx, (name, _t, _w) in enumerate(main_cols)}

    FIRST_ROW = 5
    LAST_ROW = FIRST_ROW + n_nodes - 1
    root_out_pi = ordered_pis[0]
    for pi in ordered_pis:
        if int(pipe_by_pi[pi]["u_dir"]) == root:
            root_out_pi = pi
            break
    root_out_row = FIRST_ROW + 1 + ordered_pis.index(root_out_pi)

    # 户数明细表行界
    HH_FIRST = 5
    HH_LAST = HH_FIRST + max(1, len(hh_items)) - 1
    CUM_HDR_ROW = HH_LAST + 4
    # 表二表头在 Excel 第 CUM_HDR_ROW 行，数据从下一行开始
    CUM_FIRST = CUM_HDR_ROW + 1
    CUM_LAST = CUM_FIRST + max(1, len(hh_cum_items)) - 1

    # 参数表定义
    param_defs = [
        ("root_node", "起点控制节点", _txt(nodes[root]["node_number"]), "txt", "全网树状拓扑唯一供水起点"),
        ("start_hgl", "起点控制水压标高", float(params["start_hgl_m"]), "input_f2", "m（蓝底可调，全网水压标高与自由水头实时联动）"),
        ("root_elev", "起点地面控制高程", None, "f3", "m（公式引用主表首行，严禁硬编码）"),
        ("root_pipe_elev", "起点管道中心高程", None, "f4", "m（= 地面高程 - 覆土 - 出流主管De/2000）"),
        ("root_fh", "起点管道中心自由水头", None, "f2", "m（= 起点出口水压标高 - 起点管道中心高程）"),
        ("cover_m", "管顶覆土厚度", float(params["cover_m"]), "input_f2", "m（管道中心高程 = 地面高程 - 覆土 - De/2000）"),
        ("ch", "海曾-威廉系数 Ch", float(params["ch"]), "input_f2", "PE100 管道默认 140（GB 50013-2018）"),
        ("local_coeff", "局部水头损失系数", float(params["local_coeff"]), "input_pct", "按沿程水头损失百分比计取（默认 10%）"),
        ("p_thresh", "SDR 自动切换压力阈值", float(params["pressure_threshold_m"]), "input_f2", "m（参考水头 > 此阈值自动切换高压等级）"),
        ("default_sdr", "默认承压等级", str(params.get("default_sdr") or "SDR17"), "input_txt", "1.0 MPa（参考水头 ≤ 阈值时采用）"),
        ("high_sdr", "超压切换等级", str(params.get("high_sdr") or "SDR11"), "input_txt", "1.6 MPa（参考水头 > 阈值时采用）"),
        ("population", "基准服务人口", float(params["population"]), "input_int", "人（与设计供水规模资料一致）"),
        ("base_total_hh", "基准折算总户数", int(params["total_hh"]), "input_int", "户（户均人口折算分母）"),
        ("total_hh", "当前归属总户数", None, "int", "户（公式汇总主表全部节点户数）"),
        ("pop_per_hh", "户均人口", None, "f4", "人/户（= 基准服务人口 / 基准折算总户数）"),
        ("eff_population", "当前折算服务人口", None, "f2", "人（= 户均人口 × 当前归属总户数）"),
        ("quota", "居民生活用水定额", float(params["quota_l_cap_d"]), "input_f2", "L/(人·d)"),
        ("leak_rate", "管网漏损率", float(params["leak_rate"]), "input_pct", "按居民生活需水量的百分比计"),
        ("unforeseen", "未预见用水率", float(params["unforeseen_rate"]), "input_pct", "按（居民需水+漏损）的百分比计"),
        ("q_day", "最高日供水规模", None, "f3", "m³/d（= 当前折算服务人口×定额×(1+漏损)×(1+未预见)/1000）"),
        ("q_avg_h", "最高日平均时供水量", None, "f3", "m³/h（= 最高日供水规模 / 24）"),
        ("kd", "日变化系数 Kd（参考说明）", float(params.get("kd", 1.3)), "input_f2", "仅作参数说明，已知最高日规模时严禁重复相乘"),
        ("kh", "时变化系数 Kh", float(params["kh"]), "input_f2", "最高日最高时变化系数（默认 2.0）"),
        ("q_per_hh_ls", "单户最高日最高时设计流量", None, "f6", "L/(s·户)（= 户均人口×定额×(1+漏损)×(1+未预见)×Kh / 86400）"),
        ("vel_min", "经济流速下限", float(params.get("vel_min", 0.3)), "input_f2", "m/s（< 下限判为偏低）"),
        ("vel_max", "经济流速上限", float(params.get("vel_max", 0.8)), "input_f2", "m/s（> 上限判为偏高）"),
        ("fh_min", "末端达标水头下限", float(params.get("fh_min", 16.0)), "input_f2", "m（< 下限标红）"),
        ("fh_max", "末端达标水头上限", float(params.get("fh_max", 40.0)), "input_f2", "m（> 上限标橙）"),
    ]
    PR = {key: 5 + i for i, (key, _a, _b, _c, _d) in enumerate(param_defs)}

    # ------------------------------------------------------------------
    # Sheet 3：水力计算主表
    # ------------------------------------------------------------------
    ws_main.write("A1", "%s供水管网水力计算主表（6 表全动态公式版）" % proj, fmt_title)
    ws_main.write("A2", "说明：全表零硬编码公式联动；浅蓝底为人工可调输入项；水力计算列与对照列一律为动态海曾-威廉公式，零循环引用。", fmt_txt_l)
    ws_main.set_row(3, 30)
    for idx, (_name, title, width) in enumerate(main_cols):
        ws_main.write(3, idx, title, fmt_hdr)
        ws_main.set_column(idx, idx, width)

    def _w(row_idx, key, value, fmt):
        ws_main.write(row_idx, MCI[key], value, fmt)

    def _wf(row_idx, key, formula, fmt):
        ws_main.write_formula(row_idx, MCI[key], formula, fmt)

    # 起点控制行（Excel 第 5 行）
    r0 = 4
    er = r0 + 1
    rn = nodes[root]
    _w(r0, "seq", 0, fmt_int)
    _w(r0, "line_name", "主管", fmt_txt)
    _w(r0, "parent_line", "-", fmt_txt)
    _w(r0, "fork_sta", "-", fmt_txt)
    _w(r0, "u_node", "-", fmt_txt)
    _w(r0, "v_node", rn["node_number"], fmt_txt)
    _w(r0, "well_type", rn.get("well_type", ""), fmt_txt)
    _w(r0, "topo_type", "起点", fmt_txt)
    _w(r0, "tin", tin[root], fmt_int)
    _w(r0, "tout", tout[root], fmt_int)
    _w(r0, "start_sta", "-", fmt_txt)
    _w(r0, "end_sta", "K0+000.00", fmt_txt)
    _w(r0, "geom_len", 0.0, fmt_f2)
    _w(r0, "center_len", 0.0, fmt_f2)
    _w(r0, "label_len", "-", fmt_txt)
    _w(r0, "len_diff", "-", fmt_txt)
    _w(r0, "elev", float(rn["final_elev"]), fmt_f3)
    _w(r0, "elev_src", rn.get("elev_source", ""), fmt_txt)
    _w(r0, "de", "-", fmt_txt)
    _w(r0, "de_src", "-", fmt_txt)
    _wf(r0, "pipe_elev", "=%s%d-参数设置与汇总!$C$%d-%s%d/2000" % (MC["elev"], er, PR["cover_m"], MC["de"], root_out_row), fmt_f4)
    _wf(r0, "hh", "=SUMIF(户数归属明细!$E$%d:$E$%d,%s%d,户数归属明细!$D$%d:$D$%d)" % (HH_FIRST, HH_LAST, MC["v_node"], er, HH_FIRST, HH_LAST), fmt_int)
    _wf(r0, "q_node", "=%s%d*参数设置与汇总!$C$%d" % (MC["hh"], er, PR["q_per_hh_ls"]), fmt_f4)
    _wf(r0, "q_pipe", "=SUMIFS($%s$%d:$%s$%d,$%s$%d:$%s$%d,\">=\"&%s%d,$%s$%d:$%s$%d,\"<=\"&%s%d)" % (
        MC["q_node"], FIRST_ROW, MC["q_node"], LAST_ROW,
        MC["tin"], FIRST_ROW, MC["tin"], LAST_ROW, MC["tin"], er,
        MC["tin"], FIRST_ROW, MC["tin"], LAST_ROW, MC["tout"], er), fmt_f4)
    _wf(r0, "hgl_u", "=参数设置与汇总!$C$%d" % PR["start_hgl"], fmt_f3)
    _wf(r0, "fh_u", "=%s%d-%s%d" % (MC["hgl_u"], er, MC["pipe_elev"], er), fmt_f2)
    _wf(r0, "p_ref", "=%s%d" % (MC["fh_u"], er), fmt_f2)
    _w(r0, "sdr_manual", "", fmt_input_txt)
    _w(r0, "sdr_calc", "-", fmt_txt)
    _w(r0, "wall_e", "", fmt_txt)
    _w(r0, "di_mm", "", fmt_txt)
    _w(r0, "vel", 0.0, fmt_f3)
    _w(r0, "vel_status", "起点无流速", fmt_txt)
    _w(r0, "hf", 0.0, fmt_f4)
    _w(r0, "hj", 0.0, fmt_f4)
    _w(r0, "hw", 0.0, fmt_f4)
    _wf(r0, "hgl_v", "=%s%d-%s%d" % (MC["hgl_u"], er, MC["hw"], er), fmt_f3)
    _wf(r0, "fh_v", "=%s%d-%s%d" % (MC["hgl_v"], er, MC["pipe_elev"], er), fmt_f2)
    _wf(r0, "gfh_v", "=%s%d-%s%d" % (MC["hgl_v"], er, MC["elev"], er), fmt_f2)
    _wf(r0, "hgl_sta", "=参数设置与汇总!$C$%d" % PR["start_hgl"], fmt_f3)
    _wf(r0, "fh_sta", "=%s%d-%s%d" % (MC["hgl_sta"], er, MC["pipe_elev"], er), fmt_f2)
    _w(r0, "gauge_hf", 0.0, fmt_f4)
    _wf(r0, "status", "=IF(%s%d<0,\"负压警告\",\"起点正常\")" % (MC["fh_v"], er), fmt_txt)

    hgl_v_rng = "$%s$%d:$%s$%d" % (MC["hgl_v"], FIRST_ROW, MC["hgl_v"], LAST_ROW)
    fh_v_rng = "$%s$%d:$%s$%d" % (MC["fh_v"], FIRST_ROW, MC["fh_v"], LAST_ROW)
    hgl_sta_rng = "$%s$%d:$%s$%d" % (MC["hgl_sta"], FIRST_ROW, MC["hgl_sta"], LAST_ROW)
    v_node_rng = "$%s$%d:$%s$%d" % (MC["v_node"], FIRST_ROW, MC["v_node"], LAST_ROW)
    # 跨表引用必须带工作表前缀：本变量用于《末端水力校核表》《户数归属明细》，
    # 否则 MATCH 的相对列区域会被 Excel 解析为“当前工作表的 F 列”，
    # 在表 4 中直接构成 F 列自引用循环（C~M 归零、表 1 H23:H28 归零），
    # 在表 5 中则因查找区域无节点编号而全列 #N/A。
    main_v_node_rng = "水力计算主表!$%s$%d:$%s$%d" % (MC["v_node"], FIRST_ROW, MC["v_node"], LAST_ROW)

    out_deg = {i: 0 for i in range(n_nodes)}
    for pi in ordered_pis:
        out_deg[int(pipe_by_pi[pi]["u_dir"])] += 1

    for seq_idx, pi in enumerate(ordered_pis, 1):
        p = pipe_by_pi[pi]
        u_idx = int(p["u_dir"])
        v_idx = int(p["v_dir"])
        vn = nodes[v_idx]
        un = nodes[u_idx]
        r = r0 + seq_idx
        er = r + 1
        de = int(p["de"])
        ph = pipe_hyd[pi]

        is_leaf = v_idx in leaves
        if is_leaf:
            topo_lbl = "末端"
        elif out_deg.get(v_idx, 0) >= 2:
            topo_lbl = "分叉节点"
        else:
            topo_lbl = "中间节点"

        _w(r, "seq", seq_idx, fmt_int)
        _w(r, "line_name", p.get("line_name", ""), fmt_txt)
        _w(r, "parent_line", p.get("parent_line", "-"), fmt_txt)
        _w(r, "fork_sta", p.get("fork_station_str", "-"), fmt_txt)
        _w(r, "u_node", un["node_number"], fmt_txt)
        _w(r, "v_node", vn["node_number"], fmt_txt)
        _w(r, "well_type", vn.get("well_type", ""), fmt_warn if vn.get("is_interpolated") else fmt_txt)
        _w(r, "topo_type", topo_lbl, fmt_txt)
        _w(r, "tin", tin[v_idx], fmt_int)
        _w(r, "tout", tout[v_idx], fmt_int)
        _w(r, "start_sta", p.get("start_sta_str", ""), fmt_txt)
        _w(r, "end_sta", p.get("end_sta_str", ""), fmt_txt)
        _w(r, "geom_len", float(p["geom_len"]), fmt_f2)
        _w(r, "center_len", float(p["center_len"]), fmt_f2)
        if p.get("label_len") is not None:
            _w(r, "label_len", float(p["label_len"]), fmt_f2)
        else:
            _w(r, "label_len", "-", fmt_txt)
        _wf(r, "len_diff", "=IF(ISNUMBER(%s%d),%s%d-%s%d,\"-\")" % (MC["label_len"], er, MC["center_len"], er, MC["label_len"], er), fmt_f2)
        _w(r, "elev", float(vn["final_elev"]), fmt_f3)
        _w(r, "elev_src", vn.get("elev_source", ""), fmt_warn if vn.get("is_interpolated") else fmt_txt)
        _w(r, "de", de, fmt_input_int)
        _w(r, "de_src", p.get("de_source", ""), fmt_txt)
        _wf(r, "pipe_elev", "=%s%d-参数设置与汇总!$C$%d-%s%d/2000" % (MC["elev"], er, PR["cover_m"], MC["de"], er), fmt_f4)
        _wf(r, "hh", "=SUMIF(户数归属明细!$E$%d:$E$%d,%s%d,户数归属明细!$D$%d:$D$%d)" % (HH_FIRST, HH_LAST, MC["v_node"], er, HH_FIRST, HH_LAST), fmt_int)
        _wf(r, "q_node", "=%s%d*参数设置与汇总!$C$%d" % (MC["hh"], er, PR["q_per_hh_ls"]), fmt_f4)
        _wf(r, "q_pipe", "=SUMIFS($%s$%d:$%s$%d,$%s$%d:$%s$%d,\">=\"&%s%d,$%s$%d:$%s$%d,\"<=\"&%s%d)" % (
            MC["q_node"], FIRST_ROW, MC["q_node"], LAST_ROW,
            MC["tin"], FIRST_ROW, MC["tin"], LAST_ROW, MC["tin"], er,
            MC["tin"], FIRST_ROW, MC["tin"], LAST_ROW, MC["tout"], er), fmt_f4)
        _wf(r, "hgl_u", "=INDEX(%s,MATCH(%s%d,%s,0))" % (hgl_v_rng, MC["u_node"], er, v_node_rng), fmt_f3)
        _wf(r, "fh_u", "=INDEX(%s,MATCH(%s%d,%s,0))" % (fh_v_rng, MC["u_node"], er, v_node_rng), fmt_f2)
        _wf(r, "p_ref", "=MAX(%s%d,%s%d-%s%d)" % (MC["fh_u"], er, MC["hgl_u"], er, MC["pipe_elev"], er), fmt_f2)

        # 人工指定SDR：仅当“默认/高压”两级在该 De 下都可能无国标规格时，
        # 才把实际适配后的 SDR 写入该列，避免 Excel INDEX/MATCH 命中“—”触发 #VALUE!
        default_sdr = str(params.get("default_sdr") or "SDR17")
        high_sdr = str(params.get("high_sdr") or "SDR11")
        row_spec = GB_WALL_THICKNESS.get(de, {})
        if row_spec.get(default_sdr) is None or row_spec.get(high_sdr) is None:
            sdr_manual_cell = ph["sdr"]
        else:
            sdr_manual_cell = ""
        _w(r, "sdr_manual", sdr_manual_cell, fmt_input_txt)
        _wf(r, "sdr_calc", "=IF(%s%d<>\"\",%s%d,IF(%s%d>参数设置与汇总!$C$%d,参数设置与汇总!$C$%d,参数设置与汇总!$C$%d))" % (
            MC["sdr_manual"], er, MC["sdr_manual"], er, MC["p_ref"], er,
            PR["p_thresh"], PR["high_sdr"], PR["default_sdr"]), fmt_txt)
        _wf(r, "wall_e", "=INDEX(国标管径壁厚表!$B$5:$F$33,MATCH(%s%d,国标管径壁厚表!$A$5:$A$33,0),MATCH(%s%d,国标管径壁厚表!$B$4:$F$4,0))" % (
            MC["de"], er, MC["sdr_calc"], er), fmt_f2)
        _wf(r, "di_mm", "=%s%d-2*%s%d" % (MC["de"], er, MC["wall_e"], er), fmt_f2)
        _wf(r, "vel", "=IF(%s%d<=0,0,(%s%d/1000)/(PI()*((%s%d/1000)/2)^2))" % (
            MC["q_pipe"], er, MC["q_pipe"], er, MC["di_mm"], er), fmt_f3)
        _wf(r, "vel_status", "=IF(%s%d<=0,\"无流量\",IF(%s%d<参数设置与汇总!$C$%d,\"偏低(<\"&参数设置与汇总!$C$%d&\")\",IF(%s%d>参数设置与汇总!$C$%d,\"偏高(>\"&参数设置与汇总!$C$%d&\")\",\"经济(\"&参数设置与汇总!$C$%d&\"~\"&参数设置与汇总!$C$%d&\")\")))" % (
            MC["q_pipe"], er, MC["vel"], er, PR["vel_min"], PR["vel_min"],
            MC["vel"], er, PR["vel_max"], PR["vel_max"], PR["vel_min"], PR["vel_max"]), fmt_txt)
        _wf(r, "hf", "=IF(%s%d<=0,0,10.67*%s%d*((%s%d/1000)^1.852)/((参数设置与汇总!$C$%d^1.852)*((%s%d/1000)^4.87)))" % (
            MC["q_pipe"], er, MC["center_len"], er, MC["q_pipe"], er, PR["ch"], MC["di_mm"], er), fmt_f4)
        _wf(r, "hj", "=%s%d*参数设置与汇总!$C$%d" % (MC["hf"], er, PR["local_coeff"]), fmt_f4)
        _wf(r, "hw", "=%s%d+%s%d" % (MC["hf"], er, MC["hj"], er), fmt_f4)
        _wf(r, "hgl_v", "=%s%d-%s%d" % (MC["hgl_u"], er, MC["hw"], er), fmt_f3)
        _wf(r, "fh_v", "=%s%d-%s%d" % (MC["hgl_v"], er, MC["pipe_elev"], er), fmt_f2)
        _wf(r, "gfh_v", "=%s%d-%s%d" % (MC["hgl_v"], er, MC["elev"], er), fmt_f2)
        _wf(r, "hgl_sta", "=INDEX(%s,MATCH(%s%d,%s,0))" % (hgl_sta_rng, MC["u_node"], er, v_node_rng), fmt_f3)
        _wf(r, "fh_sta", "=%s%d-%s%d" % (MC["hgl_sta"], er, MC["pipe_elev"], er), fmt_f2)
        _wf(r, "gauge_hf", "=IF(ISNUMBER(%s%d),10.67*%s%d*((%s%d/1000)^1.852)/((参数设置与汇总!$C$%d^1.852)*((%s%d/1000)^4.87)),0)" % (
            MC["label_len"], er, MC["label_len"], er, MC["q_pipe"], er, PR["ch"], MC["di_mm"], er), fmt_f4)
        _wf(r, "status", "=IF(%s%d<0,\"负压警告\",IF(MAX(%s%d,%s%d)>INDEX(国标管径壁厚表!$B$3:$F$3,1,MATCH(%s%d,国标管径壁厚表!$B$4:$F$4,0))*100,\"超公称压力\",\"正常\"))" % (
            MC["fh_v"], er, MC["fh_v"], er, MC["fh_u"], er, MC["sdr_calc"], er), fmt_txt)

    ws_main.conditional_format("%s%d:%s%d" % (MC["fh_v"], FIRST_ROW, MC["fh_v"], LAST_ROW), {"type": "cell", "criteria": "<", "value": 0, "format": cf_red})
    ws_main.conditional_format("%s%d:%s%d" % (MC["fh_sta"], FIRST_ROW, MC["fh_sta"], LAST_ROW), {"type": "cell", "criteria": "<", "value": 0, "format": cf_red})
    ws_main.conditional_format("%s%d:%s%d" % (MC["status"], FIRST_ROW, MC["status"], LAST_ROW), {"type": "cell", "criteria": "equal to", "value": "\"负压警告\"", "format": cf_red})
    ws_main.conditional_format("%s%d:%s%d" % (MC["status"], FIRST_ROW, MC["status"], LAST_ROW), {"type": "cell", "criteria": "equal to", "value": "\"超公称压力\"", "format": cf_orange})
    ws_main.conditional_format("%s%d:%s%d" % (MC["vel_status"], FIRST_ROW + 1, MC["vel_status"], LAST_ROW), {"type": "text", "criteria": "begins with", "value": "经济", "format": cf_green})
    ws_main.conditional_format("%s%d:%s%d" % (MC["vel_status"], FIRST_ROW + 1, MC["vel_status"], LAST_ROW), {"type": "text", "criteria": "begins with", "value": "偏低", "format": cf_orange})
    ws_main.conditional_format("%s%d:%s%d" % (MC["vel_status"], FIRST_ROW + 1, MC["vel_status"], LAST_ROW), {"type": "text", "criteria": "begins with", "value": "偏高", "format": cf_red})
    ws_main.conditional_format("%s%d:%s%d" % (MC["vel_status"], FIRST_ROW + 1, MC["vel_status"], LAST_ROW), {"type": "cell", "criteria": "equal to", "value": "\"无流量\"", "format": cf_gray})
    ws_main.freeze_panes(4, 6)
    ws_main.autofilter(3, 0, LAST_ROW - 1, len(main_cols) - 1)

    # ------------------------------------------------------------------
    # Sheet 4：末端水力校核表
    # ------------------------------------------------------------------
    leaf_cols = [
        ("序号", 7), ("末端节点编号", 15), ("所属管线", 11), ("分叉所属父管线", 14), ("末端桩号", 16),
        ("地面高程 (m)", 14), ("管中心高程 (m)", 15), ("末端户数 (户)", 13), ("末端需水量 (L/s)", 15),
        ("末端动水压标高 (m)", 16), ("末端动自由水头 (m)", 16), ("地面动自由水头 (m)", 16),
        ("末端静自由水头 (m)", 16), ("达标判定", 18), ("相对起点水头差 (m)", 18),
    ]
    ws_leaf.write("A1", "%s — %d 个末端节点水力校核表（动/静双工况实时联动）" % (proj, len(leaves)), fmt_title)
    ws_leaf.write("A2", "达标判别：管道中心动自由水头在 [下限, 上限] 为达标（绿），< 下限为水头不足（红），> 上限为水头偏高（橙）。", fmt_txt_l)
    ws_leaf.set_row(3, 28)
    for idx, (title, width) in enumerate(leaf_cols):
        ws_leaf.write(3, idx, title, fmt_hdr)
        ws_leaf.set_column(idx, idx, width)

    ordered_leaves = []
    for pi in ordered_pis:
        v = int(pipe_by_pi[pi]["v_dir"])
        if v in leaves and v not in ordered_leaves:
            ordered_leaves.append(v)
    for i in range(n_nodes):
        if i in leaves and i not in ordered_leaves:
            ordered_leaves.append(i)

    LEAF_FIRST = 5
    LEAF_LAST = LEAF_FIRST + max(1, len(ordered_leaves)) - 1

    for idx, li in enumerate(ordered_leaves, 1):
        r = 3 + idx
        er = r + 1
        ws_leaf.write(r, 0, idx, fmt_int)
        ws_leaf.write(r, 1, nodes[li]["node_number"], fmt_txt)
        ws_leaf.write_formula(r, 2, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(B%d,%s,0))" % (MC["line_name"], FIRST_ROW, MC["line_name"], LAST_ROW, er, main_v_node_rng), fmt_txt)
        ws_leaf.write_formula(r, 3, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(B%d,%s,0))" % (MC["parent_line"], FIRST_ROW, MC["parent_line"], LAST_ROW, er, main_v_node_rng), fmt_txt)
        ws_leaf.write_formula(r, 4, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(B%d,%s,0))" % (MC["end_sta"], FIRST_ROW, MC["end_sta"], LAST_ROW, er, main_v_node_rng), fmt_txt)
        ws_leaf.write_formula(r, 5, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(B%d,%s,0))" % (MC["elev"], FIRST_ROW, MC["elev"], LAST_ROW, er, main_v_node_rng), fmt_f3)
        ws_leaf.write_formula(r, 6, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(B%d,%s,0))" % (MC["pipe_elev"], FIRST_ROW, MC["pipe_elev"], LAST_ROW, er, main_v_node_rng), fmt_f4)
        ws_leaf.write_formula(r, 7, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(B%d,%s,0))" % (MC["hh"], FIRST_ROW, MC["hh"], LAST_ROW, er, main_v_node_rng), fmt_int)
        ws_leaf.write_formula(r, 8, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(B%d,%s,0))" % (MC["q_node"], FIRST_ROW, MC["q_node"], LAST_ROW, er, main_v_node_rng), fmt_f4)
        ws_leaf.write_formula(r, 9, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(B%d,%s,0))" % (MC["hgl_v"], FIRST_ROW, MC["hgl_v"], LAST_ROW, er, main_v_node_rng), fmt_f3)
        ws_leaf.write_formula(r, 10, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(B%d,%s,0))" % (MC["fh_v"], FIRST_ROW, MC["fh_v"], LAST_ROW, er, main_v_node_rng), fmt_f2)
        ws_leaf.write_formula(r, 11, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(B%d,%s,0))" % (MC["gfh_v"], FIRST_ROW, MC["gfh_v"], LAST_ROW, er, main_v_node_rng), fmt_f2)
        ws_leaf.write_formula(r, 12, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(B%d,%s,0))" % (MC["fh_sta"], FIRST_ROW, MC["fh_sta"], LAST_ROW, er, main_v_node_rng), fmt_f2)
        ws_leaf.write_formula(r, 13, "=IF(K%d<参数设置与汇总!$C$%d,\"水头不足(<\"&参数设置与汇总!$C$%d&\"m)\",IF(K%d>参数设置与汇总!$C$%d,\"水头偏高(>\"&参数设置与汇总!$C$%d&\"m)\",\"达标(\"&参数设置与汇总!$C$%d&\"~\"&参数设置与汇总!$C$%d&\"m)\"))" % (
            er, PR["fh_min"], PR["fh_min"], er, PR["fh_max"], PR["fh_max"], PR["fh_min"], PR["fh_max"]), fmt_txt)
        ws_leaf.write_formula(r, 14, "=K%d-参数设置与汇总!$C$%d" % (er, PR["root_fh"]), fmt_f2)

    ws_leaf.conditional_format("H%d:H%d" % (LEAF_FIRST, LEAF_LAST), {"type": "cell", "criteria": "<=", "value": 0, "format": cf_red})
    ws_leaf.conditional_format("K%d:K%d" % (LEAF_FIRST, LEAF_LAST), {"type": "cell", "criteria": "<", "value": float(params.get("fh_min", 16.0)), "format": cf_red})
    ws_leaf.conditional_format("K%d:K%d" % (LEAF_FIRST, LEAF_LAST), {"type": "cell", "criteria": "between", "minimum": float(params.get("fh_min", 16.0)), "maximum": float(params.get("fh_max", 40.0)), "format": cf_green})
    ws_leaf.conditional_format("K%d:K%d" % (LEAF_FIRST, LEAF_LAST), {"type": "cell", "criteria": ">", "value": float(params.get("fh_max", 40.0)), "format": cf_orange})
    ws_leaf.conditional_format("N%d:N%d" % (LEAF_FIRST, LEAF_LAST), {"type": "text", "criteria": "begins with", "value": "水头不足", "format": cf_red})
    ws_leaf.conditional_format("N%d:N%d" % (LEAF_FIRST, LEAF_LAST), {"type": "text", "criteria": "begins with", "value": "达标", "format": cf_green})
    ws_leaf.conditional_format("N%d:N%d" % (LEAF_FIRST, LEAF_LAST), {"type": "text", "criteria": "begins with", "value": "水头偏高", "format": cf_orange})
    ws_leaf.freeze_panes(4, 2)

    # ------------------------------------------------------------------
    # Sheet 5：户数归属明细（表一散户 + 表二 .00 累计对账）
    # ------------------------------------------------------------------
    ws_hh.write("A1", "%s — 户数数字图层提取、末端下推与零流量调整明细表" % proj, fmt_title)
    ws_hh.write("A2", "说明：表一保留全部 %d 处户数归属记录（浅蓝底 E 列归属节点可人工微调，主表实时 SUMIF 联动）。" % len(hh_items), fmt_txt_l)
    ws_hh.merge_range("A3:L3", "表一：户数归属明细（共 %d 条）" % len(hh_items), fmt_sec)
    hh_hdrs = ["序号", "CAD句柄/来源", "原始文本", "户数 (户)", "归属节点编号", "文本X坐标", "文本Y坐标",
               "归属节点距离 (m)", "归属方式", "归属节点所属管线", "归属节点桩号", "归属核查说明"]
    ws_hh.set_row(3, 26)
    for j, h in enumerate(hh_hdrs):
        ws_hh.write(3, j, h, fmt_hdr)

    for idx, item in enumerate(hh_items, 1):
        r = 3 + idx
        er = r + 1
        amode = item.get("assign_mode", "最近节点归属")
        mode_fmt = fmt_txt if amode == "最近节点归属" else (fmt_adj if "下推" in amode else fmt_warn)
        ws_hh.write(r, 0, idx, fmt_int)
        ws_hh.write(r, 1, _txt(item.get("handle", "")), fmt_txt)
        ws_hh.write(r, 2, _txt(item.get("hh_count", "")), fmt_txt)
        ws_hh.write(r, 3, int(item.get("hh_count", 0)), fmt_int)
        ws_hh.write(r, 4, _txt(item.get("node_number", "")), fmt_input_txt)
        ws_hh.write(r, 5, float(item.get("x", 0.0)), fmt_f3)
        ws_hh.write(r, 6, float(item.get("y", 0.0)), fmt_f3)
        ws_hh.write(r, 7, float(item.get("dist_m", 0.0)), fmt_f2)
        ws_hh.write(r, 8, amode, mode_fmt)
        ws_hh.write_formula(r, 9, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(E%d,%s,0))" % (MC["line_name"], FIRST_ROW, MC["line_name"], LAST_ROW, er, main_v_node_rng), fmt_txt)
        ws_hh.write_formula(r, 10, "=INDEX(水力计算主表!$%s$%d:$%s$%d,MATCH(E%d,%s,0))" % (MC["end_sta"], FIRST_ROW, MC["end_sta"], LAST_ROW, er, main_v_node_rng), fmt_txt)
        ws_hh.write(r, 11, _txt(item.get("assign_note", "")), fmt_txt_l)

    # 合计行写在最后一条数据行之下（HH_LAST 同时是“最后数据行的 Excel 行号”，
    # 而 write() 的行参数是 0-based，故 write(HH_LAST) 恰好落在其下一行）
    tot_r = HH_LAST
    ws_hh.write(tot_r, 0, "合计", fmt_total_txt)
    ws_hh.write(tot_r, 1, "-", fmt_total_txt)
    ws_hh.write_formula(tot_r, 2, "=COUNTA(B%d:B%d)&\"条\"" % (HH_FIRST, HH_LAST), fmt_total_txt)
    ws_hh.write_formula(tot_r, 3, "=SUM(D%d:D%d)" % (HH_FIRST, HH_LAST), fmt_total)
    ws_hh.merge_range(tot_r, 4, tot_r, 11, "当前归属总户数 = %d 户（主表 SUMIF 实时汇总）" % int(sum(int(v) for v in (model.get("node_hh") or {}).values())), fmt_txt_l)

    t2_sec_row = CUM_HDR_ROW - 2
    ws_hh.merge_range(t2_sec_row, 0, t2_sec_row, 11, "表二：%d 处带 .00 沿线累计户数标注位置与树状欧拉序累加对比验证" % len(hh_cum_items), fmt_sec)
    cum_hdrs = ["序号", "CAD句柄", "CAD累计标注", "标注累计户数", "文本X坐标", "文本Y坐标", "对比节点编号",
                "距对比节点 (m)", "树状累加户数(公式)", "差值(树状-标注)", "对比结论", "校验说明"]
    ws_hh.set_row(CUM_HDR_ROW - 1, 26)
    for j, h in enumerate(cum_hdrs):
        ws_hh.write(CUM_HDR_ROW - 1, j, h, fmt_hdr2)

    m_tin = "水力计算主表!$%s$%d:$%s$%d" % (MC["tin"], FIRST_ROW, MC["tin"], LAST_ROW)
    m_tout = "水力计算主表!$%s$%d:$%s$%d" % (MC["tout"], FIRST_ROW, MC["tout"], LAST_ROW)
    m_hh = "水力计算主表!$%s$%d:$%s$%d" % (MC["hh"], FIRST_ROW, MC["hh"], LAST_ROW)

    for idx, citem in enumerate(hh_cum_items, 1):
        r = (CUM_HDR_ROW - 1) + idx
        er = r + 1
        ws_hh.write(r, 0, idx, fmt_int)
        ws_hh.write(r, 1, _txt(citem.get("handle", "")), fmt_txt)
        ws_hh.write(r, 2, _txt(citem.get("cum_text", "")), fmt_txt)
        ws_hh.write(r, 3, int(round(float(citem.get("cum_val", 0.0)))), fmt_int)
        ws_hh.write(r, 4, float(citem.get("x", 0.0)), fmt_f3)
        ws_hh.write(r, 5, float(citem.get("y", 0.0)), fmt_f3)
        ws_hh.write(r, 6, _txt(citem.get("ref_node_number", "")), fmt_txt)
        ws_hh.write(r, 7, float(citem.get("ref_dist_m", 0.0)), fmt_f2)
        ws_hh.write_formula(r, 8, "=SUMIFS(%s,%s,\">=\"&INDEX(%s,MATCH(G%d,%s,0)),%s,\"<=\"&INDEX(%s,MATCH(G%d,%s,0)))" % (
            m_hh, m_tin, m_tin, er, main_v_node_rng, m_tout, m_tout, er, main_v_node_rng), fmt_int)
        ws_hh.write_formula(r, 9, "=I%d-D%d" % (er, er), fmt_int)
        ws_hh.write_formula(r, 10, "=IF(J%d=0,\"完全一致\",IF(ABS(J%d)<=15,\"局部归属边界小差异\",\"差异较大(待核)\"))" % (er, er), fmt_txt)
        ws_hh.write(r, 11, _txt(citem.get("match_note", "")), fmt_txt_l)

    if hh_cum_items:
        ws_hh.conditional_format("K%d:K%d" % (CUM_FIRST, CUM_LAST), {"type": "cell", "criteria": "equal to", "value": "\"完全一致\"", "format": cf_green})
        ws_hh.conditional_format("K%d:K%d" % (CUM_FIRST, CUM_LAST), {"type": "cell", "criteria": "equal to", "value": "\"局部归属边界小差异\"", "format": cf_orange})
        ws_hh.conditional_format("K%d:K%d" % (CUM_FIRST, CUM_LAST), {"type": "cell", "criteria": "equal to", "value": "\"差异较大(待核)\"", "format": cf_red})

    for j, w in enumerate([8, 16, 14, 12, 15, 14, 14, 15, 20, 18, 16, 52]):
        ws_hh.set_column(j, j, w)
    ws_hh.freeze_panes(4, 2)

    # ------------------------------------------------------------------
    # Sheet 1：参数设置与汇总
    # ------------------------------------------------------------------
    ws_param.write("A1", "%s供水管网水力计算 — 参数设置与全网汇总仪表盘" % proj, fmt_title)
    ws_param.merge_range("A3:D3", "一、水力计算全局参数与水量折算（浅蓝底为可调输入项）", fmt_sec)
    ws_param.write(3, 0, "序号", fmt_hdr)
    ws_param.write(3, 1, "参数名称", fmt_hdr)
    ws_param.write(3, 2, "参数值", fmt_hdr)
    ws_param.write(3, 3, "单位 / 说明", fmt_hdr)

    # 户均人口：build_network_model.py 已强制校验 params.pop_per_hh 与
    # population/total_hh 一致（容差 max(1人, 0.1%)），故这里统一写动态比值公式，
    # 既保持“全动态零硬编码”，又与 Python 求解结果逐位对齐。
    formula_map = {
        "root_elev": "=INDEX(水力计算主表!%s%d:%s%d,1)" % (MC["elev"], FIRST_ROW, MC["elev"], LAST_ROW),
        "root_pipe_elev": "=INDEX(水力计算主表!%s%d:%s%d,1)" % (MC["pipe_elev"], FIRST_ROW, MC["pipe_elev"], LAST_ROW),
        "root_fh": "=INDEX(水力计算主表!%s%d:%s%d,1)" % (MC["fh_v"], FIRST_ROW, MC["fh_v"], LAST_ROW),
        "total_hh": "=SUM(水力计算主表!%s%d:%s%d)" % (MC["hh"], FIRST_ROW, MC["hh"], LAST_ROW),
        "pop_per_hh": "=C%d/C%d" % (PR["population"], PR["base_total_hh"]),
        "eff_population": "=C%d*C%d" % (PR["pop_per_hh"], PR["total_hh"]),
        "q_day": "=C%d*C%d*(1+C%d)*(1+C%d)/1000" % (PR["eff_population"], PR["quota"], PR["leak_rate"], PR["unforeseen"]),
        "q_avg_h": "=C%d/24" % PR["q_day"],
        "q_per_hh_ls": "=(C%d*C%d*(1+C%d)*(1+C%d)*C%d)/86400" % (PR["pop_per_hh"], PR["quota"], PR["leak_rate"], PR["unforeseen"], PR["kh"]),
    }

    for idx, (key, name, val, kind, desc) in enumerate(param_defs):
        r = 4 + idx
        ws_param.write(r, 0, idx + 1, fmt_int)
        ws_param.write(r, 1, name, fmt_txt_l)
        if key in formula_map:
            ffmt = {"int": fmt_int, "f2": fmt_f2, "f3": fmt_f3, "f4": fmt_f4, "f6": fmt_f6}[kind]
            ws_param.write_formula(r, 2, formula_map[key], ffmt)
        elif kind == "txt":
            ws_param.write(r, 2, val, fmt_txt)
        elif kind == "input_txt":
            ws_param.write(r, 2, val, fmt_input_txt)
        elif kind == "input_int":
            ws_param.write(r, 2, val, fmt_input_int)
        elif kind == "input_f2":
            ws_param.write(r, 2, val, fmt_input_f2)
        elif kind == "input_pct":
            ws_param.write(r, 2, val, fmt_input_pct)
        ws_param.write(r, 3, desc, fmt_txt_l)

    ws_param.merge_range("F3:I3", "二、全网拓扑与动/静水力运行汇总（全公式实时联动）", fmt_sec)
    ws_param.write(3, 5, "序号", fmt_hdr2)
    ws_param.write(3, 6, "汇总指标", fmt_hdr2)
    ws_param.write(3, 7, "计算结果", fmt_hdr2)
    ws_param.write(3, 8, "单位 / 备注", fmt_hdr2)

    main_line = lines_meta[0] if lines_meta else {"end_node": "-", "seg_count": 0}
    summary_rows = [
        (1, "全网节点总数", "=COUNTA(水力计算主表!%s%d:%s%d)" % (MC["v_node"], FIRST_ROW, MC["v_node"], LAST_ROW), fmt_int, "个（含 %d 个末端）" % len(leaves)),
        (2, "全网管段总数", "=COUNTIF(水力计算主表!%s%d:%s%d,\"<>-\")" % (MC["u_node"], FIRST_ROW, MC["u_node"], LAST_ROW), fmt_int, "段（树状零环路拓扑）"),
        (3, "主管总长（至 %s）" % main_line.get("end_node", "-"), "=SUMIF(水力计算主表!%s%d:%s%d,\"主管\",水力计算主表!%s%d:%s%d)" % (MC["line_name"], FIRST_ROW, MC["line_name"], LAST_ROW, MC["center_len"], FIRST_ROW, MC["center_len"], LAST_ROW), fmt_f2, "m（共 %s 段主管中心距累加）" % main_line.get("seg_count", 0)),
        (4, "全网管道中心距总长", "=SUM(水力计算主表!%s%d:%s%d)" % (MC["center_len"], FIRST_ROW, MC["center_len"], LAST_ROW), fmt_f2, "m（用于桩号与沿程水损计算）"),
        (5, "全网多段线几何净长", "=SUM(水力计算主表!%s%d:%s%d)" % (MC["geom_len"], FIRST_ROW, MC["geom_len"], LAST_ROW), fmt_f2, "m（CAD LWPOLYLINE 净长之和）"),
        (6, "全网归属总户数校验", "=SUM(水力计算主表!%s%d:%s%d)" % (MC["hh"], FIRST_ROW, MC["hh"], LAST_ROW), fmt_int, "户（主表实时 SUMIF 联动）"),
        (7, "零户数末端节点数 (hh=0)", "=COUNTIF(末端水力校核表!H%d:H%d,\"<=0\")" % (LEAF_FIRST, LEAF_LAST), fmt_int, "个"),
        (8, "全网最高日最高时总流量", "=SUM(水力计算主表!%s%d:%s%d)" % (MC["q_node"], FIRST_ROW, MC["q_node"], LAST_ROW), fmt_f3, "L/s"),
        (9, "选用 SDR11 管段数", "=COUNTIF(水力计算主表!%s%d:%s%d,\"SDR11\")" % (MC["sdr_calc"], FIRST_ROW, MC["sdr_calc"], LAST_ROW), fmt_int, "段（1.6 MPa 承压管段）"),
        (10, "沿线动压负压节点数 (<0m)", "=COUNTIF(水力计算主表!%s%d:%s%d,\"<0\")" % (MC["fh_v"], FIRST_ROW, MC["fh_v"], LAST_ROW), fmt_int, "个（<0m 时主表标红警告）"),
        (11, "沿线静压负压节点数 (<0m)", "=COUNTIF(水力计算主表!%s%d:%s%d,\"<0\")" % (MC["fh_sta"], FIRST_ROW, MC["fh_sta"], LAST_ROW), fmt_int, "个（静水压零流量复核）"),
        (12, "经济流速管段数", "=COUNTIF(水力计算主表!%s%d:%s%d,\"经济(\"&C%d&\"~\"&C%d&\")\")" % (MC["vel_status"], FIRST_ROW + 1, MC["vel_status"], LAST_ROW, PR["vel_min"], PR["vel_max"]), fmt_int, "段（标绿）"),
        (13, "偏低流速管段数", "=COUNTIF(水力计算主表!%s%d:%s%d,\"偏低(<\"&C%d&\")\")" % (MC["vel_status"], FIRST_ROW + 1, MC["vel_status"], LAST_ROW, PR["vel_min"]), fmt_int, "段（标橙）"),
        (14, "偏高流速管段数", "=COUNTIF(水力计算主表!%s%d:%s%d,\"偏高(>\"&C%d&\")\")" % (MC["vel_status"], FIRST_ROW + 1, MC["vel_status"], LAST_ROW, PR["vel_max"]), fmt_int, "段（标红）"),
        (15, "无流量管段数 (Q=0)", "=COUNTIF(水力计算主表!%s%d:%s%d,\"无流量\")" % (MC["vel_status"], FIRST_ROW + 1, MC["vel_status"], LAST_ROW), fmt_int, "段"),
        (16, "全网动自由水头最小值", "=MIN(水力计算主表!%s%d:%s%d)" % (MC["fh_v"], FIRST_ROW, MC["fh_v"], LAST_ROW), fmt_f2, "m"),
        (17, "全网动自由水头最大值", "=MAX(水力计算主表!%s%d:%s%d)" % (MC["fh_v"], FIRST_ROW, MC["fh_v"], LAST_ROW), fmt_f2, "m"),
        (18, "全网静自由水头最大值", "=MAX(水力计算主表!%s%d:%s%d)" % (MC["fh_sta"], FIRST_ROW, MC["fh_sta"], LAST_ROW), fmt_f2, "m（静水压最大承压校核）"),
        (19, "最不利末端自由水头", "=MIN(末端水力校核表!K%d:K%d)" % (LEAF_FIRST, LEAF_LAST), fmt_f2, "m（精确引用末端水力校核表）"),
        (20, "末端动自由水头最大值", "=MAX(末端水力校核表!K%d:K%d)" % (LEAF_FIRST, LEAF_LAST), fmt_f2, "m"),
        (21, "末端静自由水头最大值", "=MAX(末端水力校核表!M%d:M%d)" % (LEAF_FIRST, LEAF_LAST), fmt_f2, "m"),
        (22, "末端达标节点数", "=COUNTIF(末端水力校核表!N%d:N%d,\"达标*\")" % (LEAF_FIRST, LEAF_LAST), fmt_int, "个"),
        (23, "末端水头不足数", "=COUNTIF(末端水力校核表!N%d:N%d,\"水头不足*\")" % (LEAF_FIRST, LEAF_LAST), fmt_int, "个"),
        (24, "末端水头偏高数", "=COUNTIF(末端水力校核表!N%d:N%d,\"水头偏高*\")" % (LEAF_FIRST, LEAF_LAST), fmt_int, "个"),
        (25, "超公称压力管段数", "=COUNTIF(水力计算主表!%s%d:%s%d,\"超公称压力\")" % (MC["status"], FIRST_ROW + 1, MC["status"], LAST_ROW), fmt_int, "段"),
        (26, "全网地面高程最大值", "=MAX(水力计算主表!%s%d:%s%d)" % (MC["elev"], FIRST_ROW, MC["elev"], LAST_ROW), fmt_f3, "m"),
        (27, "全网地面高程最小值", "=MIN(水力计算主表!%s%d:%s%d)" % (MC["elev"], FIRST_ROW, MC["elev"], LAST_ROW), fmt_f3, "m"),
        (28, "地形高差", "=MAX(水力计算主表!%s%d:%s%d)-MIN(水力计算主表!%s%d:%s%d)" % (MC["elev"], FIRST_ROW, MC["elev"], LAST_ROW, MC["elev"], FIRST_ROW, MC["elev"], LAST_ROW), fmt_f2, "m"),
    ]
    for idx, (seq, name, formula, ffmt, note) in enumerate(summary_rows):
        r = 4 + idx
        ws_param.write(r, 5, seq, fmt_int)
        ws_param.write(r, 6, name, fmt_txt_l)
        ws_param.write_formula(r, 7, formula, ffmt)
        ws_param.write(r, 8, note, fmt_txt_l)

    sec3_r = max(4 + len(param_defs), 4 + len(summary_rows)) + 2
    ws_param.merge_range(sec3_r, 0, sec3_r, 8, "三、数据质量、高程插值交叉验证与计算说明", fmt_sec)
    cv_median = interp_info.get("cv_median", 0.0) if isinstance(interp_info, dict) else 0.0
    cv_max = interp_info.get("cv_max", 0.0) if isinstance(interp_info, dict) else 0.0
    qa_items = [
        ("工程与拓扑", "全网 %d 个节点、%d 条管段，树状拓扑；起点 %s。" % (n_nodes, len(pipes), nodes[root]["node_number"])),
        ("GCD 三角网高程精度", "纯 GCD 三角网留一法/交叉验证：中位误差 %.4f m、最大误差 %.4f m。" % (float(cv_median or 0.0), float(cv_max or 0.0))),
        ("户数联动机制", "《户数归属明细》共 %d 条记录，主表 SUMIF 实时汇总，末端零流量已按尾段下推与邻近调整消除。" % len(hh_items)),
        ("公式体系", "全表仅用 INDEX/MATCH、SUMIF/SUMIFS、IF/MAX/MIN/PI/COUNTA/COUNTIF/ISNUMBER，零循环引用、零硬编码汇总。"),
        ("校核口径", "动压为最高日最高时工况；静压为零流量工况；SDR 按参考水头 p_ref 与切换阈值自动判定。"),
    ]
    for idx, (k, v) in enumerate(qa_items):
        r = sec3_r + 1 + idx
        ws_param.write(r, 0, idx + 1, fmt_int)
        ws_param.write(r, 1, k, fmt_txt_l)
        ws_param.merge_range(r, 2, r, 8, v, fmt_txt_l)

    sec4_r = sec3_r + len(qa_items) + 2
    ws_param.merge_range(sec4_r, 0, sec4_r, 8, "四、主/支管拓扑分解一览表（共 %d 条管线）" % len(lines_meta), fmt_sec)
    line_hdrs = ["管线编号", "父管线", "分叉处父管线桩号", "起点节点", "末端节点", "管段数", "管线总长(m)", "末端动自由水头(m)", "末端达标判定"]
    for j, h in enumerate(line_hdrs):
        ws_param.write(sec4_r + 1, j, h, fmt_hdr)
    for idx, lm in enumerate(lines_meta):
        r = sec4_r + 2 + idx
        er = r + 1
        ws_param.write(r, 0, lm.get("line_name", ""), fmt_txt)
        ws_param.write(r, 1, lm.get("parent_line", "-"), fmt_txt)
        ws_param.write(r, 2, lm.get("fork_station_str", "-"), fmt_txt)
        ws_param.write(r, 3, lm.get("start_node", ""), fmt_txt)
        ws_param.write(r, 4, lm.get("end_node", ""), fmt_txt)
        ws_param.write_formula(r, 5, "=COUNTIF(水力计算主表!%s%d:%s%d,A%d)" % (MC["line_name"], FIRST_ROW, MC["line_name"], LAST_ROW, er), fmt_int)
        ws_param.write_formula(r, 6, "=SUMIF(水力计算主表!%s%d:%s%d,A%d,水力计算主表!%s%d:%s%d)" % (MC["line_name"], FIRST_ROW, MC["line_name"], LAST_ROW, er, MC["center_len"], FIRST_ROW, MC["center_len"], LAST_ROW), fmt_f2)
        ws_param.write_formula(r, 7, "=IF(COUNTIF(末端水力校核表!B%d:B%d,E%d)>0,INDEX(末端水力校核表!K%d:K%d,MATCH(E%d,末端水力校核表!B%d:B%d,0)),\"-\")" % (LEAF_FIRST, LEAF_LAST, er, LEAF_FIRST, LEAF_LAST, er, LEAF_FIRST, LEAF_LAST), fmt_f2)
        ws_param.write_formula(r, 8, "=IF(COUNTIF(末端水力校核表!B%d:B%d,E%d)>0,INDEX(末端水力校核表!N%d:N%d,MATCH(E%d,末端水力校核表!B%d:B%d,0)),\"-\")" % (LEAF_FIRST, LEAF_LAST, er, LEAF_FIRST, LEAF_LAST, er, LEAF_FIRST, LEAF_LAST), fmt_txt)

    ws_param.set_column("A:A", 11)
    ws_param.set_column("B:B", 26)
    ws_param.set_column("C:C", 18)
    ws_param.set_column("D:D", 46)
    ws_param.set_column("E:E", 14)
    ws_param.set_column("F:F", 10)
    ws_param.set_column("G:G", 26)
    ws_param.set_column("H:H", 16)
    ws_param.set_column("I:I", 40)

    # ------------------------------------------------------------------
    # Sheet 6：待复核异常清单
    # ------------------------------------------------------------------
    ws_anom.write("A1", "%s — 待复核异常清单（拓扑继承管段 + DN40 笔误对照 + 补充末端插值 + 口径说明）" % proj, fmt_title)

    unlabeled_pis = [pi for pi in ordered_pis if "拓扑继承" in _txt(pipe_by_pi[pi].get("de_source", ""))]
    ws_anom.merge_range("A3:J3", "表一：无直接管径标注、经拓扑继承补全管径的管段清单（共 %d 段）" % len(unlabeled_pis), fmt_sec)
    t1_hdrs = ["序号", "CAD句柄", "所属管线", "起点节点", "终点节点", "终点桩号", "中心距长度(m)", "原继承管径De(mm)", "管径来源", "继承依据与复核建议"]
    ws_anom.set_row(3, 26)
    for j, h in enumerate(t1_hdrs):
        ws_anom.write(3, j, h, fmt_hdr)
    for idx, pi in enumerate(unlabeled_pis, 1):
        p = pipe_by_pi[pi]
        r = 3 + idx
        ws_anom.write(r, 0, idx, fmt_int)
        ws_anom.write(r, 1, _txt(p.get("handle", "")), fmt_txt)
        ws_anom.write(r, 2, _txt(p.get("line_name", "")), fmt_txt)
        ws_anom.write(r, 3, _txt(nodes[int(p["u_dir"])]["node_number"]), fmt_txt)
        ws_anom.write(r, 4, _txt(nodes[int(p["v_dir"])]["node_number"]), fmt_txt)
        ws_anom.write(r, 5, _txt(p.get("end_sta_str", "")), fmt_txt)
        ws_anom.write(r, 6, float(p["center_len"]), fmt_f2)
        ws_anom.write(r, 7, int(p["de"]), fmt_int)
        ws_anom.write(r, 8, _txt(p.get("de_source", "")), fmt_warn)
        ws_anom.write(r, 9, _txt(inherit_notes.get(str(pi), inherit_notes.get(pi, ""))), fmt_txt_l)

    dn40_pis = [pi for pi in ordered_pis if pipe_by_pi[pi].get("is_dn40_typo")]
    t2_sec_row = 4 + len(unlabeled_pis) + 2
    ws_anom.merge_range(t2_sec_row, 0, t2_sec_row, 10, "表二：DN40 标注（按配置换算为 De 标准管径）及上下游相邻管径对照复核清单（共 %d 段）" % len(dn40_pis), fmt_sec)
    t2_hdr_row = t2_sec_row + 1
    ws_anom.set_row(t2_hdr_row, 26)
    t2_hdrs = ["序号", "CAD句柄", "所属管线", "起点节点", "终点节点", "终点桩号", "CAD原文标注", "XDATA管径", "基准管径De(mm)", "上下游相邻管径", "复核说明"]
    for j, h in enumerate(t2_hdrs):
        ws_anom.write(t2_hdr_row, j, h, fmt_hdr2)

    for idx, pi in enumerate(dn40_pis, 1):
        p = pipe_by_pi[pi]
        info = dn40_notes.get(str(pi), dn40_notes.get(pi, {})) or {}
        r = t2_hdr_row + idx
        ws_anom.write(r, 0, idx, fmt_int)
        ws_anom.write(r, 1, _txt(p.get("handle", "")), fmt_txt)
        ws_anom.write(r, 2, _txt(p.get("line_name", "")), fmt_txt)
        ws_anom.write(r, 3, _txt(nodes[int(p["u_dir"])]["node_number"]), fmt_txt)
        ws_anom.write(r, 4, _txt(nodes[int(p["v_dir"])]["node_number"]), fmt_txt)
        ws_anom.write(r, 5, _txt(p.get("end_sta_str", "")), fmt_txt)
        ws_anom.write(r, 6, _txt(p.get("label_text", "DN40")), fmt_warn)
        ws_anom.write(r, 7, "De%s" % p.get("xdata_dn", p["de"]), fmt_txt)
        ws_anom.write(r, 8, int(p["de"]), fmt_int)
        ws_anom.write(r, 9, _txt(info.get("adjacent", "")), fmt_txt_l)
        ws_anom.write(r, 10, _txt(info.get("note", "")), fmt_txt_l)

    t3_sec_row = t2_hdr_row + max(1, len(dn40_pis)) + 3
    ws_anom.merge_range(t3_sec_row, 0, t3_sec_row, 10, "表三：补充末端节点高程插值核查与主干口径对照", fmt_sec)
    t3_hdr_row = t3_sec_row + 1
    ws_anom.set_row(t3_hdr_row, 26)
    t3_hdrs = ["序号", "对象名称", "类别", "所属管线", "桩号", "X坐标", "Y坐标", "插值高程(m)", "高程来源", "关键指标", "核查建议"]
    for j, h in enumerate(t3_hdrs):
        ws_anom.write(t3_hdr_row, j, h, fmt_hdr)

    cur_t3 = 0
    term_nodes = [nd for nd in nodes if nd.get("is_interpolated")]
    for tn in term_nodes:
        cur_t3 += 1
        r = t3_hdr_row + cur_t3
        tp = None
        for pi in ordered_pis:
            if int(pipe_by_pi[pi]["v_dir"]) == int(tn["idx"]):
                tp = pipe_by_pi[pi]
                break
        ws_anom.write(r, 0, cur_t3, fmt_int)
        ws_anom.write(r, 1, _txt(tn["node_number"]), fmt_txt)
        ws_anom.write(r, 2, _txt(tn.get("well_type", "补充末端(无井)")), fmt_warn)
        ws_anom.write(r, 3, _txt(tp.get("line_name", "")) if tp else "-", fmt_txt)
        ws_anom.write(r, 4, _txt(tp.get("end_sta_str", "")) if tp else "-", fmt_txt)
        ws_anom.write(r, 5, float(tn["x"]), fmt_f3)
        ws_anom.write(r, 6, float(tn["y"]), fmt_f3)
        ws_anom.write(r, 7, float(tn["final_elev"]), fmt_f3)
        ws_anom.write(r, 8, _txt(tn.get("elev_source", "")), fmt_txt)
        ws_anom.write(r, 9, _txt(tn.get("interp_note", "")), fmt_txt_l)
        ws_anom.write(r, 10, "补充末端按 GCD+实测节点 TIN 插值，未强行吸附邻近井室成环，请现场复核高程。", fmt_txt_l)

    if isinstance(interp_info, dict) and interp_info.get("trunk_note"):
        cur_t3 += 1
        r = t3_hdr_row + cur_t3
        ws_anom.write(r, 0, cur_t3, fmt_int)
        ws_anom.write(r, 1, "主干口径对照", fmt_txt)
        ws_anom.write(r, 2, "口径说明", fmt_warn)
        ws_anom.write(r, 3, "主管", fmt_txt)
        ws_anom.write(r, 4, "-", fmt_txt)
        ws_anom.write(r, 5, "-", fmt_txt)
        ws_anom.write(r, 6, "-", fmt_txt)
        ws_anom.write(r, 7, "-", fmt_txt)
        ws_anom.write(r, 8, "-", fmt_txt)
        ws_anom.write(r, 9, _txt(interp_info.get("trunk_note", "")), fmt_txt_l)
        ws_anom.write(r, 10, "如与图纸桩号主干不同，以本说明的拓扑最长路径对照为准。", fmt_txt_l)

    for j, w in enumerate([7, 16, 13, 14, 14, 15, 16, 15, 22, 34, 52]):
        ws_anom.set_column(j, j, w)
    ws_anom.freeze_panes(4, 2)

    wb.close()

    return {
        "file_path": str(out_path.resolve()),
        "sheet_count": 6,
        "node_count": n_nodes,
        "pipe_count": len(ordered_pis),
        "leaf_count": len(ordered_leaves),
        "total_hh": int(sum(int(v) for v in (model.get("node_hh") or {}).values())),
        "dynamic_summary": hyd["summary"],
        "static_summary": hyd_sta["summary"],
    }


def main():
    parser = argparse.ArgumentParser(description="由 network_model.json 生成 6 表全动态公式水力计算书（含独立求解器）。")
    parser.add_argument("--model", required=True, help="network_model.json 路径")
    parser.add_argument("--out", required=True, help="输出 .xlsx 路径")
    parser.add_argument("--project-name", default=None, help="工程名称（可选，默认取模型中 project_name）")
    parser.add_argument("--start-hgl", type=float, default=None, help="覆写起点水压标高 (m)")
    args = parser.parse_args()

    model_path = Path(args.model)
    if not model_path.is_file():
        print("[错误] 模型文件不存在：%s" % model_path, file=sys.stderr)
        return 2
    model = json.loads(model_path.read_text(encoding="utf-8"))
    try:
        info = build_excel_book(model, Path(args.out), project_name=args.project_name, start_hgl=args.start_hgl)
    except Exception as exc:
        print("[错误] 生成 Excel 计算书失败：%s" % exc, file=sys.stderr)
        return 1
    print("[完成] 已生成：%s" % info["file_path"])
    print("       工作表数=%d 节点=%d 管段=%d 末端=%d 总户数=%d" % (
        info["sheet_count"], info["node_count"], info["pipe_count"], info["leaf_count"], info["total_hh"]))
    print("       动压峰值 %.4f L/s，最不利末端自由水头 %.3f m" % (
        info["dynamic_summary"]["peak_q_ls"], info["dynamic_summary"]["leaf_min_fh"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
