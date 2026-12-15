#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""3D 水力工作台交接契约 v2.0 硬门禁校验脚本（零重依赖）。

两种使用方式：

1) Python 模块导入::

       from validate_handoff import validate_handoff_model
       report = validate_handoff_model(model, raw_cad_dir=None, excel_path=None, strict=True)
       if report["status"] != "PASS":
           ...

2) 命令行::

       python validate_handoff.py --model network_model.json \\
           [--raw-cad raw_cad_dir] [--excel 计算书.xlsx] \\
           [--report handoff_check_report.json] [--strict]

返回结构（固定契约）：:

    {
      "contract_version": "2.0",
      "status": "PASS" | "FAIL",
      "strict": true,
      "summary": {"node_count":..,"pipe_count":..,"leaf_count":..,"total_hh":..,
                  "total_len_m":..,"error_count":..,"warning_count":..},
      "errors":   [{"code":"E_..","field":"..","message":"中文原因","fix_hint":"中文修复指引"}],
      "warnings": [{"code":"W_..","field":"..","message":"中文原因","fix_hint":"中文建议"}]
    }

任一 errors 存在则 status="FAIL"，CLI 退出码 1。纯标准库实现；仅在传入
--excel 时才按需 import openpyxl，缺 openpyxl 时自动切换到
zipfile + xml.etree.ElementTree 的纯标准库回退解析（不跳过校验）。
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

CONTRACT_VERSION = "2.0"

# GB/T 13663.2-2018 PE100 29 档标准公称外径（与 engine/hydraulics.py 完全一致）
GB_DN_LIST = (
    20, 25, 32, 40, 50, 63, 75, 90, 110, 125, 140, 160, 180, 200, 225,
    250, 280, 315, 355, 400, 450, 500, 560, 630, 710, 800, 900, 1000, 1200,
)
GB_DN_SET = set(GB_DN_LIST)

# 29 档 × 5 类 SDR 壁厚表（None 表示国标无该规格）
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
SDR_SET = {"SDR26", "SDR21", "SDR17", "SDR13.6", "SDR11"}

PARAM_KEYS = (
    "cover_m", "ch", "local_coeff", "pressure_threshold_m", "default_sdr", "high_sdr",
    "vel_min", "vel_max", "fh_min", "fh_max", "kd", "kh", "quota_l_cap_d", "leak_rate",
    "unforeseen_rate", "total_hh", "population", "start_hgl_m", "root_out_de",
)

TRUNK_LINE_NAME = "主管"
BRANCH_LINE_RE = re.compile(r"^Z\d+(?:-\d+)*$")
EXCEL_ERR_STRS = ("#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A", "#NUM!", "#NULL!")

CORE_SHEETS = ("参数设置与汇总", "国标管径壁厚表", "水力计算主表", "末端水力校核表")


# =============================================================================
# 通用小工具
# =============================================================================
def _is_num(value) -> bool:
    """判定为有限实数（排除 bool、None、NaN、Inf）。"""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(float(value))
    return False


