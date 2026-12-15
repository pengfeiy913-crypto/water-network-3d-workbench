"""DWG / DXF / JSON 原坐标闭合曲线导入划片区引擎（ezdxf + Shapely + 只读 accoreconsole 钩子）。

支持：
1. .dxf 直接解析：读取指定图层或自动扫描全部含闭合 LWPOLYLINE / POLYLINE 的图层，保留 CGCS2000 原坐标，
   并自动提取同图层或区域内 TEXT / MTEXT 作为片区默认中文名（无文字时自动命名为 导入片区-1, 2...）。
2. .json / .geojson 解析：兼容 GeoJSON FeatureCollection / Feature 及简易多边形 JSON。
3. .dwg 只读预留钩子：通过 AutoCAD accoreconsole.exe + 临时 AutoLISP 只读提取指定图层闭合多段线与注记，
   严禁保存或修改任何原始 DWG 文件！
4. 空间归属：使用 shapely Polygon/Point 对全网 350 节点执行点在多边形内判定，返回前端与 engine/hydraulics.py
   可直接消费的标准 custom_zones 与统计信息。
"""

from __future__ import annotations

import base64
import glob
import json
import math
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import ezdxf
from ezdxf import path as ezpath
from shapely.geometry import Point, Polygon

from engine.hydraulics import _resolve_node_idx


