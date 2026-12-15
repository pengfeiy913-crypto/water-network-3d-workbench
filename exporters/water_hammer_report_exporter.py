"""GB/T 50265-2022 水锤过渡过程专项计算书导出器（Excel 4表 + 结构化 JSON）。

生成专业工程排版《水锤过渡过程计算书（GB/T 50265-2022）》：
1. 工作表 1《水锤工况与规范校核》：工程与选定阀间水锤段参数、操作工况与直接/间接水锤判定、
   MOC 核心瞬态极值、防护前后对比、GB/T 50265-2022 第 8.3.8 / 10.4.1～10.4.4 条逐条合规判定与防护建议；
2. 工作表 2《沿程瞬态压力包络》：spatial_profile 逐断面沿程稳态/最高/最低水压标高与自由水头、
   管材 PN 限值、海拔修正汽化水头、超限标记及沿程压力包络折线图；
3. 工作表 3《阀口压力时程曲线》：valve_time_series 逐时刻开度、阀口水压标高/自由水头、阀口流量、
   上游流量、泄压阀泄流量及阀口水头时程折线图；
4. 工作表 4《全网阀间水锤排查》：batch_screen_valve_segments 全网全部阀间段汇总（含红/黄/绿条件格式高亮）。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import xlsxwriter

WORKBENCH_DIR = Path(__file__).resolve().parent.parent
DEFAULT_EXPORTS_DIR = WORKBENCH_DIR / "exports"

REPORT_SHEET_NAMES: Tuple[str, str, str, str] = (
    "水锤工况与规范校核",
    "沿程瞬态压力包络",
    "阀口压力时程曲线",
    "全网阀间水锤排查",
)


def _safe_filename_part(text: str, fallback: str = "item") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(text or "").strip())
    cleaned = cleaned.strip(". ")
    return cleaned[:48] if cleaned else fallback


def _operation_zh(op: str) -> str:
    return "关闭阀门" if str(op).lower() == "close" else "开启阀门"


def _closure_mode_zh(mode: str, stage1_time_ratio: float, stage1_tau: float, operation: str) -> str:
    if str(mode).lower() == "two_stage":
        if str(operation).lower() == "close":
            return f"两阶段缓闭（前 {stage1_time_ratio * 100:.0f}% 历时快关至开度 τ={stage1_tau:.2f}，后段慢关至全关）"
        return f"两阶段缓开（前 {(1.0 - stage1_time_ratio) * 100:.0f}% 历时慢开至开度 τ={stage1_tau:.2f}，后段快开至全开）"
    return "线性启闭（匀速直线规律）"


def _rated_source_zh(src: str) -> str:
    mapping = {
        "user_specified": "用户显式指定工作压力",
        "steady_fh_up_m": "上游阀门井稳态自由水头（默认）",
        "fallback_down_fh": "下游阀门井稳态自由水头（兜底）",
        "用户指定水泵额定压力": "用户指定水泵额定压力（泵站压力输水模式）",
        "各断面自身稳态工作压力(重力/阀间模式)": "各断面自身稳态工作压力（重力自流/阀间模式）",
    }
    return mapping.get(str(src), str(src or "各断面自身稳态工作压力（重力自流/阀间模式）"))


def _match_node_markers_to_stations(
    stations: List[float],
    node_markers: List[Dict[str, Any]],
) -> Dict[int, str]:
    """将空间剖面上的节点桩号映射到最接近的计算断面索引，便于沿程包络表核对井室位置。"""
    if not stations or not node_markers:
        return {}
    mapping: Dict[int, List[str]] = {}
    for mk in node_markers:
        sta = float(mk.get("station_m", 0.0))
        nn = str(mk.get("node_number", "")).strip()
        wt = str(mk.get("well_type", "")).strip()
        if not nn:
            continue
        best_i = 0
        best_d = abs(stations[0] - sta)
        for i, sv in enumerate(stations):
            d = abs(sv - sta)
            if d < best_d:
                best_d = d
                best_i = i
        tag = f"{nn}({wt})" if wt else nn
        mapping.setdefault(best_i, []).append(tag)
    return {k: " / ".join(v) for k, v in mapping.items()}


def _build_report_summary(
    simulation: Dict[str, Any],
    batch_screening: Optional[Dict[str, Any]],
    fmt: str,
    network_min_time: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], str]:
    seg = simulation.get("segment") or {}
    op_cfg = simulation.get("operation_config") or {}
    mt = simulation.get("metrics") or {}
    comp = simulation.get("compliance") or {}
    batch_sum = (batch_screening or {}).get("summary") or {}

    up_nn = str(seg.get("up_valve_number") or "UP")
    down_nn = str(seg.get("down_valve_number") or "DOWN")
    risk_level = str(comp.get("risk_level") or "-")
    hammer_zh = str(mt.get("hammer_type_zh") or "-")
    max_fh = float(mt.get("max_fh_m", 0.0))
    min_fh = float(mt.get("min_fh_m", 0.0))
    moc_surge = float(mt.get("moc_max_surge_m", 0.0))
    jouk_dh = float(mt.get("joukowsky_dh_m", 0.0))
    tr_s = float(mt.get("phase_time_tr_s", seg.get("phase_time_tr_s", 0.0)))
    ts_s = float(op_cfg.get("action_time_s", 0.0))

    summary_dict: Dict[str, Any] = {
        "standard": "GB/T 50265-2022",
        "format": fmt,
        "up_valve_number": up_nn,
        "down_valve_number": down_nn,
        "pipe_count": int(seg.get("pipe_count", 0)),
        "total_length_m": float(seg.get("total_length_m", 0.0)),
        "phase_time_tr_s": tr_s,
        "action_time_s": ts_s,
        "operation": str(op_cfg.get("operation", "close")),
        "closure_mode": str(op_cfg.get("closure_mode", "linear")),
        "hammer_type": str(mt.get("hammer_type", "")),
        "hammer_type_zh": hammer_zh,
        "joukowsky_dh_m": jouk_dh,
        "moc_max_surge_m": moc_surge,
        "peak_reduction_pct": float(mt.get("peak_reduction_pct", 0.0)),
        "max_fh_m": max_fh,
        "min_fh_m": min_fh,
        "max_pn_utilization_pct": float(mt.get("max_pn_utilization_pct", 0.0)),
        "overall_passed": bool(comp.get("overall_passed", False)),
        "risk_level": risk_level,
        "summary_zh": str(comp.get("summary_zh") or ""),
        "has_protection_comparison": bool(simulation.get("protection_comparison")),
        "sheet_names": list(REPORT_SHEET_NAMES) if fmt == "xlsx" else [],
        "batch_included": batch_screening is not None,
        "batch_segment_count": int(batch_sum.get("total_segments", 0)),
        "batch_fail_count": int(batch_sum.get("fail_count", 0)),
        "batch_warn_count": int(batch_sum.get("warn_count", 0)),
        "batch_pass_count": int(batch_sum.get("pass_count", 0)),
        "network_min_linear_s": (network_min_time or {}).get("network_min_linear_s"),
        "network_min_two_stage_s": (network_min_time or {}).get("network_min_two_stage_s"),
        "recommended_uniform_time_s": (network_min_time or {}).get("recommended_uniform_time_s"),
    }
    msg = (
        f"水锤过渡过程计算书（{up_nn} → {down_nn}，{hammer_zh}，Ts={ts_s:g}s / Tr={tr_s:.2f}s）已导出 {fmt.upper()}："
        f"最高自由水头 {max_fh:.2f} m，最低自由水头 {min_fh:.2f} m，GB/T 50265-2022 判定【{risk_level}】。"
    )
    return summary_dict, msg


def export_water_hammer_report_json(
    simulation: Dict[str, Any],
    *,
    output_path: Path,
    project_name: str = "供水管网工程",
    baseline_hash: str = "",
    batch_screening: Optional[Dict[str, Any]] = None,
    network_min_time: Optional[Dict[str, Any]] = None,
    scenario: Optional[Dict[str, Any]] = None,
    mode: str = "check",
) -> Dict[str, Any]:
    """导出完整结构化 GB/T 50265-2022 水锤过渡过程计算报告 JSON。"""
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    exported_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    summary_dict, summary_msg = _build_report_summary(
        simulation, batch_screening, "json", network_min_time=network_min_time
    )

    payload: Dict[str, Any] = {
        "schema_version": "water-hammer-report-v1.0",
        "standard": "GB/T 50265-2022《泵站设计标准》",
        "clauses": ["第 8.3.8 条", "第 10.4.1 条", "第 10.4.2 条", "第 10.4.3 条", "第 10.4.4 条"],
        "project_name": project_name,
        "baseline_hash": baseline_hash,
        "mode": mode,
        "exported_at": exported_at,
        "scenario_name": str((scenario or {}).get("name") or "当前调参工况"),
        "summary": summary_dict,
        "simulation": simulation,
        "batch_screening": batch_screening,
        "network_min_time": network_min_time,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    size_kb = round(out_path.stat().st_size / 1024.0, 2)
    return {
        "ok": True,
        "format": "json",
        "file_path": str(out_path.resolve()),
        "file_name": out_path.name,
        "size_kb": size_kb,
        "summary": summary_dict,
        "message": summary_msg,
    }


def export_water_hammer_report_xlsx(
    simulation: Dict[str, Any],
    *,
    output_path: Path,
    project_name: str = "供水管网工程",
    baseline_hash: str = "",
    batch_screening: Optional[Dict[str, Any]] = None,
    network_min_time: Optional[Dict[str, Any]] = None,
    scenario: Optional[Dict[str, Any]] = None,
    mode: str = "check",
) -> Dict[str, Any]:
    """使用 xlsxwriter 生成 4 表专业工程排版《水锤过渡过程计算书（GB/T 50265-2022）》.xlsx。"""
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    exported_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    seg = simulation.get("segment") or {}
    op_cfg = simulation.get("operation_config") or {}
    grid = simulation.get("grid_info") or {}
    mt = simulation.get("metrics") or {}
    comp = simulation.get("compliance") or {}
    prot_cmp = simulation.get("protection_comparison")
    sp = simulation.get("spatial_profile") or {}
    vts = simulation.get("valve_time_series") or {}

    mode_desc = "校核模式(冻结SDR)" if mode == "check" else "设计模式(自动切换SDR)"
    scen_name = str((scenario or {}).get("name") or "当前调参工况")

    wb = xlsxwriter.Workbook(str(out_path))

    # =========================================================================
    # 统一工程计算书样式表（与标准水力计算书视觉体系一致）
    # =========================================================================
    FONT = "微软雅黑"
    fmt_title = wb.add_format({"font_name": FONT, "font_size": 14, "bold": True, "align": "left", "valign": "vcenter", "font_color": "#1F4E78"})
    fmt_sub = wb.add_format({"font_name": FONT, "font_size": 9.5, "align": "left", "valign": "vcenter", "font_color": "#404040", "bg_color": "#F2F5FA", "border": 1})
    fmt_sec = wb.add_format({"font_name": FONT, "font_size": 11, "bold": True, "bg_color": "#D9E1F2", "font_color": "#1F4E78", "border": 1, "align": "left", "valign": "vcenter"})
    fmt_hdr = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#2F5597", "font_color": "#FFFFFF", "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True})
    fmt_hdr2 = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#4472C4", "font_color": "#FFFFFF", "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True})
    fmt_lbl = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#F2F4F8", "border": 1, "align": "left", "valign": "vcenter", "text_wrap": True})
    fmt_txt = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "center", "valign": "vcenter"})
    fmt_txt_l = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "left", "valign": "vcenter", "text_wrap": True})
    fmt_int = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "right", "valign": "vcenter", "num_format": "#,##0"})
    fmt_f2 = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "right", "valign": "vcenter", "num_format": "0.00"})
    fmt_f3 = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "right", "valign": "vcenter", "num_format": "0.000"})
    fmt_f4 = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "right", "valign": "vcenter", "num_format": "0.0000"})
    fmt_f6 = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "right", "valign": "vcenter", "num_format": "0.000000"})
    fmt_pct = wb.add_format({"font_name": FONT, "font_size": 10, "border": 1, "align": "right", "valign": "vcenter", "num_format": "0.00\"%\""})

    fmt_red = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#FFC7CE", "font_color": "#9C0006", "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True})
    fmt_yellow = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#FFEB9C", "font_color": "#9C6500", "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True})
    fmt_green = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#C6EFCE", "font_color": "#006100", "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True})
    fmt_red_l = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#FFC7CE", "font_color": "#9C0006", "border": 1, "align": "left", "valign": "vcenter", "text_wrap": True})
    fmt_yellow_l = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#FFEB9C", "font_color": "#9C6500", "border": 1, "align": "left", "valign": "vcenter", "text_wrap": True})
    fmt_green_l = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#C6EFCE", "font_color": "#006100", "border": 1, "align": "left", "valign": "vcenter", "text_wrap": True})
    fmt_accent = wb.add_format({"font_name": FONT, "font_size": 10, "bold": True, "bg_color": "#DDEBF7", "font_color": "#1F4E78", "border": 1, "align": "center", "valign": "vcenter"})

    # =========================================================================
    # Sheet 1: 水锤工况与规范校核
    # =========================================================================
    ws1 = wb.add_worksheet(REPORT_SHEET_NAMES[0])
    ws1.set_row(0, 28)
    ws1.merge_range("A1:G1", f"{project_name} — 水锤过渡过程专项计算书（GB/T 50265-2022）", fmt_title)
    ws1.set_row(1, 22)
    ws1.merge_range(
        "A2:G2",
        f"方案名称：{scen_name} | 计算模式：{mode_desc} | 基准指纹：{baseline_hash or '-'} | "
        f"求解引擎：{simulation.get('solver', 'moc_1d_numpy')} v{simulation.get('version', '1.0.0')} | 导出时间：{exported_at}",
        fmt_sub,
    )

    row = 3
    # 一、选定阀间水锤段基本参数
    ws1.set_row(row, 24)
    ws1.merge_range(row, 0, row, 6, "一、选定阀间水锤段基本参数与 MOC 离散网格", fmt_sec)
    row += 1

    inter_vws = seg.get("intermediate_valve_numbers") or []
    inter_vw_txt = "、".join(str(x) for x in inter_vws) if inter_vws else "无（相邻直达阀间水锤段）"
    seg_rows = [
        (
            "上游控制阀门井",
            f"{seg.get('up_valve_number', '-')}（节点索引 #{seg.get('up_valve_idx', '-')}）",
            "下游操作阀门井",
            f"{seg.get('down_valve_number', '-')}（节点索引 #{seg.get('down_valve_idx', '-')}）",
        ),
        (
            "跨越中间开启阀门井",
            inter_vw_txt,
            "串联管段数 / 阀间总长",
            f"{int(seg.get('pipe_count', 0))} 段 / {float(seg.get('total_length_m', 0.0)):.2f} m",
        ),
        (
            "等效压力波速 a_eq",
            f"{float(seg.get('wave_speed_eq_ms', 0.0)):.2f} m/s（各段范围 {float(seg.get('wave_speed_min_ms', 0.0)):.2f}~{float(seg.get('wave_speed_max_ms', 0.0)):.2f} m/s）",
            "精确水锤相长 Tr = Σ(2Lk/ak)",
            f"{float(mt.get('phase_time_tr_s', seg.get('phase_time_tr_s', 0.0))):.4f} s",
        ),
        (
            "下游阀口稳态流速 / 流量",
            f"{float(seg.get('valve_steady_vel_ms', 0.0)):.4f} m/s  /  {float(seg.get('valve_steady_q_ls', 0.0)):.4f} L/s",
            "沿程最小管材公称压力 PN",
            f"{float(seg.get('min_pn_m', 0.0)):.1f} m（{float(seg.get('min_pn_m', 0.0)) / 100.0:.2f} MPa）",
        ),
        (
            "上游 / 下游稳态自由水头",
            f"{float(seg.get('steady_fh_up_m', 0.0)):.2f} m  /  {float(seg.get('steady_fh_down_m', 0.0)):.2f} m",
            "沿程管中心高程范围",
            f"{float(seg.get('elev_min_m', 0.0)):.2f} m ~ {float(seg.get('elev_max_m', 0.0)):.2f} m",
        ),
        (
            "地形与水力特征标记",
            f"中间凸峰：{'有' if seg.get('has_intermediate_crest') else '无'} | "
            f"侧向支管分流：{'有' if seg.get('has_lateral_takeoff') else '无'} | "
            f"中间减压设施：{'有' if seg.get('has_intermediate_prv') else '无'}",
            "MOC 离散参数（Cr=1）",
            f"Δt={float(grid.get('dt_s', 0.0)):.5f} s | 步数 {int(grid.get('n_steps', 0))} | "
            f"总格数 {int(grid.get('total_cells', 0))} | 波速微调 ≤ {float(grid.get('max_wave_speed_adj_pct', 0.0)):.3f}%",
        ),
    ]
    for l1, v1, l2, v2 in seg_rows:
        ws1.set_row(row, 22)
        ws1.write(row, 0, l1, fmt_lbl)
        ws1.merge_range(row, 1, row, 2, v1, fmt_txt_l)
        ws1.write(row, 3, l2, fmt_lbl)
        ws1.merge_range(row, 4, row, 6, v2, fmt_txt_l)
        row += 1

    row += 1
    # 二、操作工况与水锤类型判定
    ws1.set_row(row, 24)
    ws1.merge_range(row, 0, row, 6, "二、阀门操作工况、防护设施配置与直接/间接水锤判定", fmt_sec)
    row += 1

    op_str = str(op_cfg.get("operation", "close"))
    cm_str = str(op_cfg.get("closure_mode", "linear"))
    ts_s = float(op_cfg.get("action_time_s", 0.0))
    tr_s = float(mt.get("phase_time_tr_s", 0.0))
    hammer_type = str(mt.get("hammer_type", ""))
    hammer_zh = str(mt.get("hammer_type_zh", "-"))
    hammer_fmt = fmt_red if hammer_type == "direct" else (fmt_yellow if hammer_type == "opening_depressurization" else fmt_green)

    air_on = bool(op_cfg.get("air_valve_enabled", False))
    rel_on = bool(op_cfg.get("relief_valve_enabled", False))
    op_rows = [
        (
            "阀门操作工况",
            _operation_zh(op_str),
            "启闭历时 Ts / 总仿真时长",
            f"Ts = {ts_s:.3f} s（Ts/Tr = {ts_s / tr_s if tr_s > 1e-9 else 0.0:.2f}） / 总时长 {float(op_cfg.get('sim_duration_s', 0.0)):.2f} s",
            fmt_txt_l,
        ),
        (
            "阀门启闭规律",
            _closure_mode_zh(
                cm_str,
                float(op_cfg.get("stage1_time_ratio", 0.30)),
                float(op_cfg.get("stage1_tau", 0.30)),
                op_str,
            ),
            "水锤类型判定",
            hammer_zh,
            hammer_fmt,
        ),
        (
            "复合式空气阀/真空破坏阀",
            f"已启用（补气设定自由水头 {float(op_cfg.get('air_valve_set_fh_m', -1.5)):.2f} m，最大进气体积 {float(mt.get('max_air_vol_m3', 0.0)):.6f} m³）"
            if air_on
            else "未启用（采用 DVCM 海拔修正汽化水头追踪水柱断裂）",
            "水锤泄压阀（阀口上游侧）",
            f"已启用（设定 {float(op_cfg.get('relief_set_fh_m', 0.0)):.2f} m，{'已动作' if mt.get('relief_activated') else '未触发'}，峰值泄流 {float(mt.get('relief_max_q_ls', 0.0)):.3f} L/s）"
            if rel_on
            else "未启用",
            fmt_txt_l,
        ),
    ]
    for l1, v1, l2, v2, v2_fmt in op_rows:
        ws1.set_row(row, 24)
        ws1.write(row, 0, l1, fmt_lbl)
        ws1.merge_range(row, 1, row, 2, v1, fmt_txt_l)
        ws1.write(row, 3, l2, fmt_lbl)
        ws1.merge_range(row, 4, row, 6, v2, v2_fmt)
        row += 1

    row += 1
    # 三、核心瞬态极值统计
    ws1.set_row(row, 24)
    ws1.merge_range(row, 0, row, 6, "三、MOC 水锤瞬态核心极值与能量指标", fmt_sec)
    row += 1

    ws1.set_row(row, 24)
    for j, h in enumerate(["指标名称", "计算数值", "单位", "工程物理说明", "指标名称", "计算数值", "单位/位置"]):
        ws1.write(row, j, h, fmt_hdr)
    row += 1

    kpi_pairs = [
        (
            "茹科夫斯基理论直接升压 ΔH_J", float(mt.get("joukowsky_dh_m", 0.0)), "m", "a·v₀/g 瞬关理论上限",
            "MOC 实算最大升压 ΔH_moc", float(mt.get("moc_max_surge_m", 0.0)), "m（下游阀口峰值）",
        ),
        (
            "缓闭 / 防护削峰率", float(mt.get("peak_reduction_pct", 0.0)), "%", "1 - ΔH_moc / ΔH_J",
            "MOC 最大降压幅值", float(mt.get("moc_min_drop_m", 0.0)), "m（相对稳态基线）",
        ),
        (
            "全线最高自由水头 fh_max", float(mt.get("max_fh_m", 0.0)), "m", f"最高水压标高 {float(mt.get('max_hgl_m', 0.0)):.2f} m",
            "最高自由水头发生桩号", float(mt.get("max_fh_station_m", 0.0)), "m（距上游阀门井）",
        ),
        (
            "全线最低自由水头 fh_min", float(mt.get("min_fh_m", 0.0)), "m", f"最低水压标高 {float(mt.get('min_hgl_m', 0.0)):.2f} m",
            "最低自由水头发生桩号", float(mt.get("min_fh_station_m", 0.0)), "m（距上游阀门井）",
        ),
        (
            "下游阀口最高自由水头", float(mt.get("valve_max_fh_m", 0.0)), "m", f"稳态 {float(mt.get('valve_steady_fh_m', 0.0)):.2f} m",
            "下游阀口最低自由水头", float(mt.get("valve_min_fh_m", 0.0)), "m",
        ),
        (
            "沿程最大管材 PN 利用率", float(mt.get("max_pn_utilization_pct", 0.0)), "%", "max(fh_max / PN)",
            "最大蒸汽空腔体积 V_vap", float(mt.get("max_vapor_vol_m3", 0.0)), "m³（" + ("检出水柱断裂" if mt.get("column_separation_detected") else "未发生断裂") + "）",
        ),
    ]
    for n1, val1, u1, desc1, n2, val2, u2 in kpi_pairs:
        ws1.set_row(row, 21)
        ws1.write(row, 0, n1, fmt_lbl)
        ws1.write(row, 1, val1, fmt_f3 if abs(val1) < 10000 else fmt_f2)
        ws1.write(row, 2, u1, fmt_txt)
        ws1.write(row, 3, desc1, fmt_txt_l)
        ws1.write(row, 4, n2, fmt_lbl)
        ws1.write(row, 5, val2, fmt_f6 if "空腔" in n2 else fmt_f3)
        ws1.write(row, 6, u2, fmt_txt_l)
        row += 1

    row += 1
    # 四、防护前后对比（如有 protection_comparison）
    ws1.set_row(row, 24)
    ws1.merge_range(row, 0, row, 6, "四、无防护基线 vs 当前缓闭/防护方案对比", fmt_sec)
    row += 1

    if isinstance(prot_cmp, dict) and prot_cmp.get("baseline") and prot_cmp.get("protected"):
        bl = prot_cmp["baseline"]
        pr = prot_cmp["protected"]
        ws1.set_row(row, 24)
        ws1.write(row, 0, "对比项目", fmt_hdr2)
        ws1.merge_range(row, 1, row, 2, "无防护线性启闭基线", fmt_hdr2)
        ws1.merge_range(row, 3, row, 4, "当前防护 / 缓闭方案", fmt_hdr2)
        ws1.merge_range(row, 5, row, 6, "改善幅度与工程效果", fmt_hdr2)
        row += 1

        cmp_rows = [
            (
                "启闭规律与防护配置",
                "线性启闭 | 空气阀:关 | 泄压阀:关",
                f"{'两阶段缓闭' if pr.get('closure_mode') == 'two_stage' else '线性启闭'} | "
                f"空气阀:{'开' if pr.get('air_valve_enabled') else '关'} | "
                f"泄压阀:{'开' if pr.get('relief_valve_enabled') else '关'}",
                "按 GB/T 50265-2022 联合防护优化",
                fmt_txt_l,
            ),
            (
                "全线最高自由水头 fh_max (m)",
                f"{float(bl.get('max_fh_m', 0.0)):.3f} m",
                f"{float(pr.get('max_fh_m', 0.0)):.3f} m",
                f"最高水头削减 {float(prot_cmp.get('peak_suppression_m', 0.0)):+.3f} m",
                fmt_green if float(prot_cmp.get("peak_suppression_m", 0.0)) > 0.05 else fmt_txt_l,
            ),
            (
                "MOC 最大升压 ΔH_moc (m)",
                f"{float(bl.get('moc_max_surge_m', 0.0)):.3f} m",
                f"{float(pr.get('moc_max_surge_m', 0.0)):.3f} m",
                f"升压峰值削减 {float(prot_cmp.get('peak_suppression_pct', 0.0)):.2f}%",
                fmt_green if float(prot_cmp.get("peak_suppression_pct", 0.0)) > 1.0 else fmt_txt_l,
            ),
            (
                "全线最低自由水头 fh_min (m)",
                f"{float(bl.get('min_fh_m', 0.0)):.3f} m",
                f"{float(pr.get('min_fh_m', 0.0)):.3f} m",
                f"最低自由水头抬升 {float(prot_cmp.get('min_fh_improvement_m', 0.0)):+.3f} m",
                fmt_green if float(prot_cmp.get("min_fh_improvement_m", 0.0)) > 0.05 else fmt_txt_l,
            ),
            (
                "最大管材 PN 利用率 (%)",
                f"{float(bl.get('max_pn_utilization_pct', 0.0)):.2f}%",
                f"{float(pr.get('max_pn_utilization_pct', 0.0)):.2f}%",
                f"利用率变化 {float(pr.get('max_pn_utilization_pct', 0.0)) - float(bl.get('max_pn_utilization_pct', 0.0)):+.2f}%",
                fmt_txt_l,
            ),
            (
                "GB/T 50265-2022 综合判定",
                str(bl.get("risk_level", "-")),
                str(pr.get("risk_level", "-")),
                "合规性由不满足提升为满足规范" if prot_cmp.get("compliance_improved") else "合规等级见左侧对照",
                fmt_green if prot_cmp.get("compliance_improved") else fmt_txt_l,
            ),
        ]
        for label, b_txt, p_txt, imp_txt, imp_fmt in cmp_rows:
            ws1.set_row(row, 22)
            ws1.write(row, 0, label, fmt_lbl)
            ws1.merge_range(row, 1, row, 2, b_txt, fmt_txt)
            ws1.merge_range(row, 3, row, 4, p_txt, fmt_txt)
            ws1.merge_range(row, 5, row, 6, imp_txt, imp_fmt)
            row += 1
    else:
        ws1.set_row(row, 21)
        ws1.merge_range(row, 0, row, 6, "本次计算未开启防护前后对比（compare_protection = false）；如需对比无防护基线与缓闭/空气阀/泄压阀效果，请勾选对比开关后重算。", fmt_txt_l)
        row += 1

    row += 1
    # 五、GB/T 50265-2022 规范逐条校核与防护建议
    risk_level = str(comp.get("risk_level", "-"))
    comp_banner_fmt = fmt_red_l if risk_level == "不满足规范" else (fmt_yellow_l if "预警" in risk_level else fmt_green_l)
    ws1.set_row(row, 24)
    ws1.merge_range(
        row, 0, row, 6,
        f"五、GB/T 50265-2022《泵站设计标准》第 8.3.8 / 10.4.1～10.4.4 条规范校核与防护建议",
        fmt_sec,
    )
    row += 1

    ws1.set_row(row, 24)
    ws1.write(row, 0, "综合规范判定", fmt_lbl)
    ws1.write(row, 1, risk_level, fmt_red if risk_level == "不满足规范" else (fmt_yellow if "预警" in risk_level else fmt_green))
    ws1.write(row, 2, f"P_rated = {float(comp.get('rated_pressure_m', 0.0)):.2f} m", fmt_accent)
    ws1.merge_range(
        row, 3, row, 6,
        f"{comp.get('summary_zh', '')}（校核基准：{_rated_source_zh(str(comp.get('rated_pressure_source', '')))}）",
        comp_banner_fmt,
    )
    row += 1

    if isinstance(network_min_time, dict):
        lin_min = network_min_time.get("network_min_linear_s")
        two_min = network_min_time.get("network_min_two_stage_s")
        rec_uni = network_min_time.get("recommended_uniform_time_s")
        lin_str = f"{float(lin_min):g} s" if lin_min is not None else "不可解"
        two_str = f"{float(two_min):g} s" if two_min is not None else "不可解"
        rec_str = f"≥ {float(rec_uni):g} s" if rec_uni is not None else "-"
        ws1.set_row(row, 24)
        ws1.write(row, 0, "全网最短安全关阀", fmt_lbl)
        ws1.merge_range(row, 1, row, 2, f"线性 {lin_str} / 两阶段 {two_str} | 推荐统一 {rec_str}", fmt_accent)
        ws1.merge_range(row, 3, row, 6, str(network_min_time.get("summary_zh", "")), fmt_txt_l)
        row += 1

    ws1.set_row(row, 26)
    for j, h in enumerate(["序号", "规范条款", "校核项目", "实测计算值", "规范限值说明", "最不利桩号(m)", "合规判定"]):
        ws1.write(row, j, h, fmt_hdr)
    row += 1

    checks = list(comp.get("checks") or [])
    for idx, chk in enumerate(checks, 1):
        ws1.set_row(row, 24)
        st_txt = str(chk.get("status", "-"))
        st_fmt = fmt_red if not chk.get("passed", True) else (fmt_yellow if chk.get("warning", False) else fmt_green)
        mv = chk.get("measured_value", 0.0)
        mu = str(chk.get("measured_unit", ""))
        if chk.get("id") == "max_pressure_rated_ratio":
            if chk.get("mode") == "local_steady_ratio":
                val_str = f"{float(mv):.3f} {mu}（最高局部压升比 {float(chk.get('measured_ratio', 0.0)):.2f}×）"
            else:
                val_str = f"{float(mv):.3f} {mu}（{float(chk.get('measured_ratio', 0.0)):.3f}×P_rated）"
        elif chk.get("id") == "pipe_pn_dual_control":
            val_str = f"{float(mv):.3f} {mu}（{float(chk.get('pn_utilization_pct', 0.0)):.2f}% PN）"
        elif chk.get("id") == "water_column_separation":
            val_str = f"{float(mv):.3f} {mu}（距汽化裕度 {float(chk.get('margin_to_vapor_m', 0.0)):+.2f} m）"
        else:
            val_str = f"{float(mv):.3f} {mu}".strip()
        worst_sta = chk.get("worst_station_m")
        ws1.write(row, 0, idx, fmt_int)
        ws1.write(row, 1, str(chk.get("clause", "")), fmt_txt_l)
        ws1.write(row, 2, str(chk.get("name", "")), fmt_txt_l)
        ws1.write(row, 3, val_str, fmt_txt)
        ws1.write(row, 4, str(chk.get("limit_desc", "")), fmt_txt_l)
        if worst_sta is not None:
            ws1.write(row, 5, float(worst_sta), fmt_f2)
        else:
            ws1.write(row, 5, "-", fmt_txt)
        ws1.write(row, 6, st_txt, st_fmt)
        row += 1

    # 补充列出第 8.3.8 / 10.4.1 / 10.4.3 / 10.4.4 条工程条款核查对照行
    extra_clause_rows = [
        (
            len(checks) + 1,
            "GB/T 50265-2022 第 8.3.8 / 10.4.1 条",
            "管路布置、排气防气囊与过渡过程建模条件",
            f"沿程凸峰：{'有' if seg.get('has_intermediate_crest') else '无'} | 地形折点已映射",
            "起伏管路局部高点应设排气/复合空气阀，并计入沿程高程变化与串联管段阻抗反射",
            "-",
            "已按地形折点建模",
            fmt_green,
        ),
        (
            len(checks) + 2,
            "GB/T 50265-2022 第 10.4.3 / 10.4.4 条",
            "水锤防护措施（空气阀/泄压阀/两阶段缓闭）",
            f"缓闭：{'两阶段' if cm_str == 'two_stage' else '线性'} | 空气阀：{'开' if air_on else '关'} | 泄压阀：{'开' if rel_on else '关'}",
            "必要时设两阶段缓闭阀、复合式空气阀或水锤泄压阀控制超压与负压",
            "-",
            "满足" if comp.get("overall_passed") else "建议增设防护",
            fmt_green if comp.get("overall_passed") else fmt_yellow,
        ),
    ]
    for seq_i, cl, nm, val_s, lim_s, sta_s, st_s, s_fmt in extra_clause_rows:
        ws1.set_row(row, 24)
        ws1.write(row, 0, seq_i, fmt_int)
        ws1.write(row, 1, cl, fmt_txt_l)
        ws1.write(row, 2, nm, fmt_txt_l)
        ws1.write(row, 3, val_s, fmt_txt)
        ws1.write(row, 4, lim_s, fmt_txt_l)
        ws1.write(row, 5, sta_s, fmt_txt)
        ws1.write(row, 6, st_s, s_fmt)
        row += 1

    # 工程防护建议清单
    recs = list(comp.get("recommendations_zh") or [])
    row += 1
    ws1.set_row(row, 22)
    ws1.merge_range(row, 0, row, 6, "工程防护建议与整改意见（GB/T 50265-2022）", fmt_hdr2)
    row += 1
    for idx, rec_txt in enumerate(recs or ["当前工况满足规范要求。"], 1):
        ws1.set_row(row, 28)
        ws1.write(row, 0, f"建议 {idx}", fmt_lbl)
        ws1.merge_range(row, 1, row, 6, str(rec_txt), fmt_txt_l)
        row += 1

    for j, w in enumerate([24, 24, 24, 24, 42, 16, 24]):
        ws1.set_column(j, j, w)
    ws1.freeze_panes(3, 0)

    # =========================================================================
    # Sheet 2: 沿程瞬态压力包络
    # =========================================================================
    ws2 = wb.add_worksheet(REPORT_SHEET_NAMES[1])
    ws2.set_row(0, 26)
    ws2.merge_range(
        "A1:O1",
        f"沿程瞬态压力包络表 — {seg.get('up_valve_number', '-')} → {seg.get('down_valve_number', '-')}（总长 {float(seg.get('total_length_m', 0.0)):.2f} m，{hammer_zh}）",
        fmt_title,
    )
    ws2.set_row(1, 20)
    ws2.merge_range(
        "A2:O2",
        "说明：全线 MOC 计算断面 100% 原始步极值追踪，含沿程真实地形凸峰高程、各段管材 PN 限值及按当地海拔修正的汽化临界水头。",
        fmt_sub,
    )

    sp_hdrs = [
        "序号", "桩号(m)", "地面高程(m)", "管中心高程(m)", "稳态水压标高(m)", "稳态自由水头(m)",
        "MOC最高水压标高(m)", "MOC最高自由水头(m)", "MOC最低水压标高(m)", "MOC最低自由水头(m)",
        "管材PN限值(m)", "PN利用率(%)", "海拔修正汽化水头(m)", "对应节点/井室", "是否超限标记",
    ]
    ws2.set_row(3, 28)
    for j, h in enumerate(sp_hdrs):
        ws2.write(3, j, h, fmt_hdr)

    sp_stations = [float(x) for x in (sp.get("station_m") or [])]
    sp_gz = [float(x) for x in (sp.get("ground_elev_m") or [])]
    sp_pz = [float(x) for x in (sp.get("pipe_elev_m") or [])]
    sp_shgl = [float(x) for x in (sp.get("steady_hgl_m") or [])]
    sp_sfh = [float(x) for x in (sp.get("steady_fh_m") or [])]
    sp_hmax = [float(x) for x in (sp.get("hgl_max_m") or [])]
    sp_fhmax = [float(x) for x in (sp.get("fh_max_m") or [])]
    sp_hmin = [float(x) for x in (sp.get("hgl_min_m") or [])]
    sp_fhmin = [float(x) for x in (sp.get("fh_min_m") or [])]
    sp_pn = [float(x) for x in (sp.get("pn_m") or [])]
    sp_vap = [float(x) for x in (sp.get("vapor_fh_m") or [])]
    node_lbl_map = _match_node_markers_to_stations(sp_stations, list(sp.get("node_markers") or []))

    n_sp = len(sp_stations)
    for i in range(n_sp):
        r = 4 + i
        fh_mx = sp_fhmax[i] if i < len(sp_fhmax) else 0.0
        fh_mn = sp_fhmin[i] if i < len(sp_fhmin) else 0.0
        pn_v = sp_pn[i] if i < len(sp_pn) else 100.0
        vap_v = sp_vap[i] if i < len(sp_vap) else -9.0
        pn_util = (fh_mx / pn_v * 100.0) if pn_v > 1e-6 else 0.0

        flags: List[str] = []
        severity = 0  # 0=green, 1=yellow, 2=red
        if fh_mx > pn_v + 1e-6:
            flags.append("超PN")
            severity = 2
        elif pn_util >= 85.0:
            flags.append("逼近PN")
            severity = max(severity, 1)

        if fh_mn <= vap_v + 0.05:
            flags.append("水柱断裂")
            severity = 2
        elif fh_mn < -4.0 - 1e-6:
            flags.append("负压<-4m")
            severity = 2
        elif fh_mn < -2.0 - 1e-6:
            flags.append("负压预警(<-2m)")
            severity = max(severity, 1)

        flag_str = " / ".join(flags) if flags else "正常"
        flag_fmt = fmt_red if severity == 2 else (fmt_yellow if severity == 1 else fmt_green)

        ws2.write(r, 0, i + 1, fmt_int)
        ws2.write(r, 1, sp_stations[i], fmt_f2)
        ws2.write(r, 2, sp_gz[i] if i < len(sp_gz) else 0.0, fmt_f3)
        ws2.write(r, 3, sp_pz[i] if i < len(sp_pz) else 0.0, fmt_f3)
        ws2.write(r, 4, sp_shgl[i] if i < len(sp_shgl) else 0.0, fmt_f3)
        ws2.write(r, 5, sp_sfh[i] if i < len(sp_sfh) else 0.0, fmt_f2)
        ws2.write(r, 6, sp_hmax[i] if i < len(sp_hmax) else 0.0, fmt_f3)
        ws2.write(r, 7, fh_mx, fmt_f2)
        ws2.write(r, 8, sp_hmin[i] if i < len(sp_hmin) else 0.0, fmt_f3)
        ws2.write(r, 9, fh_mn, fmt_f2)
        ws2.write(r, 10, pn_v, fmt_f2)
        ws2.write(r, 11, pn_util, fmt_pct)
        ws2.write(r, 12, vap_v, fmt_f2)
        ws2.write(r, 13, node_lbl_map.get(i, ""), fmt_txt_l)
        ws2.write(r, 14, flag_str, flag_fmt)

    for j, w in enumerate([7, 11, 13, 13, 15, 14, 16, 16, 16, 16, 13, 12, 16, 22, 18]):
        ws2.set_column(j, j, w)
    ws2.freeze_panes(4, 2)

    if n_sp >= 2:
        sp_last_r = 4 + n_sp - 1
        ch_sp = wb.add_chart({"type": "scatter", "subtype": "straight"})
        ch_sp.set_title({"name": "沿程水压标高瞬态包络图（HGL / 管中心高程）"})
        ch_sp.set_x_axis({"name": "桩号 (m)", "major_gridlines": {"visible": True}})
        ch_sp.set_y_axis({"name": "高程 / 水压标高 (m)", "major_gridlines": {"visible": True}})
        ch_sp.add_series({
            "name": "管中心高程",
            "categories": [REPORT_SHEET_NAMES[1], 4, 1, sp_last_r, 1],
            "values": [REPORT_SHEET_NAMES[1], 4, 3, sp_last_r, 3],
            "line": {"color": "#7F7F7F", "width": 1.5},
        })
        ch_sp.add_series({
            "name": "稳态水压标高",
            "categories": [REPORT_SHEET_NAMES[1], 4, 1, sp_last_r, 1],
            "values": [REPORT_SHEET_NAMES[1], 4, 4, sp_last_r, 4],
            "line": {"color": "#2E75B6", "width": 1.5, "dash_type": "dash"},
        })
        ch_sp.add_series({
            "name": "MOC 最高水压标高",
            "categories": [REPORT_SHEET_NAMES[1], 4, 1, sp_last_r, 1],
            "values": [REPORT_SHEET_NAMES[1], 4, 6, sp_last_r, 6],
            "line": {"color": "#C00000", "width": 2.0},
        })
        ch_sp.add_series({
            "name": "MOC 最低水压标高",
            "categories": [REPORT_SHEET_NAMES[1], 4, 1, sp_last_r, 1],
            "values": [REPORT_SHEET_NAMES[1], 4, 8, sp_last_r, 8],
            "line": {"color": "#ED7D31", "width": 1.75},
        })
        ch_sp.set_size({"width": 720, "height": 380})
        ws2.insert_chart("Q4", ch_sp)

    # =========================================================================
    # Sheet 3: 阀口压力时程曲线
    # =========================================================================
    ws3 = wb.add_worksheet(REPORT_SHEET_NAMES[2])
    ws3.set_row(0, 26)
    ws3.merge_range(
        "A1:H1",
        f"下游操作阀口压力与流量时程表 — {seg.get('down_valve_number', '-')}（{_operation_zh(op_str)}，Ts={ts_s:g}s）",
        fmt_title,
    )
    ws3.set_row(1, 20)
    ws3.merge_range(
        "A2:H2",
        "说明：时程输出采用保峰降采样策略，强制保留峰值压力时刻、最低谷压时刻与启闭结束拐点时刻，确保极值零失真。",
        fmt_sub,
    )

    ts_hdrs = [
        "序号", "时间 t(s)", "阀门开度 τ", "阀口水压标高 H(m)",
        "阀口自由水头 fh(m)", "阀口流量 Q(L/s)", "上游流量 Q_up(L/s)", "泄压阀泄流量 Q_rel(L/s)",
    ]
    ws3.set_row(3, 28)
    for j, h in enumerate(ts_hdrs):
        ws3.write(3, j, h, fmt_hdr)

    t_arr = [float(x) for x in (vts.get("time_s") or [])]
    tau_arr = [float(x) for x in (vts.get("tau") or [])]
    vhgl_arr = [float(x) for x in (vts.get("valve_hgl_m") or [])]
    vfh_arr = [float(x) for x in (vts.get("valve_fh_m") or [])]
    vq_arr = [float(x) for x in (vts.get("valve_q_ls") or [])]
    uq_arr = [float(x) for x in (vts.get("up_q_ls") or [])]
    rq_arr = [float(x) for x in (vts.get("relief_q_ls") or [])]

    n_ts = len(t_arr)
    for i in range(n_ts):
        r = 4 + i
        ws3.write(r, 0, i + 1, fmt_int)
        ws3.write(r, 1, t_arr[i], fmt_f4)
        ws3.write(r, 2, tau_arr[i] if i < len(tau_arr) else 0.0, fmt_f4)
        ws3.write(r, 3, vhgl_arr[i] if i < len(vhgl_arr) else 0.0, fmt_f3)
        ws3.write(r, 4, vfh_arr[i] if i < len(vfh_arr) else 0.0, fmt_f3)
        ws3.write(r, 5, vq_arr[i] if i < len(vq_arr) else 0.0, fmt_f4)
        ws3.write(r, 6, uq_arr[i] if i < len(uq_arr) else 0.0, fmt_f4)
        ws3.write(r, 7, rq_arr[i] if i < len(rq_arr) else 0.0, fmt_f4)

    for j, w in enumerate([8, 12, 12, 17, 17, 16, 17, 20]):
        ws3.set_column(j, j, w)
    ws3.freeze_panes(4, 2)

    if n_ts >= 2:
        ts_last_r = 4 + n_ts - 1
        ch_ts = wb.add_chart({"type": "scatter", "subtype": "straight"})
        ch_ts.set_title({"name": "下游阀口自由水头 fh(t) 时程曲线"})
        ch_ts.set_x_axis({"name": "时间 t (s)", "major_gridlines": {"visible": True}})
        ch_ts.set_y_axis({"name": "阀口自由水头 fh (m)", "major_gridlines": {"visible": True}})
        ch_ts.add_series({
            "name": "阀口自由水头 fh(m)",
            "categories": [REPORT_SHEET_NAMES[2], 4, 1, ts_last_r, 1],
            "values": [REPORT_SHEET_NAMES[2], 4, 4, ts_last_r, 4],
            "line": {"color": "#1F4E78", "width": 2.0},
        })
        ch_ts.set_size({"width": 680, "height": 360})
        ws3.insert_chart("J4", ch_ts)

    # =========================================================================
    # Sheet 4: 全网阀间水锤排查
    # =========================================================================
    ws4 = wb.add_worksheet(REPORT_SHEET_NAMES[3])
    ws4.set_row(0, 26)
    ws4.merge_range("A1:S1", f"{project_name} — 全网阀间水锤过渡过程排查汇总表（GB/T 50265-2022）", fmt_title)

    b_hdrs = [
        "排序", "上游阀门井", "下游阀门井", "管段数", "总长(m)", "等效波速(m/s)",
        "精确相长Tr(s)", "水锤类型", "茹科夫斯基升压(m)", "MOC最大升压(m)",
        "最高自由水头(m)", "最低自由水头(m)", "最小PN限值(m)", "PN利用率(%)",
        "压升倍数(≤1.5×)", "水柱断裂", "GB/T 50265判定", "最短安全关阀时间(s)", "规范校核摘要",
    ]

    min_time_map: Dict[str, Dict[str, Any]] = {}
    if isinstance(network_min_time, dict) and isinstance(network_min_time.get("segments"), list):
        for srec in network_min_time["segments"]:
            sid = str(srec.get("seg_id") or "")
            if sid:
                min_time_map[sid] = srec

    if isinstance(batch_screening, dict) and isinstance(batch_screening.get("segments"), list):
        bs = batch_screening.get("summary") or {}
        bp = batch_screening.get("params") or {}
        min_time_banner = ""
        if isinstance(network_min_time, dict):
            lin_m = network_min_time.get("network_min_linear_s")
            two_m = network_min_time.get("network_min_two_stage_s")
            rec_u = network_min_time.get("recommended_uniform_time_s")
            lin_s = f"{float(lin_m):g}s" if lin_m is not None else "不可解"
            two_s = f"{float(two_m):g}s" if two_m is not None else "不可解"
            rec_s = f"≥{float(rec_u):g}s" if rec_u is not None else "-"
            min_time_banner = f" | 全网最短安全关阀：线性 {lin_s}/两阶段 {two_s}（推荐统一 {rec_s}）"

        ws4.set_row(1, 22)
        ws4.merge_range(
            "A2:S2",
            f"排查工况：{_operation_zh(str(bp.get('operation', 'close')))} | Ts={float(bp.get('close_time_s', 3.0)):g}s | "
            f"阀门井 {int(bs.get('total_valve_wells', 0))} 座 | 阀间水锤段 {int(bs.get('total_segments', 0))} 段 | "
            f"直接水锤 {int(bs.get('direct_hammer_count', 0))} / 间接水锤 {int(bs.get('indirect_hammer_count', 0))} | "
            f"不满足规范 {int(bs.get('fail_count', 0))} / 预警 {int(bs.get('warn_count', 0))} / 满足规范 {int(bs.get('pass_count', 0))} | "
            f"水柱断裂 {int(bs.get('column_separation_count', 0))} 段{min_time_banner}",
            fmt_sub,
        )

        ws4.set_row(3, 28)
        for j, h in enumerate(b_hdrs):
            ws4.write(3, j, h, fmt_hdr)

        b_segs = batch_screening["segments"]
        for idx, rec in enumerate(b_segs, 1):
            r = 3 + idx
            r_lvl = str(rec.get("risk_level", "满足规范"))
            ws4.write(r, 0, idx, fmt_int)
            ws4.write(r, 1, str(rec.get("up_valve_number", "")), fmt_txt)
            ws4.write(r, 2, str(rec.get("down_valve_number", "")), fmt_txt)
            ws4.write(r, 3, int(rec.get("pipe_count", 0)), fmt_int)
            ws4.write(r, 4, float(rec.get("total_length_m", 0.0)), fmt_f2)
            ws4.write(r, 5, float(rec.get("wave_speed_eq_ms", 0.0)), fmt_f2)
            ws4.write(r, 6, float(rec.get("phase_time_tr_s", 0.0)), fmt_f4)
            ws4.write(r, 7, str(rec.get("hammer_type_zh", "")), fmt_txt)
            ws4.write(r, 8, float(rec.get("joukowsky_dh_m", 0.0)), fmt_f2)
            ws4.write(r, 9, float(rec.get("moc_max_surge_m", 0.0)), fmt_f2)
            ws4.write(r, 10, float(rec.get("max_fh_m", 0.0)), fmt_f2)
            ws4.write(r, 11, float(rec.get("min_fh_m", 0.0)), fmt_f2)
            ws4.write(r, 12, float(rec.get("min_pn_m", 0.0)), fmt_f2)
            ws4.write(r, 13, float(rec.get("max_pn_utilization_pct", 0.0)), fmt_pct)
            ws4.write(r, 14, float(rec.get("rated_ratio", 0.0)), fmt_f3)
            col_sep = bool(rec.get("column_separation_detected", False))
            ws4.write(r, 15, "是" if col_sep else "否", fmt_red if col_sep else fmt_txt)
            ws4.write(r, 16, r_lvl, fmt_txt)

            mt_rec = min_time_map.get(str(rec.get("seg_id") or ""))
            if mt_rec is not None:
                if mt_rec.get("status") == "unsolvable_by_time":
                    ws4.write(r, 17, "不可解(需防护)", fmt_red)
                elif mt_rec.get("linear_min_time_s") is not None:
                    ws4.write(r, 17, float(mt_rec["linear_min_time_s"]), fmt_f2)
                elif mt_rec.get("two_stage_min_time_s") is not None:
                    ws4.write(r, 17, float(mt_rec["two_stage_min_time_s"]), fmt_f2)
                else:
                    ws4.write(r, 17, "-", fmt_txt)
            elif rec.get("min_close_time_s") is not None:
                ws4.write(r, 17, float(rec["min_close_time_s"]), fmt_f2)
            else:
                ws4.write(r, 17, "-", fmt_txt)

            ws4.write(r, 18, str(rec.get("summary_zh", "")), fmt_txt_l)

        if b_segs:
            last_b_r = 3 + len(b_segs)
            # 条件格式：GB/T 50265 判定列红/黄/绿高亮
            ws4.conditional_format(
                4, 16, last_b_r, 16,
                {"type": "cell", "criteria": "==", "value": '"不满足规范"', "format": fmt_red},
            )
            ws4.conditional_format(
                4, 16, last_b_r, 16,
                {"type": "cell", "criteria": "==", "value": '"预警(需防护)"', "format": fmt_yellow},
            )
            ws4.conditional_format(
                4, 16, last_b_r, 16,
                {"type": "cell", "criteria": "==", "value": '"满足规范"', "format": fmt_green},
            )
            # PN 利用率与 1.5xP_rated 比值超限条件高亮
            ws4.conditional_format(
                4, 13, last_b_r, 13,
                {"type": "cell", "criteria": ">", "value": 100, "format": fmt_red},
            )
            ws4.conditional_format(
                4, 13, last_b_r, 13,
                {"type": "cell", "criteria": "between", "minimum": 85, "maximum": 100, "format": fmt_yellow},
            )
            ws4.conditional_format(
                4, 14, last_b_r, 14,
                {"type": "cell", "criteria": ">", "value": 1.5, "format": fmt_red},
            )
            ws4.conditional_format(
                4, 14, last_b_r, 14,
                {"type": "cell", "criteria": "between", "minimum": 1.3, "maximum": 1.5, "format": fmt_yellow},
            )
    else:
        ws4.set_row(1, 22)
        ws4.merge_range("A2:S2", "说明：本次导出未开启全网阀间批量排查汇总（include_batch_summary = false）。", fmt_sub)
        ws4.set_row(3, 28)
        for j, h in enumerate(b_hdrs):
            ws4.write(3, j, h, fmt_hdr)
        ws4.merge_range("A5:S5", "未包含全网阀间水锤排查数据，如需查看全部阀间段汇总，请将 include_batch_summary 设为 true。", fmt_txt_l)

    for j, w in enumerate([7, 13, 13, 8, 11, 13, 13, 19, 16, 15, 14, 14, 13, 12, 15, 9, 15, 18, 42]):
        ws4.set_column(j, j, w)
    ws4.freeze_panes(4, 3)

    wb.close()

    size_kb = round(out_path.stat().st_size / 1024.0, 2)
    summary_dict, summary_msg = _build_report_summary(
        simulation, batch_screening, "xlsx", network_min_time=network_min_time
    )
    return {
        "ok": True,
        "format": "xlsx",
        "file_path": str(out_path.resolve()),
        "file_name": out_path.name,
        "size_kb": size_kb,
        "summary": summary_dict,
        "message": summary_msg,
    }


def export_water_hammer_report(
    simulation: Dict[str, Any],
    *,
    fmt: str = "xlsx",
    output_path: Optional[Path] = None,
    project_name: str = "供水管网工程",
    project_prefix: str = "供水管网项目",
    baseline_hash: str = "",
    batch_screening: Optional[Dict[str, Any]] = None,
    network_min_time: Optional[Dict[str, Any]] = None,
    scenario: Optional[Dict[str, Any]] = None,
    mode: str = "check",
    exports_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """统一入口：导出 GB/T 50265-2022 水锤过渡过程计算书（支持 xlsx 与 json）。"""
    clean_fmt = str(fmt or "xlsx").strip().lower()
    if clean_fmt not in ("xlsx", "json"):
        raise ValueError(f"不支持的水锤计算书导出格式 '{fmt}'，仅支持 xlsx 或 json。")

    if output_path is None:
        seg = simulation.get("segment") or {}
        up_s = _safe_filename_part(str(seg.get("up_valve_number") or "UP"), "UP")
        down_s = _safe_filename_part(str(seg.get("down_valve_number") or "DOWN"), "DOWN")
        prefix_s = _safe_filename_part(project_prefix or project_name, "供水管网项目")
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = Path(exports_dir) if exports_dir is not None else DEFAULT_EXPORTS_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{prefix_s}_水锤计算书_{up_s}_{down_s}_{ts}.{clean_fmt}"
    else:
        out_path = Path(output_path)

    if clean_fmt == "json":
        return export_water_hammer_report_json(
            simulation,
            output_path=out_path,
            project_name=project_name,
            baseline_hash=baseline_hash,
            batch_screening=batch_screening,
            network_min_time=network_min_time,
            scenario=scenario,
            mode=mode,
        )
    return export_water_hammer_report_xlsx(
        simulation,
        output_path=out_path,
        project_name=project_name,
        baseline_hash=baseline_hash,
        batch_screening=batch_screening,
        network_min_time=network_min_time,
        scenario=scenario,
        mode=mode,
    )
