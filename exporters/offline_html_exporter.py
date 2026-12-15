"""单文件离线分享 HTML 导出器。

将 web/ 前端全部静态资源（HTML/CSS/Three.js/OrbitControls/solver.js/app.js）
与当前 workbench_bundle 及调参 scenario 内联打包为单个独立 .html 文件，
支持直接双击 file:// 零外网、零后端完整交互浏览。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from . import validate_scenario_baseline_hash

WORKBENCH_DIR = Path(__file__).resolve().parent.parent
DEFAULT_WEB_DIR = WORKBENCH_DIR / "web"
DEFAULT_EXPORTS_DIR = WORKBENCH_DIR / "exports"

REQUIRED_WEB_ASSETS = (
    "index.html",
    "styles.css",
    "vendor/three.min.js",
    "vendor/OrbitControls.js",
    "solver.js",
    "app.js",
)


def _escape_script_close(text: str) -> str:
    """防止内联 JS 或 JSON 字符串中出现 </script> 提前截断 HTML 脚本块。"""
    return re.sub(r"</script", r"<\/script", text, flags=re.IGNORECASE)


def _escape_style_close(text: str) -> str:
    return re.sub(r"</style", r"<\/style", text, flags=re.IGNORECASE)


def export_offline_html(
    bundle: Dict[str, Any],
    scenario: Optional[Dict[str, Any]] = None,
    condition: str = "dynamic",
    mode: str = "check",
    output_html: Optional[Path] = None,
    web_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """将工作台前端与当前数据包/方案内联打包为单文件离线 HTML。"""
    if condition not in ("dynamic", "static"):
        raise ValueError(f"不支持的工况 condition='{condition}'，仅支持 'dynamic' 或 'static'。")
    if mode not in ("check", "design"):
        raise ValueError(f"不支持的模式 mode='{mode}'，仅支持 'check' 或 'design'。")

    bundle_hash = validate_scenario_baseline_hash(bundle, scenario, require_explicit=False)
    scen_out: Dict[str, Any] = dict(scenario) if isinstance(scenario, dict) else {}
    scen_out["baseline_hash"] = bundle_hash

    wdir = Path(web_dir) if web_dir is not None else DEFAULT_WEB_DIR
    if not wdir.is_dir():
        raise FileNotFoundError(
            f"前端静态目录尚未就绪（未找到 {wdir}），无法生成单文件离线 HTML，请确认前端页面已构建完成。"
        )

    missing = [rel for rel in REQUIRED_WEB_ASSETS if not (wdir / rel).is_file()]
    if missing:
        raise FileNotFoundError(
            f"前端离线打包缺少必要静态文件（位于 {wdir}）：{', '.join(missing)}，请待前端资源补齐后重试。"
        )

    index_html = (wdir / "index.html").read_text(encoding="utf-8")
    styles_css = _escape_style_close((wdir / "styles.css").read_text(encoding="utf-8"))
    three_js = _escape_script_close((wdir / "vendor/three.min.js").read_text(encoding="utf-8"))
    orbit_js = _escape_script_close((wdir / "vendor/OrbitControls.js").read_text(encoding="utf-8"))
    solver_js = _escape_script_close((wdir / "solver.js").read_text(encoding="utf-8"))
    app_js = _escape_script_close((wdir / "app.js").read_text(encoding="utf-8"))

    exported_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    bundle_json = _escape_script_close(json.dumps(bundle, ensure_ascii=False, separators=(",", ":")))
    scen_json = _escape_script_close(json.dumps(scen_out, ensure_ascii=False, separators=(",", ":")))
    opts_json = _escape_script_close(
        json.dumps(
            {
                "condition": condition,
                "mode": mode,
                "baseline_hash": bundle_hash,
                "exported_at": exported_at,
                "runtime_mode": "offline_html",
            },
            ensure_ascii=False,
        )
    )

    payload_script = (
        "<script>\n"
        "window.__OFFLINE_MODE__ = true;\n"
        f"window.__OFFLINE_EXPORTED_AT__ = {json.dumps(exported_at, ensure_ascii=False)};\n"
        f"window.__OFFLINE_OPTIONS__ = {opts_json};\n"
        f"window.__OFFLINE_BUNDLE__ = {bundle_json};\n"
        f"window.__OFFLINE_SCENARIO__ = {scen_json};\n"
        "</script>"
    )

    html = index_html

    # 1. 内联 CSS
    css_pattern = re.compile(
        r'<link\b[^>]*rel=["\']stylesheet["\'][^>]*href=["\'](?:\./)?styles\.css(?:\?[^"\']*)?["\'][^>]*/?>',
        re.IGNORECASE,
    )
    css_pattern_alt = re.compile(
        r'<link\b[^>]*href=["\'](?:\./)?styles\.css(?:\?[^"\']*)?["\'][^>]*rel=["\']stylesheet["\'][^>]*/?>',
        re.IGNORECASE,
    )
    style_tag = f"<style>\n{styles_css}\n</style>"
    if css_pattern.search(html):
        html = css_pattern.sub(lambda _: style_tag, html, count=1)
    elif css_pattern_alt.search(html):
        html = css_pattern_alt.sub(lambda _: style_tag, html, count=1)
    elif "</head>" in html.lower():
        html = re.sub(r"</head>", lambda _: f"{style_tag}\n</head>", html, count=1, flags=re.IGNORECASE)
    else:
        html = style_tag + "\n" + html

    # 2. 内联各外部 JS 脚本（同时在 solver.js 前注入离线数据对象）
    js_replacements = [
        ("vendor/three.min.js", f"<script>\n{three_js}\n</script>"),
        ("vendor/OrbitControls.js", f"<script>\n{orbit_js}\n</script>"),
        ("solver.js", f"{payload_script}\n<script>\n{solver_js}\n</script>"),
        ("app.js", f"<script>\n{app_js}\n</script>"),
    ]
    payload_injected = False
    for rel_src, replacement in js_replacements:
        pat = re.compile(
            rf'<script\b[^>]*src=["\'](?:\./)?{re.escape(rel_src)}(?:\?[^"\']*)?["\'][^>]*>\s*</script>',
            re.IGNORECASE,
        )
        if pat.search(html):
            html = pat.sub(lambda _, rep=replacement: rep, html, count=1)
            if rel_src == "solver.js":
                payload_injected = True
        else:
            # 若 index.html 写法不同未匹配到，则兜底插入到 </body> 前
            if rel_src == "solver.js":
                payload_injected = True
            if re.search(r"</body>", html, flags=re.IGNORECASE):
                html = re.sub(r"</body>", lambda _, rep=replacement: f"{rep}\n</body>", html, count=1, flags=re.IGNORECASE)
            else:
                html += "\n" + replacement

    if not payload_injected:
        if re.search(r"</head>", html, flags=re.IGNORECASE):
            html = re.sub(r"</head>", lambda _: f"{payload_script}\n</head>", html, count=1, flags=re.IGNORECASE)
        else:
            html = payload_script + "\n" + html

    if output_html is None:
        DEFAULT_EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = DEFAULT_EXPORTS_DIR / f"山区示范村_3D水力工作台_离线分享版_{ts}.html"
    else:
        out_path = Path(output_html)
        out_path.parent.mkdir(parents=True, exist_ok=True)

    out_path.write_text(html, encoding="utf-8")
    size_kb = round(out_path.stat().st_size / 1024.0, 2)

    return {
        "ok": True,
        "file_path": str(out_path.resolve()),
        "file_name": out_path.name,
        "size_kb": size_kb,
        "baseline_hash": bundle_hash,
        "exported_at": exported_at,
    }