def _clean_cad_text(raw: str) -> str:
    """清理 CAD TEXT/MTEXT 中的控制码（如 \\P、字体格式花括号等），提取纯净中文名称。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    s = s.replace("\\P", " ").replace("\\p", " ")
    # 剥离类似 {\fSimHei|b0|i0;文本} 的控制前缀
    s = re.sub(r"\\[A-Za-z][^;]*;", "", s)
    s = s.replace("{", "").replace("}", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _make_valid_polygon(coords: List[Tuple[float, float]]) -> Optional[Polygon]:
    """将顶点列表构造为有效 Shapely Polygon（自动修复自交多边形）。"""
    if len(coords) < 3:
        return None
    pts = [(float(x), float(y)) for x, y in coords]
    if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 1e-6:
        pts.append(pts[0])
    if len(pts) < 4:
        return None
    poly = Polygon(pts)
    if not poly.is_valid:
        repaired = poly.buffer(0)
        if repaired.is_empty:
            return None
        if repaired.geom_type == "Polygon":
            poly = repaired
        elif repaired.geom_type == "MultiPolygon":
            poly = max(repaired.geoms, key=lambda g: g.area)
        else:
            return None
    if poly.area <= 1e-6:
        return None
    return poly


def _extract_poly_coords_from_entity(entity: Any, flatten_tol: float = 0.5) -> Optional[List[Tuple[float, float]]]:
    """从 DXF LWPOLYLINE / 2D POLYLINE 提取闭合原坐标点序列（自动离散含凸度圆弧）。"""
    etype = entity.dxftype()
    if etype == "LWPOLYLINE":
        raw_pts = [(float(p[0]), float(p[1])) for p in entity.get_points("xy")]
        if len(raw_pts) < 3:
            return None
        is_closed = bool(entity.closed) or (
            math.hypot(raw_pts[0][0] - raw_pts[-1][0], raw_pts[0][1] - raw_pts[-1][1]) <= 1e-3
        )
        if not is_closed:
            return None
        try:
            p = ezpath.make_path(entity)
            flat = [(float(v.x), float(v.y)) for v in p.flattening(flatten_tol)]
            if len(flat) >= 3:
                return flat
        except Exception:
            pass
        return raw_pts

    if etype == "POLYLINE":
        if entity.is_3d_polyline or entity.is_poly_face_mesh or entity.is_polygon_mesh:
            return None
        raw_pts = [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in entity.vertices]
        if len(raw_pts) < 3:
            return None
        is_closed = bool(entity.is_closed) or (
            math.hypot(raw_pts[0][0] - raw_pts[-1][0], raw_pts[0][1] - raw_pts[-1][1]) <= 1e-3
        )
        if not is_closed:
            return None
        try:
            p = ezpath.make_path(entity)
            flat = [(float(v.x), float(v.y)) for v in p.flattening(flatten_tol)]
            if len(flat) >= 3:
                return flat
        except Exception:
            pass
        return raw_pts

    return None


def _match_text_name_for_polygon(
    poly: Polygon,
    poly_layer: str,
    texts: List[Dict[str, Any]],
    fallback_idx: int,
) -> str:
    """为闭合多边形匹配同图层/区域内文字注记作为片区名称；无匹配时自动命名为 导入片区-k。"""
    rep = poly.representative_point()
    inside_same: List[Tuple[float, str]] = []
    inside_any: List[Tuple[float, str]] = []
    nearby_same: List[Tuple[float, str]] = []
    near_thresh = max(20.0, 0.25 * math.sqrt(max(poly.area, 1.0)))

    for t in texts:
        txt = t["text"]
        if not txt:
            continue
        pt = Point(t["x"], t["y"])
        same_layer = (t["layer"].lower() == poly_layer.lower())
        if poly.covers(pt):
            dist = pt.distance(rep)
            if same_layer:
                inside_same.append((dist, txt))
            else:
                inside_any.append((dist, txt))
        elif same_layer:
            d_b = poly.distance(pt)
            if d_b <= near_thresh:
                nearby_same.append((d_b, txt))

    if inside_same:
        inside_same.sort(key=lambda x: x[0])
        return inside_same[0][1]
    if inside_any:
        inside_any.sort(key=lambda x: x[0])
        return inside_any[0][1]
    if nearby_same:
        nearby_same.sort(key=lambda x: x[0])
        return nearby_same[0][1]
    return f"导入片区-{fallback_idx}"


def import_zones_from_dxf(
    dxf_path: Path,
    layer_name: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """解析 DXF 中的闭合多段线及关联文字注记，返回 (raw_zones, scanned_layers)。"""
    path_obj = Path(dxf_path)
    if not path_obj.is_file():
        raise FileNotFoundError(f"未找到待导入的 DXF 文件：{path_obj}")
    try:
        doc = ezdxf.readfile(str(path_obj))
    except Exception as exc:
        raise ValueError(f"DXF 文件读取失败，请确认文件格式有效：{exc}") from exc

    msp = doc.modelspace()
    req_layer = (layer_name or "").strip()

    # 1. 收集所有文字注记（TEXT / MTEXT）
    texts: List[Dict[str, Any]] = []
    for ent in msp.query("TEXT MTEXT"):
        layer = str(ent.dxf.layer or "0")
        if ent.dxftype() == "TEXT":
            raw_txt = ent.dxf.text
            ins = ent.dxf.insert
        else:
            try:
                raw_txt = ent.plain_text()
            except Exception:
                raw_txt = ent.text
            ins = ent.dxf.insert
        cleaned = _clean_cad_text(raw_txt)
        if cleaned:
            texts.append({
                "text": cleaned,
                "layer": layer,
                "x": float(ins.x),
                "y": float(ins.y),
            })

    # 2. 收集闭合多段线
    candidates: List[Tuple[str, List[Tuple[float, float]], Polygon]] = []
    scanned_layers_set: set[str] = set()
    for ent in msp.query("LWPOLYLINE POLYLINE"):
        layer = str(ent.dxf.layer or "0")
        coords = _extract_poly_coords_from_entity(ent)
        if not coords:
            continue
        poly = _make_valid_polygon(coords)
        if poly is None:
            continue
        scanned_layers_set.add(layer)
        candidates.append((layer, coords, poly))

    if not candidates:
        raise ValueError("DXF 文件中未检测到任何有效的闭合多段线（LWPOLYLINE/POLYLINE），请检查多段线是否闭合。")

    if req_layer:
        filtered = [c for c in candidates if c[0] == req_layer]
        if not filtered:
            filtered = [c for c in candidates if c[0].lower() == req_layer.lower()]
        if not filtered:
            avail = "、".join(sorted(scanned_layers_set))
            raise ValueError(f"指定图层 '{req_layer}' 中未找到闭合多段线；文件中含闭合多段线的图层有：{avail}")
        candidates = filtered

    raw_zones: List[Dict[str, Any]] = []
    for idx, (layer, coords, poly) in enumerate(candidates, 1):
        zname = _match_text_name_for_polygon(poly, layer, texts, idx)
        ext_coords = [[round(float(x), 3), round(float(y), 3)] for x, y in list(poly.exterior.coords)[:-1]]
        raw_zones.append({
            "id": f"CZ-{idx}",
            "name": zname,
            "layer_name": layer,
            "polygon": ext_coords,
        })

    return raw_zones, sorted(scanned_layers_set)


def import_zones_from_json(json_path: Path) -> Tuple[List[Dict[str, Any]], List[str]]:
    """解析 GeoJSON（FeatureCollection/Feature）或简易多边形 JSON 为标准 raw_zones。"""
    path_obj = Path(json_path)
    if not path_obj.is_file():
        raise FileNotFoundError(f"未找到待导入的 JSON 文件：{path_obj}")
    try:
        data = json.loads(path_obj.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise ValueError(f"JSON 片区边界文件解析失败：{exc}") from exc

    raw_zones: List[Dict[str, Any]] = []
    idx_counter = 0

    def _add_ring(ring: Any, name: Optional[str], zid: Optional[str], layer_lbl: str) -> None:
        nonlocal idx_counter
        if not isinstance(ring, list) or len(ring) < 3:
            return
        coords = [(float(pt[0]), float(pt[1])) for pt in ring]
        poly = _make_valid_polygon(coords)
        if poly is None:
            return
        idx_counter += 1
        ext = [[round(float(x), 3), round(float(y), 3)] for x, y in list(poly.exterior.coords)[:-1]]
        raw_zones.append({
            "id": str(zid or f"CZ-{idx_counter}"),
            "name": str(name or f"导入片区-{idx_counter}"),
            "layer_name": layer_lbl,
            "polygon": ext,
        })

    def _handle_feature(feat: Dict[str, Any]) -> None:
        props = feat.get("properties") or {}
        geom = feat.get("geometry") or {}
        gtype = geom.get("type")
        gcoords = geom.get("coordinates") or []
        name = props.get("name") or props.get("NAME") or props.get("label") or props.get("title")
        zid = props.get("id") or feat.get("id")
        layer_lbl = str(props.get("layer") or "GeoJSON")
        if gtype == "Polygon" and gcoords:
            _add_ring(gcoords[0], name, zid, layer_lbl)
        elif gtype == "MultiPolygon" and gcoords:
            for pi, poly_coords in enumerate(gcoords, 1):
                if poly_coords:
                    sub_name = f"{name}-{pi}" if (name and len(gcoords) > 1) else name
                    _add_ring(poly_coords[0], sub_name, f"{zid}-{pi}" if zid else None, layer_lbl)

    if isinstance(data, dict):
        dtype = data.get("type")
        if dtype == "FeatureCollection":
            for feat in data.get("features") or []:
                if isinstance(feat, dict):
                    _handle_feature(feat)
        elif dtype == "Feature":
            _handle_feature(data)
        else:
            items = data.get("custom_zones") or data.get("zones") or []
            for item in items:
                if isinstance(item, dict) and item.get("polygon"):
                    _add_ring(
                        item["polygon"],
                        item.get("name"),
                        item.get("id") or item.get("zone_id"),
                        str(item.get("layer_name") or "JSON"),
                    )
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and item.get("polygon"):
                _add_ring(
                    item["polygon"],
                    item.get("name"),
                    item.get("id") or item.get("zone_id"),
                    str(item.get("layer_name") or "JSON"),
                )
            elif isinstance(item, list) and len(item) >= 3:
                _add_ring(item, None, None, "JSON")

    if not raw_zones:
        raise ValueError("JSON 文件中未解析到任何有效闭合多边形，请提供 GeoJSON Polygon 或含 polygon 坐标数组的 JSON。")

    layers = sorted({z["layer_name"] for z in raw_zones})
    return raw_zones, layers


def _find_accoreconsole(explicit_path: Optional[str] = None) -> Optional[Path]:
    """自动查找本机 AutoCAD 无头命令行引擎 accoreconsole.exe。"""
    candidates: List[str] = []
    if explicit_path:
        candidates.append(explicit_path)
    env_p = os.environ.get("ACCORECONSOLE_PATH")
    if env_p:
        candidates.append(env_p)
    candidates.extend(sorted(glob.glob(r"C:\Program Files\Autodesk\AutoCAD *\accoreconsole.exe"), reverse=True))
    candidates.extend(sorted(glob.glob(r"D:\Program Files\Autodesk\AutoCAD *\accoreconsole.exe"), reverse=True))
    for c in candidates:
        p = Path(c)
        if p.is_file():
            return p
    return None


def extract_closed_polylines_from_dwg(
    dwg_path: str | Path,
    layer_name: Optional[str] = None,
    accoreconsole_path: Optional[str] = None,
    timeout_sec: int = 90,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """严格只读地通过 AutoCAD accoreconsole.exe + AutoLISP 从 .dwg 提取闭合 LWPOLYLINE 与文字注记。

    红线保障：
    - 以只读方式在 accoreconsole 中打开原 DWG，仅将几何顶点与文字坐标导出到系统临时目录的文本文件，
      末尾直接退出且不执行 SAVE/QSAVE，绝对不修改任何原件 DWG！
    """
    dwg_file = Path(dwg_path)
    if not dwg_file.is_file():
        raise FileNotFoundError(f"未找到目标 DWG 文件：{dwg_file}")

    acc_exe = _find_accoreconsole(accoreconsole_path)
    if acc_exe is None:
        raise RuntimeError(
            "本机未检测到 AutoCAD accoreconsole.exe，无法直接解析 .dwg 文件。"
            "请在 CAD 中将片区边界另存为 .dxf 后导入，或设置环境变量 ACCORECONSOLE_PATH 指向 accoreconsole.exe。"
        )

    req_layer = (layer_name or "").strip()

    with tempfile.TemporaryDirectory(prefix="wn3d_dwg_zones_") as tmpdir:
        tmp = Path(tmpdir)
        out_tsv = tmp / "extracted_zones.tsv"
        lsp_path = tmp / "extract_zones.lsp"
        scr_path = tmp / "run_extract.scr"

        out_tsv_lisp = str(out_tsv).replace("\\", "/")
        lsp_path_lisp = str(lsp_path).replace("\\", "/")

        # 构造只读 AutoLISP 提取脚本：遍历全部闭合 LWPOLYLINE 与 TEXT/MTEXT 并写入 TSV
        lisp_code = f'''
(defun c:BM_EXTRACT_ZONES (/ fh ss i en ed lay flg pts p0 pe line_str txt ins)
  (setq fh (open "{out_tsv_lisp}" "w"))
  (if fh
    (progn
      ;; 1. 提取全部 LWPOLYLINE（筛选闭合或首尾重合）
      (setq ss (ssget "X" '((0 . "LWPOLYLINE"))))
      (if ss
        (progn
          (setq i 0)
          (while (< i (sslength ss))
            (setq en (ssname ss i))
            (setq ed (entget en))
            (setq lay (cdr (assoc 8 ed)))
            (setq flg (cdr (assoc 70 ed)))
            (setq pts '())
            (foreach item ed
              (if (= (car item) 10)
                (setq pts (cons (cdr item) pts))
              )
            )
            (setq pts (reverse pts))
            (if (>= (length pts) 3)
              (progn
                (setq p0 (car pts))
                (setq pe (last pts))
                (if (or (= (logand (if flg flg 0) 1) 1)
                        (<= (distance (list (car p0) (cadr p0)) (list (car pe) (cadr pe))) 0.001))
                  (progn
                    (setq line_str (strcat "POLY\\t" lay "\\t"))
                    (foreach pt pts
                      (setq line_str (strcat line_str (rtos (car pt) 2 4) "," (rtos (cadr pt) 2 4) ";"))
                    )
                    (write-line line_str fh)
                  )
                )
              )
            )
            (setq i (1+ i))
          )
        )
      )
      ;; 2. 提取全部 TEXT / MTEXT 作为片区名称候选
      (setq ss (ssget "X" '((0 . "TEXT,MTEXT"))))
      (if ss
        (progn
          (setq i 0)
          (while (< i (sslength ss))
            (setq en (ssname ss i))
            (setq ed (entget en))
            (setq lay (cdr (assoc 8 ed)))
            (setq txt (cdr (assoc 1 ed)))
            (setq ins (cdr (assoc 10 ed)))
            (if (and txt ins)
              (write-line (strcat "TEXT\\t" lay "\\t" (rtos (car ins) 2 4) "\\t" (rtos (cadr ins) 2 4) "\\t" txt) fh)
            )
            (setq i (1+ i))
          )
        )
      )
      (close fh)
    )
  )
  (princ "\\n[BM_EXTRACT_ZONES] DONE\\n")
  (princ)
)
'''
        lsp_path.write_text(lisp_code, encoding="gbk", errors="replace")
        scr_code = f'(load "{lsp_path_lisp}")\nBM_EXTRACT_ZONES\nQUIT Y\n'
        scr_path.write_text(scr_code, encoding="gbk", errors="replace")

        # /readonly：遵守只读提图红线，严禁锁写或修改原始 DWG
        cmd = [str(acc_exe), "/i", str(dwg_file), "/s", str(scr_path), "/l", "zh-CN", "/readonly"]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                encoding="utf-8",
                errors="replace",
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"AutoCAD 无头解析 DWG 超时（>{timeout_sec}s），建议先另存为 .dxf 后导入。") from exc

        if not out_tsv.is_file():
            raise RuntimeError(
                f"AutoCAD 无头提取未生成边界输出文件（返回码 {proc.returncode}），建议将片区边界另存为 .dxf 后导入。"
            )

        texts: List[Dict[str, Any]] = []
        candidates: List[Tuple[str, List[Tuple[float, float]], Polygon]] = []
        scanned_layers_set: set[str] = set()

        # AutoLISP 写出的临时 TSV 编码取决于本机代码页：优先 utf-8-sig，其次 gb18030，
        # 两者都失败时按 gb18030 + errors="replace" 兜底，避免中文图层名/片区名乱码中断解析。
        raw_tsv_bytes = out_tsv.read_bytes()
        out_tsv_text = ""
        for _enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                out_tsv_text = raw_tsv_bytes.decode(_enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            out_tsv_text = raw_tsv_bytes.decode("gb18030", errors="replace")

        for raw_line in out_tsv_text.splitlines():
            parts = raw_line.split("\t")
            if not parts:
                continue
            kind = parts[0].strip()
            if kind == "TEXT" and len(parts) >= 5:
                cleaned = _clean_cad_text(parts[4])
                if cleaned:
                    texts.append({
                        "layer": parts[1].strip(),
                        "x": float(parts[2]),
                        "y": float(parts[3]),
                        "text": cleaned,
                    })
            elif kind == "POLY" and len(parts) >= 3:
                lay = parts[1].strip()
                pts: List[Tuple[float, float]] = []
                for tok in parts[2].split(";"):
                    tok = tok.strip()
                    if not tok or "," not in tok:
                        continue
                    xs, ys = tok.split(",", 1)
                    pts.append((float(xs), float(ys)))
                poly = _make_valid_polygon(pts)
                if poly is not None:
                    scanned_layers_set.add(lay)
                    candidates.append((lay, pts, poly))

    if not candidates:
        raise ValueError("DWG 文件中未提取到任何闭合 LWPOLYLINE 多段线。")

    if req_layer:
        filtered = [c for c in candidates if c[0] == req_layer]
        if not filtered:
            filtered = [c for c in candidates if c[0].lower() == req_layer.lower()]
        if not filtered:
            avail = "、".join(sorted(scanned_layers_set))
            raise ValueError(f"DWG 指定图层 '{req_layer}' 中未找到闭合多段线；含闭合多段线的图层有：{avail}")
        candidates = filtered

    raw_zones: List[Dict[str, Any]] = []
    for idx, (lay, _, poly) in enumerate(candidates, 1):
        zname = _match_text_name_for_polygon(poly, lay, texts, idx)
        ext = [[round(float(x), 3), round(float(y), 3)] for x, y in list(poly.exterior.coords)[:-1]]
        raw_zones.append({
            "id": f"CZ-{idx}",
            "name": zname,
            "layer_name": lay,
            "polygon": ext,
        })

    return raw_zones, sorted(scanned_layers_set)


def assign_nodes_to_zones(
    raw_zones: List[Dict[str, Any]],
    bundle: Dict[str, Any],
    scenario: Optional[Dict[str, Any]] = None,
    scanned_layers: Optional[List[str]] = None,
    source_format: str = "dxf",
) -> Dict[str, Any]:
    """使用 Shapely 对全网全部节点执行点在多边形内空间归属，返回标准 custom_zones 及命中统计。"""
    nodes = bundle["nodes"]
    n_nodes = len(nodes)
    origin = (bundle.get("meta") or {}).get("origin") or {"x": 0.0, "y": 0.0, "z": 0.0}
    ox = float(origin.get("x", 0.0))
    oy = float(origin.get("y", 0.0))
    nn_to_idx = {n["node_number"]: int(n["idx"]) for n in nodes}

    # 计算当前有效节点户数（支持 scenario 覆盖）
    node_hh: Dict[int, int] = {int(n["idx"]): int(n.get("hh", 0)) for n in nodes}
    for k, v in ((bundle.get("topology") or {}).get("node_hh") or {}).items():
        node_hh[int(k)] = int(v)
    if scenario and scenario.get("node_hh_overrides"):
        for k, v in scenario["node_hh_overrides"].items():
            ni = _resolve_node_idx(k, nn_to_idx, n_nodes)
            node_hh[ni] = int(v)

    node_pts = [(int(n["idx"]), Point(float(n["x"]), float(n["y"]))) for n in nodes]

    custom_zones: List[Dict[str, Any]] = []
    matched_unique: set[int] = set()

    for idx, rz in enumerate(raw_zones, 1):
        poly_coords = rz.get("polygon") or []
        poly = _make_valid_polygon([(float(p[0]), float(p[1])) for p in poly_coords])
        if poly is None:
            continue
        matched_idxs: List[int] = []
        hh_sum = 0
        for ni, pt in node_pts:
            if poly.covers(pt):
                matched_idxs.append(ni)
                matched_unique.add(ni)
                hh_sum += node_hh.get(ni, 0)

        ext_pts = [[round(float(x), 3), round(float(y), 3)] for x, y in list(poly.exterior.coords)[:-1]]
        local_pts = [[round(pt[0] - ox, 3), round(pt[1] - oy, 3)] for pt in ext_pts]
        cent = poly.centroid

        custom_zones.append({
            "id": str(rz.get("id") or f"CZ-{idx}"),
            "name": str(rz.get("name") or f"导入片区-{idx}"),
            "layer_name": str(rz.get("layer_name") or ""),
            "polygon": ext_pts,
            "local_polygon": local_pts,
            "area_m2": round(float(poly.area), 2),
            "centroid": [round(float(cent.x), 3), round(float(cent.y), 3)],
            "local_centroid": [round(float(cent.x) - ox, 3), round(float(cent.y) - oy, 3)],
            "node_idxs": sorted(matched_idxs),
            "node_count": len(matched_idxs),
            "total_hh": hh_sum,
        })

    all_idxs = {int(n["idx"]) for n in nodes}
    unmatched_idxs = sorted(all_idxs - matched_unique)
    matched_hh = sum(node_hh.get(i, 0) for i in matched_unique)
    unmatched_hh = sum(node_hh.get(i, 0) for i in unmatched_idxs)

    stats = {
        "source_format": source_format,
        "zone_count": len(custom_zones),
        "total_nodes": n_nodes,
        "matched_unique_nodes": len(matched_unique),
        "unmatched_node_count": len(unmatched_idxs),
        "unmatched_node_idxs": unmatched_idxs,
        "matched_total_hh": matched_hh,
        "unmatched_total_hh": unmatched_hh,
        "scanned_layers": scanned_layers or [],
    }
    return {
        "custom_zones": custom_zones,
        "stats": stats,
    }


def import_zones_from_file(
    file_path: str | Path,
    bundle: Dict[str, Any],
    layer_name: Optional[str] = None,
    scenario: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """根据文件扩展名自动调度 DXF / JSON / DWG 片区导入与全网节点空间归属。"""
    p = Path(file_path)
    if not p.is_file():
        raise FileNotFoundError(f"未找到片区边界文件：{p}")

    ext = p.suffix.lower()
    if ext == ".dxf":
        raw_zones, layers = import_zones_from_dxf(p, layer_name=layer_name)
        src_fmt = "dxf"
    elif ext in (".json", ".geojson"):
        raw_zones, layers = import_zones_from_json(p)
        src_fmt = "json"
    elif ext == ".dwg":
        raw_zones, layers = extract_closed_polylines_from_dwg(p, layer_name=layer_name)
        src_fmt = "dwg"
    else:
        raise ValueError(f"不支持的片区边界文件格式 '{ext}'，目前支持 .dxf / .json / .geojson / .dwg。")

    return assign_nodes_to_zones(
        raw_zones,
        bundle=bundle,
        scenario=scenario,
        scanned_layers=layers,
        source_format=src_fmt,
    )


def import_zones_from_payload(
    filename: str,
    content_base64: str,
    bundle: Dict[str, Any],
    layer_name: Optional[str] = None,
    scenario: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """接收前端上传的 base64 编码边界文件并完成导入归属（写入临时文件后自动清理）。"""
    fname = str(filename or "").strip()
    if not fname:
        raise ValueError("上传边界文件缺少文件名 filename。")
    ext = Path(fname).suffix.lower()
    if ext not in (".dxf", ".json", ".geojson", ".dwg"):
        raise ValueError(f"不支持的文件格式 '{ext}'，请上传 .dxf / .json / .geojson / .dwg 文件。")
    if not content_base64:
        raise ValueError("上传文件内容为空。")

    # 兼容带 data:...;base64, 前缀的数据 URI
    b64_str = str(content_base64)
    if "," in b64_str and b64_str.lstrip().startswith("data:"):
        b64_str = b64_str.split(",", 1)[1]
    try:
        raw_bytes = base64.b64decode(b64_str, validate=False)
    except Exception as exc:
        raise ValueError(f"上传文件的 Base64 解码失败：{exc}") from exc

    with tempfile.TemporaryDirectory(prefix="wn3d_zone_upload_") as tmpdir:
        tmp_file = Path(tmpdir) / f"upload{ext}"
        tmp_file.write_bytes(raw_bytes)
        return import_zones_from_file(
            tmp_file,
            bundle=bundle,
            layer_name=layer_name,
            scenario=scenario,
        )
