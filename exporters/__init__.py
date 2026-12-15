"""供水管网 3D 水力工作台 — 导出模块包（真动态公式 Excel、纵断面 CAD/DXF、离线单文件 HTML）。"""

from __future__ import annotations

from typing import Any, Dict, Optional

from engine.hydraulics import compute_baseline_hash


def bundle_to_model(bundle: Dict[str, Any]) -> Dict[str, Any]:
    """将 workbench_bundle.json 结构还原为 engine.hydraulics 所需的标准 model 字典（不修改原 bundle）。"""
    topo = bundle["topology"]
    base_dyn = (bundle.get("baseline_results") or {}).get("dynamic") or {}
    return {
        "params": dict(bundle["params"]),
        "root_idx": int(topo["root_idx"]),
        "ordered_pipe_rows": [int(x) for x in topo["ordered_pipe_rows"]],
        "leaves": [int(x) for x in topo["leaves"]],
        "lines_meta": topo.get("lines_meta", []),
        "tin": topo["tin"],
        "tout": topo["tout"],
        "node_hh": topo["node_hh"],
        "hh_items": topo.get("hh_items", []),
        "hh_cum_items": topo.get("hh_cum_items", []),
        "inherit_notes": topo.get("inherit_notes", {}),
        "dn40_notes": topo.get("dn40_notes", {}),
        "interp_info": topo.get("interp_info", {}),
        "nodes": bundle["nodes"],
        "pipes": bundle["pipes"],
        "pipe_hyd": base_dyn.get("pipe_hyd", {}),
        "node_hyd": base_dyn.get("node_hyd", {}),
    }


def bundle_to_terrain_view(bundle: Dict[str, Any]) -> Dict[str, Any]:
    """从 workbench_bundle 提取 compute_path_profile / export_moc_input_package 所需的地形视图。"""
    terrain = bundle.get("terrain") or {}
    meta = bundle.get("meta") or {}
    return {
        "origin": meta.get("origin"),
        "pipes_3d": bundle.get("pipes", []),
        "spatial_audit": terrain.get("spatial_audit", {}),
        "stats": terrain.get("stats", {}),
    }


def validate_scenario_baseline_hash(
    bundle: Dict[str, Any],
    scenario: Optional[Dict[str, Any]],
    require_explicit: bool = True,
) -> str:
    """校验 scenario 中的 baseline_hash 与 bundle 基准指纹是否一致。"""
    meta_hash = str((bundle.get("meta") or {}).get("baseline_hash") or "").strip()
    model = bundle_to_model(bundle)
    computed_hash = compute_baseline_hash(model)
    if meta_hash and meta_hash != computed_hash:
        raise ValueError(
            f"工作台数据包基准指纹自检异常：meta.baseline_hash={meta_hash} 与实时计算 {computed_hash} 不一致。"
        )
    expected_hash = meta_hash or computed_hash

    if scenario is None:
        if require_explicit:
            return expected_hash
        return expected_hash

    if not isinstance(scenario, dict):
        raise ValueError("调参方案 scenario 必须为 JSON 对象。")

    scen_hash = str(scenario.get("baseline_hash") or "").strip()
    if require_explicit:
        if not scen_hash:
            raise ValueError(
                f"调参方案缺少基准指纹 baseline_hash（当前基准为 {expected_hash}），已拒绝回灌重放以防方案错配。"
            )
        if scen_hash != expected_hash:
            raise ValueError(
                f"调参方案基准指纹不匹配：方案为 '{scen_hash}'，当前工作台基准为 '{expected_hash}'，已拒绝回灌出表。"
            )
    elif scen_hash and scen_hash != expected_hash:
        raise ValueError(
            f"调参方案基准指纹不匹配：方案为 '{scen_hash}'，当前工作台基准为 '{expected_hash}'。"
        )
    return expected_hash


from .excel_rebuilder import rebuild_excel, verify_excel_via_com
from .profile_cad_blocks import (
    BUILTIN_PROFILE_PRESETS,
    PROFILE_CURVE_DEFS,
    PROFILE_ROW_DEFS,
    compute_header_layout,
    default_profile_config,
    normalize_profile_config,
)
from .profile_cad_exporter import (
    DwgProfileGeneratorHook,
    build_full_network_line_profiles,
    convert_dxf_to_dwg,
    export_full_network_cad,
    export_profile,
    export_profile_cad_dxf,
    export_profile_csv,
    export_profile_dwg,
    export_profile_dwg_script,
    export_profile_dxf,
    export_profile_json,
)
from .offline_html_exporter import export_offline_html
from .water_hammer_report_exporter import (
    REPORT_SHEET_NAMES,
    export_water_hammer_report,
    export_water_hammer_report_json,
    export_water_hammer_report_xlsx,
)

__all__ = [
    "bundle_to_model",
    "bundle_to_terrain_view",
    "validate_scenario_baseline_hash",
    "rebuild_excel",
    "verify_excel_via_com",
    "DwgProfileGeneratorHook",
    "build_full_network_line_profiles",
    "convert_dxf_to_dwg",
    "export_full_network_cad",
    "export_profile",
    "export_profile_json",
    "export_profile_csv",
    "export_profile_dxf",
    "export_profile_cad_dxf",
    "export_profile_dwg",
    "export_profile_dwg_script",
    "BUILTIN_PROFILE_PRESETS",
    "PROFILE_CURVE_DEFS",
    "PROFILE_ROW_DEFS",
    "compute_header_layout",
    "default_profile_config",
    "normalize_profile_config",
    "export_offline_html",
    "REPORT_SHEET_NAMES",
    "export_water_hammer_report",
    "export_water_hammer_report_json",
    "export_water_hammer_report_xlsx",
]
