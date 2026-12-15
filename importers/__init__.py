"""供水管网 3D 水力工作台 — 外部边界导入模块包（DXF / GeoJSON / DWG 原坐标闭合曲线划片区）。

同时统一导出交接契约 v2.0 门禁（与 water-pipe-hydraulics 技能包 v3 的
``scripts/validate_handoff.py`` 100% 同源），供 build_workbench_bundle.py 与 server.py 复用。

说明：门禁模块 ``handoff_validator`` 为零重依赖纯标准库实现，因此在包初始化时立即导入；
片区导入器依赖 ``ezdxf`` / ``shapely``，改为惰性导入（PEP 562 ``__getattr__``），
既保持 ``from importers import import_zones_from_file`` 的既有调用方式不变，
又保证 ``build_workbench_bundle.py`` 的契约门禁在未装 CAD/几何库时仍可独立工作。
"""

from .handoff_validator import (  # noqa: F401
    CONTRACT_VERSION,
    format_report_text,
    print_report,
    validate_handoff_model,
)

_ZONE_EXPORTS = frozenset({
    "assign_nodes_to_zones",
    "extract_closed_polylines_from_dwg",
    "import_zones_from_dxf",
    "import_zones_from_file",
    "import_zones_from_json",
    "import_zones_from_payload",
})

__all__ = [
    "CONTRACT_VERSION",
    "assign_nodes_to_zones",
    "extract_closed_polylines_from_dwg",
    "format_report_text",
    "import_zones_from_dxf",
    "import_zones_from_json",
    "import_zones_from_file",
    "import_zones_from_payload",
    "print_report",
    "validate_handoff_model",
]


def __getattr__(name):
    """惰性代理片区导入器符号（首次访问时才导入 ezdxf / shapely）。"""
    if name in _ZONE_EXPORTS:
        import importlib

        _module = importlib.import_module(__name__ + ".zone_boundary_importer")
        value = getattr(_module, name)
        globals()[name] = value
        return value
    raise AttributeError("module %r has no attribute %r" % (__name__, name))


def __dir__():
    return sorted(set(globals()) | _ZONE_EXPORTS)
