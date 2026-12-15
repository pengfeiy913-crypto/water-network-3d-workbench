"""3D 水力工作台 v1.7 — 本地零依赖多项目 HTTP 服务（Python 标准库 ThreadingHTTPServer）。

默认监听 127.0.0.1:18765（端口占用时自动顺延尝试 18766~18780），
提供静态前端托管、多项目热切换与目录/单文件导入（交接契约 v2.0 严格安检门 + 轻量预检）、
实时水力/归因/灵敏度/纵断面计算、真动态公式 Excel 回灌、离线单文件 HTML 导出、
纵断面 DXF/CSV/JSON/DWG 脚本导出、水锤 MOC 导出、CAD/JSON 片区边界导入、
3D/2D 高清卫星底图引擎及调参方案持久化接口。
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import math
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import traceback
import webbrowser
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent
WORKBENCH_DIR = BASE_DIR
if str(WORKBENCH_DIR) not in sys.path:
    sys.path.insert(0, str(WORKBENCH_DIR))

from build_workbench_bundle import (
    DEFAULT_DEMO_PROJECT_NAME,
    REQUIRED_MODEL_FIELDS,
    HandoffValidationError,
    build_project_bundle,
    find_raw_cad_dir,
)
from engine.hydraulics import (
    _build_topology_cache,
    _extract_baseline_sdrs,
    _resolve_node_idx,
    compute_attribution,
    compute_node_sensitivity,
    compute_path_profile,
    compute_zones,
    solve_hydraulics,
)
from engine.water_hammer import (
    batch_screen_valve_segments,
    compute_water_hammer_screening,
    export_moc_input_package,
    extract_valve_well_segments,
    list_valve_wells,
    run_valve_water_hammer_moc,
    solve_min_closing_time,
    solve_network_min_closing_time,
)
from engine.basemap import (
    clear_basemap_cache,
    compute_recommended_bounds,
    decode_base64_image,
    fetch_online_basemap,
    get_basemap_cache_status,
    get_or_build_basemap_dem,
    get_project_cache_dir,
    import_geotiff_basemap,
    parse_ovmap,
)
from exporters import (
    bundle_to_model,
    bundle_to_terrain_view,
    export_full_network_cad,
    export_offline_html,
    export_profile,
    export_profile_cad_dxf,
    export_profile_dwg,
    export_water_hammer_report,
    normalize_profile_config,
    rebuild_excel,
    validate_scenario_baseline_hash,
)
from importers import import_zones_from_file, import_zones_from_payload, validate_handoff_model

DATA_BUNDLE_PATH = BASE_DIR / "data" / "workbench_bundle.json"
PROJECTS_DIR = BASE_DIR / "data" / "projects"
DEFAULT_SCAN_ROOT = BASE_DIR.parent
WEB_DIR = BASE_DIR / "web"
EXPORTS_DIR = BASE_DIR / "exports"
SCENARIOS_DIR = EXPORTS_DIR / "scenarios"
BUILTIN_PROJECT_ID = "demo_village_v1"

MAX_BODY_BYTES = 100 * 1024 * 1024  # 100 MB（兼容较大项目 JSON / gcd.tsv / DXF Base64 上传）

# 补齐 Windows 下常见静态资源的 MIME 映射
mimetypes.add_type("application/javascript; charset=utf-8", ".js")
mimetypes.add_type("text/css; charset=utf-8", ".css")
mimetypes.add_type("application/json; charset=utf-8", ".json")
mimetypes.add_type("image/svg+xml", ".svg")


def _safe_name(name: str, fallback: str = "未命名方案") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(name or "").strip())
    cleaned = cleaned.strip(". ")
    return cleaned[:80] if cleaned else fallback


def _parse_bool_flag(raw: Any, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    text = str(raw).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off", ""):
        return False
    return default


def _parse_scale_value(raw: Any, default: float, label: str) -> float:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return float(default)
    if isinstance(raw, bool):
        raise ValueError(f"{label}必须为 10 ~ 100000 之间的有效正数。")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}格式无效，请输入 10 ~ 100000 之间的正数（当前输入：{raw}）。") from exc
    if not math.isfinite(val) or val < 10.0 or val > 100000.0:
        raise ValueError(f"{label}超出合理范围（当前输入：{raw}），请输入 10 ~ 100000 之间的正数。")
    return val


def _parse_float_param(
    raw: Any,
    default: float,
    label: str,
    *,
    min_val: Optional[float] = None,
    max_val: Optional[float] = None,
) -> float:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return float(default)
    if isinstance(raw, bool):
        raise ValueError(f"参数 {label} 必须为有效数值。")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"参数 {label} 格式无效（当前输入：{raw}），请输入合法数值。") from exc
    if not math.isfinite(val):
        raise ValueError(f"参数 {label} 不能为 NaN 或无穷大。")
    if min_val is not None and val < min_val:
        raise ValueError(f"参数 {label} 不能小于 {min_val:g}（当前输入：{val:g}）。")
    if max_val is not None and val > max_val:
        raise ValueError(f"参数 {label} 不能大于 {max_val:g}（当前输入：{val:g}）。")
    return val


def _parse_optional_float_param(
    raw: Any,
    label: str,
    *,
    min_val: Optional[float] = None,
    max_val: Optional[float] = None,
) -> Optional[float]:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return None
    return _parse_float_param(raw, 0.0, label, min_val=min_val, max_val=max_val)


def _format_scale_label(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    return f"{val:g}"


def _project_file_prefix(project_name: str, project_id: str = "") -> str:
    """从活跃项目名称提取简洁安全的导出文件名前缀（不写死单一村名）。"""
    raw = str(project_name or "").strip()
    raw = re.sub(r"供水管网\s*3D\s*水力工作台.*$", "", raw).strip()
    raw = re.sub(r"\s*3D\s*水力工作台.*$", "", raw).strip()
    raw = raw.strip("_-（）() ")
    return _safe_name(raw or project_id, "供水管网项目")


def _make_project_id(prefix: str, seed_text: str, existing_ids: set[str]) -> str:
    """生成安全、唯一、仅含 ASCII 字母数字下划线的 project_id。"""
    ascii_slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(seed_text or "")).strip("_").lower()[:24]
    digest = hashlib.sha1(f"{prefix}:{seed_text}:{datetime.now(timezone.utc).isoformat()}".encode("utf-8")).hexdigest()[:8]
    base = f"{prefix}_{ascii_slug}_{digest}" if ascii_slug else f"{prefix}_{digest}"
    cand = base
    n = 1
    while cand in existing_ids or cand == BUILTIN_PROJECT_ID:
        n += 1
        cand = f"{base}_{n}"
    return cand


def _decode_base64_payload(raw_b64: Any, field_label: str) -> bytes:
    """解码前端上传的 Base64 字段（兼容 data:...;base64, 前缀）。"""
    if not isinstance(raw_b64, str) or not raw_b64.strip():
        raise ValueError(f"缺少必要的 Base64 文件内容：{field_label}。")
    text = raw_b64.strip()
    if "," in text[:128] and text[:64].lower().startswith("data:"):
        text = text.split(",", 1)[1]
    text = re.sub(r"\s+", "", text)
    try:
        return base64.b64decode(text, validate=False)
    except (ValueError, binascii.Error) as exc:
        raise ValueError(f"{field_label} 的 Base64 内容解码失败，请确认上传文件完整未损坏。") from exc


def _attach_top_level_baseline_hash(payload: Dict[str, Any], scen: Any) -> Any:
    """兼容前端将 baseline_hash 放在顶层 payload（而非 scenario 内部）的传参方式。"""
    if isinstance(scen, dict) and not scen.get("baseline_hash") and payload.get("baseline_hash"):
        merged = dict(scen)
        merged["baseline_hash"] = payload["baseline_hash"]
        return merged
    return scen


def _is_within_dir(target: Path, base_dir: Path) -> bool:
    try:
        target.resolve().relative_to(base_dir.resolve())
        return True
    except ValueError:
        return False


def _to_portable_path(target: Path, base_dir: Path = BASE_DIR) -> str:
    """工作台内部路径优先保存为相对路径（POSIX 风格），确保跨电脑解压后直接可用。"""
    try:
        return target.resolve().relative_to(base_dir.resolve()).as_posix()
    except ValueError:
        return str(target.resolve())


def _resolve_bundle_path(raw_path: str, base_dir: Path = BASE_DIR) -> Path:
    """兼容解析相对路径（相对于 BASE_DIR）与绝对路径。"""
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return Path("")
    p = Path(cleaned)
    if p.is_absolute():
        return p
    return (base_dir / p).resolve()


def _sanitize_error_message(exc: Exception) -> str:
    """确保返回前端的错误信息均为友好中文提示，不裸露英文 traceback。"""
    msg = str(exc).strip()
    if msg and any("\u4e00" <= ch <= "\u9fff" for ch in msg):
        return msg
    if isinstance(exc, FileNotFoundError):
        return "请求的文件或目录不存在，请检查路径或先生成对应文件。"
    if isinstance(exc, json.JSONDecodeError):
        return "请求体不是合法的 JSON 格式，请检查参数后重试。"
    if isinstance(exc, ValueError):
        return f"输入参数不合法：{msg}" if msg else "输入参数不合法，请检查后重试。"
    if isinstance(exc, PermissionError):
        return "目标文件正被其他程序占用或无写入权限（如 Excel 正在打开同名文件），请关闭后重试。"
    return "服务处理请求时发生内部异常，请查看本地工作台控制台日志。"


def _build_bundle_response_dict(
    bundle: Dict[str, Any],
    project_id: str,
    project_name: str,
) -> Dict[str, Any]:
    bundle_with_mode = dict(bundle)
    bundle_with_mode["runtime_mode"] = "workbench"
    bundle_with_mode["active_project_id"] = project_id
    bundle_with_mode["active_project_name"] = project_name
    return bundle_with_mode


def _summarize_bundle_for_registry(
    project_id: str,
    bundle: Dict[str, Any],
    bundle_path: Path,
    *,
    is_builtin: bool = False,
    source_type: str = "builtin",
    source_dir: str = "",
    imported_at: Optional[str] = None,
) -> Dict[str, Any]:
    meta = bundle.get("meta") or {}
    dyn_sum = ((bundle.get("baseline_results") or {}).get("dynamic") or {}).get("summary") or {}
    t_stats = (bundle.get("terrain") or {}).get("stats") or {}
    name = str(meta.get("project_name") or project_id)
    return {
        "id": project_id,
        "name": name,
        "short_name": _project_file_prefix(name, project_id),
        "bundle_path": _to_portable_path(bundle_path),
        "source_model_path": str(meta.get("source_model_path") or ""),
        "source_dir": source_dir,
        "source_type": source_type,
        "baseline_hash": str(meta.get("baseline_hash") or ""),
        "node_count": len(bundle.get("nodes") or []),
        "pipe_count": len(bundle.get("pipes") or []),
        "total_hh": int(dyn_sum.get("total_hh", (bundle.get("params") or {}).get("total_hh", 0))),
        "gcd_source": str(meta.get("gcd_source") or t_stats.get("gcd_source") or "gcd_tsv"),
        "pipe_geom_source": str(meta.get("pipe_geom_source") or t_stats.get("pipe_geom_source") or "model_verts"),
        "compat_notes": list(meta.get("compat_notes") or []),
        "is_builtin": bool(is_builtin),
        "imported_at": imported_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


@dataclass(frozen=True)
class ActiveProjectSnapshot:
    """线程安全的当前活跃项目不可变视图，避免并发切换产生撕裂状态。"""

    project_id: str
    project_name: str
    bundle_path: Path
    bundle: Dict[str, Any]
    model: Dict[str, Any]
    topo: Dict[str, Any]
    terrain_view: Dict[str, Any]
    base_sdrs: Dict[int, str]
    baseline_hash: str
    bundle_response_bytes: bytes

    def resolve_node(self, raw_key: Any, field_name: str) -> int:
        if raw_key is None or (isinstance(raw_key, str) and not raw_key.strip()):
            raise ValueError(f"缺少必要参数 {field_name}（请提供节点索引或节点编号）。")
        return _resolve_node_idx(raw_key, self.topo["nn_to_idx"], self.topo["n_nodes"])

    @property
    def file_prefix(self) -> str:
        return _project_file_prefix(self.project_name, self.project_id)


class WorkbenchState:
    """工作台运行时多项目状态管理、注册表持久化与路径配置（线程安全）。"""

    def __init__(
        self,
        bundle_path: Path = DATA_BUNDLE_PATH,
        web_dir: Path = WEB_DIR,
        exports_dir: Path = EXPORTS_DIR,
        projects_dir: Optional[Path] = None,
        scan_root: Optional[Path] = None,
    ) -> None:
        self._lock = threading.RLock()
        self.default_bundle_path = Path(bundle_path)
        self.bundle_path = self.default_bundle_path
        self.web_dir = Path(web_dir)
        self.exports_dir = Path(exports_dir)
        self.scenarios_dir = self.exports_dir / "scenarios"
        self.projects_dir = Path(projects_dir) if projects_dir is not None else (self.default_bundle_path.parent / "projects")
        self.basemap_cache_dir = self.default_bundle_path.parent / "basemap_cache"
        self.registry_path = self.projects_dir / "registry.json"
        self.scan_root = Path(scan_root) if scan_root is not None else DEFAULT_SCAN_ROOT

        self.exports_dir.mkdir(parents=True, exist_ok=True)
        self.scenarios_dir.mkdir(parents=True, exist_ok=True)
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.basemap_cache_dir.mkdir(parents=True, exist_ok=True)

        if not self.default_bundle_path.is_file():
            raise FileNotFoundError(
                f"未找到默认工作台数据包：{self.default_bundle_path}，请先运行 build_workbench_bundle.py。"
            )

        # 运行时活跃项目字段（均在 _lock 保护下原子更新）
        self.active_project_id: str = BUILTIN_PROJECT_ID
        self.active_project_name: str = DEFAULT_DEMO_PROJECT_NAME
        self.bundle: Dict[str, Any] = {}
        self.model: Dict[str, Any] = {}
        self.topo: Dict[str, Any] = {}
        self.terrain_view: Dict[str, Any] = {}
        self.base_sdrs: Dict[int, str] = {}
        self.baseline_hash: str = ""
        self.bundle_response_bytes: bytes = b"{}"
        self.registry: Dict[str, Any] = {"active_project_id": BUILTIN_PROJECT_ID, "projects": []}

        self._init_registry_and_activate()

    # -------------------------------------------------------------------------
    # 内部注册表持久化与活跃项目热切换
    # -------------------------------------------------------------------------
    def _load_registry_raw(self) -> Dict[str, Any]:
        if self.registry_path.is_file():
            try:
                data = json.loads(self.registry_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("projects"), list):
                    return data
            except Exception:
                pass
        return {"active_project_id": BUILTIN_PROJECT_ID, "projects": []}

    def _save_registry_locked(self) -> None:
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = self.registry_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(self.registry, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(self.registry_path)

    def _apply_loaded_bundle_locked(
        self,
        project_id: str,
        project_name: str,
        bundle_path: Path,
        bundle: Dict[str, Any],
    ) -> Dict[str, Any]:
        model = bundle_to_model(bundle)
        topo = _build_topology_cache(model)
        terrain_view = bundle_to_terrain_view(bundle)
        base_sdrs = _extract_baseline_sdrs(model)
        baseline_hash = str((bundle.get("meta") or {}).get("baseline_hash") or "")
        bundle_payload = _build_bundle_response_dict(bundle, project_id, project_name)
        bundle_bytes = json.dumps(bundle_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        self.active_project_id = project_id
        self.active_project_name = project_name
        self.bundle_path = bundle_path
        self.bundle = bundle
        self.model = model
        self.topo = topo
        self.terrain_view = terrain_view
        self.base_sdrs = base_sdrs
        self.baseline_hash = baseline_hash
        self.bundle_response_bytes = bundle_bytes
        return bundle_payload

    def _init_registry_and_activate(self) -> None:
        with self._lock:
            reg = self._load_registry_raw()
            builtin_bundle = json.loads(self.default_bundle_path.read_text(encoding="utf-8"))
            builtin_meta = builtin_bundle.get("meta") or {}
            builtin_src_model = str(builtin_meta.get("source_model_path") or "")
            if builtin_src_model:
                builtin_src_dir = (
                    Path(builtin_src_model).parent.as_posix()
                    if not Path(builtin_src_model).is_absolute()
                    else str(Path(builtin_src_model).parent)
                )
            else:
                builtin_src_dir = ""
            builtin_entry = _summarize_bundle_for_registry(
                BUILTIN_PROJECT_ID,
                builtin_bundle,
                self.default_bundle_path,
                is_builtin=True,
                source_type="builtin",
                source_dir=builtin_src_dir,
            )

            cleaned_projects: List[Dict[str, Any]] = [builtin_entry]
            seen_ids = {BUILTIN_PROJECT_ID}
            for item in reg.get("projects") or []:
                if not isinstance(item, dict):
                    continue
                pid = str(item.get("id") or "").strip()
                if not pid or pid in seen_ids:
                    continue
                bp = _resolve_bundle_path(str(item.get("bundle_path") or ""))
                if not bp.is_file():
                    continue
                item_copy = dict(item)
                item_copy["bundle_path"] = _to_portable_path(bp)
                cleaned_projects.append(item_copy)
                seen_ids.add(pid)

            desired_active = str(reg.get("active_project_id") or BUILTIN_PROJECT_ID)
            if desired_active not in seen_ids:
                desired_active = BUILTIN_PROJECT_ID

            self.registry = {
                "active_project_id": desired_active,
                "projects": cleaned_projects,
            }

            if desired_active == BUILTIN_PROJECT_ID:
                self._apply_loaded_bundle_locked(
                    BUILTIN_PROJECT_ID,
                    builtin_entry["name"],
                    self.default_bundle_path,
                    builtin_bundle,
                )
            else:
                try:
                    entry = next(p for p in cleaned_projects if p["id"] == desired_active)
                    bp = _resolve_bundle_path(str(entry.get("bundle_path") or ""))
                    loaded = json.loads(bp.read_text(encoding="utf-8"))
                    self._apply_loaded_bundle_locked(desired_active, entry["name"], bp, loaded)
                except Exception:
                    self.registry["active_project_id"] = BUILTIN_PROJECT_ID
                    self._apply_loaded_bundle_locked(
                        BUILTIN_PROJECT_ID,
                        builtin_entry["name"],
                        self.default_bundle_path,
                        builtin_bundle,
                    )
            self._save_registry_locked()

    def snapshot(self) -> ActiveProjectSnapshot:
        """获取当前活跃项目的线程安全只读快照。"""
        with self._lock:
            return ActiveProjectSnapshot(
                project_id=self.active_project_id,
                project_name=self.active_project_name,
                bundle_path=self.bundle_path,
                bundle=self.bundle,
                model=self.model,
                topo=self.topo,
                terrain_view=self.terrain_view,
                base_sdrs=self.base_sdrs,
                baseline_hash=self.baseline_hash,
                bundle_response_bytes=self.bundle_response_bytes,
            )

    def resolve_node(self, raw_key: Any, field_name: str) -> int:
        return self.snapshot().resolve_node(raw_key, field_name)

    # -------------------------------------------------------------------------
    # 多项目只读自动发现、切换、目录导入、单文件/多文件上传导入与清理
    # -------------------------------------------------------------------------
    def _discover_local_projects(self, registered_projects: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """只读扫描 scan_root 下包含 network_model.json 的子目录（排除当前工作台自身）。"""
        root = self.scan_root
        if not root.is_dir():
            return []

        workbench_resolved = WORKBENCH_DIR.resolve()
        reg_by_model_path: Dict[str, str] = {}
        for p in registered_projects:
            smp = str(p.get("source_model_path") or "").strip()
            if smp:
                try:
                    reg_by_model_path[str(Path(smp).resolve()).lower()] = str(p["id"])
                except OSError:
                    pass

        discovered: List[Dict[str, Any]] = []
        try:
            children = sorted(root.iterdir(), key=lambda x: x.name)
        except OSError:
            return []

        for child in children:
            if not child.is_dir():
                continue
            try:
                child_res = child.resolve()
            except OSError:
                continue
            if child_res == workbench_resolved or _is_within_dir(child_res, workbench_resolved):
                continue

            model_fp = child_res / "network_model.json"
            if not model_fp.is_file():
                continue

            try:
                data = json.loads(model_fp.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue
            except Exception:
                continue

            missing_req = [k for k in REQUIRED_MODEL_FIELDS if k not in data or data[k] is None]
            params = data.get("params") if isinstance(data.get("params"), dict) else {}
            nodes = data.get("nodes") if isinstance(data.get("nodes"), list) else []
            pipes = data.get("pipes") if isinstance(data.get("pipes"), list) else []
            node_hh = data.get("node_hh") if isinstance(data.get("node_hh"), dict) else {}
            total_hh = int(params.get("total_hh") or sum(int(v) for v in node_hh.values() if isinstance(v, (int, float))))

            rc_dir = find_raw_cad_dir(model_fp)
            has_gcd = bool(rc_dir and (rc_dir / "gcd.tsv").is_file())
            has_pipes_jsonl = bool(rc_dir and (rc_dir / "pipes.jsonl").is_file())
            is_v1_compat = any(
                k not in params or params[k] is None for k in ("cover_m", "population", "start_hgl_m")
            ) or (len(node_hh) == 0)

            model_key = str(model_fp.resolve()).lower()
            discovered.append({
                "name": child.name,
                "dir_path": str(child_res),
                "model_path": str(model_fp),
                "raw_cad_dir": str(rc_dir.resolve()) if rc_dir else "",
                "has_gcd_tsv": has_gcd,
                "has_pipes_jsonl": has_pipes_jsonl,
                "node_count": len(nodes),
                "pipe_count": len(pipes),
                "total_hh": total_hh,
                "has_v2_fields": len(missing_req) == 0,
                "missing_fields": missing_req,
                "is_v1_compat": is_v1_compat,
                "already_imported_id": reg_by_model_path.get(model_key),
            })

        return discovered

    def list_projects(self) -> Dict[str, Any]:
        with self._lock:
            projects_copy = [dict(p) for p in self.registry.get("projects") or []]
            active_id = self.active_project_id
            active_name = self.active_project_name
        discovered = self._discover_local_projects(projects_copy)
        return {
            "ok": True,
            "active_project_id": active_id,
            "active_project_name": active_name,
            "projects": projects_copy,
            "discovered": discovered,
        }

    def switch_project(self, project_id: str) -> Dict[str, Any]:
        pid = str(project_id or "").strip()
        if not pid:
            raise ValueError("请提供要切换的目标项目编号 project_id。")
        with self._lock:
            entry = next((p for p in self.registry.get("projects") or [] if p.get("id") == pid), None)
            if entry is None:
                raise ValueError(f"未找到编号为 '{pid}' 的已注册项目，请先导入或刷新项目列表。")
            bp = _resolve_bundle_path(str(entry.get("bundle_path") or ""))
            if not bp.is_file():
                raise FileNotFoundError(f"项目 '{entry.get('name', pid)}' 的数据包缓存文件缺失，请重新导入该项目。")
            loaded = json.loads(bp.read_text(encoding="utf-8"))
            bundle_payload = self._apply_loaded_bundle_locked(pid, str(entry["name"]), bp, loaded)
            self.registry["active_project_id"] = pid
            self._save_registry_locked()
            return {
                "ok": True,
                "active_project_id": pid,
                "project": dict(entry),
                "bundle": bundle_payload,
            }

    def import_project_dir(
        self,
        dir_path: str,
        raw_cad_dir: Optional[str] = None,
        project_name: Optional[str] = None,
        strict: bool = True,
        allow_legacy_fallback: bool = False,
    ) -> Dict[str, Any]:
        raw_p = str(dir_path or "").strip().strip('"').strip("'")
        if not raw_p:
            raise ValueError("请提供项目目录路径或 network_model.json 文件路径（dir_path）。")
        target = Path(raw_p)
        if not target.exists():
            raise FileNotFoundError(f"指定的目录或文件不存在：{target}，请检查路径是否正确。")

        if target.is_file():
            if target.suffix.lower() != ".json":
                raise ValueError(f"指定的文件 '{target.name}' 不是 JSON 格式，请选择 network_model.json 或其所在项目目录。")
            model_path = target.resolve()
            source_dir = model_path.parent
        elif target.is_dir():
            model_path = (target / "network_model.json").resolve()
            if not model_path.is_file():
                raise FileNotFoundError(
                    f"目录中未找到 network_model.json：{target}，请确认该目录为 water-pipe-hydraulics 计算项目目录。"
                )
            source_dir = target.resolve()
        else:
            raise ValueError(f"无法识别的路径类型：{target}")

        rc_path: Optional[Path] = None
        if raw_cad_dir is not None and str(raw_cad_dir).strip():
            rc_cand = Path(str(raw_cad_dir).strip().strip('"').strip("'"))
            if not rc_cand.is_dir():
                raise FileNotFoundError(f"指定的 raw_cad_dir 目录不存在：{rc_cand}")
            rc_path = rc_cand.resolve()

        display_name = (str(project_name).strip() if project_name else "") or source_dir.name or model_path.stem

        # 先检查是否已有同来源、同名称的非内置项目可原地刷新；否则分配新 project_id
        with self._lock:
            existing_projects = list(self.registry.get("projects") or [])
            existing_ids = {str(p["id"]) for p in existing_projects}
            reuse_id: Optional[str] = None
            model_path_norm = str(model_path).lower()
            for item in existing_projects:
                if item.get("is_builtin"):
                    continue
                if (
                    str(item.get("source_model_path") or "").lower() == model_path_norm
                    and str(item.get("name") or "") == display_name
                ):
                    reuse_id = str(item["id"])
                    break
            project_id = reuse_id or _make_project_id("dir", display_name, existing_ids)

        proj_dir = (self.projects_dir / project_id).resolve()
        if not _is_within_dir(proj_dir, self.projects_dir):
            raise ValueError("项目缓存目录路径非法，已拦截。")
        out_bundle_path = proj_dir / "workbench_bundle.json"

        # 在锁外执行耗时的只读解析 + TIN + 水力构建，避免阻塞并发读请求
        bundle = build_project_bundle(
            model_path=model_path,
            raw_cad_dir=rc_path,
            project_name=display_name,
            out_bundle_path=out_bundle_path,
            strict=bool(strict),
            allow_legacy_fallback=bool(allow_legacy_fallback),
        )

        entry = _summarize_bundle_for_registry(
            project_id,
            bundle,
            out_bundle_path,
            is_builtin=False,
            source_type="dir",
            source_dir=str(source_dir),
        )

        with self._lock:
            projs = [p for p in (self.registry.get("projects") or []) if p.get("id") != project_id]
            projs.append(entry)
            self.registry["projects"] = projs
            self.registry["active_project_id"] = project_id
            bundle_payload = self._apply_loaded_bundle_locked(project_id, entry["name"], out_bundle_path, bundle)
            self._save_registry_locked()

        return {
            "ok": True,
            "active_project_id": project_id,
            "project": entry,
            "bundle": bundle_payload,
            "handoff_check": (bundle.get("meta") or {}).get("handoff_check") or {},
        }

    def import_project_files(
        self,
        project_name: Optional[str],
        model_json_base64: str,
        gcd_tsv_base64: Optional[str] = None,
        pipes_jsonl_base64: Optional[str] = None,
        strict: bool = True,
        allow_legacy_fallback: bool = False,
    ) -> Dict[str, Any]:
        model_bytes = _decode_base64_payload(model_json_base64, "network_model.json")
        try:
            model_text = model_bytes.decode("utf-8")
            json.loads(model_text)
        except UnicodeDecodeError as exc:
            raise ValueError("上传的 network_model.json 不是有效的 UTF-8 文本文件，请确认文件编码。") from exc
        except json.JSONDecodeError as exc:
            raise ValueError(f"上传的 network_model.json 不是合法的 JSON 格式（第 {exc.lineno} 行解析失败）。") from exc

        gcd_bytes = _decode_base64_payload(gcd_tsv_base64, "gcd.tsv") if (gcd_tsv_base64 and str(gcd_tsv_base64).strip()) else None
        pipes_bytes = (
            _decode_base64_payload(pipes_jsonl_base64, "pipes.jsonl")
            if (pipes_jsonl_base64 and str(pipes_jsonl_base64).strip())
            else None
        )

        display_name = (str(project_name).strip() if project_name else "") or f"上传项目_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

        with self._lock:
            existing_ids = {str(p["id"]) for p in (self.registry.get("projects") or [])}
            project_id = _make_project_id("upload", display_name, existing_ids)

        proj_dir = (self.projects_dir / project_id).resolve()
        if not _is_within_dir(proj_dir, self.projects_dir):
            raise ValueError("上传项目目录路径非法，已拦截。")
        upload_src_dir = proj_dir / "uploaded_src"
        out_bundle_path = proj_dir / "workbench_bundle.json"

        try:
            upload_src_dir.mkdir(parents=True, exist_ok=True)
            uploaded_model_path = upload_src_dir / "network_model.json"
            uploaded_model_path.write_bytes(model_bytes)
            if gcd_bytes is not None:
                (upload_src_dir / "gcd.tsv").write_bytes(gcd_bytes)
            if pipes_bytes is not None:
                (upload_src_dir / "pipes.jsonl").write_bytes(pipes_bytes)

            bundle = build_project_bundle(
                model_path=uploaded_model_path,
                raw_cad_dir=upload_src_dir,
                project_name=display_name,
                out_bundle_path=out_bundle_path,
                strict=bool(strict),
                allow_legacy_fallback=bool(allow_legacy_fallback),
            )
        except Exception:
            shutil.rmtree(proj_dir, ignore_errors=True)
            raise

        entry = _summarize_bundle_for_registry(
            project_id,
            bundle,
            out_bundle_path,
            is_builtin=False,
            source_type="upload",
            source_dir=str(upload_src_dir),
        )

        with self._lock:
            projs = [p for p in (self.registry.get("projects") or []) if p.get("id") != project_id]
            projs.append(entry)
            self.registry["projects"] = projs
            self.registry["active_project_id"] = project_id
            bundle_payload = self._apply_loaded_bundle_locked(project_id, entry["name"], out_bundle_path, bundle)
            self._save_registry_locked()

        return {
            "ok": True,
            "active_project_id": project_id,
            "project": entry,
            "bundle": bundle_payload,
            "handoff_check": (bundle.get("meta") or {}).get("handoff_check") or {},
        }

    def validate_project_source(
        self,
        source_dir: Optional[str] = None,
        model_json_base64: Optional[str] = None,
        model_text: Optional[str] = None,
        raw_cad_dir: Optional[str] = None,
        strict: bool = True,
    ) -> Dict[str, Any]:
        """轻量预检：仅运行交接契约 v2.0 校验，不落盘、不切换当前项目。

        支持三种入参（优先级：source_dir > network_model_text > network_model_b64）：
        目录路径、已解码文本、Base64 文本。返回 ``{"ok": True, "handoff_report": report}``；
        ``ok`` 始终为 True（表示请求本身成功执行），是否通过请看 ``handoff_report["status"]``。
        """
        model_obj: Any = None
        resolved_source = ""

        src = str(source_dir or "").strip().strip('"').strip("'")
        if src:
            target = Path(src)
            if not target.exists():
                raise FileNotFoundError(f"预检目录或文件不存在：{target}")
            if target.is_file():
                model_path = target.resolve()
                rc = find_raw_cad_dir(model_path)
            else:
                model_path = (target / "network_model.json").resolve()
                if not model_path.is_file():
                    raise FileNotFoundError(
                        f"目录中未找到 network_model.json：{target}，请确认该目录为 water-pipe-hydraulics 计算项目目录。"
                    )
                rc = find_raw_cad_dir(model_path)
            resolved_source = str(model_path)
            try:
                model_obj = json.loads(model_path.read_text(encoding="utf-8"))
            except UnicodeDecodeError as exc:
                raise ValueError("network_model.json 不是有效的 UTF-8 文本文件，请确认文件编码。") from exc
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"network_model.json 不是合法的 JSON 格式（第 {exc.lineno} 行解析失败）。"
                ) from exc
            # 允许显式覆盖 raw_cad 目录（用于 gcd.tsv 质量检查），未指定时沿用自动探测结果
            rc_raw = str(raw_cad_dir or "").strip()
            if rc_raw:
                rc_cand = Path(rc_raw)
                rc = rc_cand.resolve() if rc_cand.is_dir() else rc
        else:
            text = str(model_text or "")
            if not text.strip():
                if not (model_json_base64 and str(model_json_base64).strip()):
                    raise ValueError(
                        "请提供 source_dir，或 network_model_b64 / network_model_text 之一用于预检。"
                    )
                raw_bytes = _decode_base64_payload(model_json_base64, "network_model.json")
                try:
                    text = raw_bytes.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise ValueError("上传的 network_model.json 不是有效的 UTF-8 文本文件，请确认文件编码。") from exc
            try:
                model_obj = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"network_model.json 不是合法的 JSON 格式（第 {exc.lineno} 行解析失败）。"
                ) from exc
            resolved_source = "network_model_text" if model_text else "network_model_b64"
            rc = None
            rc_raw = str(raw_cad_dir or "").strip()
            if rc_raw:
                rc_cand = Path(rc_raw)
                rc = rc_cand.resolve() if rc_cand.is_dir() else None

        report = validate_handoff_model(model_obj, raw_cad_dir=rc, strict=bool(strict))
        return {
            "ok": True,
            "source": resolved_source,
            "handoff_report": report,
        }

    def delete_project(self, project_id: str) -> Dict[str, Any]:
        """移除已导入的非内置项目缓存并从注册表注销（保护内置 demo_village_v1 不被删除）。"""
        pid = str(project_id or "").strip()
        if not pid:
            raise ValueError("请提供要移除的项目编号 project_id。")
        if pid == BUILTIN_PROJECT_ID:
            raise ValueError("内置默认基准项目 demo_village_v1 不允许删除。")

        with self._lock:
            entry = next((p for p in (self.registry.get("projects") or []) if p.get("id") == pid), None)
            if entry is None:
                raise ValueError(f"未找到编号为 '{pid}' 的项目。")
            if entry.get("is_builtin"):
                raise ValueError("内置基准项目不允许删除。")

            self.registry["projects"] = [p for p in (self.registry.get("projects") or []) if p.get("id") != pid]

            # 若删除的是当前活跃项目，自动切回内置 demo_village_v1
            if self.active_project_id == pid:
                builtin_entry = next(
                    (p for p in self.registry["projects"] if p.get("id") == BUILTIN_PROJECT_ID),
                    None,
                )
                if builtin_entry is not None:
                    bp = _resolve_bundle_path(str(builtin_entry.get("bundle_path") or ""))
                    loaded = json.loads(bp.read_text(encoding="utf-8"))
                    self._apply_loaded_bundle_locked(BUILTIN_PROJECT_ID, builtin_entry["name"], bp, loaded)
                    self.registry["active_project_id"] = BUILTIN_PROJECT_ID

            self._save_registry_locked()

            proj_dir = (self.projects_dir / pid).resolve()
            if _is_within_dir(proj_dir, self.projects_dir) and proj_dir.is_dir():
                shutil.rmtree(proj_dir, ignore_errors=True)

            return {
                "ok": True,
                "deleted_project_id": pid,
                "active_project_id": self.active_project_id,
                "projects": [dict(p) for p in self.registry.get("projects") or []],
            }

    # -------------------------------------------------------------------------
    # 工程源文件调参状态持久化（安全双备份 + 原子写入 + 保留原基准指纹）
    # -------------------------------------------------------------------------
    def save_project_state(
        self,
        scenario: Any,
        *,
        solve_mode: Optional[str] = None,
        condition: Optional[str] = None,
        profile_target_idx: Any = None,
        note: Optional[str] = None,
    ) -> Dict[str, Any]:
        """将当前活跃工程的调参改动持久化写入其 workbench_bundle.json 的 saved_scenario 字段。"""
        if scenario is not None and not isinstance(scenario, dict):
            raise ValueError("待保存的 scenario 参数必须为 JSON 对象。")

        raw_scen: Dict[str, Any] = dict(scenario or {})

        # 统一规范各覆盖字段（兼容 global_params/param_overrides 及 node_prvs/prv_overrides）
        def _clean_dict(val: Any, label: str) -> Dict[str, Any]:
            if val is None:
                return {}
            if not isinstance(val, dict):
                raise ValueError(f"scenario.{label} 必须为 JSON 对象。")
            return {str(k): v for k, v in val.items() if v is not None}

        global_params = _clean_dict(raw_scen.get("global_params"), "global_params")
        for k, v in _clean_dict(raw_scen.get("param_overrides"), "param_overrides").items():
            global_params.setdefault(k, v)

        pipe_overrides: Dict[str, Any] = {}
        for k, v in _clean_dict(raw_scen.get("pipe_overrides"), "pipe_overrides").items():
            if isinstance(v, dict) and any(vv is not None and vv != "" for vv in v.values()):
                pipe_overrides[k] = dict(v)

        node_prvs: Dict[str, Any] = {}
        for src_key in ("node_prvs", "prv_overrides"):
            for k, v in _clean_dict(raw_scen.get(src_key), src_key).items():
                if isinstance(v, dict) and str(v.get("mode") or "none").strip().lower() not in ("", "none"):
                    node_prvs[k] = dict(v)

        node_hh_overrides = _clean_dict(raw_scen.get("node_hh_overrides"), "node_hh_overrides")
        zone_names = {
            k: str(v).strip()
            for k, v in _clean_dict(raw_scen.get("zone_names"), "zone_names").items()
            if str(v).strip()
        }
        raw_cz = raw_scen.get("custom_zones")
        if raw_cz is None:
            custom_zones: List[Any] = []
        elif isinstance(raw_cz, list):
            custom_zones = list(raw_cz)
        else:
            raise ValueError("scenario.custom_zones 必须为数组。")

        mode_clean = str(solve_mode or raw_scen.get("solve_mode") or raw_scen.get("mode") or "check").strip().lower()
        if mode_clean not in ("check", "design"):
            mode_clean = "check"

        cond_clean = str(condition or raw_scen.get("condition") or "dynamic").strip().lower()
        if cond_clean not in ("dynamic", "static"):
            cond_clean = "dynamic"

        target_idx_clean: Optional[int] = None
        if profile_target_idx is not None and str(profile_target_idx).strip() != "":
            try:
                target_idx_clean = int(profile_target_idx)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"profile_target_idx 必须为有效整数（当前：{profile_target_idx}）。") from exc

        note_clean = str(note).strip()[:200] if note is not None else ""

        change_count = (
            len(global_params)
            + len(pipe_overrides)
            + len(node_prvs)
            + len(node_hh_overrides)
            + len(zone_names)
            + len(custom_zones)
        )

        with self._lock:
            bundle_path = self.bundle_path
            if not bundle_path.is_file():
                raise FileNotFoundError(f"当前活跃工程源文件不存在：{bundle_path}")

            disk_bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
            if not isinstance(disk_bundle, dict):
                raise ValueError("工程源文件 JSON 结构损坏，已中止写入。")

            n_nodes = len(disk_bundle.get("nodes") or [])
            if target_idx_clean is not None and not (0 <= target_idx_clean < n_nodes):
                target_idx_clean = None

            # 校验原基准指纹完整性（绝不篡改基准数据与 baseline_hash）
            expected_hash = validate_scenario_baseline_hash(disk_bundle, None, require_explicit=False)
            incoming_hash = str(raw_scen.get("baseline_hash") or "").strip()
            if incoming_hash and incoming_hash != expected_hash:
                raise ValueError(
                    f"待保存方案基准指纹（{incoming_hash}）与当前工程源文件基准指纹（{expected_hash}）不一致，已拒绝覆盖。"
                )

            # 安全备份：首次永久留存 _orig_baseline.json + 每次滚动保留最新 3 份时间戳备份
            backup_dir = bundle_path.parent / "_backup"
            backup_dir.mkdir(parents=True, exist_ok=True)
            orig_backup = backup_dir / f"{bundle_path.stem}_orig_baseline.json"
            if not orig_backup.is_file():
                shutil.copy2(bundle_path, orig_backup)

            ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
            rolling_backup = backup_dir / f"{bundle_path.stem}_{ts_tag}.json"
            seq = 1
            while rolling_backup.exists():
                seq += 1
                rolling_backup = backup_dir / f"{bundle_path.stem}_{ts_tag}_{seq}.json"
            shutil.copy2(bundle_path, rolling_backup)

            # 仅保留最新 3 份滚动备份，永不删除 *_orig_baseline.json
            rolling_candidates = [
                p
                for p in backup_dir.glob(f"{bundle_path.stem}_*.json")
                if p.is_file() and p.name != orig_backup.name
            ]
            rolling_candidates.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
            for stale_fp in rolling_candidates[3:]:
                try:
                    stale_fp.unlink()
                except OSError:
                    pass

            saved_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if change_count == 0:
                disk_bundle.pop("saved_scenario", None)
                saved_obj: Optional[Dict[str, Any]] = None
                msg = "当前无参数改动，已将工程源文件重置保存为原始基准态，下次打开将从基准状态启动。"
            else:
                saved_obj = {
                    "baseline_hash": expected_hash,
                    "global_params": global_params,
                    "pipe_overrides": pipe_overrides,
                    "node_prvs": node_prvs,
                    "node_hh_overrides": node_hh_overrides,
                    "zone_names": zone_names,
                    "custom_zones": custom_zones,
                    "solve_mode": mode_clean,
                    "condition": cond_clean,
                    "profile_target_idx": target_idx_clean,
                    "note": note_clean,
                    "saved_at": saved_at,
                    "change_count": change_count,
                }
                # 落盘前再做一次基准指纹强校验，确保与 Excel 一键回灌 100% 兼容
                validate_scenario_baseline_hash(disk_bundle, saved_obj, require_explicit=True)
                disk_bundle["saved_scenario"] = saved_obj
                msg = f"已保存全部修改（共 {change_count} 项改动）至工程源文件，下次打开将自动继续。"

            # 原子写入：先写临时文件，再 os.replace 防止中途断电损坏 JSON
            tmp_path = bundle_path.with_suffix(".json.tmp")
            tmp_path.write_text(
                json.dumps(disk_bundle, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(tmp_path, bundle_path)

            # 同步刷新内存快照与 GET /api/bundle 缓存字节，无需重启即可热生效
            if saved_obj is None:
                self.bundle.pop("saved_scenario", None)
            else:
                self.bundle["saved_scenario"] = saved_obj
            bundle_payload = _build_bundle_response_dict(
                self.bundle,
                self.active_project_id,
                self.active_project_name,
            )
            self.bundle_response_bytes = json.dumps(
                bundle_payload, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")

            return {
                "ok": True,
                "project_id": self.active_project_id,
                "project_name": self.active_project_name,
                "bundle_path": str(bundle_path.resolve()),
                "baseline_hash": expected_hash,
                "saved_at": saved_at,
                "change_count": change_count,
                "saved_scenario": saved_obj,
                "backup_path": str(rolling_backup.resolve()),
                "orig_baseline_backup": str(orig_backup.resolve()),
                "message": msg,
            }


class WorkbenchThreadingServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: Tuple[str, int], state: WorkbenchState) -> None:
        self.state = state
        super().__init__(server_address, WorkbenchRequestHandler)


class WorkbenchRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def state(self) -> WorkbenchState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        msg = format % args
        print(f"[{ts}] [工作台服务] {self.address_string()} - {msg}", flush=True)

    # -------------------------------------------------------------------------
    # 通用响应与请求体解析
    # -------------------------------------------------------------------------
    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        has_cc = bool(extra_headers and any(k.lower() == "cache-control" for k in extra_headers))
        if not has_cc:
            self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: Dict[str, Any], status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(body, "application/json; charset=utf-8", status=status)

    def _send_error_json(self, message: str, status: int = HTTPStatus.BAD_REQUEST) -> None:
        self._send_json({"ok": False, "error": message}, status=status)

    def _read_json_body(self) -> Dict[str, Any]:
        length_str = self.headers.get("Content-Length", "0")
        try:
            length = int(length_str)
        except ValueError as exc:
            raise ValueError("请求头 Content-Length 无效。") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError(f"请求体过大（上限 {MAX_BODY_BYTES // (1024 * 1024)} MB）。")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("请求体 JSON 顶层必须为对象（dict）。")
        return data

    # -------------------------------------------------------------------------
    # HTTP 方法分发
    # -------------------------------------------------------------------------
    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            if path == "/api/bundle":
                snap = self.state.snapshot()
                self._send_bytes(snap.bundle_response_bytes, "application/json; charset=utf-8")
                return
            if path == "/api/projects":
                self._send_json(self.state.list_projects())
                return
            if path == "/api/basemap/status":
                self._handle_basemap_status()
                return
            if path == "/api/basemap/image":
                self._handle_basemap_image()
                return
            if path == "/api/basemap/dem":
                self._handle_basemap_dem()
                return
            if path == "/api/scenarios":
                self._handle_list_scenarios()
                return
            if path.startswith("/api/scenarios/"):
                scen_name = path[len("/api/scenarios/"):].strip("/")
                self._handle_get_scenario(scen_name)
                return
            if path.startswith("/exports/"):
                rel_export = path[len("/exports/"):]
                self._handle_download_export(rel_export)
                return
            if path.startswith("/api/"):
                self._send_error_json(f"未知的 GET 接口路径：{path}", status=HTTPStatus.NOT_FOUND)
                return
            self._handle_static_web(path)
        except FileNotFoundError as exc:
            self._send_error_json(_sanitize_error_message(exc), status=HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._send_error_json(_sanitize_error_message(exc), status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            traceback.print_exc()
            self._send_error_json(_sanitize_error_message(exc), status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            payload = self._read_json_body()
            if path == "/api/projects/switch":
                self._handle_switch_project(payload)
            elif path == "/api/projects/import-dir":
                self._handle_import_project_dir(payload)
            elif path == "/api/projects/import-files":
                self._handle_import_project_files(payload)
            elif path == "/api/projects/validate":
                self._handle_validate_project(payload)
            elif path == "/api/projects/delete":
                self._handle_delete_project(payload)
            elif path == "/api/solve":
                self._handle_solve(payload)
            elif path == "/api/profile":
                self._handle_profile(payload)
            elif path == "/api/sensitivity":
                self._handle_sensitivity(payload)
            elif path == "/api/export/excel":
                self._handle_export_excel(payload)
            elif path == "/api/export/offline-html":
                self._handle_export_offline_html(payload)
            elif path == "/api/export/profile":
                self._handle_export_profile(payload)
            elif path == "/api/export/water-hammer":
                self._handle_export_water_hammer(payload)
            elif path == "/api/water-hammer/segments":
                self._handle_water_hammer_segments(payload)
            elif path == "/api/water-hammer/simulate":
                self._handle_water_hammer_simulate(payload)
            elif path == "/api/water-hammer/min-close-time":
                self._handle_water_hammer_min_close_time(payload)
            elif path == "/api/water-hammer/network-min-close-time":
                self._handle_water_hammer_network_min_close_time(payload)
            elif path == "/api/export/water-hammer-report":
                self._handle_export_water_hammer_report(payload)
            elif path == "/api/import/zones":
                self._handle_import_zones(payload)
            elif path == "/api/scenario/save":
                self._handle_save_scenario(payload)
            elif path == "/api/project/save-state":
                self._handle_save_project_state(payload)
            elif path == "/api/basemap/ovmap/parse":
                self._handle_basemap_ovmap_parse(payload)
            elif path == "/api/basemap/fetch":
                self._handle_basemap_fetch(payload)
            elif path == "/api/basemap/upload":
                self._handle_basemap_upload(payload)
            elif path == "/api/basemap/clear":
                self._handle_basemap_clear(payload)
            else:
                self._send_error_json(f"未知的 POST 接口路径：{path}", status=HTTPStatus.NOT_FOUND)
        except FileNotFoundError as exc:
            self._send_error_json(_sanitize_error_message(exc), status=HTTPStatus.NOT_FOUND)
        except HandoffValidationError as exc:
            # 必须置于 ValueError 之前（HandoffValidationError 继承 ValueError）
            self._send_handoff_failure(exc)
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_error_json(_sanitize_error_message(exc), status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            traceback.print_exc()
            self._send_error_json(_sanitize_error_message(exc), status=HTTPStatus.INTERNAL_SERVER_ERROR)

    # -------------------------------------------------------------------------
    # 多项目切换与导入 API
    # -------------------------------------------------------------------------
    def _handle_switch_project(self, payload: Dict[str, Any]) -> None:
        res = self.state.switch_project(str(payload.get("project_id") or ""))
        self._send_json(res)

    def _handle_import_project_dir(self, payload: Dict[str, Any]) -> None:
        res = self.state.import_project_dir(
            dir_path=str(payload.get("dir_path") or payload.get("path") or payload.get("project_dir") or ""),
            raw_cad_dir=payload.get("raw_cad_dir"),
            project_name=payload.get("project_name") or payload.get("name"),
            strict=_parse_bool_flag(payload.get("strict"), True),
            allow_legacy_fallback=_parse_bool_flag(payload.get("allow_legacy_fallback"), False),
        )
        self._send_json(res)

    def _handle_import_project_files(self, payload: Dict[str, Any]) -> None:
        res = self.state.import_project_files(
            project_name=payload.get("project_name"),
            model_json_base64=str(payload.get("model_json_base64") or ""),
            gcd_tsv_base64=payload.get("gcd_tsv_base64"),
            pipes_jsonl_base64=payload.get("pipes_jsonl_base64"),
            strict=_parse_bool_flag(payload.get("strict"), True),
            allow_legacy_fallback=_parse_bool_flag(payload.get("allow_legacy_fallback"), False),
        )
        self._send_json(res)

    def _handle_validate_project(self, payload: Dict[str, Any]) -> None:
        res = self.state.validate_project_source(
            source_dir=payload.get("source_dir"),
            model_json_base64=payload.get("network_model_b64") or payload.get("model_json_base64"),
            model_text=payload.get("network_model_text"),
            raw_cad_dir=payload.get("raw_cad_dir") or payload.get("raw_cad"),
            strict=_parse_bool_flag(payload.get("strict"), True),
        )
        self._send_json(res)

    def _send_handoff_failure(self, exc: HandoffValidationError) -> None:
        """422 结构化响应：完整下发 handoff_report，绝不被 _sanitize_error_message 截断。"""
        report = exc.report if isinstance(exc.report, dict) else {}
        self._send_json(
            {
                "ok": False,
                "code": "HANDOFF_VALIDATION_FAILED",
                "error": exc.summary_text,
                "can_retry_legacy": True,
                "handoff_report": report,
            },
            status=HTTPStatus.UNPROCESSABLE_ENTITY,
        )

    def _handle_delete_project(self, payload: Dict[str, Any]) -> None:
        res = self.state.delete_project(str(payload.get("project_id") or ""))
        self._send_json(res)

    # -------------------------------------------------------------------------
    # 静态文件与安全下载
    # -------------------------------------------------------------------------
    def _handle_static_web(self, req_path: str) -> None:
        web_dir = self.state.web_dir
        if not web_dir.is_dir():
            msg = (
                "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
                "<title>3D 水力工作台</title><body style='font-family:微软雅黑,sans-serif;padding:32px;'>"
                "<h2>后端服务已启动，前端页面目录 web/ 尚未就绪</h2>"
                "<p>请确认 <code>web/index.html</code> 已构建完成；REST API 已可正常访问（如 <a href='/api/bundle'>/api/bundle</a>）。</p>"
                "</body></html>"
            ).encode("utf-8")
            self._send_bytes(msg, "text/html; charset=utf-8", status=HTTPStatus.SERVICE_UNAVAILABLE)
            return

        rel = req_path.lstrip("/")
        if not rel or rel.endswith("/"):
            rel = rel + "index.html"
        target = (web_dir / rel).resolve()
        if not _is_within_dir(target, web_dir):
            self._send_error_json("非法文件路径访问请求，已拦截。", status=HTTPStatus.FORBIDDEN)
            return
        if not target.is_file():
            self._send_error_json(f"未找到前端静态资源：{rel}", status=HTTPStatus.NOT_FOUND)
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        elif ctype.startswith("text/") and "charset" not in ctype:
            ctype += "; charset=utf-8"
        self._send_bytes(target.read_bytes(), ctype, status=HTTPStatus.OK)

    def _handle_download_export(self, rel_path: str) -> None:
        clean_rel = rel_path.lstrip("/")
        if not clean_rel:
            self._send_error_json("请指定要下载的导出文件名。", status=HTTPStatus.BAD_REQUEST)
            return
        target = (self.state.exports_dir / clean_rel).resolve()
        if not _is_within_dir(target, self.state.exports_dir):
            self._send_error_json("非法下载路径请求，禁止跨目录访问。", status=HTTPStatus.FORBIDDEN)
            return
        if not target.is_file():
            self._send_error_json(f"导出文件不存在或已被移除：{clean_rel}", status=HTTPStatus.NOT_FOUND)
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        encoded_name = quote(target.name)
        extra = {
            "Content-Disposition": f"attachment; filename=\"export{target.suffix}\"; filename*=UTF-8''{encoded_name}",
        }
        self._send_bytes(target.read_bytes(), ctype, status=HTTPStatus.OK, extra_headers=extra)

    # -------------------------------------------------------------------------
    # 核心水力计算 API
    # -------------------------------------------------------------------------
    def _handle_solve(self, payload: Dict[str, Any]) -> None:
        scen = payload.get("scenario")
        condition = str(payload.get("condition") or "dynamic")
        mode = str(payload.get("mode") or "check")
        snap = self.state.snapshot()

        result = solve_hydraulics(
            snap.model, scenario=scen, condition=condition, mode=mode,
            _topo=snap.topo, _base_sdrs=snap.base_sdrs,
        )
        if condition == "static":
            static_result = result
            hyd_dyn = solve_hydraulics(
                snap.model, scenario=scen, condition="dynamic", mode=mode,
                _topo=snap.topo, _base_sdrs=snap.base_sdrs,
            )
        else:
            hyd_dyn = result
            static_result = solve_hydraulics(
                snap.model, scenario=scen, condition="static", mode=mode,
                _topo=snap.topo, _base_sdrs=snap.base_sdrs,
            )

        attribution = compute_attribution(
            snap.model, scenario=scen, condition=condition, mode=mode, _topo=snap.topo,
        )
        zones = compute_zones(snap.model, scenario=scen, hyd_res=result, _topo=snap.topo)
        water_hammer = compute_water_hammer_screening(snap.model, hyd_dyn, scope="whole_network")

        self._send_json({
            "ok": True,
            "active_project_id": snap.project_id,
            "result": result,
            "static_result": static_result,
            "attribution": attribution,
            "zones": zones,
            "water_hammer": water_hammer,
        })

    def _handle_profile(self, payload: Dict[str, Any]) -> None:
        scen = payload.get("scenario")
        mode = str(payload.get("mode") or "check")
        snap = self.state.snapshot()
        target_idx = snap.resolve_node(
            payload.get("target_node_idx") if payload.get("target_node_idx") is not None else payload.get("target_node_number"),
            "target_node_idx",
        )
        hyd_dyn = solve_hydraulics(
            snap.model, scenario=scen, condition="dynamic", mode=mode,
            _topo=snap.topo, _base_sdrs=snap.base_sdrs,
        )
        hyd_sta = solve_hydraulics(
            snap.model, scenario=scen, condition="static", mode=mode,
            _topo=snap.topo, _base_sdrs=snap.base_sdrs,
        )
        profile = compute_path_profile(snap.model, hyd_dyn, hyd_sta, snap.terrain_view, target_idx, _topo=snap.topo)
        self._send_json({"ok": True, "profile": profile})

    def _handle_sensitivity(self, payload: Dict[str, Any]) -> None:
        scen = payload.get("scenario")
        condition = str(payload.get("condition") or "dynamic")
        mode = str(payload.get("mode") or "check")
        snap = self.state.snapshot()
        src_idx = snap.resolve_node(
            payload.get("source_node_idx") if payload.get("source_node_idx") is not None else payload.get("source_node_number"),
            "source_node_idx",
        )
        hyd_res = solve_hydraulics(
            snap.model, scenario=scen, condition=condition, mode=mode,
            _topo=snap.topo, _base_sdrs=snap.base_sdrs,
        )
        sensitivity = compute_node_sensitivity(snap.model, hyd_res, src_idx, _topo=snap.topo)
        self._send_json({"ok": True, "sensitivity": sensitivity})

    # -------------------------------------------------------------------------
    # 导出与回灌 API（均自动使用当前活跃项目 bundle 与项目名前缀）
    # -------------------------------------------------------------------------
    def _handle_export_excel(self, payload: Dict[str, Any]) -> None:
        scen = _attach_top_level_baseline_hash(payload, payload.get("scenario"))
        mode = str(payload.get("mode") or "check")
        run_com = bool(payload.get("run_com", True))
        snap = self.state.snapshot()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        mode_tag = "校核模式" if mode == "check" else "设计模式"
        out_path = self.state.exports_dir / f"{snap.file_prefix}_供水管网水力计算书_回灌_{mode_tag}_{ts}.xlsx"

        res = rebuild_excel(
            snap.bundle,
            scenario=scen,
            mode=mode,
            output_xlsx=out_path,
            run_com=run_com,
        )
        res["download_url"] = f"/exports/{quote(res['file_name'])}"
        self._send_json(res)

    def _handle_export_offline_html(self, payload: Dict[str, Any]) -> None:
        scen = _attach_top_level_baseline_hash(payload, payload.get("scenario"))
        condition = str(payload.get("condition") or "dynamic")
        mode = str(payload.get("mode") or "check")
        snap = self.state.snapshot()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = self.state.exports_dir / f"{snap.file_prefix}_3D水力工作台_离线分享版_{ts}.html"

        res = export_offline_html(
            snap.bundle,
            scenario=scen,
            condition=condition,
            mode=mode,
            output_html=out_path,
            web_dir=self.state.web_dir,
        )
        res["download_url"] = f"/exports/{quote(res['file_name'])}"
        self._send_json(res)

    def _handle_export_profile(self, payload: Dict[str, Any]) -> None:
        scen = payload.get("scenario")
        mode = str(payload.get("mode") or "check").strip().lower()
        raw_scope = payload.get("scope")
        raw_fmt = payload.get("format")

        if raw_fmt is None or str(raw_fmt).strip() == "":
            fmt = "dwg" if str(raw_scope or "").strip().lower() == "full_network" else "dxf"
        else:
            fmt = str(raw_fmt).strip().lower()

        supported_fmts = ("dwg", "dxf", "json", "csv", "dwg_script")
        if fmt not in supported_fmts:
            raise ValueError(f"不支持的纵断面导出格式 '{fmt}'，仅支持：dwg / dxf / json / csv / dwg_script。")

        if raw_scope is not None and str(raw_scope).strip() != "":
            scope = str(raw_scope).strip().lower()
            if scope not in ("full_network", "current_path"):
                raise ValueError(f"不支持的出图范围 '{raw_scope}'，仅支持 full_network（全网成套）或 current_path（当前路径）。")
        else:
            # 向后兼容：旧调用未传 scope 时，传了目标节点或 json/csv/dwg_script 保持单路径行为
            has_target = payload.get("target_node_idx") is not None or payload.get("target_node_number") is not None
            if fmt in ("json", "csv", "dwg_script") or has_target:
                scope = "current_path"
            else:
                scope = "full_network"

        if scope == "full_network" and fmt not in ("dwg", "dxf"):
            raise ValueError(f"全网成套纵断面出图仅支持 dwg 或 dxf 格式（当前请求：{fmt}），如需导出 JSON/CSV/SCR 请切换为单路径模式。")

        paper_size = str(payload.get("paper_size") or "A2").strip().upper()
        if paper_size not in ("A2", "A3"):
            raise ValueError(f"不支持的图幅规格 '{paper_size}'，仅支持 A2 或 A3。")

        raw_h = payload.get("h_scale") if payload.get("h_scale") is not None else payload.get("scale_h")
        raw_v = payload.get("v_scale") if payload.get("v_scale") is not None else payload.get("scale_v")
        h_scale = _parse_scale_value(raw_h, 2000.0, "横向比例尺")
        v_scale = _parse_scale_value(raw_v, 200.0, "竖向比例尺")
        lock_v_scale = _parse_bool_flag(payload.get("lock_v_scale"), False)
        include_static_hgl = _parse_bool_flag(payload.get("include_static_hgl"), False)
        raw_profile_cfg = payload.get("profile_config")
        if raw_profile_cfg is not None and not isinstance(raw_profile_cfg, dict):
            raise ValueError("profile_config 必须为 JSON 对象。")
        profile_config = normalize_profile_config(
            raw_profile_cfg, include_static_hgl=include_static_hgl
        )

        snap = self.state.snapshot()
        hyd_dyn = solve_hydraulics(
            snap.model, scenario=scen, condition="dynamic", mode=mode,
            _topo=snap.topo, _base_sdrs=snap.base_sdrs,
        )
        hyd_sta = solve_hydraulics(
            snap.model, scenario=scen, condition="static", mode=mode,
            _topo=snap.topo, _base_sdrs=snap.base_sdrs,
        )
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        h_lbl = _format_scale_label(h_scale)
        v_lbl = _format_scale_label(v_scale)

        if scope == "full_network":
            out_path = self.state.exports_dir / f"{snap.file_prefix}_全网纵断面图_{paper_size}_{ts}.{fmt}"
            fallback_to_dxf = False
            fallback_reason = ""
            try:
                raw = export_full_network_cad(
                    snap.bundle,
                    hyd_dyn=hyd_dyn,
                    hyd_sta=hyd_sta,
                    output_path=out_path,
                    fmt=fmt,
                    paper_size=paper_size,
                    h_scale=h_scale,
                    v_scale=v_scale,
                    lock_v_scale=lock_v_scale,
                    include_static_hgl=include_static_hgl,
                    keep_dxf=True,
                    profile_config=profile_config,
                )
            except (FileNotFoundError, RuntimeError, subprocess.SubprocessError, OSError) as exc:
                if fmt == "dwg":
                    fallback_to_dxf = True
                    fallback_reason = (
                        "AutoCAD 转换 DWG 超时，已自动降级为标准 CAD DXF 图纸。"
                        if isinstance(exc, subprocess.TimeoutExpired)
                        else _sanitize_error_message(exc)
                    )
                    dxf_target = out_path.with_suffix(".dxf")
                    raw = export_full_network_cad(
                        snap.bundle,
                        hyd_dyn=hyd_dyn,
                        hyd_sta=hyd_sta,
                        output_path=dxf_target,
                        fmt="dxf",
                        paper_size=paper_size,
                        h_scale=h_scale,
                        v_scale=v_scale,
                        lock_v_scale=lock_v_scale,
                        include_static_hgl=include_static_hgl,
                        keep_dxf=True,
                        profile_config=profile_config,
                    )
                else:
                    raise RuntimeError(f"全网纵断面 DXF 生成失败：{_sanitize_error_message(exc)}") from exc

            actual_fmt = str(raw.get("format") or fmt)
            acore_used = bool(raw.get("dwg_conversion") and raw["dwg_conversion"].get("ok"))
            sheet_count = int(raw.get("total_sheets", 0))
            row_count = int(raw.get("row_count", 0))
            pipe_count = int(raw.get("total_pipes", 0))
            unique_pipe_count = int(raw.get("unique_pipes", 0))
            dup_count = max(0, pipe_count - unique_pipe_count)
            size_kb = float(raw.get("size_kb", 0.0))
            summary = (
                f"全网成套纵断面图已生成：共 {row_count} 行管线、{sheet_count} 幅标准 {paper_size} 图框，"
                f"总管段 {pipe_count} 段（唯一校验 {unique_pipe_count} 段，重复 {dup_count} 段），"
                f"比例 H 1:{h_lbl} / V 1:{v_lbl}，文件大小 {size_kb:.1f} KB。"
            )
            if fallback_to_dxf:
                summary += "（未检测到本机 AutoCAD 或 DWG 转换受阻，已自动降级输出标准 CAD DXF）"

            self._send_json({
                "ok": True,
                "scope": "full_network",
                "format": actual_fmt,
                "requested_format": fmt,
                "fallback_to_dxf": fallback_to_dxf,
                "fallback_reason": fallback_reason,
                "file_path": raw["file_path"],
                "file_name": raw["file_name"],
                "download_url": f"/exports/{quote(raw['file_name'])}",
                "size_kb": size_kb,
                "sheet_count": sheet_count,
                "total_sheets": sheet_count,
                "row_count": row_count,
                "pipe_count": pipe_count,
                "unique_pipe_count": unique_pipe_count,
                "paper_size": raw.get("paper_size", paper_size),
                "h_scale": float(raw.get("h_scale", h_scale)),
                "v_scale": float(raw.get("v_scale", v_scale)),
                "lock_v_scale": lock_v_scale,
                "include_static_hgl": include_static_hgl,
                "acore_used": acore_used,
                "entity_count": int(raw.get("entity_count", 0)),
                "rows_summary": raw.get("rows_summary", []),
                "summary": summary,
                "message": summary,
            })
            return

        # 单路径出图（current_path）
        target_idx = snap.resolve_node(
            payload.get("target_node_idx") if payload.get("target_node_idx") is not None else payload.get("target_node_number"),
            "target_node_idx",
        )
        profile = compute_path_profile(snap.model, hyd_dyn, hyd_sta, snap.terrain_view, target_idx, _topo=snap.topo)
        tgt_safe = _safe_name(profile["target_node_number"], "target")
        seg_count = int(profile.get("segment_count", 0))

        if fmt == "dwg":
            out_path = self.state.exports_dir / f"{snap.file_prefix}_纵断面_{tgt_safe}_{paper_size}_{ts}.dwg"
            fallback_to_dxf = False
            fallback_reason = ""
            try:
                raw = export_profile_dwg(
                    profile,
                    output_path=out_path,
                    bundle=snap.bundle,
                    paper_size=paper_size,
                    h_scale=h_scale,
                    v_scale=v_scale,
                    lock_v_scale=lock_v_scale,
                    include_static_hgl=include_static_hgl,
                    keep_dxf=True,
                    profile_config=profile_config,
                )
            except (FileNotFoundError, RuntimeError, subprocess.SubprocessError, OSError) as exc:
                fallback_to_dxf = True
                fallback_reason = (
                    "AutoCAD 转换 DWG 超时，已自动降级为标准 CAD DXF 图纸。"
                    if isinstance(exc, subprocess.TimeoutExpired)
                    else _sanitize_error_message(exc)
                )
                dxf_fallback = out_path.with_suffix(".dxf")
                if dxf_fallback.is_file() and dxf_fallback.stat().st_size > 0:
                    raw = {
                        "ok": True,
                        "format": "dxf",
                        "paper_size": paper_size,
                        "file_path": str(dxf_fallback.resolve()),
                        "file_name": dxf_fallback.name,
                        "size_kb": round(dxf_fallback.stat().st_size / 1024.0, 2),
                        "total_sheets": 1,
                        "dwg_conversion": None,
                    }
                else:
                    raw = export_profile_cad_dxf(
                        profile,
                        output_path=dxf_fallback,
                        bundle=snap.bundle,
                        paper_size=paper_size,
                        h_scale=h_scale,
                        v_scale=v_scale,
                        lock_v_scale=lock_v_scale,
                        include_static_hgl=include_static_hgl,
                        profile_config=profile_config,
                    )
                    raw.setdefault("total_sheets", 1)

            actual_fmt = str(raw.get("format") or "dwg")
            acore_used = bool(raw.get("dwg_conversion") and raw["dwg_conversion"].get("ok"))
            sheet_count = int(raw.get("total_sheets", 1))
            size_kb = float(raw.get("size_kb", 0.0))
            summary = (
                f"单路径纵断面（{profile['root_node_number']} → {profile['target_node_number']}）已生成："
                f"共 1 行、{sheet_count} 幅标准 {paper_size} 图框，包含 {seg_count} 段管段（0 重复），"
                f"比例 H 1:{h_lbl} / V 1:{v_lbl}，文件大小 {size_kb:.1f} KB。"
            )
            if fallback_to_dxf:
                summary += "（未检测到本机 AutoCAD 或 DWG 转换受阻，已自动降级输出标准 CAD DXF）"

            self._send_json({
                "ok": True,
                "scope": "current_path",
                "format": actual_fmt,
                "requested_format": "dwg",
                "fallback_to_dxf": fallback_to_dxf,
                "fallback_reason": fallback_reason,
                "file_path": raw["file_path"],
                "file_name": raw["file_name"],
                "download_url": f"/exports/{quote(raw['file_name'])}",
                "size_kb": size_kb,
                "sheet_count": sheet_count,
                "total_sheets": sheet_count,
                "row_count": 1,
                "pipe_count": seg_count,
                "unique_pipe_count": seg_count,
                "paper_size": raw.get("paper_size", paper_size),
                "h_scale": h_scale,
                "v_scale": v_scale,
                "lock_v_scale": lock_v_scale,
                "include_static_hgl": bool(profile_config["curves"].get("static_hgl")),
                "acore_used": acore_used,
                "profile_config": profile_config,
                "header_total_h": raw.get("header_total_h"),
                "enabled_rows": raw.get("enabled_rows", []),
                "summary": summary,
                "message": summary,
            })
            return

        ext_map = {"json": ".json", "csv": ".csv", "dxf": ".dxf", "dwg_script": ".scr"}
        out_path = self.state.exports_dir / f"{snap.file_prefix}_纵断面_{tgt_safe}_{ts}{ext_map[fmt]}"
        res = export_profile(
            profile,
            fmt=fmt,
            output_path=out_path,
            bundle=snap.bundle,
            scale_h=h_scale,
            scale_v=v_scale,
            paper_size=paper_size,
            lock_v_scale=lock_v_scale,
            include_static_hgl=include_static_hgl,
            profile_config=profile_config,
            legacy_light_dxf=False,
        )
        size_kb = float(res.get("size_kb", 0.0))
        summary = (
            f"单路径纵断面（{profile['root_node_number']} → {profile['target_node_number']}）"
            f"已导出 {fmt.upper()}：共 1 行、{int(res.get('total_sheets', 1) or 1)} 幅，包含 {seg_count} 段管段（0 重复），"
            f"比例 H 1:{h_lbl} / V 1:{v_lbl}，文件大小 {size_kb:.1f} KB。"
        )
        res.update({
            "scope": "current_path",
            "requested_format": fmt,
            "fallback_to_dxf": False,
            "fallback_reason": "",
            "download_url": f"/exports/{quote(res['file_name'])}",
            "sheet_count": int(res.get("total_sheets", 1) or 1),
            "row_count": 1,
            "pipe_count": seg_count,
            "unique_pipe_count": seg_count,
            "paper_size": paper_size,
            "h_scale": h_scale,
            "v_scale": v_scale,
            "lock_v_scale": lock_v_scale,
            "include_static_hgl": bool(profile_config["curves"].get("static_hgl")),
            "acore_used": False,
            "profile_config": profile_config,
            "header_total_h": res.get("header_total_h"),
            "enabled_rows": res.get("enabled_rows", []),
            "summary": summary,
            "message": summary,
        })
        self._send_json(res)

    def _handle_export_water_hammer(self, payload: Dict[str, Any]) -> None:
        scen = payload.get("scenario")
        mode = str(payload.get("mode") or "check")
        scope = str(payload.get("scope") or "whole_network")
        pipe_indices = payload.get("pipe_indices")
        if pipe_indices is None:
            pipe_indices = payload.get("pipe_pis")
        if pipe_indices is None:
            pipe_indices = payload.get("selected_pipes")
        raw_tgt = payload.get("target_node_idx")
        wh_params = payload.get("wh_params")
        valve_closure_s = float(payload.get("valve_closure_s", 5.0))
        sim_duration_s = float(payload.get("sim_duration_s", 30.0))
        snap = self.state.snapshot()

        tgt_idx = snap.resolve_node(raw_tgt, "target_node_idx") if raw_tgt is not None else None

        hyd_dyn = solve_hydraulics(
            snap.model, scenario=scen, condition="dynamic", mode=mode,
            _topo=snap.topo, _base_sdrs=snap.base_sdrs,
        )
        moc_pkg = export_moc_input_package(
            snap.model,
            hyd_dyn,
            terrain_bundle=snap.terrain_view,
            scope=scope,
            pipe_pis=pipe_indices,
            target_node_idx=tgt_idx,
            wh_params=wh_params,
            valve_closure_s=valve_closure_s,
            sim_duration_s=sim_duration_s,
        )
        moc_pkg["project_id"] = snap.project_id
        moc_pkg["project_name"] = snap.project_name
        moc_pkg["baseline_hash"] = snap.baseline_hash
        moc_pkg["exported_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = self.state.exports_dir / f"{snap.file_prefix}_水锤MOC标准输入包_{_safe_name(scope, 'net')}_{ts}.json"
        out_path.write_text(json.dumps(moc_pkg, ensure_ascii=False, indent=2), encoding="utf-8")

        self._send_json({
            "ok": True,
            "file_path": str(out_path.resolve()),
            "file_name": out_path.name,
            "download_url": f"/exports/{quote(out_path.name)}",
            "wh_result": moc_pkg,
        })

    # -------------------------------------------------------------------------
    # GB/T 50265-2022 阀间水锤 MOC 瞬变仿真与专项计算书导出 API
    # -------------------------------------------------------------------------
    def _handle_water_hammer_segments(self, payload: Dict[str, Any]) -> None:
        scen = payload.get("scenario")
        mode = str(payload.get("mode") or "check").strip().lower()
        wh_params = payload.get("wh_params")
        if wh_params is not None and not isinstance(wh_params, dict):
            raise ValueError("水锤物理参数 wh_params 必须为 JSON 对象。")

        raw_ct = payload.get("close_time_s")
        if raw_ct is None:
            raw_ct = payload.get("action_time_s")
        close_time_s = _parse_float_param(raw_ct, 3.0, "启闭历时 close_time_s", min_val=0.0, max_val=600.0)
        operation = str(payload.get("operation") or "close").strip().lower()
        closure_mode = str(payload.get("closure_mode") or "linear").strip().lower()
        stage1_time_ratio = _parse_float_param(
            payload.get("stage1_time_ratio"), 0.30, "两阶段第一段历时比例 stage1_time_ratio", min_val=0.05, max_val=0.95
        )
        stage1_tau = _parse_float_param(
            payload.get("stage1_tau"), 0.30, "两阶段转折开度 stage1_tau", min_val=0.02, max_val=0.98
        )
        air_valve_enabled = _parse_bool_flag(payload.get("air_valve_enabled"), False)
        air_valve_set_fh_m = _parse_float_param(
            payload.get("air_valve_set_fh_m"), -1.5, "空气阀补气设定水头 air_valve_set_fh_m", min_val=-10.0, max_val=5.0
        )
        relief_valve_enabled = _parse_bool_flag(payload.get("relief_valve_enabled"), False)
        relief_set_fh_m = _parse_optional_float_param(
            payload.get("relief_set_fh_m"), "泄压阀开启水头 relief_set_fh_m", min_val=1.0, max_val=500.0
        )
        rated_pressure_m = _parse_optional_float_param(
            payload.get("rated_pressure_m"), "额定工作压力 rated_pressure_m", min_val=0.1, max_val=500.0
        )

        snap = self.state.snapshot()
        hyd_dyn = solve_hydraulics(
            snap.model, scenario=scen, condition="dynamic", mode=mode,
            _topo=snap.topo, _base_sdrs=snap.base_sdrs,
        )
        valve_wells = list_valve_wells(snap.model, hyd_dyn)
        screening = batch_screen_valve_segments(
            snap.model,
            hyd_dyn,
            terrain_bundle=snap.terrain_view,
            wh_params=wh_params,
            close_time_s=close_time_s,
            operation=operation,
            closure_mode=closure_mode,
            stage1_time_ratio=stage1_time_ratio,
            stage1_tau=stage1_tau,
            air_valve_enabled=air_valve_enabled,
            air_valve_set_fh_m=air_valve_set_fh_m,
            relief_valve_enabled=relief_valve_enabled,
            relief_set_fh_m=relief_set_fh_m,
            rated_pressure_m=rated_pressure_m,
        )
        self._send_json({
            "ok": True,
            "active_project_id": snap.project_id,
            "valve_wells": valve_wells,
            "screening": screening,
        })

    def _parse_water_hammer_sim_kwargs(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        wh_params = cfg.get("wh_params")
        if wh_params is not None and not isinstance(wh_params, dict):
            raise ValueError("水锤物理参数 wh_params 必须为 JSON 对象。")
        pump_params = cfg.get("pump_params")
        if pump_params is not None and not isinstance(pump_params, dict):
            raise ValueError("泵站参数 pump_params 必须为 JSON 对象。")

        raw_at = cfg.get("action_time_s")
        if raw_at is None:
            raw_at = cfg.get("close_time_s")
        action_time_s = _parse_float_param(raw_at, 3.0, "阀门启闭历时 action_time_s", min_val=0.0, max_val=600.0)
        operation = str(cfg.get("operation") or "close").strip().lower()
        closure_mode = str(cfg.get("closure_mode") or "linear").strip().lower()
        stage1_time_ratio = _parse_float_param(
            cfg.get("stage1_time_ratio"), 0.30, "两阶段第一段历时比例 stage1_time_ratio", min_val=0.05, max_val=0.95
        )
        stage1_tau = _parse_float_param(
            cfg.get("stage1_tau"), 0.30, "两阶段转折开度 stage1_tau", min_val=0.02, max_val=0.98
        )
        sim_duration_s = _parse_optional_float_param(
            cfg.get("sim_duration_s"), "仿真总时长 sim_duration_s", min_val=0.5, max_val=180.0
        )
        down_backpressure_hgl_m = _parse_optional_float_param(
            cfg.get("down_backpressure_hgl_m"), "下游背压水压标高 down_backpressure_hgl_m"
        )
        valve_headloss_m = _parse_optional_float_param(
            cfg.get("valve_headloss_m"), "阀口全开压损 valve_headloss_m", min_val=0.01, max_val=200.0
        )
        rated_pressure_m = _parse_optional_float_param(
            cfg.get("rated_pressure_m"), "额定工作压力 rated_pressure_m", min_val=0.1, max_val=500.0
        )
        air_valve_enabled = _parse_bool_flag(cfg.get("air_valve_enabled"), False)
        air_valve_set_fh_m = _parse_float_param(
            cfg.get("air_valve_set_fh_m"), -1.5, "空气阀补气设定水头 air_valve_set_fh_m", min_val=-10.0, max_val=5.0
        )
        relief_valve_enabled = _parse_bool_flag(cfg.get("relief_valve_enabled"), False)
        relief_set_fh_m = _parse_optional_float_param(
            cfg.get("relief_set_fh_m"), "泄压阀开启水头 relief_set_fh_m", min_val=1.0, max_val=500.0
        )
        compare_protection = _parse_bool_flag(cfg.get("compare_protection"), False)

        raw_pts = cfg.get("max_series_points")
        if raw_pts is None or (isinstance(raw_pts, str) and raw_pts.strip() == ""):
            max_series_points = 400
        else:
            if isinstance(raw_pts, bool):
                raise ValueError("参数 max_series_points 必须为正整数。")
            try:
                max_series_points = int(raw_pts)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"参数 max_series_points 无效：{raw_pts}") from exc
            max_series_points = max(40, min(2000, max_series_points))

        return {
            "wh_params": wh_params,
            "operation": operation,
            "action_time_s": action_time_s,
            "closure_mode": closure_mode,
            "stage1_time_ratio": stage1_time_ratio,
            "stage1_tau": stage1_tau,
            "sim_duration_s": sim_duration_s,
            "down_backpressure_hgl_m": down_backpressure_hgl_m,
            "valve_headloss_m": valve_headloss_m,
            "rated_pressure_m": rated_pressure_m,
            "air_valve_enabled": air_valve_enabled,
            "air_valve_set_fh_m": air_valve_set_fh_m,
            "relief_valve_enabled": relief_valve_enabled,
            "relief_set_fh_m": relief_set_fh_m,
            "pump_params": pump_params,
            "compare_protection": compare_protection,
            "max_series_points": max_series_points,
        }

    def _handle_water_hammer_simulate(self, payload: Dict[str, Any]) -> None:
        scen = payload.get("scenario")
        mode = str(payload.get("mode") or "check").strip().lower()
        up_raw = payload.get("up_valve_idx")
        if up_raw is None or (isinstance(up_raw, str) and not up_raw.strip()):
            up_raw = payload.get("up_valve_number")
        down_raw = payload.get("down_valve_idx")
        if down_raw is None or (isinstance(down_raw, str) and not down_raw.strip()):
            down_raw = payload.get("down_valve_number")

        if up_raw is None or (isinstance(up_raw, str) and not up_raw.strip()):
            raise ValueError("缺少必要参数 up_valve_idx（请指定上游阀门井索引或节点编号）。")
        if down_raw is None or (isinstance(down_raw, str) and not down_raw.strip()):
            raise ValueError("缺少必要参数 down_valve_idx（请指定下游阀门井索引或节点编号）。")

        sim_kwargs = self._parse_water_hammer_sim_kwargs(payload)
        snap = self.state.snapshot()
        hyd_dyn = solve_hydraulics(
            snap.model, scenario=scen, condition="dynamic", mode=mode,
            _topo=snap.topo, _base_sdrs=snap.base_sdrs,
        )
        simulation = run_valve_water_hammer_moc(
            snap.model,
            hyd_dyn,
            up_valve_idx=up_raw,
            down_valve_idx=down_raw,
            terrain_bundle=snap.terrain_view,
            **sim_kwargs,
        )
        self._send_json({
            "ok": True,
            "active_project_id": snap.project_id,
            "simulation": simulation,
        })

    def _handle_water_hammer_min_close_time(self, payload: Dict[str, Any]) -> None:
        scen = payload.get("scenario")
        mode = str(payload.get("mode") or "check").strip().lower()
        up_raw = payload.get("up_valve_idx")
        if up_raw is None or (isinstance(up_raw, str) and not up_raw.strip()):
            up_raw = payload.get("up_valve_number")
        down_raw = payload.get("down_valve_idx")
        if down_raw is None or (isinstance(down_raw, str) and not down_raw.strip()):
            down_raw = payload.get("down_valve_number")

        if up_raw is None or (isinstance(up_raw, str) and not up_raw.strip()):
            raise ValueError("缺少必要参数 up_valve_idx（请指定上游阀门井索引或节点编号）。")
        if down_raw is None or (isinstance(down_raw, str) and not down_raw.strip()):
            raise ValueError("缺少必要参数 down_valve_idx（请指定下游阀门井索引或节点编号）。")

        wh_params = payload.get("wh_params")
        if wh_params is not None and not isinstance(wh_params, dict):
            raise ValueError("水锤物理参数 wh_params 必须为 JSON 对象。")
        pump_params = payload.get("pump_params")
        if pump_params is not None and not isinstance(pump_params, dict):
            raise ValueError("泵站参数 pump_params 必须为 JSON 对象。")

        t_fast_s = _parse_float_param(payload.get("t_fast_s"), 0.5, "快速基准关阀时间 t_fast_s", min_val=0.05, max_val=30.0)
        max_time_s = _parse_float_param(payload.get("max_time_s"), 120.0, "最大搜索关阀时间 max_time_s", min_val=1.0, max_val=600.0)
        stage1_time_ratio = _parse_float_param(
            payload.get("stage1_time_ratio"), 0.30, "两阶段第一段历时比例 stage1_time_ratio", min_val=0.05, max_val=0.95
        )
        stage1_tau = _parse_float_param(
            payload.get("stage1_tau"), 0.30, "两阶段转折开度 stage1_tau", min_val=0.02, max_val=0.98
        )
        down_backpressure_hgl_m = _parse_optional_float_param(
            payload.get("down_backpressure_hgl_m"), "下游背压水压标高 down_backpressure_hgl_m"
        )
        valve_headloss_m = _parse_optional_float_param(
            payload.get("valve_headloss_m"), "阀口全开压损 valve_headloss_m", min_val=0.01, max_val=200.0
        )
        rated_pressure_m = _parse_optional_float_param(
            payload.get("rated_pressure_m"), "额定工作压力 rated_pressure_m", min_val=0.1, max_val=500.0
        )
        air_valve_enabled = _parse_bool_flag(payload.get("air_valve_enabled"), False)
        air_valve_set_fh_m = _parse_float_param(
            payload.get("air_valve_set_fh_m"), -1.5, "空气阀补气设定水头 air_valve_set_fh_m", min_val=-10.0, max_val=5.0
        )
        relief_valve_enabled = _parse_bool_flag(payload.get("relief_valve_enabled"), False)
        relief_set_fh_m = _parse_optional_float_param(
            payload.get("relief_set_fh_m"), "泄压阀开启水头 relief_set_fh_m", min_val=1.0, max_val=500.0
        )

        snap = self.state.snapshot()
        hyd_dyn = solve_hydraulics(
            snap.model, scenario=scen, condition="dynamic", mode=mode,
            _topo=snap.topo, _base_sdrs=snap.base_sdrs,
        )
        result = solve_min_closing_time(
            snap.model,
            hyd_dyn,
            up_valve_idx=up_raw,
            down_valve_idx=down_raw,
            terrain_bundle=snap.terrain_view,
            wh_params=wh_params,
            t_fast_s=t_fast_s,
            max_time_s=max_time_s,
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
        self._send_json({
            "ok": True,
            "active_project_id": snap.project_id,
            "result": result,
        })

    def _handle_water_hammer_network_min_close_time(self, payload: Dict[str, Any]) -> None:
        scen = payload.get("scenario")
        mode = str(payload.get("mode") or "check").strip().lower()
        wh_params = payload.get("wh_params")
        if wh_params is not None and not isinstance(wh_params, dict):
            raise ValueError("水锤物理参数 wh_params 必须为 JSON 对象。")

        t_fast_s = _parse_float_param(payload.get("t_fast_s"), 0.5, "快速基准关阀时间 t_fast_s", min_val=0.05, max_val=30.0)
        max_time_s = _parse_float_param(payload.get("max_time_s"), 120.0, "最大搜索关阀时间 max_time_s", min_val=1.0, max_val=600.0)
        stage1_time_ratio = _parse_float_param(
            payload.get("stage1_time_ratio"), 0.30, "两阶段第一段历时比例 stage1_time_ratio", min_val=0.05, max_val=0.95
        )
        stage1_tau = _parse_float_param(
            payload.get("stage1_tau"), 0.30, "两阶段转折开度 stage1_tau", min_val=0.02, max_val=0.98
        )
        rated_pressure_m = _parse_optional_float_param(
            payload.get("rated_pressure_m"), "额定工作压力 rated_pressure_m", min_val=0.1, max_val=500.0
        )
        air_valve_enabled = _parse_bool_flag(payload.get("air_valve_enabled"), False)
        air_valve_set_fh_m = _parse_float_param(
            payload.get("air_valve_set_fh_m"), -1.5, "空气阀补气设定水头 air_valve_set_fh_m", min_val=-10.0, max_val=5.0
        )
        relief_valve_enabled = _parse_bool_flag(payload.get("relief_valve_enabled"), False)
        relief_set_fh_m = _parse_optional_float_param(
            payload.get("relief_set_fh_m"), "泄压阀开启水头 relief_set_fh_m", min_val=1.0, max_val=500.0
        )

        snap = self.state.snapshot()
        hyd_dyn = solve_hydraulics(
            snap.model, scenario=scen, condition="dynamic", mode=mode,
            _topo=snap.topo, _base_sdrs=snap.base_sdrs,
        )
        result = solve_network_min_closing_time(
            snap.model,
            hyd_dyn,
            terrain_bundle=snap.terrain_view,
            wh_params=wh_params,
            t_fast_s=t_fast_s,
            max_time_s=max_time_s,
            stage1_time_ratio=stage1_time_ratio,
            stage1_tau=stage1_tau,
            air_valve_enabled=air_valve_enabled,
            air_valve_set_fh_m=air_valve_set_fh_m,
            relief_valve_enabled=relief_valve_enabled,
            relief_set_fh_m=relief_set_fh_m,
            rated_pressure_m=rated_pressure_m,
        )
        self._send_json({
            "ok": True,
            "active_project_id": snap.project_id,
            "result": result,
        })

    def _handle_export_water_hammer_report(self, payload: Dict[str, Any]) -> None:
        scen = payload.get("scenario")
        mode = str(payload.get("mode") or "check").strip().lower()
        fmt = str(payload.get("format") or "xlsx").strip().lower()
        if fmt not in ("xlsx", "json"):
            raise ValueError(f"不支持的水锤计算书导出格式 '{fmt}'，仅支持 xlsx 或 json。")

        include_batch = _parse_bool_flag(payload.get("include_batch_summary"), True)
        raw_sim_cfg = payload.get("simulation_config")
        if raw_sim_cfg is not None and not isinstance(raw_sim_cfg, dict):
            raise ValueError("参数 simulation_config 必须为 JSON 对象。")

        sim_cfg: Dict[str, Any] = dict(raw_sim_cfg or {})
        # 兼容将部分仿真参数放在顶层 payload 的调用方式
        for k in (
            "up_valve_idx", "up_valve_number", "down_valve_idx", "down_valve_number",
            "operation", "action_time_s", "close_time_s", "closure_mode",
            "stage1_time_ratio", "stage1_tau", "sim_duration_s",
            "down_backpressure_hgl_m", "valve_headloss_m", "rated_pressure_m",
            "air_valve_enabled", "air_valve_set_fh_m", "relief_valve_enabled",
            "relief_set_fh_m", "compare_protection", "wh_params", "pump_params",
            "max_series_points",
        ):
            if k not in sim_cfg and payload.get(k) is not None:
                sim_cfg[k] = payload[k]

        sim_kwargs = self._parse_water_hammer_sim_kwargs(sim_cfg)
        snap = self.state.snapshot()
        hyd_dyn = solve_hydraulics(
            snap.model, scenario=scen, condition="dynamic", mode=mode,
            _topo=snap.topo, _base_sdrs=snap.base_sdrs,
        )

        up_raw = sim_cfg.get("up_valve_idx")
        if up_raw is None or (isinstance(up_raw, str) and not up_raw.strip()):
            up_raw = sim_cfg.get("up_valve_number")
        down_raw = sim_cfg.get("down_valve_idx")
        if down_raw is None or (isinstance(down_raw, str) and not down_raw.strip()):
            down_raw = sim_cfg.get("down_valve_number")

        batch_screening: Optional[Dict[str, Any]] = None
        if up_raw is None and down_raw is None:
            # 未显式指定阀间段时，自动选取全网最高风险阀间水锤段
            batch_screening = batch_screen_valve_segments(
                snap.model,
                hyd_dyn,
                terrain_bundle=snap.terrain_view,
                wh_params=sim_kwargs["wh_params"],
                close_time_s=sim_kwargs["action_time_s"],
                operation=sim_kwargs["operation"],
                closure_mode=sim_kwargs["closure_mode"],
                stage1_time_ratio=sim_kwargs["stage1_time_ratio"],
                stage1_tau=sim_kwargs["stage1_tau"],
                air_valve_enabled=sim_kwargs["air_valve_enabled"],
                air_valve_set_fh_m=sim_kwargs["air_valve_set_fh_m"],
                relief_valve_enabled=sim_kwargs["relief_valve_enabled"],
                relief_set_fh_m=sim_kwargs["relief_set_fh_m"],
            )
            segs = batch_screening.get("segments") or []
            if not segs:
                all_segs = extract_valve_well_segments(
                    snap.model, hyd_dyn, wh_params=sim_kwargs["wh_params"], terrain_bundle=snap.terrain_view
                )
                if not all_segs:
                    raise ValueError("当前管网未识别到有效的相邻阀门井水锤计算段，无法生成水锤计算书。")
                up_raw = all_segs[0]["up_valve_idx"]
                down_raw = all_segs[0]["down_valve_idx"]
            else:
                up_raw = segs[0]["up_valve_idx"]
                down_raw = segs[0]["down_valve_idx"]
        elif up_raw is None or down_raw is None:
            raise ValueError("请同时指定上游阀门井（up_valve_idx）与下游阀门井（down_valve_idx），或均留空由系统自动选取最高风险阀间段。")

        simulation = run_valve_water_hammer_moc(
            snap.model,
            hyd_dyn,
            up_valve_idx=up_raw,
            down_valve_idx=down_raw,
            terrain_bundle=snap.terrain_view,
            **sim_kwargs,
        )

        if include_batch and batch_screening is None:
            batch_screening = batch_screen_valve_segments(
                snap.model,
                hyd_dyn,
                terrain_bundle=snap.terrain_view,
                wh_params=sim_kwargs["wh_params"],
                close_time_s=sim_kwargs["action_time_s"],
                operation=sim_kwargs["operation"],
                closure_mode=sim_kwargs["closure_mode"],
                stage1_time_ratio=sim_kwargs["stage1_time_ratio"],
                stage1_tau=sim_kwargs["stage1_tau"],
                air_valve_enabled=sim_kwargs["air_valve_enabled"],
                air_valve_set_fh_m=sim_kwargs["air_valve_set_fh_m"],
                relief_valve_enabled=sim_kwargs["relief_valve_enabled"],
                relief_set_fh_m=sim_kwargs["relief_set_fh_m"],
            )
        elif not include_batch:
            batch_screening = None

        include_min_close_time = _parse_bool_flag(payload.get("include_min_close_time"), include_batch)
        network_min_time: Optional[Dict[str, Any]] = None
        if include_batch and include_min_close_time:
            network_min_time = solve_network_min_closing_time(
                snap.model,
                hyd_dyn,
                terrain_bundle=snap.terrain_view,
                wh_params=sim_kwargs["wh_params"],
                stage1_time_ratio=sim_kwargs["stage1_time_ratio"],
                stage1_tau=sim_kwargs["stage1_tau"],
                air_valve_enabled=sim_kwargs["air_valve_enabled"],
                air_valve_set_fh_m=sim_kwargs["air_valve_set_fh_m"],
                relief_valve_enabled=sim_kwargs["relief_valve_enabled"],
                relief_set_fh_m=sim_kwargs["relief_set_fh_m"],
                rated_pressure_m=sim_kwargs["rated_pressure_m"],
            )

        seg = simulation.get("segment") or {}
        up_safe = _safe_name(str(seg.get("up_valve_number") or "UP"), "UP")
        down_safe = _safe_name(str(seg.get("down_valve_number") or "DOWN"), "DOWN")
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = self.state.exports_dir / f"{snap.file_prefix}_水锤计算书_{up_safe}_{down_safe}_{ts}.{fmt}"

        res = export_water_hammer_report(
            simulation,
            fmt=fmt,
            output_path=out_path,
            project_name=snap.project_name,
            project_prefix=snap.file_prefix,
            baseline_hash=snap.baseline_hash,
            batch_screening=batch_screening,
            network_min_time=network_min_time,
            scenario=scen if isinstance(scen, dict) else None,
            mode=mode,
            exports_dir=self.state.exports_dir,
        )
        res["download_url"] = f"/exports/{quote(res['file_name'])}"
        self._send_json(res)

    # -------------------------------------------------------------------------
    # 片区导入 & 方案持久化 API
    # -------------------------------------------------------------------------
    def _handle_import_zones(self, payload: Dict[str, Any]) -> None:
        layer_name = payload.get("layer_name")
        scen = payload.get("scenario")
        snap = self.state.snapshot()
        if payload.get("content_base64"):
            res = import_zones_from_payload(
                filename=str(payload.get("filename") or ""),
                content_base64=str(payload.get("content_base64") or ""),
                bundle=snap.bundle,
                layer_name=layer_name,
                scenario=scen,
            )
        elif payload.get("file_path"):
            res = import_zones_from_file(
                file_path=str(payload["file_path"]),
                bundle=snap.bundle,
                layer_name=layer_name,
                scenario=scen,
            )
        else:
            raise ValueError("请上传文件（提供 filename 与 content_base64）或指定本地 file_path。")

        self._send_json({
            "ok": True,
            "custom_zones": res["custom_zones"],
            "stats": res["stats"],
        })

    def _handle_save_scenario(self, payload: Dict[str, Any]) -> None:
        raw_scen = payload.get("scenario")
        if raw_scen is None:
            raw_scen = {k: v for k, v in payload.items() if k != "name"}
        if not isinstance(raw_scen, dict):
            raise ValueError("待保存的调参方案 scenario 必须为对象。")

        snap = self.state.snapshot()
        scen = dict(raw_scen)
        name_raw = payload.get("name") or scen.get("name") or f"调参方案_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        safe = _safe_name(str(name_raw), f"调参方案_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
        if safe.lower().endswith(".json"):
            safe = safe[:-5]
        scen["name"] = safe
        scen["baseline_hash"] = scen.get("baseline_hash") or payload.get("baseline_hash") or snap.baseline_hash
        scen["project_id"] = snap.project_id
        if not scen.get("condition") and payload.get("condition") in ("dynamic", "static"):
            scen["condition"] = payload["condition"]
        if not scen.get("mode") and payload.get("mode") in ("check", "design"):
            scen["mode"] = payload["mode"]
        saved_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        scen["saved_at"] = saved_at

        target = (self.state.scenarios_dir / f"{safe}.json").resolve()
        if not _is_within_dir(target, self.state.scenarios_dir):
            raise ValueError("方案名称包含非法路径字符，已拒绝保存。")

        target.write_text(json.dumps(scen, ensure_ascii=False, indent=2), encoding="utf-8")
        self._send_json({
            "ok": True,
            "name": safe,
            "file_name": target.name,
            "file_path": str(target),
            "saved_at": saved_at,
            "baseline_hash": scen["baseline_hash"],
        })

    def _handle_list_scenarios(self) -> None:
        snap = self.state.snapshot()
        items: List[Dict[str, Any]] = []
        sdir = self.state.scenarios_dir
        if sdir.is_dir():
            files = sorted(sdir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            for fp in files:
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                items.append({
                    "name": fp.stem,
                    "file_name": fp.name,
                    "saved_at": data.get("saved_at") or datetime.fromtimestamp(fp.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    "baseline_hash": data.get("baseline_hash", ""),
                    "hash_match": (data.get("baseline_hash") == snap.baseline_hash),
                    "size_kb": round(fp.stat().st_size / 1024.0, 2),
                })
        self._send_json({
            "ok": True,
            "active_project_id": snap.project_id,
            "baseline_hash": snap.baseline_hash,
            "scenarios": items,
        })

    def _handle_get_scenario(self, raw_name: str) -> None:
        if not raw_name:
            raise ValueError("请指定要读取的方案名称。")
        fname = raw_name if raw_name.lower().endswith(".json") else f"{raw_name}.json"
        target = (self.state.scenarios_dir / fname).resolve()
        if not _is_within_dir(target, self.state.scenarios_dir):
            raise ValueError("非法方案名称路径，禁止跨目录访问。")
        if not target.is_file():
            raise FileNotFoundError(f"未找到已保存的调参方案：{raw_name}")
        data = json.loads(target.read_text(encoding="utf-8"))
        self._send_json({
            "ok": True,
            "name": target.stem,
            "scenario": data,
        })

    def _handle_save_project_state(self, payload: Dict[str, Any]) -> None:
        scen = payload.get("scenario")
        if scen is None:
            scen = {
                k: v
                for k, v in payload.items()
                if k in (
                    "global_params",
                    "param_overrides",
                    "pipe_overrides",
                    "node_prvs",
                    "prv_overrides",
                    "node_hh_overrides",
                    "zone_names",
                    "custom_zones",
                    "baseline_hash",
                )
            }
        scen = _attach_top_level_baseline_hash(payload, scen)
        res = self.state.save_project_state(
            scenario=scen,
            solve_mode=payload.get("solve_mode") or payload.get("mode"),
            condition=payload.get("condition"),
            profile_target_idx=payload.get("profile_target_idx"),
            note=payload.get("note"),
        )
        self._send_json(res)

    # -------------------------------------------------------------------------
    # 3D/2D 高清卫星底图 API
    # -------------------------------------------------------------------------
    def _handle_basemap_status(self) -> None:
        snap = self.state.snapshot()
        res = get_basemap_cache_status(
            cache_root=self.state.basemap_cache_dir,
            project_id=snap.project_id,
            bundle=snap.bundle,
        )
        res["tile_root_rel"] = _to_portable_path(snap.bundle_path.parent / "basemap_tiles")
        self._send_json(res)

    def _handle_basemap_image(self) -> None:
        snap = self.state.snapshot()
        img_path = get_project_cache_dir(self.state.basemap_cache_dir, snap.project_id) / "basemap.jpg"
        if not img_path.is_file():
            self._send_error_json("当前工程尚未缓存卫星底图，请先在「底图配置」中拉取或导入。", status=HTTPStatus.NOT_FOUND)
            return
        self._send_bytes(
            img_path.read_bytes(),
            "image/jpeg",
            status=HTTPStatus.OK,
            extra_headers={"Cache-Control": "no-cache"},
        )

    def _handle_basemap_dem(self) -> None:
        snap = self.state.snapshot()
        dem_data = get_or_build_basemap_dem(
            bundle=snap.bundle,
            cache_root=self.state.basemap_cache_dir,
            project_id=snap.project_id,
        )
        payload = {"ok": True}
        payload.update(dem_data)
        self._send_json(payload)

    def _handle_basemap_ovmap_parse(self, payload: Dict[str, Any]) -> None:
        filename = str(payload.get("filename") or "custom.ovmap").strip()
        raw_bytes = _decode_base64_payload(payload.get("content_base64"), ".ovmap 图源文件")
        if len(raw_bytes) > 16 * 1024 * 1024:
            raise ValueError(".ovmap 文件过大（上限 16 MB），请检查上传文件是否正确。")
        parsed = parse_ovmap(raw_bytes)
        parsed["filename"] = filename
        self._send_json(parsed)

    def _handle_basemap_fetch(self, payload: Dict[str, Any]) -> None:
        snap = self.state.snapshot()
        source = str(payload.get("source") or "esri").strip().lower()
        zoom = payload.get("zoom", "auto")
        central_meridian = payload.get("central_meridian", 105.0)
        custom_url = str(payload.get("custom_url") or "").strip()
        gcj02 = _parse_bool_flag(payload.get("gcj02"), False)
        ovmap_source = payload.get("ovmap_source") if isinstance(payload.get("ovmap_source"), dict) else None
        bounds = payload.get("bounds")
        max_dim = payload.get("max_dim")
        tile_root_dir = snap.bundle_path.parent / "basemap_tiles"

        res = fetch_online_basemap(
            bundle=snap.bundle,
            cache_root=self.state.basemap_cache_dir,
            project_id=snap.project_id,
            source=source,
            zoom=zoom,
            central_meridian_deg=float(central_meridian) if central_meridian not in (None, "") else 105.0,
            custom_url=custom_url,
            gcj02=gcj02,
            ovmap_source=ovmap_source,
            bounds=bounds if isinstance(bounds, list) and len(bounds) == 4 else None,
            max_dim=int(max_dim) if max_dim not in (None, "") else None,
            tile_root_dir=tile_root_dir,
            tile_rel_base=BASE_DIR,
        )
        # 同步生成/刷新全区域连续 3D 高程格网缓存
        dem_bounds = (res.get("meta") or {}).get("bounds")
        get_or_build_basemap_dem(
            bundle=snap.bundle,
            cache_root=self.state.basemap_cache_dir,
            project_id=snap.project_id,
            bounds=dem_bounds,
            force_rebuild=True,
        )
        ts = re.sub(r"[^0-9]", "", str((res.get("meta") or {}).get("updated_at") or ""))[:14]
        res["dem_url"] = f"/api/basemap/dem?v={ts}"
        self._send_json(res)

    def _handle_basemap_upload(self, payload: Dict[str, Any]) -> None:
        snap = self.state.snapshot()
        filename = str(payload.get("filename") or "local_basemap.tif").strip()
        image_b64 = str(payload.get("image_base64") or "")
        worldfile_text = payload.get("worldfile_text")
        bounds = payload.get("bounds")
        central_meridian = payload.get("central_meridian", 105.0)
        raw_bytes = decode_base64_image(image_b64)
        if len(raw_bytes) > 64 * 1024 * 1024:
            raise ValueError("上传的影像文件过大（解码后上限 64 MB），请先裁剪或适当降采样后重试。")

        proj_hint: Optional[List[float]] = None
        try:
            proj_hint = compute_recommended_bounds(snap.bundle)
        except Exception:
            proj_hint = None

        res = import_geotiff_basemap(
            cache_root=self.state.basemap_cache_dir,
            project_id=snap.project_id,
            filename=filename,
            image_bytes=raw_bytes,
            worldfile_text=str(worldfile_text) if worldfile_text else None,
            bounds=bounds if isinstance(bounds, list) and len(bounds) == 4 else None,
            central_meridian_deg=float(central_meridian) if central_meridian not in (None, "") else 105.0,
            project_bounds_hint=proj_hint,
        )
        # 同步生成/刷新全区域连续 3D 高程格网缓存
        dem_bounds = (res.get("meta") or {}).get("bounds")
        get_or_build_basemap_dem(
            bundle=snap.bundle,
            cache_root=self.state.basemap_cache_dir,
            project_id=snap.project_id,
            bounds=dem_bounds,
            force_rebuild=True,
        )
        ts = re.sub(r"[^0-9]", "", str((res.get("meta") or {}).get("updated_at") or ""))[:14]
        res["dem_url"] = f"/api/basemap/dem?v={ts}"
        self._send_json(res)

    def _handle_basemap_clear(self, payload: Dict[str, Any]) -> None:
        clear_tiles = _parse_bool_flag(payload.get("clear_tiles"), False) if isinstance(payload, dict) else False
        snap = self.state.snapshot()
        tile_root_dir = snap.bundle_path.parent / "basemap_tiles"
        res = clear_basemap_cache(
            cache_root=self.state.basemap_cache_dir,
            project_id=snap.project_id,
            tile_root_dir=tile_root_dir,
            clear_tiles=clear_tiles,
        )
        self._send_json(res)


def create_server(
    host: str = "127.0.0.1",
    port: int = 18765,
    max_port: int = 18780,
    bundle_path: Path = DATA_BUNDLE_PATH,
    web_dir: Path = WEB_DIR,
    exports_dir: Path = EXPORTS_DIR,
    projects_dir: Optional[Path] = None,
    scan_root: Optional[Path] = None,
) -> Tuple[WorkbenchThreadingServer, int]:
    """创建本地工作台服务；若指定端口（>0）被占用则自动顺延至 max_port。"""
    state = WorkbenchState(
        bundle_path=bundle_path,
        web_dir=web_dir,
        exports_dir=exports_dir,
        projects_dir=projects_dir,
        scan_root=scan_root,
    )
    if port == 0:
        srv = WorkbenchThreadingServer((host, 0), state)
        return srv, int(srv.server_address[1])

    last_err: Optional[OSError] = None
    for cand_port in range(port, max(port, max_port) + 1):
        try:
            srv = WorkbenchThreadingServer((host, cand_port), state)
            return srv, cand_port
        except OSError as exc:
            last_err = exc
    raise RuntimeError(f"端口 {port}~{max_port} 均已被占用，无法启动 3D 水力工作台：{last_err}")


def main() -> None:
    parser = argparse.ArgumentParser(description="3D 水力工作台 v1.7 多项目本地服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=18765, help="起始监听端口（默认 18765，占用时自动顺延至 18780）")
    parser.add_argument(
        "--scan-dir",
        default=None,
        help="自动扫描其他 V2 项目目录的根目录（默认扫描工作台所在目录的同级父目录）",
    )
    parser.add_argument("--open-browser", action="store_true", help="启动后延时 1 秒自动打开默认浏览器")
    args = parser.parse_args()

    scan_root = Path(args.scan_dir) if args.scan_dir else None
    srv, actual_port = create_server(host=args.host, port=args.port, scan_root=scan_root)
    url = f"http://{args.host}:{actual_port}/"
    snap = srv.state.snapshot()
    print("=" * 68, flush=True)
    print(f"  {snap.project_name} 本地服务已启动", flush=True)
    print(f"  访问地址: {url}", flush=True)
    print(f"  活跃项目: {snap.project_id} | 基准指纹: {snap.baseline_hash}", flush=True)
    print(f"  扫描目录: {srv.state.scan_root}", flush=True)
    print(f"  导出目录: {srv.state.exports_dir}", flush=True)
    print("  按 Ctrl+C 可安全关闭服务。", flush=True)
    print("=" * 68, flush=True)

    if args.open_browser:
        def _open() -> None:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        threading.Timer(1.0, _open).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[工作台服务] 收到停止信号，正在安全关闭...", flush=True)
    finally:
        srv.server_close()
        print("[工作台服务] 已退出。", flush=True)


if __name__ == "__main__":
    main()
