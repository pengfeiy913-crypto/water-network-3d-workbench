"""高保真供水管网纵断面 CAD 标准图层、样式、线型与图块生成器。

完全对齐国标给水工程施工图纵断面视觉与制图规范：
- 标准图层（14 个）与线型（CONTINUOUS / ACAD_ISO04W100 / DASHED）
- 标准文字样式（HyStandard / 仿宋_GB2312 / TK-A2|biaotilan）
- 标准图框块 TK-A2 (594×420mm) 与 TK-A3 (420×297mm)（标题栏内容全部留空）
- 标准纵断面表头块 ZDM_表头标准 (35×100mm，底栏已纠正为“管道桩号”)
- 4 个精确符号块：dmfh、DistLabelSymbol1、箭头2、燃气断面
- 工程说明块 纵断说明 与图例块 纵断块
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

import ezdxf
from ezdxf.document import Drawing

# =============================================================================
# 1. 标准图幅尺寸与版面几何常量（单位：mm，模型空间 1:1）
# =============================================================================
PAPER_SPECS: Dict[str, Dict[str, float]] = {
    "A2": {
        "width": 594.0,
        "height": 420.0,
        "inner_x0": 25.0,
        "inner_y0": 10.0,
        "inner_x1": 584.0,
        "inner_y1": 410.0,
        "step_x": 624.0,          # 594 + 30 净距
        "step_y": -450.0,         # -(420 + 30 净距)
        "header_x0": 83.0,        # 满幅标准表头左边界
        "header_y0": 74.0,        # 表格底线 Y（与标题栏顶边 Y=71.0 留出 3.0mm 清爽白缝）
        "header_w": 35.0,
        "header_h": 100.0,
        "header_gap": 5.0,        # 表头右边界到数据区左边界空隙
        "max_data_w": 405.0,      # 123.0 .. 528.0 (= 400净推进 + 5左搭接)
        "overlap_mm": 5.0,        # 左搭接图面宽度（1:2000 时恰为 10m）
        "grid_base_y_rel": 110.0, # 网格与下段标尺底线相对表头底 (+10mm 表格顶，Y=184.0)
        "lower_max_h": 130.0,     # 下段地形/管道标尺最大可用高度 (Y=184.0..314.0)
        "upper_min_y": 348.0,     # 上段水压线浮动标尺起始建议高度
        "upper_max_y": 394.0,     # 上段水压线标尺顶极限 (留空给 高程(米) 至 410)
        "notes_x": 33.0,
        "notes_y": 63.0,
        "notes_scale": 1.0,
        "legend_x": 188.0,
        "legend_y": 21.5,
        "legend_scale": 1.0,
        "titleblock_top": 71.0,
        "sheet_center_x": 305.5,  # 短幅居中基准 X
    },
    "A3": {
        "width": 420.0,
        "height": 297.0,
        "inner_x0": 25.0,
        "inner_y0": 10.0,
        "inner_x1": 410.0,
        "inner_y1": 287.0,
        "step_x": 450.0,          # 420 + 30 净距
        "step_y": -327.0,         # -(297 + 30 净距)
        "header_x0": 40.0,        # A3 表头左边界
        "header_y0": 54.0,        # 紧凑标题栏顶 Y=52 之上
        "header_w": 35.0,
        "header_h": 100.0,
        "header_gap": 5.0,
        "max_data_w": 305.0,      # 80.0 .. 385.0 (= 300净推进 + 5左搭接)
        "overlap_mm": 5.0,
        "grid_base_y_rel": 107.0, # Y=161.0
        "lower_max_h": 72.0,      # 下段最大可用高度 (Y=161..233)
        "upper_min_y": 256.0,
        "upper_max_y": 278.0,
        "notes_x": 29.0,
        "notes_y": 48.0,
        "notes_scale": 0.80,
        "legend_x": 182.0,
        "legend_y": 14.0,
        "legend_scale": 0.85,
        "titleblock_top": 52.0,
        "sheet_center_x": 217.5,
    },
}

# =============================================================================
# 2. 标准纵断面图层表（100% 对齐国标给水纵断面施工图规范）
# =============================================================================
ZDM_LAYERS: Dict[str, Dict[str, Any]] = {
    "纵断面图": {"color": 7, "linetype": "CONTINUOUS"},
    "坐标网格线": {"color": 8, "linetype": "CONTINUOUS"},
    "自然地面线": {"color": 7, "linetype": "CONTINUOUS"},
    "设计地面线": {"color": 7, "linetype": "CONTINUOUS"},
    "给水纵断主管": {"color": 7, "linetype": "CONTINUOUS"},
    "给水纵断节点": {"color": 7, "linetype": "CONTINUOUS"},
    "给水纵断节点标注": {"color": 7, "linetype": "CONTINUOUS"},
    "给水纵断支管": {"color": 7, "linetype": "CONTINUOUS"},
    "给水纵断支管标注": {"color": 7, "linetype": "CONTINUOUS"},
    "纵断面图比例标注": {"color": 7, "linetype": "CONTINUOUS"},
    "00": {"color": 7, "linetype": "CONTINUOUS"},
    "TK-A2_图签": {"color": 7, "linetype": "CONTINUOUS"},
    "0管道轴线": {"color": 7, "linetype": "CONTINUOUS"},
    "00_分幅索引": {"color": 3, "linetype": "CONTINUOUS"},
}

# 标准纵断面表头 8 栏自上而下（行底 y0, 行顶 y1, 名称）
HEADER_ROWS: List[Tuple[float, float, str]] = [
    (85.0, 100.0, "自然地面标高"),
    (70.0, 85.0, "设计地面标高"),
    (55.0, 70.0, "设计管内底标高"),
    (45.0, 55.0, "管顶覆土"),
    (35.0, 45.0, "管径及坡度"),
    (25.0, 35.0, "平面距离"),
    (15.0, 25.0, "井编号"),
    (0.0, 15.0, "管道桩号"),
]

# =============================================================================
# 2.1 可勾选表头栏字典（16 栏，顺序即「标准版」自上而下的默认顺序）
#     height_mm / text_height_mm 为 None 时走自动适配
# =============================================================================
PROFILE_ROW_DEFS: List[Dict[str, Any]] = [
    {"key": "nat_ground_elev",   "label": "自然地面标高",   "height_mm": 15.0, "text_height_mm": 2.5,  "vertical": True,  "default_enabled": True},
    {"key": "des_ground_elev",   "label": "设计地面标高",   "height_mm": 15.0, "text_height_mm": 2.5,  "vertical": True,  "default_enabled": True},
    {"key": "pipe_invert_elev",  "label": "设计管内底标高", "height_mm": 15.0, "text_height_mm": 2.5,  "vertical": True,  "default_enabled": True},
    {"key": "pipe_cover",        "label": "管顶覆土",       "height_mm": 10.0, "text_height_mm": 2.5,  "vertical": True,  "default_enabled": True},
    {"key": "dia_slope",         "label": "管径及坡度",     "height_mm": 10.0, "text_height_mm": None, "vertical": False, "default_enabled": True},
    {"key": "horiz_dist",        "label": "平面距离",       "height_mm": 10.0, "text_height_mm": None, "vertical": False, "default_enabled": True},
    {"key": "well_no",           "label": "井编号",         "height_mm": 10.0, "text_height_mm": None, "vertical": False, "default_enabled": True},
    {"key": "pipe_station",      "label": "管道桩号",       "height_mm": 15.0, "text_height_mm": 2.5,  "vertical": True,  "default_enabled": True},
    {"key": "pipe_center_elev",  "label": "设计管中心标高", "height_mm": 15.0, "text_height_mm": 2.5,  "vertical": True,  "default_enabled": False},
    {"key": "pipe_invert_depth", "label": "管内底埋深",     "height_mm": 10.0, "text_height_mm": 2.5,  "vertical": True,  "default_enabled": False},
    {"key": "pipe_dia",          "label": "管径",           "height_mm": 10.0, "text_height_mm": None, "vertical": False, "default_enabled": False},
    {"key": "pipe_material",     "label": "管材",           "height_mm": 10.0, "text_height_mm": None, "vertical": False, "default_enabled": False},
    {"key": "slope_dist",        "label": "坡度及平面距离", "height_mm": 10.0, "text_height_mm": None, "vertical": False, "default_enabled": False},
    {"key": "well_no_spec",      "label": "井编号及规格",   "height_mm": 12.0, "text_height_mm": None, "vertical": False, "default_enabled": False},
    {"key": "plan_sketch",       "label": "平面简图",       "height_mm": 14.0, "text_height_mm": None, "vertical": False, "default_enabled": False},
    {"key": "dyn_free_head",     "label": "动水自由水头",   "height_mm": 12.0, "text_height_mm": 2.5,  "vertical": True,  "default_enabled": False},
]

PROFILE_ROW_DEF_MAP: Dict[str, Dict[str, Any]] = {d["key"]: d for d in PROFILE_ROW_DEFS}
PROFILE_ROW_ORDER: List[str] = [d["key"] for d in PROFILE_ROW_DEFS]

# 5 条图面曲线开关
PROFILE_CURVE_DEFS: List[Dict[str, Any]] = [
    {"key": "ground_line",   "label": "地面线（含 dmfh 地面短斜线）", "default": True},
    {"key": "pipe_line",     "label": "给水管道双线（管顶 + 管底）", "default": True},
    {"key": "dyn_hgl",       "label": "动水压线",                    "default": True},
    {"key": "static_hgl",    "label": "静水压线",                    "default": False},
    {"key": "ref_head_line", "label": "水头参考线",                  "default": False},
]

DEFAULT_REF_HEAD_M = 40.0

# 内置预设（曲线 + 表头栏顺序/勾选）
BUILTIN_PROFILE_PRESETS: Dict[str, Dict[str, Any]] = {
    "标准版": {
        "curves": {"ground_line": True, "pipe_line": True, "dyn_hgl": True, "static_hgl": False, "ref_head_line": False},
        "rows": [
            "nat_ground_elev", "des_ground_elev", "pipe_invert_elev", "pipe_cover",
            "dia_slope", "horiz_dist", "well_no", "pipe_station",
        ],
    },
    "精简版": {
        "curves": {"ground_line": True, "pipe_line": True, "dyn_hgl": True, "static_hgl": False, "ref_head_line": False},
        "rows": [
            "nat_ground_elev", "pipe_invert_elev", "pipe_cover",
            "dia_slope", "horiz_dist", "well_no", "pipe_station",
        ],
    },
    "管材与水力核查版": {
        "curves": {"ground_line": True, "pipe_line": True, "dyn_hgl": True, "static_hgl": False, "ref_head_line": False},
        "rows": [
            "nat_ground_elev", "pipe_invert_elev", "pipe_cover", "pipe_dia", "pipe_material",
            "slope_dist", "dyn_free_head", "well_no", "pipe_station",
        ],
    },
    "1215预设": {
        "curves": {"ground_line": True, "pipe_line": True, "dyn_hgl": True, "static_hgl": False, "ref_head_line": False},
        "rows": [
            "nat_ground_elev", "des_ground_elev", "pipe_center_elev", "pipe_cover",
            "pipe_material", "dia_slope", "horiz_dist", "well_no", "pipe_station",
        ],
    },
}


def _to_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return bool(default)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    txt = str(value).strip().lower()
    if txt in ("1", "true", "yes", "y", "on", "是", "勾选"):
        return True
    if txt in ("0", "false", "no", "n", "off", "否", "不勾选", ""):
        return False
    return bool(default)


def _to_optional_positive_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        val = float(value)
    except (TypeError, ValueError):
        return None
    if val <= 0.0:
        return None
    return round(val, 3)


def default_profile_config(ref_head_m: float = DEFAULT_REF_HEAD_M) -> Dict[str, Any]:
    """返回「标准版」完整配置对象（16 栏全部保留，8 栏启用）。"""
    rows: List[Dict[str, Any]] = []
    for d in PROFILE_ROW_DEFS:
        rows.append({
            "key": d["key"],
            "label": d["label"],
            "enabled": bool(d["default_enabled"]),
            "height_mm": None,
            "text_height_mm": None,
        })
    curves = {d["key"]: bool(d["default"]) for d in PROFILE_CURVE_DEFS}
    return {
        "curves": curves,
        "rows": rows,
        "ref_head_m": float(ref_head_m if ref_head_m is not None else DEFAULT_REF_HEAD_M),
        "preset_name": "标准版",
    }


def normalize_profile_config(
    raw: Optional[Dict[str, Any]] = None,
    include_static_hgl: Optional[bool] = None,
    ref_head_m_fallback: float = DEFAULT_REF_HEAD_M,
) -> Dict[str, Any]:
    """把前端/旧接口传入的 profile_config 规范为完整 16 栏结构。

    兼容：
    - `raw is None` -> 标准版；
    - `rows` 为字符串 key 列表（顺序即绘制顺序，未列出者视为未勾选，仍保留在 16 栏末尾关闭）；
    - `rows` 为 dict key -> {enabled, height_mm, text_height_mm}；
    - 旧参数 `include_static_hgl`（raw 未显式给出 static_hgl 时生效）。
    """
    cfg = default_profile_config(ref_head_m_fallback)

    raw_curves: Dict[str, Any] = {}
    raw_rows: Any = None
    raw_ref = None
    if isinstance(raw, dict):
        raw_curves = raw.get("curves") if isinstance(raw.get("curves"), dict) else {}
        raw_rows = raw.get("rows")
        raw_ref = raw.get("ref_head_m")
        if not raw_curves:
            # 兼容把曲线开关直接平铺在 profile_config 根上的写法
            for d in PROFILE_CURVE_DEFS:
                if d["key"] in raw:
                    raw_curves[d["key"]] = raw.get(d["key"])

    for d in PROFILE_CURVE_DEFS:
        key = d["key"]
        if key in raw_curves:
            cfg["curves"][key] = _to_bool(raw_curves.get(key), d["default"])
    # 兼容旧参数 include_static_hgl
    if isinstance(raw, dict) and "static_hgl" not in raw_curves and include_static_hgl is not None:
        cfg["curves"]["static_hgl"] = _to_bool(include_static_hgl, False)
    elif raw is None and include_static_hgl is not None:
        cfg["curves"]["static_hgl"] = _to_bool(include_static_hgl, False)
    if cfg["curves"].get("static_hgl") and "dyn_hgl" not in raw_curves and raw is None:
        # 旧版“叠加静水压线”语义默认仍画动水压线
        cfg["curves"]["dyn_hgl"] = True

    try:
        ref_val = float(raw_ref) if raw_ref not in (None, "") else float(ref_head_m_fallback)
    except (TypeError, ValueError):
        ref_val = float(ref_head_m_fallback)
    cfg["ref_head_m"] = round(max(0.0, min(500.0, ref_val)), 2)

    # ---- 表头栏顺序与属性 ----
    ordered_keys: List[str] = []
    row_attr: Dict[str, Dict[str, Any]] = {}

    if isinstance(raw_rows, list):
        for item in raw_rows:
            if isinstance(item, str):
                key = item.strip()
                if key in PROFILE_ROW_DEF_MAP and key not in ordered_keys:
                    ordered_keys.append(key)
                    row_attr[key] = {"enabled": True, "height_mm": None, "text_height_mm": None}
            elif isinstance(item, dict):
                key = str(item.get("key") or "").strip()
                if key in PROFILE_ROW_DEF_MAP and key not in ordered_keys:
                    ordered_keys.append(key)
                    row_attr[key] = {
                        "enabled": _to_bool(item.get("enabled"), True),
                        "height_mm": _to_optional_positive_float(item.get("height_mm")),
                        "text_height_mm": _to_optional_positive_float(item.get("text_height_mm")),
                    }
    elif isinstance(raw_rows, dict):
        for key, item in raw_rows.items():
            key_s = str(key or "").strip()
            if key_s not in PROFILE_ROW_DEF_MAP:
                continue
            ordered_keys.append(key_s)
            if isinstance(item, dict):
                row_attr[key_s] = {
                    "enabled": _to_bool(item.get("enabled"), True),
                    "height_mm": _to_optional_positive_float(item.get("height_mm")),
                    "text_height_mm": _to_optional_positive_float(item.get("text_height_mm")),
                }
            else:
                row_attr[key_s] = {"enabled": _to_bool(item, True), "height_mm": None, "text_height_mm": None}

    if not ordered_keys:
        # raw 未给出任何有效 rows（含 raw=None）-> 回落标准版启用集合
        ordered_keys = [r["key"] for r in cfg["rows"] if r["enabled"]] or list(PROFILE_ROW_ORDER)
        for key in ordered_keys:
            row_attr.setdefault(key, {"enabled": True, "height_mm": None, "text_height_mm": None})

    # 未显式列出的 16 栏补在末尾并关闭，保证结构完整
    for key in PROFILE_ROW_ORDER:
        if key not in ordered_keys:
            ordered_keys.append(key)
            row_attr[key] = {"enabled": False, "height_mm": None, "text_height_mm": None}

    rows_out: List[Dict[str, Any]] = []
    for key in ordered_keys:
        meta = PROFILE_ROW_DEF_MAP[key]
        attr = row_attr.get(key) or {"enabled": False, "height_mm": None, "text_height_mm": None}
        rows_out.append({
            "key": key,
            "label": meta["label"],
            "enabled": bool(attr.get("enabled")),
            "height_mm": attr.get("height_mm"),
            "text_height_mm": attr.get("text_height_mm"),
        })
    cfg["rows"] = rows_out
    return cfg


def profile_config_hash(cfg: Dict[str, Any]) -> str:
    """配置指纹（用于动态表头块命名，避免块名冲突）。"""
    payload = {
        "rows": [
            {
                "key": r["key"],
                "enabled": bool(r["enabled"]),
                "h": r.get("height_mm"),
                "t": r.get("text_height_mm"),
            }
            for r in cfg.get("rows") or []
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def enabled_profile_rows(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [r for r in (cfg.get("rows") or []) if r.get("enabled")]


def compute_header_layout(cfg: Dict[str, Any], paper_size: str = "A2") -> Dict[str, Any]:
    """按已启用栏顺序计算动态行高、表头总高与图面净高。

    行顺序语义：列表首位 = 表头最上一栏，末位 = 最下一栏（桩号）。
    表头过高时按比例整体压缩，保证曲线区最小安全净高不塌陷。
    """
    spec = get_paper_spec(paper_size)
    paper_key = str(paper_size or "A2").strip().upper()
    header_w = float(spec["header_w"])

    old_grid_rel = float(spec["grid_base_y_rel"])
    old_lower_max = float(spec["lower_max_h"])
    table_top_ceiling = float(spec["header_y0"]) + old_grid_rel + old_lower_max
    # 表头底 -> 曲线网格底的净空（A2 沿用 10mm，A3 沿用 7mm，保证标准版几何 100% 复刻旧图）
    grid_gap = 10.0 if paper_key == "A2" else 7.0
    min_curve_h = 70.0 if paper_key == "A2" else 50.0
    # 表头底 y=header_y0，表头顶 = header_y0+header_total_h；其上再留 grid_gap 起曲线网格
    max_header_h = max(40.0, table_top_ceiling - float(spec["header_y0"]) - grid_gap - min_curve_h)

    en_rows = enabled_profile_rows(cfg)
    if not en_rows:
        # 一栏未勾选时兜底保留桩号，避免表格高度为 0
        fallback = PROFILE_ROW_DEF_MAP["pipe_station"]
        en_rows = [{
            "key": "pipe_station", "label": fallback["label"], "enabled": True,
            "height_mm": None, "text_height_mm": None,
        }]

    heights: List[float] = []
    for r in en_rows:
        meta = PROFILE_ROW_DEF_MAP[r["key"]]
        h = _to_optional_positive_float(r.get("height_mm"))
        if h is None:
            h = float(meta["height_mm"])
        heights.append(max(4.0, min(40.0, h)))

    raw_total = sum(heights)
    scale = 1.0
    if raw_total > max_header_h + 1e-6:
        scale = max_header_h / raw_total
        heights = [max(4.0, round(h * scale, 3)) for h in heights]
        # 收缩后按比例校正总高
        diff = raw_total * scale - sum(heights)
        if abs(diff) > 1e-6 and heights:
            heights[-1] = round(max(4.0, heights[-1] + diff), 3)

    header_total_h = round(sum(heights), 3)
    lower_max_h = round(table_top_ceiling - (float(spec["header_y0"]) + header_total_h + grid_gap), 3)

    layout_rows: List[Dict[str, Any]] = []
    cur_top = header_total_h
    n_rows = len(en_rows)
    for idx, r in enumerate(en_rows):
        meta = PROFILE_ROW_DEF_MAP[r["key"]]
        h = heights[idx]
        y_top = round(cur_top, 3)
        y_bot = 0.0 if idx == n_rows - 1 else round(max(0.0, cur_top - h), 3)
        layout_rows.append({
            "key": r["key"],
            "label": meta["label"],
            "height_mm": round(y_top - y_bot, 3),
            "y_bot": y_bot,
            "y_top": y_top,
            "vertical": bool(meta["vertical"]),
            "default_text_height_mm": meta["text_height_mm"],
            "user_text_height_mm": _to_optional_positive_float(r.get("text_height_mm")),
        })
        cur_top = y_bot

    return {
        "paper_size": paper_key,
        "header_w": header_w,
        "header_total_h": header_total_h,
        # 相对 header_y0 的表格顶到曲线网格底的距离（表头顶 + grid_gap）
        "grid_base_y_rel": round(header_total_h + grid_gap, 3),
        "lower_max_h": max(30.0, lower_max_h),
        "table_top_ceiling": table_top_ceiling,
        "max_header_h": round(max_header_h, 3),
        "row_scale": round(scale, 5),
        "rows": layout_rows,
        "block_name": f"ZDM_表头_H{profile_config_hash(cfg)}",
    }


def build_dynamic_header_block(doc: Drawing, layout: Dict[str, Any]) -> str:
    """按动态行高生成表头块，返回块名（幂等，重复调用直接复用）。"""
    block_name = str(layout.get("block_name") or "ZDM_表头_H")
    if block_name in doc.blocks:
        return block_name
    hw = float(layout.get("header_w") or 35.0)
    total_h = float(layout.get("header_total_h") or 100.0)
    lay = "00"
    blk = doc.blocks.new(name=block_name, base_point=(0.0, 0.0))
    blk.add_line((0.0, 0.0), (0.0, total_h), dxfattribs={"layer": lay})
    blk.add_line((hw, 0.0), (hw, total_h), dxfattribs={"layer": lay})
    blk.add_line((0.0, 0.0), (hw, 0.0), dxfattribs={"layer": lay})
    for row in layout.get("rows") or []:
        y_top = float(row["y_top"])
        y_bot = float(row["y_bot"])
        blk.add_line((0.0, y_top), (hw, y_top), dxfattribs={"layer": lay})
        # 栏头文字：行高 >= 8mm 用 3.2mm，窄行按行高收敛，始终不压线
        txt_h = min(3.5, max(1.6, min(3.2, (y_top - y_bot) * 0.46)))
        est_w = len(str(row["label"])) * txt_h
        if est_w > hw - 2.0:
            txt_h = max(1.5, (hw - 2.0) / max(1.0, len(str(row["label"]))))
        _add_centered_text(blk, str(row["label"]), hw * 0.5, 0.5 * (y_bot + y_top), txt_h, "HyStandard", lay, color=7)
    return block_name


def get_paper_spec(paper_size: str) -> Dict[str, float]:
    key = str(paper_size or "A2").strip().upper()
    if key not in PAPER_SPECS:
        raise ValueError(f"不支持的图幅规格 '{paper_size}'，仅支持：A2 / A3。")
    return PAPER_SPECS[key]


def _add_ttf_style(
    doc: Drawing,
    name: str,
    font_file: str,
    font_family: str,
    width: float,
) -> None:
    if name in doc.styles:
        st = doc.styles.get(name)
        st.dxf.font = font_file
        st.dxf.width = width
    else:
        st = doc.styles.add(name, font=font_file, dxfattribs={"width": width})
    # 写入 ACAD 扩展字体族名，确保 AutoCAD 原生识别 TrueType 中文字体
    try:
        st.set_extended_font_data(font_family=font_family, italic=False, bold=False)
    except Exception:
        pass


def setup_layers_styles_linetypes(doc: Drawing) -> None:
    """初始化高保真参考图线型、文字样式、图层与系统变量。"""
    doc.header["$MEASUREMENT"] = 1      # 公制 mm
    doc.header["$INSUNITS"] = 4         # 毫米
    doc.header["$LTSCALE"] = 1.0
    doc.header["$CELTSCALE"] = 1.0
    doc.header["$DIMSCALE"] = 1.0
    doc.header["$LWDISPLAY"] = 1

    # 1. 线型
    if "CONTINUOUS" not in doc.linetypes and "Continuous" not in doc.linetypes:
        doc.linetypes.add("CONTINUOUS", pattern=[0.0], description="Solid line")
    if "ACAD_ISO04W100" not in doc.linetypes:
        doc.linetypes.add(
            "ACAD_ISO04W100",
            pattern=[30.0, 24.0, -3.0, 0.0, -3.0],
            description="ISO long-dash dot ____ . ____ . ____ . ____ . _",
        )
    if "DASHED" not in doc.linetypes:
        doc.linetypes.add(
            "DASHED",
            pattern=[12.0, 8.0, -4.0],
            description="Dashed __ __ __ __ __",
        )

    # 2. 文字样式（与参考图完全一致；AutoCAD 规范禁止非外部参照符号名含竖线 |，故标题栏样式沿用参考图原生 biaotilan）
    _add_ttf_style(doc, "HyStandard", "simsun.ttc", "SimSun", 0.6)
    _add_ttf_style(doc, "仿宋_GB2312", "simfang.ttf", "FangSong", 0.8)
    _add_ttf_style(doc, "biaotilan", "simsun.ttc", "SimSun", 1.0)
    doc.header["$TEXTSTYLE"] = "HyStandard"

    # 3. 图层
    for lname, cfg in ZDM_LAYERS.items():
        if lname in doc.layers:
            lay = doc.layers.get(lname)
            lay.dxf.color = int(cfg["color"])
            lay.dxf.linetype = cfg["linetype"]
        else:
            doc.layers.add(
                lname,
                color=int(cfg["color"]),
                linetype=cfg["linetype"],
            )


def _add_rect_poly(
    container: Any,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    layer: str,
    const_width: float = 0.0,
    color: Optional[int] = None,
    lineweight: Optional[int] = None,
) -> None:
    attribs: Dict[str, Any] = {"layer": layer, "const_width": const_width}
    if color is not None:
        attribs["color"] = color
    if lineweight is not None:
        attribs["lineweight"] = lineweight
    container.add_lwpolyline(
        [(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
        close=True,
        dxfattribs=attribs,
    )


def _add_centered_text(
    container: Any,
    text: str,
    x: float,
    y: float,
    height: float,
    style: str,
    layer: str,
    color: Optional[int] = None,
) -> None:
    attribs: Dict[str, Any] = {
        "layer": layer,
        "style": style,
        "char_height": height,
        "attachment_point": 5,  # Middle Center
        "insert": (x, y),
    }
    if color is not None:
        attribs["color"] = color
    container.add_mtext(text, dxfattribs=attribs)


def build_symbol_blocks(doc: Drawing) -> None:
    """创建参考图 4 个精确符号块：dmfh、DistLabelSymbol1、箭头2、燃气断面。"""
    # 1. dmfh（地面短斜线填充符号，9 条线完全按参考图块坐标复刻）
    if "dmfh" not in doc.blocks:
        blk = doc.blocks.new(name="dmfh", base_point=(0.0, 0.0))
        dmfh_lines = [
            ((-1.008688, -0.950001), (-0.504285, -1.485564)),
            ((-1.499327, 0.044924), (-3.043578, -1.409480)),
            ((-0.749664, 0.022462), (-2.293914, -1.431942)),
            ((0.0, 0.0), (-1.544251, -1.454404)),
            ((2.248991, -0.067385), (1.090803, -1.158188)),
            ((1.499327, -0.044924), (0.727202, -0.772125)),
            ((-0.516995, -0.486916), (0.450493, -1.514171)),
            ((2.998654, -0.089847), (1.454404, -1.544251)),
            ((0.0, 0.0), (1.454404, -1.544251)),
        ]
        for p1, p2 in dmfh_lines:
            blk.add_line(p1, p2, dxfattribs={"layer": "0", "color": 0, "linetype": "CONTINUOUS"})

    # 2. DistLabelSymbol1（45° 加粗斜短线，cw=1.0，ByBlock 颜色）
    if "DistLabelSymbol1" not in doc.blocks:
        blk = doc.blocks.new(name="DistLabelSymbol1", base_point=(0.0, 0.0))
        blk.add_lwpolyline(
            [(-3.535534, -3.535534), (3.535534, 3.535534)],
            dxfattribs={"layer": "0", "color": 0, "linetype": "ByBlock", "const_width": 1.0},
        )

    # 3. 箭头2（总长 15.0mm，朝 +X，用于纵/横比例尺 L 形洋红箭头）
    if "箭头2" not in doc.blocks:
        blk = doc.blocks.new(name="箭头2", base_point=(0.0, 0.0))
        blk.add_line((7.5, 0.0), (-7.5, 0.0), dxfattribs={"layer": "0", "color": 0})
        blk.add_line((7.5, 0.0), (2.5, -0.5), dxfattribs={"layer": "0", "color": 0})
        blk.add_line((7.5, 0.0), (2.5, 0.5), dxfattribs={"layer": "0", "color": 0})

    # 4. 燃气断面（直径 1.0 闭合圆，缩放 2.0 放于分叉口标示支管断面）
    if "燃气断面" not in doc.blocks:
        blk = doc.blocks.new(name="燃气断面", base_point=(0.0, 0.0))
        blk.add_lwpolyline(
            [(-0.5, 0.0, 0.0, 0.0, 1.0), (0.5, 0.0, 0.0, 0.0, 1.0)],
            close=True,
            dxfattribs={"layer": "0", "color": 0},
        )


def build_header_block(doc: Drawing) -> None:
    """创建标准纵断面表头块 `ZDM_表头标准`（35.0 × 100.0 mm，底栏为“管道桩号”）。"""
    if "ZDM_表头标准" in doc.blocks:
        return
    blk = doc.blocks.new(name="ZDM_表头标准", base_point=(0.0, 0.0))
    lay = "00"
    # 左右外边线
    blk.add_line((0.0, 0.0), (0.0, 100.0), dxfattribs={"layer": lay})
    blk.add_line((35.0, 0.0), (35.0, 100.0), dxfattribs={"layer": lay})
    # 底线与各栏顶线 + 居中栏头文字
    blk.add_line((0.0, 0.0), (35.0, 0.0), dxfattribs={"layer": lay})
    for y0, y1, title in HEADER_ROWS:
        blk.add_line((0.0, y1), (35.0, y1), dxfattribs={"layer": lay})
        cy = 0.5 * (y0 + y1)
        _add_centered_text(blk, title, 17.5, cy, 3.5, "HyStandard", lay, color=7)


def build_frame_blocks(doc: Drawing) -> None:
    """创建标准横向 A2 图框 `TK-A2`（594×420）与 A3 图框 `TK-A3`（420×297），标题栏内容全部留空。"""
    lay = "TK-A2_图签"
    sty = "biaotilan"

    # ---------------- TK-A2 (594 x 420 mm) ----------------
    if "TK-A2" not in doc.blocks:
        blk = doc.blocks.new(name="TK-A2", base_point=(0.0, 0.0))
        # 外图幅裁切框 [0,0]..[594,420] (cw=0)
        _add_rect_poly(blk, 0.0, 0.0, 594.0, 420.0, layer=lay, const_width=0.0)
        # 内图框线 [25,10]..[584,410] (左装订 25mm，余三边 10mm，cw=1.0)
        _add_rect_poly(blk, 25.0, 10.0, 584.0, 410.0, layer=lay, const_width=1.0)

        # 右下角标题栏/会签栏外框 X=[464, 584] (W=120) × Y=[10, 71] (H=61)
        blk.add_lwpolyline(
            [(464.0, 10.0), (464.0, 71.0), (584.0, 71.0)],
            dxfattribs={"layer": lay, "lineweight": 40, "const_width": 0.4},
        )
        # 水平分隔线（严格复刻参考图 Y 位置）
        h_lines = [
            (464.0, 584.0, 17.0),
            (464.0, 584.0, 24.0),
            (464.0, 514.0, 31.0),
            (464.0, 514.0, 38.0),
            (464.0, 584.0, 45.0),
            (464.0, 514.0, 52.0),
            (564.0, 584.0, 52.0),
            (464.0, 584.0, 59.0),
        ]
        for x0, x1, y in h_lines:
            blk.add_line((x0, y), (x1, y), dxfattribs={"layer": lay})

        # 竖向分隔线（严格复刻参考图 X 位置）
        v_lines = [
            (479.0, 10.0, 59.0),
            (494.0, 17.0, 59.0),
            (514.0, 10.0, 59.0),
            (529.0, 10.0, 24.0),
            (549.0, 17.0, 24.0),
            (564.0, 17.0, 24.0),
            (564.0, 45.0, 59.0),
        ]
        for x, y0, y1 in v_lines:
            blk.add_line((x, y0), (x, y1), dxfattribs={"layer": lay})

        # 左侧 7 行固定职务栏头（签字、姓名、证号格全部留空！）
        left_roles = [
            (55.5, "批准"),
            (48.5, "核定"),
            (41.5, "审查"),
            (34.5, "校核"),
            (27.5, "设计"),
            (20.5, "制图"),
            (13.5, "设计证号"),
        ]
        for cy, lbl in left_roles:
            _add_centered_text(blk, lbl, 471.5, cy, 2.5, sty, lay)

        # 右侧固定栏头（工程名、阶段专业、图名、比例值、日期值、图号值全部留空！）
        _add_centered_text(blk, "比 例", 521.5, 20.5, 2.5, sty, lay)
        _add_centered_text(blk, "日 期", 556.5, 20.5, 2.5, sty, lay)
        _add_centered_text(blk, "图 号", 521.5, 13.5, 2.5, sty, lay)

    # ---------------- TK-A3 (420 x 297 mm) ----------------
    if "TK-A3" not in doc.blocks:
        blk = doc.blocks.new(name="TK-A3", base_point=(0.0, 0.0))
        _add_rect_poly(blk, 0.0, 0.0, 420.0, 297.0, layer=lay, const_width=0.0)
        _add_rect_poly(blk, 25.0, 10.0, 410.0, 287.0, layer=lay, const_width=1.0)

        # 紧凑国标空白标题栏 X=[300, 410] (W=110) × Y=[10, 52] (H=42, 7行×5mm + 7mm顶栏)
        xL, xR = 300.0, 410.0
        yB, yT = 10.0, 52.0
        blk.add_lwpolyline(
            [(xL, yB), (xL, yT), (xR, yT)],
            dxfattribs={"layer": lay, "lineweight": 40, "const_width": 0.4},
        )
        # 7 行 × 5mm = 35mm (Y=10..45)，顶栏 Y=45..52 (H=7mm)
        for y in (15.0, 20.0, 35.0, 45.0):
            blk.add_line((xL, y), (xR, y), dxfattribs={"layer": lay})
        for y in (25.0, 30.0, 40.0):
            blk.add_line((xL, y), (344.0, y), dxfattribs={"layer": lay})
        blk.add_line((392.0, 40.0), (xR, 40.0), dxfattribs={"layer": lay})

        # 竖线
        for x, y0, y1 in [
            (313.0, 10.0, 45.0),
            (327.0, 15.0, 45.0),
            (344.0, 10.0, 45.0),
            (357.0, 10.0, 20.0),
            (375.0, 15.0, 20.0),
            (388.0, 15.0, 20.0),
            (392.0, 35.0, 45.0),
        ]:
            blk.add_line((x, y0), (x, y1), dxfattribs={"layer": lay})

        for cy, lbl in [
            (42.5, "批准"),
            (37.5, "核定"),
            (32.5, "审查"),
            (27.5, "校核"),
            (22.5, "设计"),
            (17.5, "制图"),
            (12.5, "证号"),
        ]:
            _add_centered_text(blk, lbl, 306.5, cy, 2.0, sty, lay)

        _add_centered_text(blk, "比 例", 350.5, 17.5, 2.0, sty, lay)
        _add_centered_text(blk, "日 期", 381.5, 17.5, 2.0, sty, lay)
        _add_centered_text(blk, "图 号", 350.5, 12.5, 2.0, sty, lay)


def build_notes_and_legend_blocks(
    doc: Drawing,
    cover_m: float = 1.0,
    sdr_desc: str = "1.0MPa（SDR17）/1.6MPa（SDR11）",
    custom_notes: Optional[List[str]] = None,
) -> None:
    """创建工程说明块 `纵断说明` 与规范图例块 `纵断块`。"""
    # 1. 纵断说明（原点在文字左上角，插入 A2 的 (33.0, 60.5)）
    if "纵断说明" in doc.blocks:
        doc.blocks.delete_block("纵断说明", safe=False)
    blk_note = doc.blocks.new(name="纵断说明", base_point=(0.0, 0.0))
    if custom_notes:
        note_text = "\\P".join(custom_notes)
    else:
        cov_s = f"{cover_m:.2f}".rstrip("0").rstrip(".")
        note_lines = [
            "说明：",
            "  1.图中高程以m计，桩号以km+m计，管径以mm计，其余单位尺寸以cm计。",
            "  2.管道规格见管道平面及纵断面表，管道采用PE100级给水管（GB/T 13663.2），",
            f"    公称压力等级为{sdr_desc}。",
            f"  3.图示管线桩号为管线水平投影长度，管顶标准覆土厚度为{cov_s}m。",
            "  4.本工程采用2000国家大地坐标系（CGCS2000），高程系统为1985国家高程基准。",
            "  5.其他未尽事宜，按照国家现行相关水利与给水规范及标准执行。",
        ]
        note_text = "\\P".join(note_lines)

    blk_note.add_mtext(
        note_text,
        dxfattribs={
            "layer": "0管道轴线",
            "color": 7,
            "style": "仿宋_GB2312",
            "char_height": 2.6,
            "width": 145.0,
            "attachment_point": 1,  # Top Left
            "line_spacing_factor": 1.15,
            "insert": (0.0, 0.0),
        },
    )

    # 2. 纵断块（规范图例表，82.0 × 23.8 mm + 标题“图 例”，原点在表格左下角）
    if "纵断块" in doc.blocks:
        doc.blocks.delete_block("纵断块", safe=False)
    blk_leg = doc.blocks.new(name="纵断块", base_point=(0.0, 0.0))
    lay_tbl = "0管道轴线"
    sty_leg = "仿宋_GB2312"

    row_h = 3.4
    n_rows = 7  # 1 表头 + 6 数据行
    tbl_h = row_h * n_rows  # 23.8
    tbl_w = 82.0

    # 标题 “图 例”
    _add_centered_text(blk_leg, "图 例", tbl_w * 0.5, tbl_h + 2.2, 3.2, sty_leg, lay_tbl, color=7)

    # 表格横线
    for r in range(n_rows + 1):
        y = r * row_h
        blk_leg.add_line((0.0, y), (tbl_w, y), dxfattribs={"layer": lay_tbl, "color": 7})

    # 表格竖线（左右各 3 列：编号 4.5 | 图例 16.0 | 名称 20.5）
    col_xs = [0.0, 4.5, 20.5, 41.0, 45.5, 61.5, 82.0]
    for x in col_xs:
        blk_leg.add_line((x, 0.0), (x, tbl_h), dxfattribs={"layer": lay_tbl, "color": 7})

    # 表头文字（最顶行 r=6）
    hdr_cy = tbl_h - 0.5 * row_h
    for x0, x1, txt in [
        (0.0, 4.5, "编号"),
        (4.5, 20.5, "图例"),
        (20.5, 41.0, "名称"),
        (41.0, 45.5, "编号"),
        (45.5, 61.5, "图例"),
        (61.5, 82.0, "名称"),
    ]:
        _add_centered_text(blk_leg, txt, 0.5 * (x0 + x1), hdr_cy, 2.0, sty_leg, lay_tbl, color=7)

    # 左侧 6 项（r_idx 0..5 自上而下）
    left_items = [
        ("1", "管道", "pipe"),
        ("2", "管道桩号", "station"),
        ("3", "现状地面线", "ground"),
        ("4", "排泥井", "jspn"),
        ("5", "排气井", "jspq"),
        ("6", "阀门井", "jsfm"),
    ]
    # 右侧 6 项
    right_items = [
        ("7", "动水压线", "hgl"),
        ("8", "镇墩", "thrust"),
        ("9", "支管分叉断面", "branch"),
        ("10", "井室", "well_box"),
        ("11", "节点中轴线", "centerline"),
        ("12", "一般节点", "js_node"),
    ]

    def _draw_legend_row(col_offset: float, row_idx: int, num_s: str, name_s: str, sym_kind: str) -> None:
        cy = tbl_h - (row_idx + 1.5) * row_h
        sym_cx = col_offset + 12.5
        _add_centered_text(blk_leg, num_s, col_offset + 2.25, cy, 1.9, sty_leg, lay_tbl, color=7)
        _add_centered_text(blk_leg, name_s, col_offset + 30.75, cy, 1.9, sty_leg, lay_tbl, color=7)

        if sym_kind == "pipe":
            blk_leg.add_lwpolyline(
                [(sym_cx - 5.2, cy + 0.65), (sym_cx + 5.2, cy + 0.65)],
                dxfattribs={"layer": "给水纵断主管", "color": 1, "lineweight": 50, "const_width": 0.35},
            )
            blk_leg.add_lwpolyline(
                [(sym_cx - 5.2, cy - 0.65), (sym_cx + 5.2, cy - 0.65)],
                dxfattribs={"layer": "给水纵断主管", "color": 1, "lineweight": 50, "const_width": 0.35},
            )
        elif sym_kind == "station":
            _add_centered_text(blk_leg, "K0+000.000", sym_cx, cy, 1.65, sty_leg, lay_tbl, color=7)
        elif sym_kind == "ground":
            blk_leg.add_lwpolyline(
                [(sym_cx - 5.4, cy + 0.45), (sym_cx + 5.4, cy + 0.45)],
                dxfattribs={"layer": "设计地面线", "color": 7, "lineweight": 60, "const_width": 0.45},
            )
            blk_leg.add_blockref(
                "dmfh", (sym_cx - 2.6, cy + 0.45),
                dxfattribs={"layer": "自然地面线", "color": 8, "xscale": 0.62, "yscale": 0.62},
            )
            blk_leg.add_blockref(
                "dmfh", (sym_cx + 2.6, cy + 0.45),
                dxfattribs={"layer": "自然地面线", "color": 8, "xscale": 0.62, "yscale": 0.62},
            )
        elif sym_kind == "jspn":
            _add_centered_text(blk_leg, "JSPN-", sym_cx, cy, 1.7, sty_leg, lay_tbl, color=7)
        elif sym_kind == "jspq":
            _add_centered_text(blk_leg, "JSPQ-", sym_cx, cy, 1.7, sty_leg, lay_tbl, color=7)
        elif sym_kind == "jsfm":
            _add_centered_text(blk_leg, "JSFM-", sym_cx, cy, 1.7, sty_leg, lay_tbl, color=7)
        elif sym_kind == "hgl":
            blk_leg.add_lwpolyline(
                [(sym_cx - 5.2, cy), (sym_cx + 5.2, cy)],
                dxfattribs={"layer": "00", "color": 1, "const_width": 0.0},
            )
        elif sym_kind == "thrust":
            _add_rect_poly(
                blk_leg, sym_cx - 1.3, cy - 0.9, sym_cx + 1.3, cy + 0.9,
                layer="00", const_width=0.2, color=7, lineweight=25,
            )
        elif sym_kind == "branch":
            blk_leg.add_blockref(
                "燃气断面", (sym_cx, cy),
                dxfattribs={"layer": "给水纵断支管", "color": 7, "xscale": 2.0, "yscale": 2.0},
            )
        elif sym_kind == "well_box":
            _add_rect_poly(
                blk_leg, sym_cx - 1.0, cy - 1.1, sym_cx + 1.0, cy + 1.1,
                layer="给水纵断节点", const_width=0.3, color=7, lineweight=30,
            )
        elif sym_kind == "centerline":
            blk_leg.add_lwpolyline(
                [(sym_cx - 5.2, cy), (sym_cx + 5.2, cy)],
                dxfattribs={"layer": "给水纵断节点", "color": 2, "linetype": "ACAD_ISO04W100"},
            )
        elif sym_kind == "js_node":
            _add_centered_text(blk_leg, "JS-", sym_cx, cy, 1.7, sty_leg, lay_tbl, color=7)

    for idx, (num_s, name_s, kind) in enumerate(left_items):
        _draw_legend_row(0.0, idx, num_s, name_s, kind)
    for idx, (num_s, name_s, kind) in enumerate(right_items):
        _draw_legend_row(41.0, idx, num_s, name_s, kind)


def create_zdm_document(
    cover_m: float = 1.0,
    sdr_desc: str = "1.0MPa（SDR17）/1.6MPa（SDR11）",
    custom_notes: Optional[List[str]] = None,
    profile_config: Optional[Dict[str, Any]] = None,
    paper_size: str = "A2",
) -> Tuple[Drawing, Dict[str, Any], Dict[str, Any]]:
    """创建一个干净的 R2010 DXF 文档并预置全部标准图层、样式、线型和图块。

    返回 `(doc, profile_config, header_layout)`；`profile_config` 为规范化后的完整 16 栏配置，
    `header_layout` 为按当前图幅计算的动态行高布局（含动态表头块名）。
    """
    cfg = normalize_profile_config(profile_config)
    layout = compute_header_layout(cfg, paper_size)
    doc = ezdxf.new("R2010", setup=False)
    setup_layers_styles_linetypes(doc)
    build_symbol_blocks(doc)
    # 保留旧固定表头块（向后兼容仍有外部引用），同时生成配置哈希命名的动态表头块
    build_header_block(doc)
    build_dynamic_header_block(doc, layout)
    build_frame_blocks(doc)
    build_notes_and_legend_blocks(doc, cover_m=cover_m, sdr_desc=sdr_desc, custom_notes=custom_notes)
    return doc, cfg, layout