def _is_int(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return False


def _load_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _read_text_any(path: Path) -> str:
    """按 UTF-8（含 BOM）→ GB18030 顺序尝试读取文本。"""
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("gb18030", errors="replace")


class _Report:
    """错误/警告收集器。"""

    def __init__(self, strict: bool):
        self.strict = bool(strict)
        self.errors = []
        self.warnings = []

    def error(self, code, field, message, fix_hint):
        self.errors.append({
            "code": code,
            "field": str(field),
            "message": str(message),
            "fix_hint": str(fix_hint),
        })

    def warning(self, code, field, message, fix_hint):
        self.warnings.append({
            "code": code,
            "field": str(field),
            "message": str(message),
            "fix_hint": str(fix_hint),
        })


# =============================================================================
# 各校验项实现
# =============================================================================
TOP_REQUIRED = ("nodes", "pipes", "ordered_pipe_rows", "tin", "tout", "root_idx", "params", "node_hh")


def _check_schema_top(model, rep):
    """顶层结构检查。

    返回值语义：**仅当 model 不是 dict 时返回 False**（此时其余分项检查无从下手，
    调用方应立即收尾）。若 model 是 dict 但缺少部分顶层键（如旧版 `legacy_v1` 缺
    `node_hh`），记录 E_SCHEMA_TOP 后仍返回 True，让调用方继续跑其余独立分项检查，
    一次性把缺 `node_hh`、缺新版 `params` 等问题全部报出来，便于一轮修完。
    """
    if not isinstance(model, dict):
        rep.error(
            "E_SCHEMA_TOP",
            "$",
            "network_model.json 顶层必须是 JSON 对象（dict），当前为 %s。" % type(model).__name__,
            "请确认导入的是 water-pipe-hydraulics v3 生成的 network_model.json，而不是清单/数组或其他中间文件。",
        )
        return False
    missing = [k for k in TOP_REQUIRED if k not in model or model[k] is None]
    if missing:
        rep.error(
            "E_SCHEMA_TOP",
            ",".join(missing),
            "network_model.json 缺少 3D 工作台必需的顶层字段：%s。" % "、".join(missing),
            "必须使用 build_network_model.py 重新生成模型（不要手改或删字段）；"
            "顶层至少需包含 " + "、".join(TOP_REQUIRED) + "。",
        )
    return True


def _check_nodes(model, rep):
    """E_NODE_IDX / E_NODE_NUMBER / E_NODE_COORD / E_COORD_LATLON。"""
    nodes = model.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        rep.error(
            "E_NODE_IDX", "nodes",
            "nodes 必须为非空列表，当前为 %s。" % type(nodes).__name__,
            "调用 build_network_model.py 重新建库；若图纸无节点，先核对抽取图层名与 layer_stats.tsv。",
        )
        return False

    n = len(nodes)
    idx_ok = True
    for pos, nd in enumerate(nodes):
        if not isinstance(nd, dict):
            rep.error("E_NODE_IDX", "nodes[%d]" % pos, "节点必须是 JSON 对象，当前为 %s。" % type(nd).__name__,
                      "重新运行 build_network_model.py 生成标准 V2 节点结构。")
            idx_ok = False
            continue
        idx = nd.get("idx")
        if not _is_int(idx) or int(idx) != pos:
            rep.error(
                "E_NODE_IDX", "nodes[%d].idx" % pos,
                "节点 idx 必须严格等于其列表下标 %d（0..N-1 连续整数），当前为 %r。" % (pos, idx),
                "不得手工增删节点或重排数组；请重新运行 build_network_model.py，它会按 idx 顺序输出。",
            )
            idx_ok = False

    root_idx = model.get("root_idx")
    if not _is_int(root_idx):
        try:
            root_idx = int(root_idx)
        except (TypeError, ValueError):
            rep.error("E_NODE_IDX", "root_idx", "root_idx 必须是 0..N-1 的整数索引，当前为 %r。" % (model.get("root_idx"),),
                      "在 project_input.json 中正确填写 topology.root_node_number，由脚本自动换算 root_idx。")
            return idx_ok
    if root_idx < 0 or root_idx >= n:
        rep.error("E_NODE_IDX", "root_idx", "root_idx=%d 越界，合法范围 0..%d。" % (root_idx, n - 1),
                  "核对 topology.root_node_number 是否为本工程真实起点（如高位水池出口井）。")

    # node_number
    seen = {}
    for pos, nd in enumerate(nodes):
        if not isinstance(nd, dict):
            continue
        nn = nd.get("node_number")
        if not isinstance(nn, str) or not nn.strip():
            rep.error("E_NODE_NUMBER", "nodes[%d].node_number" % pos,
                      "节点编号 node_number 必须为非空字符串，当前为 %r。" % (nn,),
                      "节点编号应取自 CAD 块 XDATA 的 NodeNumber；重新抽图或补充 nodes.jsonl 后重跑建模脚本。")
            continue
        key = nn.strip()
        if key in seen:
            rep.error("E_NODE_NUMBER", "nodes[%d].node_number" % pos,
                      "节点编号 %r 重复（与 nodes[%d] 冲突），全网必须唯一。" % (key, seen[key]),
                      "检查 CAD 中是否存在重复井块或补充末端命名冲突（补充末端应命名为 <上游编号>末端）。")
        else:
            seen[key] = pos

    # 坐标与高程
    bad_coord = []
    for pos, nd in enumerate(nodes):
        if not isinstance(nd, dict):
            continue
        for key in ("x", "y", "final_elev"):
            if not _is_num(nd.get(key)):
                bad_coord.append((pos, key, nd.get(key)))
    if bad_coord:
        sample = "；".join("nodes[%d].%s=%r" % (p, k, v) for p, k, v in bad_coord[:5])
        rep.error(
            "E_NODE_COORD", "nodes[].x/y/final_elev",
            "存在 %d 处节点坐标或高程非有限数值（NaN/Inf/None/字符串）：%s。" % (len(bad_coord), sample),
            "检查 nodes.jsonl 是否含空坐标；TIN 插值失败或高程占位点必须补插后再输出，严禁写入 None。",
        )
        return idx_ok

    all_latlon = True
    for nd in nodes:
        if not (abs(float(nd["x"])) <= 180.0 and abs(float(nd["y"])) <= 90.0):
            all_latlon = False
            break
    if all_latlon:
        rep.error(
            "E_COORD_LATLON", "nodes[].x/y",
            "全部节点坐标都落在经纬度量级（|x|<=180 且 |y|<=90），而 3D 工作台要求米制平面直角坐标。",
            "请确认 CAD 图纸坐标系为投影平面坐标（如 CGCS2000 3 度带，x≈49 万、y≈341 万）；"
            "若是经纬度，必须先在 CAD 中投影变换后再抽图，3D 工作台按米制平面坐标重建地形。",
        )
    return idx_ok


def _check_well_type(model, rep):
    nodes = model.get("nodes") or []
    for pos, nd in enumerate(nodes):
        if not isinstance(nd, dict):
            continue
        wt = nd.get("well_type")
        nn = str(nd.get("node_number") or "")
        if not isinstance(wt, str) or not wt.strip():
            rep.error("E_WELL_TYPE", "nodes[%d].well_type" % pos,
                      "节点 %s 的 well_type（井类型）为空。" % (nn or "#%d" % pos),
                      "well_type 应取自 XDATA 的 WellType，或由 topology.well_type_rules 按块名前缀映射。")
            continue
        wt_s = wt.strip()
        # 补充末端（无井悬空端）不适用编号前缀命名规范，直接放行
        if "补充末端" in wt_s or str(nd.get("block") or "") in ("虚拟末端",):
            continue
        bad = False
        reason = ""
        if ("闸阀" in wt_s or "蝶阀" in wt_s) and "阀门" not in wt_s:
            bad, reason = True, "含“闸阀/蝶阀”但未规范写为“阀门井”"
        elif nn.startswith("JSFM") and "阀门" not in wt_s:
            bad, reason = True, "编号前缀 JSFM 应对应“阀门井”"
        elif nn.startswith("JSPQ") and "排气" not in wt_s:
            bad, reason = True, "编号前缀 JSPQ 应对应“排气井”"
        elif nn.startswith("JSPN") and "排泥" not in wt_s:
            bad, reason = True, "编号前缀 JSPN 应对应“排泥井”"
        if bad:
            rep.error(
                "E_WELL_TYPE", "nodes[%d].well_type" % pos,
                "节点 %s 的井类型 %r 命名漂移：%s。" % (nn, wt_s, reason),
                "按规范命名：JSFM→阀门井、JSPQ→排气井、JSPN→排泥井、JSFS→分水井、JSJS→接水井、JSGM→管末井；"
                "可在 project_input.json 的 topology.well_type_rules 中覆写映射。",
            )


def _check_topology(model, rep):
    """E_PIPE_TOPO：树结构 + ordered_pipe_rows 覆盖与父先子后。"""
    nodes = model.get("nodes") or []
    pipes = model.get("pipes")
    n = len(nodes)
    try:
        root_idx = int(model.get("root_idx"))
    except (TypeError, ValueError):
        return None

    if not isinstance(pipes, list):
        rep.error("E_PIPE_TOPO", "pipes", "pipes 必须是列表，当前为 %s。" % type(pipes).__name__,
                  "重新运行 build_network_model.py；pipes 由 raw_cad/pipes.jsonl 拓扑重建生成。")
        return None

    if len(pipes) != n - 1:
        rep.error(
            "E_PIPE_TOPO", "pipes",
            "管段数 %d 与节点数 %d 不满足树网关系 len(pipes)=N-1=%d。" % (len(pipes), n, n - 1),
            "树状管网必须满足 边数=节点数-1；若为 0 环路多连通，检查是否存在悬空端误吸附成环或漏建补充末端节点。",
        )

    pipe_by_pi = {}
    indeg = {i: 0 for i in range(n)}
    children = {i: [] for i in range(n)}
    parent_of = {}
    bad_edges = 0
    for pos, p in enumerate(pipes):
        if not isinstance(p, dict):
            rep.error("E_PIPE_TOPO", "pipes[%d]" % pos, "管段必须是 JSON 对象，当前为 %s。" % type(p).__name__,
                      "重新运行 build_network_model.py 生成标准管段结构。")
            bad_edges += 1
            continue
        pi = p.get("pi")
        u = p.get("u_dir")
        v = p.get("v_dir")
        if not _is_int(pi):
            rep.error("E_PIPE_TOPO", "pipes[%d].pi" % pos, "管段 pi 必须为整数，当前为 %r。" % (pi,),
                      "pi 必须为 0..P-1 连续整数且与 ordered_pipe_rows 对应。")
            bad_edges += 1
            continue
        if pi in pipe_by_pi:
            rep.error("E_PIPE_TOPO", "pipes[%d].pi" % pos, "管段 pi=%d 重复。" % pi,
                      "重新生成模型，pi 必须全网唯一。")
            bad_edges += 1
        pipe_by_pi[pi] = p
        if not _is_int(u) or not _is_int(v):
            rep.error("E_PIPE_TOPO", "pipes[%d].u_dir/v_dir" % pos,
                      "管段 pi=%d 的 u_dir/v_dir 必须为整数，当前为 (%r, %r)。" % (pi, u, v),
                      "u_dir 为上游节点 idx、v_dir 为下游节点 idx，必须由模型脚本按起点方向写入。")
            bad_edges += 1
            continue
        if not (0 <= u < n) or not (0 <= v < n):
            rep.error("E_PIPE_TOPO", "pipes[%d].u_dir/v_dir" % pos,
                      "管段 pi=%d 端点索引越界：(u_dir=%d, v_dir=%d)，节点总数 %d。" % (pi, u, v, n),
                      "检查节点是否被误删；重新运行 build_network_model.py。")
            bad_edges += 1
            continue
        if u == v:
            rep.error("E_PIPE_TOPO", "pipes[%d]" % pos, "管段 pi=%d 的起终点为同一节点（自环）。" % pi,
                      "自环多为端点吸附容差过大误配，检查 snap_tol_m（默认 1.5 m）。")
            bad_edges += 1
            continue
        indeg[v] += 1
        children[u].append((v, pi))
        parent_of[v] = u

    if bad_edges:
        return None

    if root_idx < 0 or root_idx >= n:
        return None

    if indeg.get(root_idx, 0) != 0:
        rep.error("E_PIPE_TOPO", "root_idx",
                  "起点节点 idx=%d 存在入流管段（入度=%d），起点必须是树的根。" % (root_idx, indeg[root_idx]),
                  "核对 topology.root_node_number 是否为真实水源点；u_dir/v_dir 方向应由脚本按 BFS 自动定向。")
    multi = [i for i in range(n) if indeg[i] > 1]
    if multi:
        rep.error("E_PIPE_TOPO", "pipes[].v_dir",
                  "存在 %d 个节点入度大于 1（如 idx=%s），不是有向树。" % (len(multi), multi[:5]),
                  "树状管网每个非根节点入度必须严格为 1；多为虚假环路或支管重复接入，检查端点吸附与补充末端。")
    orphan = [i for i in range(n) if i != root_idx and indeg[i] == 0]
    if orphan:
        rep.error("E_PIPE_TOPO", "pipes[].v_dir",
                  "存在 %d 个孤立节点（无入流管段且非起点），如 idx=%s。" % (len(orphan), orphan[:8]),
                  "孤立节点通常是抽图多余井块或断链；确认后再重跑建模，切勿保留无管段连接的节点。")

    # 连通性 + 无环（从 root 出发的可达数）
    seen = {root_idx}
    queue = [root_idx]
    while queue:
        cur = queue.pop(0)
        for nv, _pi in children.get(cur, []):
            if nv not in seen:
                seen.add(nv)
                queue.append(nv)
    if len(seen) != n:
        rep.error("E_PIPE_TOPO", "pipes",
                  "从起点 idx=%d 仅能到达 %d/%d 个节点，管网上存在 %d 个孤立分量。" % (root_idx, len(seen), n, n - len(seen)),
                  "检查悬空端（>5 m 应建补充末端）与断链段；树状管网必须 1 个连通分量、0 环路。")
    elif len(pipes) == n - 1 and not multi and not orphan:
        # 树成立时不应有环；显式再做一次环检测（防御性）
        state = {i: 0 for i in range(n)}

        def _has_cycle(start):
            stack = [(start, iter(children.get(start, [])))]
            state[start] = 1
            while stack:
                node, it = stack[-1]
                advanced = False
                for nv, _pi in it:
                    if state[nv] == 1:
                        return True
                    if state[nv] == 0:
                        state[nv] = 1
                        stack.append((nv, iter(children.get(nv, []))))
                        advanced = True
                        break
                if not advanced:
                    state[node] = 2
                    stack.pop()
            return False

        if _has_cycle(root_idx):
            rep.error("E_PIPE_TOPO", "pipes", "管网中存在环路（有向 DFS 检测到回边）。",
                      "树状管网严禁环路；检查是否有悬空端被强行吸附到相邻支管。")

    # ordered_pipe_rows 覆盖 + 父先子后
    ordered = model.get("ordered_pipe_rows")
    if not isinstance(ordered, list):
        rep.error("E_PIPE_TOPO", "ordered_pipe_rows", "ordered_pipe_rows 必须是列表，当前为 %s。" % type(ordered).__name__,
                  "该字段决定主表行序与父边先于子边，必须由 build_network_model.py 按管线层级顺序生成。")
        return children

    ordered_int = []
    non_int = 0
    for x in ordered:
        if _is_int(x):
            ordered_int.append(int(x))
        else:
            non_int += 1
    if non_int:
        rep.error("E_PIPE_TOPO", "ordered_pipe_rows", "ordered_pipe_rows 中存在 %d 个非整数元素。" % non_int,
                  "ordered_pipe_rows 必须是管段 pi 的整数序列。")
    seen_pi = set()
    dup_set = set()
    for x in ordered_int:
        if x in seen_pi:
            dup_set.add(x)
        seen_pi.add(x)
    dup_pi = sorted(dup_set)
    if dup_pi:
        rep.error("E_PIPE_TOPO", "ordered_pipe_rows", "ordered_pipe_rows 中 pi 重复：%s。" % dup_pi[:8],
                  "每条管段只能出现一次，重新生成行序。")
    ordered_unique = sorted(set(ordered_int))
    missing_pi = sorted(set(pipe_by_pi) - set(ordered_unique))
    extra_pi = sorted(set(ordered_unique) - set(pipe_by_pi))
    if missing_pi:
        rep.error("E_PIPE_TOPO", "ordered_pipe_rows",
                  "ordered_pipe_rows 漏掉 %d 条管段，如 pi=%s。" % (len(missing_pi), missing_pi[:8]),
                  "ordered_pipe_rows 必须完整覆盖全部 pi（不重不漏）。")
    if extra_pi:
        rep.error("E_PIPE_TOPO", "ordered_pipe_rows",
                  "ordered_pipe_rows 引用了不存在的管段 pi=%s。" % extra_pi[:8],
                  "重新生成模型，确保 pi 与管段列表一致。")

    if not missing_pi and not extra_pi and not dup_pi:
        pos_of = {pi: i for i, pi in enumerate(ordered_int)}
        violations = []
        for pi in ordered_int:
            p = pipe_by_pi[pi]
            u = int(p["u_dir"])
            if u in parent_of:
                ppi = None
                for vv, cpi in children.get(parent_of[u], []):
                    if vv == u:
                        ppi = cpi
                        break
                if ppi is not None and pos_of.get(ppi, -1) > pos_of.get(pi, -1):
                    violations.append((ppi, pi))
        if violations:
            rep.error("E_PIPE_TOPO", "ordered_pipe_rows",
                      "存在 %d 处子边先于父边（如 父 pi=%d 排在其子 pi=%d 之后）。" % (len(violations), violations[0][0], violations[0][1]),
                      "ordered_pipe_rows 必须严格父边先于子边；由脚本的 trace_branch 顺序输出，禁止手工排序。")
    return children


def _check_euler(model, rep):
    nodes = model.get("nodes") or []
    pipes = model.get("pipes") or []
    n = len(nodes)
    tin = model.get("tin")
    tout = model.get("tout")
    if not isinstance(tin, dict) or not isinstance(tout, dict):
        rep.error("E_EULER", "tin/tout", "tin 与 tout 必须是 dict（字符串 idx → 整数时间戳）。",
                  "由 build_network_model.py 的 DFS 欧拉序生成，禁止手工构造。")
        return

    expect_keys = {str(i) for i in range(n)}
    for name, d in (("tin", tin), ("tout", tout)):
        got = set(str(k) for k in d.keys())
        miss = sorted(expect_keys - got, key=lambda s: int(s) if s.isdigit() else 0)
        extra = sorted(got - expect_keys)
        if miss:
            rep.error("E_EULER", name, "%s 缺少 %d 个节点键，如 %s。" % (name, len(miss), miss[:8]),
                      "tin/tout 必须完整覆盖 str(0)..str(N-1)。")
        if extra:
            rep.error("E_EULER", name, "%s 含非法节点键：%s。" % (name, extra[:8]),
                      "清理多余键后重新生成欧拉序。")

    tin_v, tout_v = {}, {}
    bad_key = False
    try:
        for k, v in tin.items():
            if not _is_int(v):
                rep.error("E_EULER", "tin[%s]" % k, "tin 值必须为整数，当前为 %r。" % (v,),
                          "欧拉序时间戳由 DFS 计数产生，必须为整数。")
                continue
            tin_v[int(k)] = int(v)
        for k, v in tout.items():
            if not _is_int(v):
                rep.error("E_EULER", "tout[%s]" % k, "tout 值必须为整数，当前为 %r。" % (v,),
                          "欧拉序时间戳由 DFS 计数产生，必须为整数。")
                continue
            tout_v[int(k)] = int(v)
    except (TypeError, ValueError):
        bad_key = True
    if bad_key:
        rep.error("E_EULER", "tin/tout", "tin/tout 的键必须为可转换为整数的 idx 字符串。",
                  "重新生成欧拉序，键统一使用 str(idx)。")
        return

    if len(tin_v) != n or len(tout_v) != n:
        return

    bad_order = []
    for i in range(n):
        if not (tin_v[i] <= tout_v[i]):
            bad_order.append(i)
    if bad_order:
        rep.error("E_EULER", "tin/tout", "存在 %d 个节点 tin>tout（如 idx=%s）。" % (len(bad_order), bad_order[:8]),
                  "tin 为入栈时间、tout 为出栈时间，必须 tin<=tout；重新生成欧拉序。")
        return

    bad_edges = []
    for p in pipes:
        if not isinstance(p, dict):
            continue
        try:
            u = int(p["u_dir"])
            v = int(p["v_dir"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= u < n and 0 <= v < n):
            continue
        if not (tin_v[u] < tin_v[v] <= tout_v[v] <= tout_v[u]):
            bad_edges.append((p.get("pi"), u, v, tin_v[u], tin_v[v], tout_v[v], tout_v[u]))
    if bad_edges:
        sample = bad_edges[0]
        rep.error(
            "E_EULER", "tin/tout",
            "存在 %d 条管段不满足欧拉序嵌套关系 tin[u]<tin[v]<=tout[v]<=tout[u]，"
            "首例 pi=%s (u=%s, v=%s, tin_u=%s, tin_v=%s, tout_v=%s, tout_u=%s)。"
            % ((len(bad_edges),) + tuple(sample)),
            "欧拉序 DFS 顺序必须与父边先于子边的行序完全一致；重新运行建模脚本一次性生成，禁止拼装。",
        )


def _check_pipe_de_sdr(model, rep):
    pipes = model.get("pipes") or []
    pipe_hyd = model.get("pipe_hyd")
    bad_de = []
    for p in pipes:
        if not isinstance(p, dict):
            continue
        de = p.get("de")
        if not _is_int(de) or int(de) not in GB_DN_SET:
            bad_de.append((p.get("pi"), de))
    if bad_de:
        sample = "；".join("pi=%s De=%r" % (pi, de) for pi, de in bad_de[:8])
        rep.error(
            "E_PIPE_DE_SDR", "pipes[].de",
            "存在 %d 条管段公称外径不在国标 PE100 的 29 档标准值内：%s。" % (len(bad_de), sample),
            "标准档位为：" + "、".join(str(x) for x in GB_DN_LIST) + "。"
            "常见错误为 DN40 笔误或标注继承到非标值，按 pipe_sizing.dn40_fix_to_de 与拓扑继承规则修正。",
        )

    if isinstance(pipe_hyd, dict) and pipe_hyd:
        bad_sdr = []
        small_bad = []
        for p in pipes:
            if not isinstance(p, dict):
                continue
            pi = p.get("pi")
            key = str(pi)
            entry = pipe_hyd.get(key)
            if entry is None:
                entry = pipe_hyd.get(pi)  # 兼容极少数以 int 键书写的模型
            if entry is None:
                bad_sdr.append((pi, None))
                continue
            sdr = entry.get("sdr") if isinstance(entry, dict) else None
            if sdr not in SDR_SET:
                bad_sdr.append((pi, sdr))
                continue
            de = p.get("de")
            if not _is_int(de):
                continue
            de_i = int(de)
            if de_i in (20, 25) and sdr == "SDR17":
                small_bad.append((pi, de_i, sdr))
            elif de_i in GB_WALL_THICKNESS and GB_WALL_THICKNESS[de_i].get(sdr) is None:
                small_bad.append((pi, de_i, sdr))
        if bad_sdr:
            rep.error("E_PIPE_DE_SDR", "pipe_hyd[].sdr",
                      "存在 %d 条管段的 pipe_hyd.sdr 缺失或非 SDR26/SDR21/SDR17/SDR13.6/SDR11 之一：%s。"
                      % (len(bad_sdr), bad_sdr[:8]),
                      "SDR 必须取自国标五档；重新求解水力模型（export_excel_book.py / 工作台引擎）。")
        if small_bad:
            rep.error("E_PIPE_DE_SDR", "pipe_hyd[].sdr",
                      "存在 %d 条管段的 De/SDR 组合在国标表中无规格（De20、De25 严禁配 SDR17，必须 SDR13.6 或 SDR11）：%s。"
                      % (len(small_bad), small_bad[:8]),
                      "小口径 De20/De25 应按 SDR13.6（1.25 MPa）或 SDR11（1.6 MPa）选型；"
                      "可在 project_input.json 的 pipe_sizing 中显式指定，或让脚本自动适配并在人工指定 SDR 列写实配值。")


def _check_len_verts(model, rep, raw_cad_dir, strict):
    pipes = model.get("pipes") or []
    nodes = model.get("nodes") or []
    n = len(nodes)

    def _nxy(i):
        if 0 <= i < n and isinstance(nodes[i], dict):
            nd = nodes[i]
            if _is_num(nd.get("x")) and _is_num(nd.get("y")):
                return float(nd["x"]), float(nd["y"])
        return None

    raw_verts_by_handle = {}
    if raw_cad_dir:
        pj = Path(raw_cad_dir) / "pipes.jsonl"
        if pj.is_file():
            try:
                txt = _read_text_any(pj)
                for line in txt.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    h = str(obj.get("handle") or "")
                    vs = obj.get("vertices")
                    if h and isinstance(vs, list) and len(vs) >= 2:
                        raw_verts_by_handle[h] = vs
            except OSError:
                raw_verts_by_handle = {}

    bad_len = []
    bad_verts = []
    no_verts = []
    for p in pipes:
        if not isinstance(p, dict):
            continue
        pi = p.get("pi")
        geom = p.get("geom_len")
        center = p.get("center_len")
        if not _is_num(geom) or float(geom) <= 0.0:
            bad_len.append((pi, "geom_len", geom))
        if not _is_num(center) or float(center) <= 0.0:
            bad_len.append((pi, "center_len", center))
        # 物理上 center_len = geom_len + du + dv >= geom_len，故“中心距小于净长”才是倒挂。
        # （旧代码写成 geom < center - 0.05，方向恰好相反，会把全部合格管段误报。）
        if _is_num(geom) and _is_num(center) and float(center) < float(geom) - 0.05:
            bad_len.append((pi, "倒挂 center<geom-0.05", (geom, center)))

        # 第二道防线：节点直线弦长（center_len 不得小于两端节点直线距离，容差 0.5 m）
        # 第三道防线：折点首尾跨度弦长（geom_len 不得小于多段线首尾跨度，容差 0.5 m）
        if _is_num(geom) and _is_num(center):
            try:
                _u = int(p.get("u_dir"))
                _v = int(p.get("v_dir"))
            except (TypeError, ValueError):
                _u = _v = None
            _pu = _nxy(_u) if _u is not None else None
            _pv = _nxy(_v) if _v is not None else None
            if _pu is not None and _pv is not None:
                chord = math.hypot(_pv[0] - _pu[0], _pv[1] - _pu[1])
                if float(center) < chord - 0.5:
                    bad_len.append((pi, "倒挂 center<节点直线距离-0.5", (center, chord)))
            _vs = p.get("verts")
            if isinstance(_vs, list) and len(_vs) >= 2:
                _v0, _vl = _vs[0], _vs[-1]
                if (isinstance(_v0, (list, tuple)) and isinstance(_vl, (list, tuple))
                        and len(_v0) >= 2 and len(_vl) >= 2
                        and _is_num(_v0[0]) and _is_num(_v0[1])
                        and _is_num(_vl[0]) and _is_num(_vl[1])):
                    vchord = math.hypot(float(_vl[0]) - float(_v0[0]), float(_vl[1]) - float(_v0[1]))
                    if float(geom) < vchord - 0.5:
                        bad_len.append((pi, "倒挂 geom<折点首尾跨度-0.5", (geom, vchord)))

        verts = p.get("verts")
        if not isinstance(verts, list) or len(verts) < 2:
            if strict:
                no_verts.append(pi)
            else:
                handle = str(p.get("handle") or "")
                if handle not in raw_verts_by_handle:
                    no_verts.append(pi)
            continue
        ok_shape = True
        for pt in verts:
            if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                ok_shape = False
                break
            if not (_is_num(pt[0]) and _is_num(pt[1])):
                ok_shape = False
                break
            if len(pt) >= 3 and not _is_num(pt[2]):
                ok_shape = False
                break
        if not ok_shape:
            bad_verts.append((pi, "折点格式非 [x, y, bulge] 数值三元组"))
            continue
        try:
            u = int(p.get("u_dir"))
            v = int(p.get("v_dir"))
        except (TypeError, ValueError):
            continue
        pu = _nxy(u)
        pv = _nxy(v)
        if pu is None or pv is None:
            continue
        # CAD 多段线可能沿 u_dir→v_dir（正向）或 v_dir→u_dir（逆向）绘制；
        # 3D 工作台 terrain_tin.py 会自动定向，历史合格 V2 模型可能含逆向折点，
        # 因此取正向/逆向两种误差的较小者与容差比较，避免误报。
        d_fwd = max(
            math.hypot(float(verts[0][0]) - pu[0], float(verts[0][1]) - pu[1]),
            math.hypot(float(verts[-1][0]) - pv[0], float(verts[-1][1]) - pv[1]),
        )
        d_rev = max(
            math.hypot(float(verts[0][0]) - pv[0], float(verts[0][1]) - pv[1]),
            math.hypot(float(verts[-1][0]) - pu[0], float(verts[-1][1]) - pu[1]),
        )
        d_best = min(d_fwd, d_rev)
        tol = max(6.0, 0.02 * float(p.get("center_len") or 1.0))
        if d_best > tol:
            bad_verts.append((pi, "首尾折点与节点坐标偏差过大（d_fwd=%.2f m, d_rev=%.2f m, 容差 %.2f m）" % (d_fwd, d_rev, tol)))

    if bad_len:
        sample = "；".join("pi=%s %s=%r" % (pi, k, v) for pi, k, v in bad_len[:6])
        rep.error(
            "E_PIPE_LEN_VERTS", "pipes[].geom_len/center_len",
            "存在 %d 处长度非法或长度倒挂：%s。" % (len(bad_len), sample),
            "center_len 必须等于 geom_len + du + dv 且不小于 geom_len；"
            "严禁用起终点直线弦长 hypot(dx,dy) 替代多段线真实几何净长。",
        )
    if no_verts:
        rep.error(
            "E_PIPE_LEN_VERTS", "pipes[].verts",
            "存在 %d 条管段缺少有效多段折点 verts（strict=%s，须至少 2 个 [x, y, bulge] 点）：pi=%s。"
            % (len(no_verts), strict, no_verts[:8]),
            "strict=True 时 network_model.json 必须直接内嵌有效 verts（防止直线退化导致 3D 支管显示为直线）；"
            "若仅在 raw_cad/pipes.jsonl 中有折点，请用 --no-strict 复核或在建模时写入 verts。",
        )
    if bad_verts:
        sample = "；".join("pi=%s %s" % (pi, msg) for pi, msg in bad_verts[:6])
        rep.error("E_PIPE_LEN_VERTS", "pipes[].verts",
                  "存在 %d 条管段折点格式错误或首尾与节点坐标不吻合：%s。" % (len(bad_verts), sample),
                  "折点应为 [[x, y, bulge], ...] 且首点贴近 u_dir 节点、末点贴近 v_dir 节点（容差取 5 m 或 2% 段长）；"
                  "重新从 CAD LWPOLYLINE 提取，勿手工编造。")


def _check_line_name(model, rep):
    pipes = model.get("pipes") or []
    present = []
    bad_branch = []
    for p in pipes:
        if not isinstance(p, dict):
            continue
        ln = p.get("line_name")
        if not isinstance(ln, str) or not ln.strip():
            bad_branch.append((p.get("pi"), ln, "空"))
            continue
        ln = ln.strip()
        present.append(ln)
        if ln == TRUNK_LINE_NAME:
            continue
        if not BRANCH_LINE_RE.match(ln):
            bad_branch.append((p.get("pi"), ln, "不符合 ^Z\\d+(-\\d+)*$"))
    if TRUNK_LINE_NAME not in present:
        near = [x for x in present if ("主干" in x or "干管" in x or x.lower() == "main")][:5]
        rep.error(
            "E_LINE_NAME", "pipes[].line_name",
            "全网不存在 line_name 精确等于“%s”的主干管线（发现相似命名：%s）。" % (TRUNK_LINE_NAME, near or "无"),
            "主干必须精确命名为“主管”，严禁“主干管”“干管”“Main”“主管线”等；支管为 Z1、Z1-1、Z1-1-1 层级格式。",
        )
    if bad_branch:
        sample = "；".join("pi=%s line_name=%r (%s)" % (pi, ln, why) for pi, ln, why in bad_branch[:8])
        rep.error("E_LINE_NAME", "pipes[].line_name",
                  "存在 %d 条管段 line_name 不规范：%s。" % (len(bad_branch), sample),
                  "支管命名必须匹配正则 ^Z\\d+(-\\d+)*$（如 Z1、Z1-1、Z1-1-1）；主干精确为“主管”。")


def _check_params(model, rep):
    nodes = model.get("nodes") or []
    params = model.get("params")
    if not isinstance(params, dict):
        rep.error("E_PARAMS", "params", "params 必须是 JSON 对象，当前为 %s。" % type(params).__name__,
                  "params 必须包含全部核心水力参数，由 project_input.json 的 params 段写入。")
        return

    missing = [k for k in PARAM_KEYS if k not in params or params[k] is None]
    if missing:
        rep.error("E_PARAMS", "params." + ",".join(missing),
                  "params 缺少 3D 工作台必需核心参数：%s。" % "、".join(missing),
                  "禁止依赖工作台静默默认值；请补齐 params 全部键："
                  "cover_m, ch, local_coeff, pressure_threshold_m, default_sdr, high_sdr, "
                  "vel_min, vel_max, fh_min, fh_max, kd, kh, quota_l_cap_d, leak_rate, "
                  "unforeseen_rate, total_hh, population, start_hgl_m, root_out_de。")
        return

    text_keys = {"default_sdr", "high_sdr"}
    non_numeric = []
    for k in PARAM_KEYS:
        if k not in params or params[k] is None:
            continue
        if k in text_keys:
            if not isinstance(params[k], str) or params[k] not in SDR_SET:
                non_numeric.append((k, params[k], "必须为 SDR26/SDR21/SDR17/SDR13.6/SDR11"))
            continue
        if not _is_num(params[k]):
            non_numeric.append((k, params[k], "必须为有限数值"))
    if non_numeric:
        sample = "；".join("%s=%r（%s）" % (k, v, why) for k, v, why in non_numeric[:8])
        rep.error("E_PARAMS", "params.*", "存在 %d 个参数类型非法：%s。" % (len(non_numeric), sample),
                  "params 数值项必须为有限数值（不得写字符串、None 或占位符），SDR 项必须为合法档位字符串。")

    if non_numeric:
        return

    # 数值合理性
    checks = []
    try:
        if float(params["total_hh"]) <= 0:
            checks.append(("total_hh", params["total_hh"], "总户数必须 > 0"))
        if float(params["population"]) <= 0:
            checks.append(("population", params["population"], "服务人口必须 > 0"))
        if float(params["ch"]) <= 0:
            checks.append(("ch", params["ch"], "海曾-威廉系数 Ch 必须 > 0（PE100 常取 140）"))
        if float(params["local_coeff"]) < 0:
            checks.append(("local_coeff", params["local_coeff"], "局部水损系数不得为负"))
        if float(params["cover_m"]) < 0:
            checks.append(("cover_m", params["cover_m"], "管顶覆土厚度不得为负"))
        if float(params["pressure_threshold_m"]) <= 0:
            checks.append(("pressure_threshold_m", params["pressure_threshold_m"], "SDR 切换阈值必须 > 0 m"))
        if float(params["vel_min"]) <= 0 or float(params["vel_max"]) <= float(params["vel_min"]):
            checks.append(("vel_min/vel_max", (params["vel_min"], params["vel_max"]), "流速区间需满足 0 < vel_min < vel_max"))
        if float(params["fh_min"]) < 0 or float(params["fh_max"]) <= float(params["fh_min"]):
            checks.append(("fh_min/fh_max", (params["fh_min"], params["fh_max"]), "末端水头区间需满足 0 <= fh_min < fh_max"))
        if int(params["root_out_de"]) not in GB_DN_SET:
            checks.append(("root_out_de", params["root_out_de"], "起点出流管径必须为 29 档国标值"))
    except (TypeError, ValueError) as exc:
        rep.error("E_PARAMS", "params", "参数数值转换失败：%s。" % exc,
                  "检查 params 是否有空值或非数字文本。")
        return

    if checks:
        sample = "；".join("%s=%r（%s）" % (k, v, why) for k, v, why in checks)
        rep.error("E_PARAMS", "params.*", "参数取值不合理：%s。" % sample,
                  "按工程实际修正后重跑 build_network_model.py；勿保留占位值 0 或负数。")

    # start_hgl_m > root_elev
    root_idx = model.get("root_idx")
    try:
        ri = int(root_idx)
        if 0 <= ri < len(nodes) and _is_num(nodes[ri].get("final_elev")) and _is_num(params.get("start_hgl_m")):
            root_elev = float(nodes[ri]["final_elev"])
            start_hgl = float(params["start_hgl_m"])
            if start_hgl <= root_elev:
                rep.error(
                    "E_PARAMS", "params.start_hgl_m",
                    "起点控制水压标高 %.3f m 不高于起点地面高程 %.3f m，无法形成供水压力。" % (start_hgl, root_elev),
                    "起点水压标高应为水池水位/水厂出口水压（通常高于起点地面 20~60 m），请核对设计资料。",
                )
            out_de = int(params.get("root_out_de") or 0)
            cover = float(params.get("cover_m") or 0.0)
            pipe_elev = root_elev - cover - out_de / 2000.0
            if start_hgl - pipe_elev <= 0:
                rep.error(
                    "E_PARAMS", "params.start_hgl_m",
                    "起点自由水头 = %.3f - (%.3f - %.2f - %.3f/2000) = %.3f m <= 0，起点无压。"
                    % (start_hgl, root_elev, cover, out_de, start_hgl - pipe_elev),
                    "复核起点水压标高与起点地面高程；覆土厚度或起点井高程录入可能有误。",
                )
    except (TypeError, ValueError, IndexError):
        pass


def _check_node_hh_zero_flow(model, rep):
    nodes = model.get("nodes") or []
    pipes = model.get("pipes") or []
    params = model.get("params") or {}
    n = len(nodes)
    node_hh = model.get("node_hh")

    if not isinstance(node_hh, dict) or not node_hh:
        rep.error("E_NODE_HH_ZERO_FLOW", "node_hh",
                  "node_hh 必须为非空 dict（str(idx) → 户数），当前为 %s。"
                  % (type(node_hh).__name__ if not isinstance(node_hh, dict) else "空字典"),
                  "户数归属必须由 households.mode 计算后写入 node_hh；禁止留空让工作台静默按末端 1 户补齐。")
        return None

    hh = [0] * n
    bad_keys = []
    bad_vals = []
    for k, v in node_hh.items():
        ks = str(k)
        if not ks.isdigit() or not (0 <= int(ks) < n):
            bad_keys.append(k)
            continue
        if not _is_int(v) or int(v) < 0:
            bad_vals.append((k, v))
            continue
        hh[int(ks)] = int(v)
    if bad_keys:
        rep.error("E_NODE_HH_ZERO_FLOW", "node_hh",
                  "node_hh 含非法键（必须为 str(0)..str(%d) 的数字字符串）：%s。" % (n - 1, bad_keys[:8]),
                  "node_hh 的键必须是节点 idx 的字符串形式，不得使用节点编号或负数。")
    if bad_vals:
        rep.error("E_NODE_HH_ZERO_FLOW", "node_hh",
                  "node_hh 含非法值（必须为非负整数）：%s。" % bad_vals[:8],
                  "户数必须为非负整数，不得写小数、字符串或 None。")
    if bad_keys or bad_vals:
        return None

    total = sum(int(v) for v in node_hh.values())
    root_idx_val = model.get("root_idx")
    if _is_int(root_idx_val) and 0 <= int(root_idx_val) < n and int(node_hh.get(str(int(root_idx_val)), 0)) != 0:
        rep.warning(
            "W_ROOT_HH", "node_hh",
            "起点节点 idx=%d 挂了 %d 户；户数挂在起点会导致起点需水量与流量口径不一致。"
            % (int(root_idx_val), int(node_hh.get(str(int(root_idx_val)), 0))),
            "建议把起点户数下推到下游末端节点（build_network_model.py 会自动处理）。",
        )
    try:
        expect_total = int(float(params.get("total_hh")))
    except (TypeError, ValueError):
        expect_total = None
    if expect_total is not None and total != expect_total:
        rep.error(
            "E_NODE_HH_ZERO_FLOW", "node_hh",
            "node_hh 合计 %d 户与 params.total_hh=%d 户不一致（差值 %+d）。" % (total, expect_total, total - expect_total),
            "总户数必须严格保真：households.fidelity_total_hh=true 时脚本会自动调平；"
            "手工指定 node_hh_overrides 时请核对合计是否等于设计总户数。",
        )

    # 子树累计户数
    children = {}
    for p in pipes:
        if not isinstance(p, dict):
            continue
        try:
            u = int(p["u_dir"])
            v = int(p["v_dir"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= u < n and 0 <= v < n:
            children.setdefault(u, []).append(v)

    try:
        root = int(model.get("root_idx"))
    except (TypeError, ValueError):
        return hh

    order = []
    if 0 <= root < n:
        queue = [root]
        seen = {root}
        while queue:
            cur = queue.pop(0)
            order.append(cur)
            for nv in children.get(cur, []):
                if nv not in seen:
                    seen.add(nv)
                    queue.append(nv)
    sub = list(hh)
    for u in reversed(order):
        s = hh[u]
        for nv in children.get(u, []):
            s += sub[nv]
        sub[u] = s

    zero_pipes = []
    for p in pipes:
        if not isinstance(p, dict):
            continue
        try:
            v = int(p["v_dir"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= v < n and sub[v] <= 0:
            zero_pipes.append((p.get("pi"), v, sub[v]))
    if zero_pipes:
        rep.error(
            "E_NODE_HH_ZERO_FLOW", "pipes[].v_dir",
            "存在 %d 条管段下游累计户数 <= 0（零流量红线），如 pi=%s（下游节点 idx=%s 累计 %s 户）。"
            % (len(zero_pipes), zero_pipes[0][0], zero_pipes[0][1], zero_pipes[0][2]),
            "严禁零流量管段：执行 households.mode=cad_auto 的尾段下推与分叉口邻近调整；"
            "任何末端必须 hh>=1，调户后重跑 SUMIFS .00 校验并如实记录吻合率。",
        )

    leaves = [i for i in range(n) if not children.get(i)]
    zero_leaves = [i for i in leaves if hh[i] <= 0]
    # 零流量管段已覆盖全部叶子情形时不再重复报错，避免同因多报
    if zero_leaves and not zero_pipes:
        rep.error("E_NODE_HH_ZERO_FLOW", "node_hh",
                  "存在 %d 个末端节点户数为 0，如 idx=%s。" % (len(zero_leaves), zero_leaves[:8]),
                  "所有末端必须至少 1 户；使用 households.ensure_no_zero_flow=true 自动补户并记录 tail_pushed_leaves。")
    return hh


def _check_gcd(raw_cad_dir, rep):
    gcd_path = Path(raw_cad_dir) / "gcd.tsv"
    if not gcd_path.is_file():
        rep.warning("W_GCD_MISSING", "gcd.tsv",
                    "raw_cad 目录下未找到 gcd.tsv，跳过实测高程点质量检查。",
                    "若 3D 工作台需要地形走廊，请确认抽图时 --gcd-layer 指向正确的实测高程点图层。")
        return
    try:
        txt = _read_text_any(gcd_path)
    except OSError as exc:
        rep.error("E_GCD_FORMAT", "gcd.tsv", "gcd.tsv 读取失败：%s。" % exc,
                  "确认文件未被 Excel 占用或损坏，必要时重新抽图。")
        return

    lines = [ln for ln in txt.splitlines() if ln.strip()]
    if not lines:
        rep.error("E_GCD_FORMAT", "gcd.tsv", "gcd.tsv 为空文件。",
                  "重新抽图，确认 GCD 图层存在高程点实体。")
        return
    header = lines[0].split("\t")
    if len(header) < 6:
        rep.error("E_GCD_FORMAT", "gcd.tsv",
                  "gcd.tsv 有效数据列不足 6 列（表头仅 %d 列）。" % len(header),
                  "标准列为 handle/type/block/x/y/z/att_or_text；检查抽图脚本是否被改动。")
        return

    zs = []
    bad_rows = 0
    for ln in lines[1:]:
        cols = ln.split("\t")
        if len(cols) < 6:
            bad_rows += 1
            continue
        try:
            z = float(cols[5]) if cols[5] not in ("", "null") else float(cols[6])
        except (ValueError, IndexError):
            bad_rows += 1
            continue
        if math.isfinite(z):
            zs.append(z)
    if bad_rows:
        rep.warning("W_GCD_OUTLIER", "gcd.tsv",
                    "gcd.tsv 中有 %d 行无法解析出高程数值（列数不足或非数字），已跳过。" % bad_rows,
                    "检查这些行的 z 列是否为 null；若大量存在说明抽图时 ATTRIB 读取失败。")
    if not zs:
        rep.warning("W_GCD_OUTLIER", "gcd.tsv", "gcd.tsv 未解析出有效高程点。",
                    "确认 GCD 图层块是否带高程属性或块基点 z 值。")
        return

    zs_sorted = sorted(zs)
    median = zs_sorted[len(zs_sorted) // 2]
    n = len(zs)
    low = sum(1 for z in zs if z <= 0.0)
    exact100 = sum(1 for z in zs if abs(z - 100.0) < 1e-6)
    far = sum(1 for z in zs if abs(z - median) > 300.0)
    outliers = sorted({z for z in zs if z <= 0.0 or abs(z - 100.0) < 1e-6 or abs(z - median) > 300.0})
    if low or exact100 or far:
        rep.warning(
            "W_GCD_OUTLIER", "gcd.tsv",
            "gcd.tsv 共 %d 个高程点，检出异常 %d 个（z<=0 共 %d 个、z==100.0 占位 %d 个、偏离中位数 %.2f m 超 300 m 共 %d 个）。"
            % (n, low + exact100 + far, low, exact100, median, far),
            "建模时已按 elevation.gcd_elev_min/gcd_exclude_exact 自动清洗；建议在 CAD 中核查这些零星异常点（示例 z=%s）。"
            % (", ".join("%.2f" % z for z in outliers[:8]) or "无"),
        )
    else:
        rep.warning("W_GCD_OK", "gcd.tsv",
                    "gcd.tsv 共 %d 个高程点，未检出明显异常（中位数 %.3f m，范围 %.2f ~ %.2f m）。"
                    % (n, median, zs_sorted[0], zs_sorted[-1]),
                    "高程点质量良好，可直接用于 TIN 插值与地形走廊。")


def _check_excel(excel_path, model, rep):
    """计算书门禁：优先 openpyxl；缺失时用纯标准库 zipfile+ElementTree 回退。"""
    path = Path(excel_path)
    if not path.is_file():
        rep.error("E_EXCEL_FORMULA", str(path), "指定的 Excel 计算书不存在。",
                  "先运行 build_network_model.py --config project_input.json --with-excel 生成计算书。")
        return

    try:
        import openpyxl  # noqa: F401
    except ImportError:
        openpyxl = None

    if openpyxl is None:
        # 本机常见环境：有 xlsxwriter、无 openpyxl。回退解析器不依赖任何第三方库。
        rep.warning("W_EXCEL_STDLIB", "openpyxl",
                    "当前环境未安装 openpyxl，已自动切换纯标准库（zipfile + ElementTree）回退解析校验计算书。",
                    "如需更细的单元格定位，可执行 pip install openpyxl；回退模式已覆盖公式错误、空缓存与首页汇总核对。")
        _check_excel_stdlib(path, model, rep)
        return

    _check_excel_openpyxl(path, model, rep)


def _check_excel_openpyxl(path, model, rep):
    import openpyxl

    nodes = model.get("nodes") or []
    pipes = model.get("pipes") or []
    n_pipes = len(pipes)

    try:
        wb_data = openpyxl.load_workbook(str(path), data_only=True)
    except Exception as exc:  # noqa: BLE001 - openpyxl 抛错类型多样
        rep.error("E_EXCEL_FORMULA", str(path), "打开工作簿失败：%s。" % exc,
                  "确认文件未被 Excel 独占打开、扩展名为 .xlsx 且未加密。")
        return

    try:
        names = list(wb_data.sheetnames)
        missing_sheets = [s for s in CORE_SHEETS if s not in names]
        if missing_sheets:
            rep.error("E_EXCEL_MISMATCH", "sheets",
                      "计算书缺少工作台/规范核心工作表：%s（现有：%s）。" % ("、".join(missing_sheets), "、".join(names)),
                      "必须使用同源 export_excel_book.py 生成 6 表计算书，不得删表或改名。")

        # 公式错误扫描（data_only=True 读缓存值）
        err_cells = []
        for ws in wb_data.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    val = cell.value
                    if isinstance(val, str):
                        for es in EXCEL_ERR_STRS:
                            if es in val:
                                err_cells.append((ws.title, cell.coordinate, val))
                                break
        if err_cells:
            sample = "；".join("%s!%s=%s" % (s, c, v) for s, c, v in err_cells[:8])
            rep.error("E_EXCEL_FORMULA", "excel",
                      "计算书存在 %d 个公式错误单元格：%s。" % (len(err_cells), sample),
                      "用 verify_excel_com.py 执行全表重算定位；常见原因为 INDEX/MATCH 越界、De/SDR 组合无国标壁厚。")

        # 关键计算列缓存值检查：主表 pipe_elev(U) / 节点户数(V) / 水力状态(AQ) 必须有非 None 值
        # （xlsxwriter 只写公式不写缓存，未跑 COM 重算时这三列读回全为 None）
        if "水力计算主表" in names and nodes:
            ws_m = wb_data["水力计算主表"]
            # 主表列序（1-based）：U=21 管道中心高程, V=22 节点户数, AQ=43 水力状态校核
            probe_cols = (21, 22, 43)
            cached = 0
            probed = 0
            for r in range(5, 5 + len(nodes)):
                for c in probe_cols:
                    v = ws_m.cell(row=r, column=c).value
                    if v is not None:
                        probed += 1
                        if isinstance(v, (int, float)) or (isinstance(v, str) and v.strip()):
                            cached += 1
            if probed == 0:
                rep.error("E_EXCEL_FORMULA", "水力计算主表",
                          "主计算表关键计算列（管道中心高程/节点户数/水力状态）缓存值全为 None，"
                          "说明公式尚未被计算保存（xlsxwriter 只写公式不写缓存）。",
                          "请先运行 verify_excel_com.py 打开计算书执行 CalculateFullRebuild() 并保存缓存值，再跑本门禁。")
            elif cached < probed:
                rep.error("E_EXCEL_FORMULA", "水力计算主表",
                          "主计算表关键计算列有 %d/%d 个单元格缺缓存值，公式可能未完整重算。"
                          % (probed - cached, probed),
                          "重新运行 verify_excel_com.py 做全表 CalculateFullRebuild() 并保存。")

        # 主计算表管段行数一致
        if "水力计算主表" in names:
            ws_main = wb_data["水力计算主表"]
            first_row = 5
            last_row = first_row + len(nodes) - 1
            data_rows = 0
            for r in range(first_row, last_row + 1):
                v = ws_main.cell(row=r, column=6).value  # F 列：终点节点编号
                if isinstance(v, str) and v.strip():
                    data_rows += 1
            if data_rows != len(nodes):
                rep.error("E_EXCEL_MISMATCH", "水力计算主表",
                          "主计算表数据行数 %d 与模型节点数 %d 不一致（含起点行应为 %d 行）。"
                          % (data_rows, len(nodes), len(nodes)),
                          "计算书必须与 network_model.json 同批生成；请勿混用旧计算书与新建模型。")
            # 管段行数 = N-1
            if n_pipes and data_rows - 1 != n_pipes:
                rep.error("E_EXCEL_MISMATCH", "水力计算主表",
                          "主计算表管段行数 %d 与模型管段数 %d 不一致。" % (data_rows - 1, n_pipes),
                          "重新运行 build_network_model.py --with-excel 生成配套计算书。")

        # 总户数 / 总管长一致性
        if "参数设置与汇总" in names and "水力计算主表" in names:
            ws_p = wb_data["参数设置与汇总"]
            total_hh_cell = None
            total_len_cell = None
            for r in range(4, 40):
                label = ws_p.cell(row=r, column=7).value
                if label == "全网归属总户数校验":
                    total_hh_cell = ws_p.cell(row=r, column=8).value
                elif label == "全网管道中心距总长":
                    total_len_cell = ws_p.cell(row=r, column=8).value
            expect_hh = None
            params = model.get("params") or {}
            try:
                expect_hh = int(float(params.get("total_hh")))
            except (TypeError, ValueError):
                expect_hh = None
            if isinstance(total_hh_cell, (int, float)) and expect_hh is not None:
                if int(round(float(total_hh_cell))) != expect_hh:
                    rep.error("E_EXCEL_MISMATCH", "参数设置与汇总!全网归属总户数校验",
                              "计算书汇总总户数 %s 与 params.total_hh=%d 不一致。" % (total_hh_cell, expect_hh),
                              "检查户数归属明细是否被手工改动；重新生成计算书。")
            expect_len = 0.0
            for p in pipes:
                try:
                    expect_len += float(p.get("center_len") or 0.0)
                except (TypeError, ValueError):
                    pass
            if isinstance(total_len_cell, (int, float)) and expect_len > 0:
                if abs(float(total_len_cell) - expect_len) > max(0.5, 1e-6 * expect_len):
                    rep.error("E_EXCEL_MISMATCH", "参数设置与汇总!全网管道中心距总长",
                              "计算书汇总总管长 %.3f m 与模型 center_len 合计 %.3f m 不一致。"
                              % (float(total_len_cell), expect_len),
                              "计算书与模型必须同批生成，禁止用直线弦长或旧版模型数据出表。")
    finally:
        try:
            wb_data.close()
        except Exception:  # noqa: BLE001
            pass


# -----------------------------------------------------------------------------
# --excel 纯标准库回退解析器（zipfile + xml.etree.ElementTree，零第三方依赖）
# -----------------------------------------------------------------------------
def _xlsx_local(tag):
    """剥离 ElementTree 命名空间，返回本地标签名。"""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _xlsx_col_index(ref):
    """把 'AB12' 之类单元格引用换算为 1-based 列号。"""
    n = 0
    for ch in str(ref or ""):
        if ch.isalpha():
            n = n * 26 + (ord(ch.upper()) - 64)
        elif ch.isdigit():
            break
    return n


def _xlsx_row_index(ref):
    digits = "".join(ch for ch in str(ref or "") if ch.isdigit())
    return int(digits) if digits else 0


def _xlsx_cell_text(cell, shared):
    """按 t 属性把 <c> 单元格解析为 Python 值；无法解析时返回原始文本。"""
    ctype = cell.get("t") or ""
    v_el = None
    is_el = None
    for child in cell:
        tag = _xlsx_local(child.tag)
        if tag == "v":
            v_el = child
        elif tag == "is":
            is_el = child
    if ctype == "inlineStr":
        if is_el is not None:
            return "".join(t.text or "" for t in is_el.iter() if _xlsx_local(t.tag) == "t")
        return ""
    raw = v_el.text if v_el is not None else None
    if raw is None:
        return None
    if ctype == "s":
        try:
            return shared[int(raw)]
        except (ValueError, IndexError):
            return ""
    if ctype in ("str", "e"):
        return raw
    if ctype == "b":
        return raw in ("1", "true", "TRUE")
    try:
        num = float(raw)
    except (TypeError, ValueError):
        return raw
    return int(num) if num.is_integer() else num


def _xlsx_sheet_map(zf):
    """返回 [(工作表名, zip 内 XML 路径)]，从 xl/workbook.xml 读取名称与关系。"""
    import xml.etree.ElementTree as ET

    names = set(zf.namelist())
    if "xl/workbook.xml" not in names:
        return []
    root = ET.fromstring(zf.read("xl/workbook.xml"))
    rel_targets = {}
    if "xl/_rels/workbook.xml.rels" in names:
        rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        for rel in rel_root:
            rid = rel.get("Id")
            target = rel.get("Target") or ""
            if not rid:
                continue
            target = target.replace("\\", "/")
            if target.startswith("/"):
                path = target.lstrip("/")
            elif target.startswith("xl/"):
                path = target
            else:
                path = "xl/" + target
            rel_targets[rid] = path

    sheets = []
    for el in root.iter():
        if _xlsx_local(el.tag) != "sheet":
            continue
        title = el.get("name") or ""
        rid = None
        for k, v in el.attrib.items():
            if _xlsx_local(k) == "id":
                rid = v
        path = rel_targets.get(rid or "")
        if path and path not in names:
            # 关系目标常写作 /xl/worksheets/sheet1.xml 或 ../worksheets/sheet1.xml
            base = path.split("/")[-1]
            for cand in names:
                if cand.endswith("worksheets/" + base):
                    path = cand
                    break
        if path and path in names:
            sheets.append((title, path))
    if not sheets:  # 兜底：按 sheetN.xml 文件名顺序
        for i in range(1, 64):
            cand = "xl/worksheets/sheet%d.xml" % i
            if cand in names:
                sheets.append(("Sheet%d" % i, cand))
    return sheets


def _xlsx_shared_strings(zf):
    import xml.etree.ElementTree as ET

    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    out = []
    for si in root:
        if _xlsx_local(si.tag) != "si":
            continue
        out.append("".join(t.text or "" for t in si.iter() if _xlsx_local(t.tag) == "t"))
    return out


def _check_excel_stdlib(path, model, rep):
    """纯标准库回退校验：公式错误、空缓存、主表行数、首页三项汇总指标。"""
    import zipfile
    import xml.etree.ElementTree as ET

    try:
        zf = zipfile.ZipFile(str(path))
    except Exception as exc:  # noqa: BLE001 - 坏 zip / 非 xlsx
        rep.error("E_EXCEL_FORMULA", str(path), "打开工作簿失败（非有效 xlsx/zip）：%s。" % exc,
                  "确认文件未被 Excel 独占打开、扩展名为 .xlsx 且未加密。")
        return

    with zf:
        sheets = _xlsx_sheet_map(zf)
        shared = _xlsx_shared_strings(zf)
        if not sheets:
            rep.error("E_EXCEL_FORMULA", str(path), "工作簿内未解析到任何工作表 XML。",
                      "用 Excel 重新另存为 .xlsx 后重试。")
            return

        names = [t for t, _ in sheets]
        missing_sheets = [s for s in CORE_SHEETS if s not in names]
        if missing_sheets:
            rep.error("E_EXCEL_MISMATCH", "sheets",
                      "计算书缺少工作台/规范核心工作表：%s（现有：%s）。" % ("、".join(missing_sheets), "、".join(names)),
                      "必须使用同源 export_excel_book.py 生成 6 表计算书，不得删表或改名。")

        err_cells = []
        uncached = []
        sheet_cells = {}
        for title, spath in sheets:
            try:
                root = ET.fromstring(zf.read(spath))
            except Exception as exc:  # noqa: BLE001
                rep.error("E_EXCEL_FORMULA", title, "工作表 XML 解析失败：%s。" % exc,
                          "用 Excel 重新另存为 .xlsx 后重试。")
                continue
            keep = title in ("水力计算主表", "参数设置与汇总")
            cells = {} if keep else None
            for row_el in root.iter():
                if _xlsx_local(row_el.tag) != "row":
                    continue
                for cell in row_el:
                    if _xlsx_local(cell.tag) != "c":
                        continue
                    ref = cell.get("r") or ""
                    f_el = None
                    for ch in cell:
                        if _xlsx_local(ch.tag) == "f":
                            f_el = ch
                            break
                    has_formula = f_el is not None
                    # 共享公式的“从属单元格”（t=shared 且无 ref）Excel 允许不写 <v>，
                    # 不应据此误报“缺缓存”；只对普通公式与共享公式主单元格检查。
                    shared_follower = bool(
                        f_el is not None
                        and (f_el.get("t") or "") == "shared"
                        and not f_el.get("ref")
                    )
                    # Excel 对空字符串结果也会写 <v></v>，故只按“是否存在 <v> 元素”判断有无缓存
                    has_value = any(_xlsx_local(ch.tag) == "v" for ch in cell)
                    value = _xlsx_cell_text(cell, shared)
                    if keep and ref:
                        cells[(_xlsx_row_index(ref), _xlsx_col_index(ref))] = value
                    if (cell.get("t") or "") == "e":
                        err_cells.append((title, ref, value))
                        continue
                    if isinstance(value, str):
                        for es in EXCEL_ERR_STRS:
                            if es in value:
                                err_cells.append((title, ref, value))
                                break
                    if has_formula and not has_value and not shared_follower:
                        uncached.append((title, ref))
            if keep:
                sheet_cells[title] = cells

        if err_cells:
            sample = "；".join("%s!%s=%s" % (s, c, v) for s, c, v in err_cells[:8])
            rep.error("E_EXCEL_FORMULA", "excel",
                      "计算书存在 %d 个公式错误单元格：%s。" % (len(err_cells), sample),
                      "用 verify_excel_com.py 执行全表重算定位；常见原因为 INDEX/MATCH 越界、De/SDR 组合无国标壁厚、跨表引用缺工作表前缀。")

        if uncached:
            sample = "；".join("%s!%s" % (s, c) for s, c in uncached[:8])
            rep.error("E_EXCEL_FORMULA", "excel",
                      "计算书有 %d 个公式单元格缺少缓存值（未重算保存），如：%s。" % (len(uncached), sample),
                      "请先运行 verify_excel_com.py 打开计算书执行 CalculateFullRebuild() 并保存缓存值，再跑本门禁。")

        nodes = model.get("nodes") or []
        pipes = model.get("pipes") or []

        # 关键计算列缓存检查：主表 U=21 管道中心高程, V=22 节点户数, AQ=43 水力状态
        # xlsxwriter 只写公式（无 <v>），未做 COM 重算时这三列取不到任何缓存值。
        # 注意 xlsxwriter 对无缓存公式单元格不写 <v>，故这里只要求“至少有一个非空缓存”，
        # 真正的空缓存判定由上面的 uncached（逐单元格 <f> 无 <v>）承担。
        main_cells = sheet_cells.get("水力计算主表") or {}
        if main_cells and nodes:
            probe_cols = (21, 22, 43)
            probed = 0
            meaningful = 0
            for r in range(5, 5 + len(nodes)):
                for c in probe_cols:
                    v = main_cells.get((r, c))
                    probed += 1
                    if isinstance(v, str):
                        if v.strip():
                            meaningful += 1
                    elif isinstance(v, (int, float)) and not isinstance(v, bool):
                        if abs(float(v)) > 1e-12:
                            meaningful += 1
            if probed and meaningful == 0:
                rep.error("E_EXCEL_FORMULA", "水力计算主表",
                          "主计算表关键计算列（管道中心高程/节点户数/水力状态）缓存值全为空或全为 0，"
                          "说明公式尚未被计算保存（xlsxwriter 只写公式与占位 0）。",
                          "请先运行 verify_excel_com.py 打开计算书执行 CalculateFullRebuild() 并保存缓存值，再跑本门禁。")

        # 主计算表 F 列（终点节点编号）行数与管段行数
        if main_cells and nodes:
            first_row = 5
            last_row = first_row + len(nodes) - 1
            data_rows = 0
            for r in range(first_row, last_row + 1):
                v = main_cells.get((r, 6))
                if isinstance(v, str) and v.strip():
                    data_rows += 1
            if data_rows != len(nodes):
                rep.error("E_EXCEL_MISMATCH", "水力计算主表",
                          "主计算表数据行数 %d 与模型节点数 %d 不一致（含起点行应为 %d 行）。"
                          % (data_rows, len(nodes), len(nodes)),
                          "计算书必须与 network_model.json 同批生成；请勿混用旧计算书与新建模型。")
            if pipes and data_rows - 1 != len(pipes):
                rep.error("E_EXCEL_MISMATCH", "水力计算主表",
                          "主计算表管段行数 %d 与模型管段数 %d 不一致。" % (data_rows - 1, len(pipes)),
                          "重新运行 build_network_model.py --with-excel 生成配套计算书。")

        # 表 1（参数设置与汇总）G 列指标名 / H 列结果
        param_cells = sheet_cells.get("参数设置与汇总") or {}
        if param_cells:
            def _lookup(label):
                for r in range(4, 41):
                    name = param_cells.get((r, 7))
                    if isinstance(name, str) and name.strip() == label:
                        return param_cells.get((r, 8))
                return None

            params = model.get("params") or {}
            try:
                expect_hh = int(float(params.get("total_hh")))
            except (TypeError, ValueError):
                expect_hh = None
            expect_len = 0.0
            for p in pipes:
                try:
                    expect_len += float(p.get("center_len") or 0.0)
                except (TypeError, ValueError):
                    pass

            # 最不利末端自由水头期望值：优先取模型 node_hyd，其次按出度推算末端
            expect_leaf_fh = None
            node_hyd = model.get("node_hyd")
            leaf_idx = []
            if isinstance(model.get("leaves"), list) and model["leaves"]:
                leaf_idx = [int(x) for x in model["leaves"] if isinstance(x, int) or str(x).isdigit()]
            elif nodes:
                out_deg = {i: 0 for i in range(len(nodes))}
                for p in pipes:
                    if isinstance(p, dict):
                        try:
                            out_deg[int(p["u_dir"])] += 1
                        except (KeyError, TypeError, ValueError):
                            continue
                leaf_idx = [i for i in range(len(nodes)) if out_deg.get(i, 0) == 0]
            if isinstance(node_hyd, dict) and leaf_idx:
                fhs = []
                for i in leaf_idx:
                    ent = node_hyd.get(str(i)) or node_hyd.get(i)
                    if isinstance(ent, dict) and _is_num(ent.get("fh")):
                        fhs.append(float(ent["fh"]))
                if fhs:
                    expect_leaf_fh = min(fhs)

            checks = [
                ("全网归属总户数校验", expect_hh, "计算书汇总总户数",
                 lambda a, b: int(round(a)) == int(b), "%.0f"),
                ("全网管道中心距总长", expect_len if expect_len > 0 else None, "计算书汇总总管长",
                 lambda a, b: abs(a - b) <= max(0.5, 1e-6 * abs(b)), "%.3f"),
                ("最不利末端自由水头", expect_leaf_fh, "计算书最不利末端自由水头",
                 lambda a, b: abs(a - b) <= 0.05, "%.3f"),
            ]
            for label, expect, prefix, cmp_fn, fmt in checks:
                val = _lookup(label)
                if not isinstance(val, (int, float)) or isinstance(val, bool):
                    rep.error("E_EXCEL_MISMATCH", "参数设置与汇总!%s" % label,
                              "首页《参数设置与汇总》“%s”无有效数值缓存（当前为 %r），公式可能未重算或引用断链。"
                              % (label, val),
                              "运行 verify_excel_com.py 全表重算并保存；确认该单元格公式未被 #REF!/#N/A 打断。")
                    continue
                if abs(float(val)) < 1e-9:
                    rep.error("E_EXCEL_MISMATCH", "参数设置与汇总!%s" % label,
                              "首页《参数设置与汇总》“%s”计算结果为零，与模型不符（多为跨表引用失效或循环引用归零）。"
                              % label,
                              "检查该单元格公式是否带工作表前缀、主表关键列是否全为零，再重算保存。")
                    continue
                if expect is not None and not cmp_fn(float(val), float(expect)):
                    rep.error("E_EXCEL_MISMATCH", "参数设置与汇总!%s" % label,
                              "%s %s 与模型期望值 %s 不一致。"
                              % (prefix, fmt % float(val), fmt % float(expect)),
                              "计算书与模型必须同批生成；检查户数归属明细、管段 center_len 与末端表联动公式。")


# =============================================================================
# 主入口
# =============================================================================
def validate_handoff_model(model, raw_cad_dir=None, excel_path=None, strict=True):
    """校验 network_model.json 是否符合 3D 工作台交接契约 v2.0。

    Args:
        model: 已解析的 network_model.json 字典。
        raw_cad_dir: 可选 raw_cad 目录（用于 gcd.tsv 质量检查与非严格折点核对）。
        excel_path: 可选计算书 .xlsx 路径（优先 openpyxl，缺失时纯标准库回退）。
        strict: True 时要求 verts 内嵌于模型；False 允许回退 raw_cad/pipes.jsonl。

    Returns:
        契约报告字典（见模块文档字符串）。
    """
    rep = _Report(strict)

    summary = {
        "node_count": 0,
        "pipe_count": 0,
        "leaf_count": 0,
        "total_hh": 0,
        "total_len_m": 0.0,
        "error_count": 0,
        "warning_count": 0,
    }

    if not isinstance(model, dict):
        _check_schema_top(model, rep)
        return _finalize(rep, summary, model)
    _check_schema_top(model, rep)

    nodes = model.get("nodes") if isinstance(model.get("nodes"), list) else []
    pipes = model.get("pipes") if isinstance(model.get("pipes"), list) else []
    summary["node_count"] = len(nodes)
    summary["pipe_count"] = len(pipes)

    # 顶层缺键时不再提前返回（仅 model 非 dict 才收尾）。以下每项检查先判断所需字段
    # 是否存在，再做该分项校验；缺字段的分项由自身给出明确报错（缺 params → E_PARAMS，
    # 缺 node_hh → E_NODE_HH_ZERO_FLOW，缺 tin/tout → E_EULER，pipes 非列表 → E_PIPE_TOPO），
    # 因此一次运行即可把“缺 node_hh + 缺新版 params + …”全部问题一次报全。
    has_nodes = isinstance(model.get("nodes"), list) and bool(model.get("nodes"))
    has_pipes = isinstance(model.get("pipes"), list) and bool(model.get("pipes"))

    _check_nodes(model, rep)
    if has_nodes:
        _check_well_type(model, rep)
    if has_nodes and isinstance(model.get("pipes"), list):
        _check_topology(model, rep)
    _check_euler(model, rep)
    if has_pipes:
        _check_pipe_de_sdr(model, rep)
        _check_len_verts(model, rep, raw_cad_dir, strict)
        _check_line_name(model, rep)
    _check_params(model, rep)
    _check_node_hh_zero_flow(model, rep)

    if raw_cad_dir:
        _check_gcd(raw_cad_dir, rep)
    else:
        rep.warning("W_RAW_CAD_ABSENT", "raw_cad_dir",
                    "未提供 raw_cad 目录，跳过 gcd.tsv 高程点质量检查与折点回退核对。",
                    "建议终验时同时传 --raw-cad <raw_cad_dir>，以覆盖交付全部检查项。")

    if excel_path:
        _check_excel(excel_path, model, rep)

    return _finalize(rep, summary, model)


def _finalize(rep, summary, model):
    nodes = model.get("nodes") if isinstance(model, dict) else None
    if isinstance(nodes, list):
        summary["node_count"] = len(nodes)
    pipes = model.get("pipes") if isinstance(model, dict) else None
    if isinstance(pipes, list):
        summary["pipe_count"] = len(pipes)

    total_hh = 0
    node_hh = model.get("node_hh") if isinstance(model, dict) else None
    if isinstance(node_hh, dict):
        for v in node_hh.values():
            if _is_int(v):
                total_hh += int(v)
    summary["total_hh"] = int(total_hh)

    total_len = 0.0
    if isinstance(pipes, list):
        for p in pipes:
            if isinstance(p, dict) and _is_num(p.get("center_len")):
                total_len += float(p["center_len"])
    summary["total_len_m"] = round(total_len, 3)

    leaf_count = 0
    if isinstance(model, dict):
        leaves = model.get("leaves")
        if isinstance(leaves, list) and leaves:
            leaf_count = len(leaves)
        elif isinstance(pipes, list) and isinstance(nodes, list):
            # 兜底：按出度为 0 推算叶子（与 3D 工作台 validate_and_normalize_model 口径一致）
            out_deg = {i: 0 for i in range(len(nodes))}
            for p in pipes:
                if isinstance(p, dict) and _is_int(p.get("u_dir")) and 0 <= int(p["u_dir"]) < len(nodes):
                    out_deg[int(p["u_dir"])] += 1
            leaf_count = sum(1 for i in range(len(nodes)) if out_deg.get(i, 0) == 0)
    summary["leaf_count"] = int(leaf_count)

    summary["error_count"] = len(rep.errors)
    summary["warning_count"] = len(rep.warnings)

    return {
        "contract_version": CONTRACT_VERSION,
        "status": "PASS" if not rep.errors else "FAIL",
        "strict": bool(rep.strict),
        "summary": summary,
        "errors": rep.errors,
        "warnings": rep.warnings,
    }


def format_report_text(report) -> str:
    """把校验报告字典格式化为中文可读多行文本（供 CLI / HTTP 服务 / 前端复用）。

    与 ``print_report`` 输出内容完全一致，但返回字符串而不直接打印，便于服务端
    在 422 响应、日志或前端详情面板中复用同一套中文原因与修复指引。
    """
    if not isinstance(report, dict):
        return "[门禁] 校验报告格式无效：%r" % (report,)
    s = report.get("summary") or {}
    version = report.get("contract_version", CONTRACT_VERSION)
    errors = report.get("errors") or []
    warnings = report.get("warnings") or []
    try:
        err_cnt = int(s.get("error_count", len(errors)))
    except (TypeError, ValueError):
        err_cnt = len(errors)
    try:
        warn_cnt = int(s.get("warning_count", len(warnings)))
    except (TypeError, ValueError):
        warn_cnt = len(warnings)

    lines = []
    if report.get("status") == "PASS":
        lines.append("[门禁] 交接契约 v%s 校验通过（PASS，strict=%s）。" % (version, report.get("strict")))
    else:
        lines.append("[门禁] 交接契约 v%s 校验未通过（FAIL，strict=%s），共 %d 项错误、%d 项提示。"
                     % (version, report.get("strict"), err_cnt, warn_cnt))
    try:
        lines.append("       节点 %d / 管段 %d / 末端 %d / 总户数 %d / 总管长 %.2f m"
                     % (int(s.get("node_count") or 0), int(s.get("pipe_count") or 0),
                        int(s.get("leaf_count") or 0), int(s.get("total_hh") or 0),
                        float(s.get("total_len_m") or 0.0)))
    except (TypeError, ValueError):
        pass
    for i, err in enumerate(errors, 1):
        if not isinstance(err, dict):
            continue
        lines.append("  [错误 %d] %s | 字段：%s" % (i, err.get("code", ""), err.get("field", "")))
        lines.append("          原因：%s" % err.get("message", ""))
        lines.append("          修复：%s" % err.get("fix_hint", ""))
    for i, warn in enumerate(warnings, 1):
        if not isinstance(warn, dict):
            continue
        lines.append("  [提示 %d] %s | 字段：%s" % (i, warn.get("code", ""), warn.get("field", "")))
        lines.append("          说明：%s" % warn.get("message", ""))
        lines.append("          建议：%s" % warn.get("fix_hint", ""))
    return "\n".join(lines)


def print_report(report, stream=None):
    """按中文可读格式打印报告（供 CLI 与其它脚本复用）。"""
    out = stream or sys.stdout
    print(format_report_text(report), file=out)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="校验 network_model.json 是否符合 3D 水力工作台交接契约 v2.0（硬门禁）。"
    )
    parser.add_argument("--model", required=True, help="network_model.json 路径")
    parser.add_argument("--raw-cad", default=None, help="raw_cad 目录（含 gcd.tsv / pipes.jsonl），可选")
    parser.add_argument("--excel", default=None, help="水力计算书 .xlsx 路径，可选（有 openpyxl 用之，否则纯标准库回退）")
    parser.add_argument("--report", default=None, help="校验报告输出 JSON 路径，可选")
    parser.add_argument("--strict", dest="strict", action="store_true", default=True,
                        help="严格模式：要求 verts 内嵌于模型（默认即严格）")
    parser.add_argument("--no-strict", dest="strict", action="store_false",
                        help="放宽模式：允许折点回退 raw_cad/pipes.jsonl")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    model_path = Path(args.model)
    if not model_path.is_file():
        print("[错误] 模型文件不存在：%s" % model_path, file=sys.stderr)
        return 2
    try:
        model = _load_json(model_path)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        payload = {
            "contract_version": CONTRACT_VERSION,
            "status": "FAIL",
            "strict": bool(args.strict),
            "summary": {"node_count": 0, "pipe_count": 0, "leaf_count": 0, "total_hh": 0,
                        "total_len_m": 0.0, "error_count": 1, "warning_count": 0},
            "errors": [{
                "code": "E_SCHEMA_TOP",
                "field": "network_model.json",
                "message": "文件不是合法 UTF-8 JSON：%s" % exc,
                "fix_hint": "重新运行 build_network_model.py 生成模型，勿用记事本另存改变编码。",
            }],
            "warnings": [],
        }
        print_report(payload)
        if args.report:
            Path(args.report).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return 1

    report = validate_handoff_model(
        model,
        raw_cad_dir=args.raw_cad,
        excel_path=args.excel,
        strict=bool(args.strict),
    )
    print_report(report)

    if args.report:
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("       校验报告已写入：%s" % rp)

    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
