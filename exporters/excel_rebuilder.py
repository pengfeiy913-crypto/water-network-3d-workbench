"""一键回灌重出真·全动态公式 Excel 计算书 + 本地 COM 重算门禁校验。

特性：
1. 严格校验 scenario.baseline_hash 与基准数据包一致，不匹配即拒绝回灌。
2. 完整延续 V2 标准 6 张工作表风格，并新增第 7 张《调参方案与水锤初筛》。
3. 水力计算主表支持节点级四态减压动态公式（无 / 定出口水头 / 固定压降 / 减压池）+ 动/静双工况全动态公式，零硬编码、零循环引用。
4. 户数调整通过《户数归属明细》追加差额记录使 SUMIF 实时汇总 100% 对齐。
5. 生成后经本地 Excel/WPS ET COM 执行 CalculateFullRebuild() 保存，确认 0 公式报错，并逐行比对动/静全部核心列与 Python 权威引擎误差 <= 1e-12。
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import xlsxwriter
from xlsxwriter.utility import xl_col_to_name

from engine.hydraulics import (
    GB_WALL_THICKNESS,
    PARAM_LABELS_ZH,
    PRV_MODE_LABELS_ZH,
    SDR_ORDER,
    _build_topology_cache,
    _normalize_prv_spec,
    _resolve_node_idx,
    _resolve_wall_thickness,
    compute_zones,
    solve_hydraulics,
)
from engine.water_hammer import batch_screen_valve_segments, compute_water_hammer_screening
from . import bundle_to_model, bundle_to_terrain_view, validate_scenario_baseline_hash

WORKBENCH_DIR = Path(__file__).resolve().parent.parent
DEFAULT_EXPORTS_DIR = WORKBENCH_DIR / "exports"

_COM_LOCK = threading.Lock()

EXCEL_ERR_CODES: Dict[int, str] = {
    -2146826281: "#DIV/0!",
    -2146826246: "#N/A",
    -2146826259: "#NAME?",
    -2146826288: "#NULL!",
    -2146826252: "#NUM!",
    -2146826265: "#REF!",
    -2146826273: "#VALUE!",
}
ERR_STRS: Tuple[str, ...] = ("#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A", "#NUM!", "#NULL!")

PRV_MODE_TO_EXCEL: Dict[str, str] = {
    "none": "无",
    "fixed_outlet": "定出口水头",
    "fixed_drop": "固定压降",
    "break_tank": "减压池",
}


def _load_optional_source_pipes_meta(bundle: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    """严格只读地补充读取原件 network_model.json 中的 CAD 标注详情（仅用于待复核异常清单展示，缺失时自动降级）。"""
    src_path_str = (bundle.get("meta") or {}).get("source_model_path")
    if not src_path_str:
        return {}
    p = Path(src_path_str)
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return {int(item["pi"]): item for item in raw.get("pipes", [])}
    except Exception:
        return {}


def _open_com_app() -> Tuple[Any, str]:
    """按优先级连接本地 Excel 或 WPS 表格 COM 服务。"""
    import win32com.client

    last_err: Optional[Exception] = None
    for prog_id in ("Excel.Application", "Ket.Application", "ET.Application"):
        try:
            app = win32com.client.DispatchEx(prog_id)
            return app, prog_id
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"未检测到可用的本地 Excel 或 WPS 表格 COM 组件，无法执行公式重算门禁：{last_err}")


def verify_excel_via_com(
    xlsx_path: Path,
    model: Dict[str, Any],
    hyd_dyn: Dict[str, Any],
    hyd_sta: Dict[str, Any],
    tolerance: float = 1e-12,
) -> Dict[str, Any]:
    """通过本地 COM 强制重算保存，检查全簿 0 公式报错并逐行校验动/静核心列与 Python 误差 <= tolerance。"""
    import pythoncom

    ordered_pis = [int(x) for x in model["ordered_pipe_rows"]]
    nodes = model["nodes"]
    pipes_by_pi = {int(p["pi"]): p for p in model["pipes"]}
    root_idx = int(model["root_idx"])

    with _COM_LOCK:
        pythoncom.CoInitialize()
        app = None
        wb = None
        try:
            app, prog_id = _open_com_app()
            app.Visible = False
            app.DisplayAlerts = False
            wb = app.Workbooks.Open(str(xlsx_path.resolve()))
            if hasattr(app, "CalculateFullRebuild"):
                app.CalculateFullRebuild()
            else:
                app.CalculateFull()
            time.sleep(0.35)
            wb.Save()

            # 1. 全簿扫描公式错误
            errors_found: List[Tuple[str, int, int, str]] = []
            sheet_names: List[str] = []
            for si in range(1, wb.Worksheets.Count + 1):
                ws = wb.Worksheets(si)
                sheet_names.append(str(ws.Name))
                vals = ws.UsedRange.Value
                if vals is None:
                    continue
                if not isinstance(vals, tuple):
                    vals = ((vals,),)
                elif vals and not isinstance(vals[0], tuple):
                    vals = (vals,)
                for r_idx, row in enumerate(vals, 1):
                    for c_idx, cell in enumerate(row, 1):
                        if isinstance(cell, int) and cell in EXCEL_ERR_CODES:
                            errors_found.append((ws.Name, r_idx, c_idx, EXCEL_ERR_CODES[cell]))
                        elif isinstance(cell, str) and any(es in cell for es in ERR_STRS):
                            errors_found.append((ws.Name, r_idx, c_idx, cell))

            if errors_found:
                sample = "; ".join(f"{s}!R{r}C{c}={e}" for s, r, c, e in errors_found[:8])
                raise RuntimeError(f"Excel COM 重算检测到 {len(errors_found)} 处公式错误：{sample}")

            # 2. 逐行比对水力计算主表（动压 + 静压全部核心列）
            ws_m = wb.Worksheets("水力计算主表")
            last_col = ws_m.UsedRange.Columns.Count
            last_col_letter = xl_col_to_name(last_col - 1)
            hdr_row = ws_m.Range(f"A4:{last_col_letter}4").Value[0]
            col_i = {str(h).strip(): idx for idx, h in enumerate(hdr_row) if h is not None}

            first_row = 5
            last_row = first_row + len(nodes) - 1
            m_vals = ws_m.Range(f"A{first_row}:{last_col_letter}{last_row}").Value
            if len(m_vals) != len(nodes):
                raise RuntimeError(f"水力计算主表行数异常：期望 {len(nodes)} 行，实得 {len(m_vals)} 行。")

            max_diffs: Dict[str, float] = {
                "pipe_elev": 0.0,
                "hh": 0.0,
                "q_node": 0.0,
                "q_pipe": 0.0,
                "hgl_u": 0.0,
                "fh_u": 0.0,
                "p_ref": 0.0,
                "wall_e": 0.0,
                "di_mm": 0.0,
                "vel": 0.0,
                "hf": 0.0,
                "hj": 0.0,
                "hw": 0.0,
                "prv_drop": 0.0,
                "hgl_v": 0.0,
                "fh_v": 0.0,
                "gfh_v": 0.0,
                "hgl_sta": 0.0,
                "fh_sta": 0.0,
            }

            def _chk(key: str, xl_val: Any, py_val: float, row_label: str) -> None:
                if xl_val is None or not isinstance(xl_val, (int, float)):
                    raise RuntimeError(f"Excel 主表 {row_label} 的 {key} 列非数值：{xl_val!r}")
                diff = abs(float(xl_val) - float(py_val))
                if diff > max_diffs[key]:
                    max_diffs[key] = diff

            # 第 5 行：起点
            r0 = m_vals[0]
            nh0_d = hyd_dyn["node_hyd"][root_idx]
            nh0_s = hyd_sta["node_hyd"][root_idx]
            _chk("pipe_elev", r0[col_i["终点管道中心高程 (m)"]], nh0_d["pipe_elev"], "起点行5")
            _chk("hh", r0[col_i["节点户数 (户)"]], nh0_d["hh"], "起点行5")
            _chk("q_node", r0[col_i["节点需水量 q (L/s)"]], nh0_d["demand_ls"], "起点行5")
            _chk("q_pipe", r0[col_i["管段流量 Q (L/s)"]], nh0_d["q_ls"], "起点行5")
            _chk("hgl_u", r0[col_i["上游水压标高 (m)"]], nh0_d["hgl_in"], "起点行5")
            _chk("fh_u", r0[col_i["上游自由水头 (m)"]], nh0_d["fh_in"], "起点行5")
            _chk("prv_drop", r0[col_i["有效减压(m)"]], nh0_d["effective_drop"], "起点行5")
            _chk("hgl_v", r0[col_i["终点水压标高 (m)"]], nh0_d["hgl"], "起点行5")
            _chk("fh_v", r0[col_i["终点自由水头 (m)"]], nh0_d["fh"], "起点行5")
            _chk("gfh_v", r0[col_i["相对地面自由水头 (m)"]], nh0_d["gfh"], "起点行5")
            _chk("hgl_sta", r0[col_i["静水压标高(m)"]], nh0_s["hgl"], "起点行5")
            _chk("fh_sta", r0[col_i["静自由水头(m)"]], nh0_s["fh"], "起点行5")

            # 第 6..354 行：349 条管段
            sdr_mismatches: List[str] = []
            for idx, pi in enumerate(ordered_pis, 1):
                row = m_vals[idx]
                ph_d = hyd_dyn["pipe_hyd"][pi]
                v_idx = int(pipes_by_pi[pi]["v_dir"])
                nh_d = hyd_dyn["node_hyd"][v_idx]
                nh_s = hyd_sta["node_hyd"][v_idx]
                rlbl = f"第{first_row + idx}行({nodes[v_idx]['node_number']})"

                xl_sdr = str(row[col_i["选用SDR"]]).strip()
                if xl_sdr != ph_d["sdr"]:
                    sdr_mismatches.append(f"{rlbl}: Excel={xl_sdr} vs Py={ph_d['sdr']}")

                _chk("pipe_elev", row[col_i["终点管道中心高程 (m)"]], ph_d["pe_v"], rlbl)
                _chk("hh", row[col_i["节点户数 (户)"]], nh_d["hh"], rlbl)
                _chk("q_node", row[col_i["节点需水量 q (L/s)"]], nh_d["demand_ls"], rlbl)
                _chk("q_pipe", row[col_i["管段流量 Q (L/s)"]], ph_d["q_ls"], rlbl)
                _chk("hgl_u", row[col_i["上游水压标高 (m)"]], ph_d["hgl_u"], rlbl)
                _chk("fh_u", row[col_i["上游自由水头 (m)"]], ph_d["fh_u"], rlbl)
                _chk("p_ref", row[col_i["参考水头 (m)"]], ph_d["p_ref"], rlbl)
                _chk("wall_e", row[col_i["壁厚 e (mm)"]], ph_d["wall"], rlbl)
                _chk("di_mm", row[col_i["计算内径 di (mm)"]], ph_d["di_mm"], rlbl)
                _chk("vel", row[col_i["流速 v (m/s)"]], ph_d["vel"], rlbl)
                _chk("hf", row[col_i["沿程水损 hf (m)"]], ph_d["hf"], rlbl)
                _chk("hj", row[col_i["局部水损 hj (m)"]], ph_d["hj"], rlbl)
                _chk("hw", row[col_i["总水损 hw (m)"]], ph_d["hw"], rlbl)
                _chk("prv_drop", row[col_i["有效减压(m)"]], ph_d["prv_drop"], rlbl)
                _chk("hgl_v", row[col_i["终点水压标高 (m)"]], ph_d["hgl_v"], rlbl)
                _chk("fh_v", row[col_i["终点自由水头 (m)"]], ph_d["fh_v"], rlbl)
                _chk("gfh_v", row[col_i["相对地面自由水头 (m)"]], ph_d["gfh_v"], rlbl)
                _chk("hgl_sta", row[col_i["静水压标高(m)"]], nh_s["hgl"], rlbl)
                _chk("fh_sta", row[col_i["静自由水头(m)"]], nh_s["fh"], rlbl)

            if sdr_mismatches:
                raise RuntimeError(f"Excel 重算选用 SDR 与引擎不一致（共 {len(sdr_mismatches)} 处）：{'; '.join(sdr_mismatches[:5])}")

            overall_max_err = max(max_diffs.values()) if max_diffs else 0.0
            if overall_max_err > tolerance:
                bad = {k: v for k, v in max_diffs.items() if v > tolerance}
                raise RuntimeError(
                    f"Excel 公式重算结果与 Python 引擎偏差超过门禁阈值 {tolerance:.1e}：{bad}"
                )

            # 3. 核对首页最不利末端自由水头公式值
            ws_p = wb.Worksheets("参数设置与汇总")
            leaf_min_excel = None
            for r in range(5, 35):
                lbl = ws_p.Cells(r, 7).Value
                if lbl == "最不利末端自由水头":
                    leaf_min_excel = ws_p.Cells(r, 8).Value
                    break
            if leaf_min_excel is not None:
                leaf_min_err = abs(float(leaf_min_excel) - float(hyd_dyn["summary"]["leaf_min_fh"]))
                if leaf_min_err > tolerance:
                    raise RuntimeError(f"首页最不利末端自由水头偏差超限：{leaf_min_err:.3e}")

            return {
                "com_verified": True,
                "com_prog_id": prog_id,
                "sheet_names": sheet_names,
                "formula_error_count": 0,
                "max_abs_err": overall_max_err,
                "max_err_by_col": max_diffs,
            }
        finally:
            if wb is not None:
                try:
                    wb.Close(SaveChanges=False)
                except Exception:
                    pass
            if app is not None:
                try:
                    app.Quit()
                except Exception:
                    pass
            pythoncom.CoUninitialize()


def rebuild_excel(
    bundle: Dict[str, Any],
    scenario: Optional[Dict[str, Any]] = None,
    mode: str = "check",
    output_xlsx: Optional[Path] = None,
    run_com: bool = True,
) -> Dict[str, Any]:
    """根据 workbench_bundle + 调参 scenario 回灌重出真·全动态公式 Excel 计算书。

    Args:
        bundle: data/workbench_bundle.json 解析字典。
        scenario: 调参方案字典（非 None 时必须包含与基准一致的 baseline_hash）。
        mode: "check"（校核模式，冻结原/人工 SDR）或 "design"（设计模式，按压力阈值自动切换 SDR）。
        output_xlsx: 可选自定义输出路径；默认输出至 exports/ 下独立带时间戳文件名。
        run_com: 是否在生成后执行本地 Excel/WPS COM 重算保存与 1e-12 逐行门禁校验。
    """
    if mode not in ("check", "design"):
        raise ValueError(f"不支持的计算模式 mode='{mode}'，仅支持 'check' 或 'design'。")

    bundle_hash = validate_scenario_baseline_hash(bundle, scenario, require_explicit=True)
    scen = dict(scenario) if scenario is not None else {"baseline_hash": bundle_hash}

    model = bundle_to_model(bundle)
    topo = _build_topology_cache(model)
    nodes = model["nodes"]
    pipes_by_pi = topo["pipe_by_pi"]
    ordered_pis = topo["ordered_pis"]
    leaves = topo["leaves_set"]
    root_idx = topo["root_idx"]
    tin = topo["tin"]
    tout = topo["tout"]
    nn_to_idx = topo["nn_to_idx"]
    n_nodes = topo["n_nodes"]

    # 权威求解动压、静压、片区与水锤初筛
    hyd_dyn = solve_hydraulics(model, scenario=scen, condition="dynamic", mode=mode, _topo=topo)
    hyd_sta = solve_hydraulics(model, scenario=scen, condition="static", mode=mode, _topo=topo)
    zones = compute_zones(model, scenario=scen, hyd_res=hyd_dyn, _topo=topo)
    wh_screen = compute_water_hammer_screening(model, hyd_dyn, scope="whole_network")
    terrain_view = bundle_to_terrain_view(bundle)
    wh_valve_screen = batch_screen_valve_segments(
        model,
        hyd_dyn,
        terrain_bundle=terrain_view,
        close_time_s=3.0,
    )

    params = dict(hyd_dyn["params"])
    base_params = model["params"]
    base_total_hh = int(base_params["total_hh"])
    lines_meta = model.get("lines_meta", [])
    inherit_notes = {int(k): v for k, v in (model.get("inherit_notes") or {}).items()}
    dn40_notes = {int(k): v for k, v in (model.get("dn40_notes") or {}).items()}
    hh_items_base = list(model.get("hh_items") or [])
    hh_cum_items = list(model.get("hh_cum_items") or [])
    interp_info = model.get("interp_info") or {}
    src_pipes_meta = _load_optional_source_pipes_meta(bundle)

    # 解析各类调参覆盖项（用于写入主表、户数表和第 7 张方案明细表）
    pipe_ov_map: Dict[int, Dict[str, Any]] = {}
    for k, ov in (scen.get("pipe_overrides") or {}).items():
        if ov:
            pipe_ov_map[int(k)] = dict(ov)

    node_prv_map: Dict[int, Dict[str, Any]] = {}
    for k, spec in (scen.get("node_prvs") or {}).items():
        ni = _resolve_node_idx(k, nn_to_idx, n_nodes)
        norm = _normalize_prv_spec(spec)
        if norm["mode"] != "none":
            node_prv_map[ni] = norm

    base_hh_map: Dict[int, int] = {int(k): int(v) for k, v in (model.get("node_hh") or {}).items()}
    hh_adj_rows: List[Dict[str, Any]] = []
    for k, new_v in (scen.get("node_hh_overrides") or {}).items():
        ni = _resolve_node_idx(k, nn_to_idx, n_nodes)
        old_v = base_hh_map.get(ni, 0)
        iv = int(new_v)
        diff = iv - old_v
        if diff != 0:
            nd = nodes[ni]
            hh_adj_rows.append({
                "node_idx": ni,
                "node_number": nd["node_number"],
                "old_hh": old_v,
                "new_hh": iv,
                "delta": diff,
                "x": float(nd["x"]),
                "y": float(nd["y"]),
            })

    # 收集改动明细列表（写入第 7 张工作表）
    change_records: List[Tuple[str, str, str, str, str]] = []
    for k, v in (scen.get("global_params") or {}).items():
        if v is None:
            continue
        bv = base_params.get(k)
        changed = (abs(float(v) - float(bv)) > 1e-12) if (isinstance(v, (int, float)) and isinstance(bv, (int, float))) else (v != bv)
        if changed:
            change_records.append(("全局参数", PARAM_LABELS_ZH.get(k, k), str(bv), str(v), f"参数键 {k}"))
    for pi, ov in sorted(pipe_ov_map.items()):
        p = pipes_by_pi[pi]
        seg_lbl = f"{nodes[int(p['u_dir'])]['node_number']}->{nodes[int(p['v_dir'])]['node_number']} (pi={pi})"
        if ov.get("de") is not None and int(ov["de"]) != int(p["de"]):
            change_records.append(("管段改径", seg_lbl, f"De{p['de']}", f"De{int(ov['de'])}", p.get("line_name", "")))
        sdr_m = (ov.get("sdr_manual") or "").strip()
        if sdr_m:
            change_records.append(("人工指定SDR", seg_lbl, "自动/基准", sdr_m, p.get("line_name", "")))
    for ni, spec in sorted(node_prv_map.items()):
        nn = nodes[ni]["node_number"]
        nh_d = hyd_dyn["node_hyd"][ni]
        nh_s = hyd_sta["node_hyd"][ni]
        change_records.append((
            "节点减压设施",
            nn,
            "未设减压",
            f"{PRV_MODE_TO_EXCEL[spec['mode']]} = {spec['value']:g}m",
            f"动压:{nh_d['prv_status']}(降{nh_d['effective_drop']:.2f}m) | 静压:{nh_s['prv_status']}(降{nh_s['effective_drop']:.2f}m)",
        ))
    for adj in hh_adj_rows:
        change_records.append((
            "节点户数覆盖",
            adj["node_number"],
            f"{adj['old_hh']} 户",
            f"{adj['new_hh']} 户",
            f"净调整 {adj['delta']:+d} 户（已在户数归属明细追加差额行）",
        ))
    for zid, zname in (scen.get("zone_names") or {}).items():
        change_records.append(("片区重命名", str(zid), "默认名称", str(zname), "自定义中文片区名称"))

    # 确定输出路径
    if output_xlsx is None:
        DEFAULT_EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        mode_tag = "校核模式" if mode == "check" else "设计模式"
        out_path = DEFAULT_EXPORTS_DIR / f"山区示范村_供水管网水力计算书_回灌_{mode_tag}_{ts}.xlsx"
    else:
        out_path = Path(output_xlsx)
        out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = xlsxwriter.Workbook(str(out_path))

    # =========================================================================
    # 统一样式表（沿用标准工程计算书专业配色）
    # =========================================================================
    FONT = "微软雅黑"
    fmt_title = wb.add_format({"font_name": FONT, "font_size": 14, "bold": True, "align": "left", "valign": "vcenter", "font_color": "#1F4E78"})
    fmt_sec = wb.add_format({"font_name": FONT, "font_size": 11, "bold": True, "bg_color": "#D9E1F2", "border": 1, "align": "left", "valign": "vcenter"})
    fmt_hdr = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#2F5597", "font_color": "#FFFFFF", "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True})
    fmt_hdr2 = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#4472C4", "font_color": "#FFFFFF", "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True})
    fmt_hdr_prv = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#7030A0", "font_color": "#FFFFFF", "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True})
    fmt_hdr_sta = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#2E75B6", "font_color": "#FFFFFF", "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True})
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
    cf_purple = wb.add_format({"bg_color": "#E8D5F5", "font_color": "#5B2C6F", "bold": True})

    ws_param = wb.add_worksheet("参数设置与汇总")
    ws_gb = wb.add_worksheet("国标管径壁厚表")
    ws_main = wb.add_worksheet("水力计算主表")
    ws_leaf = wb.add_worksheet("末端水力校核表")
    ws_hh = wb.add_worksheet("户数归属明细")
    ws_anom = wb.add_worksheet("待复核异常清单")
    ws_scen = wb.add_worksheet("调参方案与水锤初筛")

    # =========================================================================
    # 参数表行映射（Sheet 1：Excel 行 5..32）
    # =========================================================================
    param_defs = [
        ("root_node", "起点控制节点", nodes[root_idx]["node_number"], "txt", "全网树状拓扑唯一供水起点"),
        ("start_hgl", "起点控制水压标高", float(params["start_hgl_m"]), "input_f2", "m（蓝底可调；全网动/静水压标高与自由水头实时联动）"),
        ("root_elev", "起点地面控制高程", None, "f3", "m（CAD 实测起点地面高程）"),
        ("root_pipe_elev", "起点管道中心高程", None, "f4", "m（= 地面高程 - 覆土 - 出流主管De/2000）"),
        ("root_fh", "起点管道中心自由水头", None, "f2", "m（= 起点出口水压标高 - 起点管道中心高程）"),
        ("cover_m", "管顶覆土厚度", float(params["cover_m"]), "input_f2", "m（管道中心高程 = 地面高程 - 覆土 - De/2000）"),
        ("ch", "海曾-威廉系数 Ch", float(params["ch"]), "input_f2", "PE100 管道默认 140（GB 50013-2018）"),
        ("local_coeff", "局部水头损失系数", float(params["local_coeff"]), "input_pct", "按沿程水头损失的百分比计取（默认 10%）"),
        ("p_thresh", "SDR 自动切换压力阈值", float(params["pressure_threshold_m"]), "input_f2", "m（参考水头 > 此阈值自动切换高压等级）"),
        ("default_sdr", "默认承压等级", str(params.get("default_sdr", "SDR17")), "input_txt", "1.0 MPa（参考水头 ≤ 阈值时采用）"),
        ("high_sdr", "超压切换等级", str(params.get("high_sdr", "SDR11")), "input_txt", "1.6 MPa（参考水头 > 阈值时采用）"),
        ("population", "基准服务人口", float(params["population"]), "input_int", "人（源自基准年农村供水需水量统计表）"),
        ("base_total_hh", "基准折算总户数", base_total_hh, "input_int", "户（户均人口折算分母，保证单点调户时单户需水量物理自洽）"),
        ("total_hh", "当前归属总户数", None, "int", "户（公式汇总主表全部节点户数，随调参实时联动）"),
        ("pop_per_hh", "户均人口", None, "f4", "人/户（= 基准服务人口 / 基准折算总户数）"),
        ("eff_population", "当前折算服务人口", None, "f2", "人（= 户均人口 × 当前归属总户数）"),
        ("quota", "居民生活用水定额", float(params["quota_l_cap_d"]), "input_f2", "L/(人·d)（农村居民生活定额）"),
        ("leak_rate", "管网漏损率", float(params["leak_rate"]), "input_pct", "按居民生活需水量的百分比计"),
        ("unforeseen", "未预见用水率", float(params["unforeseen_rate"]), "input_pct", "按（居民需水+漏损）的百分比计"),
        ("q_day", "最高日供水规模", None, "f3", "m³/d（= 当前折算服务人口×定额×(1+漏损)×(1+未预见)/1000）"),
        ("q_avg_h", "最高日平均时供水量", None, "f3", "m³/h（= 最高日供水规模 / 24）"),
        ("kd", "日变化系数 Kd（参考说明）", float(params.get("kd", 1.3)), "input_f2", "仅作参数说明，不重复叠加"),
        ("kh", "时变化系数 Kh", float(params["kh"]), "input_f2", "最高日最高时变化系数（默认 2.0）"),
        ("q_per_hh_ls", "单户最高日最高时设计流量", None, "f6", "L/(s·户)（= 户均人口×定额×(1+漏损)×(1+未预见)×Kh / 86400）"),
        ("vel_min", "经济流速下限", float(params.get("vel_min", 0.3)), "input_f2", "m/s（< 下限判为偏低）"),
        ("vel_max", "经济流速上限", float(params.get("vel_max", 0.8)), "input_f2", "m/s（介于上下限为经济，> 上限偏高）"),
        ("fh_min", "末端达标水头下限", float(params.get("fh_min", 16.0)), "input_f2", "m（< 下限标红）"),
        ("fh_max", "末端达标水头上限", float(params.get("fh_max", 40.0)), "input_f2", "m（达标标绿；> 上限标橙）"),
    ]
    PR = {key: 5 + i for i, (key, _, _, _, _) in enumerate(param_defs)}

    # =========================================================================
    # Sheet 2: 国标管径壁厚表
    # =========================================================================
    ws_gb.write("A1", "国标 PE 给水管（PE100 级）公称外径与公称壁厚表（GB/T 13663.2-2018）", fmt_title)
    ws_gb.write("A2", "说明：壁厚单位 mm；单元格“—”表示国标该 SDR 系列无此规格；表内数据供水力计算主表 INDEX/MATCH 自动查表。", fmt_txt_l)
    sdrs = list(SDR_ORDER)
    mpa_vals = [0.6, 0.8, 1.0, 1.25, 1.6]
    ws_gb.write(2, 0, "公称压力 PN (MPa)", fmt_hdr2)
    ws_gb.write(3, 0, "公称外径 dn (mm)", fmt_hdr)
    for j, (sdr, mpa) in enumerate(zip(sdrs, mpa_vals), 1):
        ws_gb.write(2, j, mpa, fmt_f2)
        ws_gb.write(3, j, sdr, fmt_hdr)
    gb_dns = sorted(GB_WALL_THICKNESS.keys())
    for i, dn in enumerate(gb_dns):
        r = 4 + i
        ws_gb.write(r, 0, dn, fmt_int)
        for j, sdr in enumerate(sdrs, 1):
            val = GB_WALL_THICKNESS[dn][sdr]
            if val is None:
                ws_gb.write(r, j, "—", fmt_txt)
            else:
                ws_gb.write(r, j, val, fmt_f2)
    ws_gb.set_column("A:A", 20)
    ws_gb.set_column("B:F", 15)
    ws_gb.freeze_panes(4, 1)

    # =========================================================================
    # 主表列定义（在 V2 基础上新增节点四态减压列 + 静水压双工况列）
    # =========================================================================
    main_cols = [
        ("seq", "序号", 7, fmt_hdr),
        ("line_name", "所属管线", 10, fmt_hdr),
        ("parent_line", "分叉所属父管线", 13, fmt_hdr),
        ("fork_sta", "分叉处父管线桩号", 16, fmt_hdr),
        ("u_node", "起点节点编号", 14, fmt_hdr),
        ("v_node", "终点节点编号", 14, fmt_hdr),
        ("well_type", "终点节点类型", 13, fmt_hdr),
        ("topo_type", "拓扑类型", 11, fmt_hdr),
        ("tin", "欧拉序 tin", 10, fmt_hdr),
        ("tout", "欧拉序 tout", 10, fmt_hdr),
        ("start_sta", "起点桩号", 15, fmt_hdr),
        ("end_sta", "终点桩号", 15, fmt_hdr),
        ("geom_len", "多段线净长 (m)", 13, fmt_hdr),
        ("center_len", "节点中心距 L (m)", 14, fmt_hdr),
        ("label_len", "线侧标注 L (m)", 14, fmt_hdr),
        ("len_diff", "中心距-标注L差值 (m)", 17, fmt_hdr),
        ("elev", "终点地面高程 (m)", 14, fmt_hdr),
        ("elev_src", "高程来源", 17, fmt_hdr),
        ("de", "公称外径 De (mm)", 14, fmt_hdr),
        ("de_src", "管径来源", 20, fmt_hdr),
        ("pipe_elev", "终点管道中心高程 (m)", 17, fmt_hdr),
        ("hh", "节点户数 (户)", 12, fmt_hdr),
        ("q_node", "节点需水量 q (L/s)", 15, fmt_hdr),
        ("q_pipe", "管段流量 Q (L/s)", 15, fmt_hdr),
        ("hgl_u", "上游水压标高 (m)", 15, fmt_hdr),
        ("fh_u", "上游自由水头 (m)", 15, fmt_hdr),
        ("p_ref", "参考水头 (m)", 13, fmt_hdr),
        ("sdr_manual", "人工指定SDR", 13, fmt_hdr),
        ("sdr_calc", "选用SDR", 11, fmt_hdr),
        ("wall_e", "壁厚 e (mm)", 12, fmt_hdr),
        ("di_mm", "计算内径 di (mm)", 14, fmt_hdr),
        ("vel", "流速 v (m/s)", 12, fmt_hdr),
        ("vel_status", "流速判定", 14, fmt_hdr),
        ("hf", "沿程水损 hf (m)", 14, fmt_hdr),
        ("hj", "局部水损 hj (m)", 14, fmt_hdr),
        ("hw", "总水损 hw (m)", 14, fmt_hdr),
        ("prv_mode", "减压模式", 13, fmt_hdr_prv),
        ("prv_set", "减压设定值(m)", 14, fmt_hdr_prv),
        ("prv_status", "减压阀状态", 15, fmt_hdr_prv),
        ("prv_drop", "有效减压(m)", 13, fmt_hdr_prv),
        ("hgl_v", "终点水压标高 (m)", 15, fmt_hdr),
        ("fh_v", "终点自由水头 (m)", 15, fmt_hdr),
        ("gfh_v", "相对地面自由水头 (m)", 17, fmt_hdr),
        ("hgl_sta", "静水压标高(m)", 15, fmt_hdr_sta),
        ("fh_sta", "静自由水头(m)", 15, fmt_hdr_sta),
        ("status", "水力状态校核", 14, fmt_hdr),
    ]
    C = {name: xl_col_to_name(idx) for idx, (name, _, _, _) in enumerate(main_cols)}
    CI = {name: idx for idx, (name, _, _, _) in enumerate(main_cols)}
    FIRST_ROW = 5
    LAST_ROW = FIRST_ROW + n_nodes - 1  # 354

    # 户数归属明细表行界（含调参追加的差额行）
    all_hh_rows_cnt = len(hh_items_base) + len(hh_adj_rows)
    HH_FIRST = 5
    HH_LAST = HH_FIRST + all_hh_rows_cnt - 1
    CUM_HDR_ROW = HH_LAST + 4
    CUM_FIRST = CUM_HDR_ROW + 1
    CUM_LAST = CUM_FIRST + len(hh_cum_items) - 1

    # 定位起点唯一出流主管所在 Excel 行（用于起点 pipe_elev 动态扣减 De/2000）
    root_out_pi = topo["children"][root_idx][0][1] if topo["children"][root_idx] else ordered_pis[0]
    root_out_excel_row = FIRST_ROW + 1 + ordered_pis.index(root_out_pi)

    # =========================================================================
    # Sheet 3: 水力计算主表
    # =========================================================================
    mode_desc = "校核模式(冻结SDR写入人工指定列)" if mode == "check" else "设计模式(按阈值自动切换SDR)"
    ws_main.write(
        "A1",
        f"山区示范村供水管网水力计算主表（3D工作台回灌版 · {mode_desc} · 基准指纹 {bundle_hash}）",
        fmt_title,
    )
    ws_main.write(
        "A2",
        "说明：全表零硬编码公式联动，支持节点四态减压（无/定出口水头/固定压降/减压池）及动/静双工况同步复核；浅蓝底可调，浅绿底为本次调参变更项。",
        fmt_txt_l,
    )
    ws_main.set_row(3, 30)
    for idx, (_, title, width, hfmt) in enumerate(main_cols):
        ws_main.write(3, idx, title, hfmt)
        ws_main.set_column(idx, idx, width)

    # 节点 0（起点行：Excel 第 5 行）
    r0 = 4
    er = r0 + 1
    rn = nodes[root_idx]
    root_prv_spec = node_prv_map.get(root_idx, {"mode": "none", "value": 0.0})
    root_prv_mode_xl = PRV_MODE_TO_EXCEL[root_prv_spec["mode"]]
    root_prv_val = float(root_prv_spec["value"])

    ws_main.write(r0, CI["seq"], 0, fmt_int)
    ws_main.write(r0, CI["line_name"], "主管", fmt_txt)
    ws_main.write(r0, CI["parent_line"], "-", fmt_txt)
    ws_main.write(r0, CI["fork_sta"], "-", fmt_txt)
    ws_main.write(r0, CI["u_node"], "-", fmt_txt)
    ws_main.write(r0, CI["v_node"], rn["node_number"], fmt_txt)
    ws_main.write(r0, CI["well_type"], rn.get("well_type", ""), fmt_txt)
    ws_main.write(r0, CI["topo_type"], "起点", fmt_txt)
    ws_main.write(r0, CI["tin"], tin[root_idx], fmt_int)
    ws_main.write(r0, CI["tout"], tout[root_idx], fmt_int)
    ws_main.write(r0, CI["start_sta"], "-", fmt_txt)
    ws_main.write(r0, CI["end_sta"], "K0+000.00", fmt_txt)
    ws_main.write(r0, CI["geom_len"], 0.0, fmt_f2)
    ws_main.write(r0, CI["center_len"], 0.0, fmt_f2)
    ws_main.write(r0, CI["label_len"], "-", fmt_txt)
    ws_main.write(r0, CI["len_diff"], "-", fmt_txt)
    ws_main.write(r0, CI["elev"], float(rn["final_elev"]), fmt_f3)
    ws_main.write(r0, CI["elev_src"], rn.get("elev_source", ""), fmt_txt)
    ws_main.write(r0, CI["de"], "-", fmt_txt)
    ws_main.write(r0, CI["de_src"], "-", fmt_txt)
    ws_main.write_formula(
        r0, CI["pipe_elev"],
        f"={C['elev']}{er}-参数设置与汇总!$C${PR['cover_m']}-{C['de']}{root_out_excel_row}/2000",
        fmt_f4,
    )
    ws_main.write_formula(
        r0, CI["hh"],
        f"=SUMIF(户数归属明细!$E${HH_FIRST}:$E${HH_LAST},{C['v_node']}{er},户数归属明细!$D${HH_FIRST}:$D${HH_LAST})",
        fmt_int,
    )
    ws_main.write_formula(r0, CI["q_node"], f"={C['hh']}{er}*参数设置与汇总!$C${PR['q_per_hh_ls']}", fmt_f4)
    ws_main.write_formula(
        r0, CI["q_pipe"],
        f"=SUMIFS(${C['q_node']}${FIRST_ROW}:${C['q_node']}${LAST_ROW},${C['tin']}${FIRST_ROW}:${C['tin']}${LAST_ROW},\">=\"&{C['tin']}{er},${C['tin']}${FIRST_ROW}:${C['tin']}${LAST_ROW},\"<=\"&{C['tout']}{er})",
        fmt_f4,
    )
    ws_main.write_formula(r0, CI["hgl_u"], f"=参数设置与汇总!$C${PR['start_hgl']}", fmt_f3)
    ws_main.write_formula(r0, CI["fh_u"], f"={C['hgl_u']}{er}-{C['pipe_elev']}{er}", fmt_f2)
    ws_main.write_formula(r0, CI["p_ref"], f"={C['fh_u']}{er}", fmt_f2)
    ws_main.write(r0, CI["sdr_manual"], "", fmt_input_txt)
    ws_main.write(r0, CI["sdr_calc"], "-", fmt_txt)
    ws_main.write(r0, CI["wall_e"], "", fmt_txt)
    ws_main.write(r0, CI["di_mm"], "", fmt_txt)
    ws_main.write(r0, CI["vel"], 0.0, fmt_f3)
    ws_main.write(r0, CI["vel_status"], "起点无流速", fmt_txt)
    ws_main.write(r0, CI["hf"], 0.0, fmt_f4)
    ws_main.write(r0, CI["hj"], 0.0, fmt_f4)
    ws_main.write(r0, CI["hw"], 0.0, fmt_f4)
    ws_main.write(r0, CI["prv_mode"], root_prv_mode_xl, fmt_adj if root_prv_mode_xl != "无" else fmt_input_txt)
    ws_main.write(r0, CI["prv_set"], root_prv_val, fmt_input_f2)

    # 起点四态减压与动/静水压标高动态公式
    pm_c = f"{C['prv_mode']}{er}"
    pv_c = f"{C['prv_set']}{er}"
    h_in_d = f"({C['hgl_u']}{er}-{C['hw']}{er})"
    pe_c = f"{C['pipe_elev']}{er}"
    ge_c = f"{C['elev']}{er}"
    ws_main.write_formula(
        r0, CI["prv_status"],
        f"=IF({pm_c}=\"无\",\"-\",IF({pm_c}=\"定出口水头\",IF({h_in_d}>({pe_c}+{pv_c}),\"正常减压\",\"入口不足(全开)\"),IF({pm_c}=\"固定压降\",IF({pv_c}>0,\"正常减压\",\"-\"),IF({pm_c}=\"减压池\",IF({h_in_d}>=({ge_c}+{pv_c}),\"减压池重置\",\"入口不足(全开)\"),\"-\"))))",
        fmt_txt,
    )
    ws_main.write_formula(r0, CI["prv_drop"], f"={h_in_d}-{C['hgl_v']}{er}", fmt_f3)
    ws_main.write_formula(
        r0, CI["hgl_v"],
        f"=IF({pm_c}=\"定出口水头\",MIN({h_in_d},{pe_c}+{pv_c}),IF({pm_c}=\"固定压降\",{h_in_d}-{pv_c},IF({pm_c}=\"减压池\",MIN({h_in_d},{ge_c}+{pv_c}),{h_in_d})))",
        fmt_f3,
    )
    ws_main.write_formula(r0, CI["fh_v"], f"={C['hgl_v']}{er}-{pe_c}", fmt_f2)
    ws_main.write_formula(r0, CI["gfh_v"], f"={C['hgl_v']}{er}-{ge_c}", fmt_f2)

    h_in_s_root = f"参数设置与汇总!$C${PR['start_hgl']}"
    ws_main.write_formula(
        r0, CI["hgl_sta"],
        f"=IF({pm_c}=\"定出口水头\",MIN({h_in_s_root},{pe_c}+{pv_c}),IF({pm_c}=\"固定压降\",{h_in_s_root}-{pv_c},IF({pm_c}=\"减压池\",MIN({h_in_s_root},{ge_c}+{pv_c}),{h_in_s_root})))",
        fmt_f3,
    )
    ws_main.write_formula(r0, CI["fh_sta"], f"={C['hgl_sta']}{er}-{pe_c}", fmt_f2)
    ws_main.write_formula(r0, CI["status"], f"=IF({C['fh_v']}{er}<0,\"负压警告\",\"起点正常\")", fmt_txt)

    out_deg = {i: 0 for i in range(n_nodes)}
    for pi in ordered_pis:
        out_deg[int(pipes_by_pi[pi]["u_dir"])] += 1

    # 数据有效性下拉（方便工程师直接在 Excel 内切换减压模式）
    ws_main.data_validation(
        f"{C['prv_mode']}{FIRST_ROW}:{C['prv_mode']}{LAST_ROW}",
        {"validate": "list", "source": ["无", "定出口水头", "固定压降", "减压池"]},
    )

    hgl_v_rng = f"${C['hgl_v']}${FIRST_ROW}:${C['hgl_v']}${LAST_ROW}"
    fh_v_rng = f"${C['fh_v']}${FIRST_ROW}:${C['fh_v']}${LAST_ROW}"
    hgl_sta_rng = f"${C['hgl_sta']}${FIRST_ROW}:${C['hgl_sta']}${LAST_ROW}"
    v_node_rng = f"${C['v_node']}${FIRST_ROW}:${C['v_node']}${LAST_ROW}"

    # 第 6..354 行：349 条管段
    for seq_idx, pi in enumerate(ordered_pis, 1):
        p = pipes_by_pi[pi]
        u_idx = int(p["u_dir"])
        v_idx = int(p["v_dir"])
        vn = nodes[v_idx]
        un = nodes[u_idx]
        r = r0 + seq_idx
        er = r + 1

        ov = pipe_ov_map.get(pi) or {}
        orig_de = int(p["de"])
        eff_de = int(ov["de"]) if ov.get("de") is not None else orig_de
        de_overridden = (eff_de != orig_de)
        de_src_str = f"调参改径(原De{orig_de})" if de_overridden else str(p.get("de_source", ""))

        # 确定写入人工指定SDR列的值
        ph_d = hyd_dyn["pipe_hyd"][pi]
        ov_sdr_manual = (ov.get("sdr_manual") or "").strip()
        if mode == "check":
            # check 模式冻结 SDR（含改径后自动国标壁厚适配），写入人工指定SDR列
            sdr_manual_cell = ph_d["sdr"]
        else:
            if ov_sdr_manual:
                sdr_manual_cell = ph_d["sdr"]
            else:
                # 若 design 模式下所选 De 无自动命中的国标 SDR（如 De20/De25 无 SDR17），自动写入适配后的 SDR 防查表报错
                auto_req = str(params.get("high_sdr", "SDR11")) if ph_d["p_ref"] > float(params["pressure_threshold_m"]) else str(params.get("default_sdr", "SDR17"))
                if GB_WALL_THICKNESS[eff_de].get(auto_req) is None:
                    sdr_manual_cell = ph_d["sdr"]
                else:
                    sdr_manual_cell = ""

        is_leaf = v_idx in leaves
        if is_leaf:
            topo_lbl = "末端"
        elif out_deg[v_idx] >= 2:
            topo_lbl = "分叉节点"
        else:
            topo_lbl = "中间节点"

        ws_main.write(r, CI["seq"], seq_idx, fmt_int)
        ws_main.write(r, CI["line_name"], p.get("line_name", ""), fmt_txt)
        ws_main.write(r, CI["parent_line"], p.get("parent_line", "-"), fmt_txt)
        ws_main.write(r, CI["fork_sta"], p.get("fork_station_str", "-"), fmt_txt)
        ws_main.write(r, CI["u_node"], un["node_number"], fmt_txt)
        ws_main.write(r, CI["v_node"], vn["node_number"], fmt_txt)
        ws_main.write(r, CI["well_type"], vn.get("well_type", ""), fmt_warn if vn.get("is_interpolated") else fmt_txt)
        ws_main.write(r, CI["topo_type"], topo_lbl, fmt_txt)
        ws_main.write(r, CI["tin"], tin[v_idx], fmt_int)
        ws_main.write(r, CI["tout"], tout[v_idx], fmt_int)
        ws_main.write(r, CI["start_sta"], p.get("start_sta_str", ""), fmt_txt)
        ws_main.write(r, CI["end_sta"], p.get("end_sta_str", ""), fmt_txt)
        ws_main.write(r, CI["geom_len"], float(p["geom_len"]), fmt_f2)
        ws_main.write(r, CI["center_len"], float(p["center_len"]), fmt_f2)
        if p.get("label_len") is not None:
            ws_main.write(r, CI["label_len"], float(p["label_len"]), fmt_f2)
        else:
            ws_main.write(r, CI["label_len"], "-", fmt_txt)
        ws_main.write_formula(
            r, CI["len_diff"],
            f"=IF(ISNUMBER({C['label_len']}{er}),{C['center_len']}{er}-{C['label_len']}{er},\"-\")",
            fmt_f2,
        )
        ws_main.write(r, CI["elev"], float(vn["final_elev"]), fmt_f3)
        ws_main.write(r, CI["elev_src"], vn.get("elev_source", ""), fmt_warn if vn.get("is_interpolated") else fmt_txt)
        ws_main.write(r, CI["de"], eff_de, fmt_adj_int if de_overridden else fmt_input_int)
        is_de_warn = ("待核" in de_src_str) or ("远移" in de_src_str)
        ws_main.write(r, CI["de_src"], de_src_str, fmt_adj if de_overridden else (fmt_warn if is_de_warn else fmt_txt))

        ws_main.write_formula(r, CI["pipe_elev"], f"={C['elev']}{er}-参数设置与汇总!$C${PR['cover_m']}-{C['de']}{er}/2000", fmt_f4)
        ws_main.write_formula(
            r, CI["hh"],
            f"=SUMIF(户数归属明细!$E${HH_FIRST}:$E${HH_LAST},{C['v_node']}{er},户数归属明细!$D${HH_FIRST}:$D${HH_LAST})",
            fmt_int,
        )
        ws_main.write_formula(r, CI["q_node"], f"={C['hh']}{er}*参数设置与汇总!$C${PR['q_per_hh_ls']}", fmt_f4)
        ws_main.write_formula(
            r, CI["q_pipe"],
            f"=SUMIFS(${C['q_node']}${FIRST_ROW}:${C['q_node']}${LAST_ROW},${C['tin']}${FIRST_ROW}:${C['tin']}${LAST_ROW},\">=\"&{C['tin']}{er},${C['tin']}${FIRST_ROW}:${C['tin']}${LAST_ROW},\"<=\"&{C['tout']}{er})",
            fmt_f4,
        )
        ws_main.write_formula(r, CI["hgl_u"], f"=INDEX({hgl_v_rng},MATCH({C['u_node']}{er},{v_node_rng},0))", fmt_f3)
        ws_main.write_formula(r, CI["fh_u"], f"=INDEX({fh_v_rng},MATCH({C['u_node']}{er},{v_node_rng},0))", fmt_f2)
        ws_main.write_formula(r, CI["p_ref"], f"=MAX({C['fh_u']}{er},{C['hgl_u']}{er}-{C['pipe_elev']}{er})", fmt_f2)
        ws_main.write(r, CI["sdr_manual"], sdr_manual_cell, fmt_adj if ov_sdr_manual else fmt_input_txt)
        ws_main.write_formula(
            r, CI["sdr_calc"],
            f"=IF({C['sdr_manual']}{er}<>\"\",{C['sdr_manual']}{er},IF({C['p_ref']}{er}>参数设置与汇总!$C${PR['p_thresh']},参数设置与汇总!$C${PR['high_sdr']},参数设置与汇总!$C${PR['default_sdr']}))",
            fmt_txt,
        )
        ws_main.write_formula(
            r, CI["wall_e"],
            f"=INDEX(国标管径壁厚表!$B$5:$F$33,MATCH({C['de']}{er},国标管径壁厚表!$A$5:$A$33,0),MATCH({C['sdr_calc']}{er},国标管径壁厚表!$B$4:$F$4,0))",
            fmt_f2,
        )
        ws_main.write_formula(r, CI["di_mm"], f"={C['de']}{er}-2*{C['wall_e']}{er}", fmt_f2)
        ws_main.write_formula(r, CI["vel"], f"=IF({C['q_pipe']}{er}<=0,0,({C['q_pipe']}{er}/1000)/(PI()*(({C['di_mm']}{er}/1000)/2)^2))", fmt_f3)
        ws_main.write_formula(
            r, CI["vel_status"],
            f"=IF({C['q_pipe']}{er}<=0,\"无流量\",IF({C['vel']}{er}<参数设置与汇总!$C${PR['vel_min']},\"偏低(<\"&参数设置与汇总!$C${PR['vel_min']}&\")\",IF({C['vel']}{er}>参数设置与汇总!$C${PR['vel_max']},\"偏高(>\"&参数设置与汇总!$C${PR['vel_max']}&\")\",\"经济(\"&参数设置与汇总!$C${PR['vel_min']}&\"~\"&参数设置与汇总!$C${PR['vel_max']} &\")\")))",
            fmt_txt,
        )
        ws_main.write_formula(
            r, CI["hf"],
            f"=IF({C['q_pipe']}{er}<=0,0,10.67*{C['center_len']}{er}*(({C['q_pipe']}{er}/1000)^1.852)/((参数设置与汇总!$C${PR['ch']}^1.852)*(({C['di_mm']}{er}/1000)^4.87)))",
            fmt_f4,
        )
        ws_main.write_formula(r, CI["hj"], f"={C['hf']}{er}*参数设置与汇总!$C${PR['local_coeff']}", fmt_f4)
        ws_main.write_formula(r, CI["hw"], f"={C['hf']}{er}+{C['hj']}{er}", fmt_f4)

        # 节点级减压设施（四态动态公式）
        prv_spec = node_prv_map.get(v_idx, {"mode": "none", "value": 0.0})
        prv_mode_xl = PRV_MODE_TO_EXCEL[prv_spec["mode"]]
        prv_val = float(prv_spec["value"])
        ws_main.write(r, CI["prv_mode"], prv_mode_xl, fmt_adj if prv_mode_xl != "无" else fmt_input_txt)
        ws_main.write(r, CI["prv_set"], prv_val, fmt_input_f2)

        pm_c = f"{C['prv_mode']}{er}"
        pv_c = f"{C['prv_set']}{er}"
        h_in_d = f"({C['hgl_u']}{er}-{C['hw']}{er})"
        pe_c = f"{C['pipe_elev']}{er}"
        ge_c = f"{C['elev']}{er}"

        ws_main.write_formula(
            r, CI["prv_status"],
            f"=IF({pm_c}=\"无\",\"-\",IF({pm_c}=\"定出口水头\",IF({h_in_d}>({pe_c}+{pv_c}),\"正常减压\",\"入口不足(全开)\"),IF({pm_c}=\"固定压降\",IF({pv_c}>0,\"正常减压\",\"-\"),IF({pm_c}=\"减压池\",IF({h_in_d}>=({ge_c}+{pv_c}),\"减压池重置\",\"入口不足(全开)\"),\"-\"))))",
            fmt_txt,
        )
        ws_main.write_formula(r, CI["prv_drop"], f"={h_in_d}-{C['hgl_v']}{er}", fmt_f3)
        ws_main.write_formula(
            r, CI["hgl_v"],
            f"=IF({pm_c}=\"定出口水头\",MIN({h_in_d},{pe_c}+{pv_c}),IF({pm_c}=\"固定压降\",{h_in_d}-{pv_c},IF({pm_c}=\"减压池\",MIN({h_in_d},{ge_c}+{pv_c}),{h_in_d})))",
            fmt_f3,
        )
        ws_main.write_formula(r, CI["fh_v"], f"={C['hgl_v']}{er}-{pe_c}", fmt_f2)
        ws_main.write_formula(r, CI["gfh_v"], f"={C['hgl_v']}{er}-{ge_c}", fmt_f2)

        # 静水压标高 & 静自由水头（Q=0, hw=0，减压设施同样生效截断，无循环引用）
        h_u_sta = f"INDEX({hgl_sta_rng},MATCH({C['u_node']}{er},{v_node_rng},0))"
        ws_main.write_formula(
            r, CI["hgl_sta"],
            f"=IF({pm_c}=\"定出口水头\",MIN({h_u_sta},{pe_c}+{pv_c}),IF({pm_c}=\"固定压降\",{h_u_sta}-{pv_c},IF({pm_c}=\"减压池\",MIN({h_u_sta},{ge_c}+{pv_c}),{h_u_sta})))",
            fmt_f3,
        )
        ws_main.write_formula(r, CI["fh_sta"], f"={C['hgl_sta']}{er}-{pe_c}", fmt_f2)

        # 水力状态校核（与 engine/hydraulics.py 完全一致：负压同时检查减压前与减压后，超压检查管内上游与减压前）
        ws_main.write_formula(
            r, CI["status"],
            f"=IF(OR({C['fh_v']}{er}<0,({h_in_d}-{pe_c})<0),\"负压警告\",IF(MAX({h_in_d}-{pe_c},{C['fh_u']}{er})>INDEX(国标管径壁厚表!$B$3:$F$3,1,MATCH({C['sdr_calc']}{er},国标管径壁厚表!$B$4:$F$4,0))*100,\"超公称压力\",\"正常\"))",
            fmt_txt,
        )

    # 主表条件格式
    ws_main.conditional_format(f"{C['fh_v']}{FIRST_ROW}:{C['fh_v']}{LAST_ROW}", {"type": "cell", "criteria": "<", "value": 0, "format": cf_red})
    ws_main.conditional_format(f"{C['fh_sta']}{FIRST_ROW}:{C['fh_sta']}{LAST_ROW}", {"type": "cell", "criteria": "<", "value": 0, "format": cf_red})
    ws_main.conditional_format(f"{C['status']}{FIRST_ROW}:{C['status']}{LAST_ROW}", {"type": "cell", "criteria": "equal to", "value": '"负压警告"', "format": cf_red})
    ws_main.conditional_format(f"{C['status']}{FIRST_ROW}:{C['status']}{LAST_ROW}", {"type": "cell", "criteria": "equal to", "value": '"超公称压力"', "format": cf_orange})
    ws_main.conditional_format(f"{C['prv_status']}{FIRST_ROW}:{C['prv_status']}{LAST_ROW}", {"type": "cell", "criteria": "equal to", "value": '"正常减压"', "format": cf_purple})
    ws_main.conditional_format(f"{C['prv_status']}{FIRST_ROW}:{C['prv_status']}{LAST_ROW}", {"type": "cell", "criteria": "equal to", "value": '"减压池重置"', "format": cf_purple})
    ws_main.conditional_format(f"{C['prv_status']}{FIRST_ROW}:{C['prv_status']}{LAST_ROW}", {"type": "cell", "criteria": "equal to", "value": '"入口不足(全开)"', "format": cf_orange})
    ws_main.conditional_format(f"{C['vel_status']}{FIRST_ROW+1}:{C['vel_status']}{LAST_ROW}", {"type": "text", "criteria": "begins with", "value": "经济", "format": cf_green})
    ws_main.conditional_format(f"{C['vel_status']}{FIRST_ROW+1}:{C['vel_status']}{LAST_ROW}", {"type": "text", "criteria": "begins with", "value": "偏低", "format": cf_orange})
    ws_main.conditional_format(f"{C['vel_status']}{FIRST_ROW+1}:{C['vel_status']}{LAST_ROW}", {"type": "text", "criteria": "begins with", "value": "偏高", "format": cf_red})
    ws_main.conditional_format(f"{C['vel_status']}{FIRST_ROW+1}:{C['vel_status']}{LAST_ROW}", {"type": "cell", "criteria": "equal to", "value": '"无流量"', "format": cf_gray})
    ws_main.freeze_panes(4, 6)
    ws_main.autofilter(3, 0, LAST_ROW - 1, len(main_cols) - 1)

    # =========================================================================
    # Sheet 4: 末端水力校核表
    # =========================================================================
    leaf_cols = [
        ("序号", 7),
        ("末端节点编号", 15),
        ("所属管线", 11),
        ("分叉所属父管线", 14),
        ("末端桩号", 16),
        ("地面高程 (m)", 14),
        ("管中心高程 (m)", 15),
        ("末端户数 (户)", 13),
        ("末端需水量 (L/s)", 15),
        ("末端动水压标高 (m)", 16),
        ("末端动自由水头 (m)", 16),
        ("地面动自由水头 (m)", 16),
        ("末端静自由水头 (m)", 16),
        ("达标判定", 18),
        ("相对起点水头差 (m)", 18),
    ]
    ws_leaf.write("A1", f"山区示范村供水管网 — {len(leaves)} 个末端节点水力校核表（动/静双工况实时联动）", fmt_title)
    ws_leaf.write("A2", "达标判别标准：管道中心动自由水头在 [下限, 上限] 为达标（绿），< 下限为水头不足（红），> 上限为水头偏高（橙）；同步联动静自由水头。", fmt_txt_l)
    ws_leaf.set_row(3, 28)
    for idx, (title, width) in enumerate(leaf_cols):
        ws_leaf.write(3, idx, title, fmt_hdr)
        ws_leaf.set_column(idx, idx, width)

    ordered_leaves = [int(pipes_by_pi[pi]["v_dir"]) for pi in ordered_pis if int(pipes_by_pi[pi]["v_dir"]) in leaves]
    LEAF_FIRST = 5
    LEAF_LAST = LEAF_FIRST + len(ordered_leaves) - 1
    m_vnode = f"水力计算主表!${C['v_node']}${FIRST_ROW}:${C['v_node']}${LAST_ROW}"

    for idx, li in enumerate(ordered_leaves, 1):
        r = 3 + idx
        er = r + 1
        nn = nodes[li]["node_number"]
        ws_leaf.write(r, 0, idx, fmt_int)
        ws_leaf.write(r, 1, nn, fmt_txt)
        ws_leaf.write_formula(r, 2, f"=INDEX(水力计算主表!${C['line_name']}${FIRST_ROW}:${C['line_name']}${LAST_ROW},MATCH(B{er},{m_vnode},0))", fmt_txt)
        ws_leaf.write_formula(r, 3, f"=INDEX(水力计算主表!${C['parent_line']}${FIRST_ROW}:${C['parent_line']}${LAST_ROW},MATCH(B{er},{m_vnode},0))", fmt_txt)
        ws_leaf.write_formula(r, 4, f"=INDEX(水力计算主表!${C['end_sta']}${FIRST_ROW}:${C['end_sta']}${LAST_ROW},MATCH(B{er},{m_vnode},0))", fmt_txt)
        ws_leaf.write_formula(r, 5, f"=INDEX(水力计算主表!${C['elev']}${FIRST_ROW}:${C['elev']}${LAST_ROW},MATCH(B{er},{m_vnode},0))", fmt_f3)
        ws_leaf.write_formula(r, 6, f"=INDEX(水力计算主表!${C['pipe_elev']}${FIRST_ROW}:${C['pipe_elev']}${LAST_ROW},MATCH(B{er},{m_vnode},0))", fmt_f4)
        ws_leaf.write_formula(r, 7, f"=INDEX(水力计算主表!${C['hh']}${FIRST_ROW}:${C['hh']}${LAST_ROW},MATCH(B{er},{m_vnode},0))", fmt_int)
        ws_leaf.write_formula(r, 8, f"=INDEX(水力计算主表!${C['q_node']}${FIRST_ROW}:${C['q_node']}${LAST_ROW},MATCH(B{er},{m_vnode},0))", fmt_f4)
        ws_leaf.write_formula(r, 9, f"=INDEX(水力计算主表!${C['hgl_v']}${FIRST_ROW}:${C['hgl_v']}${LAST_ROW},MATCH(B{er},{m_vnode},0))", fmt_f3)
        ws_leaf.write_formula(r, 10, f"=INDEX(水力计算主表!${C['fh_v']}${FIRST_ROW}:${C['fh_v']}${LAST_ROW},MATCH(B{er},{m_vnode},0))", fmt_f2)
        ws_leaf.write_formula(r, 11, f"=INDEX(水力计算主表!${C['gfh_v']}${FIRST_ROW}:${C['gfh_v']}${LAST_ROW},MATCH(B{er},{m_vnode},0))", fmt_f2)
        ws_leaf.write_formula(r, 12, f"=INDEX(水力计算主表!${C['fh_sta']}${FIRST_ROW}:${C['fh_sta']}${LAST_ROW},MATCH(B{er},{m_vnode},0))", fmt_f2)
        ws_leaf.write_formula(
            r, 13,
            f"=IF(K{er}<参数设置与汇总!$C${PR['fh_min']},\"水头不足(<\"&参数设置与汇总!$C${PR['fh_min']}&\"m)\",IF(K{er}>参数设置与汇总!$C${PR['fh_max']},\"水头偏高(>\"&参数设置与汇总!$C${PR['fh_max']}&\"m)\",\"达标(\"&参数设置与汇总!$C${PR['fh_min']}&\"~\"&参数设置与汇总!$C${PR['fh_max']}&\"m)\"))",
            fmt_txt,
        )
        ws_leaf.write_formula(r, 14, f"=K{er}-参数设置与汇总!$C${PR['root_fh']}", fmt_f2)

    ws_leaf.conditional_format(f"H{LEAF_FIRST}:H{LEAF_LAST}", {"type": "cell", "criteria": "<=", "value": 0, "format": cf_red})
    ws_leaf.conditional_format(f"K{LEAF_FIRST}:K{LEAF_LAST}", {"type": "cell", "criteria": "<", "value": float(params.get("fh_min", 16.0)), "format": cf_red})
    ws_leaf.conditional_format(f"K{LEAF_FIRST}:K{LEAF_LAST}", {"type": "cell", "criteria": "between", "minimum": float(params.get("fh_min", 16.0)), "maximum": float(params.get("fh_max", 40.0)), "format": cf_green})
    ws_leaf.conditional_format(f"K{LEAF_FIRST}:K{LEAF_LAST}", {"type": "cell", "criteria": ">", "value": float(params.get("fh_max", 40.0)), "format": cf_orange})
    ws_leaf.conditional_format(f"N{LEAF_FIRST}:N{LEAF_LAST}", {"type": "text", "criteria": "begins with", "value": "水头不足", "format": cf_red})
    ws_leaf.conditional_format(f"N{LEAF_FIRST}:N{LEAF_LAST}", {"type": "text", "criteria": "begins with", "value": "达标", "format": cf_green})
    ws_leaf.conditional_format(f"N{LEAF_FIRST}:N{LEAF_LAST}", {"type": "text", "criteria": "begins with", "value": "水头偏高", "format": cf_orange})
    ws_leaf.freeze_panes(4, 2)

    # =========================================================================
    # Sheet 5: 户数归属明细（保留全部原 77 条 + 追加调参户数差额记录使 SUMIF 精确对齐）
    # =========================================================================
    ws_hh.write("A1", "山区示范村供水管网 — 户数数字图层提取、末端下推与调参户数覆盖明细表", fmt_title)
    ws_hh.write(
        "A2",
        f"说明：表一保留全部 {len(hh_items_base)} 处原始 CAD 散户记录，并追加 {len(hh_adj_rows)} 条调参户数差额记录；主表 V 列实时 SUMIF 引用 E 列归属节点。",
        fmt_txt_l,
    )
    ws_hh.merge_range(
        "A3:L3",
        f"表一：散户数归属与调参差额明细（共 {all_hh_rows_cnt} 条，浅蓝底 E 列归属节点可微调，主表实时联动）",
        fmt_sec,
    )
    hh_hdrs = ["序号", "CAD句柄/来源", "原始文本", "户数 (户)", "归属节点编号", "文本X坐标", "文本Y坐标", "归属节点距离 (m)", "归属方式", "归属节点所属管线", "归属节点桩号", "归属核查说明"]
    ws_hh.set_row(3, 26)
    for j, h in enumerate(hh_hdrs):
        ws_hh.write(3, j, h, fmt_hdr)

    for idx, item in enumerate(hh_items_base, 1):
        r = 3 + idx
        er = r + 1
        amode = item.get("assign_mode", "最近节点归属")
        mode_fmt = fmt_txt if amode == "最近节点归属" else (fmt_adj if amode == "末端尾段下推归属" else fmt_warn)
        ws_hh.write(r, 0, idx, fmt_int)
        ws_hh.write(r, 1, item.get("handle", ""), fmt_txt)
        ws_hh.write(r, 2, str(item["hh_count"]), fmt_txt)
        ws_hh.write(r, 3, int(item["hh_count"]), fmt_int)
        ws_hh.write(r, 4, item["node_number"], fmt_input_txt)
        ws_hh.write(r, 5, float(item["x"]), fmt_f3)
        ws_hh.write(r, 6, float(item["y"]), fmt_f3)
        ws_hh.write(r, 7, float(item["dist_m"]), fmt_f2)
        ws_hh.write(r, 8, amode, mode_fmt)
        ws_hh.write_formula(r, 9, f"=INDEX(水力计算主表!${C['line_name']}${FIRST_ROW}:${C['line_name']}${LAST_ROW},MATCH(E{er},{m_vnode},0))", fmt_txt)
        ws_hh.write_formula(r, 10, f"=INDEX(水力计算主表!${C['end_sta']}${FIRST_ROW}:${C['end_sta']}${LAST_ROW},MATCH(E{er},{m_vnode},0))", fmt_txt)
        ws_hh.write(r, 11, item.get("assign_note", ""), fmt_txt_l)

    # 追加调参户数差额记录
    for adj_i, adj in enumerate(hh_adj_rows, 1):
        seq_no = len(hh_items_base) + adj_i
        r = 3 + seq_no
        er = r + 1
        ws_hh.write(r, 0, seq_no, fmt_int)
        ws_hh.write(r, 1, f"SCEN-HH-{adj_i}", fmt_adj)
        ws_hh.write(r, 2, f"调参({adj['delta']:+d})", fmt_adj)
        ws_hh.write(r, 3, int(adj["delta"]), fmt_adj_int)
        ws_hh.write(r, 4, adj["node_number"], fmt_input_txt)
        ws_hh.write(r, 5, adj["x"], fmt_f3)
        ws_hh.write(r, 6, adj["y"], fmt_f3)
        ws_hh.write(r, 7, 0.0, fmt_f2)
        ws_hh.write(r, 8, "调参方案户数覆盖", fmt_adj)
        ws_hh.write_formula(r, 9, f"=INDEX(水力计算主表!${C['line_name']}${FIRST_ROW}:${C['line_name']}${LAST_ROW},MATCH(E{er},{m_vnode},0))", fmt_txt)
        ws_hh.write_formula(r, 10, f"=INDEX(水力计算主表!${C['end_sta']}${FIRST_ROW}:${C['end_sta']}${LAST_ROW},MATCH(E{er},{m_vnode},0))", fmt_txt)
        ws_hh.write(r, 11, f"工作台调参覆盖：基准 {adj['old_hh']} 户 -> 调整为 {adj['new_hh']} 户（差额 {adj['delta']:+d} 户）", fmt_txt_l)

    tot_r = HH_LAST
    ws_hh.write(tot_r, 0, "合计", fmt_total_txt)
    ws_hh.write(tot_r, 1, "-", fmt_total_txt)
    ws_hh.write_formula(tot_r, 2, f"=COUNTA(B{HH_FIRST}:B{HH_LAST})&\"条\"", fmt_total_txt)
    ws_hh.write_formula(tot_r, 3, f"=SUM(D{HH_FIRST}:D{HH_LAST})", fmt_total)
    ws_hh.merge_range(
        tot_r, 4, tot_r, 11,
        f"原始 {len(hh_items_base)} 处（基准 {base_total_hh} 户） + 调参差额 {len(hh_adj_rows)} 条 = 当前总户数 {hyd_dyn['summary']['total_hh']} 户",
        fmt_txt_l,
    )

    t2_sec_row = CUM_HDR_ROW - 2
    ws_hh.merge_range(t2_sec_row, 0, t2_sec_row, 11, f"表二：{len(hh_cum_items)} 处带 .00 沿线累计户数标注位置与树状欧拉序累加对比验证", fmt_sec)
    cum_hdrs = ["序号", "CAD句柄", "CAD累计标注", "标注累计户数", "文本X坐标", "文本Y坐标", "对比节点编号", "距对比节点 (m)", "树状累加户数(公式)", "差值(树状-标注)", "对比结论", "校验说明"]
    ws_hh.set_row(CUM_HDR_ROW - 1, 26)
    for j, h in enumerate(cum_hdrs):
        ws_hh.write(CUM_HDR_ROW - 1, j, h, fmt_hdr2)

    m_tin = f"水力计算主表!${C['tin']}${FIRST_ROW}:${C['tin']}${LAST_ROW}"
    m_tout = f"水力计算主表!${C['tout']}${FIRST_ROW}:${C['tout']}${LAST_ROW}"
    m_hh = f"水力计算主表!${C['hh']}${FIRST_ROW}:${C['hh']}${LAST_ROW}"

    for idx, citem in enumerate(hh_cum_items, 1):
        r = (CUM_HDR_ROW - 1) + idx
        er = r + 1
        ws_hh.write(r, 0, idx, fmt_int)
        ws_hh.write(r, 1, citem.get("handle", ""), fmt_txt)
        ws_hh.write(r, 2, citem.get("cum_text", ""), fmt_txt)
        ws_hh.write(r, 3, int(round(citem["cum_val"])), fmt_int)
        ws_hh.write(r, 4, float(citem["x"]), fmt_f3)
        ws_hh.write(r, 5, float(citem["y"]), fmt_f3)
        ws_hh.write(r, 6, citem["ref_node_number"], fmt_txt)
        ws_hh.write(r, 7, float(citem["ref_dist_m"]), fmt_f2)
        ws_hh.write_formula(r, 8, f"=SUMIFS({m_hh},{m_tin},\">=\"&INDEX({m_tin},MATCH(G{er},{m_vnode},0)),{m_tin},\"<=\"&INDEX({m_tout},MATCH(G{er},{m_vnode},0)))", fmt_int)
        ws_hh.write_formula(r, 9, f"=I{er}-D{er}", fmt_int)
        ws_hh.write_formula(r, 10, f"=IF(J{er}=0,\"完全一致\",IF(ABS(J{er})<=15,\"局部归属边界小差异\",\"差异较大(待核)\"))", fmt_txt)
        ws_hh.write(r, 11, citem.get("match_note", ""), fmt_txt_l)

    if hh_cum_items:
        ws_hh.conditional_format(f"K{CUM_FIRST}:K{CUM_LAST}", {"type": "cell", "criteria": "equal to", "value": '"完全一致"', "format": cf_green})
        ws_hh.conditional_format(f"K{CUM_FIRST}:K{CUM_LAST}", {"type": "cell", "criteria": "equal to", "value": '"局部归属边界小差异"', "format": cf_orange})
        ws_hh.conditional_format(f"K{CUM_FIRST}:K{CUM_LAST}", {"type": "cell", "criteria": "equal to", "value": '"差异较大(待核)"', "format": cf_red})

    for j, w in enumerate([8, 14, 14, 12, 15, 14, 14, 15, 18, 15, 16, 48]):
        ws_hh.set_column(j, j, w)
    ws_hh.freeze_panes(4, 2)

    # =========================================================================
    # Sheet 1: 参数设置与汇总（全部统计指标跨表全动态公式）
    # =========================================================================
    ws_param.write("A1", f"山区示范村供水管网水力计算 — 参数设置与全网汇总仪表盘（回灌版 · {mode_desc}）", fmt_title)
    ws_param.merge_range("A3:D3", "一、水力计算全局参数与水量折算（浅蓝底为可调输入项）", fmt_sec)
    ws_param.write(3, 0, "序号", fmt_hdr)
    ws_param.write(3, 1, "参数名称", fmt_hdr)
    ws_param.write(3, 2, "参数值", fmt_hdr)
    ws_param.write(3, 3, "单位 / 说明", fmt_hdr)

    formula_map: Dict[str, str] = {
        "root_elev": f"=INDEX(水力计算主表!{C['elev']}{FIRST_ROW}:{C['elev']}{LAST_ROW},1)",
        "root_pipe_elev": f"=INDEX(水力计算主表!{C['pipe_elev']}{FIRST_ROW}:{C['pipe_elev']}{LAST_ROW},1)",
        "root_fh": f"=INDEX(水力计算主表!{C['fh_v']}{FIRST_ROW}:{C['fh_v']}{LAST_ROW},1)",
        "total_hh": f"=SUM(水力计算主表!{C['hh']}{FIRST_ROW}:{C['hh']}{LAST_ROW})",
        "pop_per_hh": (
            f"={float(params['pop_per_hh'])}"
            if params.get("pop_per_hh") is not None
            else f"=C{PR['population']}/C{PR['base_total_hh']}"
        ),
        "eff_population": f"=C{PR['pop_per_hh']}*C{PR['total_hh']}",
        "q_day": f"=C{PR['eff_population']}*C{PR['quota']}*(1+C{PR['leak_rate']})*(1+C{PR['unforeseen']})/1000",
        "q_avg_h": f"=C{PR['q_day']}/24",
        "q_per_hh_ls": f"=(C{PR['pop_per_hh']}*C{PR['quota']}*(1+C{PR['leak_rate']})*(1+C{PR['unforeseen']})*C{PR['kh']})/86400",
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
        (1, "全网节点总数", f"=COUNTA(水力计算主表!{C['v_node']}{FIRST_ROW}:{C['v_node']}{LAST_ROW})", fmt_int, f"个（含 {len(leaves)} 个末端）"),
        (2, "全网管段总数", f"=COUNTIF(水力计算主表!{C['u_node']}{FIRST_ROW}:{C['u_node']}{LAST_ROW},\"<>-\")", fmt_int, "段（树状零环路拓扑）"),
        (3, f"主管总长（至 {main_line['end_node']}）", f"=SUMIF(水力计算主表!{C['line_name']}{FIRST_ROW}:{C['line_name']}{LAST_ROW},\"主管\",水力计算主表!{C['center_len']}{FIRST_ROW}:{C['center_len']}{LAST_ROW})", fmt_f2, f"m（共 {main_line['seg_count']} 段主管中心距累加）"),
        (4, "全网管道中心距总长", f"=SUM(水力计算主表!{C['center_len']}{FIRST_ROW}:{C['center_len']}{LAST_ROW})", fmt_f2, "m（用于桩号与沿程水损计算）"),
        (5, "全网多段线几何净长", f"=SUM(水力计算主表!{C['geom_len']}{FIRST_ROW}:{C['geom_len']}{LAST_ROW})", fmt_f2, "m（CAD LWPOLYLINE 净长之和）"),
        (6, "全网归属总户数校验", f"=SUM(水力计算主表!{C['hh']}{FIRST_ROW}:{C['hh']}{LAST_ROW})", fmt_int, "户（主表实时 SUMIF 联动）"),
        (7, "零户数末端节点数 (hh=0)", f"=COUNTIF(末端水力校核表!H{LEAF_FIRST}:H{LEAF_LAST},\"<=0\")", fmt_int, "个"),
        (8, "全网最高日最高时总流量", f"=SUM(水力计算主表!{C['q_node']}{FIRST_ROW}:{C['q_node']}{LAST_ROW})", fmt_f3, "L/s"),
        (9, "选用 SDR11 管段数", f"=COUNTIF(水力计算主表!{C['sdr_calc']}{FIRST_ROW}:{C['sdr_calc']}{LAST_ROW},\"SDR11\")", fmt_int, "段（1.6 MPa 承压管段）"),
        (10, "沿线动压负压节点数 (<0m)", f"=COUNTIF(水力计算主表!{C['fh_v']}{FIRST_ROW}:{C['fh_v']}{LAST_ROW},\"<0\")", fmt_int, "个（<0m 时主表标红警告）"),
        (11, "沿线静压负压节点数 (<0m)", f"=COUNTIF(水力计算主表!{C['fh_sta']}{FIRST_ROW}:{C['fh_sta']}{LAST_ROW},\"<0\")", fmt_int, "个（静水压零流量复核）"),
        (12, "配置减压设施节点数", f"=COUNTIF(水力计算主表!{C['prv_mode']}{FIRST_ROW}:{C['prv_mode']}{LAST_ROW},\"<>无\")", fmt_int, "处（含定出口/固定压降/减压池）"),
        (13, "减压生效节点数(动压)", f"=COUNTIF(水力计算主表!{C['prv_status']}{FIRST_ROW}:{C['prv_status']}{LAST_ROW},\"正常减压\")+COUNTIF(水力计算主表!{C['prv_status']}{FIRST_ROW}:{C['prv_status']}{LAST_ROW},\"减压池重置\")", fmt_int, "处"),
        (14, "减压阀入口不足(全开)数", f"=COUNTIF(水力计算主表!{C['prv_status']}{FIRST_ROW}:{C['prv_status']}{LAST_ROW},\"入口不足(全开)\")", fmt_int, "处"),
        (15, "经济流速管段数", f"=COUNTIF(水力计算主表!{C['vel_status']}{FIRST_ROW+1}:{C['vel_status']}{LAST_ROW},\"经济(\"&C{PR['vel_min']}&\"~\"&C{PR['vel_max']}&\")\")", fmt_int, "段（标绿）"),
        (16, "偏低流速管段数", f"=COUNTIF(水力计算主表!{C['vel_status']}{FIRST_ROW+1}:{C['vel_status']}{LAST_ROW},\"偏低(<\"&C{PR['vel_min']}&\")\")", fmt_int, "段（标橙）"),
        (17, "偏高流速管段数", f"=COUNTIF(水力计算主表!{C['vel_status']}{FIRST_ROW+1}:{C['vel_status']}{LAST_ROW},\"偏高(>\"&C{PR['vel_max']}&\")\")", fmt_int, "段（标红）"),
        (18, "无流量管段数 (Q=0)", f"=COUNTIF(水力计算主表!{C['vel_status']}{FIRST_ROW+1}:{C['vel_status']}{LAST_ROW},\"无流量\")", fmt_int, "段"),
        (19, "全网动自由水头最小值", f"=MIN(水力计算主表!{C['fh_v']}{FIRST_ROW}:{C['fh_v']}{LAST_ROW})", fmt_f2, "m（全网 350 节点最小动水头）"),
        (20, "全网动自由水头最大值", f"=MAX(水力计算主表!{C['fh_v']}{FIRST_ROW}:{C['fh_v']}{LAST_ROW})", fmt_f2, "m"),
        (21, "全网静自由水头最大值", f"=MAX(水力计算主表!{C['fh_sta']}{FIRST_ROW}:{C['fh_sta']}{LAST_ROW})", fmt_f2, "m（静水压最大承压校核）"),
        (22, "最不利末端自由水头", f"=MIN(末端水力校核表!K{LEAF_FIRST}:K{LEAF_LAST})", fmt_f2, "m（精确引用末端水力校核表）"),
        (23, "末端动自由水头最大值", f"=MAX(末端水力校核表!K{LEAF_FIRST}:K{LEAF_LAST})", fmt_f2, "m"),
        (24, "末端静自由水头最大值", f"=MAX(末端水力校核表!M{LEAF_FIRST}:M{LEAF_LAST})", fmt_f2, "m"),
        (25, "末端达标节点数", f"=COUNTIF(末端水力校核表!N{LEAF_FIRST}:N{LEAF_LAST},\"达标*\")", fmt_int, "个"),
        (26, "末端水头不足数", f"=COUNTIF(末端水力校核表!N{LEAF_FIRST}:N{LEAF_LAST},\"水头不足*\")", fmt_int, "个"),
        (27, "末端水头偏高数", f"=COUNTIF(末端水力校核表!N{LEAF_FIRST}:N{LEAF_LAST},\"水头偏高*\")", fmt_int, "个"),
        (28, "超公称压力管段数", f"=COUNTIF(水力计算主表!{C['status']}{FIRST_ROW+1}:{C['status']}{LAST_ROW},\"超公称压力\")", fmt_int, "段"),
    ]
    for idx, (seq, name, formula, ffmt, note) in enumerate(summary_rows):
        r = 4 + idx
        ws_param.write(r, 5, seq, fmt_int)
        ws_param.write(r, 6, name, fmt_txt_l)
        ws_param.write_formula(r, 7, formula, ffmt)
        ws_param.write(r, 8, note, fmt_txt_l)

    sec3_r = max(4 + len(param_defs), 4 + len(summary_rows)) + 2
    ws_param.merge_range(sec3_r, 0, sec3_r, 8, "三、基准数据质量、回灌溯源与计算模式说明", fmt_sec)
    qa_items = [
        ("基准指纹与导出模式", f"baseline_hash = {bundle_hash}；计算模式 = {mode_desc}；本次调参改动共 {len(change_records)} 项（详见《调参方案与水锤初筛》）。"),
        ("动/静双工况与减压公式", "主表 AK~AN 列实现四态节点减压（无 / 定出口水头 / 固定压降 / 减压池）全动态公式，AR~AS 列同步计算零流量静水压标高与静自由水头。"),
        ("GCD 三角网高程精度", f"349 个 CAD 给水节点具备实测地面高程，补充末端 JS-116末端 由 2,314 点 GCD + 349 节点 TIN 插值（CV 最大误差 {interp_info.get('cv_max', 0.0):.3f} m）。"),
        ("户数联动机制", f"原 {len(hh_items_base)} 处散户记录保持完整，调参改动户数在《户数归属明细》表尾以差额行体现，主表 SUMIF 实时汇总完全一致。"),
    ]
    for idx, (k, v) in enumerate(qa_items):
        r = sec3_r + 1 + idx
        ws_param.write(r, 0, idx + 1, fmt_int)
        ws_param.write(r, 1, k, fmt_txt_l)
        ws_param.merge_range(r, 2, r, 8, v, fmt_txt_l)

    sec4_r = sec3_r + len(qa_items) + 2
    ws_param.merge_range(sec4_r, 0, sec4_r, 8, f"四、主/支管拓扑分解一览表（共 {len(lines_meta)} 条管线）", fmt_sec)
    line_hdrs = ["管线编号", "父管线", "分叉处父管线桩号", "起点节点", "末端节点", "管段数", "管线总长(m)", "末端动自由水头(m)", "末端达标判定"]
    for j, h in enumerate(line_hdrs):
        ws_param.write(sec4_r + 1, j, h, fmt_hdr)
    for idx, lm in enumerate(lines_meta):
        r = sec4_r + 2 + idx
        er = r + 1
        ws_param.write(r, 0, lm["line_name"], fmt_txt)
        ws_param.write(r, 1, lm["parent_line"], fmt_txt)
        ws_param.write(r, 2, lm["fork_station_str"], fmt_txt)
        ws_param.write(r, 3, lm["start_node"], fmt_txt)
        ws_param.write(r, 4, lm["end_node"], fmt_txt)
        ws_param.write_formula(r, 5, f"=COUNTIF(水力计算主表!{C['line_name']}{FIRST_ROW}:{C['line_name']}{LAST_ROW},A{er})", fmt_int)
        ws_param.write_formula(r, 6, f"=SUMIF(水力计算主表!{C['line_name']}{FIRST_ROW}:{C['line_name']}{LAST_ROW},A{er},水力计算主表!{C['center_len']}{FIRST_ROW}:{C['center_len']}{LAST_ROW})", fmt_f2)
        ws_param.write_formula(r, 7, f"=INDEX(末端水力校核表!K{LEAF_FIRST}:K{LEAF_LAST},MATCH(E{er},末端水力校核表!B{LEAF_FIRST}:B{LEAF_LAST},0))", fmt_f2)
        ws_param.write_formula(r, 8, f"=INDEX(末端水力校核表!N{LEAF_FIRST}:N{LEAF_LAST},MATCH(E{er},末端水力校核表!B{LEAF_FIRST}:B{LEAF_LAST},0))", fmt_txt)

    ws_param.set_column("A:A", 11)
    ws_param.set_column("B:B", 26)
    ws_param.set_column("C:C", 18)
    ws_param.set_column("D:D", 46)
    ws_param.set_column("E:E", 14)
    ws_param.set_column("F:F", 10)
    ws_param.set_column("G:G", 26)
    ws_param.set_column("H:H", 16)
    ws_param.set_column("I:I", 40)

    # =========================================================================
    # Sheet 6: 待复核异常清单（严格延续 V2 结构，缺失原件辅助字段时优雅降级）
    # =========================================================================
    ws_anom.write("A1", "山区示范村供水管网 — 待复核异常清单（拓扑继承管段 + DN40笔误对照 + 补充末端高程插值及偏移标注）", fmt_title)

    unlabeled_pis = [pi for pi in ordered_pis if pipes_by_pi[pi].get("de_source") == "拓扑继承(待核)"]
    ws_anom.merge_range("A3:J3", f"表一：无直接管径标注、经拓扑继承补全管径的管段清单（共 {len(unlabeled_pis)} 段）", fmt_sec)
    t1_hdrs = ["序号", "CAD句柄", "所属管线", "起点节点", "终点节点", "终点桩号", "中心距长度(m)", "原继承管径De(mm)", "管径来源", "继承依据与复核建议"]
    ws_anom.set_row(3, 26)
    for j, h in enumerate(t1_hdrs):
        ws_anom.write(3, j, h, fmt_hdr)
    for idx, pi in enumerate(unlabeled_pis, 1):
        p = pipes_by_pi[pi]
        r = 3 + idx
        ws_anom.write(r, 0, idx, fmt_int)
        ws_anom.write(r, 1, p.get("handle", ""), fmt_txt)
        ws_anom.write(r, 2, p.get("line_name", ""), fmt_txt)
        ws_anom.write(r, 3, nodes[int(p["u_dir"])]["node_number"], fmt_txt)
        ws_anom.write(r, 4, nodes[int(p["v_dir"])]["node_number"], fmt_txt)
        ws_anom.write(r, 5, p.get("end_sta_str", ""), fmt_txt)
        ws_anom.write(r, 6, float(p["center_len"]), fmt_f2)
        ws_anom.write(r, 7, int(p["de"]), fmt_int)
        ws_anom.write(r, 8, p.get("de_source", ""), fmt_warn)
        ws_anom.write(r, 9, inherit_notes.get(pi, ""), fmt_txt_l)

    dn40_pis = [pi for pi in ordered_pis if pipes_by_pi[pi].get("is_dn40_typo")]
    t2_sec_row = 4 + len(unlabeled_pis) + 2
    ws_anom.merge_range(t2_sec_row, 0, t2_sec_row, 10, f"表二：DN40 标注（按 De40 计）及上下游相邻管径对照复核清单（共 {len(dn40_pis)} 段）", fmt_sec)
    t2_hdr_row = t2_sec_row + 1
    ws_anom.set_row(t2_hdr_row, 26)
    t2_hdrs = ["序号", "CAD句柄", "所属管线", "起点节点", "终点节点", "终点桩号", "CAD原文标注", "XDATA管径", "基准管径De(mm)", "上下游相邻管径", "复核说明"]
    for j, h in enumerate(t2_hdrs):
        ws_anom.write(t2_hdr_row, j, h, fmt_hdr2)

    for idx, pi in enumerate(dn40_pis, 1):
        p = pipes_by_pi[pi]
        sp = src_pipes_meta.get(pi, {})
        dn_info = dn40_notes.get(pi, {})
        r = t2_hdr_row + idx
        up_s = f"上游:De{dn_info.get('up_de', '-')}"
        dn_des = dn_info.get("dn_des") or []
        dn_s = "下游:" + ("、".join(f"{n}(De{d})" for n, d in dn_des) or "末端")
        ws_anom.write(r, 0, idx, fmt_int)
        ws_anom.write(r, 1, p.get("handle", ""), fmt_txt)
        ws_anom.write(r, 2, p.get("line_name", ""), fmt_txt)
        ws_anom.write(r, 3, nodes[int(p["u_dir"])]["node_number"], fmt_txt)
        ws_anom.write(r, 4, nodes[int(p["v_dir"])]["node_number"], fmt_txt)
        ws_anom.write(r, 5, p.get("end_sta_str", ""), fmt_txt)
        ws_anom.write(r, 6, sp.get("label_text", p.get("label_text", "DN40")), fmt_warn)
        ws_anom.write(r, 7, f"De{sp.get('xdata_dn', p['de'])}", fmt_txt)
        ws_anom.write(r, 8, int(p["de"]), fmt_int)
        ws_anom.write(r, 9, f"{up_s} | {dn_s}", fmt_txt_l)
        ws_anom.write(r, 10, dn_info.get("note", ""), fmt_txt_l)

    t3_sec_row = t2_hdr_row + len(dn40_pis) + 3
    ws_anom.merge_range(t3_sec_row, 0, t3_sec_row, 10, "表三：补充末端节点高程插值核查与 CAD 文字远移配对提示", fmt_sec)
    t3_hdr_row = t3_sec_row + 1
    ws_anom.set_row(t3_hdr_row, 26)
    t3_hdrs = ["序号", "对象名称", "类别", "所属管线", "桩号", "X坐标", "Y坐标", "插值高程(m)", "参考依据", "关键指标", "核查建议"]
    for j, h in enumerate(t3_hdrs):
        ws_anom.write(t3_hdr_row, j, h, fmt_hdr)

    term_node = next((nd for nd in nodes if nd.get("is_interpolated")), None)
    cur_t3_idx = 0
    if term_node is not None:
        cur_t3_idx += 1
        term_pipe = next((pipes_by_pi[pi] for pi in ordered_pis if int(pipes_by_pi[pi]["v_dir"]) == int(term_node["idx"])), None)
        r = t3_hdr_row + cur_t3_idx
        ws_anom.write(r, 0, cur_t3_idx, fmt_int)
        ws_anom.write(r, 1, term_node["node_number"], fmt_txt)
        ws_anom.write(r, 2, term_node.get("well_type", "补充末端(无井)"), fmt_warn)
        ws_anom.write(r, 3, term_pipe.get("line_name", "") if term_pipe else "-", fmt_txt)
        ws_anom.write(r, 4, term_pipe.get("end_sta_str", "") if term_pipe else "-", fmt_txt)
        ws_anom.write(r, 5, float(term_node["x"]), fmt_f3)
        ws_anom.write(r, 6, float(term_node["y"]), fmt_f3)
        ws_anom.write(r, 7, float(term_node["final_elev"]), fmt_f3)
        ws_anom.write(r, 8, "2,314点GCD+349节点TIN", fmt_txt)
        ws_anom.write(r, 9, f"最近GCD {interp_info.get('nearest_gcd_dist', '-')}m / 三角最大边 {interp_info.get('tri_max_edge', '-')}m", fmt_txt_l)
        ws_anom.write(r, 10, f"纯GCD插值亦为 {interp_info.get('pure_gcd_elev', float(term_node['final_elev'])):.3f}m；未强行成环", fmt_txt_l)

    disp_pipes = [pipes_by_pi[pi] for pi in ordered_pis if "远移" in str(pipes_by_pi[pi].get("de_source", ""))]
    for dp in disp_pipes:
        cur_t3_idx += 1
        r2 = t3_hdr_row + cur_t3_idx
        sp = src_pipes_meta.get(int(dp["pi"]), {})
        verts = sp.get("verts") or dp.get("verts")
        px = float(verts[0][0]) if verts else float(nodes[int(dp["u_dir"])]["x"])
        py = float(verts[0][1]) if verts else float(nodes[int(dp["u_dir"])]["y"])
        ws_anom.write(r2, 0, cur_t3_idx, fmt_int)
        ws_anom.write(r2, 1, f"{nodes[int(dp['u_dir'])]['node_number']}->{nodes[int(dp['v_dir'])]['node_number']}", fmt_txt)
        ws_anom.write(r2, 2, "标注文字远移", fmt_warn)
        ws_anom.write(r2, 3, dp.get("line_name", ""), fmt_txt)
        ws_anom.write(r2, 4, dp.get("end_sta_str", ""), fmt_txt)
        ws_anom.write(r2, 5, px, fmt_f3)
        ws_anom.write(r2, 6, py, fmt_f3)
        ws_anom.write(r2, 7, "-", fmt_txt)
        ws_anom.write(r2, 8, f"句柄{sp.get('label_handle', dp.get('handle', '-'))}({sp.get('label_text', '')})", fmt_txt)
        ws_anom.write(r2, 9, f"距管线{sp.get('match_dist', '-')}m / L中心={float(dp['center_len']):.2f}m", fmt_txt_l)
        ws_anom.write(r2, 10, f"CAD文字被拖移至远端，与XDATA(De{dp['de']})一致", fmt_txt_l)

    for j, w in enumerate([7, 15, 13, 14, 14, 15, 16, 15, 22, 30, 48]):
        ws_anom.set_column(j, j, w)
    ws_anom.freeze_panes(4, 2)

    # =========================================================================
    # Sheet 7: 调参方案与水锤初筛
    # =========================================================================
    ws_scen.write("A1", "供水管网 3D 水力工作台 — 调参方案变更明细、压力分区与水锤初筛汇总", fmt_title)
    ws_scen.write("A2", f"基准指纹 baseline_hash: {bundle_hash} | 计算模式: {mode_desc} | 导出时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", fmt_txt_l)

    # 表一：调参改动明细
    ws_scen.merge_range("A4:F4", f"一、本次回灌调参方案改动明细（共 {len(change_records)} 项）", fmt_sec)
    ws_scen.set_row(4, 24)
    for j, h in enumerate(["序号", "改动类别", "目标对象", "基准原值", "调参设定值", "影响与运行状态说明"]):
        ws_scen.write(4, j, h, fmt_hdr)
    if change_records:
        for idx, (cat, tgt, orig_v, new_v, note) in enumerate(change_records, 1):
            r = 4 + idx
            ws_scen.write(r, 0, idx, fmt_int)
            ws_scen.write(r, 1, cat, fmt_adj)
            ws_scen.write(r, 2, tgt, fmt_txt)
            ws_scen.write(r, 3, orig_v, fmt_txt)
            ws_scen.write(r, 4, new_v, fmt_adj)
            ws_scen.write(r, 5, note, fmt_txt_l)
        z_sec_r = 4 + len(change_records) + 2
    else:
        ws_scen.merge_range(5, 0, 5, 5, "纯 V2 基准态（无调参修改，完整保留基准参数与拓扑）", fmt_txt)
        z_sec_r = 8

    # 表二：压力分区与自定义片区汇总
    all_zone_rows: List[Tuple[str, str, str, str, int, int, str]] = []
    for pz in zones["pressure_zones"]:
        all_zone_rows.append((
            "压力分区",
            pz["zone_id"],
            pz["name"],
            f"{pz['prv_node_number']} ({PRV_MODE_LABELS_ZH.get(pz['prv_mode'], pz['prv_mode'])})",
            len(pz["node_idxs"]),
            int(pz["total_hh"]),
            str(pz.get("prv_status", "")),
        ))
    for cz in zones["custom_zones"]:
        all_zone_rows.append((
            "自定义片区",
            cz["zone_id"],
            cz["name"],
            f"多边形({len(cz.get('polygon') or [])}顶点)",
            len(cz["node_idxs"]),
            int(cz["total_hh"]),
            "CAD/外部边界导入",
        ))
    ws_scen.merge_range(z_sec_r, 0, z_sec_r, 6, f"二、压力分区与自定义片区汇总（共 {len(all_zone_rows)} 个分区）", fmt_sec)
    ws_scen.set_row(z_sec_r + 1, 24)
    for j, h in enumerate(["分区图层", "分区编号", "中文片区名称", "控制边界 / 减压节点", "节点数", "覆盖户数(户)", "状态说明"]):
        ws_scen.write(z_sec_r + 1, j, h, fmt_hdr2)
    for idx, (layer_lbl, zid, zname, ctrl, ncnt, hhcnt, note) in enumerate(all_zone_rows, 1):
        r = z_sec_r + 1 + idx
        ws_scen.write(r, 0, layer_lbl, fmt_txt)
        ws_scen.write(r, 1, zid, fmt_txt)
        ws_scen.write(r, 2, zname, fmt_adj if zname != zid else fmt_txt)
        ws_scen.write(r, 3, ctrl, fmt_txt_l)
        ws_scen.write(r, 4, ncnt, fmt_int)
        ws_scen.write(r, 5, hhcnt, fmt_int)
        ws_scen.write(r, 6, note, fmt_txt_l)

    # 表三：水锤压力波速与茹科夫斯基初筛高风险管段汇总
    wh_sec_r = z_sec_r + 1 + max(1, len(all_zone_rows)) + 2
    wh_sum = wh_screen["summary"]
    ws_scen.merge_range(
        wh_sec_r, 0, wh_sec_r, 11,
        f"三、PE100 水锤压力波速与直接关阀茹科夫斯基初筛（波速 {wh_sum['wave_speed_min_ms']}~{wh_sum['wave_speed_max_ms']} m/s | 高风险 {wh_sum['high_risk_count']} 段 | 中风险 {wh_sum['mid_risk_count']} 段 | 低风险 {wh_sum['low_risk_count']} 段）",
        fmt_sec,
    )
    ws_scen.set_row(wh_sec_r + 1, 26)
    wh_hdrs = [
        "排序", "管段(起->终)", "所属管线", "De(mm)", "SDR", "公称耐压(m)",
        "稳态流速(m/s)", "波速a(m/s)", "相长2L/a(s)", "茹科夫斯基升压(m)", "极值水头Hmax(m)", "风险等级与原因",
    ]
    for j, h in enumerate(wh_hdrs):
        ws_scen.write(wh_sec_r + 1, j, h, fmt_hdr)
    for idx, rec in enumerate(wh_screen["top_risk_pipes"], 1):
        r = wh_sec_r + 1 + idx
        lvl = rec["risk_level"]
        lvl_fmt = cf_red if lvl == "高风险" else (cf_orange if lvl == "中风险" else cf_green)
        reasons = "；".join(rec["risk_reasons"]) if rec["risk_reasons"] else "满足初筛承压与防气化安全裕度"
        ws_scen.write(r, 0, idx, fmt_int)
        ws_scen.write(r, 1, f"{rec['u_node']}->{rec['v_node']}", fmt_txt)
        ws_scen.write(r, 2, rec["line_name"], fmt_txt)
        ws_scen.write(r, 3, rec["de_mm"], fmt_int)
        ws_scen.write(r, 4, rec["sdr"], fmt_txt)
        ws_scen.write(r, 5, rec["pn_head_m"], fmt_f2)
        ws_scen.write(r, 6, rec["vel_ms"], fmt_f3)
        ws_scen.write(r, 7, rec["wave_speed_ms"], fmt_f2)
        ws_scen.write(r, 8, rec["phase_time_s"], fmt_f3)
        ws_scen.write(r, 9, rec["delta_h_joukowsky_m"], fmt_f2)
        ws_scen.write(r, 10, rec["h_max_m"], fmt_f2)
        ws_scen.write(r, 11, f"[{lvl}] {reasons}", lvl_fmt)

    # 表四：GB/T 50265-2022 全网阀间水锤过渡过程排查摘要（默认 Ts=3.0s）
    vw_sec_r = wh_sec_r + 1 + max(1, len(wh_screen["top_risk_pipes"])) + 2
    vw_sum = wh_valve_screen["summary"]
    ws_scen.merge_range(
        vw_sec_r, 0, vw_sec_r, 11,
        (
            f"四、GB/T 50265-2022 全网阀间水锤过渡过程排查摘要（默认 Ts=3.0s） | "
            f"阀门井 {vw_sum['total_valve_wells']} 座 | 阀间段 {vw_sum['total_segments']} 段 | "
            f"直接水锤 {vw_sum['direct_hammer_count']} / 间接水锤 {vw_sum['indirect_hammer_count']} | "
            f"不满足规范 {vw_sum['fail_count']} / 预警 {vw_sum['warn_count']} / 满足规范 {vw_sum['pass_count']}"
        ),
        fmt_sec,
    )
    vw_kpi_r = vw_sec_r + 1
    ws_scen.set_row(vw_kpi_r, 22)
    ws_scen.write(vw_kpi_r, 0, "阀间段总数", fmt_total_txt)
    ws_scen.write(vw_kpi_r, 1, int(vw_sum["total_segments"]), fmt_int)
    ws_scen.write(vw_kpi_r, 2, "直接/间接水锤", fmt_total_txt)
    ws_scen.write(vw_kpi_r, 3, f"{vw_sum['direct_hammer_count']} / {vw_sum['indirect_hammer_count']}", fmt_txt)
    ws_scen.write(vw_kpi_r, 4, "不满足规范数", fmt_total_txt)
    ws_scen.write(vw_kpi_r, 5, int(vw_sum["fail_count"]), cf_red if vw_sum["fail_count"] > 0 else cf_green)
    ws_scen.write(vw_kpi_r, 6, "预警(需防护)数", fmt_total_txt)
    ws_scen.write(vw_kpi_r, 7, int(vw_sum["warn_count"]), cf_orange if vw_sum["warn_count"] > 0 else cf_green)
    ws_scen.write(vw_kpi_r, 8, "满足规范数", fmt_total_txt)
    ws_scen.write(vw_kpi_r, 9, int(vw_sum["pass_count"]), cf_green)
    ws_scen.write(vw_kpi_r, 10, "水柱断裂段数", fmt_total_txt)
    ws_scen.write(vw_kpi_r, 11, f"{vw_sum['column_separation_count']} 段（最高 {vw_sum['max_fh_m']:.2f}m / 最低 {vw_sum['min_fh_m']:.2f}m）", cf_red if vw_sum["column_separation_count"] > 0 else fmt_txt_l)

    vw_hdr_r = vw_kpi_r + 1
    ws_scen.set_row(vw_hdr_r, 26)
    vw_hdrs = [
        "排序", "阀间水锤段(上游→下游)", "串联段/总长(m)", "精确相长Tr(s)", "水锤类型",
        "茹科夫斯基升压(m)", "MOC最大升压(m)", "最高自由水头(m)", "最低自由水头(m)",
        "PN利用率(%)", "1.5×P_rated比值", "GB/T 50265判定与说明",
    ]
    for j, h in enumerate(vw_hdrs):
        ws_scen.write(vw_hdr_r, j, h, fmt_hdr2)

    top_vw_segs = wh_valve_screen["segments"][:10]
    if top_vw_segs:
        for idx, rec in enumerate(top_vw_segs, 1):
            r = vw_hdr_r + idx
            rlvl = str(rec["risk_level"])
            rlvl_fmt = cf_red if rlvl == "不满足规范" else (cf_orange if "预警" in rlvl else cf_green)
            ws_scen.write(r, 0, idx, fmt_int)
            ws_scen.write(r, 1, f"{rec['up_valve_number']}->{rec['down_valve_number']}", fmt_txt)
            ws_scen.write(r, 2, f"{rec['pipe_count']}段 / {rec['total_length_m']:.1f}m", fmt_txt)
            ws_scen.write(r, 3, float(rec["phase_time_tr_s"]), fmt_f4)
            ws_scen.write(r, 4, str(rec["hammer_type_zh"]), fmt_txt)
            ws_scen.write(r, 5, float(rec["joukowsky_dh_m"]), fmt_f2)
            ws_scen.write(r, 6, float(rec["moc_max_surge_m"]), fmt_f2)
            ws_scen.write(r, 7, float(rec["max_fh_m"]), fmt_f2)
            ws_scen.write(r, 8, float(rec["min_fh_m"]), fmt_f2)
            ws_scen.write(r, 9, float(rec["max_pn_utilization_pct"]), fmt_f2)
            ws_scen.write(r, 10, float(rec["rated_ratio"]), fmt_f3)
            ws_scen.write(r, 11, f"[{rlvl}] {rec['summary_zh']}", rlvl_fmt)
    else:
        ws_scen.merge_range(vw_hdr_r + 1, 0, vw_hdr_r + 1, 11, "当前管网未识别到相邻阀门井水锤计算段。", fmt_txt_l)

    for j, w in enumerate([10, 22, 16, 16, 18, 36, 16, 14, 14, 16, 16, 40]):
        ws_scen.set_column(j, j, w)
    ws_scen.freeze_panes(5, 2)

    wb.close()

    com_info: Dict[str, Any] = {
        "com_verified": False,
        "com_prog_id": None,
        "formula_error_count": None,
        "max_abs_err": None,
        "max_err_by_col": {},
    }
    if run_com:
        com_info = verify_excel_via_com(out_path, model, hyd_dyn, hyd_sta, tolerance=1e-12)

    return {
        "ok": True,
        "file_path": str(out_path.resolve()),
        "file_name": out_path.name,
        "baseline_hash": bundle_hash,
        "mode": mode,
        "com_verified": com_info["com_verified"],
        "com_prog_id": com_info["com_prog_id"],
        "formula_error_count": com_info["formula_error_count"],
        "max_abs_err": com_info["max_abs_err"],
        "max_err_by_col": com_info["max_err_by_col"],
        "summary": {
            "dynamic": hyd_dyn["summary"],
            "static": hyd_sta["summary"],
            "sheet_count": 7,
            "change_count": len(change_records),
            "water_hammer_summary": wh_sum,
            "valve_water_hammer_summary": vw_sum,
        },
    }
